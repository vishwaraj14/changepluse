"""One release run: draft, optional agent wording, the developer's answers, approval.

The files of a run have separate writers. ``evidence.json`` is written once. An agent, through
MCP, can only change ``wording.json`` and the draft made from it. ``answers.json``,
``consent.json`` and the ``approved`` folder are written only for the terminal command.

Nothing here touches the daily checkpoint or marks a commit as reported.
"""

from __future__ import annotations

import os
import re
import secrets
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from changepulse.analysis.messages import co_authors, sort_commits
from changepulse.collectors.collect import collect
from changepulse.collectors.git import GitRepository, open_repository
from changepulse.collectors.ranges import between, read_target
from changepulse.config.paths import Paths, repo_key, repo_releases_dir
from changepulse.config.settings import Settings
from changepulse.core.daily import utc_now
from changepulse.core.dates import format_utc
from changepulse.core.release_check import Problem, check_entries, check_text, check_wording
from changepulse.core.release_model import (
    VISIBLE,
    Answers,
    Audience,
    Change,
    Consent,
    Entry,
    Evidence,
    Notice,
    ReleaseHost,
    Section,
    Tone,
    Wording,
)
from changepulse.models import (
    ChangePulseError,
    Commit,
    ConfigError,
    ConsentRequiredError,
    NewRun,
    PersistError,
    RangeTooLargeError,
    ReleaseError,
    ReportNotFoundError,
    RunKind,
)
from changepulse.reports import release as render
from changepulse.reports.persist import (
    discard_unfinished,
    prepare_folder,
    read_file,
    read_report_file,
    recover,
    replace_file,
    repository_lock,
    to_json,
    write_report,
)
from changepulse.reports.snapshot import repository_name
from changepulse.storage import RunResult, open_store

APPROVED = "approved"
DRAFT = "release-notes.draft.md"
_EVIDENCE, _WORDING, _ANSWERS, _CONSENT = (
    "evidence.json", "wording.json", "answers.json", "consent.json",
)  # fmt: skip
_RUN_ID = re.compile(r"\d{8}T\d{6}Z-[0-9a-f]{8}")

INCOMPLETE = frozenset({"shallow_clone", "shallow_boundary", "file_list_missing"})
"""Notices that mean commits, or what they changed, may be missing. They block approval."""

M = TypeVar("M", bound=BaseModel)


@dataclass(frozen=True, slots=True)
class ReleaseRequest:
    repository: Path
    base: str  # not included
    head: str = "HEAD"  # included
    audience: Audience = Audience.NON_TECHNICAL
    tone: Tone = Tone.PROFESSIONAL
    label: str | None = None


@dataclass(frozen=True, slots=True)
class Release:
    folder: Path
    evidence: Evidence
    wording: Wording
    answers: Answers
    shared_with: ReleaseHost | None = None

    @property
    def approved(self) -> bool:
        return os.path.lexists(self.folder / APPROVED)

    def section(self, change: Change) -> Section:
        return self.answers.sections.get(change.sha, change.section)

    def proposals(self) -> list[Entry]:
        """One sentence for each commit that needs one: the agent's, or the author's words."""
        sections = {c.sha: self.section(c) for c in self.evidence.changes}
        entries: list[Entry] = []
        for section in VISIBLE:
            done: set[str] = set()
            for change in self.evidence.changes:
                if sections[change.sha] is not section or change.sha in done:
                    continue
                own = Entry(section=section, text=render.own_words(change), commits=(change.sha,))
                entry = next(
                    (e for e in self.wording.entries if change.sha in e.commits
                     and e.section is section and {sections[s] for s in e.commits} == {section}),
                    own,
                )  # fmt: skip
                entries.append(entry)
                done.update(entry.commits)
        return entries

    def confirmed(self, entry: Entry) -> Entry | None:
        """The text the developer approved for the same commits, if any."""
        return next((e for e in self.answers.entries
                     if e.section is entry.section and set(e.commits) == set(entry.commits)),
                    None)  # fmt: skip

    def questions(self) -> list[str]:
        """What still needs an answer from the developer, in the order it is asked."""
        needs = [f"Read this notice: {n.message}" for n in self.evidence.notices
                 if n.code not in self.answers.acknowledged]  # fmt: skip
        for change in self.evidence.changes:
            if self.section(change) is Section.UNCLASSIFIED:
                subject = change.subject or "(no message)"
                needs.append(f'What kind of change is "{subject}" ({change.sha[:7]})?')
        entries = self.proposals()
        if self.evidence.audience is Audience.DEVELOPER:
            if any(e.section is Section.BREAKING for e in entries) and not self.answers.action:
                needs.append("Does anyone need to take action?")
        else:
            needs += [f'Is this right for your readers: "{e.text}"?' for e in entries
                      if self.confirmed(e) is None]  # fmt: skip
            if self.answers.impact is None:
                needs.append("Who is affected by these changes, and how?")
            if self.answers.action is None:
                needs.append("Does anyone need to take action?")
        if self.answers.known_issues is None:
            needs.append("Are there any known issues?")
        return needs


# -- evidence -------------------------------------------------------------------


def _duplicates(commits: Sequence[Commit]) -> list[Notice]:
    same: dict[tuple[str, ...], list[str]] = defaultdict(list)
    for c in commits:
        if not c.is_merge and c.subject:
            when = format_utc(c.author_date.utc)
            same[(c.author.name, c.author.email, when, c.subject)].append(c.sha)
    return [
        Notice(code="possible_duplicates", commits=tuple(shas), message="These commits have the "
               "same author, date and first line, so they may be the same change twice.")
        for shas in same.values() if len(shas) > 1
    ]  # fmt: skip


def _gather(
    repo: GitRepository, base: str, head: str, limit: int
) -> tuple[tuple[Change, ...], tuple[Notice, ...]]:
    """Every commit of ``base..head``, sorted, with what is uncertain about the range."""
    if repo.run("merge-base", base, head).exit_code != 0 and not repo.layout.shallow:
        raise ReleaseError("the two commits have no common history, so they are not a release")
    chosen = between(repo, base, head)
    if not chosen.shas:
        raise ReleaseError(
            "there are no commits to release",
            hint=chosen.warnings[0].message if chosen.warnings
            else "the base and the head are the same version",
        )  # fmt: skip
    if len(chosen.shas) > limit:
        raise RangeTooLargeError(f"the release has more than {limit} commits",
                                 hint="choose a later base")  # fmt: skip
    found = collect(repo, chosen.shas)
    paths: dict[str, list[str]] = defaultdict(list)
    for file in found.file_changes:
        paths[file.sha].append(file.path_display)
    placed = sort_commits(found.commits, paths)
    changes = tuple(
        Change(
            sha=c.sha, section=placed[c.sha].section, declared=placed[c.sha].declared,
            subject=c.subject, message=c.body or c.subject,
            description=placed[c.sha].description, scope=placed[c.sha].scope,
            breaking=placed[c.sha].breaking, related=placed[c.sha].related,
            note=placed[c.sha].note, suggested=placed[c.sha].suggested, author=c.author.name,
            co_authors=co_authors(c), date=format_utc(c.committer_date.utc),
            files=tuple(paths[c.sha]), incomplete=tuple(r.value for r in c.incomplete),
        )
        for c in found.commits
    )  # fmt: skip
    notices = [
        Notice(code=w.code, message=w.message, commits=tuple(w.details.get("commits", ())))
        for w in (*chosen.warnings, *found.warnings)
    ] + _duplicates(found.commits)
    if repo.layout.shallow:
        notices.insert(0, Notice(code="shallow_clone", message="This is a shallow clone. Older "
                       "history is missing, so the list of commits cannot be trusted. Run "
                       "`git fetch --unshallow` in the repository."))  # fmt: skip
    if {c.sha for c in changes} != set(chosen.shas):
        raise ReleaseError("not every commit of the range could be read")
    return changes, tuple(notices)


def start_release(
    request: ReleaseRequest, *, paths: Paths, settings: Settings | None = None,
    git: Path | None = None, clock: Callable[[], datetime] = utc_now,
) -> Release:  # fmt: skip
    """Read the range and write a draft. Uses no AI."""
    settings = settings or Settings()
    label = request.label
    if label is not None and not (label.strip() and label.isprintable() and len(label) <= 60):
        raise ConfigError("the label must be 1 to 60 ordinary characters")
    repo = open_repository(request.repository, paths=paths, git=git)
    repo.require_history()
    base, head = repo.resolve_ref(request.base), repo.resolve_ref(request.head)
    root = os.fsencode(repo.layout.root).decode("utf-8", "backslashreplace")
    name = repository_name(Path(root))
    folder = repo_releases_dir(paths, name, root)
    started = clock()
    run_id = f"{started:%Y%m%dT%H%M%SZ}-{secrets.token_hex(4)}"
    with repository_lock(paths, repo_key(root)):
        prepare_folder(paths, folder)
        store = open_store(settings.storage, paths)
        try:
            repo_id = store.ensure_repository(root, name, "sha1", started)
            recover(store, repo_id, folder, started, RunKind.RELEASE)
            store.begin_run(repo_id, NewRun(id=run_id, kind=RunKind.RELEASE, started_at=started,
                                            from_sha=base, to_sha=head))  # fmt: skip
            try:
                changes, notices = _gather(repo, base, head, settings.collect.rewrite_walk_limit)
                target = read_target(repo)
                evidence = Evidence(
                    run_id=run_id, created_at=format_utc(started), repository=name,
                    base=request.base, base_sha=base, head=request.head, head_sha=head,
                    head_tags=tuple(t.removeprefix("tag: ") for t in target.labels.get(head, ())
                                    if t.startswith("tag: ")),
                    label=label, audience=request.audience, tone=request.tone, changes=changes,
                    notices=notices,
                )  # fmt: skip
                release = Release(folder / run_id, evidence, Wording(), Answers())
                write_report(folder, run_id, {_EVIDENCE: _json(evidence)})
                _render_draft(release)
                # No commits and no checkpoint are given, so daily reports are not affected.
                store.complete_run(run_id, RunResult(
                    repo_id=repo_id, ref_name=target.ref_name, output_dir=str(release.folder),
                    collected_at=started,
                ), clock())  # fmt: skip
            except BaseException as exc:
                message = exc.message if isinstance(exc, ChangePulseError) else type(exc).__name__
                try:
                    store.fail_run(run_id, message, clock())
                except ChangePulseError as second:
                    exc.add_note(f"the failed run could not be recorded: {second.message}")
                raise
        finally:
            store.close()
    return release


# -- stored files -----------------------------------------------------------------


def _json(model: BaseModel) -> bytes:
    return to_json(model.model_dump(mode="json"))


def _parse(kind: type[M], data: bytes, name: str) -> M:
    try:
        return kind.model_validate_json(data)
    except ValidationError as exc:
        raise PersistError(f"{name} of this release is damaged") from exc


def _load(folder: Path) -> Release:
    evidence = _parse(Evidence, read_report_file(folder, _EVIDENCE), _EVIDENCE)
    if evidence.run_id != folder.name:
        raise PersistError("the release's evidence belongs to another run")
    wording, answers, consent = (read_file(folder / n) for n in (_WORDING, _ANSWERS, _CONSENT))
    given = _parse(Consent, consent, _CONSENT) if consent is not None else None
    return Release(
        folder, evidence,
        _parse(Wording, wording, _WORDING) if wording is not None else Wording(),
        _parse(Answers, answers, _ANSWERS) if answers is not None else Answers(),
        given.host if given is not None and given.run_id == evidence.run_id else None,
    )  # fmt: skip


def _render_draft(release: Release) -> None:
    replace_file(release.folder / DRAFT, render.draft(release).encode("utf-8"))


class ReleaseDesk:
    """The releases of one repository. Needs the same access as reading its history."""

    def __init__(
        self, repository: Path, *, paths: Paths, settings: Settings | None = None,
        git: Path | None = None, clock: Callable[[], datetime] = utc_now,
    ) -> None:  # fmt: skip
        self._repo = open_repository(repository, paths=paths, git=git)
        self._repo.require_history()
        self._paths, self._settings, self._clock = paths, settings or Settings(), clock
        root = os.fsencode(self._repo.layout.root).decode("utf-8", "backslashreplace")
        self._root, self._folder = root, repo_releases_dir(
            paths, repository_name(Path(root)), root
        )  # fmt: skip

    def list(self) -> list[Release]:
        """Oldest first."""
        if not self._folder.is_dir():
            return []
        names = sorted(p.name for p in self._folder.iterdir() if _RUN_ID.fullmatch(p.name))
        return [_load(self._folder / name) for name in names]

    def get(self, run_id: str) -> Release:
        # The pattern has no "/" or ".", so an ID can only name a folder of this repository.
        folder = self._folder / run_id if _RUN_ID.fullmatch(run_id) else None
        if folder is None or not folder.is_dir() or folder.is_symlink():
            raise ReportNotFoundError("this repository has no release run with that ID",
                                      hint="changepulse release --list")  # fmt: skip
        return _load(folder)

    @contextmanager
    def _open(self, run_id: str) -> Iterator[Release]:
        """Hold the run, so that an agent and the developer cannot change it at once."""
        self.get(run_id)
        with repository_lock(self._paths, f"release-{run_id}"):
            release = self.get(run_id)
            if release.approved:
                raise ReleaseError("this release is already approved, so it cannot be changed",
                                   hint="make a new draft with changepulse release")  # fmt: skip
            yield release

    # -- for an agent ---------------------------------------------------------------

    def shared(self, run_id: str, host: ReleaseHost) -> Release:
        """A run whose full messages the developer agreed to share with this host."""
        release = self.get(run_id)
        if release.shared_with is not host:
            raise ConsentRequiredError(
                "the developer has not agreed to share this release's commit messages with "
                f"{host.label}",
                hint=f"they can run changepulse release --share {run_id} --host {host} in a "
                "terminal",
            )
        return release

    def save_wording(self, run_id: str, wording: Wording, host: ReleaseHost) -> Release:
        """Store an agent's wording if it passes every check. Never answers a question."""
        self.shared(run_id, host)
        with self._open(run_id) as release:
            problems = check_wording(release.evidence, wording, release.answers.sections)
            if problems:
                raise ReleaseError("the wording was not saved: " + "; ".join(
                    f"[{p.code}] {p.message}" for p in problems[:20]
                ))  # fmt: skip
            replace_file(release.folder / _WORDING, _json(wording))
            saved = replace(release, wording=wording)
            _render_draft(saved)
            return saved

    # -- for the terminal command only --------------------------------------------------

    def share(self, run_id: str, host: ReleaseHost) -> None:
        with self._open(run_id) as release:
            consent = Consent(run_id=run_id, host=host, given_at=format_utc(self._clock()))
            replace_file(release.folder / _CONSENT, _json(consent))
        self._audit("share_release_messages", run_id)

    @contextmanager
    def review(self, run_id: str) -> Iterator[Review]:
        with self._open(run_id) as release:
            yield Review(self, release)

    def current(self, release: Release) -> Release:
        """Read the range from git again. It must still be complete and the same."""
        evidence = release.evidence
        changes, notices = _gather(self._repo, evidence.base_sha, evidence.head_sha,
                                   self._settings.collect.rewrite_walk_limit)  # fmt: skip
        blocking = [n for n in notices if n.code in INCOMPLETE]
        if blocking:
            raise ReleaseError(
                "the history is incomplete, so this release cannot be approved. "
                + " ".join(n.message for n in blocking),
                hint="fetch the missing history, then approve again; your answers are kept",
            )

        def essence(items: Sequence[Change]) -> list[Change]:
            return [c.model_copy(update={"files": (), "incomplete": (), "suggested": None})
                    for c in items]  # fmt: skip

        if essence(changes) != essence(evidence.changes):
            raise ReleaseError("the commits are not the ones this draft was made from",
                               hint="make a new draft with changepulse release")  # fmt: skip
        before = tuple(
            n.model_copy(update={"message": f"{n.message} (Resolved before approval.)"})
            if n.code in INCOMPLETE else n for n in evidence.notices
        )  # fmt: skip
        fresh = evidence.model_copy(update={"changes": changes, "notices": before})
        return replace(release, evidence=fresh)

    def _audit(self, action: str, run_id: str) -> None:
        store = open_store(self._settings.storage, self._paths)
        try:
            store.record_audit(self._clock(), "user", action, self._root, {"run_id": run_id})
        finally:
            store.close()


class Review:
    """The developer's session on one draft. Every answer is saved as soon as it is given."""

    def __init__(self, desk: ReleaseDesk, release: Release) -> None:
        self._desk = desk
        self.release = desk.current(release)

    def save(self, answers: Answers) -> None:
        folder, before = self.release.folder, self.release
        after = replace(before, answers=answers)
        counted = render.default_summary(before)
        if answers.summary == counted and render.default_summary(after) != counted:
            # The accepted summary only counted changes, and the counts are different now.
            after = replace(after, answers=answers.model_copy(update={"summary": None}))
        replace_file(folder / _ANSWERS, _json(after.answers))
        self.release = after
        _render_draft(self.release)

    def check(self, text: str, commits: Sequence[str], *, overall: bool = False) -> list[Problem]:
        """What is wrong with, or not supported in, a sentence about ``commits``.

        An ``overall`` sentence, such as the summary, may also repeat the label, the number of
        changes and anything the developer has already confirmed.
        """
        evidence, support, numbers = self.release.evidence, [], set[str]()
        support += [evidence.change(sha).message for sha in commits]
        if overall:
            entries = self.release.proposals()
            counts = Counter(e.section for e in entries)
            numbers = {str(n) for n in (*counts.values(), len(entries))}
            support += [e.text for e in self.release.answers.entries]
            support += [evidence.label or "", evidence.repository]
            replies = (self.release.answers.impact, self.release.answers.action)
            support += [r.text for r in replies if r is not None]
        return check_text(
            text, support, audience=evidence.audience, tone=evidence.tone, numbers=numbers,
            paths=[p for c in evidence.changes for p in c.files],
        )  # fmt: skip

    def problems(self) -> list[str]:
        """Why this release cannot be approved now. Empty when it can."""
        release, evidence = self.release, self.release.evidence
        found = [f"unanswered: {q}" for q in release.questions()]
        entries = [release.confirmed(e) or e for e in release.proposals()]
        found += [p.message for p in check_entries(
            evidence, entries, release.answers.sections, open_allowed=False)]  # fmt: skip
        hidden = [c for c in evidence.changes if c.section is Section.BREAKING
                  and release.section(c) is not Section.BREAKING]  # fmt: skip
        found += [f"{c.sha[:7]} is declared breaking and must stay so" for c in hidden]
        known = {c.sha for c in evidence.changes}
        found += [f"{sha[:7]} is not in this release" for sha in release.answers.sections
                  if sha not in known]  # fmt: skip
        if evidence.audience is not Audience.DEVELOPER:
            for text in render.final_texts(release):
                found += [f'{p.message}: "{text}"' for p in self.check(text, []) if p.strict]
        return found

    def approve(self) -> Path:
        """Create the final files in one step. Call only after the developer said yes."""
        self.release = self._desk.current(self.release)
        problems = self.problems()
        if problems:
            raise ReleaseError("this release cannot be approved yet: " + "; ".join(problems))
        folder, run_id = self.release.folder, self.release.evidence.run_id
        files = render.final_files(self.release, format_utc(self._desk._clock()))
        discard_unfinished(folder, APPROVED)
        final = write_report(folder, APPROVED, files)
        (folder / DRAFT).unlink(missing_ok=True)  # so that nobody shares the draft by mistake
        self._desk._audit("approve_release", run_id)
        return final

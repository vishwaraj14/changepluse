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
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from functools import cached_property
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from changeplus.analysis.messages import co_authors, sort_commits
from changeplus.collectors.collect import Collected, collect
from changeplus.collectors.git import GitRepository, open_repository
from changeplus.collectors.ranges import all_commits, between, read_target
from changeplus.config.paths import Paths, repo_key, repo_releases_dir
from changeplus.config.settings import Settings
from changeplus.core.daily import utc_now
from changeplus.core.dates import (
    format_utc,
    parse_utc,
    resolve_report_zone,
    start_of_day,
    system_zone_name,
)
from changeplus.core.release_check import Problem, check_entries, check_text, check_wording
from changeplus.core.release_items import (
    by_sha,
    hide_code,
    main_section,
    make_items,
    misplaced,
    single_items,
)
from changeplus.core.release_model import (
    VISIBLE,
    Answers,
    Audience,
    Availability,
    Change,
    Consent,
    Entry,
    Evidence,
    Item,
    Notice,
    ReleaseHost,
    Section,
    Selection,
    Tone,
    Wording,
)
from changeplus.core.release_status import off_by_default
from changeplus.models import (
    ActivityDateField,
    ChangePlusError,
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
from changeplus.reports import release as render
from changeplus.reports.persist import (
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
from changeplus.reports.snapshot import repository_name
from changeplus.storage import RunResult, open_store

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
    base: str | None = None  # not included. Either this or ``since``
    head: str = "HEAD"  # included
    audience: Audience = Audience.NON_TECHNICAL
    tone: Tone = Tone.PROFESSIONAL
    label: str | None = None
    since: date | None = None
    until: date | None = None  # included. Default: today


@dataclass(frozen=True)  # without slots, so that what is worked out once can be kept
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
        """What kind of change this commit is by itself."""
        return self.answers.sections.get(change.sha, change.section)

    @cached_property
    def items(self) -> tuple[Item, ...]:
        """What the commits are about. In a draft from before 0.2.0, each commit is its own."""
        items = self.evidence.items
        return single_items(self.evidence.changes) if items is None else items

    @cached_property
    def placed(self) -> dict[str, Section]:
        """Where the notes tell of each commit. An item is told once, in one section, so its
        commits go there unless they are internal."""
        known = by_sha(self.evidence)
        result = {c.sha: self.section(c) for c in self.evidence.changes}
        for item in self.items:
            for sha in item.support:
                if sha not in self.answers.sections and known[sha].section is not Section.BREAKING:
                    result[sha] = Section.INTERNAL
            told = [s for s in item.commits if result[s] in _TOLD and not self._given_up(s)]
            main = main_section({result[s] for s in told})
            result.update(dict.fromkeys(told, main))
        return result

    def _given_up(self, sha: str) -> bool:
        """The developer does not know what kind of change this is."""
        return self.answers.sections.get(sha) is Section.UNCLASSIFIED

    def by_item(self, changes: Collection[Change]) -> list[Part]:
        """These commits, those of one item together."""
        wanted = {c.sha: c for c in changes}
        parts = [Part(i, Section.UNCLASSIFIED, tuple(wanted[s] for s in i.commits if s in wanted))
                 for i in self.items]  # fmt: skip
        return [p for p in parts if p.changes]

    def unclassified(self) -> list[Change]:
        placed = self.placed
        return [c for c in self.evidence.changes
                if placed[c.sha] is Section.UNCLASSIFIED and not self._given_up(c.sha)]  # fmt: skip

    @cached_property
    def parts(self) -> list[Part]:
        """What needs a sentence, in the order of the notes. Usually one part for each item."""
        placed = self.placed
        known = by_sha(self.evidence)
        found: list[Part] = []
        for section in VISIBLE:
            for item in self.items:
                inside = tuple(s for s in item.commits if placed[s] is section)
                if inside:
                    found.append(Part(item, section, tuple(known[s] for s in inside)))
        return found

    @cached_property
    def _worded(self) -> list[tuple[Part, Entry | None]]:
        placed = self.placed
        usable = [e for e in self.wording.entries
                  if {placed.get(s) for s in e.commits} == {e.section}]  # fmt: skip
        by_agent = {s: e for e in usable for s in e.commits}
        result: list[tuple[Part, Entry | None]] = []
        used: set[int] = set()
        for part in self.parts:
            rest = []
            for change in part.changes:
                entry = by_agent.get(change.sha)
                if entry is None:
                    rest.append(change)
                elif id(entry) not in used:
                    used.add(id(entry))
                    result.append((part, entry))
            if rest:
                left = replace(part, changes=tuple(rest))
                result.append((left, self._own(left)))
        return result

    def _own(self, part: Part) -> Entry | None:
        shas = tuple(c.sha for c in part.changes)
        text = render.own_text(self, part)
        if text is not None:
            return Entry(section=part.section, text=text, commits=shas)
        written = (e for e in self.answers.entries if e.section is part.section)
        return next((e for e in written if set(e.commits) == set(shas)), None)

    def proposals(self) -> list[Entry]:
        """One sentence for each part: the agent's, or made from the authors' words."""
        return [entry for _, entry in self._worded if entry is not None]

    def unwritten(self) -> list[Part]:
        """Parts that only have technical wording, which these readers would not understand."""
        return [part for part, entry in self._worded if entry is None]

    def item_of(self, entry: Entry) -> Item:
        return next(i for i in self.items if entry.commits[0] in i.commits)

    def confirmed(self, entry: Entry) -> Entry | None:
        """The text the developer approved for the same commits, if any."""
        return next((e for e in self.answers.entries
                     if e.section is entry.section and set(e.commits) == set(entry.commits)),
                    None)  # fmt: skip

    def open_questions(self) -> list[Question]:
        """What still needs an answer from the developer, in the order it is asked.

        Each topic is one question, however many commits it is about, so there are never more
        than nine.
        """
        return list(_questions(self))

    def questions(self) -> list[str]:
        return [q.text for q in self.open_questions()]


@dataclass(frozen=True, slots=True)
class Part:
    """The commits of one item that are told together."""

    item: Item
    section: Section
    changes: tuple[Change, ...]


@dataclass(frozen=True, slots=True)
class Question:
    """``lines`` are what it is about. A release can be approved without the answer to one that is
    not ``needed``; the notes then say that it is unknown."""

    code: str
    text: str
    lines: tuple[str, ...] = ()
    needed: bool = True


_TOLD = frozenset({*VISIBLE, Section.UNCLASSIFIED} - {Section.BREAKING})
_KIND = {
    Section.BREAKING: "a breaking change", Section.FEATURES: "a new feature",
    Section.IMPROVEMENTS: "an improvement", Section.FIXES: "a bug fix",
    Section.INTERNAL: "internal",
}  # fmt: skip
_NAMED = 5  # commits or sentences named in the text of a question


def _some(texts: Sequence[str]) -> str:
    more = f" and {len(texts) - _NAMED} more" if len(texts) > _NAMED else ""
    return ", ".join(texts[:_NAMED]) + more


def _short(text: str) -> str:
    return text if len(text) <= 100 else text[:99] + "…"


def _named(part: Part) -> str:
    first = part.changes[0]
    more = f" and {len(part.changes) - 1} related" if len(part.changes) > 1 else ""
    return f'"{_short(first.subject or "(no message)")}" ({first.sha[:7]}{more})'


def suggested(changes: Sequence[Change]) -> Section | None:
    """What the first one hints at, unless another disagrees."""
    hints = {c.suggested for c in changes if c.suggested}
    return changes[0].suggested if len(hints) == 1 else None


def _questions(release: Release) -> Iterator[Question]:
    evidence, answers = release.evidence, release.answers
    unread = [n for n in evidence.notices if n.code not in answers.acknowledged]
    if unread:
        many = f"these {len(unread)} notices" if len(unread) > 1 else "this notice"
        yield Question("notices", f"Read {many}: {' '.join(n.message for n in unread)}")
    kinds = release.by_item(release.unclassified())
    if kinds:
        names = [_named(p) for p in kinds]
        what = f"is each of these {len(kinds)}:" if len(kinds) > 1 else "is"
        yield Question(
            "kinds", f"What kind of change {what} {_some(names)}?",
            tuple(f"{name}{f' - perhaps {_KIND[s]}' if (s := suggested(p.changes)) else ''}"
                  for name, p in zip(names, kinds, strict=True)) if len(kinds) > 1 else (),
        )  # fmt: skip
    entries = release.proposals()
    if evidence.audience is not Audience.DEVELOPER:
        new = [e.text for e in entries if release.confirmed(e) is None]
        missing = [p for p in release.unwritten()
                   if not {c.sha for c in p.changes} <= set(answers.left_out)]  # fmt: skip
        if new:
            which = "Is this" if len(new) == 1 else f"Are these {len(new)} sentences"
            yield Question("wording", f"{which} right for your readers: "
                           + _some([f'"{_short(t)}"' for t in new]) + "?")  # fmt: skip
        if missing:
            names = [_named(p) for p in missing]
            yield Question(
                "left_out", f"{len(missing)} change{'s have' if len(missing) > 1 else ' has'} only "
                f"technical wording. Should the notes leave {'them' if len(missing) > 1 else 'it'} "
                f"out: {_some(names)}?", tuple(names) if len(names) > 1 else (),
            )  # fmt: skip
    flagged = switched_off(release)
    if flagged and answers.switched is None:
        names = [f'"{_short(c.subject)}" ({c.sha[:7]})' for c in flagged]
        yield Question("switched", "The messages say that this is off by default. Is it switched "
                       f"on for your readers: {_some(names)}?", needed=False)  # fmt: skip
    if evidence.audience is not Audience.DEVELOPER and answers.impact is None:
        yield Question("impact", "Who is affected by these changes, and how?")
    breaking = any(e.section is Section.BREAKING for e in entries)
    if answers.action is None and (breaking or evidence.audience is not Audience.DEVELOPER):
        yield Question("action", "Does anyone need to take action?")
    if entries and answers.availability is None:
        yield Question("availability", "Is this release deployed, and was it checked in "
                       "production? Commits cannot show this.", needed=False)  # fmt: skip
    if answers.known_issues is None:
        yield Question("known_issues", "Are there any known issues?")


def switched_off(release: Release) -> list[Change]:
    """Told commits whose messages say that they are off by default."""
    return [c for p in release.parts for c in p.changes if off_by_default(c)]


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


def _select(settings: Settings, since: date, until: date | None, now: datetime) -> Selection:
    zone = resolve_report_zone(settings.report.timezone, system_name=system_zone_name())
    until = until or now.astimezone(zone.zone).date()
    if until < since:
        raise ConfigError("--until is before --since" if since <= now.astimezone(zone.zone).date()
                          else "the start date is in the future")  # fmt: skip
    try:
        start, end = (start_of_day(d, zone.zone) for d in (since, until + timedelta(days=1)))
    except OverflowError as exc:
        raise ConfigError("the dates are outside the supported range") from exc
    return Selection(
        since=since.isoformat(), until=until.isoformat(), timezone=zone.name,
        date_field=settings.report.activity_date.value, start=format_utc(start),
        end=format_utc(end),
    )  # fmt: skip


def _dated(
    repo: GitRepository, head: str, selection: Selection, limit: int
) -> tuple[Collected, list[Notice]]:
    """The commits up to ``head`` with a date in the period, and older work that came with them."""
    start, end = parse_utc(selection.start), parse_utc(selection.end)
    which = ActivityDateField(selection.date_field)
    dates: dict[str, datetime] = {}
    parents: dict[str, tuple[str, ...]] = {}

    def wanted(commit: Commit) -> bool:
        dates[commit.sha] = when = commit.activity_date(which).utc
        parents[commit.sha] = commit.parents
        return start <= when < end

    found = collect(repo, all_commits(repo, head), wanted)
    period = f"{selection.since} to {selection.until} ({selection.timezone})"
    if not found.commits:
        raise ReleaseError("there are no commits to release",
                           hint=f"no commit has a {which.value} date from {period}")  # fmt: skip
    if len(found.commits) > limit:
        raise RangeTooLargeError(f"the release has more than {limit} commits",
                                 hint="choose fewer days")  # fmt: skip
    came = _came_in(parents, head, {c.sha for c in found.commits})
    older = tuple(s for s in dates if s in came and dates[s] < start)
    if not older:
        return found, []
    many = f"{len(older)} commits are" if len(older) > 1 else "1 commit is"
    return found, [Notice(
        code="older_work", commits=older, message=f"{many} dated before {selection.since} but came "
        f"in among the commits of this period, for example by a merge. By {which.value} date they "
        "do not belong to it, so they are not in this release.",
    )]  # fmt: skip


def _came_in(
    parents: Mapping[str, tuple[str, ...]], head: str, chosen: Collection[str]
) -> set[str]:
    """What the branch itself got between the first and the last of the chosen commits."""

    def history(start: str | None) -> set[str]:
        seen: set[str] = set()
        todo = [start] if start else []
        while todo:
            sha = todo.pop()
            if sha in parents and sha not in seen:
                seen.add(sha)
                todo += parents[sha]
        return seen

    line: list[str] = []
    sha: str | None = head
    while sha is not None and sha in parents:
        line.append(sha)
        sha = next(iter(parents[sha]), None)
    inside = [s for s in line if s in chosen]
    if not inside:
        return set()
    return history(inside[0]) - history(next(iter(parents[inside[-1]]), None))


def _chosen(
    repo: GitRepository, base: str, head: str, limit: int
) -> tuple[Collected, list[Notice]]:
    """Every commit of ``base..head``."""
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
    if {c.sha for c in found.commits} != set(chosen.shas):
        raise ReleaseError("not every commit of the range could be read")
    return found, [
        Notice(code=w.code, message=w.message, commits=tuple(w.details.get("commits", ())))
        for w in chosen.warnings
    ]


def _gather(
    repo: GitRepository, base: str | None, head: str, selection: Selection | None, limit: int
) -> tuple[Collected, tuple[Change, ...], tuple[Notice, ...]]:
    """Every commit of the range, sorted, with what is uncertain about it."""
    if selection is not None:
        found, first = _dated(repo, head, selection, limit)
    elif base is not None:
        found, first = _chosen(repo, base, head, limit)
    else:
        raise PersistError("the release's evidence says neither a base nor dates")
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
    notices = first + [
        Notice(code=w.code, message=w.message, commits=tuple(w.details.get("commits", ())))
        for w in found.warnings
    ] + _duplicates(found.commits)  # fmt: skip
    if repo.layout.shallow:
        notices.insert(0, Notice(code="shallow_clone", message="This is a shallow clone. Older "
                       "history is missing, so the list of commits cannot be trusted. Run "
                       "`git fetch --unshallow` in the repository."))  # fmt: skip
    return found, changes, tuple(notices)


def start_release(
    request: ReleaseRequest, *, paths: Paths, settings: Settings | None = None,
    git: Path | None = None, clock: Callable[[], datetime] = utc_now,
) -> Release:  # fmt: skip
    """Read the range and write a draft. Uses no AI."""
    settings = settings or Settings()
    label = request.label
    if label is not None and not (label.strip() and label.isprintable() and len(label) <= 60):
        raise ConfigError("the label must be 1 to 60 ordinary characters")
    if (request.base is None) == (request.since is None):
        raise ConfigError("choose the commits by a base or by a start date, not both")
    if request.until is not None and request.since is None:
        raise ConfigError("an end date needs a start date", hint="add --since YYYY-MM-DD")
    repo = open_repository(request.repository, paths=paths, git=git)
    repo.require_history()
    base = repo.resolve_ref(request.base) if request.base is not None else None
    head = repo.resolve_ref(request.head)
    root = os.fsencode(repo.layout.root).decode("utf-8", "backslashreplace")
    name = repository_name(Path(root))
    folder = repo_releases_dir(paths, name, root)
    started = clock()
    selection = (_select(settings, request.since, request.until, started)
                 if request.since is not None else None)  # fmt: skip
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
                found, changes, notices = _gather(repo, base, head, selection,
                                                  settings.collect.rewrite_walk_limit)  # fmt: skip
                grouped = make_items(repo, changes, found, paths=paths, settings=settings)
                target = read_target(repo)
                evidence = Evidence(
                    run_id=run_id, created_at=format_utc(started), repository=name,
                    base=request.base, base_sha=base, head=request.head, head_sha=head,
                    head_tags=tuple(t.removeprefix("tag: ") for t in target.labels.get(head, ())
                                    if t.startswith("tag: ")),
                    label=label, audience=request.audience, tone=request.tone, changes=changes,
                    notices=notices, selection=selection, items=grouped.items, code=grouped.code,
                    source=grouped.source,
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
                message = exc.message if isinstance(exc, ChangePlusError) else type(exc).__name__
                try:
                    store.fail_run(run_id, message, clock())
                except ChangePlusError as second:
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
        return [self._load(self._folder / name) for name in names]

    def _load(self, folder: Path) -> Release:
        """What was read from source code is only shown while that is allowed."""
        release = _load(folder)
        if self._repo.code_allowed:
            return release
        return replace(release, evidence=hide_code(release.evidence))

    def get(self, run_id: str) -> Release:
        # The pattern has no "/" or ".", so an ID can only name a folder of this repository.
        folder = self._folder / run_id if _RUN_ID.fullmatch(run_id) else None
        if folder is None or not folder.is_dir() or folder.is_symlink():
            raise ReportNotFoundError("this repository has no release run with that ID",
                                      hint="changeplus release --list")  # fmt: skip
        return self._load(folder)

    @contextmanager
    def _open(self, run_id: str) -> Iterator[Release]:
        """Hold the run, so that an agent and the developer cannot change it at once."""
        self.get(run_id)
        with repository_lock(self._paths, f"release-{run_id}"):
            release = self.get(run_id)
            if release.approved:
                raise ReleaseError("this release is already approved, so it cannot be changed",
                                   hint="make a new draft with changeplus release")  # fmt: skip
            yield release

    # -- for an agent ---------------------------------------------------------------

    def shared(self, run_id: str, host: ReleaseHost) -> Release:
        """A run whose full messages the developer agreed to share with this host."""
        release = self.get(run_id)
        if release.shared_with is not host:
            raise ConsentRequiredError(
                "the developer has not agreed to share this release's commit messages with "
                f"{host.label}",
                hint=f"they can run changeplus release --share {run_id} --host {host} in a "
                "terminal",
            )
        return release

    def save_wording(self, run_id: str, wording: Wording, host: ReleaseHost) -> Release:
        """Store an agent's wording if it passes every check. Never answers a question."""
        self.shared(run_id, host)
        with self._open(run_id) as release:
            problems = check_wording(release.evidence, wording, release.placed,
                                     live=is_live(release.answers))  # fmt: skip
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
        _, changes, notices = _gather(
            self._repo, evidence.base_sha, evidence.head_sha, evidence.selection,
            self._settings.collect.rewrite_walk_limit,
        )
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
                               hint="make a new draft with changeplus release")  # fmt: skip
        if evidence.items is not None and misplaced(evidence):
            raise PersistError("the items of this release do not match its commits")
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


def is_live(answers: Answers) -> bool:
    return answers.availability in (Availability.DEPLOYED, Availability.VERIFIED)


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
            live=is_live(self.release.answers),
        )  # fmt: skip

    def problems(self) -> list[str]:
        """Why this release cannot be approved now. Empty when it can."""
        release, evidence = self.release, self.release.evidence
        found = [f"unanswered: {q.text}" for q in release.open_questions() if q.needed]
        entries = [release.confirmed(e) or e for e in release.proposals()]
        found += [p.message for p in check_entries(
            evidence, entries, release.placed, open_allowed=False,
            left_out={c.sha for part in release.unwritten() for c in part.changes})]  # fmt: skip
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

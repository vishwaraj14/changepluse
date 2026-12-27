"""``changeplus release``: the questions asked in the terminal.

Approval and consent need a person at a terminal. Neither has a flag that skips the question.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace

import typer

from changeplus.core.release import DRAFT, Release, ReleaseDesk, Review, suggested, switched_off
from changeplus.core.release_model import (
    VISIBLE,
    Audience,
    Availability,
    Change,
    Entry,
    Evidence,
    ReleaseHost,
    Reply,
    Section,
)
from changeplus.core.release_status import off_by_default
from changeplus.reports import release as render
from changeplus.security.redact import visible

_KINDS = {
    "n": (Section.FEATURES, "new feature"),
    "i": (Section.IMPROVEMENTS, "improvement"),
    "f": (Section.FIXES, "bug fix"),
    "b": (Section.BREAKING, "breaking change"),
    "x": (Section.INTERNAL, "internal, readers will not notice"),
    "u": (Section.UNCLASSIFIED, "I do not know; the notes will not describe it"),
}
_WHERE = {
    "n": (Availability.NOT_DEPLOYED, "not deployed yet"),
    "d": (Availability.DEPLOYED, "deployed"),
    "v": (Availability.VERIFIED, "deployed, and somebody checked it in production"),
    "u": (Availability.UNKNOWN, "I do not know; the notes will say so"),
}

_TOLD = frozenset({*VISIBLE, Section.UNCLASSIFIED})
_MADE_FROM = {
    "index": "messages, files and code from the index",
    "code": "messages, files and code",
    "history": "messages and file names",
}

SHARING = """\
Share this release's commit messages with an AI host?

- AI host: {host}. AI provider: {provider}, unless you set up {host} to use another one.
- The host will receive the full messages of {count} commits, and the names of {names}. Text that
  looks like a secret is removed, but messages can still hold private information. ChangePlus sends
  no source code.
- The host sends what it receives to its AI provider, under your agreement with that provider.
- This covers only release {run_id} and only {host}. You can say no and write the wording
  yourself.
"""


def _say(text: str = "") -> None:
    typer.echo(text)


def show_draft(release: Release) -> None:
    evidence = release.evidence
    run_id = evidence.run_id
    kinds = Counter(release.section(c).value for c in evidence.changes)
    _say(f"Draft {run_id}: {len(evidence.changes)} commits {_span(evidence)}")
    _say("  " + ", ".join(f"{kind}: {n}" for kind, n in kinds.items()))
    told = {sha for sha, section in release.placed.items() if section in _TOLD}
    items = sum(not told.isdisjoint(i.commits) for i in release.items)
    if evidence.source is not None and len(told) > items:
        _say(f"  {len(told)} commits for readers, put together as {items} items by "
             f"{_MADE_FROM[evidence.source]}")  # fmt: skip
    _say(f"  {release.folder / DRAFT}")
    _say(f"Questions to answer: {len(release.questions())}")
    _say("Next:")
    _say(f"  changeplus release --approve {run_id}   answer the questions and approve")
    _say(f"  changeplus release --share {run_id}     optional: let your AI host reword it")


def _span(evidence: Evidence) -> str:
    chosen = evidence.selection
    if chosen is None:
        return f"after {visible(evidence.base or '')}, up to and including {visible(evidence.head)}"
    return (f"dated {chosen.since} to {chosen.until}, both included ({chosen.date_field} date, "
            f"{chosen.timezone}), in {visible(evidence.head)}")  # fmt: skip


def ask_to_share(desk: ReleaseDesk, run_id: str, host: ReleaseHost) -> None:
    release = desk.get(run_id)
    if release.shared_with is host:
        _say(f"Already allowed for this release and {host.label}.")
        return
    names = "the files they changed" if not release.evidence.code else (
        "the files, functions, classes and tests they are about"
    )
    _say(SHARING.format(names=names, count=len(release.evidence.changes), run_id=run_id,
                        host=host.label, provider=host.provider))  # fmt: skip
    typer.confirm("Share them for this release?", abort=True)
    desk.share(run_id, host)
    _say(f'Allowed. In {host.label}, ask: "Improve the wording of release {run_id}"')


# -- approval --------------------------------------------------------------------


def approve(review: Review, show: Callable[[str], None]) -> None:
    """Ask every open question, show the result, and approve only on an explicit yes."""
    evidence = review.release.evidence
    _say(f"Release {evidence.run_id}: {len(evidence.changes)} commits, for {evidence.audience} "
         "readers.")  # fmt: skip
    _say("Every answer is saved. Press Ctrl+C to stop, and run the same command to continue.\n")
    again = False
    while True:
        _notices(review)
        _classify(review, again)
        if evidence.audience is not Audience.DEVELOPER:
            _wording(review, again)
        _switched(review, again)
        _facts(review, again)
        if evidence.audience is not Audience.DEVELOPER:
            _opening(review, again)
        _say("\n" + "=" * 72)
        show(render.notes(review.release))
        _say("=" * 72)
        _left_out(review.release)
        choice = _choose("Approve these notes? yes / change / stop", ("yes", "change", "stop"))
        if choice == "stop":
            _say("Not approved. Your answers are kept.")
            raise typer.Exit(1)
        if choice == "yes":
            break
        again = True
    folder = review.approve()
    _say("\nApproved. Nothing was sent anywhere. The files are in:")
    _say(f"  {folder}")
    for name in ("release-notes.md", "technical-changelog.md", "release-notes.json"):
        _say(f"    {name}")


def _choose(question: str, options: tuple[str, ...]) -> str:
    while True:
        reply = str(typer.prompt(question)).strip().casefold()
        if reply in options:
            return reply
        _say(f"  Please type one of: {', '.join(options)}")


def _notices(review: Review) -> None:
    answers = review.release.answers
    unread = [n for n in review.release.evidence.notices if n.code not in answers.acknowledged]
    if not unread:
        return
    for notice in unread:
        _say(f"Notice: {notice.message}")
        if notice.commits:
            more = f" and {len(notice.commits) - 10} more" if len(notice.commits) > 10 else ""
            _say(f"  Commits: {', '.join(s[:7] for s in notice.commits[:10])}{more}")
    typer.confirm("Have you read this, and is the release still right?", abort=True)
    codes = (*answers.acknowledged, *dict.fromkeys(n.code for n in unread))
    review.save(answers.model_copy(update={"acknowledged": codes}))


_ONE_KIND = re.compile(r"(\d+)?([a-z])")


def _classify(review: Review, again: bool) -> None:
    """All changes of an unknown kind in one question."""
    release = review.release
    waiting = {c.sha for c in release.unclassified()}
    asked = release.by_item([
        c for c in release.evidence.changes if c.sha in waiting
        or (again and c.sha in release.answers.sections and c.section is Section.UNCLASSIFIED)
    ])  # fmt: skip
    if not asked:
        return
    many = len(asked) > 1
    these = f"messages of these {len(asked)} changes do" if many else "message of this change does"
    _say(f"\nThe {these} not say what kind of change {'they are' if many else 'it is'}.")
    proposed: dict[str, Section] = {}
    for number, part in enumerate(asked, start=1):
        first = part.changes[0]
        _say(f"\n{f'{number}. ' if many else ''}{first.sha[:7]} by {visible(first.author)}")
        _message(first.message, 3 if many else 12)
        if first.note:
            _say(f"  Note: {first.note}")
        if len(part.changes) > 1:
            _say(f"  and {len(part.changes) - 1} that belong to it:")
            for change in part.changes[1:4]:
                _say(f"  | {change.sha[:7]} {visible(change.subject)}")
        decided = release.answers.sections.get(first.sha)
        found = decided or _suggested(release, part.changes)
        if found is not None:
            proposed[first.sha] = found
            _say(f"  {'You said' if decided else 'Suggestion'}: {_letter(found)}")
    _say("")
    for key, (_, name) in _KINDS.items():
        _say(f"    {key} = {name}")
    left = {p.changes[0].sha: n for n, p in enumerate(asked, start=1)}
    inside = {p.changes[0].sha: [c.sha for c in p.changes] for p in asked}
    if many:
        _say('  Type a number and a letter for each, such as "1n 2x", or one letter for all that '
             'are left.')  # fmt: skip
        if proposed:
            _say('  Type "ok" to agree with the suggestions that are left.')
    while left:
        reply = str(typer.prompt("  What are they?" if many else "  What is it?")).casefold()
        chosen = _kinds(reply.replace(",", " ").split(), left, proposed if many else {})
        if chosen is None:
            _say(f"  Please type one of: {', '.join(_KINDS)}{', with a number' if many else ''}")
            continue
        answers = review.release.answers
        every = {sha: section for first, section in chosen.items() for sha in inside[first]}
        review.save(answers.model_copy(update={"sections": {**answers.sections, **every}}))
        left = {sha: n for sha, n in left.items() if sha not in chosen}
        if left and chosen:
            _say(f"  Still open: {', '.join(map(str, left.values()))}")


def _kinds(
    parts: list[str], left: dict[str, int], proposed: dict[str, Section]
) -> dict[str, Section] | None:  # fmt: skip
    """What the reply says about each change. ``None`` if a part of it is not clear."""
    if parts == ["ok"] and proposed:
        return {sha: proposed[sha] for sha in left if sha in proposed}
    found = [_ONE_KIND.fullmatch(p) for p in parts]
    if not parts or not all(m and m[2] in _KINDS for m in found):
        return None
    numbers = {n: sha for sha, n in left.items()}
    chosen: dict[str, Section] = {}
    for match in (m for m in found if m):
        section = _KINDS[match[2]][0]
        if match[1] is None:
            chosen = {**dict.fromkeys(left, section), **chosen}
        elif int(match[1]) in numbers:
            chosen[numbers[int(match[1])]] = section
        else:
            return None
    return chosen


def _letter(section: Section) -> str:
    return next((f"{k} = {name}" for k, (s, name) in _KINDS.items() if s is section), "")


def _suggested(release: Release, changes: Sequence[Change]) -> Section | None:
    """An agent's suggestion if there is one, else the hint from the messages."""
    entry = next((e for e in release.wording.entries if changes[0].sha in e.commits), None)
    return entry.section if entry else suggested(changes)


def _internal(review: Review, shas: Sequence[str]) -> None:
    answers = review.release.answers
    sections = {**answers.sections, **dict.fromkeys(shas, Section.INTERNAL)}
    review.save(answers.model_copy(update={"sections": sections}))


def _message(message: str, limit: int = 12) -> None:
    lines = [visible(line) for line in message.strip().splitlines()] or ["(no message)"]
    for line in lines[:limit]:
        _say(f"  | {line}")
    if len(lines) > limit:
        _say(f"  | ... {len(lines) - limit} more lines")


@dataclass(frozen=True, slots=True)
class _Line:
    """A sentence to agree with, or commits without one."""

    section: Section
    commits: tuple[str, ...]
    text: str | None


def _lines(release: Release, again: bool) -> list[_Line]:
    found = []
    for entry in release.proposals():
        confirmed = release.confirmed(entry)
        if confirmed is None or again:
            found.append(_Line(entry.section, entry.commits, (confirmed or entry).text))
    agreed = set(release.answers.left_out)
    for part in release.unwritten():
        shas = tuple(c.sha for c in part.changes)
        if again or not set(shas) <= agreed:
            found.append(_Line(part.section, shas, None))
    return found


def _wording(review: Review, again: bool) -> None:
    """All sentences in one question. A number changes one of them, and the numbers stay."""
    lines = dict(enumerate(_lines(review.release, again), start=1))
    if not lines:
        return
    _show_lines(review.release, lines)
    while lines:
        _say("\n  Press Enter to agree with all of this, or type a number to see its full messages "
             "and change it.")  # fmt: skip
        reply = str(typer.prompt("  Right for your readers?", default="", show_default=False))
        reply = reply.strip()
        if reply.isdecimal() and int(reply) in lines:
            number = int(reply)
            changed = _change(review, lines[number])
            if changed is None:
                del lines[number]
                _say(f"  {number} is internal now.")
            else:
                lines[number] = changed
                _say(f"  {number}. {visible(changed.text or '')}")
        elif reply:
            _say(f"  Please press Enter, or type a number from 1 to {max(lines)}.")
        elif _agree(review, lines):
            return


def _show_lines(release: Release, lines: Mapping[int, _Line]) -> None:
    section: Section | None = None
    left_out = False
    for number, line in lines.items():
        if line.text is None and not left_out:
            left_out = True
            _say("\nLeft out of the notes, because the messages only have technical words. Type a "
                 "number to write a sentence:")  # fmt: skip
        elif line.text is not None and line.section is not section:
            section = line.section
            _say(f"\n{_name(section).capitalize()}:")
        changes = [release.evidence.change(sha) for sha in line.commits]
        if line.text is not None:
            _say(f"  {number}. {visible(line.text)}")
            _say(f"     from {', '.join(c.sha[:7] for c in changes[:8])}"
                 + (f" and {len(changes) - 8} more" if len(changes) > 8 else ""))  # fmt: skip
        else:
            more = f" and {len(changes) - 1} more" if len(changes) > 1 else ""
            _say(f"  {number}. {changes[0].sha[:7]} {visible(changes[0].subject)}{more}")


def _name(section: Section) -> str:
    return next(n for s, n in _KINDS.values() if s is section)


def _agree(review: Review, lines: Mapping[int, _Line]) -> bool:
    """Keep every sentence shown, after asking about words that their commits do not support."""
    doubtful = False
    for number, line in lines.items():
        found = review.check(line.text, line.commits) if line.text is not None else []
        for problem in found:
            _say(f"  {number}: {'Not possible' if problem.strict else 'Check'}: {problem.message}")
        if any(p.strict for p in found):
            _say(f"  Type {number} to change it.")
            return False
        doubtful |= bool(found)
    if doubtful and not typer.confirm("  Are these true, and right for your readers?"):
        return False
    answers = review.release.answers
    shown = {sha for line in lines.values() for sha in line.commits}
    entries = [e for e in answers.entries if not shown & set(e.commits)]
    entries += [Entry(section=x.section, text=x.text, commits=x.commits)
                for x in lines.values() if x.text is not None]  # fmt: skip
    untold = [s for x in lines.values() if x.text is None for s in x.commits]
    left_out = [*answers.left_out, *untold]
    review.save(answers.model_copy(update={
        "entries": tuple(entries), "left_out": tuple(dict.fromkeys(left_out)),
    }))  # fmt: skip
    return True


def _change(review: Review, line: _Line) -> _Line | None:
    """The new sentence, or ``None`` if the commits are internal."""
    for sha in line.commits:
        _say(f"\n  {sha[:7]}")
        _message(review.release.evidence.change(sha).message)
    internal = line.section is not Section.BREAKING
    text = _sentence(review, line.text, line.commits, internal=internal)
    if text is None:
        _internal(review, line.commits)
        return None
    answers = review.release.answers
    others = [e for e in answers.entries if not set(e.commits) & set(line.commits)]
    new = Entry(section=line.section, text=text, commits=line.commits)
    left_out = tuple(s for s in answers.left_out if s not in line.commits)
    review.save(answers.model_copy(update={"entries": (*others, new), "left_out": left_out}))
    return replace(line, text=text)


def _sentence(
    review: Review, proposal: str | None, commits: tuple[str, ...], *, internal: bool = False,
    question: str = "  Your sentence", overall: bool = False,
) -> str | None:  # fmt: skip
    """A sentence the developer stands behind, or ``None`` for an internal change."""
    if proposal is not None:
        _say(f"  Proposed: {visible(proposal)}")
        _say("  Press Enter to accept it, or type your own sentence"
             + (', or "internal" to leave it out of the notes.' if internal else "."))  # fmt: skip
    elif internal:
        _say('  Type a sentence, or "internal" if readers will not notice the change.')
    while True:
        text = str(typer.prompt(question, default="", show_default=False)).strip()
        if internal and text.casefold() == "internal":
            return None
        text = text or (proposal or "")
        if not text:
            continue
        if len(text) > 600:
            _say("  That is too long. Use at most 600 characters.")
            continue
        problems = review.check(text, commits, overall=overall)
        strict = [p for p in problems if p.strict]
        for problem in problems:
            _say(f"  {'Not possible' if problem.strict else 'Check'}: {problem.message}")
        if strict:
            continue
        if not problems or typer.confirm("  Is this true, and right for your readers?"):
            return text


def _switched(review: Review, again: bool) -> None:
    flagged = switched_off(review.release)
    answers = review.release.answers
    if not flagged or (answers.switched is not None and not again):
        return
    _say("\nThe messages say that this is off by default:")
    for change in flagged:
        _say(f'  {change.sha[:7]} {visible(change.subject)}: "{off_by_default(change)}"')
    reply = _choose("  Is it switched on for your readers? on / off / unknown",
                    ("on", "off", "unknown"))  # fmt: skip
    review.save(answers.model_copy(update={"switched": reply}))


def _facts(review: Review, again: bool) -> None:
    """Questions that git cannot answer. The reader is told only what is typed here."""
    release = review.release
    readers = release.evidence.audience is not Audience.DEVELOPER
    breaking = any(e.section is Section.BREAKING for e in release.proposals())
    if readers and (again or release.answers.impact is None):
        _say("\nWho is affected by these changes, and how?")
        _reply(review, "impact", proposal=release.wording.impact, none=False, leave_out=True)
    if (readers or breaking) and (again or release.answers.action is None):
        _say("\nDoes anyone need to do anything, and by when?")
        if breaking:
            _say("  This release has a breaking change.")
        _reply(review, "action", none=True, leave_out=False)
    if release.proposals() and (again or release.answers.availability is None):
        _say("\nIs this release live for its readers? Commits cannot show this.")
        for key, (_, name) in _WHERE.items():
            _say(f"    {key} = {name}")
        answer = _WHERE[_choose("  Your answer", tuple(_WHERE))][0]
        answers = review.release.answers
        review.save(answers.model_copy(update={"availability": answer}))
    if again or review.release.answers.known_issues is None:
        _say("\nAre there any known issues?")
        _reply(review, "known_issues", none=True, leave_out=True)


def _reply(
    review: Review, name: str, *, none: bool, leave_out: bool, proposal: str | None = None
) -> None:
    """Text, "none", or "skip". There is no default, so an empty answer decides nothing."""
    words = ['type a sentence', *(['"none"'] if none else []),
             *(['"skip" to leave this part out'] if leave_out else [])]  # fmt: skip
    _say(f"  Please {', or '.join(words)}.")
    if none:
        _say('  Say "none" only if you have checked.')
    current: Reply | None = getattr(review.release.answers, name)
    if current is not None and current.state == "text":
        proposal = current.text
    text = _sentence(review, proposal, _shown(review), question="  Your answer") or ""
    word = text.casefold().rstrip(".")
    if none and word == "none":
        if name == "action" and any(
            e.section is Section.BREAKING for e in review.release.proposals()
        ):
            typer.confirm("  There is a breaking change. Is it certain that nobody needs to act?",
                          abort=True)  # fmt: skip
        reply = Reply(state="none")
    elif leave_out and word == "skip":
        reply = Reply(state="left_out")
    else:
        reply = Reply(state="text", text=text)
    review.save(review.release.answers.model_copy(update={name: reply}))


def _shown(review: Review) -> tuple[str, ...]:
    return tuple(sha for e in review.release.proposals() for sha in e.commits)


def _opening(review: Review, again: bool) -> None:
    answers, wording = review.release.answers, review.release.wording
    if again or answers.title is None:
        _say("\nTitle")
        proposal = answers.title or wording.title or render.default_title(review.release)
        title = _sentence(review, proposal, _shown(review), question="  Title", overall=True)
        review.save(answers.model_copy(update={"title": title}))
    if again or review.release.answers.summary is None:
        _say("\nSummary")
        answers = review.release.answers
        proposal = answers.summary or wording.summary or render.default_summary(review.release)
        summary = _sentence(review, proposal, _shown(review), question="  Summary", overall=True)
        review.save(answers.model_copy(update={"summary": summary}))


def _left_out(release: Release) -> None:
    """Nothing is dropped silently: say what the notes do not mention."""
    counts = Counter(release.placed.values())
    hidden = [f"{counts[s]} {s}" for s in Section if s not in VISIBLE and counts[s]]
    technical = sum(len(p.changes) for p in release.unwritten())
    hidden += [f"{technical} with only technical wording"] if technical else []
    if hidden and release.evidence.audience is not Audience.DEVELOPER:
        _say(f"Commits that the notes do not describe: {', '.join(hidden)}. They are all in "
             "technical-changelog.md and release-notes.json.")  # fmt: skip


def list_releases(desk: ReleaseDesk) -> None:
    for release in desk.list():
        evidence = release.evidence
        state = "approved" if release.approved else f"draft, {len(release.questions())} questions"
        label = f"  {visible(evidence.label)}" if evidence.label else ""
        _say(f"{evidence.run_id}  {evidence.audience}  {state}{label}")

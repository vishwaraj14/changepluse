"""``changepulse release``: the questions asked in the terminal.

Approval and consent need a person at a terminal. Neither has a flag that skips the question.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable

import typer

from changepulse.core.release import DRAFT, Release, ReleaseDesk, Review
from changepulse.core.release_model import VISIBLE, Audience, Entry, ReleaseHost, Reply, Section
from changepulse.reports import release as render
from changepulse.security.redact import visible

_KINDS = {
    "n": (Section.FEATURES, "new feature"),
    "i": (Section.IMPROVEMENTS, "improvement"),
    "f": (Section.FIXES, "bug fix"),
    "b": (Section.BREAKING, "breaking change"),
    "x": (Section.INTERNAL, "internal, readers will not notice"),
}

SHARING = """\
Share this release's commit messages with an AI host?

- AI host: {host}. AI provider: {provider}, unless you set up {host} to use another one.
- The host will receive the full messages of {count} commits. Text that looks like a secret is
  removed, but messages can still hold private information. ChangePulse sends no source code.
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
    _say(f"Draft {run_id}: {len(evidence.changes)} commits after {visible(evidence.base)}, up to "
         f"and including {visible(evidence.head)}")  # fmt: skip
    _say("  " + ", ".join(f"{kind}: {n}" for kind, n in kinds.items()))
    _say(f"  {release.folder / DRAFT}")
    _say(f"Questions to answer: {len(release.questions())}")
    _say("Next:")
    _say(f"  changepulse release --approve {run_id}   answer the questions and approve")
    _say(f"  changepulse release --share {run_id}     optional: let your AI host reword it")


def ask_to_share(desk: ReleaseDesk, run_id: str, host: ReleaseHost) -> None:
    release = desk.get(run_id)
    if release.shared_with is host:
        _say(f"Already allowed for this release and {host.label}.")
        return
    _say(SHARING.format(count=len(release.evidence.changes), run_id=run_id, host=host.label,
                        provider=host.provider))  # fmt: skip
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
    for notice in review.release.evidence.notices:
        answers = review.release.answers
        if notice.code in answers.acknowledged:
            continue
        _say(f"Notice: {notice.message}")
        if notice.commits:
            more = f" and {len(notice.commits) - 10} more" if len(notice.commits) > 10 else ""
            _say(f"  Commits: {', '.join(s[:7] for s in notice.commits[:10])}{more}")
        typer.confirm("Have you read this, and is the release still right?", abort=True)
        codes = (*answers.acknowledged, notice.code)
        review.save(answers.model_copy(update={"acknowledged": codes}))


def _classify(review: Review, again: bool) -> None:
    release = review.release
    for change in release.evidence.changes:
        decided = release.answers.sections.get(change.sha)
        if release.section(change) is not Section.UNCLASSIFIED and not (again and decided):
            continue
        _say(f"\n{change.sha[:7]} by {visible(change.author)}")
        _message(change.message)
        if change.note:
            _say(f"  Note: {change.note}")
        if decided is None:
            _say("  Its message does not say what kind of change this is.")
        else:
            _say(f"  You said: {next(n for s, n in _KINDS.values() if s is decided)}")
        for key, (_, name) in _KINDS.items():
            _say(f"    {key} = {name}")
        suggested = _suggested(release, change.sha)
        hint = next((k for k, (s, _) in _KINDS.items() if s is suggested), "")
        if hint and decided is None:
            _say(f"  Suggestion from the wording: {hint}")
        choice = _choose("  What is it?", tuple(_KINDS))
        _classified(review, change.sha, _KINDS[choice][0])


def _suggested(release: Release, sha: str) -> Section | None:
    """An agent's suggestion if there is one, else the hint from the message."""
    entry = next((e for e in release.wording.entries if sha in e.commits), None)
    return entry.section if entry else release.evidence.change(sha).suggested


def _classified(review: Review, sha: str, section: Section) -> None:
    answers = review.release.answers
    review.save(answers.model_copy(update={"sections": {**answers.sections, sha: section}}))


def _message(message: str) -> None:
    lines = [visible(line) for line in message.strip().splitlines()] or ["(no message)"]
    for line in lines[:12]:
        _say(f"  | {line}")
    if len(lines) > 12:
        _say(f"  | ... {len(lines) - 12} more lines")


def _wording(review: Review, again: bool) -> None:
    for entry in review.release.proposals():
        confirmed = review.release.confirmed(entry)
        if confirmed is not None and not again:
            continue
        changes = [review.release.evidence.change(sha) for sha in entry.commits]
        name = next(n for s, n in _KINDS.values() if s is entry.section)
        _say(f"\n{name.capitalize()}: {', '.join(c.sha[:7] for c in changes)}")
        for change in changes:
            _message(change.message)
        internal = entry.section is not Section.BREAKING
        text = _sentence(review, (confirmed or entry).text, entry.commits, internal=internal)
        if text is None:
            for change in changes:
                _classified(review, change.sha, Section.INTERNAL)
            continue
        answers = review.release.answers
        others = [e for e in answers.entries if not set(e.commits) & set(entry.commits)]
        new = Entry(section=entry.section, text=text, commits=entry.commits)
        review.save(answers.model_copy(update={"entries": (*others, new)}))


def _sentence(
    review: Review, proposal: str | None, commits: tuple[str, ...], *, internal: bool = False,
    question: str = "  Your sentence", overall: bool = False,
) -> str | None:  # fmt: skip
    """A sentence the developer stands behind, or ``None`` for an internal change."""
    if proposal is not None:
        _say(f"  Proposed: {visible(proposal)}")
        _say("  Press Enter to accept it, or type your own sentence"
             + (', or "internal" to leave it out of the notes.' if internal else "."))  # fmt: skip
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
    counts = Counter(release.section(c) for c in release.evidence.changes)
    hidden = [f"{counts[s]} {s}" for s in Section if s not in VISIBLE and counts[s]]
    if hidden and release.evidence.audience is not Audience.DEVELOPER:
        _say(f"Not described in the notes: {', '.join(hidden)} commits. They are all in "
             "technical-changelog.md and release-notes.json.")  # fmt: skip


def list_releases(desk: ReleaseDesk) -> None:
    for release in desk.list():
        evidence = release.evidence
        state = "approved" if release.approved else f"draft, {len(release.questions())} questions"
        label = f"  {visible(evidence.label)}" if evidence.label else ""
        _say(f"{evidence.run_id}  {evidence.audience}  {state}{label}")

"""Rendering a release: the draft, the notes, the technical changelog and the JSON."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from changeplus import __version__
from changeplus.analysis.grouping import words
from changeplus.analysis.related_tests import is_test
from changeplus.core.release_check import CONCISE_LIMIT, check_text
from changeplus.core.release_items import by_sha, topic_title
from changeplus.core.release_model import (
    VISIBLE,
    Audience,
    Availability,
    Change,
    Entry,
    Evidence,
    Item,
    Reply,
    Section,
    Tone,
)
from changeplus.core.release_status import off_by_default, says_off, status_of
from changeplus.reports.persist import to_json
from changeplus.reports.snapshot import escape

if TYPE_CHECKING:
    from changeplus.core.release import Part, Release

_HEADINGS = {
    Section.BREAKING: "Important changes",
    Section.FEATURES: "What's new",
    Section.IMPROVEMENTS: "Improvements",
    Section.FIXES: "Bug fixes",
}
_TECHNICAL = {
    Section.BREAKING: "Breaking changes (declared or confirmed by a developer)",
    Section.FEATURES: "Features",
    Section.IMPROVEMENTS: "Improvements",
    Section.FIXES: "Fixes",
    Section.INTERNAL: "Documentation and maintenance",
    Section.REVERTED: "Reverted within this release",
    Section.MERGES: "Merges",
    Section.UNCLASSIFIED: "Not classified",
}
_COUNTED = {
    Section.BREAKING: ("important change", "important changes"),
    Section.FEATURES: ("new feature", "new features"),
    Section.IMPROVEMENTS: ("improvement", "improvements"),
    Section.FIXES: ("bug fix", "bug fixes"),
}
_INTRO = {
    Tone.PROFESSIONAL: "This release includes {}.",
    Tone.FRIENDLY: "Here's what's in this release: {}.",
    Tone.FORMAL: "This release comprises {}.",
    Tone.CONCISE: "In this release: {}.",
}
_NO_ACTION = {
    Tone.PROFESSIONAL: "No action is required.",
    Tone.FRIENDLY: "You don't need to do anything.",
    Tone.FORMAL: "No action is required.",
    Tone.CONCISE: "None.",
}
_NO_ISSUES = {
    Tone.PROFESSIONAL: "The team has reported no known issues for this release.",
    Tone.FRIENDLY: "The team hasn't reported any known issues for this release.",
    Tone.FORMAL: "The team has reported no known issues for this release.",
    Tone.CONCISE: "None reported by the team.",
}


def own_words(change: Change) -> str:
    """The author's description as a sentence. The starting point when no agent is used."""
    text = " ".join(change.breaking.split()) if change.breaking else change.description.strip()
    text = "".join(c if c.isprintable() else " " for c in text)[:500] or "(no commit message)"
    return text[0].upper() + text[1:] + ("" if text[-1] in ".!?)" else ".")


_ASIDE = re.compile(r"\b(tests?|refactor\w*|migrations?|temporary)\b", re.I)
"""Work that supports a change. It is told only if there is nothing better to tell."""

_HIGHLIGHTS, _HIGHLIGHT = 3, 160  # for one item, and the characters of each


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def _lower(text: str) -> str:
    """Without the capital of a sentence, but ``PDF`` and ``PriceList`` stay as they are."""
    first = text.split(" ", 1)[0]
    return text if first[1:] != first[1:].lower() or len(first) < 2 else text[0].lower() + text[1:]


def item_title(release: Release, item: Item, changes: Sequence[Change]) -> str:
    """The name of what the commits are about, in their authors' words."""
    known = by_sha(release.evidence)
    if item.topic is not None and len(item.commits) > 1:
        return topic_title(item.topic, [known[s].description for s in item.commits])
    return _cut(own_words(changes[0]).rstrip("."), 90)


def own_text(release: Release, part: Part) -> str | None:
    """A sentence for the notes made only from the authors' words. ``None`` if these are too
    technical for the readers."""
    evidence = release.evidence

    def trouble(change: Change) -> int:
        found = check_text(own_words(change), [change.message], audience=evidence.audience,
                           tone=Tone.PROFESSIONAL, paths=change.files)  # fmt: skip
        doubtful = bool(found) or _ASIDE.search(change.description) is not None
        return 2 if any(p.strict for p in found) else int(doubtful)

    if len(part.changes) == 1 and part.section is Section.BREAKING:
        return own_words(part.changes[0])  # never left out
    rated = [(trouble(c), c) for c in part.changes]
    usable = [c for t, c in rated if t == 0] or [c for t, c in rated if t == 1]
    if not usable:
        return None
    if len(part.changes) == 1:
        return own_words(usable[0])
    # The start of the work, then what changed most. The rest is in the technical changelog.
    first, rest = usable[0], sorted(usable[1:], key=lambda c: -len(c.files))
    chosen: list[Change] = []
    for change in (first, *rest):
        said = words(change.description)
        if all(2 * len(said & words(c.description)) < len(said | words(c.description))
               for c in chosen):  # fmt: skip
            chosen.append(change)
    chosen = chosen[: 1 if evidence.tone is Tone.CONCISE else _HIGHLIGHTS]
    chosen.sort(key=part.changes.index)
    told = [own_words(c).rstrip(".") for c in chosen]
    title = item_title(release, part.item, part.changes) if part.item.topic else None
    if title and any(p.strict for p in check_text(title, [title], audience=evidence.audience,
                                                  tone=evidence.tone)):  # fmt: skip
        title = None
    room = CONCISE_LIMIT - len(title or "") - 4 if evidence.tone is Tone.CONCISE else _HIGHLIGHT
    listed = "; ".join(_cut(t if n == 0 and not title else _lower(t), room)
                       for n, t in enumerate(told))  # fmt: skip
    return f"{title}: {listed}." if title else f"{listed}."


def span(evidence: Evidence) -> str:
    """Which commits the release has, in words."""
    head = f"`{evidence.head_sha[:10]}` ({escape(evidence.head)})"
    chosen = evidence.selection
    if chosen is not None:
        return (f"Commits with a {chosen.date_field} date from {chosen.since} to {chosen.until}, "
                f"both included, in the timezone {escape(chosen.timezone)}, that are part of "
                f"{head}.")  # fmt: skip
    return (f"After `{(evidence.base_sha or '')[:10]}` ({escape(evidence.base or '')}), up to and "
            f"including {head}.")  # fmt: skip


def _listed(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"


def _count(number: int, words: tuple[str, str]) -> str:
    return f"{number} {words[number != 1]}"


def default_title(release: Release) -> str:
    evidence = release.evidence
    return f"{evidence.repository} {evidence.label or 'update'}"


def default_summary(release: Release) -> str:
    """Counts, and whether anyone must act. Nothing that git or the developer did not say."""
    counts = Counter(e.section for e in release.proposals())
    parts = [_count(counts[s], _COUNTED[s]) for s in VISIBLE if counts[s]]
    text = _INTRO[release.evidence.tone].format(_listed(parts or ["internal changes only"]))
    if release.answers.action is not None and release.answers.action.state == "text":
        text += " Some readers need to take action."
    return text


def _entries(release: Release, section: Section) -> list[Entry]:
    return [release.confirmed(e) or e for e in release.proposals() if e.section is section]


def _part_of(release: Release, entry: Entry) -> Part:
    return next(p for p in release.parts if entry.commits[0] in {c.sha for c in p.changes})


def _bold(text: str) -> str:
    """``Name: what changed`` with the name in bold."""
    name, colon, rest = text.partition(": ")
    return f"**{escape(name)}:** {escape(rest)}" if colon and len(name) <= 40 else escape(text)


def _hidden(release: Release, section: Section) -> list[Change]:
    return [c for c in release.evidence.changes if release.section(c) is section]


def _title(release: Release) -> str:
    return release.answers.title or release.wording.title or default_title(release)


def _summary(release: Release) -> str:
    return release.answers.summary or release.wording.summary or default_summary(release)


def _reply(reply: Reply | None, none: str) -> str | None:
    if reply is None or reply.state == "left_out":
        return None
    return none if reply.state == "none" else reply.text


def final_texts(release: Release) -> list[str]:
    """Every sentence that came from an agent, a commit or the developer."""
    replies = (release.answers.impact, release.answers.action, release.answers.known_issues)
    return [
        _title(release), _summary(release),
        *(e.text for s in VISIBLE for e in _entries(release, s)),
        *(r.text for r in replies if r is not None and r.text),
    ]  # fmt: skip


# -- the notes ------------------------------------------------------------------------


def _internal_line(release: Release) -> str | None:
    evidence = release.evidence
    placed = list(release.placed.values())
    internal = placed.count(Section.INTERNAL)
    undescribed = sum(len(p.changes) for p in release.unwritten())
    undescribed += placed.count(Section.UNCLASSIFIED)
    if not internal and not undescribed:
        return None
    if evidence.audience is Audience.CUSTOMER:
        return "This release also includes behind-the-scenes work."
    parts = [_count(internal, ("internal change", "internal changes"))] if internal else []
    if undescribed:
        parts.append(_count(undescribed, ("other change", "other changes"))
                     + " described only in the technical changelog")  # fmt: skip
    return f"This release also includes {_listed(parts)}."


_LIVE = {
    Availability.NOT_DEPLOYED: "These changes are not live yet.",
    Availability.DEPLOYED: "The team has confirmed that these changes are live.",
    Availability.VERIFIED: "The team has confirmed that these changes are live and checked that "
                           "they work.",
}  # fmt: skip
_NOT_CONFIRMED = "It is not confirmed whether these changes are live yet."
_SWITCHED = {
    "on": None,
    "off": "It is not switched on yet.",
    "unknown": "It is not confirmed whether it is switched on.",
}


def _switch_note(release: Release, entry: Entry) -> str:
    known = by_sha(release.evidence)
    if not any(off_by_default(known[s]) for s in entry.commits):
        return ""
    text = _SWITCHED[release.answers.switched or "unknown"]
    if text is None:
        return ""
    said = "" if says_off(entry.text) else "Off by default. "
    return f" *{said}{text}*"


_STATES = {
    "implemented": "Implemented in code", "configured": "Configuration changed",
    "disabled_by_default": "Disabled by default", "deployed": "Deployed",
    "production_verified": "Verified in production",
}  # fmt: skip


def _some(texts: Sequence[str], limit: int = 5) -> str:
    more = f" and {len(texts) - limit} more" if len(texts) > limit else ""
    return ", ".join(texts[:limit]) + more


def item_facts(release: Release, item: Item) -> list[str]:
    """The evidence of one item as Markdown list lines."""
    known = by_sha(release.evidence)
    changes = [known[s] for s in item.commits]
    code = [c for c in release.evidence.code if c.sha in item.commits]
    files = list(dict.fromkeys(p for c in changes for p in c.files))
    names = list(dict.fromkeys(s.name for c in code for s in c.symbols if not is_test(s.path)))
    tests = list(dict.fromkeys(t.path for c in code for t in c.tests))
    tests += [p for p in files if is_test(p) and p not in tests]
    lines = [f"Commits: {', '.join(f'`{s[:10]}`' for s in item.commits)}"]
    if files:
        lines.append(f"Files ({len(files)}): {_some([escape(p) for p in files])}")
    if names:
        lines.append(f"Functions and classes ({len(names)}): {_some([escape(n) for n in names])}")
    if tests:
        lines.append(f"Tests ({len(tests)}): {_some([escape(p) for p in tests])}")
    if len(item.commits) > 1:
        why = list(dict.fromkeys(x.text for x in item.connections))
        shown = "; ".join(escape(t) for t in why[:3])
        lines.append(f"Together because: {shown or 'of code that ChangePlus may no longer read'}")
    return lines


def _states(release: Release, item: Item, *, only: Sequence[str] = tuple(_STATES)) -> str:
    known = by_sha(release.evidence)
    states = status_of([known[s] for s in item.commits], release.answers)
    return "; ".join(f"{_STATES[s.name]}: {s.value}" for s in states if s.name in only)


def _technical_part(release: Release, part: Part, entry: Entry) -> str:
    title = item_title(release, part.item, part.changes)
    text = entry.text.removeprefix(f"{title}: ")
    lines = [f"### {escape(title)}", ""]
    if text.rstrip(".") != title:
        lines += [escape(text[0].upper() + text[1:]), ""]
    lines += [f"- {fact}" for fact in item_facts(release, part.item)]
    lines.append(f"- Status: {_states(release, part.item)}")
    return "\n".join(lines)


def _groups(release: Release) -> list[str]:
    """What belongs together, with the reason. The commits themselves are listed after it."""
    several = [i for i in release.items if len(i.commits) > 1]
    if not several:
        return []
    known = by_sha(release.evidence)
    placed = release.placed
    lines = ["", "## Related changes", "", "Commits that belong together. Each commit is listed "
             "once more below, with its author."]  # fmt: skip
    for item in several:
        changes = [known[s] for s in item.commits]
        told = [c for c in changes if placed[c.sha] in VISIBLE] or changes
        lines += ["", f"### {escape(item_title(release, item, told))}", ""]
        lines += [f"- {fact}" for fact in item_facts(release, item)]
        lines.append(f"- Status: {_states(release, item)}")
    return lines


def notes(release: Release) -> str:
    """The shareable notes. The developer version is the technical changelog."""
    evidence, answers = release.evidence, release.answers
    tone = evidence.tone
    action = _reply(answers.action, _NO_ACTION[tone])
    issues = _reply(answers.known_issues, _NO_ISSUES[tone])
    closing = [("Action required", action), ("Known issues", issues)]
    if evidence.audience is Audience.DEVELOPER:
        body = technical_changelog(release)
        return body + "".join(f"\n## {h}\n\n{escape(t)}\n" for h, t in closing if t)

    if evidence.audience is Audience.TECHNICAL:
        texts = {s: [_technical_part(release, _part_of(release, e), e)
                     for e in _entries(release, s)] for s in VISIBLE}  # fmt: skip
        changes = [(_HEADINGS[s], "\n\n".join(texts[s])) for s in VISIBLE]
    else:
        changes = [
            (_HEADINGS[s], "\n".join(f"- {_bold(e.text)}{_switch_note(release, e)}"
                                     for e in _entries(release, s)))
            for s in VISIBLE
        ]  # fmt: skip
    live = _NOT_CONFIRMED
    if answers.availability is not None:
        live = _LIVE.get(answers.availability, _NOT_CONFIRMED)
    impact = [("Impact", escape(_reply(answers.impact, "") or ""))]
    acting = [(heading, escape(text or "")) for heading, text in closing]
    order = (
        [*impact, *acting[:1], *changes, *acting[1:]]
        if evidence.audience is Audience.BUSINESS
        else [*changes, *impact, *acting]
    )
    if any(text for _, text in changes):
        order.append(("Availability", live))
    lines = [f"# {escape(_title(release))}", "", escape(_summary(release))]
    for heading, text in order:
        if text:
            lines += ["", f"## {heading}", "", text]
    internal = _internal_line(release)
    if internal:
        lines += ["", f"*{internal}*"]
    return "\n".join(lines) + "\n"


def draft(release: Release) -> str:
    """The notes so far, and every question that is still open."""
    questions = release.open_questions()
    run_id = release.evidence.run_id
    lines = [
        "> **DRAFT. Do not share.** Approve it in a terminal: "
        f"`changeplus release --approve {run_id}`",
        "", notes(release).rstrip("\n"), "", "---", "", "## Questions for the developer", "",
        *(line for n, q in enumerate(questions, start=1)
          for line in (f"{n}. {escape(q.text)}", *(f"   - {escape(x)}" for x in q.lines))),
    ]  # fmt: skip
    if not questions:
        lines.append("None. The draft is ready for approval.")
    return "\n".join(lines) + "\n"


# -- for developers --------------------------------------------------------------------


def technical_changelog(release: Release) -> str:
    """Every commit of the range exactly once, whatever the notes say."""
    evidence = release.evidence
    title = f"{evidence.repository} {evidence.label or ''}".strip()
    lines = [f"# Technical changelog: {escape(title)}", "", span(evidence)]
    lines += _groups(release)
    listed = 0
    for section, heading in _TECHNICAL.items():
        changes = _hidden(release, section)
        if not changes:
            continue
        lines += ["", f"## {heading}", ""]
        for change in changes:
            listed += 1
            scope = f"**{escape(change.scope)}:** " if change.scope else ""
            text = escape(change.description) or "(no commit message)"
            facts = [escape(change.author) or "unknown author"]
            if change.breaking and change.breaking != change.description:
                facts.append(escape(change.breaking))
            if change.note:
                facts.append(escape(change.note))
            if change.sha in release.answers.sections:
                facts.append("classified by the developer")
            if change.related:
                facts.append("see " + ", ".join(f"`{s[:10]}`" for s in change.related))
            lines.append(f"- {scope}{text} (`{change.sha[:10]}`) · {' · '.join(facts)}")
    people = dict.fromkeys(
        name for c in evidence.changes for name in (c.author, *c.co_authors) if name
    )
    lines += ["", "## Contributors", "", ", ".join(escape(p) for p in people) or "unknown"]
    if evidence.notices:
        lines += ["", "## Notices", ""]
        for notice in evidence.notices:
            shas = ", ".join(f"`{s[:10]}`" for s in notice.commits[:10])
            more = f" and {len(notice.commits) - 10} more" if len(notice.commits) > 10 else ""
            affects = f" Affects {shas}{more}." if shas else ""
            lines.append(f"- {escape(notice.message)}{affects}")
    total = len(evidence.changes)
    lines += ["", "---", "", f"{total} commits in the range, {listed} listed. Changes are sorted "
              "by what their authors wrote, which does not prove what the code does."]  # fmt: skip
    if not _hidden(release, Section.BREAKING):
        lines.append("No breaking changes were declared. That does not prove there are none.")
    return "\n".join(lines) + "\n"


# -- the final files ---------------------------------------------------------------------


def _first(texts: Sequence[str], limit: int = 10) -> dict[str, object]:
    return {"first": [_cut(t, 300) for t in texts[:limit]], "count": len(texts)}


def item_evidence(release: Release, item: Item) -> dict[str, object]:
    """One item for an agent that writes wording. Long lists are cut, with their real length."""
    full = _item_json(release, item)
    names = [str(s["name"]) for s in full["symbols"]]
    tests = [str(t["path"]) for t in full["tests"]]
    why = list(dict.fromkeys(x.text for x in item.connections))
    return {
        "id": item.id, "title": full["title"], "section": full["section"],
        "commits": full["commits"], "supporting_commits": full["supporting_commits"],
        "together_because": _first(why, 5), "files": _first(full["files"]),
        "functions_and_classes": _first(list(dict.fromkeys(names))),
        "tests": _first(list(dict.fromkeys([*tests, *full["tests_changed"]]))),
        "status": {name: s["value"] for name, s in full["status"].items()},
    }  # fmt: skip


def _item_json(release: Release, item: Item) -> dict[str, Any]:
    known = by_sha(release.evidence)
    placed = release.placed
    changes = [known[s] for s in item.commits]
    told = [c for c in changes if placed[c.sha] in (*VISIBLE, Section.UNCLASSIFIED)]
    code = [c for c in release.evidence.code if c.sha in item.commits]
    entry = next((e for e in release.proposals() if set(e.commits) & set(item.commits)), None)
    return {
        "id": item.id, "title": item_title(release, item, told or changes),
        "description": (release.confirmed(entry) or entry).text if entry else None,
        "section": placed[(told or changes)[0].sha].value,
        "commits": [c.sha for c in told],
        "supporting_commits": [c.sha for c in changes if c not in told],
        "files": list(dict.fromkeys(p for c in changes for p in c.files)),
        "symbols": [s.model_dump() for c in code for s in c.symbols],
        "tests": list({t.path: t.model_dump() for c in code for t in c.tests}.values()),
        "tests_changed": sorted({p for c in changes for p in c.files if is_test(p)}),
        "connections": [x.model_dump() for x in item.connections],
        "status": {s.name: {"value": s.value, "basis": s.basis, "evidence": s.evidence}
                   for s in status_of(changes, release.answers)},
    }  # fmt: skip


def _basis(release: Release, entry: Entry) -> str:
    if any(e.text == entry.text for e in release.wording.entries):
        return "reworded_by_agent"
    own = {own_words(release.evidence.change(sha)) for sha in entry.commits}
    part = _part_of(release, entry)
    own.add(own_text(release, replace(part, changes=tuple(
        c for c in part.changes if c.sha in entry.commits
    ))) or "")  # fmt: skip
    return "commit_message" if entry.text in own else "written_by_developer"


def _reply_json(reply: Reply | None, suggestion: str | None = None) -> dict[str, object] | None:
    if reply is None:
        return None
    agent = reply.state == "text" and reply.text == suggestion
    basis = "suggested_by_agent_confirmed_by_developer" if agent else "stated_by_developer"
    return {"answer": reply.state, "text": reply.text or None, "basis": basis}


def as_json(release: Release, approved_at: str) -> dict[str, object]:
    """Every sentence with its commits, and every commit of the range."""
    evidence, answers = release.evidence, release.answers
    entry_of = {
        sha: f"{section}/{n}"
        for section in VISIBLE
        for n, entry in enumerate(_entries(release, section))
        for sha in entry.commits
    }
    item_of = {sha: item.id for item in release.items for sha in item.commits}
    return {
        "schema_version": "1.0",
        "generator": {"name": "changeplus", "version": __version__},
        "kind": "release_notes",
        "run_id": evidence.run_id,
        "repository": evidence.repository,
        "label": evidence.label,
        "audience": evidence.audience.value,
        "tone": evidence.tone.value,
        "created_at": evidence.created_at,
        "approved_at": approved_at,
        "range": {
            "base": evidence.base, "base_sha": evidence.base_sha, "base_included": False,
            "head": evidence.head, "head_sha": evidence.head_sha, "head_included": True,
            "head_tags": list(evidence.head_tags),
            "dates": evidence.selection.model_dump() if evidence.selection else None,
        },
        "title": _title(release),
        "summary": _summary(release),
        "sections": {
            section.value: [
                {"text": e.text, "commits": list(e.commits), "basis": _basis(release, e)}
                for e in _entries(release, section)
            ]
            for section in VISIBLE
        },
        "impact": _reply_json(answers.impact, release.wording.impact),
        "action_required": _reply_json(answers.action),
        "known_issues": _reply_json(answers.known_issues),
        "items": [_item_json(release, i) for i in release.items],
        "items_made_from": evidence.source,
        "availability": {
            "answer": (answers.availability or Availability.UNKNOWN).value,
            "basis": "stated_by_developer" if answers.availability else None,
            "off_by_default_changes": answers.switched,
        },
        "commits": [
            {
                "sha": c.sha, "subject": c.subject, "author": c.author, "date": c.date,
                "section": release.section(c).value,
                "classified_by": "developer" if c.sha in answers.sections else "commit",
                "used_in": entry_of.get(c.sha), "item": item_of.get(c.sha), "breaking": c.breaking,
                "related": list(c.related), "note": c.note, "files": list(c.files),
            }
            for c in evidence.changes
        ],
        "commit_count": len(evidence.changes),
        "notices": [
            {**n.model_dump(mode="json"), "acknowledged": n.code in answers.acknowledged}
            for n in evidence.notices
        ],
    }  # fmt: skip


def final_files(release: Release, approved_at: str) -> dict[str, bytes]:
    return {
        "release-notes.md": notes(release).encode("utf-8"),
        "technical-changelog.md": technical_changelog(release).encode("utf-8"),
        "release-notes.json": to_json(as_json(release, approved_at)),
    }

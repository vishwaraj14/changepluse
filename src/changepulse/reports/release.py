"""Rendering a release: the draft, the notes, the technical changelog and the JSON."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING

from changepulse import __version__
from changepulse.core.release_model import (
    VISIBLE,
    Audience,
    Change,
    Entry,
    Reply,
    Section,
    Tone,
)
from changepulse.reports.persist import to_json
from changepulse.reports.snapshot import escape

if TYPE_CHECKING:
    from changepulse.core.release import Release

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
    internal = len(_hidden(release, Section.INTERNAL))
    if not internal:
        return None
    if release.evidence.audience is Audience.CUSTOMER:
        return "This release also includes behind-the-scenes work."
    counted = _count(internal, ("internal change", "internal changes"))
    return f"This release also includes {counted}."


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

    changes = [
        (_HEADINGS[s], "\n".join(f"- {escape(e.text)}" for e in _entries(release, s)))
        for s in VISIBLE
    ]
    impact = [("Impact", escape(_reply(answers.impact, "") or ""))]
    acting = [(heading, escape(text or "")) for heading, text in closing]
    order = (
        [*impact, *acting[:1], *changes, *acting[1:]]
        if evidence.audience is Audience.BUSINESS
        else [*changes, *impact, *acting]
    )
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
    questions = release.questions()
    run_id = release.evidence.run_id
    lines = [
        "> **DRAFT. Do not share.** Approve it in a terminal: "
        f"`changepulse release --approve {run_id}`",
        "", notes(release).rstrip("\n"), "", "---", "", "## Questions for the developer", "",
        *(f"{n}. {escape(q)}" for n, q in enumerate(questions, start=1)),
    ]  # fmt: skip
    if not questions:
        lines.append("None. The draft is ready for approval.")
    return "\n".join(lines) + "\n"


# -- for developers --------------------------------------------------------------------


def technical_changelog(release: Release) -> str:
    """Every commit of the range exactly once, whatever the notes say."""
    evidence = release.evidence
    title = f"{evidence.repository} {evidence.label or ''}".strip()
    lines = [f"# Technical changelog: {escape(title)}", "",
             f"After `{evidence.base_sha[:10]}` ({escape(evidence.base)}), up to and including "
             f"`{evidence.head_sha[:10]}` ({escape(evidence.head)})."]  # fmt: skip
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


def _basis(release: Release, entry: Entry) -> str:
    if any(e.text == entry.text for e in release.wording.entries):
        return "reworded_by_agent"
    own = {own_words(release.evidence.change(sha)) for sha in entry.commits}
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
    return {
        "schema_version": "1.0",
        "generator": {"name": "changepulse", "version": __version__},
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
        "commits": [
            {
                "sha": c.sha, "subject": c.subject, "author": c.author, "date": c.date,
                "section": release.section(c).value,
                "classified_by": "developer" if c.sha in answers.sections else "commit",
                "used_in": entry_of.get(c.sha), "breaking": c.breaking,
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

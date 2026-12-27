"""Grouped commits as Markdown and JSON, with the reason for every connection."""

from __future__ import annotations

from collections import Counter

from changepulse.analysis.grouping import Group, Link, label
from changepulse.analysis.related_tests import Confidence
from changepulse.core.activity import Activity
from changepulse.core.changes import LIMITATIONS, CommitAnalysis
from changepulse.reports.changes import (
    TESTS_NOTE,
    commit_json,
    limitations_json,
    tests_lines,
    tests_notes,
)
from changepulse.reports.snapshot import SCHEMA_VERSION, escape, plural

_LINKS_SHOWN = 8
_SYMBOLS_SHOWN = 6
_NOTE = (
    "Commits are grouped when their messages, the merge that brought them in, or the code they "
    "changed connect them. Dates, authors and shared folders are not used. Groups are suggestions: "
    "related commits can be missing, and a title only lists what the commits have in common."
)


def _limitations(result: Activity) -> dict[str, int]:
    found = Counter(r for c in result.commits for f in c.files for r in f.limitations)
    return {code: found[code] for code in LIMITATIONS if code in found}


def _link_json(result: Activity, link: Link) -> dict[str, object]:
    return {
        "commits": [result.facts[link.first].sha, result.facts[link.second].sha],
        "reasons": [
            {"code": r.code, "strong": r.strong, "message": r.text, "evidence": dict(r.details)}
            for r in link.reasons
        ],
    }


def groups_dict(result: Activity) -> dict[str, object]:
    chosen, facts = result.snapshot, result.facts
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "grouped_activity",
        "repository": chosen.repository,
        "ref": chosen.ref,
        "selection": {"text": chosen.selection.text, **chosen.selection.details}
        if chosen.selection else None,
        "note": _NOTE,
        "tests_note": TESTS_NOTE,
        "limitations": limitations_json(_limitations(result)),
        "warnings": [
            {"code": w.code, "message": w.message, "details": w.details} for w in chosen.warnings
        ],
        "groups": [
            {
                "in_common": label(facts, g),
                "commits": [facts[i].sha for i in g.members],
                "connections": [_link_json(result, link) for link in g.links],
            }
            for g in result.groups
        ],
        "not_grouped": [facts[i].sha for i in result.alone()],
        "merges": [f.sha for f in facts if f.merge],
        "commits": [
            commit_json(c, None if c.commit.is_merge else result.tests[i])
            for i, c in enumerate(result.commits)
        ],
    }  # fmt: skip


def _commit_lines(result: Activity, index: int) -> list[str]:
    item = result.commits[index]
    commit = item.commit
    facts = [f"`{commit.sha[:10]}`", escape(commit.author.name) or "unknown author",
             f"{commit.author_date.utc:%Y-%m-%d} UTC", plural(len(item.files), "file")]  # fmt: skip
    lines = [f"- **{escape(commit.subject) or '(no commit message)'}**",
             f"  {' · '.join(facts)}"]  # fmt: skip
    changed = _changed(item)
    if changed:
        lines.append(f"    - changed: {changed}")
    return [*lines, *tests_lines(result.tests[index], possible=False)]


def _changed(item: CommitAnalysis) -> str:
    names = [f"{escape(s.symbol.name)} ({s.status})" for f in item.files for s in f.symbols]
    more = f", and {len(names) - _SYMBOLS_SHOWN} more" if len(names) > _SYMBOLS_SHOWN else ""
    return ", ".join(names[:_SYMBOLS_SHOWN]) + more


def _why(result: Activity, group: Group) -> list[str]:
    strongest = sorted(group.links, key=lambda x: not any(r.strong for r in x.reasons))
    lines = ["", "Why they are together:", ""]
    for link in strongest[:_LINKS_SHOWN]:
        pair = " and ".join(f"`{result.facts[i].sha[:10]}`" for i in (link.first, link.second))
        lines.append(f"- {pair}: {escape('; '.join(r.text for r in link.reasons))}")
    if len(strongest) > _LINKS_SHOWN:
        lines.append(f"- and {plural(len(strongest) - _LINKS_SHOWN, 'more connection')}, listed "
                     "with --format json")  # fmt: skip
    return lines


def groups_markdown(result: Activity) -> str:
    chosen, alone = result.snapshot, result.alone()
    grouped = sum(len(g.members) for g in result.groups)
    merges = sum(f.merge for f in result.facts)
    about = [escape(chosen.ref), *([escape(chosen.selection.text)] if chosen.selection else [])]
    lines = [f"# Activity: {escape(chosen.repository)}", "", " · ".join(about), ""]
    if not result.commits:
        lines.append("No commits match.")
    else:
        lines.append(f"**{plural(len(result.commits), 'commit')}:** {grouped} in "
                     f"{plural(len(result.groups), 'group')}, {len(alone)} on their own"
                     + (f", {plural(merges, 'merge')} (not listed)" if merges else ""))  # fmt: skip
    for number, group in enumerate(result.groups, start=1):
        lines += ["", f"## {number}. {escape(label(result.facts, group))}", ""]
        for index in group.members:
            lines += _commit_lines(result, index)
        lines += _why(result, group)
    if alone:
        lines += ["", "## On their own", ""]
        for index in alone:
            lines += _commit_lines(result, index)
    notes = [w.message for w in chosen.warnings]
    notes += [f"{LIMITATIONS[code]} ({plural(count, 'file')})"
              for code, count in _limitations(result).items()]  # fmt: skip
    if any(t.confidence is Confidence.POSSIBLE for r in result.tests for t in r.tests):
        notes.append("Only confirmed related tests are shown. Possible ones are listed by "
                     "changepulse changes --tests, and with --format json.")  # fmt: skip
    notes += tests_notes(tuple(
        t for t, f in zip(result.tests, result.facts, strict=True) if not f.merge
    ))  # fmt: skip
    if notes:
        lines += ["", "## Please note", "", *(f"- {note}" for note in notes)]
    return "\n".join([*lines, "", "---", "", _NOTE, "", TESTS_NOTE]) + "\n"

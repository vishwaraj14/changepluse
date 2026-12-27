"""The state of the repository index, and what a search in it found."""

from __future__ import annotations

from changeplus.core.dates import format_utc
from changeplus.core.indexing import BranchState, IndexChange, IndexSearch, IndexState
from changeplus.reports.snapshot import SCHEMA_VERSION, escape, plural
from changeplus.storage.index import IndexedCommit

_SHOWN = 5
_REFRESH = "Run changeplus index to update it."


def _condition(branch: BranchState) -> str:
    if branch.gone:
        return "no longer in git"
    if branch.indexed < branch.total:
        return f"unfinished: {branch.indexed} of {branch.total} commits"
    if branch.behind is None:
        return "out of date: the history was changed"
    if branch.behind:
        return f"out of date: {plural(branch.behind, 'new commit')}"
    return "up to date"


def _missing_code(state: IndexState) -> str | None:
    count = state.totals["without_code"]
    if not count:
        return None
    what = plural(count, "commit")
    text = f"The changed functions, related tests and code connections of {what}"
    if not state.code_allowed:
        return (f"{text} are not in the index, because you have not allowed reading source "
                "code here. To add them, run changeplus init --code and changeplus index.")
    if not state.parsers:
        return (f"{text} are not in the index, because the parsers are not installed. Install "
                "changeplus-dev[code-intelligence], then run changeplus index.")  # fmt: skip
    return f"{text} are not in the index yet. {_REFRESH}"


def state_markdown(state: IndexState) -> str:
    totals = state.totals
    lines = [f"# Index: {escape(state.repository)}", ""]
    for branch in state.branches:
        here = " (checked out)" if branch.current else ""
        lines.append(f"- **{escape(branch.name)}**{here}: {plural(branch.indexed, 'commit')}, "
                     f"{_condition(branch)}")  # fmt: skip
    if not state.branches:
        lines.append("There are no commits yet.")
    parts = [
        plural(totals["commits"], "commit"), plural(totals["files"], "changed file"),
        plural(totals["symbols"], "changed symbol") + " (functions, classes and methods)",
        plural(totals["tests"], "related test"), plural(totals["groups"], "group"),
    ]  # fmt: skip
    lines += ["", f"Stored: {', '.join(parts)}."]
    missing = _missing_code(state)
    if missing:
        lines += ["", missing]
    return "\n".join(lines) + "\n"


def change_markdown(change: IndexChange) -> str:
    did = [f"{plural(change.read, 'commit')} read"]
    if change.removed:
        did.append(f"{change.removed} removed, because no indexed branch has "
                   f"{'it' if change.removed == 1 else 'them'} any more")  # fmt: skip
    how = "Made again" if change.rebuilt else "Updated"
    return state_markdown(change.state) + f"\n{how}: {', '.join(did)}.\n"


def _branch_json(branch: BranchState) -> dict[str, object]:
    return {
        "name": branch.name, "checked_out": branch.current, "up_to_date": branch.fresh,
        "indexed_commits": branch.indexed, "total_commits": branch.total,
        "indexed_to": branch.tip, "new_commits": branch.behind, "in_git": not branch.gone,
        "refreshed_at": format_utc(branch.refreshed_at),
    }  # fmt: skip


def state_dict(state: IndexState) -> dict[str, object]:
    totals = dict(state.totals)
    without = totals.pop("without_code")
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "index",
        "repository": state.repository,
        "branches": [_branch_json(b) for b in state.branches],
        "totals": totals,
        "code_allowed": state.code_allowed,
        "commits_without_code": without,
        "note": _missing_code(state),
    }


def change_dict(change: IndexChange) -> dict[str, object]:
    return {
        **state_dict(change.state), "rebuilt": change.rebuilt, "commits_read": change.read,
        "commits_removed": change.removed,
    }  # fmt: skip


def _more(count: int) -> list[str]:
    return [f"    - and {count - _SHOWN} more"] if count > _SHOWN else []


def _commit_lines(commit: IndexedCommit) -> list[str]:
    lines = [f"- **{escape(commit.subject) or '(no commit message)'}**",
             f"  `{commit.sha[:10]}` · {escape(commit.author) or 'unknown author'} · "
             f"{commit.author_date:%Y-%m-%d} UTC"]  # fmt: skip
    for file in commit.files[:_SHOWN]:
        was = f" (was {escape(file.old_path)})" if file.old_path else ""
        lines.append(f"    - {escape(file.path)}{was}{' (deleted)' if file.status == 'D' else ''}")
    lines += _more(len(commit.files))
    for symbol in commit.symbols[:_SHOWN]:
        lines.append(f"    - {escape(symbol.name)} ({symbol.status}) in {escape(symbol.path)}")
    lines += _more(len(commit.symbols))
    tests = [t.path for t in commit.tests if t.confidence == "confirmed"]
    if tests:
        more = f", and {len(tests) - _SHOWN} more" if len(tests) > _SHOWN else ""
        lines.append(f"    - related tests: {', '.join(map(escape, tests[:_SHOWN]))}{more}")
    if commit.group:
        lines.append(f"    - group: {escape(commit.group.label)} "
                     f"({plural(len(commit.group.commits), 'commit')})")  # fmt: skip
    return lines


def _notes(result: IndexSearch) -> list[str]:
    notes = [f"The index of {escape(b.name)} is {_condition(b)}. {_REFRESH}"
             for b in result.branches if not b.fresh]  # fmt: skip
    if not result.code_allowed:
        notes.append("Functions, classes and tests are not searched or shown, because you have not "
                     "allowed reading source code here.")  # fmt: skip
    elif result.without_code:
        notes.append(f"{plural(result.without_code, 'commit')} in the index had no functions and "
                     f"classes read. {_REFRESH}")  # fmt: skip
    return notes


def search_markdown(result: IndexSearch) -> str:
    lines = [f"# Search: {escape(result.repository)}", ""]
    for commit in result.commits:
        lines += _commit_lines(commit)
    if not result.commits:
        lines.append("No indexed commit matches.")
    searched = ", ".join(f"{escape(b.name)} ({plural(b.indexed, 'commit')})"
                         for b in result.branches)  # fmt: skip
    lines += ["", f"Searched the index of {searched}."]
    notes = _notes(result)
    if notes:
        lines += ["", "## Please note", "", *(f"- {n}" for n in notes)]
    return "\n".join(lines) + "\n"


def search_dict(result: IndexSearch) -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "index_search",
        "repository": result.repository,
        "text": result.text,
        "branches": [_branch_json(b) for b in result.branches],
        "notes": _notes(result),
        "commits": [
            {
                "sha": c.sha, "subject": c.subject, "author": c.author,
                "author_date": format_utc(c.author_date),
                "matching_files": [
                    {"path": f.path, "old_path": f.old_path, "status": f.status} for f in c.files
                ],
                "matching_symbols": [
                    {"path": s.path, "name": s.name, "kind": s.kind, "status": s.status}
                    for s in c.symbols
                ],
                "related_tests": [{"path": t.path, "confidence": t.confidence} for t in c.tests],
                "group": {"in_common": c.group.label, "commits": list(c.group.commits)}
                if c.group else None,
            }
            for c in result.commits
        ],
    }  # fmt: skip

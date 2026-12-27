"""Changed code as Markdown and JSON: names and line numbers, never source text."""

from __future__ import annotations

from changepulse.analysis.languages import LABELS
from changepulse.analysis.related_tests import Confidence, Related, RelatedTest
from changepulse.analysis.symbols import SymbolChange
from changepulse.analysis.syntax import Symbol
from changepulse.collectors.patches import Hunk
from changepulse.core.changes import (
    LIMITATIONS,
    ChangeAnalysis,
    CommitAnalysis,
    FileAnalysis,
    Level,
)
from changepulse.core.dates import format_utc
from changepulse.reports.snapshot import SCHEMA_VERSION, escape, file_json, file_line, plural

_FILES_SHOWN = 30
_SYMBOLS_SHOWN = 20
_TESTS_SHOWN, _REASONS_SHOWN = 5, 2
_NOTE = (
    "Functions, classes and methods come from the syntax of the files, and changed lines from git. "
    "This shows where the code changed, not what the change does or whether it is correct. A "
    "renamed function appears as removed and added."
)
TESTS_NOTE = (
    "Related tests are test files that import a changed file and use what changed in it "
    "(confirmed), or that use only its class or are only named after it (possible). They were not "
    "run. A missing test here does not prove that there is none."
)
NOT_SEARCHED = "Tests were not looked for in some commits, because their code could not be read."
LEVELS = {
    Level.METADATA.value: "file name, status and line counts from git",
    Level.DIFF.value: "also which lines changed, from git's diff",
    Level.SYNTAX.value: "also which functions, classes and methods changed, from parsing the file",
}


def _span(symbol: Symbol | None) -> list[int] | None:
    return None if symbol is None else [symbol.first_line, symbol.last_line]


def _symbol_json(change: SymbolChange) -> dict[str, object]:
    return {
        "name": change.symbol.name,
        "kind": change.symbol.kind,
        "change": change.status.value,
        "declaration_changed": change.declaration_changed,
        "lines": _span(change.new),
        "old_lines": _span(change.old),
    }


def _hunk_json(hunk: Hunk) -> dict[str, int]:
    return {"old_start": hunk.old_start, "old_count": hunk.old_count,
            "new_start": hunk.new_start, "new_count": hunk.new_count}  # fmt: skip


def _analysis_json(item: FileAnalysis) -> dict[str, object]:
    return {
        **file_json(item.file),
        "language": LABELS[item.language] if item.language else None,
        "analysis": item.level.value,
        "symbols": [_symbol_json(s) for s in item.symbols],
        "changed_places": [_hunk_json(h) for h in item.hunks],
        "places_outside_symbols": [_hunk_json(h) for h in item.outside],
        "limitations": list(item.limitations),
    }


def tests_json(related: Related) -> dict[str, object]:
    return {
        "searched": related.searched,
        "test_files_not_readable": related.unread,
        "tests": [
            {
                "path": test.path,
                "confidence": test.confidence.value,
                "changed_in_this_commit": test.changed_too,
                "found_in": "the version before this commit" if test.before else "this commit",
                "reasons": [
                    {
                        "code": r.code, "message": r.text, "path": r.path, "symbol": r.symbol,
                        "lines": list(r.lines), "import_line": r.import_line,
                        "test_functions": list(r.tests),
                    }
                    for r in test.reasons
                ],
            }
            for test in related.tests
        ],
    }  # fmt: skip


def commit_json(item: CommitAnalysis, related: Related | None = None) -> dict[str, object]:
    commit = item.commit
    return {
        "sha": commit.sha,
        "subject": commit.subject,
        "author": commit.author.name,
        "author_date": format_utc(commit.author_date.utc),
        "merge": commit.is_merge,
        "incomplete": [reason.value for reason in commit.incomplete],
        "files": [_analysis_json(f) for f in item.files],
        **({"related_tests": tests_json(related)} if related is not None else {}),
    }


def limitations_json(counts: dict[str, int]) -> list[dict[str, object]]:
    return [{"code": code, "message": LIMITATIONS[code], "files": files}
            for code, files in counts.items()]  # fmt: skip


def changes_dict(result: ChangeAnalysis) -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "code_changes",
        "repository": result.repository,
        "ref": result.ref,
        "selection": result.selection,
        "analysis_levels": LEVELS,
        "note": _NOTE,
        **({"tests_note": TESTS_NOTE} if result.tests is not None else {}),
        "limitations": limitations_json(result.limitations()),
        "warnings": [
            {"code": w.code, "message": w.message, "details": w.details} for w in result.warnings
        ],
        "commits": [
            commit_json(c, result.tests[i] if result.tests is not None else None)
            for i, c in enumerate(result.commits)
        ],
    }


def _lines(symbol: Symbol) -> str:
    if symbol.first_line == symbol.last_line:
        return f"line {symbol.first_line}"
    return f"lines {symbol.first_line}-{symbol.last_line}"


def _file_lines(item: FileAnalysis) -> list[str]:
    lines = [file_line(item.file)]
    for change in item.symbols[:_SYMBOLS_SHOWN]:
        where = _lines(change.symbol) + (" before" if change.new is None else "")
        extra = ", declaration changed" if change.declaration_changed else ""
        lines.append(f"        - {change.status} {change.symbol.kind} "
                     f"{escape(change.symbol.name)} ({where}{extra})")  # fmt: skip
    if len(item.symbols) > _SYMBOLS_SHOWN:
        lines.append(f"        - and {len(item.symbols) - _SYMBOLS_SHOWN} more, "
                     "listed with --format json")  # fmt: skip
    if item.level is Level.SYNTAX and item.outside:
        count = len(item.outside)
        lines.append(f"        - {count} changed place{'s' if count > 1 else ''} outside these")
    elif item.level is Level.DIFF and item.hunks:
        places = ", ".join(str(h.new_start) for h in item.hunks[:10])
        lines.append(f"        - changed near line {places}{', ...' * (len(item.hunks) > 10)}")
    return lines


def _test_lines(test: RelatedTest) -> list[str]:
    facts = [test.confidence.value]
    if test.before:
        facts.append("in the version before this commit")
    elif test.changed_too:
        facts.append("changed in this commit too")
    reasons = [f"        - {escape(r.text)}" for r in test.reasons[:_REASONS_SHOWN]]
    if len(test.reasons) > _REASONS_SHOWN:
        more = plural(len(test.reasons) - _REASONS_SHOWN, "more reason")
        reasons.append(f"        - and {more}, listed with --format json")
    return [f"    - {escape(test.path)} ({', '.join(facts)})", *reasons]


def tests_lines(related: Related, *, possible: bool = True) -> list[str]:
    """The tests of one commit, as an indented list. Nothing if there are none."""
    tests = [t for t in related.tests if possible or t.confidence is Confidence.CONFIRMED]
    if not tests:
        return []
    lines = ["", "  Related tests:", ""]
    for test in tests[:_TESTS_SHOWN]:
        lines += _test_lines(test)
    if len(tests) > _TESTS_SHOWN:
        lines.append(f"    - and {plural(len(tests) - _TESTS_SHOWN, 'more test file')}, listed "
                     "with --format json")  # fmt: skip
    return lines


def tests_notes(tests: tuple[Related, ...]) -> list[str]:
    unread = max((t.unread for t in tests), default=0)
    notes = [] if all(t.searched for t in tests) else [NOT_SEARCHED]
    if unread:
        notes.append(f"Up to {unread} test files could not be read in a version, so tests may be "
                     "missing.")  # fmt: skip
    return notes


def _commit_lines(item: CommitAnalysis) -> list[str]:
    commit = item.commit
    facts = [f"`{commit.sha[:10]}`", escape(commit.author.name) or "unknown author",
             f"{commit.author_date.utc:%Y-%m-%d} UTC"]  # fmt: skip
    if commit.is_merge:
        facts.append(f"merge of {len(commit.parents)} parents, compared with the first")
    lines = ["", f"- **{escape(commit.subject) or '(no commit message)'}**",
             f"  {' · '.join(facts)}"]  # fmt: skip
    for file in item.files[:_FILES_SHOWN]:
        lines += _file_lines(file)
    if len(item.files) > _FILES_SHOWN:
        lines.append(f"    - and {len(item.files) - _FILES_SHOWN} more files, listed with "
                     "--format json")  # fmt: skip
    return lines


def changes_markdown(result: ChangeAnalysis) -> str:
    lines = [f"# Code changes: {escape(result.repository)}", "",
             f"{escape(result.ref)} · {escape(result.selection)}"]  # fmt: skip
    for index, item in enumerate(result.commits):
        lines += _commit_lines(item)
        if result.tests is not None:
            related = result.tests[index]
            lines += tests_lines(related)
            if related.searched and not related.tests and any(f.language for f in item.files):
                lines += ["", "  No related tests found."]
    if not result.commits:
        lines += ["", "No commits match."]
    notes = [w.message for w in result.warnings]
    notes += [f"{LIMITATIONS[code]} ({count} file{'s' if count > 1 else ''})"
              for code, count in result.limitations().items()]  # fmt: skip
    notes += tests_notes(result.tests or ())
    if notes:
        lines += ["", "## Please note", "", *(f"- {note}" for note in notes)]
    return "\n".join([*lines, "", "---", "", _NOTE,
                      *(["", TESTS_NOTE] if result.tests is not None else [])]) + "\n"  # fmt: skip

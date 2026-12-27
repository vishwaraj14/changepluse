"""Which tests are about a changed symbol, and why.

*Confirmed*: the test file imports from the changed file and uses the changed symbol. *Possible*:
it uses only the class around the symbol, or only its file name matches. Neither says that the test
runs the changed lines, or passes.
"""

from __future__ import annotations

import posixpath
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from changepulse.analysis.languages import language_of
from changepulse.analysis.resolve import Tree, View

FEW_TESTS = 5
"""Tests that use only the class around a symbol are listed if no more files than this do."""

_TEST = re.compile(r"(?:test_.+|.+_tests?|tests?)\.py|.+\.(?:test|spec)\.[cm]?[jt]sx?")


def is_test(path: str) -> bool:
    folder, name = posixpath.split(path)
    return _TEST.fullmatch(name) is not None or (
        "__tests__" in folder.split("/") and language_of(path) not in (None, "python")
    )


def tested_name(path: str) -> str:
    """``session`` for ``test_session.py`` and ``session.test.ts``."""
    stem = posixpath.basename(path).rsplit(".", 1)[0]
    return re.sub(r"^test_|_tests?$|\.(test|spec)$", "", stem)


class Confidence(StrEnum):
    CONFIRMED = "confirmed"
    POSSIBLE = "possible"


@dataclass(frozen=True, slots=True)
class Changed:
    """A changed symbol, by the path it has in the version that is searched."""

    path: str
    symbol: str
    removed: bool = False


@dataclass(frozen=True, slots=True)
class TestReason:
    """``lines`` are lines of the test file. ``symbol`` is missing if only the file name matches."""

    __test__ = False  # not a test of ours, whatever its name

    code: str
    text: str
    path: str
    symbol: str | None = None
    lines: tuple[int, ...] = ()
    import_line: int | None = None
    tests: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RelatedTest:
    path: str
    confidence: Confidence
    reasons: tuple[TestReason, ...]
    changed_too: bool = False
    before: bool = False  # found in the version before the commit, because the symbol is gone


@dataclass(slots=True)
class Related:
    """``unread`` counts test files that could not be searched. ``searched`` is false if the tests
    of a changed source file were not looked for."""

    tests: tuple[RelatedTest, ...] = ()
    unread: int = 0
    searched: bool = False


def _numbers(lines: Sequence[int]) -> str:
    shown = ", ".join(map(str, lines[:5])) + (", ..." if len(lines) > 5 else "")
    return f"line{'s' if len(lines) > 1 else ''} {shown}"


def _reason(view: View, changed: Changed) -> tuple[bool, TestReason] | None:
    found = view.mention(changed.path, changed.symbol)
    if found is None:
        return None
    around = (view.enclosing(n) for n in found.lines)
    tests = tuple(dict.fromkeys(
        name for name in around if name and name.rsplit(".", 1)[-1].startswith("test")
    ))  # fmt: skip
    source = f"imported from {changed.path} at line {found.import_line}"
    where = _numbers(found.lines)
    last = changed.symbol.rsplit(".", 1)[-1]
    if not found.exact and found.called:
        code = "uses_name"
        text = (f"uses something called .{last} ({where}) near {found.through}, {source}, but it "
                "is not clear on what")  # fmt: skip
    elif not found.exact:
        code = "uses_enclosing"
        text = f"uses {found.through} ({where}), {source}, but does not name {last}"
    elif found.through and last not in ("__init__", "constructor"):
        code = "uses_member"
        text = f"uses .{last} ({where}) of {found.through}, {source}"
    else:
        code = "uses_symbol"
        text = f"uses {found.through or changed.symbol} ({where}), {source}"
    return found.exact, TestReason(code, text, changed.path, changed.symbol, found.lines,
                                   found.import_line, tests)  # fmt: skip


def find_related(
    tree: Tree, view_of: Callable[[str], View | None], changed: Sequence[Changed],
    changed_paths: frozenset[str], *, before: bool = False,
) -> list[RelatedTest]:  # fmt: skip
    """The tests in ``tree`` for symbols that are not tests themselves, confirmed ones first."""
    wanted = [c for c in changed if not is_test(c.path)]
    tests = [p for p in tree.files if is_test(p)]
    by_name = _named_after({c.path for c in wanted}, tree.files)
    related = []
    reasons_of = {
        test: [r for c in wanted if (r := _reason(view, c)) is not None]
        for test in sorted(tests) if wanted and (view := view_of(test)) is not None
    }  # fmt: skip
    # Half of the tests may use a central class. That says nothing about one method of it.
    loose = Counter((r.path, r.symbol) for found in reasons_of.values()
                    for certain, r in found if not certain)  # fmt: skip
    for test in sorted(tests) if wanted else ():
        found = reasons_of.get(test, [])
        exact = tuple(reason for certain, reason in found if certain)
        reasons = exact or tuple(
            r for _, r in found
            if loose[(r.path, r.symbol)] <= FEW_TESTS or test in changed_paths
        )  # fmt: skip
        source = by_name.get((tested_name(test), _family(test)))
        if source is not None and source != test:
            name = TestReason("name", f"its name matches {source}", source)
            reasons = (*reasons, name)
        if reasons:
            confidence = Confidence.CONFIRMED if exact else Confidence.POSSIBLE
            related.append(RelatedTest(test, confidence, reasons, test in changed_paths, before))
    return sorted(related, key=lambda r: (r.confidence is not Confidence.CONFIRMED, r.path))


def _family(path: str) -> bool:
    return language_of(path) == "python"


def _named_after(wanted: Iterable[str], files: Iterable[str]) -> dict[tuple[str, bool], str]:
    """Changed files whose name no other source file has, so that a test's name can mean it."""
    owners: dict[tuple[str, bool], list[str]] = defaultdict(list)
    for path in files:
        if not is_test(path):
            owners[(posixpath.basename(path).rsplit(".", 1)[0], _family(path))].append(path)
    chosen = set(wanted)
    return {
        key: paths[0] for key, paths in owners.items()
        if len(paths) == 1 and paths[0] in chosen and key[0] not in ("__init__", "index")
    }  # fmt: skip

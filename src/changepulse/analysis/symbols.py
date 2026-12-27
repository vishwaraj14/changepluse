"""Which symbols differ between two versions of a file."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from changepulse.analysis.syntax import Symbol
from changepulse.collectors.patches import Hunk


class SymbolStatus(StrEnum):
    ADDED = "added"
    MODIFIED = "modified"
    REMOVED = "removed"


@dataclass(frozen=True, slots=True)
class SymbolChange:
    """``old`` is missing for an added symbol, ``new`` for a removed one.

    A renamed symbol is a removed and an added one: that they are the same would be a guess.
    """

    status: SymbolStatus
    old: Symbol | None
    new: Symbol | None

    @property
    def symbol(self) -> Symbol:
        found = self.new or self.old
        assert found is not None  # noqa: S101 - one side always exists
        return found

    @property
    def declaration_changed(self) -> bool:
        """Parameters, base classes, decorators, or anything else before the body."""
        return self.old is not None and self.new is not None and self.old.head != self.new.head


def compare(old: Sequence[Symbol], new: Sequence[Symbol]) -> tuple[SymbolChange, ...]:
    """Symbols are the same if name and kind are. Moving one inside its file is not a change."""
    before: dict[tuple[str, str], list[Symbol]] = defaultdict(list)
    after: dict[tuple[str, str], list[Symbol]] = defaultdict(list)
    for symbols, side in ((old, before), (new, after)):
        for symbol in symbols:
            side[(symbol.name, symbol.kind)].append(symbol)
    changes = []
    for key in dict.fromkeys((*after, *before)):
        was, now = before[key], after[key]
        # A name can be used several times, such as for overloads. Equal ones are paired first.
        for symbol in list(now):
            twin = next((s for s in was if s.own == symbol.own), None)
            if twin is not None:
                was.remove(twin)
                now.remove(symbol)
        both = min(len(was), len(now))
        changes += [SymbolChange(SymbolStatus.MODIFIED, a, b)
                    for a, b in zip(was[:both], now[:both], strict=True)]  # fmt: skip
        changes += [SymbolChange(SymbolStatus.ADDED, None, s) for s in now[both:]]
        changes += [SymbolChange(SymbolStatus.REMOVED, s, None) for s in was[both:]]
    return tuple(sorted(changes, key=lambda c: (c.new is None, c.symbol.first_line)))


def outside(hunks: Sequence[Hunk], changes: Sequence[SymbolChange]) -> tuple[Hunk, ...]:
    """Changed places that touch none of the changed symbols, such as imports."""

    def touches(hunk: Hunk) -> bool:
        return any(
            _meets(hunk.new_start, hunk.new_count, c.new)
            or _meets(hunk.old_start, hunk.old_count, c.old)
            for c in changes
        )

    return tuple(h for h in hunks if not touches(h))


def _meets(start: int, count: int, symbol: Symbol | None) -> bool:
    return (
        symbol is not None and count > 0
        and start <= symbol.last_line and symbol.first_line < start + count
    )  # fmt: skip

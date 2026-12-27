"""One fixed order for the commits of a branch, from their parents alone."""

from __future__ import annotations

import heapq
from collections.abc import Mapping, Sequence

Parents = Mapping[str, Sequence[str]]


def branch_order(parents: Parents, tip: str) -> list[str]:
    """Every commit after its parents, and what a merge brought in directly before the merge.

    New commits on a branch, and merges into it, only add to the end of this order. That makes it
    possible to continue an index. Git's own order does not promise it. Parents that are not in
    ``parents``, such as those a shallow clone cut off, are skipped.
    """
    order: list[str] = []
    seen = {tip}
    waiting = [(tip, iter(parents[tip]))]
    while waiting:
        sha, rest = waiting[-1]
        for parent in rest:
            if parent not in seen and parent in parents:
                seen.add(parent)
                waiting.append((parent, iter(parents[parent])))
                break
        else:
            order.append(sha)
            waiting.pop()
    return order


def merged(
    parents: Parents, position: Mapping[str, int], merge: str, limit: int
) -> tuple[str, ...]:
    """What ``merge`` added to its first parent: all of it, or more than ``limit`` commits of it."""
    first, *others = parents[merge]
    if not position.keys() >= {first, *others}:
        return ()
    theirs: dict[str, bool] = {first: False}  # True: only reached from the other parents
    heap = [(-position[first], first)]
    count = 0
    for other in others:
        if other not in theirs:
            theirs[other] = True
            count += 1
            heapq.heappush(heap, (-position[other], other))
    found: list[str] = []
    # Newest first, so that a commit is complete once it is taken: its children came before it.
    while count and len(found) <= limit:
        _, sha = heapq.heappop(heap)
        mine = theirs[sha]
        if mine:
            found.append(sha)
            count -= 1
        for parent in parents[sha]:
            if parent not in position:
                continue
            if parent not in theirs:
                theirs[parent] = mine
                count += mine
                heapq.heappush(heap, (-position[parent], parent))
            elif theirs[parent] and not mine:
                theirs[parent] = False
                count -= 1
    return tuple(sorted(found, key=position.__getitem__))

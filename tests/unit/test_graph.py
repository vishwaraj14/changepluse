"""The order of an index does not change when a branch grows, and merges are read as git reads them."""

from __future__ import annotations

import random

import pytest

from changeplus.analysis.graph import branch_order, merged

Graph = dict[str, tuple[str, ...]]


def ancestors(graph: Graph, sha: str) -> set[str]:
    found, waiting = set(), [sha]
    while waiting:
        one = waiting.pop()
        if one not in found:
            found.add(one)
            waiting += graph[one]
    return found


def history(seed: int) -> tuple[Graph, list[str]]:
    """A main branch that merges side branches of any age. Returns the graph and the main commits."""
    dice = random.Random(seed)
    graph: Graph = {"0": ()}
    main, every = ["0"], ["0"]
    for n in range(1, 120):
        sha, kind = str(n), dice.random()
        if kind < 0.45:
            graph[sha] = (main[-1],)
            main.append(sha)
        elif kind < 0.75:
            graph[sha] = (dice.choice(every),)
        elif kind < 0.9:
            graph[sha] = tuple(dict.fromkeys((main[-1], dice.choice(every))))
            main.append(sha)
        else:
            graph[sha] = tuple(dict.fromkeys(dice.sample(every, min(3, len(every)))))
        every.append(sha)
    return graph, main


@pytest.mark.parametrize("seed", range(20))
def test_order(seed: int) -> None:
    graph, main = history(seed)
    whole = branch_order(graph, main[-1])
    assert set(whole) == ancestors(graph, main[-1])
    assert len(set(whole)) == len(whole)
    place = {sha: i for i, sha in enumerate(whole)}
    assert all(place[p] < place[sha] for sha in whole for p in graph[sha])
    for sha in main:  # what makes an index continue
        part = branch_order(graph, sha)
        assert whole[: len(part)] == part


@pytest.mark.parametrize("seed", range(20))
def test_what_a_merge_brought_in(seed: int) -> None:
    graph, main = history(seed)
    place = {sha: i for i, sha in enumerate(branch_order(graph, main[-1]))}
    merges = [sha for sha in place if len(graph[sha]) > 1]
    assert merges
    for sha in merges:
        first, *others = graph[sha]
        right = set().union(*(ancestors(graph, o) for o in others)) - ancestors(graph, first)
        assert set(merged(graph, place, sha, 1000)) == right
        some = merged(graph, place, sha, 2)
        assert set(some) <= right
        assert len(some) == min(3, len(right))


def test_a_history_that_is_cut_off() -> None:
    graph: Graph = {"c": ("b", "x"), "b": ("a",)}
    assert branch_order(graph, "c") == ["b", "c"]
    assert merged(graph, {"b": 0, "c": 1}, "c", 10) == ()


def test_a_long_history_does_not_run_out_of_stack() -> None:
    graph: Graph = {"0": ()} | {str(n): (str(n - 1),) for n in range(1, 20_000)}
    assert len(branch_order(graph, "19999")) == 20_000

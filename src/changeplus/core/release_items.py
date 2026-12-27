"""The items of a release: its commits put together by what they are about.

Commits come from the index if it already has all of them, else from git. The index is never made
or refreshed here. Without permission to read code, or for a range that is too long to read, only
messages and file names connect commits.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations
from typing import Literal

from changeplus.analysis.grouping import Facts, Reason, connect
from changeplus.analysis.parsing import parser_installed
from changeplus.analysis.related_tests import is_test
from changeplus.analysis.release_groups import Cluster, Member, release_groups
from changeplus.collectors.collect import Collected
from changeplus.collectors.git import GitRepository
from changeplus.config.paths import Paths
from changeplus.config.settings import Settings, StorageMode
from changeplus.core.changes import MAX_COMMITS, CommitAnalysis, analyze_commits, without_code
from changeplus.core.indexing import indexed_commits
from changeplus.core.related import brought_by, facts_of, relate
from changeplus.core.release_model import (
    VISIBLE,
    Change,
    ChangedSymbol,
    CommitCode,
    Connection,
    Evidence,
    FoundTest,
    Item,
    Section,
)
from changeplus.core.release_status import is_document

Source = Literal["index", "code", "history"]
_CODE = re.compile(r"(uses|tests)_(added|changed)|follows_up|same_symbol")
"""Reasons that were found by reading source code."""
_BY_NAME = ("same_scope", "same_topic")
_RANK = (Section.FEATURES, Section.IMPROVEMENTS, Section.FIXES)


@dataclass(frozen=True, slots=True)
class Grouped:
    items: tuple[Item, ...]
    code: tuple[CommitCode, ...]
    source: Source


def make_items(
    repo: GitRepository, changes: Sequence[Change], found: Collected, *, paths: Paths,
    settings: Settings,
) -> Grouped:  # fmt: skip
    """``changes`` and the commits of ``found`` have the same order, the oldest first."""
    facts, reasons, code, source = _facts(repo, found, paths, settings)
    members = [
        Member(f, c.scope, alone=c.section in (Section.BREAKING, Section.REVERTED, Section.MERGES))
        for f, c in zip(facts, changes, strict=True)
    ]
    links = connect(facts, [*reasons, *_same_change(changes, found)])
    parts = [p for cluster in release_groups(members, links)
             for p in _by_kind(cluster, changes)]  # fmt: skip
    parts += [Cluster((i,)) for i, c in enumerate(changes) if c.section is Section.BREAKING]
    items = []
    for number, part in enumerate(sorted(parts, key=lambda p: p.members), start=1):
        commits = [changes[i] for i in part.members]
        items.append(Item(
            id=f"item-{number}", commits=tuple(c.sha for c in commits), topic=part.topic,
            connections=tuple(
                Connection(first=changes[x.first].sha, second=changes[x.second].sha, code=r.code,
                           text=r.text)
                for x in part.links for r in x.reasons
            ),
            support=tuple(c.sha for c in commits if _supports(c)),
        ))  # fmt: skip
    return Grouped(tuple(items), code, source)


def _supports(change: Change) -> bool:
    """Whether readers cannot notice this. What the files show counts, or a scope "tests"."""
    if (change.scope or "").casefold() in ("test", "tests"):
        return True
    if not change.files:
        return False
    documents = change.section is Section.UNCLASSIFIED
    return all(is_test(p) or (documents and is_document(p)) for p in change.files)


def _facts(
    repo: GitRepository, found: Collected, paths: Paths, settings: Settings
) -> tuple[list[Facts], list[tuple[int, int, Reason]], tuple[CommitCode, ...], Source]:
    shas = [c.sha for c in found.commits]
    if repo.code_allowed and settings.storage is not StorageMode.NONE:
        stored = indexed_commits(repo, shas, paths=paths, settings=settings)
        if stored is not None:
            facts, _ = facts_of(stored.commits, lambda c: brought_by(repo, c))
            return facts, stored.reasons, _code(stored.commits, stored.tests), "index"
    if repo.code_allowed and parser_installed() and len(shas) <= MAX_COMMITS:
        commits, _ = analyze_commits(repo, shas)
        related = relate(repo, commits)
        tests = [[(t.path, t.confidence.value, t.reasons[0].text) for t in r.tests if t.reasons]
                 for r in related.tests]  # fmt: skip
        return list(related.facts), list(related.reasons), _code(commits, tests), "code"
    facts, _ = facts_of(without_code(found), lambda c: brought_by(repo, c))
    return facts, [], (), "history"


def _code(
    commits: Sequence[CommitAnalysis], tests: Sequence[Sequence[tuple[str, str, str]]]
) -> tuple[CommitCode, ...]:
    result = []
    for item, related in zip(commits, tests, strict=True):
        if item.commit.is_merge:
            continue
        symbols = tuple(
            ChangedSymbol(path=f.file.path_display, name=s.symbol.name, status=s.status.value)
            for f in item.files for s in f.symbols
        )  # fmt: skip
        shown = tuple(FoundTest(path=p, confidence=c, reason=r) for p, c, r in related)
        if symbols or shown:
            result.append(CommitCode(sha=item.commit.sha, symbols=symbols, tests=shown))
    return tuple(result)


def _same_change(
    changes: Sequence[Change], found: Collected
) -> Iterable[tuple[int, int, Reason]]:  # fmt: skip
    same: dict[tuple[str, str, object], list[int]] = defaultdict(list)
    for i, c in enumerate(found.commits):
        if not c.is_merge and c.subject:
            same[(c.author.email, c.subject, c.author_date.utc)].append(i)
    for positions in same.values():
        for a, b in combinations(positions, 2):
            yield a, b, Reason("same_change", "message", True, "both have the same author, date "
                               "and first line, so they may be one change twice")  # fmt: skip


def _by_kind(cluster: Cluster, changes: Sequence[Change]) -> list[Cluster]:
    """Keep a declared fix apart from a new feature, unless something shows that it is about it.

    A shared scope alone does not: a cart can get a feature and have an unrelated bug fixed.
    """
    kind = {i: changes[i].section for i in cluster.members}
    main = next((s for s in _RANK if s in kind.values()), None)
    apart = {i for i, s in kind.items() if s in _RANK and s is not main}
    close = [x for x in cluster.links if any(r.code not in _BY_NAME for r in x.reasons)]
    changed = True
    while changed:
        changed = False
        for x in close:
            pair = {x.first, x.second}
            if len(pair & apart) == 1 and any(kind[i] is main for i in pair - apart):
                apart -= pair
                changed = True
    parts = [tuple(i for i in cluster.members if i not in apart)]
    parts += [tuple(sorted(i for i in apart if kind[i] is s)) for s in _RANK]
    return [
        Cluster(p, tuple(x for x in cluster.links if {x.first, x.second} <= set(p)), cluster.topic)
        for p in parts if p
    ]  # fmt: skip


def single_items(changes: Iterable[Change]) -> tuple[Item, ...]:
    """For drafts made before there were items: each commit is its own."""
    usable = (c for c in changes if c.section not in (Section.REVERTED, Section.MERGES))
    return tuple(Item(id=f"item-{n}", commits=(c.sha,)) for n, c in enumerate(usable, start=1))


def hide_code(evidence: Evidence) -> Evidence:
    """The evidence without what was read from source code, for when that is no longer allowed."""
    if not evidence.code and not any(_CODE.fullmatch(x.code) for i in evidence.items or ()
                                     for x in i.connections):  # fmt: skip
        return evidence
    items = tuple(
        i.model_copy(update={"connections": tuple(
            x for x in i.connections if not _CODE.fullmatch(x.code)
        )}) for i in evidence.items or ()
    )  # fmt: skip
    return evidence.model_copy(update={"items": items, "code": ()})


def misplaced(evidence: Evidence) -> list[str]:
    """Commits that are in two items or in none, which would repeat or lose a change."""
    used = Counter(sha for i in evidence.items or () for sha in i.commits)
    needed = {c.sha for c in evidence.changes
              if c.section not in (Section.REVERTED, Section.MERGES)}  # fmt: skip
    return [sha for sha in {*used, *needed} if used[sha] != (sha in needed)]


# -- names and words ----------------------------------------------------------------------------


def topic_title(topic: str, descriptions: Iterable[str]) -> str:
    """The topic as its authors write it in a sentence: ``Check-in`` for the scope ``checkin``."""
    letters = [re.escape(c) for c in topic if c.isalnum()]
    pattern = re.compile(rf"(?<![\w-]){'[-_ ]?'.join(letters)}(?![\w-])", re.I)
    written = Counter(m for text in descriptions for m in pattern.findall(text) if "_" not in m)
    cased = [w for w, _ in written.most_common() if w[1:] != w[1:].lower()]
    name = cased[0] if cased else topic
    return name[0].upper() + name[1:]


def main_section(sections: Collection[Section]) -> Section:
    """What an item is, by what its commits are. New things count before better ones."""
    found = next((s for s in _RANK if s in sections), None)
    if found is not None:
        return found
    return Section.UNCLASSIFIED if Section.UNCLASSIFIED in sections else Section.INTERNAL


def by_sha(evidence: Evidence) -> Mapping[str, Change]:
    return {c.sha: c for c in evidence.changes}


__all__ = [
    "VISIBLE", "Grouped", "by_sha", "hide_code", "main_section", "make_items", "misplaced",
    "single_items", "topic_title",
]  # fmt: skip

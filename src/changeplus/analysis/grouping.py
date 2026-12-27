"""Putting related commits together, with a reason for every connection.

Two commits are connected by one *strong* reason, or by two *weak* ones of different kinds. Dates,
authors and shared folders are never a reason. A commit without a connection stays alone: that is
better than a wrong group.
"""

from __future__ import annotations

import posixpath
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import combinations

from changeplus.analysis.related_tests import is_test

BROAD_FILES, BROAD_SYMBOLS = 25, 40
"""A commit that touches this much, such as a reformatting, says little about what belongs
together. Only references its message makes connect it."""

FOCUSED_FILES = 3
"""A commit that adds code to more files than this starts several things, so that later work on one
of them does not have to belong to it."""

MERGED_TOGETHER = 10
"""A merge with more commits than this is probably a release or a long branch."""

_TIGHT = 1 / 3
"""Two groups become one only if this share of all pairs between them is connected, so that a chain
of single connections does not swallow everything."""


@dataclass(frozen=True, slots=True)
class Reason:
    """``kind`` is what the reason is about: ``message``, ``words``, ``code`` or ``branch``. Weak
    reasons of one kind count once, because they often say the same thing twice."""

    code: str
    kind: str
    strong: bool
    text: str
    details: Mapping[str, object] = field(default_factory=dict, compare=False)


@dataclass(frozen=True, slots=True)
class Facts:
    """What grouping knows about one commit. ``files`` and ``symbols`` use an id for each file that
    survives renames, with the path the file has in this commit."""

    sha: str
    subject: str
    body: str
    merge: bool = False
    first: bool = False  # the start of the repository, which everything later builds on
    brought: tuple[str, ...] = ()  # by a merge
    files: Mapping[int, str] = field(default_factory=dict)
    symbols: Mapping[tuple[int, str], str] = field(default_factory=dict)  # -> added, modified ...

    @property
    def broad(self) -> bool:
        return (self.first or len(self.files) > BROAD_FILES
                or len(self.symbols) > BROAD_SYMBOLS)  # fmt: skip

    @property
    def focused(self) -> bool:
        changed = {self.files.get(file, "") for file, _ in self.symbols}
        return sum(not is_test(path) for path in changed) <= FOCUSED_FILES


@dataclass(frozen=True, slots=True)
class Link:
    """``first`` is the older commit. Both are positions in the list of commits."""

    first: int
    second: int
    reasons: tuple[Reason, ...]


@dataclass(frozen=True, slots=True)
class Group:
    members: tuple[int, ...]
    links: tuple[Link, ...]


# -- messages -------------------------------------------------------------------

_REVERTS = re.compile(r"\bThis reverts commit ([0-9a-f]{40})\b")
_FIXUP = re.compile(r"(?:fixup|squash|amend)! (.+)")
_ISSUE = re.compile(r"(?<![\w/&])#(\d{1,7})\b|\b([A-Z][A-Z0-9]{1,9}-\d{1,6})\b")
_NOT_ISSUES = re.compile(r"(UTF|ISO|SHA|RFC|PEP|CVE|HTTP|ES|MD|AES|RSA|UTC|GMT|PY|WCAG|GPT)-\d+")
_CONVENTIONAL = re.compile(r"[a-z]+(?:\(([^()]{1,80})\))?!?: *", re.I)
_WORD = re.compile(r"[a-z][a-z0-9]+(?:_[a-z0-9]+)*", re.I)
_COMMON = frozenset(
    """
    about actually added adding additional after again allow also always another assert avoid back
    because before being better both branch break broken build bump call cannot case change changed
    changelog check class clean cleanup code comment commit config configure consistent convert
    correct could create data default define delete deprecate dev develop directly disable doc
    docs document documentation does don done down drop each enable ensure error example exist
    existing expect explicit extra fail feature file files find first fixed fixes fixing fixup
    format from function general generic get github give good group handle handling have help
    helper here hide hook idea implement import improve improvement include incorrect info inline
    input inside install instead internal into invalid issue item its just keep kind know last
    less library like line lint linting list load local logic long look main make manage many
    master merge message method minor misc missing mode module more most move moved much must name
    need never new next none nothing note now number object old once only option optional order
    other out output over package page param parameter part pass patch path perform place point
    possible prevent previous problem process project proper properly provide pull python quick
    raise read readme real really reason record redundant refactor refactoring reference related
    release remove removed rename renamed replace report request require required reset resolve
    restore result return revert review rewrite right rule run running same save script section
    separate set setup should show side simple simplify single skip small some source specific
    split stable start state static still stop string style such support switch sync tag take temp
    test tested testing tests text than that them then there these they thing this those through
    time todo tool top track tweak two type types typing typo typos unit unnecessary until unused
    update updated updates upgrade use used user uses using valid validate value variable version
    warning was way well were what when where which while will with within without work working
    works would wrap write wrong your javascript typescript
    """.split()  # noqa: SIM905 - a list of 300 quoted words is harder to read
)
"""Words that say how something changed, or are in every project, but not what it is about."""


def _singular(word: str) -> str:
    if len(word) > 5 and word.endswith("ies"):
        return word[:-3] + "y"
    return word[:-1] if len(word) > 4 and word.endswith("s") and not word.endswith("ss") else word


def words(subject: str) -> frozenset[str]:
    """The words that can say what a commit is about."""
    text = _CONVENTIONAL.sub("", subject, count=1)
    found = {w.casefold() for w in _WORD.findall(text) if len(w) >= 4}
    return frozenset(_singular(w) for w in found if not {w, _singular(w)} & _COMMON)


def _issues(commit: Facts) -> frozenset[str]:
    found = (m[0] for m in _ISSUE.finditer(f"{commit.subject}\n{commit.body}"))
    return frozenset(i for i in found if not _NOT_ISSUES.fullmatch(i))


# -- reasons ----------------------------------------------------------------------

_SHARED_FILES = re.compile(
    r"(change(s|log)|history|news|readme|version|package|pyproject|setup|requirements[\w-]*"
    r"|[\w.-]*lock)(\.\w+)*|_?_?version_?_?\.py|package-lock\.json|\.\w+(\.\w+)*", re.I
)  # fmt: skip


def _rare(count: int, total: int) -> bool:
    """Something that many commits have in common connects none of them."""
    return 2 <= count <= max(4, total // 10)


def _holders(items: Iterable[tuple[int, Iterable[object]]]) -> dict[object, list[int]]:
    found: dict[object, list[int]] = defaultdict(list)
    for position, keys in items:
        for key in keys:
            found[key].append(position)
    return found


class _Reasons:
    def __init__(self) -> None:
        self.found: dict[tuple[int, int], list[Reason]] = defaultdict(list)

    def add(self, one: int, other: int, reason: Reason) -> None:
        if one != other:
            self.found[(min(one, other), max(one, other))].append(reason)


def _from_messages(commits: Sequence[Facts], usable: Sequence[int], to: _Reasons) -> None:
    position = {c.sha: i for i, c in enumerate(commits)}
    for i in usable:
        for sha in _REVERTS.findall(commits[i].body):
            if sha in position:
                to.add(i, position[sha], Reason("reverts", "message", True,
                       f"{commits[i].sha[:10]} says that it reverts {sha[:10]}"))  # fmt: skip
        fixup = _FIXUP.fullmatch(commits[i].subject)
        same = [j for j in usable if j < i and fixup and commits[j].subject == fixup[1]]
        if same:
            to.add(i, same[-1], Reason("fixup", "message", True, "its message names the other "
                                       "commit's first line"))  # fmt: skip
    # A commit that lists many issues, such as a changelog update, is about none of them.
    named = {i: found for i in usable if len(found := _issues(commits[i])) <= 3}
    for issue, holders in _holders(named.items()).items():
        if len(holders) <= 10:
            for a, b in combinations(holders, 2):
                to.add(a, b, Reason("same_issue", "message", True, f"both messages name {issue}",
                                    {"issue": issue}))  # fmt: skip
    shared: dict[tuple[int, int], list[str]] = defaultdict(list)
    for word, holders in _holders((i, words(commits[i].subject)) for i in usable).items():
        if _rare(len(holders), len(usable)):
            for pair in combinations(holders, 2):
                shared[pair].append(str(word))
    for (a, b), both in shared.items():
        listed = ", ".join(sorted(both))
        to.add(a, b, Reason("shared_words", "words", False, f"both first lines have: {listed}",
                            {"words": sorted(both)}))  # fmt: skip


def _in_files(chosen: Iterable[tuple[str, str]]) -> str:
    """At most five names, each with the file it is in."""
    by_path: dict[str, list[str]] = defaultdict(list)
    for path, name in sorted(set(chosen), key=lambda c: (is_test(c[0]), c))[:5]:
        by_path[path].append(name)
    return " and ".join(f"{', '.join(names)} in {path}" for path, names in by_path.items())


def _from_code(commits: Sequence[Facts], usable: Sequence[int], to: _Reasons) -> None:
    narrow = [i for i in usable if not commits[i].broad]
    same_symbol: dict[tuple[int, int], list[tuple[int, str]]] = defaultdict(list)
    for key, holders in _holders((i, commits[i].symbols) for i in narrow).items():
        if _rare(len(holders), len(usable)):
            for pair in combinations(holders, 2):
                same_symbol[pair].append(key)  # type: ignore[arg-type]
    for (a, b), keys in same_symbol.items():
        older, newer = commits[a].symbols, commits[b].symbols
        # Work on what the other commit added continues it, if that is most of what is done here.
        # A sweep over many functions, or another change of an old one, may be something else.
        # Tests are moved between files often, which adds them again, so they do not count.
        added = [k for k in keys if older[k] == "added" and not is_test(commits[b].files[k[0]])]
        follows = added if commits[a].focused and 2 * len(added) >= len(newer) else []
        for strong, chosen in ((True, follows), (False, [k for k in keys if k not in follows])):
            if not chosen:
                continue
            where = _in_files((commits[b].files.get(f, ""), name) for f, name in chosen)
            text = (f"{newer[chosen[0]]} {where}, which the other commit added"
                    if strong else f"both changed {where}")  # fmt: skip
            to.add(a, b, Reason(
                "follows_up" if strong else "same_symbol", "code", strong, text,
                {"symbols": [{"path": commits[b].files.get(f, ""), "name": n} for f, n in chosen]},
            ))  # fmt: skip
    for file, holders in _holders((i, commits[i].files) for i in narrow).items():
        if not _rare(len(holders), len(usable)):
            continue
        for a, b in combinations(holders, 2):
            path = commits[b].files[file]  # type: ignore[index]
            if _SHARED_FILES.fullmatch(posixpath.basename(path)) or (a, b) in same_symbol:
                continue
            old = commits[a].files[file]  # type: ignore[index]
            was = f" (then {old})" if old != path else ""
            to.add(a, b, Reason("same_file", "code", False, f"both changed {path}{was}",
                                {"path": path, "earlier_path": old}))  # fmt: skip


_MAIN = re.compile(
    r"Merge (remote-tracking )?(branch )?'?([\w-]+/)?"
    r"(main|master|develop|dev|trunk|stable|[\d.]+x|[\dx.]+-maintenance)\b(?![-/.])", re.I
)  # fmt: skip
"""A long-lived branch that is merged: its commits have no more in common than its age."""


def _from_merges(commits: Sequence[Facts], to: _Reasons) -> None:
    """Commits that one merge brought in, such as those of a small pull request."""
    position = {c.sha: i for i, c in enumerate(commits)}
    for merge in commits:
        if len(merge.brought) > MERGED_TOGETHER or _MAIN.match(merge.subject):
            continue
        chosen = sorted(position[sha] for sha in merge.brought if sha in position)
        work = [i for i in chosen if not commits[i].merge and not commits[i].broad]
        for a, b in combinations(work, 2):
            to.add(a, b, Reason("same_merge", "branch", False, f"merge {merge.sha[:10]} brought "
                                "in both", {"merge": merge.sha}))  # fmt: skip


# -- groups ------------------------------------------------------------------------


def enough(reasons: Sequence[Reason]) -> bool:
    if any(r.strong for r in reasons):
        return True
    if {r.code for r in reasons} == {"same_file", "shared_words"}:  # one word is too little here
        return any(len(r.details["words"]) > 1 for r in reasons if r.kind == "words")  # type: ignore[arg-type]
    return len({r.kind for r in reasons}) > 1


def connect(
    commits: Sequence[Facts], more: Iterable[tuple[int, int, Reason]] = ()
) -> tuple[Link, ...]:
    """Every pair with enough reasons. ``more`` are reasons found by reading code."""
    to = _Reasons()
    usable = [i for i, c in enumerate(commits) if not c.merge]
    _from_messages(commits, usable, to)
    _from_code(commits, usable, to)
    _from_merges(commits, to)
    for one, other, reason in more:
        if not commits[one].merge and not commits[other].merge:
            to.add(one, other, reason)
    return tuple(
        Link(a, b, tuple(sorted(reasons, key=lambda r: (not r.strong, r.code, r.text))))
        for (a, b), reasons in sorted(to.found.items()) if enough(reasons)
    )  # fmt: skip


def group(count: int, links: Sequence[Link]) -> tuple[Group, ...]:
    """Groups of at least two commits, in the order of their first commit."""
    owner = list(range(count))
    members = {i: {i} for i in range(count)}
    linked = {(link.first, link.second) for link in links}

    def weight(link: Link) -> tuple[int, int, int, int]:
        return (-sum(r.strong for r in link.reasons), -len(link.reasons),
                link.second - link.first, link.first)  # fmt: skip

    waiting = sorted(links, key=weight)
    changed = True
    while changed:  # a pair refused at first can fit once its groups have grown
        changed = False
        for link in waiting:
            a, b = owner[link.first], owner[link.second]
            if a == b:
                continue
            across = sum((min(x, y), max(x, y)) in linked for x in members[a] for y in members[b])
            if across < _TIGHT * len(members[a]) * len(members[b]):
                continue
            members[a] |= members.pop(b)
            for item in members[a]:
                owner[item] = a
            changed = True
    return tuple(
        Group(tuple(sorted(m)), tuple(x for x in links if {x.first, x.second} <= m))
        for m in sorted(members.values(), key=min) if len(m) > 1
    )  # fmt: skip


def label(commits: Sequence[Facts], group: Group) -> str:
    """What the members have in common, in their own words. Not a description of the work."""
    inside = [commits[i] for i in group.members]
    names = Counter(w for c in inside for w in words(c.subject))
    common = [w for w, n in sorted(names.items(), key=lambda p: (-p[1], p[0])) if n > 1][:3]
    symbols = Counter(key for c in inside for key in c.symbols)
    top = Counter[str]()
    for (_, name), n in symbols.items():
        if n > 1 and not name.rsplit(".", 1)[-1].startswith(("test", "__")):
            top[name] += n
    shared = [n for n, _ in sorted(top.items(), key=lambda p: (-p[1], p[0]))][:1 if common else 2]
    return ", ".join([*common, *(s for s in shared if s.casefold() not in common)]) or next(
        c.subject for c in inside
    )

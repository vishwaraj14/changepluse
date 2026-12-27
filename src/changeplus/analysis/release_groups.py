"""Which commits of a release are about the same thing, with a reason for every one.

A release has a clear start and end, so its commits can be compared with each other as a whole. This
adds two things to ``grouping.py``: the scope an author declared, as in ``feat(cart): ...``, and a
word that names the topic of several commits that also share a file. Nothing here looks at dates,
authors or folders, and a commit with no reason stays alone.
"""

from __future__ import annotations

import posixpath
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

from changeplus.analysis.grouping import SHARED_FILES, Facts, Link, Reason, enough, words

_NO_TOPIC = frozenset(
    """
    across additional adjust admin api app application applied apply apps area aspect auth backend
    base basic better build capability catalogue chore ci clarity complete component context
    control core cross dashboard data deps detail detailed dev dialog display doc docs edit effort
    element email end endpoint enhance enhanced enhancement enhancing entry error existing
    experience extended extract failure feature field flow form frontend functionality general
    guideline handler header home implemented implementing improved improvement improving index
    infra initial inside integrate integrated integration interaction interactive interface item
    layout legacy lib library link lint list logic main manage management menu messaging migration
    misc modal model module more narrow navigation notification ops option org page panel part
    permission polish popup present presentation preview process product project prompt proper
    property readability refactored related release reliable report request response revise reword
    rework route routing screen script section service session setting settings specific staff
    status step structure style suggestion support switch system tab table task template test
    tests tool tweak type types typing ui update usability user util utils view views web widget
    window workflow
    """.split()  # noqa: SIM905 - a list of quoted words is harder to read
)
"""Words that many unrelated changes share. As a scope or a topic they connect nothing."""

_FORMATS = frozenset({
    "ajax", "css", "csv", "dom", "html", "http", "https", "json", "jwt", "pdf", "png", "rest",
    "sdk", "sql", "svg", "uri", "url", "xls", "xlsx", "xml", "yaml",
})  # fmt: skip
_ACRONYM = re.compile(r"\b[A-Z]{3,}\b")
_JOINED = re.compile(r"\b(\w+)-(\w+)\b")
_WORK = re.compile(r"[-_/. ]+")
TOPIC_COMMITS = 3
"""A word that is no declared scope names a topic only if this many commits have it."""


@dataclass(frozen=True, slots=True)
class Member:
    """What the messages say about one commit. ``alone`` ones are never put into a group."""

    facts: Facts
    scope: str | None = None
    alone: bool = False


@dataclass(frozen=True, slots=True)
class Cluster:
    """``topic`` is the scope or word the commits share, if that is why they are together."""

    members: tuple[int, ...]
    links: tuple[Link, ...] = ()
    topic: str | None = None


def topic_of_scope(scope: str | None) -> str | None:
    """``price list`` for ``price-list``. ``None`` if the scope is too general to say anything."""
    if scope is None:
        return None
    parts = [p for p in _WORK.split(scope.casefold()) if p]
    if not parts or all(p in _NO_TOPIC or _one(p) in _NO_TOPIC for p in parts):
        return None
    return " ".join(parts)


def _one(word: str) -> str:
    """One form for ``invoice`` and ``invoices``, or ``fill`` and ``filling``."""
    if len(word) > 6 and word.endswith("ing"):
        return word[:-3]
    return word[:-1] if len(word) > 4 and word.endswith("s") and not word.endswith("ss") else word


def _named(subject: str) -> set[str]:
    """The words a first line has, in one form: ``check-in`` also counts as ``checkin``."""
    text = subject.casefold()
    joined = {f"{a}{b}" for a, b in _JOINED.findall(text)}
    return {_one(w) for w in re.findall(r"[^\W_]+", text)} | {_one(j) for j in joined}


def _names(topic: str, subject: str) -> bool:
    text = {_one(w) for w in topic.split()}
    return text <= _named(subject) or _one(topic.replace(" ", "")) in _named(subject)


def _plain(link: Link) -> Link | None:
    """The link without words that say nothing, if the rest is still enough."""
    kept = []
    for reason in link.reasons:
        if reason.code == "shared_words":
            left = [w for w in reason.details["words"] if w not in _NO_TOPIC]  # type: ignore[attr-defined]
            if not left:
                continue
            reason = replace(reason, text=f"both first lines have: {', '.join(left)}",  # noqa: PLW2901
                             details={"words": left})  # fmt: skip
        kept.append(reason)
    return Link(link.first, link.second, tuple(kept)) if kept and enough(kept) else None


class _Shared:
    """The files two commits both changed, without those that everything changes."""

    def __init__(self, members: Sequence[Member]) -> None:
        holders = Counter(f for m in members for f in m.facts.files)
        limit = max(4, len(members) // 10)
        self._members = members
        self._common = {f for f, n in holders.items() if n > limit}

    def path(self, one: int, other: int) -> str | None:
        a, b = self._members[one].facts, self._members[other].facts
        if a.broad or b.broad:
            return None
        for file in sorted(a.files.keys() & b.files.keys() - self._common, key=b.files.__getitem__):
            path = b.files[file]
            if not SHARED_FILES.fullmatch(posixpath.basename(path)):
                return path
        return None


def _reason(code: str, text: str, **details: object) -> Reason:
    return Reason(code, "topic", True, text, details)


def release_groups(members: Sequence[Member], links: Iterable[Link]) -> tuple[Cluster, ...]:
    """Every commit that is not ``alone`` once: in a group, or by itself. Oldest first."""
    usable = [i for i, m in enumerate(members) if not m.alone and not m.facts.merge]
    shared = _Shared(members)
    near: dict[int, list[Link]] = defaultdict(list)
    for link in links:
        plain = _plain(link)
        if plain and not members[link.first].alone and not members[link.second].alone:
            near[link.first].append(plain)
            near[link.second].append(plain)

    topic: dict[int, str] = {}
    evidence: dict[int, list[Link]] = defaultdict(list)
    scoped: dict[str, list[int]] = defaultdict(list)
    for i in usable:
        name = topic_of_scope(members[i].scope)
        if name is None:
            continue
        topic[i] = name
        if scoped[name]:
            reason = _reason("same_scope", f'both authors wrote the scope "{members[i].scope}"',
                             scope=name)  # fmt: skip
            evidence[i].append(Link(scoped[name][-1], i, (reason,)))
        scoped[name].append(i)
    _by_topic(_topics(members, usable, scoped), usable, shared, topic, evidence)
    return _clusters(usable, topic, evidence, near)


def _by_topic(
    names: Mapping[str, set[int]], usable: Sequence[int], shared: _Shared, topic: dict[int, str],
    evidence: Mapping[int, list[Link]],
) -> None:  # fmt: skip
    """Give commits without a scope a topic: one they name, with a file in common with another.

    The rarest first: "VAT on the invoice page" is about VAT.
    """
    ordered = sorted(names, key=lambda n: (len(names[n]), n))
    declared = frozenset(topic)
    for i in usable:
        choices = (
            (name, other) for name in ordered if i not in declared and i in names[name]
            for other in sorted(names[name] - {i}, key=lambda o: (abs(o - i), o))
            if topic.get(other, name) == name
        )  # fmt: skip
        for name, other in choices:
            path = shared.path(min(i, other), max(i, other))
            if path is not None:
                topic[i] = name
                evidence[i].append(Link(min(i, other), max(i, other), (_reason(
                    "same_topic", f'both first lines name "{name}", and both changed {path}',
                    topic=name, path=path,
                ),)))  # fmt: skip
                break


def _topics(
    members: Sequence[Member], usable: Sequence[int], scoped: Mapping[str, Sequence[int]]
) -> dict[str, set[int]]:
    found: dict[str, set[int]] = {
        name: {i for i in usable if _names(name, members[i].facts.subject)} | set(own)
        for name, own in scoped.items()
    }
    counts: dict[str, set[int]] = defaultdict(set)
    known = {_one(w) for name in scoped for w in name.split()}
    for i in usable:
        subject = members[i].facts.subject
        # "check-in" is about the scope "checkin", not about checks.
        half = {w for a, b in _JOINED.findall(subject.casefold())
                if _one(a + b) in known for w in (a, b)}  # fmt: skip
        short = {w.casefold() for w in _ACRONYM.findall(subject)}
        for word in (words(subject) | short) - half - _NO_TOPIC - _FORMATS:
            counts[word].add(i)
    for word, holders in counts.items():
        if len(holders) >= TOPIC_COMMITS and _one(word) not in known:
            found[word] = holders
    return found


def _clusters(
    usable: Sequence[int], topic: Mapping[int, str], evidence: Mapping[int, Sequence[Link]],
    near: Mapping[int, Sequence[Link]],
) -> tuple[Cluster, ...]:  # fmt: skip
    # Someone who was only connected by a commit that then went elsewhere is alone again.
    groups: dict[object, set[int]] = defaultdict(set)
    for i in usable:
        groups[topic.get(i, i)].add(i)
    home = {i: key for key, inside in groups.items() for i in inside}
    # A commit without a topic follows its strongest connection. Two topics are never merged.
    order = sorted(
        {link for links in near.values() for link in links},
        key=lambda x: (-sum(r.strong for r in x.reasons), -len(x.reasons), x.second - x.first,
                       x.first),
    )  # fmt: skip
    for link in order:
        a, b = home[link.first], home[link.second]
        if a == b or (isinstance(a, str) and isinstance(b, str)):
            continue
        into, other = (a, b) if isinstance(a, str) or not isinstance(b, str) else (b, a)
        if not isinstance(into, str) and not _tight(groups[into], groups[other], near):
            continue
        if isinstance(into, str) and len(groups[other]) > 1 and not _tight(
            groups[into], groups[other], near
        ):
            continue
        for i in groups.pop(other):
            groups[into].add(i)
            home[i] = into
    result = []
    for key, inside in groups.items():
        kept = {
            link for i in inside for link in (*evidence.get(i, ()), *near.get(i, ()))
            if {link.first, link.second} <= inside
        }  # fmt: skip
        result.append(Cluster(
            tuple(sorted(inside)),
            tuple(sorted(kept, key=lambda x: (x.second, x.first, x.reasons[0].code))),
            key if isinstance(key, str) else None,
        ))  # fmt: skip
    return tuple(sorted(result, key=lambda c: c.members))


def _tight(one: set[int], other: set[int], near: Mapping[int, Sequence[Link]]) -> bool:
    """As in ``grouping.py``: a third of the pairs, so that chains do not swallow everything."""
    pairs = {(x.first, x.second) for i in other for x in near[i]
             if (x.first in one) != (x.second in one)}  # fmt: skip
    return 3 * len(pairs) >= len(one) * len(other)

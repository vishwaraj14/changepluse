"""Sorting commits by what their authors declared.

Only Conventional Commits types, ``BREAKING CHANGE`` footers, git's own revert message and
merges decide. Anything else is unclassified: the developer is asked, and never guessed for.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

from changeplus.core.release_model import Section
from changeplus.models import Commit

_HEADER = re.compile(
    r"(?P<type>[A-Za-z]+)(?:\((?P<scope>[^()]{1,80})\))?(?P<bang>!)?: *(?P<rest>\S.*)"
)
_FOOTER = re.compile(r"^BREAKING[ -]CHANGE: *(?P<text>.*(?:\n(?![\w-]+: |\s*$).+)*)", re.M)
_REVERTS = re.compile(r"\bThis reverts commit ([0-9a-f]{40})\b")
_CO_AUTHOR = re.compile(r"^Co-authored-by: *([^<\n]*[^<\s])", re.M | re.I)

_TYPES = {
    "feat": Section.FEATURES, "fix": Section.FIXES, "perf": Section.IMPROVEMENTS,
    **dict.fromkeys(("docs", "refactor", "test", "build", "ci", "style", "chore"),
                    Section.INTERNAL),
}  # fmt: skip
_HINTS = (
    (re.compile(r"\W*(fix|fixes|fixed|repair|correct|resolve)\b", re.I), Section.FIXES),
    (re.compile(r"\W*(add|adds|added|introduce|support|new)\b", re.I), Section.FEATURES),
    (re.compile(r"\W*(improve|improves|update|updates|enhance)\b", re.I), Section.IMPROVEMENTS),
)
_INTERNAL_FILES = re.compile(
    r"(^|/)(tests?|docs?|\.github)/|(^|/)test_[^/]*$|\.(md|rst)$|(^|/)\.gitignore$"
    r"|(^|/)(uv|poetry|yarn|Cargo|composer|Gemfile|Pipfile)\.lock$|(^|/)package-lock\.json$"
    r"|(^|/)(tox\.ini|\.pre-commit-config\.yaml|\.gitlab-ci\.yml)$", re.I
)


@dataclass(frozen=True, slots=True)
class Sorted:
    section: Section
    declared: bool
    description: str
    scope: str | None = None
    breaking: str | None = None
    related: tuple[str, ...] = ()
    note: str | None = None
    suggested: Section | None = None


def co_authors(commit: Commit) -> tuple[str, ...]:
    return tuple(dict.fromkeys(name.strip() for name in _CO_AUTHOR.findall(commit.body)))


def _suggest(description: str, paths: Sequence[str]) -> Section | None:
    if paths and all(_INTERNAL_FILES.search(str(PurePosixPath(p))) for p in paths):
        return Section.INTERNAL
    return next((section for hint, section in _HINTS if hint.match(description)), None)


def _sort_one(commit: Commit, paths: Sequence[str]) -> Sorted:
    header = _HEADER.fullmatch(commit.subject)
    known = _TYPES.get(header["type"].lower()) if header else None
    description = header["rest"] if header and (known or header["bang"]) else commit.subject
    scope = header["scope"] if header and (known or header["bang"]) else None
    footer = _FOOTER.search(commit.body)
    if footer or (header and header["bang"]):
        reason = " ".join(footer["text"].split()) if footer else ""
        return Sorted(Section.BREAKING, True, description, scope, reason or description)
    if known:
        return Sorted(known, True, description, scope)
    if commit.is_merge:
        return Sorted(Section.MERGES, True, description, note="its commits are listed themselves")
    note = None if commit.subject.strip() else "this commit has no message"
    return Sorted(Section.UNCLASSIFIED, False, description, note=note,
                  suggested=_suggest(description, paths))  # fmt: skip


def _brought_in(merge: Commit, commits: dict[str, Commit]) -> set[str]:
    """The commits of the range that ``merge`` added to its first parent."""

    def history(starts: Iterable[str]) -> set[str]:
        seen: set[str] = set()
        todo = [s for s in starts if s in commits]
        while todo:
            sha = todo.pop()
            if sha not in seen:
                seen.add(sha)
                todo += [p for p in commits[sha].parents if p in commits]
        return seen

    return history(merge.parents[1:]) - history(merge.parents[:1])


def sort_commits(commits: Sequence[Commit], paths: dict[str, list[str]]) -> dict[str, Sorted]:
    """Place every commit exactly once. ``commits`` are oldest first."""
    known = {c.sha: c for c in commits}
    placed = {c.sha: _sort_one(c, paths.get(c.sha, [])) for c in commits}
    undone: dict[str, tuple[str, ...]] = {}  # revert -> what it took back
    withdrawn: dict[str, str] = {}  # commit -> the revert that took it back
    for commit in commits:
        targets = _REVERTS.findall(commit.body)
        inside = [t for t in targets if t in known and t != commit.sha]
        if not targets:
            continue
        if not inside:
            if placed[commit.sha].section is not Section.BREAKING:
                placed[commit.sha] = replace(
                    placed[commit.sha], section=Section.UNCLASSIFIED, declared=False,
                    suggested=None, note=f"takes back an earlier change ({targets[0][:10]})",
                )  # fmt: skip
            continue
        taken: list[str] = []
        for target in inside:
            taken.append(target)
            # Reverting a merge takes back everything the merge brought in.
            taken += sorted(_brought_in(known[target], known)) if known[target].is_merge else []
            for restored in undone.pop(target, ()):  # reverting a revert restores the change
                withdrawn.pop(restored, None)
        for sha in taken:
            withdrawn[sha] = commit.sha
        undone[commit.sha] = tuple(taken)
    for sha, revert in withdrawn.items():
        placed[sha] = replace(placed[sha], section=Section.REVERTED, declared=True,
                              related=(revert,), note="taken back by a later commit")  # fmt: skip
    for revert, taken_back in undone.items():
        if placed[revert].section not in (Section.BREAKING, Section.REVERTED):
            placed[revert] = replace(
                placed[revert], section=Section.REVERTED, declared=True, suggested=None,
                related=taken_back, note="takes back a commit of this range",
            )  # fmt: skip
    return placed

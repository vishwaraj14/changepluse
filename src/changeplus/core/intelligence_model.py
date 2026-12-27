"""The answers to questions about an indexed repository. The MCP tools publish these as schemas.

Every answer names the repository and says how fresh the index is. Lists are pages.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BranchIndex(_Model):
    """The index of one branch, compared with git now."""

    branch: str
    checked_out: bool
    up_to_date: bool
    state: Annotated[str, Field(description="in words, such as: out of date: 3 new commits")]
    indexed_to: Annotated[str, Field(description="newest commit in the index")]
    indexed_commits: int
    total_commits: int
    new_commits: Annotated[int | None, Field(
        description="commits in git that are not in the index; null if the history was changed"
    )]  # fmt: skip
    refreshed_at: str


class Answer(_Model):
    repository: str
    index: BranchIndex
    code_allowed: Annotated[bool, Field(
        description="false: symbols, tests and everything else read from source code is left out"
    )]  # fmt: skip
    notes: Annotated[list[str], Field(description="limits of this answer; tell the user")]


class Page(Answer):
    total: int
    offset: int
    next_offset: Annotated[int | None, Field(description="of the next page; null at the end")]


class IndexStatus(_Model):
    repository: str
    indexed: bool
    code_allowed: Annotated[bool | None, Field(description="null without an index")]
    branches: list[BranchIndex]
    branches_omitted: int = 0
    stored: Annotated[dict[str, int], Field(description="rows in the index of this repository")]
    next_step: Annotated[str | None, Field(description="what the developer has to run")]


class CommitRef(_Model):
    sha: str
    subject: str
    author: str
    date: str


class SymbolRef(_Model):
    name: str
    kind: str
    change: str
    declaration_changed: bool = False
    lines: Annotated[list[int] | None, Field(description="first and last line after the commit")]
    old_lines: Annotated[list[int] | None, Field(description="the same before the commit")]


class FileRef(_Model):
    path: str
    old_path: str | None = None
    change: str


class FileEvidence(FileRef):
    insertions: int | None
    deletions: int | None
    language: str | None
    evidence: Annotated[Literal["metadata", "diff", "syntax"], Field(
        description="metadata: git's file list; diff: also changed lines; syntax: also symbols"
    )]  # fmt: skip
    symbols: list[SymbolRef]
    symbols_omitted: int
    changed_places: Annotated[list[list[int]], Field(
        description="[old start, old line count, new start, new line count]"
    )]  # fmt: skip
    changed_places_omitted: int
    places_outside_symbols: int
    limitations: list[str]


class TestReasonRef(_Model):
    text: str
    file: Annotated[str, Field(description="the changed file that the test is about")]
    symbol: str | None
    test_functions: list[str]
    test_lines: list[int]
    import_line: int | None


class TestRef(_Model):
    path: str
    confidence: Annotated[Literal["confirmed", "possible"], Field(
        description="confirmed: imports the changed file and uses the symbol. Never: was run"
    )]  # fmt: skip
    changed_in_same_commit: bool
    reasons: list[TestReasonRef]


class RelatedTestItem(TestRef):
    commits: Annotated[list[str], Field(description="commits this was found in, newest first")]
    commit_count: int
    deleted_later: bool


class GroupRef(_Model):
    in_common: Annotated[str, Field(description="words and symbols the commits share")]
    commits: Annotated[list[str], Field(description="oldest first")]
    commit_count: int


class SearchHit(CommitRef):
    matched_in: list[Literal["message", "files", "symbols", "sha"]]
    files: Annotated[list[FileRef], Field(description="only those that contain a search word")]
    files_omitted: int
    symbols: list[SymbolHit]
    symbols_omitted: int
    confirmed_tests: list[str]
    group: GroupRef | None


class SymbolHit(_Model):
    path: str
    name: str
    kind: str
    change: str


class Reason(_Model):
    code: str
    strong: Annotated[bool, Field(description="a strong reason is enough alone; else two needed")]
    text: str


class Connection(_Model):
    commits: Annotated[list[str], Field(min_length=2, max_length=2, description="older, newer")]
    reason: Reason


class RelatedCommit(CommitRef):
    when: Literal["before", "after"]
    same_group: bool
    reasons: list[Reason]


class FeatureGroup(_Model):
    in_common: str
    commits: Annotated[list[CommitRef], Field(description="the newest ones, oldest first")]
    commit_count: int
    files: list[str]
    files_omitted: int
    evidence: list[Connection]
    evidence_omitted: int


class ChangeRecord(CommitRef):
    file: FileRef
    symbols: list[SymbolRef]
    symbols_omitted: int


class RelatedFile(_Model):
    path: str
    changed_together: Annotated[int, Field(description="commits that changed both files")]
    commits: Annotated[list[str], Field(description="the newest of them")]
    related_test: Annotated[Literal["confirmed", "possible"] | None, Field(
        description="set if this is a test file that uses the file"
    )]  # fmt: skip
    deleted_later: bool


class Counted(_Model):
    name: str
    count: int


class CountedSymbol(Counted):
    path: str
    kind: str


class Overview(Answer):
    commits: int
    merges: int
    first_commit_date: str | None
    last_commit_date: str | None
    authors: Annotated[list[Counted], Field(description="by number of commits")]
    authors_omitted: int
    languages: Annotated[list[Counted], Field(description="by number of present files")]
    present_files: Annotated[int, Field(description="files the last indexed change left in place")]
    most_changed_files: Annotated[list[Counted], Field(
        description="by number of commits under the present name, without merges"
    )]  # fmt: skip
    most_changed_symbols: list[CountedSymbol]
    symbol_changes: int
    related_test_files: int
    feature_groups: int
    recent_groups: list[GroupRef]
    recent_commits: list[CommitRef]


class SearchResults(Page):
    text: str
    results: list[SearchHit]


class CommitDetails(Page):
    """``total`` and the offsets count files."""

    commit: CommitRef
    parents: list[str]
    files: list[FileEvidence]
    tests_searched: bool
    related_tests: list[TestRef]
    related_tests_omitted: int
    group: GroupRef | None
    connected_commits: int


class CodeHistory(Page):
    file: str | None
    earlier_names: list[str]
    symbol: str | None
    changes: Annotated[list[ChangeRecord], Field(description="newest first, without merges")]


class RelatedTests(Page):
    tests: list[RelatedTestItem]


class RelatedCommits(Page):
    commit: CommitRef
    related: list[RelatedCommit]


class RelatedFiles(Page):
    file: str
    earlier_names: list[str]
    commits_with_file: int
    related: list[RelatedFile]


class FeatureGroups(Page):
    groups: Annotated[list[FeatureGroup], Field(description="the most recently active first")]

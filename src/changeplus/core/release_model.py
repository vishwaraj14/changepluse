"""What a release run stores. Unknown or malformed data is an error, never ignored."""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

MAX_TEXT = 600


class Audience(StrEnum):
    NON_TECHNICAL = "non-technical"
    BUSINESS = "business"
    CUSTOMER = "customer"
    TECHNICAL = "technical"  # by feature, with areas, tests and status
    DEVELOPER = "developer"  # every commit

    @property
    def reads_code(self) -> bool:
        return self in (Audience.TECHNICAL, Audience.DEVELOPER)


class Tone(StrEnum):
    PROFESSIONAL = "professional"
    FRIENDLY = "friendly"
    FORMAL = "formal"
    CONCISE = "concise"


class ReleaseHost(StrEnum):
    """AI hosts whose release workflow has been tested. No other host gets the release tools."""

    CLAUDE_CODE = "claude-code"

    @property
    def label(self) -> str:
        return _HOSTS[self][0]

    @property
    def provider(self) -> str:
        return _HOSTS[self][1]


_HOSTS = {ReleaseHost.CLAUDE_CODE: ("Claude Code", "Anthropic")}
"""The name of each host, and who receives what it reads unless the user set it up otherwise."""


class Section(StrEnum):
    BREAKING = "breaking"
    FEATURES = "features"
    IMPROVEMENTS = "improvements"
    FIXES = "fixes"
    INTERNAL = "internal"
    REVERTED = "reverted"
    MERGES = "merges"
    UNCLASSIFIED = "unclassified"


VISIBLE = (Section.BREAKING, Section.FEATURES, Section.IMPROVEMENTS, Section.FIXES)
"""Sections whose commits each need a sentence in the notes."""

Sha = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]
Text = Annotated[str, Field(min_length=1, max_length=MAX_TEXT)]


class _Stored(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Change(_Stored):
    """One commit of the range, and where its author's own words put it."""

    sha: Sha
    section: Section
    declared: bool  # False when nothing in the message says what kind of change this is
    subject: str
    message: str  # complete, with secrets removed
    description: str  # the subject without "feat(scope):"
    scope: str | None = None
    breaking: str | None = None  # the author's explanation of a declared breaking change
    related: tuple[Sha, ...] = ()  # the other side of a revert
    note: str | None = None
    suggested: Section | None = None  # a hint for the question, never an answer
    author: str
    co_authors: tuple[str, ...] = ()
    date: str
    files: tuple[str, ...] = ()
    incomplete: tuple[str, ...] = ()


class Notice(_Stored):
    code: str
    message: str
    commits: tuple[str, ...] = ()


class Selection(_Stored):
    """The period a release was chosen by. The instants are kept, so that approving it reads the
    same commits again, whatever the settings are by then."""

    since: str  # both days are included
    until: str
    timezone: str
    date_field: Literal["author", "committer"]
    start: str  # UTC, included
    end: str  # UTC, not included


class Connection(_Stored):
    """Why two commits of one item belong together."""

    first: Sha
    second: Sha
    code: str
    text: str


class Item(_Stored):
    """Commits about the same thing. ``topic`` is the scope or word they share, if any.

    Its section, title and text are worked out from its commits and the developer's answers.
    """

    id: str
    commits: tuple[Sha, ...] = Field(min_length=1)
    topic: str | None = None
    connections: tuple[Connection, ...] = ()
    support: tuple[Sha, ...] = ()  # only tests changed, or only documentation if no kind is given


class ChangedSymbol(_Stored):
    path: str
    name: str
    status: str


class FoundTest(_Stored):
    path: str
    confidence: str
    reason: str


class CommitCode(_Stored):
    """What reading the source code of one commit showed."""

    sha: Sha
    symbols: tuple[ChangedSymbol, ...] = ()
    tests: tuple[FoundTest, ...] = ()


class Evidence(_Stored):
    """Written once, when the draft is made. ``changes`` are oldest first and complete.

    Version 1.0, of drafts made before 0.2.0, has nothing after ``notices``.
    """

    schema_version: Literal["1.0", "1.1"] = "1.1"
    kind: Literal["release_evidence"] = "release_evidence"
    run_id: str
    created_at: str
    repository: str
    base: str | None  # neither for a release chosen by dates
    base_sha: Sha | None
    head: str
    head_sha: Sha
    head_tags: tuple[str, ...]
    label: str | None
    audience: Audience
    tone: Tone
    changes: tuple[Change, ...]
    notices: tuple[Notice, ...]
    selection: Selection | None = None
    items: tuple[Item, ...] | None = None
    code: tuple[CommitCode, ...] = ()
    source: Literal["index", "code", "history"] | None = None  # what the items were made from

    def change(self, sha: str) -> Change:
        return next(c for c in self.changes if c.sha == sha)


class Entry(_Stored):
    """One sentence of the notes, and the commits it is about."""

    section: Section
    text: Text
    commits: tuple[Sha, ...] = Field(min_length=1)


class Wording(_Stored):
    """Suggested wording from a coding agent. It answers no question."""

    title: Annotated[str, Field(min_length=1, max_length=120)] | None = None
    summary: Text | None = None
    impact: Text | None = None
    entries: tuple[Entry, ...] = ()


class Reply(_Stored):
    """An answer about something git cannot know. ``text`` is empty for the other two."""

    state: Literal["text", "none", "left_out"]
    text: str = Field(default="", max_length=MAX_TEXT)


class Availability(StrEnum):
    """What the developer knows about the release as a whole. Git knows nothing about it."""

    NOT_DEPLOYED = "not_deployed"
    DEPLOYED = "deployed"
    VERIFIED = "verified"
    UNKNOWN = "unknown"


class Answers(_Stored):
    """The developer's own answers. Only the terminal command writes these."""

    sections: dict[Sha, Section] = {}
    entries: tuple[Entry, ...] = ()
    impact: Reply | None = None
    action: Reply | None = None
    known_issues: Reply | None = None
    title: str | None = None
    summary: str | None = None
    acknowledged: tuple[str, ...] = ()  # codes of notices the developer has read
    left_out: tuple[Sha, ...] = ()  # only technical wording, and the notes may do without
    availability: Availability | None = None
    switched: Literal["on", "off", "unknown"] | None = None  # what is off by default


class Consent(_Stored):
    """Permission to give this release's full commit messages to one AI host."""

    run_id: str
    host: ReleaseHost
    given_at: str

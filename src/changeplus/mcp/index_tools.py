"""MCP tools that answer from the repository index.

They read permissions and settings again for every call, never make, update or repair an index, and
never return source text. The work is in ``core/intelligence.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Literal

from mcp.server import MCPServer
from pydantic import Field

from changeplus.config.paths import Paths
from changeplus.config.settings import Settings
from changeplus.core import intelligence_model as model
from changeplus.core.dates import resolve_report_zone, start_of_day, system_zone_name
from changeplus.core.intelligence import Intelligence, index_status, open_intelligence
from changeplus.mcp.common import READ_ONLY, Author, Day, Repository, day, errors

Branch = Annotated[
    str | None,
    Field(max_length=256, description="An indexed branch. Omit it for the checked-out one."),
]
Commit = Annotated[
    str, Field(min_length=1, max_length=256, description="A full or short SHA, branch or tag.")
]
File = Annotated[
    str, Field(min_length=1, max_length=4096,
               description="A path from the top of the repository, such as src/app.py."),
]  # fmt: skip
Symbol = Annotated[
    str, Field(min_length=1, max_length=300,
               description="The exact name of a function, class or method, such as Session.refresh "
               "or refresh."),
]  # fmt: skip
Text = Annotated[str, Field(min_length=1, max_length=200)]
Offset = Annotated[int, Field(ge=0, le=10_000_000, description="next_offset of the last page.")]
Limit = Annotated[int, Field(ge=1, le=50)]


def add_index_tools(
    server: MCPServer, pick: Callable[[str | None], Path], paths: Paths,
    settings: Callable[[], Settings], git: Path | None,
) -> None:  # fmt: skip
    def ask(repository: str | None, branch: str | None) -> AbstractContextManager[Intelligence]:
        return open_intelligence(pick(repository), branch, paths=paths, settings=settings(),
                                 git=git)  # fmt: skip

    @server.tool(title="Check the repository index", annotations=READ_ONLY)
    def get_index_status(repository: Repository = None) -> model.IndexStatus:
        """Whether the repository is indexed, which branches, and how far behind git they are.

        Use it when another tool says that the index is missing or old. It never updates it.
        """
        with errors():
            return index_status(pick(repository), paths=paths, settings=settings(), git=git)

    @server.tool(title="Get an overview of a repository", annotations=READ_ONLY)
    def get_repository_overview(
        repository: Repository = None, branch: Branch = None
    ) -> model.Overview:
        """The project at a glance: size, age, authors, languages, the files and functions that
        change most, recent commits and recent groups of connected commits. A good first call.
        """
        with errors(), ask(repository, branch) as found:
            return found.overview()

    @server.tool(title="Search the indexed history", annotations=READ_ONLY)
    def search_history(
        *,
        text: Annotated[Text, Field(description="Words that must all be in the commit. Parts of "
                                    "words match. A short SHA is found too.")],
        where: Annotated[Literal["message", "files", "symbols"] | None, Field(
            description="Only search messages, paths, or names of functions and classes."
        )] = None,
        author: Author = None,
        since: Day = None,
        until: Day = None,
        repository: Repository = None,
        branch: Branch = None,
        offset: Offset = 0,
        limit: Limit = 20,
    ) -> model.SearchResults:  # fmt: skip
        """Find commits by words in their message, changed paths, or changed functions and classes.

        Newest first, with what matched, confirmed tests and the group of connected commits.
        since and until are both included.
        """
        with errors(), ask(repository, branch) as found:
            first, last = day(since), day(until)
            zone = resolve_report_zone(settings().report.timezone,
                                       system_name=system_zone_name()).zone  # fmt: skip
            return found.search(
                text, where=where, author=author, offset=offset, limit=limit,
                start=start_of_day(first, zone) if first else None,
                end=start_of_day(last + timedelta(days=1), zone) if last else None,
            )  # fmt: skip

    @server.tool(title="Get the details of a commit", annotations=READ_ONLY)
    def get_commit_details(
        *,
        commit: Commit,
        file: Annotated[File | None, Field(description="Only this changed file.")] = None,
        repository: Repository = None,
        branch: Branch = None,
        offset: Offset = 0,
        limit: Limit = 20,
    ) -> model.CommitDetails:
        """What one commit changed, with evidence: files, functions and classes with line numbers,
        changed places, related tests with the reason, and its group. Pages count files.

        It says where the code changed, not what the change does. Source text is never included.
        """
        with errors(), ask(repository, branch) as found:
            return found.commit(commit, file=file, offset=offset, limit=limit)

    @server.tool(title="Get the history of a file or symbol", annotations=READ_ONLY)
    def get_code_history(
        *,
        file: File | None = None,
        symbol: Symbol | None = None,
        repository: Repository = None,
        branch: Branch = None,
        offset: Offset = 0,
        limit: Limit = 20,
    ) -> model.CodeHistory:
        """Every commit that changed a file, or a function, class or method, newest first.

        Give file, symbol or both. Renames of a file are followed.
        """
        with errors(), ask(repository, branch) as found:
            return found.history(file=file, symbol=symbol, offset=offset, limit=limit)

    @server.tool(title="Find related tests", annotations=READ_ONLY)
    def get_related_tests(
        *,
        commit: Commit | None = None,
        file: File | None = None,
        symbol: Symbol | None = None,
        repository: Repository = None,
        branch: Branch = None,
        offset: Offset = 0,
        limit: Limit = 20,
    ) -> model.RelatedTests:
        """Test files that use the code a commit changed, or that use a file, function or class.

        Give either commit, or file and/or symbol. Each test has the reason: what it imports and
        on which lines it uses it. Tests are never run.
        """
        with errors(), ask(repository, branch) as found:
            return found.tests(commit=commit, file=file, symbol=symbol, offset=offset, limit=limit)

    @server.tool(title="Find related commits", annotations=READ_ONLY)
    def get_related_commits(
        *,
        commit: Commit,
        repository: Repository = None,
        branch: Branch = None,
        offset: Offset = 0,
        limit: Limit = 20,
    ) -> model.RelatedCommits:
        """Commits that belong together with this one, with the reason for every connection: a
        revert, the same issue, later work on a function it added, and so on. Strongest first.
        """
        with errors(), ask(repository, branch) as found:
            return found.related_commits(commit, offset=offset, limit=limit)

    @server.tool(title="Find related files", annotations=READ_ONLY)
    def get_related_files(
        *,
        file: File,
        repository: Repository = None,
        branch: Branch = None,
        offset: Offset = 0,
        limit: Limit = 20,
    ) -> model.RelatedFiles:
        """Files that changed in the same commits as this file, and tests that use it, with the
        commits. Use it to see what else a change to the file may need.
        """
        with errors(), ask(repository, branch) as found:
            return found.related_files(file, offset=offset, limit=limit)

    @server.tool(title="List groups of connected commits", annotations=READ_ONLY)
    def list_feature_groups(
        *,
        text: Annotated[Text | None, Field(
            description="Words that must all be in the group's label or first lines."
        )] = None,
        commit: Commit | None = None,
        file: File | None = None,
        repository: Repository = None,
        branch: Branch = None,
        offset: Offset = 0,
        limit: Annotated[int, Field(ge=1, le=20)] = 10,
    ) -> model.FeatureGroups:  # fmt: skip
        """Groups of commits that belong to one piece of work, with the evidence that connects them.

        Most recently active first. Optionally only the group of a commit, those that touched a
        file, or those with some words.
        """
        with errors(), ask(repository, branch) as found:
            return found.groups(text=text, commit=commit, file=file, offset=offset, limit=limit)

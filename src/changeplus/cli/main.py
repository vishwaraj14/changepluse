"""The ``changeplus`` command line. A thin layer: the work is in ``core``.

Results go to standard output, as Markdown, or as JSON with ``--format json``. Problems go
to standard error. The exit code is 0 for success, 1 if any repository failed, 2 for misuse.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Annotated, TypeVar

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.text import Text

from changeplus import __version__
from changeplus.cli import release as release_ui
from changeplus.config.paths import Paths
from changeplus.config.permissions import code_access_granted, granted_repositories
from changeplus.config.settings import Settings, load_settings
from changeplus.core.access import change_access, create_config, find_repository
from changeplus.core.activity import group_activity
from changeplus.core.changes import ChangesRequest, analyze
from changeplus.core.daily import DailyRequest, run_daily, utc_now
from changeplus.core.dates import load_zone, parse_report_date
from changeplus.core.history import list_reports, report_by_id, reports_of_day, search
from changeplus.core.indexing import delete_index, index_state, refresh_index, search_index
from changeplus.core.migrate import Migration, has_data, has_settings, old_paths, read_record
from changeplus.core.migrate import migrate as bring_over
from changeplus.core.related import analyze_with_tests
from changeplus.core.release import ReleaseDesk, ReleaseRequest, start_release
from changeplus.core.release_model import Audience, ReleaseHost, Tone
from changeplus.core.summary import SummaryRequest, standup, summarize
from changeplus.models import ChangePlusError, ConfigError, ReportMode
from changeplus.reports import activity, groups, snapshot
from changeplus.reports import changes as code_changes
from changeplus.reports import index as index_view
from changeplus.reports.persist import to_json
from changeplus.security.redact import safe_diagnostic, visible
from changeplus.storage.backup import back_up_file, backup_version, list_backups, restore
from changeplus.storage.db import load_migrations

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    pretty_exceptions_enable=False,
    help="Summaries, standups and release notes from your git history. Reports are made on this "
    "computer, and your repositories are only read.",
)


class SearchIn(StrEnum):
    MESSAGE = "message"
    FILES = "files"
    SYMBOLS = "symbols"


class Format(StrEnum):
    MARKDOWN = "markdown"
    JSON = "json"


T = TypeVar("T")
Repo = Annotated[
    list[Path] | None,
    typer.Option("--repo", "-r", help="Repository folder; repeat for several. "
                 "Default: the one you are in.", show_default=False),
]  # fmt: skip
Everything = Annotated[bool, typer.Option("--all", help="Every repository you allowed.")]
Output = Annotated[Format, typer.Option("--format", "-f", help="Output format.")]
Zone = Annotated[
    str | None,
    typer.Option("--timezone", help="Timezone for day boundaries, such as Asia/Kolkata."),
]
Author = Annotated[
    str | None,
    typer.Option("--author", help='Only this person: name, email, or "me" (from config.toml).'),
]


def _day(text: str | None) -> date | None:
    return None if text is None else parse_report_date(text)


def _paths() -> Paths:
    """ChangePlus's folders. The first time, they get what ChangePulse, its old name, kept."""
    paths = Paths.default()
    _tell(bring_over(old_paths(), paths, now=utc_now()))
    return paths


def _tell(done: Migration) -> None:
    if not done.happened:
        return
    lines = ["ChangePulse is now called ChangePlus. The following was copied:"]
    if done.settings_from is not None:
        lines.append(f"  settings and permissions, from {done.settings_from}")
    if done.data_from is not None:
        lines.append(f"  history, reports and releases, from {done.data_from}")
    if done.backup is not None:
        lines.append(f"  a backup of the old database is in {done.backup}")
    lines += [f"  not copied, as it is no ordinary file: {name}" for name in done.not_copied]
    lines.append("The old folders are still there. New reports are kept only in the new ones.")
    for line in lines:
        typer.echo(visible(line), err=True)


def _settings(paths: Paths, timezone: str | None = None) -> Settings:
    settings = load_settings(paths.config_file)
    if timezone is None:
        return settings
    load_zone(timezone)
    return replace(settings, report=replace(settings.report, timezone=timezone))


def _complain(error: ChangePlusError, where: Path | None = None) -> None:
    prefix = f"{safe_diagnostic(where)}: " if where is not None else ""
    console = Console(stderr=True, soft_wrap=True)
    console.print(Text.assemble(("Error: ", "bold red"), f"{prefix}{error.message}"))
    if error.hint:
        console.print(Text(f"  {error.hint}"))


@contextmanager
def _errors() -> Iterator[None]:
    """Turn expected errors into a readable message and exit code 1."""
    try:
        yield
    except ChangePlusError as exc:
        _complain(exc)
        raise typer.Exit(1) from None


def _show(markdown: str) -> None:
    """Rendered in a terminal; plain Markdown when the output goes to a file or program."""
    console = Console()
    if console.is_terminal:
        console.print(Markdown(markdown, hyperlinks=False))
    else:
        sys.stdout.write(markdown)


def _write_json(value: object) -> None:
    sys.stdout.write(to_json(value).decode("utf-8"))


def _repositories(paths: Paths, repo: list[Path] | None, everything: bool) -> list[Path]:
    if everything:
        if repo:
            raise ConfigError("use --repo or --all, not both")
        allowed = granted_repositories(paths.permissions_file)
        if not allowed:
            raise ConfigError(
                "no repository is allowed yet", hint="run changeplus init in a repository"
            )
        return allowed
    return list(dict.fromkeys(find_repository(r) for r in (repo or [Path()])))


def _for_each(
    repositories: list[Path], work: Callable[[Path], T], *, output: Format,
    markdown: Callable[[T], str], data: Callable[[T], object],
) -> None:  # fmt: skip
    """Do the same for every repository. One that fails does not stop the others."""
    results: list[object] = []
    errors: list[object] = []
    for index, repository in enumerate(repositories):
        try:
            done = work(repository)
            shown = markdown(done) if output is Format.MARKDOWN else data(done)
        except ChangePlusError as exc:
            _complain(exc, repository if len(repositories) > 1 else None)
            errors.append({"repository": repository.name, **exc.to_dict()})
            continue
        if output is Format.JSON:
            results.append(shown)
        else:
            _show(("\n" if index and results else "") + str(shown))
            results.append(None)
    if output is Format.JSON:
        _write_json({"results": results, "errors": errors})
    if errors:
        raise typer.Exit(1)


def _version(value: bool) -> None:
    if value:
        typer.echo(f"changeplus {__version__}")
        raise typer.Exit


@app.callback()
def _options(
    version: Annotated[
        bool, typer.Option("--version", callback=_version, is_eager=True, help="Show the version.")
    ] = False,
) -> None:
    pass


def _someone_is_there() -> bool:
    return sys.stdin.isatty()


_EXPLANATION = """\
ChangePlus wants to read the git history of {root}

- It reads commits, authors, dates, messages, file names and line counts. It never
  changes the repository, runs its code, or connects to a network.
- It stores that locally in {data}, with anything that looks like a secret removed
  from messages. It does not store source code.
- If you connect a coding agent, the agent, and the AI service behind it, receives what it
  asks ChangePlus for: commit messages, names, file names and counts. These can be sensitive.
"""

_CODE_EXPLANATION = """\
ChangePlus also wants to read source code in {root}

- For the commits you ask about, it reads the changed Python, JavaScript and TypeScript files,
  to find which functions, classes and methods changed. To find related tests it also reads test
  files and package index files (such as __init__.py) that did not change. It does this on this
  computer, never runs the code, and never opens files such as .env or credentials.
- It keeps names and line numbers. It does not store, show or pass on the source text.
- If you connect a coding agent, the agent, and the AI service behind it, can receive those names
  and line numbers.
"""


@app.command()
def init(
    repo: Repo = None,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Allow access without asking.")] = False,
    author: Annotated[
        str | None, typer.Option("--author", help="Your name as it appears in commits.")
    ] = None,
    code: Annotated[
        bool, typer.Option("--code", help="Also allow reading source code, to find changed "
                           "functions and classes. With --revoke: withdraw only that.")
    ] = False,
    revoke: Annotated[
        bool, typer.Option("--revoke", help="Withdraw access. Reports and index are kept.")
    ] = False,
    show: Annotated[bool, typer.Option("--list", help="List the allowed repositories.")] = False,
) -> None:
    """Allow ChangePlus to read a repository, and create the settings file."""
    with _errors():
        paths = _paths()
        settings = _settings(paths)
        if show:
            for root in granted_repositories(paths.permissions_file):
                source = code_access_granted(paths.permissions_file, root)
                typer.echo(visible(str(root)) + ("  (and source code)" if source else ""))
            return
        if author is not None and (not author.strip() or not author.isprintable()):
            raise ConfigError("the author name must be ordinary text")
        repositories = _repositories(paths, repo, False)
        for root in repositories:
            if not revoke and not yes:
                explanation = _EXPLANATION + ("\n" + _CODE_EXPLANATION if code else "")
                typer.echo(explanation.format(root=visible(str(root)), data=paths.data_dir))
                if not _someone_is_there():
                    raise ConfigError(
                        "nobody can answer here, so access was not allowed",
                        hint="run changeplus init in a terminal, or add --yes if you agree",
                    )
                typer.confirm("Allow this?", abort=True)
            for source in (False, True) if code and not revoke else (code,):
                change = change_access(
                    root, allowed=not revoke, paths=paths, settings=settings, now=utc_now(),
                    code=source,
                )  # fmt: skip
                state = "Not allowed" if revoke else "Allowed"
                what = "source code of " if source else ""
                again = "" if change.changed else " (no change)"
                typer.echo(f"{state}: {what}{visible(str(change.root))}{again}")
        if revoke:
            return
        if create_config(paths, author):
            typer.echo(f"Settings: {paths.config_file}")
        elif author is not None and author != settings.report.author:
            typer.echo(f'Your settings file was not changed. Set author = "..." under [report] in '
                       f"{paths.config_file}")  # fmt: skip
        typer.echo("Next: changeplus changes" if code
                   else "Next: changeplus daily, or changeplus summary")  # fmt: skip


@app.command()
def daily(
    repo: Repo = None,
    everything: Everything = False,
    day: Annotated[
        str | None,
        typer.Option("--date", help="Report the commits dated YYYY-MM-DD instead of new ones."),
    ] = None,
    start: Annotated[
        str | None,
        typer.Option("--from", help="First report only: start after this commit, branch or tag."),
    ] = None,
    no_history: Annotated[
        bool, typer.Option("--no-history", help="Do not use or update history. Needs --date.")
    ] = False,
    timezone: Zone = None,
    output: Output = Format.MARKDOWN,
) -> None:
    """Report the commits that are new since the last daily report, and save the report."""
    with _errors():
        paths = _paths()
        settings, chosen = _settings(paths, timezone), _day(day)
        if no_history and chosen is None:
            raise ConfigError("--no-history needs --date, because new commits are found in history")
        mode = ReportMode.DISCOVERY if chosen is None else ReportMode.ACTIVITY

        def work(root: Path) -> snapshot.Snapshot:
            result = run_daily(
                DailyRequest(root, mode, chosen, start, no_history), paths=paths, settings=settings
            )
            Console(stderr=True, soft_wrap=True).print(Text(f"Saved: {result.folder}"))
            return result.snapshot

        _for_each(_repositories(paths, repo, everything), work, output=output,
                  markdown=lambda s: snapshot.render_markdown(s).decode("utf-8"),
                  data=snapshot.as_dict)  # fmt: skip


@app.command()
def summary(
    repo: Repo = None,
    everything: Everything = False,
    day: Annotated[str | None, typer.Option("--date", help="One day, YYYY-MM-DD.")] = None,
    since: Annotated[str | None, typer.Option("--since", help="First day, YYYY-MM-DD.")] = None,
    until: Annotated[
        str | None, typer.Option("--until", help="Last day, included. Default: today.")
    ] = None,
    start: Annotated[
        str | None,
        typer.Option("--from", help="Start after this commit, branch or tag (not included)."),
    ] = None,
    end: Annotated[
        str | None, typer.Option("--to", help="End at this one (included). Default: HEAD.")
    ] = None,
    last: Annotated[int | None, typer.Option("--last", help="The newest N commits.")] = None,
    author: Author = None,
    timezone: Zone = None,
    output: Output = Format.MARKDOWN,
) -> None:
    """Summarize today, other days, a commit range, or the last N commits. Saves nothing."""
    with _errors():
        paths = _paths()
        settings = _settings(paths, timezone)
        if day is not None and (since is not None or until is not None):
            raise ConfigError("use --date, or --since and --until, not both")
        first, final = _day(day or since), _day(day or until)
        _for_each(
            _repositories(paths, repo, everything),
            lambda root: summarize(
                SummaryRequest(root, first, final, start, end, last, author),
                paths=paths, settings=settings,
            ),
            output=output, markdown=lambda s: snapshot.render_markdown(s).decode("utf-8"),
            data=snapshot.as_dict,
        )  # fmt: skip


@app.command("changes")
def changes_command(
    ref: Annotated[
        str | None, typer.Argument(help="A commit, branch or tag. Default: the newest commit.")
    ] = None,
    repo: Repo = None,
    start: Annotated[
        str | None,
        typer.Option("--from", help="Start after this commit, branch or tag (not included)."),
    ] = None,
    end: Annotated[
        str | None, typer.Option("--to", help="End at this one (included). Default: HEAD.")
    ] = None,
    last: Annotated[int | None, typer.Option("--last", help="The newest N commits.")] = None,
    tests: Annotated[
        bool, typer.Option("--tests", help="Also find the tests that use what changed.")
    ] = False,
    output: Output = Format.MARKDOWN,
) -> None:
    """Show which functions, classes and methods commits changed. Saves nothing."""
    with _errors():
        paths = _paths()
        look = analyze_with_tests if tests else analyze
        _for_each(
            _repositories(paths, repo, False),
            lambda root: look(ChangesRequest(root, ref, start, end, last), paths=paths),
            output=output, markdown=code_changes.changes_markdown, data=code_changes.changes_dict,
        )  # fmt: skip


@app.command("activity")
def activity_command(
    repo: Repo = None,
    everything: Everything = False,
    since: Annotated[str | None, typer.Option("--since", help="First day, YYYY-MM-DD.")] = None,
    until: Annotated[
        str | None, typer.Option("--until", help="Last day, included. Default: today.")
    ] = None,
    start: Annotated[
        str | None,
        typer.Option("--from", help="Start after this commit, branch or tag (not included)."),
    ] = None,
    end: Annotated[
        str | None, typer.Option("--to", help="End at this one (included). Default: HEAD.")
    ] = None,
    last: Annotated[
        int | None, typer.Option("--last", help="The newest N commits. Default: 20.")
    ] = None,
    author: Author = None,
    timezone: Zone = None,
    output: Output = Format.MARKDOWN,
) -> None:
    """Group commits that belong together, with the reasons and related tests. Saves nothing."""
    with _errors():
        paths = _paths()
        settings, first, final = _settings(paths, timezone), _day(since), _day(until)
        if (first, final, start, end, last) == (None,) * 5:
            last = 20
        _for_each(
            _repositories(paths, repo, everything),
            lambda root: group_activity(
                SummaryRequest(root, first, final, start, end, last, author),
                paths=paths, settings=settings,
            ),
            output=output, markdown=groups.groups_markdown, data=groups.groups_dict,
        )  # fmt: skip


@app.command("standup")
def standup_command(
    repo: Repo = None,
    everything: Everything = False,
    day: Annotated[
        str | None, typer.Option("--date", help="Day of the standup. Default: today.")
    ] = None,
    author: Author = None,
    timezone: Zone = None,
    output: Output = Format.MARKDOWN,
) -> None:
    """Prepare a standup update: today's commits and those of the last active day before."""
    with _errors():
        paths = _paths()
        settings, chosen = _settings(paths, timezone), _day(day)
        _for_each(
            _repositories(paths, repo, everything),
            lambda root: standup(root, day=chosen, author=author, paths=paths, settings=settings),
            output=output, markdown=activity.standup_markdown, data=activity.standup_dict,
        )  # fmt: skip


@app.command()
def report(
    run_id: Annotated[
        str | None, typer.Argument(help="A report ID from --list.", show_default=False)
    ] = None,
    repo: Repo = None,
    day: Annotated[str | None, typer.Option("--date", help="Reports made on YYYY-MM-DD.")] = None,
    show: Annotated[bool, typer.Option("--list", help="List the saved reports.")] = False,
    output: Output = Format.MARKDOWN,
) -> None:
    """Show saved daily reports. Default: the newest day that had changes."""
    with _errors():
        paths = _paths()
        settings, chosen = _settings(paths), _day(day)
        repositories = _repositories(paths, repo, False)
        if len(repositories) != 1:
            raise ConfigError("report shows one repository at a time")
        root = repositories[0]
        if sum((run_id is not None, chosen is not None, show)) > 1:
            raise ConfigError("use only one of: a report ID, --date, --list")
        if show:
            runs = list_reports(root, paths=paths, settings=settings)
            if output is Format.JSON:
                _write_json(
                    [{"id": r.id, "date": str(r.report_date), "mode": r.mode} for r in runs]
                )
                return
            for run in runs:
                typer.echo(f"{run.id}  {run.report_date}  {run.mode}")
            return
        reports = (
            [report_by_id(root, run_id, paths=paths, settings=settings)] if run_id is not None
            else reports_of_day(root, chosen, paths=paths, settings=settings)
        )  # fmt: skip
        if output is Format.JSON:
            _write_json([r.data for r in reports])
            return
        for index, stored in enumerate(reports):
            _show(("\n" if index else "") + stored.markdown())


@app.command("search")
def search_command(
    text: Annotated[str, typer.Argument(help="Text in a message or file path, or a SHA.")],
    repo: Repo = None,
    everything: Everything = False,
    since: Annotated[str | None, typer.Option("--since", help="From YYYY-MM-DD.")] = None,
    until: Annotated[str | None, typer.Option("--until", help="To YYYY-MM-DD, included.")] = None,
    author: Author = None,
    limit: Annotated[int, typer.Option("--limit", min=1, max=1000)] = 20,
    indexed: Annotated[
        bool, typer.Option("--indexed", help="Search the index of the checked-out branch, made "
                           "with changeplus index. Finds functions and classes too. Every word "
                           "must match.")
    ] = False,
    where: Annotated[
        SearchIn | None, typer.Option("--in", help="With --indexed: search only here.")
    ] = None,
    every_branch: Annotated[
        bool, typer.Option("--all-branches", help="With --indexed: every indexed branch.")
    ] = False,
    output: Output = Format.MARKDOWN,
) -> None:  # fmt: skip
    """Search the commits that daily reports have stored, or those in the index."""
    with _errors():
        paths = _paths()
        settings, first, final = _settings(paths), _day(since), _day(until)
        if indexed:
            _for_each(
                _repositories(paths, repo, everything),
                lambda root: search_index(
                    root, text, where=where, every_branch=every_branch, author=author, since=first,
                    until=final, limit=limit, paths=paths, settings=settings,
                ),
                output=output, markdown=index_view.search_markdown, data=index_view.search_dict,
            )  # fmt: skip
            return
        if where is not None or every_branch:
            raise ConfigError("--in and --all-branches need --indexed")
        _for_each(
            _repositories(paths, repo, everything),
            lambda root: search(root, text, author=author, since=first, until=final, limit=limit,
                                paths=paths, settings=settings),
            output=output, markdown=activity.search_markdown,
            data=activity.search_dict,
        )  # fmt: skip


def _progress(branch: str, done: int, total: int) -> None:
    # Only for a person: a log file does not need hundreds of lines.
    if sys.stderr.isatty() and (done < total or total > 1000):
        typer.echo(f"{visible(branch)}: {done} of {total} commits", err=True)


@app.command("index")
def index_command(
    repo: Repo = None,
    everything: Everything = False,
    every_branch: Annotated[
        bool, typer.Option("--all-branches", help="Every local branch, not only the checked-out "
                           "one.")
    ] = False,
    rebuild: Annotated[
        bool, typer.Option("--rebuild", help="Delete the index and make it again. Reports are not "
                           "affected.")
    ] = False,
    status: Annotated[
        bool, typer.Option("--status", help="Only show what is in the index.")
    ] = False,
    delete: Annotated[
        bool, typer.Option("--delete", help="Remove the repository from the index. Reports are "
                           "kept.")
    ] = False,
    output: Output = Format.MARKDOWN,
) -> None:  # fmt: skip
    """Store what every commit changed, so that it can be searched. Reads only new commits."""
    with _errors():
        paths = _paths()
        settings = _settings(paths)
        if sum((every_branch or rebuild, status, delete)) > 1:
            raise ConfigError("--status and --delete cannot be used with other index options")
        repositories = _repositories(paths, repo, everything)
        if delete:
            _for_each(
                repositories, lambda root: delete_index(root, paths=paths, settings=settings),
                output=output, markdown=lambda name: f"Removed from the index: {visible(name)}\n",
                data=lambda name: {"kind": "index_deleted", "repository": name},
            )  # fmt: skip
        elif status:
            _for_each(
                repositories, lambda root: index_state(root, paths=paths, settings=settings),
                output=output, markdown=index_view.state_markdown, data=index_view.state_dict,
            )  # fmt: skip
        else:
            _for_each(
                repositories,
                lambda root: refresh_index(root, every_branch=every_branch, rebuild=rebuild,
                                           paths=paths, settings=settings, progress=_progress),
                output=output, markdown=index_view.change_markdown, data=index_view.change_dict,
            )  # fmt: skip


@app.command()
def backup(
    show: Annotated[bool, typer.Option("--list", help="List the backups.")] = False,
    put_back: Annotated[
        str | None, typer.Option("--restore", metavar="NAME", help="Replace the database with this "
                                 "backup. The present one is backed up first.")
    ] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Restore without asking.")] = False,
) -> None:  # fmt: skip
    """Copy the database with history and index, list the copies, or put one back."""
    with _errors():
        paths = _paths()
        database, supported = paths.database_file, len(load_migrations())
        copies = {p.name: p for p in list_backups(database)}
        if show and put_back is not None:
            raise ConfigError("use --list or --restore, not both")
        if show:
            for name, file in copies.items():
                typer.echo(f"{visible(name)}  {file.stat().st_size / 1_000_000:.1f} MB")
            return
        if put_back is None:
            if not database.exists():
                raise ConfigError("there is no database yet")
            typer.echo(f"Saved: {back_up_file(database)}")
            return
        if put_back not in copies:
            raise ConfigError("there is no backup with that name", hint="changeplus backup --list")
        version = backup_version(copies[put_back], supported)
        if not yes:
            if not _someone_is_there():
                raise ConfigError("nobody can answer here", hint="add --yes if you agree")
            typer.confirm("Reports made after this backup will no longer be listed. Their files "
                          "are kept, and the present database is backed up. Continue?", abort=True)
        before = restore(copies[put_back], database, supported)
        typer.echo(f"Restored: {visible(put_back)}")
        if before is not None:
            typer.echo(f"The database from before: {before}")
        if version < supported:
            typer.echo("This backup is from an older version of ChangePlus. The next command of "
                       "this version will upgrade it again.")  # fmt: skip


@app.command()
def release(
    base: Annotated[
        str | None,
        typer.Option("--base", help="The previous version: a commit, tag or branch. Not included."),
    ] = None,
    head: Annotated[
        str | None, typer.Option("--head", help="The new version. Included. Default: HEAD.")
    ] = None,
    since: Annotated[
        str | None,
        typer.Option("--since", metavar="YYYY-MM-DD", help="Instead of --base: the first day, in "
                     "your report timezone."),
    ] = None,
    until: Annotated[
        str | None,
        typer.Option("--until", metavar="YYYY-MM-DD", help="With --since: the last day, included. "
                     "Default: today."),
    ] = None,
    audience: Annotated[
        Audience, typer.Option("--audience", help="Who will read the notes.")
    ] = Audience.NON_TECHNICAL,
    tone: Annotated[Tone, typer.Option("--tone", help="How they should sound.")]
    = Tone.PROFESSIONAL,
    label: Annotated[
        str | None, typer.Option("--label", help='Version name in the title, such as "1.4".')
    ] = None,
    repo: Annotated[
        Path | None, typer.Option("--repo", "-r", help="Default: the one you are in.")
    ] = None,
    approve: Annotated[
        str | None,
        typer.Option("--approve", metavar="RUN_ID", help="Answer the questions of a draft and "
                     "approve it. This creates release-notes.md."),
    ] = None,
    share: Annotated[
        str | None,
        typer.Option("--share", metavar="RUN_ID", help="Allow an AI host to read the full commit "
                     "messages of one draft."),
    ] = None,
    host: Annotated[
        ReleaseHost, typer.Option("--host", help="With --share: the AI host that may read them.")
    ] = ReleaseHost.CLAUDE_CODE,
    show: Annotated[bool, typer.Option("--list", help="List drafts and approved releases.")]
    = False,
) -> None:  # fmt: skip
    """Make release notes for a range of commits. Only creates local files; sends nothing."""
    with _errors():
        paths = _paths()
        settings = _settings(paths)
        root = find_repository(repo or Path())
        ways = (base, since, approve, share)
        if sum(way is not None for way in ways) + show != 1 or (until and not since):
            raise ConfigError(
                "use one of --base, --since, --approve, --share or --list; --until needs --since",
                hint="for example: changeplus release --base v1.0 --head HEAD",
            )
        if base is not None or since is not None:
            days = [parse_report_date(d) if d else None for d in (since, until)]
            draft = start_release(
                ReleaseRequest(root, base, head or "HEAD", audience, tone, label, *days),
                paths=paths, settings=settings,
            )  # fmt: skip
            release_ui.show_draft(draft)
            return
        desk = ReleaseDesk(root, paths=paths, settings=settings)
        if show:
            release_ui.list_releases(desk)
            return
        if not _someone_is_there():
            raise ConfigError(
                "this needs your own answers, so it only works in a terminal",
                hint="run the same command yourself in a terminal",
            )
        if share is not None:
            release_ui.ask_to_share(desk, share, host)
        elif approve is not None:
            with desk.review(approve) as review:
                release_ui.approve(review, _show)


@app.command()
def migrate() -> None:
    """Copy settings and history from ChangePulse, the old name. The first command does this too."""
    with _errors():
        paths, old = Paths.default(), old_paths()
        done = bring_over(old, paths, now=utc_now())
        _tell(done)
        if done.happened:
            return
        record = read_record(paths)
        if record is not None:
            typer.echo(f"Already copied on {visible(str(record.get('at')))} from "
                       f"{visible(str(record.get('from')))}. Nothing was changed.")  # fmt: skip
        elif has_data(old) or has_settings(old):
            typer.echo("Nothing was copied: ChangePlus already has settings or history of its own, "
                       "and the two are not merged.")  # fmt: skip
        else:
            typer.echo("There is nothing from ChangePulse to copy.")


@app.command()
def mcp(
    repo: Repo = None,
    release_host: Annotated[
        ReleaseHost | None,
        typer.Option("--release-host", help="Also offer the release wording tools, to this AI "
                     "host. Without it every tool only reads."),
    ] = None,
) -> None:  # fmt: skip
    """Serve the allowed repositories to a coding agent over standard input and output."""
    # Imported here so that the other commands start quickly.
    from changeplus.mcp.server import build_server  # noqa: PLC0415

    with _errors():
        paths = _paths()
        settings = _settings(paths)
        for folder in repo or []:
            # Searching upwards from a wrong path could reach some other repository.
            if not folder.is_dir():
                raise ConfigError(
                    f"--repo {folder} is not a folder",
                    hint="if it contains ${...}, your AI host did not fill it in; write the full "
                    "path of the project instead",
                )
        wanted = [*(repo or [Path()]), *(Path(r) for r in settings.allowed_repos)]
        repositories = list(dict.fromkeys(find_repository(r) for r in wanted))
        build_server(repositories, paths=paths, release_host=release_host).run(transport="stdio")


def main() -> None:
    app()

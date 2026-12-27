# ChangePlus

**Your development history, made useful.**

ChangePlus turns your Git history into daily summaries, standup updates and release notes, and answers questions about
it: who changed a function, which tests use a file, which commits belong together. It is a command-line tool, a
[plugin for Claude Code](plugins/claude-code/README.md) and an [MCP server](docs/mcp.md).

**It is local-first.** It runs on your computer, reads only the repositories you allow, never changes them, and needs
no account. It has no AI model of its own: reports are made from Git's records by fixed rules. If you want, your own
AI assistant can use it as a source of evidence.

- **Reports:** [daily summaries](docs/daily-reports.md) of what is new, standup updates, any period or range
- **Code:** the [functions, classes and tests](docs/code-changes.md) behind a commit, for Python, JavaScript and
  TypeScript
- **History:** a [local index](docs/index-search.md) of everything a branch changed, and groups of related commits
- **Releases:** [notes your readers understand](docs/release-notes.md), and a changelog with every commit, approved
  by you

> **Status: early development, tested on Linux.** See
> [what works today](#what-works-today).

## Why not just `git log`?

Git has all the facts, and for a single question it is hard to beat. In our [benchmarks](docs/benchmarks.md), `git log`
answered most questions just as well and many times faster, if you know the right command. ChangePlus is for what Git
leaves to you:

| | Plain Git | ChangePlus |
|---|---|---|
| "What is new since my last report?" | You remember where you stopped | It remembers |
| Which functions and methods a commit changed | You read the diff | Listed by name, with line numbers |
| Which tests use the changed code | You search for imports | Listed, with the line that shows it |
| Commits of one piece of work | You search for words | Grouped, with the reason for each connection |
| Release notes | You write them | A draft from evidence, questions for what Git cannot know, and your approval |
| What an AI assistant may see | Everything its commands can reach | From ChangePlus: only allowed repositories, without source text or email addresses |

## What you get

`changeplus standup --author me`, run on the [demo project](docs/getting-started.md):

> # Standup: shop
>
> Friday, 2026-12-25 · Maya Rao · main
>
> **Thursday, 2026-12-24**
>
> - feat(api)!: require a token for /orders `eac3b60806`
> - chore: remove unused settings `8768387ed3`
>
> **Friday, 2026-12-25**
>
> - fix(login): show an error for a wrong password `7f85fdac3f`
> - feat(login): add a password reset page `01267ace29`
>
> **Blockers and next steps**
>
> Git does not record blockers or plans. Add them yourself.

`changeplus release`, for the customers of the same project:

> # shop 1.1
>
> This release includes 1 important change, 2 new features, 1 improvement and 2 bug fixes. Some
> readers need to take action.
>
> **Important changes**
>
> - Partners must send an access token with every request.
>
> **What's new**
>
> - Add coupon codes at checkout.
> - Add a password reset page.
>
> **Improvements**
>
> - Product search answers faster.
>
> *(shortened)*

## Install

You need Linux, git and [uv](https://docs.astral.sh/uv/getting-started/installation/). uv also
provides Python if you do not have version 3.11 or later.

```sh
uv tool install "changeplus-dev[code-intelligence]"
changeplus --version
```

The package is called `changeplus-dev`; the command is `changeplus`.

If `changeplus` is not found, run `uv tool update-shell` and open a new terminal. The
[installation guide](docs/installation.md) covers pip, installing from source, updating and removing.
If you have version 0.1.0, follow [Upgrading](docs/upgrading.md).

## Your first report

Go to a Git repository of your own and allow ChangePlus to read it. Use your name as it appears
in your commits:

```sh
cd /path/to/your/project
changeplus init --author "Your Name"
changeplus summary --last 5
changeplus daily
```

`summary` only shows a report. `daily` also saves it, and next time reports only what is new.

**Want to try it without touching your own projects?** The
[getting started guide](docs/getting-started.md) uses a small demo project that you can delete
afterwards.

## Commands

| Command | What it does |
|---|---|
| `changeplus init` | Allows ChangePlus to read a repository. `--revoke` withdraws that, `--list` shows what is allowed. |
| `changeplus daily` | Reports the commits that are new since the last daily report, and saves the report |
| `changeplus standup` | Today's commits and those of the last active day before |
| `changeplus summary` | Today's commits. Also `--date`, `--since` and `--until`, `--from` and `--to`, or `--last 5` |
| `changeplus changes` | Shows which functions, classes and methods commits changed. Needs an [extra and your permission](docs/code-changes.md). |
| `changeplus activity` | Groups commits that belong together and says why. Best with the same [extra and permission](docs/code-changes.md#grouped-activity). |
| `changeplus report` | Shows saved daily reports; `--list` lists them |
| `changeplus search login` | Searches the commits that daily reports have stored. With `--indexed`, everything in the index. |
| `changeplus index` | Makes or updates an [index](docs/index-search.md) of what every commit changed |
| `changeplus backup` | Copies the database, lists the copies, or [puts one back](docs/index-search.md#backups) |
| `changeplus release --base v1.0` | Drafts release notes for everything after `v1.0` |
| `changeplus migrate` | Copies settings and history from version 0.1.0. The first command does it too |
| `changeplus mcp` | Serves the allowed repositories to an AI coding assistant |

The reporting commands accept `--format json`. Most accept `--author me` for only your commits and
`--all` for every repository you allowed. The [command reference](docs/cli.md) has all options and settings.

## Use it from an AI coding assistant

`changeplus mcp` is a local [MCP server](docs/mcp.md). Your assistant asks it "What did I work on today?" or "Who
changed this function?", gets commits, files and reasons, and writes the answer with SHAs that you can check. The tools
only read, with one exception in Claude Code: it can save draft wording for a release that you agreed to share.

In Claude Code, with ChangePlus installed:

```sh
claude plugin marketplace add vishwaraj14/changepluse
claude plugin install changeplus@changeplus
```

| Assistant | Status | Tested |
|---|---|---|
| [Claude Code](plugins/claude-code/README.md) | Tested on Linux | Installing, updating and removing the plugin; its four skills, checked against Git |
| [Codex](docs/integrations/codex.md) | Partially verified | Codex CLI starts the server and calls the tools. Answers from a signed-in Codex, the IDE extension and the desktop app are not tested. |
| [Cursor](docs/integrations/cursor.md) | Partially verified | Cursor's command line starts the server and lists the tools. Tool calls, answers and the desktop app are not tested. |
| Grok Build | Not tested | |

## Privacy

- **Nothing leaves your computer through ChangePlus.** Its commands open no network connection.
- **You decide for each repository,** and separately for [source code](docs/privacy.md#permissions). Source code is
  read to find names and line numbers. It is not stored or shown.
- **An AI assistant is different.** If you connect one, it sends what ChangePlus gives it to its provider: SHAs, first
  lines of messages, author names, dates, file names and line counts, and names of functions and tests if you allowed
  source code. Full messages only for a release that you share.
- Recognizable secrets are removed from messages. Anything else someone typed there stays. Read a report before you
  share it.

[Privacy and security](docs/privacy.md) says what is stored where, and how to delete it.

## What works today

| | |
|---|---|
| **Implemented and tested** (Linux) | Daily reports, standups, summaries, search and index, release notes and changelogs, the MCP server, the Claude Code plugin |
| **Partially verified** | Codex and Cursor, as described above |
| **Not yet supported** | Windows (opening a repository is refused), macOS (never tested), uncommitted work, SHA-256 repositories |

ChangePlus reports what commit messages say and, if you allow it, where the code changed. Groups of commits and
related tests are suggestions with reasons. It does not check what the code does, and commit dates can be set by
anyone. The [limitations](docs/limitations.md) are worth reading before you rely on a report.

## Documentation

**Start:** [Getting started](docs/getting-started.md) with a demo project · [Installation](docs/installation.md) ·
[Troubleshooting](docs/troubleshooting.md)

**Use:** [Daily reports, standups and search](docs/daily-reports.md) ·
[Changed functions and classes](docs/code-changes.md) · [The index](docs/index-search.md) ·
[Release notes](docs/release-notes.md) · [Command reference](docs/cli.md)

**With an AI assistant:** [Claude Code plugin](plugins/claude-code/README.md) · [MCP server](docs/mcp.md) ·
[Codex](docs/integrations/codex.md) · [Cursor](docs/integrations/cursor.md)

**Before you rely on it:** [Privacy and security](docs/privacy.md) · [Limitations](docs/limitations.md) ·
[Benchmarks](docs/benchmarks.md) · [Architecture](docs/architecture.md)

[Changelog](CHANGELOG.md)

## Contributing

Bug reports and pull requests are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md). Please report
security problems privately, as described in [SECURITY.md](SECURITY.md).

## License

Copyright 2026 Vishwaraj14. Licensed under the [Apache License 2.0](LICENSE).

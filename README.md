# ChangePlus

**Your development history, made useful.**

ChangePlus turns your Git history into daily summaries, standup updates and release notes. It is
a command-line tool that runs on your computer, reads only the repositories you allow, and never
changes them.

- **Daily development summaries** of what is new since the last report
- **Standup updates** with today's work and the last active day before it
- **Summaries of any period or range**: a day, a week, or everything between two versions
- **Changed functions and classes** of a commit, for Python, JavaScript and TypeScript (optional)
- **Commit search** across the days you have reported, or a [whole branch](docs/index-search.md) with its
  files, functions and tests
- **Release notes your customers can read**, checked and approved by you
- **Technical changelogs** that list every commit of a release once
- **Answers in your AI coding assistant**, through a local MCP server

> **Status: early development, tested on Linux.** See
> [what works today](#what-works-today).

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

> **ChangePlus was called ChangePulse** before version 0.2.0. Your settings and reports come along: see
> [Moving from ChangePulse](docs/installation.md#moving-from-changepulse).

## Install

You need Linux, git and [uv](https://docs.astral.sh/uv/getting-started/installation/). uv also
provides Python if you do not have version 3.11 or later.

```sh
uv tool install changeplus-dev
changeplus --version
```

The package is called `changeplus-dev`; the command is `changeplus`.

If `changeplus` is not found, run `uv tool update-shell` and open a new terminal. The
[installation guide](docs/installation.md) covers pip, installing from source, updating and removing.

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
| `changeplus migrate` | Copies settings and history from [ChangePulse](docs/installation.md#moving-from-changepulse), the old name |
| `changeplus mcp` | Serves the allowed repositories to an AI coding assistant |

The reporting commands accept `--format json`. Most accept `--author me` for only your commits and
`--all` for every repository you allowed. `changeplus COMMAND --help` lists all options.

Read more: [daily reports, standups and search](docs/daily-reports.md) ·
[release notes and changelogs](docs/release-notes.md)

## Use it from an AI coding assistant

`changeplus mcp` is a local [MCP](https://modelcontextprotocol.io/) server. Your assistant can then
answer "What did I work on today?" or "What changed since v1.0?" from your real commits. Its
tools read only the repositories you allowed. They change nothing, with one exception in Claude Code: it can save
draft wording for a release that you agreed to share.

After [`changeplus index`](docs/index-search.md) it can also answer "Who changed this function?", "Which
tests use this file?" and "What else belongs to this commit?", with the commits and the reasons. See
[questions about the index](docs/index-search.md#from-an-ai-coding-assistant).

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

- **The command line works locally.** ChangePlus's own commands read Git and write files on your
  computer. They do not contact any service and need no account.
- **An AI assistant is different.** If you connect one, it sends what ChangePlus gives it to its
  AI provider: commit SHAs, the first lines of messages, author names, dates, file names and line
  counts. If you also allowed reading source code and made an index, it can get the names and line numbers of
  functions, classes and tests too. This is optional.
- **Full commit messages** are given to an assistant only after you allow it in a terminal, for one
  release at a time. This works only with Claude Code.
- **Source text and authors' email addresses are left out** of reports and of what assistants get.
- **Source code is read only if you allow it** with `changeplus init --code`, a separate permission.
  ChangePlus then finds the names and line numbers of changed functions and of tests that use them, on
  your computer. It does
  not store or show the code.
- Recognizable secrets are removed from commit messages. Anything else someone typed there, such as
  a customer's name or address, stays. Read a report before you share it.

## What works today

| | |
|---|---|
| **Implemented and tested** (Linux) | Daily reports, standups, summaries, search and index, release notes and changelogs, the MCP server, the Claude Code plugin |
| **Partially verified** | Codex and Cursor, as described above |
| **Not yet supported** | Windows (opening a repository is refused), macOS (never tested), uncommitted work, SHA-256 repositories |

ChangePlus reports what commit messages say and, if you allow it, where the code changed. Groups of commits and related tests are suggestions with reasons. It does
not check what the code does, and commit
dates can be set by anyone. The [limitations](docs/limitations.md) are worth reading before you
rely on a report.

## Documentation

- [Getting started](docs/getting-started.md) with the demo project
- [Installation](docs/installation.md)
- [Daily reports, standups and search](docs/daily-reports.md)
- [Changed functions and classes](docs/code-changes.md)
- [The index: search everything a branch changed](docs/index-search.md)
- [Release notes and changelogs](docs/release-notes.md)
- [Limitations](docs/limitations.md)
- [Architecture](docs/architecture.md): how it works, and which tests check each guarantee
- [Changelog](CHANGELOG.md)

## Contributing

Bug reports and pull requests are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md). Please report
security problems privately, as described in [SECURITY.md](SECURITY.md).

## License

Copyright 2026 Vishwaraj14. Licensed under the [Apache License 2.0](LICENSE).

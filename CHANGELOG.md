# Changelog

Changes that users of ChangePlus will notice. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## 0.2.0 (not released)

### Upgrade from 0.1.0

```sh
uv tool uninstall changepulse-dev
uv tool install "changeplus-dev[code-intelligence]"
changeplus summary
```

- The package is `changeplus-dev` and the command is `changeplus`. Commands, options, MCP tools and reports work
  as before.
- The first command copies your settings, permissions, history and reports to the new folders, and keeps
  a backup of the database. The old folders are not deleted. `migrate` shows what was done.
- `uv tool upgrade` does not do this, because `changeplus-dev` is a new package. Change scripts and assistants that
  start the 0.1.0 command to `changeplus`. [Details, and how to go back](docs/upgrading.md).
- In Claude Code, install the [plugin](plugins/claude-code/README.md#install). If you allowed its tools by name,
  allow them again under `mcp__plugin_changeplus_changeplus__`.
- In JSON reports, `generator.name` is `changeplus`.

### Added

- `changes`: the functions, classes and methods that commits added, modified or removed, for Python,
  JavaScript and TypeScript. It needs the new `code-intelligence` extra. See
  [Changed functions and classes](docs/code-changes.md).
- `changes --tests`: the test files that use what a commit changed, with the lines and the import that
  show it.
- `activity`: commits grouped by what connects them, with the reason for every connection.
- `index` and `search --indexed`: an index of a whole branch, with changed files, functions and classes,
  related tests and groups. Later runs read only new commits. See [The index](docs/index-search.md).
- `mcp`: nine more read-only tools that answer from the index: overview, search, details of a commit, history
  of a file or function, related tests, commits and files, groups, and the state of the index. They have
  output schemas and pages. No tool makes or updates an index. The three earlier tools did not change. See
  [From an AI coding assistant](docs/index-search.md#from-an-ai-coding-assistant).
- `release`: commits about the same thing become one item with one sentence, and with the reasons, files,
  functions and tests in the JSON. It uses the index if that has all commits.
- `release --since` and `--until`: choose the commits by date instead of `--base`.
- `release --audience technical`: every item with its files, functions, tests and status.
- `release`: at most nine questions for a draft, where 0.1.0 asked about every commit. What the notes say about
  deployment and production comes only from your answer. Drafts from 0.1.0 still open.
- Claude Code plugin: it can be installed from this repository, which is now a plugin marketplace. See
  [the plugin's page](plugins/claude-code/README.md#install).
- Claude Code plugin: four skills. `repository-history` answers questions about the index and `standup` prepares
  a standup. `daily-summary` is now called `daily-report`, and `release-notes` is `release-preparation`.
- Claude Code plugin: it also finds ChangePlus if Claude Code was not started from a terminal, and says how to
  install it if it is missing.
- `backup`: copies the database, lists the copies, or puts one back. A copy is also made automatically before
  a new version changes the database.
- `init --code`: a separate permission for reading source code. Repositories you allowed before keep
  their access to commits only.

- Documentation: a [command reference](docs/cli.md), the [MCP server](docs/mcp.md),
  [privacy and security](docs/privacy.md), [troubleshooting](docs/troubleshooting.md) and
  [benchmarks](docs/benchmarks.md), which also say where plain Git is the better choice.
- Python 3.14 and 3.15 are tested.

### Good to know

- The database gets new tables for the index the first time this version uses it. Reports are not changed.
- If you go back to 0.1.0, it uses the old folders. What you did with ChangePlus is not in them.

## 0.1.0

The first version, published on PyPI as `changepulse-dev`.

### Added

- `init`: allow a repository, withdraw access, list what is allowed
- `daily`: a saved report of the commits that are new since the last one
- `standup` and `summary`: today, a day, a period, a commit range or the last commits
- `report` and `search`: earlier reports, and the commits they stored
- `release`: release notes for four audiences and a technical changelog, approved in a terminal
- `mcp`: a local server with three read-only tools for AI coding assistants
- A Claude Code plugin, and example settings for Codex and Cursor (both partially verified)
- A demo project to try everything without using your own repositories

### Known limits

- Tested on Linux only. See [Limitations](docs/limitations.md).

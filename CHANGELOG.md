# Changelog

Changes that users of ChangePulse will notice. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## 0.2.0 (not released)

### Added

- `changes`: the functions, classes and methods that commits added, modified or removed, for Python,
  JavaScript and TypeScript. It needs the new `code-intelligence` extra. See
  [Changed functions and classes](docs/code-changes.md).
- `changes --tests`: the test files that use what a commit changed, with the lines and the import that
  show it.
- `activity`: commits grouped by what connects them, with the reason for every connection.
- `init --code`: a separate permission for reading source code. Repositories you allowed before keep
  their access to commits only.

### Good to know

- If you go back to 0.1.0 after using `init --code`, it still reads your permissions but refuses to
  change them. Run `changepulse init --revoke --code` first.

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

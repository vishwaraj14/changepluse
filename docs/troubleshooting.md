# Troubleshooting

## Installing

| You see | Do this |
|---|---|
| `changeplus: command not found` | Run `uv tool update-shell` and open a new terminal |
| "git was not found", or "is too old" | Install git 2.30 or later |
| Opening a repository is refused on Windows | Windows is [not supported](limitations.md#platforms) |

## Reading a repository

| You see | Do this |
|---|---|
| "may not read the history of" | Run `changeplus init` in the repository |
| "may not read the source code of" | Run `changeplus init --code`, if you agree |
| "is owned by another user", or a message about `include.path`, `--shared` or `--reference` | ChangePlus [refuses these](limitations.md#repositories-that-are-refused). Use an ordinary clone of your own. |
| `shallow_clone`, or old commits are missing | Run `git fetch --unshallow` |
| "the range has N commits, and at most 200" | Choose a shorter range, or use `changeplus index` |

## Results

| You see | Reason |
|---|---|
| A commit is missing | It is on another branch, or not committed yet. ChangePlus reads the checked-out branch. |
| `search` finds nothing | It knows only reported commits. Run `changeplus index` and add `--indexed`. |
| `search --indexed` finds no functions | The index was made before you allowed source code, or the language is not supported. Run `changeplus index`. |
| "The index of main is out of date" | Run `changeplus index` |
| `search --indexed` finds fewer commits for a renamed file | It looks for the words you typed. Search for the old name too, or ask through [MCP](mcp.md), which follows renames. |
| Commits you already saw are listed as new | The branch was rebased |
| "does not know your name", or `--author me` finds nothing | Run `git log -1 --format=%an` and put that name in `config.toml`, under `[report] author` |
| A day begins at the wrong time | Set `timezone` under `[report]` |

## Speed

| You see | Reason |
|---|---|
| The first `changeplus index` takes minutes | With source code it reads every version of the changed files. Later runs are short. See [Benchmarks](benchmarks.md). |
| It is too slow for a very large history | Withdraw the permission for code first: `changeplus init --revoke --code`. Without it, 18,000 commits took under a minute. |

You can stop `changeplus index` with Ctrl+C. The next run continues where it stopped.

## AI assistants

See the page of your assistant: [Claude Code](../plugins/claude-code/README.md#problems),
[Codex](integrations/codex.md), [Cursor](integrations/cursor.md). The errors of the tools are in
[MCP server](mcp.md#errors).

## Database

| You see | Do this |
|---|---|
| "is open to other users" | Run the `chmod` command from the message |
| `run_in_progress` | Another ChangePlus is working on this repository. Wait for it. |
| "the history database has schema version … newer than" | Update ChangePlus, or [restore a backup](index-search.md#backups) |

## Report a bug

Open an [issue](https://github.com/vishwaraj14/changepluse/issues) with the output of `changeplus --version` and
`git --version`, and the steps with an invented repository. Do not include private code or messages. Security
problems: see [SECURITY.md](../SECURITY.md).

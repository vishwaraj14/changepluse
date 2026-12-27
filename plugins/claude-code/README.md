# ChangePlus for Claude Code

Ask Claude about your recent git work. ChangePlus runs on your computer; Claude Code sends what
it receives to Anthropic ([details](#what-claude-receives)). The plugin is not in a plugin
marketplace: you load it from a copy of this repository.

## Install

[Install ChangePlus](../../docs/installation.md) first. You also need Claude Code.

The plugin was called `changepulse` before. If you allowed its tools by name, allow them again under
`mcp__plugin_changeplus_changeplus__`.

## Allow a repository

In the project you want to ask about:

```sh
changeplus init --author "Your Name"
```

Use your name as it appears in your commits, so that "my commits" works.

## Start Claude Code with the plugin

```sh
claude --plugin-dir /path/to/changeplus/plugins/claude-code
```

Then ask, for example:

- What did I work on today?
- Summarize my last five commits.
- Prepare my standup update.
- What changed between v1.0 and HEAD?

`/changeplus:daily-summary`, `/changeplus:repository-history` and `/changeplus:release-notes` start the skills
directly. `/mcp` shows whether the server runs.

## Questions about the code's history

Make an [index](../../docs/index-search.md) first, and again when you want new commits in it:

```sh
changeplus init --code    # optional: also functions, classes and related tests
changeplus index
```

Then ask, for example:

- Who changed `Session.refresh`, and in which commits?
- Which tests use `src/auth/login.py`?
- What usually changes together with this file?
- Which commits belong to the work on session expiry?

Claude cannot make or update the index. It tells you when it is missing or old.

## Release notes

1. In a terminal: `changeplus release --base v1.3 --head HEAD --audience business`
2. In a terminal: `changeplus release --share RUN_ID`, if you agree to share the full messages
3. In Claude Code: "Improve the wording of release RUN_ID"
4. In a terminal: `changeplus release --approve RUN_ID`

Claude can only change the draft wording of that run. It cannot answer the questions, approve,
or create `release-notes.md`. Steps 2 and 3 are optional.

## What Claude receives

Commit SHAs, messages' first lines, author names, dates, file names and line counts, with
recognizable secrets removed. If you allowed reading source code and made an index: also names and line
numbers of functions, classes and tests. Never source files or authors' email addresses. Full commit messages are given only
for a release you allowed with `--share`, one release at a time. Claude Code
sends what it receives to Anthropic, as it does with everything in a conversation.

By default the server offers only the project you started Claude Code in. To add others, allow
them with `changeplus init` and list them in `config.toml` (its path is shown by
`changeplus init`):

```toml
allowed_repos = ["/path/to/other-project"]
```

## Problems

| You see | Do this |
|---|---|
| The server does not start | Check that `changeplus --version` works in the same terminal |
| `setup_required` | Run `changeplus init` in the project |
| `index_not_found` | Run `changeplus index` in the project |
| `code_access_required` | Run `changeplus init --code`, if you agree, then `changeplus index` |
| `consent_required` | Run `changeplus release --share RUN_ID` in a terminal, if you agree |
| "does not know your name" | Set `author = "Your Name"` under `[report]` in `config.toml` |

## Remove

Leave out `--plugin-dir`, then run `uv tool uninstall changeplus-dev`. Your settings, history and
reports stay; `changeplus init` and `changeplus daily` print the folders if you want to delete
them.

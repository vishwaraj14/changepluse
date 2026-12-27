# ChangePlus for Claude Code

Ask Claude about your repository's history. ChangePlus runs on your computer and reads only the repositories
you allow; Claude Code sends what it receives to Anthropic ([details](#what-claude-receives)).

## What you need

- Linux, git, and [Claude Code](https://code.claude.com/docs/en/setup).
- [uv](https://docs.astral.sh/uv/getting-started/installation/), or Python 3.11 or later with pip.

ChangePlus itself needs no account and no API key.

## Install

**1. ChangePlus.** The plugin starts the program that is on your computer. It does not contain or install it.

```sh
uv tool install "changeplus-dev[code-intelligence]"
changeplus --version
```

[Installation](../../docs/installation.md) has other ways, and what to do if the command is not found.

**2. Allow a repository.** In the project you want to ask about:

```sh
changeplus init --author "Your Name"
```

Use your name as it appears in your commits, so that "my commits" works.

**3. The plugin:**

```sh
claude plugin marketplace add vishwaraj14/changepluse
claude plugin install changeplus@changeplus
```

Then start Claude Code in the project. `/mcp` shows whether the server runs.

If you used the plugin under its old name, `changepulse`, and allowed its tools by name, allow them again under
`mcp__plugin_changeplus_changeplus__`.

## Ask

| Skill | Ask, for example |
|---|---|
| `/changeplus:daily-report` | What did I work on today? What changed between v1.0 and HEAD? |
| `/changeplus:standup` | Prepare my standup update. |
| `/changeplus:repository-history` | Who changed `Session.refresh`, and in which commits? |
| `/changeplus:release-preparation` | Improve the wording of release RUN_ID. |

Claude chooses the skill from your question. You can also type its name. Claude Code asks before it uses a skill
for the first time. If you agree, that skill may use the ChangePlus tools it needs without asking for each one.
With `claude -p` nobody can be asked, so allow the skills there with `--allowedTools "Skill(changeplus:*)"`.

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
| The server does not start, or `/mcp` shows it as failed | Run `changeplus --version` in a terminal. If the command is not found, install ChangePlus (step 1). Then start Claude Code again. |
| `changeplus --version` works, but the server still does not start | The plugin looks in your `PATH`, in uv's folder for commands and in `~/.local/bin`. If ChangePlus is somewhere else, for example in a virtual environment, add that folder to your `PATH` and start Claude Code from that terminal. |
| You installed ChangePlus, but `claude -p` still has no ChangePlus tools | It tries a failed server again only after 15 minutes. Wait, or start `claude` and reconnect in `/mcp`. |
| `setup_required` | Run `changeplus init` in the project |
| `index_not_found` | Run `changeplus index` in the project |
| `code_access_required` | Run `changeplus init --code`, if you agree, then `changeplus index` |
| `consent_required` | Run `changeplus release --share RUN_ID` in a terminal, if you agree |
| "does not know your name" | Set `author = "Your Name"` under `[report]` in `config.toml` |
| `Plugin "changeplus" not found` | Run `claude plugin marketplace update changeplus`, then install again |

## Update

Update both, so that they fit together, and start Claude Code again:

```sh
uv tool upgrade changeplus-dev
claude plugin marketplace update changeplus
claude plugin update changeplus@changeplus
```

## Remove

```sh
claude plugin uninstall changeplus@changeplus
claude plugin marketplace remove changeplus
uv tool uninstall changeplus-dev
```

Your settings, history and reports stay. `changeplus init` and `changeplus daily` print the folders, if you want
to delete them too.

## Try a copy of this repository

To test a change to the plugin without installing it:

```sh
claude --plugin-dir /path/to/changepluse/plugins/claude-code
```

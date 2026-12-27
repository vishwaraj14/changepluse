# Privacy and security

ChangePlus is local-first. It has no server, no account, no telemetry and no AI model of its own. Its commands open
no network connection.

## Permissions

ChangePlus reads nothing until you allow it, for each repository.

| Permission | Command | What it allows |
|---|---|---|
| History | `changeplus init` | Commits, authors, dates, messages, names of changed files and line counts |
| Source code | `changeplus init --code` | Reading Python, JavaScript and TypeScript files from Git, to find changed functions and the tests that use them |
| Messages of one release | `changeplus release --share ID` | Claude Code may read the full messages of that draft |

- `changeplus init --list` shows them, and `changeplus init --revoke` withdraws them.
- After `--revoke --code`, functions and tests are no longer shown, also if they are still in the index.
- `.env` files and other files that are not source code are never opened.

## What ChangePlus does with a repository

It runs `git` with a fixed list of reading commands. It never commits, pushes, fetches, checks out or changes a
setting, and it runs none of the repository's code, hooks or configured programs. Repositories with
[unusual settings](limitations.md#repositories-that-are-refused) are refused.

Files are parsed in a separate process with limits for time and memory.

## What is stored on your computer

| Where | What |
|---|---|
| `~/.config/changeplus` | Your settings and permissions |
| `~/.local/share/changeplus/changeplus.db` | Commits you reported or indexed: SHA, author name and email address, dates, message, file names. From source code: names and line numbers of functions, classes and tests. |
| `~/.local/share/changeplus/reports`, `releases` | Your reports, drafts and approved notes |
| `~/.local/share/changeplus/backups` | Copies of the database |

- **Source code is not stored.**
- Recognizable secrets, such as access tokens, are removed from messages before they are stored. An ordinary password
  in a message is not recognized.
- The files can be read only by your user, and are not encrypted.
- Nothing is written into your repositories.

To delete everything, uninstall ChangePlus and delete the two folders. `changeplus index --delete` removes only
the index of one repository.

## When you connect an AI assistant

This is optional. **The assistant sends what it receives to its provider**, such as Anthropic for Claude Code.

| It receives | It does not receive from ChangePlus |
|---|---|
| SHAs, first lines of messages, author names, dates, file names, line counts | Source code |
| With permission for source code: names and line numbers of functions, classes and tests | Authors' email addresses |
| Full messages, only for a release you shared | Full messages otherwise |

The assistant may also read your project's files with its own tools. ChangePlus has no influence on that.

Texts in a repository can try to give orders to an AI. ChangePlus marks its answers as data, and its skills tell the
assistant not to follow orders in them. That lowers the risk but does not remove it. No tool of ChangePlus can
change your repository, whatever the assistant asks for.

## Report a problem

See [SECURITY.md](../SECURITY.md). The technical details and the tests behind each promise are in
[Architecture](architecture.md).

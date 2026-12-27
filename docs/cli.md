# Command reference

`changeplus COMMAND --help` shows the same in your terminal. All commands only read your repositories.

## Commands

| Command | Reads source code | Saves |
|---|---|---|
| [`init`](#init) | No | Permission and settings |
| [`daily`](#daily) | No | The report, and where it stopped |
| [`standup`](#standup), [`summary`](#summary) | No | Nothing |
| [`changes`](#changes) | Yes, with permission | Nothing |
| [`activity`](#activity) | If you allowed it | Nothing |
| [`report`](#report), [`search`](#search) | No | Nothing |
| [`index`](#index) | If you allowed it | The index |
| [`backup`](#backup) | No | A copy of the database |
| [`release`](#release) | If you allowed it | A draft, then the approved files |
| [`migrate`](#migrate) | No | A copy of what version 0.1.0 kept |
| [`mcp`](#mcp) | No, only the index | Nothing, except release wording you allowed |

## Options that many commands have

| Option | Meaning |
|---|---|
| `--repo PATH`, `-r` | Another repository than the one you are in. Repeat it for several. |
| `--all` | Every repository you allowed |
| `--author NAME` | Only this person: a name, a full email address, or `me` from your settings |
| `--timezone ZONE` | Where days begin and end, such as `Asia/Kolkata` |
| `--format json`, `-f` | JSON instead of Markdown |

`--version` shows the version. The exit code is 0 if the command worked, and not 0 if something failed.

## init

Allows ChangePlus to read a repository, and creates the settings file.

| Option | Meaning |
|---|---|
| `--author NAME` | Your name as it appears in commits |
| `--code` | Also allow reading source code. A separate permission. |
| `--yes`, `-y` | Allow without asking |
| `--revoke` | Withdraw access. With `--code`, only that to source code. Reports and index stay. |
| `--list` | Show what is allowed |

Also: `--repo`.

## daily

Reports the commits that are new since the last daily report, and saves the report. See
[Daily reports](daily-reports.md#daily-reports).

| Option | Meaning |
|---|---|
| `--date DAY` | The commits of that day instead of the new ones |
| `--from COMMIT` | For the first report: start after this commit, branch or tag |
| `--no-history` | Do not use or change the history. Needs `--date`. |

Also: `--repo`, `--all`, `--timezone`, `--format`.

## standup

Today's commits, and those of the last day before with commits. `--date DAY` chooses the day of the standup.

Also: `--repo`, `--all`, `--author`, `--timezone`, `--format`.

## summary

Without options, today. Otherwise choose one kind:

| Option | Meaning |
|---|---|
| `--date DAY` | One day |
| `--since DAY`, `--until DAY` | A period. Both days are included; `--until` is today if left out. |
| `--from COMMIT`, `--to COMMIT` | After the first, up to and including the second. `--to` is `HEAD` if left out. |
| `--last N` | The newest commits |

Also: `--repo`, `--all`, `--author`, `--timezone`, `--format`.

## changes

`changeplus changes [COMMIT]` shows which functions, classes and methods a commit changed. Without a commit, the
newest one. Needs `init --code`. At most 200 commits at a time. See [Changed functions](code-changes.md).

| Option | Meaning |
|---|---|
| `--from COMMIT`, `--to COMMIT` | A range, as in `summary` |
| `--last N` | The newest commits |
| `--tests` | Also find the tests that use what changed |

Also: `--repo`, `--format`.

## activity

Groups commits that belong together, with the reasons. Without options, the last 20. At most 200 at a time.
Takes `--since`, `--until`, `--from`, `--to` and `--last`, as in `summary`.

Also: `--repo`, `--all`, `--author`, `--timezone`, `--format`.

## report

Shows saved daily reports; without options, those of the newest day that had changes. `changeplus report ID` shows
one, `--list` lists them, and `--date DAY` shows those made on that day.

Also: `--repo`, `--format`.

## search

`changeplus search TEXT` searches the commits that daily reports stored. TEXT is part of a message or path, or a SHA.

| Option | Meaning |
|---|---|
| `--indexed` | Search the [index](index-search.md) instead: also functions, classes and tests |
| `--in message`, `files` or `symbols` | With `--indexed`: only there |
| `--all-branches` | With `--indexed`: every indexed branch |
| `--since DAY`, `--until DAY` | Only commits of this period |
| `--limit N` | At most N commits, up to 1,000. Default: 20 |

Also: `--repo`, `--all`, `--author`, `--format`.

## index

Stores what every commit changed. Later runs read only new commits. See [The index](index-search.md).

| Option | Meaning |
|---|---|
| `--all-branches` | Every local branch |
| `--status` | Only show what is in it |
| `--rebuild` | Delete it and make it again |
| `--delete` | Remove the repository from it |

Also: `--repo`, `--all`, `--format`.

## backup

Copies the database. `--list` lists the copies. `--restore NAME` puts one back, after a copy of the present
database; `--yes` does so without asking. See [Backups](index-search.md#backups).

## release

Makes a draft, or works with one. See [Release notes](release-notes.md).

| Option | Meaning |
|---|---|
| `--base COMMIT`, `--head COMMIT` | After the previous version, up to the new one. `--head` is `HEAD` if left out. |
| `--since DAY`, `--until DAY` | A period instead of `--base` |
| `--audience WHO` | `non-technical` (default), `technical`, `customer`, `business` or `developer` |
| `--tone HOW` | `professional` (default), `friendly`, `formal` or `concise` |
| `--label TEXT` | The version in the title |
| `--approve ID` | Answer the questions of a draft and approve it |
| `--share ID` | Let an AI assistant read the full messages of this draft |
| `--host claude-code` | With `--share`: which assistant |
| `--list` | Drafts and approved releases |

Also: `--repo`.

## migrate

Copies settings and history from version 0.1.0. The first command does the same, so you rarely need it.

## mcp

Serves the repository you are in, and those in `allowed_repos`, to an AI assistant. The assistant starts it. See
[MCP server](mcp.md).

| Option | Meaning |
|---|---|
| `--release-host claude-code` | Also offer the two tools for release wording |

Also: `--repo`.

## Settings

`changeplus init` prints the path of `config.toml`. Every line is optional.

| Setting | Meaning |
|---|---|
| `allowed_repos = ["/path"]` | More repositories for the MCP server. Each also needs `changeplus init`. |
| `storage = "none"` | Keep no history. `daily` without a date, `search` and `index` then do not work. |
| `[report] author` | Your name, for `me` |
| `[report] timezone` | Default: this computer's timezone |
| `[report] activity_date` | `"author"` (default) or `"committer"`: which date of a commit counts |
| `[collect] rewrite_walk_limit` | How many commits `daily` looks through after a rebase. Default: 5000 |

`[privacy] include_emails` and `[ai] privacy` are accepted, because older files can have them. They have no effect.
Email addresses are always left out, and ChangePlus never contacts an AI service.

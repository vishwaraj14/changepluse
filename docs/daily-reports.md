# Daily reports, standups and search

All commands work in the repository you are in, once you have allowed it with `changepulse init`.
They cover the checked-out branch and only committed work.

| You want | Use | Saved? |
|---|---|---|
| What is new since the last report | [`daily`](#daily-reports) | Yes |
| An update for your team | [`standup`](#standups) | No |
| A day, a period or a range | [`summary`](#summaries) | No |
| An earlier daily report | [`report`](#saved-reports) | |
| A commit you half remember | [`search`](#search) | |

In a terminal you see formatted text. When you save or pipe the output, you get Markdown, ready to
paste into a chat, a wiki or a pull request:

```sh
changepulse standup --author me > standup.md
```

## Daily reports

```sh
changepulse daily
```

The report has the number of commits, authors and changed lines, then every commit with its files.
ChangePulse remembers where it stopped, so the next report has only what is new, even if you skipped
a few days. If nothing is new, it says so.

- **The first report covers the whole history of the branch.** To start later, use
  `changepulse daily --from v1.0`, with any tag, branch or commit. Above 5,000 commits you must choose
  a start.
- **For one calendar day**, use `changepulse daily --date 2026-12-24`.
- **After a rebase**, the new versions of commits you already saw are listed as new, with a warning.

The command prints the folder of the report. It holds `report.md` and `report.json`.

## Standups

```sh
changepulse standup --author me
```

Shows today's commits and those of the last day before with commits, so Monday's standup includes
Friday. Git does not know your blockers or plans; add those yourself.

## Summaries

```sh
changepulse summary                                        # today
changepulse summary --date 2026-12-24                      # one day
changepulse summary --since 2026-12-18 --until 2026-12-24  # a period, both days included
changepulse summary --from v1.0 --to v1.1                  # after v1.0, up to and including v1.1
changepulse summary --last 5                               # the newest commits
```

`--from` and `--to` accept tags, branches and commits. `--to` is `HEAD` if you leave it out, and
`--until` is today. Choose one kind of selection at a time.

## Saved reports

```sh
changepulse report                    # the newest day that had changes
changepulse report --date 2026-12-24  # the reports made on that day
changepulse report --list             # all reports with their IDs
changepulse report REPORT_ID
```

A report that was edited after it was saved is refused.

## Search

```sh
changepulse search login
changepulse search src/cart --since 2026-12-01
changepulse search 4f4fe22
```

Finds text in messages and file paths, or a commit by its SHA. **It searches only commits that a daily
report has stored**, so run `changepulse daily` first.

## Options that many commands share

| Option | Meaning |
|---|---|
| `--author me` | Only your commits. `me` is the name you gave to `init`. A name or a full email also works. |
| `--repo PATH` | Another repository. Repeat it for several. |
| `--all` | Every repository you allowed |
| `--timezone Asia/Kolkata` | Where a day begins and ends. Default: your computer's timezone. |
| `--format json` | JSON for scripts |

`changepulse COMMAND --help` shows which options a command has.

## Settings

`changepulse init` creates `~/.config/changepulse/config.toml`. Every line is optional:

```toml
storage = "sqlite"          # "none" keeps no history: no search, and daily needs --date

[report]
author = "Your Name"        # who "me" is
timezone = "Asia/Kolkata"   # default: your computer's timezone
activity_date = "author"    # or "committer"
```

## Read the numbers with care

Dates come from commits. Anyone can set them, and they do not prove when work was done. Line counts
do not measure effort. More in [Limitations](limitations.md).

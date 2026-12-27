# The index: search everything a branch changed

`changeplus search` normally knows only the commits that your daily reports stored. The index covers a
whole branch, and also knows which files, functions, classes and tests belong to each commit.

```sh
changeplus index                       # make it, or add what is new
changeplus search --indexed "session refresh"
```

```
- **Fix session refresh**
  `a81f3c5d20` · Maya · 2026-12-01 UTC
    - src/auth/session.py
    - Session.refresh (modified) in src/auth/session.py
    - related tests: tests/test_session.py
```

You decide when it is made and updated. No other command starts it. If new commits are missing, the search
says so.

## Make and update it

| Command | What it does |
|---|---|
| `changeplus index` | Adds the new commits of the checked-out branch. The first time, all of them. |
| `changeplus index --all-branches` | The same for every local branch |
| `changeplus index --rebuild` | Deletes the index of the repository and makes it again |
| `changeplus index --status` | Shows what is in it, and whether it is up to date |
| `changeplus index --delete` | Removes the repository from it |

- **The first time can take minutes.** About 3,500 commits took 2 minutes with source code, and 7
  seconds without. After that, only new commits are read ([measurements](architecture.md#speed)).
- **You can stop it at any time** with Ctrl-C. What is finished stays, and `changeplus index` continues.
- **Changed history is recognized.** After an amend, rebase or reset, commits that the branch no longer has
  are removed. So are deleted branches.
- **Worktrees** of one repository share the commits. Each needs its own permission, and searches its own
  branch. Separate clones are separate repositories.
- **Functions, classes and tests** need the [extra and the permission](code-changes.md) for source code. If
  you add them later, `changeplus index` reads the missing parts.

## Search

Every word has to be in the commit, in any order. Parts of words count, upper and lower case do not matter.

```sh
changeplus search --indexed "login valid"
changeplus search --indexed --in symbols Session.refresh   # who changed this method?
changeplus search --indexed --in files legacy.py           # also finds deleted and old names
changeplus search --indexed --in message "price" --author me --since 2026-12-01
changeplus search --indexed --all-branches badge
```

Only the last example looks at more than the checked-out branch. `--format json` gives the same results for
scripts.

A result can name a group: commits that [belong together](code-changes.md#grouped-activity). In the index, a
commit is compared with at least the 100 before it, so groups can differ a little from those of
`changeplus activity`.

## From an AI coding assistant

An assistant that is [connected to ChangePlus](../README.md#use-it-from-an-ai-coding-assistant) can ask the
index these questions:

| Tool | Answers |
|---|---|
| `get_index_status` | Is there an index, and how far is it behind git? |
| `get_repository_overview` | Size, age, authors, languages, what changes most, recent commits and groups |
| `search_history` | Which commits have these words in the message, paths or names of functions? |
| `get_commit_details` | Which files, functions and lines did a commit change, and which tests use them? |
| `get_code_history` | Which commits changed this file, function, class or method? |
| `get_related_tests` | Which tests use what a commit changed, or this file or function? |
| `get_related_commits` | Which commits belong together with this one, and why? |
| `get_related_files` | Which files change together with this one, and which tests use it? |
| `list_feature_groups` | Which commits belong to one piece of work, and why? |

- **You make the index, not the assistant.** No tool makes or updates one. Without an index, the tool says
  that you have to run `changeplus index`. With an old one it answers, and says how many commits are missing.
- **Every answer is a page** of at most about 30,000 characters plus a short frame, with the number of all results
  and the start of the next page. Every result has its commits and files; every connection has its reason.
- **Without permission for source code**, functions, line numbers, tests and what was concluded from them
  are left out, also if the index still has them. Groups are left out if code was read to make them.
- **Source text is never returned**, and neither are full messages or email addresses. A search does look in
  full messages, and says so with `"matched_in": ["message"]`.
- Questions about a file or function leave merges out, because they repeat other commits. "Changes
  together" ignores commits with more than 25 files. Imports between files are not in the index.

## What is stored

Commit messages without recognizable secrets, names, email addresses, dates, file names, line numbers,
names of functions and classes, and the reasons for tests and groups. **No source code.** It is in the same
database as your reports, `~/.local/share/changeplus/changeplus.db`, readable only by you. Your reports do
not depend on it: updating, rebuilding or deleting the index does not change them.

If you withdraw access to source code, names that came from it are no longer searched or shown. To delete
them, run `changeplus index --rebuild`.

## Backups

Before a new version of ChangePlus changes the database, it saves a copy in
`~/.local/share/changeplus/backups/`. If that is not possible, the database is not changed.

```sh
changeplus backup                       # make a copy now
changeplus backup --list
changeplus backup --restore NAME
```

`--restore` first saves the present database, so you can undo it. Reports made after the backup are no
longer listed, but their files stay. The next `changeplus daily` treats their commits as new. Close AI
assistants that use ChangePlus before you restore. Backups are never deleted automatically.

To go back to an older version of ChangePlus, restore the copy with `schema` in its name, then install that
version right away: the next command of a new version upgrades the database again.

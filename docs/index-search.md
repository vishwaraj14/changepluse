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

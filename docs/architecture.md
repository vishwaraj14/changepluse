# ChangePlus architecture notes

How ChangePlus works inside, what it guarantees, and which tests check each guarantee. It is
for contributors and for anyone reviewing the tool's safety. To use ChangePlus, start with
[Getting started](getting-started.md); what it cannot do is in [Limitations](limitations.md).

This file covers:

- the safe Git runner (`src/changeplus/collectors/git.py`) and repository validation
  (`src/changeplus/security/paths.py`)
- the optional SQLite history (`src/changeplus/storage/db.py`)
- the safety of ChangePlus's own files (`src/changeplus/storage/files/`)
- collecting commits, and daily runs (`src/changeplus/collectors/`, `core/daily.py`)
- the command line, summaries and the MCP server (`cli/`, `core/summary.py`, `core/history.py`,
  `mcp/`)
- [changed functions and classes](#changed-functions-and-classes) (`analysis/`,
  `collectors/patches.py`, `core/changes.py`)
- [the repository index](#the-repository-index) (`core/indexing.py`, `storage/index.py`,
  `analysis/graph.py`) and [backups](#backups-and-upgrades) (`storage/backup.py`)
- [release notes](#release-notes) (`analysis/messages.py`, `core/release*.py`,
  `reports/release.py`, `cli/release.py`)

## Git: the safe runner

`collectors/git.py` is the only place ChangePlus starts git. `open_repository()`
validates a repository and returns a `GitRepository`; its `run()` and `resolve_ref()`
methods are the only ways to read from it. This section
records how the rules are implemented, which tests check them, and what they do not cover.

Order of checks for one call:

1. The subcommand and every option are on the fixed list; input is full SHAs only.
2. Commands that read history need repository access (`changeplus init`). Without it git is not started.
3. ChangePlus's `git-home` folder is still empty.
4. The repository is still the one that was validated.
5. git runs, with a timeout and an output limit.
6. The repository is checked again. If it changed, the output is discarded.

### Guarantees and the tests that check them

Tests are in `tests/security/` (real git) and `tests/unit/test_git_runner.py` (a stand-in
program). Attacks are first shown to work with ordinary git where that is possible.

| Guarantee | Tests |
|---|---|
| No program named by repository config or attributes runs: hooks, fsmonitor, pagers, external diff, textconv, filters, gpg, ssh, proxies, credential helpers | `test_no_configured_program_runs` |
| Options that write files or run programs are refused before git starts | `test_unlisted_commands_are_refused_before_git_starts` |
| Nothing is inherited from the environment; global and system config are not read | `test_inherited_environment_is_ignored`, `test_global_and_system_config_are_not_read`, `test_child_gets_only_that_environment` |
| Repository config cannot change the output the parsers rely on | `test_repository_config_cannot_change_the_output` |
| Grafts, replace refs and a forged commit-graph cannot hide commits | `test_history_cannot_be_rewritten_locally` |
| Missing objects are never fetched, and the attempt leaves the repository unchanged | `test_missing_objects_are_never_fetched` |
| The repository is not modified | `test_reads_match_ordinary_git_and_change_nothing`, `test_no_configured_program_runs` |
| Another repository's objects cannot be reached | `test_another_repository_cannot_be_reached`, `test_nested_alternates_are_refused` |
| Includes are refused without being followed | `test_includes_are_refused_without_being_followed` |
| git's error text never reaches an error message | `test_error_text_from_git_never_reaches_the_user`, `test_included_file_content_does_not_leak` |
| A repository swapped between or during calls is noticed | `test_swap_between_calls_...`, `test_swap_while_git_runs_...`, `test_swap_during_validation_...` |
| A timeout or too much output stops git and its children, and returns nothing | `test_timeout_kills_git_and_its_children`, `test_too_much_output_...` |

### Includes

An `include.path` in a repository's own config makes git read any file the user can read.
With ordinary git, an included file that sets `core.bare` to a non-boolean value is quoted
in the error message, and an include that names a FIFO hangs every command. ChangePlus
reads the config with `git config --file <file> --no-includes`, from outside the
repository, and refuses the repository if an include is present in `config` or
`config.worktree`. This also refuses harmless uses, such as a team including a shared
`../.gitconfig`.

### Limitations

- **Linux only.** The code also loads on macOS, where it has never been run. On Windows,
  opening a repository is refused, because the ownership checks have no implementation.
- **Not a sandbox.** Known routes are blocked and tested. A new git release could add
  another. git itself runs with the user's full rights.
- **Races by the same user.** A program running as the same user can swap a file in and
  back within one git call, or add a symlink deep in the object store after validation.
  It could already read everything ChangePlus can.
- **Ownership by another user** is tested by simulating it, because creating files owned
  by someone else needs administrator rights. git's own check is tested with git's
  built-in test switch.
- **Object integrity.** git does not verify the hash of every object it reads.
  `git fsck` does.
- **Redaction** recognizes secrets by their shape. It cannot recognize an arbitrary
  password, which is why git's error text is discarded and not merely redacted.
- **Refused although harmless:** clones made with `--shared` or `--reference`,
  `--separate-git-dir` repositories, repositories owned by another user (including some
  container setups), and repositories whose config uses includes.

## Collecting commits

`core/daily.py` runs the steps in this order: validate, lock, recover, choose commits,
record the run, collect, write the report, then save everything and move the checkpoint in
one transaction. A crash before that last step repeats the same commits next time.

| Module | Does |
|---|---|
| `collectors/ranges.py` | Fixes the tip, then chooses the commits: normal, first run, rewritten, reset, or missing checkpoint |
| `collectors/log.py` | Commit metadata, 500 commits at a time |
| `collectors/files.py` | Changed files, 100 commits at a time |
| `collectors/collect.py` | Joins them, removes secrets from messages, and builds the warnings |
| `reports/snapshot.py` | The Markdown and JSON report |
| `reports/persist.py` | The lock, crash-safe files, and recovery |

**File contents.** git compares contents to count lines and detect renames. For reports, ChangePlus
receives only names, status and counts, and stores nothing else
(`test_source_content_is_never_stored`).

**Incomplete evidence.** A batch that cannot be read is halved until the commit
responsible is found, so one bad commit does not affect the others.

| Reason | What is known |
|---|---|
| `shallow_boundary` | Metadata and the true parents, read from the commit itself. No file list, because git would call every file new. |
| `line_counts_missing` | Which files changed. No counts, and a rename appears as a deletion and an addition. |
| `file_list_missing` | Metadata only |

Reports mark each such commit, say "at least" for totals, and list the reason. The
database keeps the reasons and each run's warnings.

**Limits.**

- A commit with metadata that cannot be represented, such as a year after 9999, stops the
  run with an error that names the last good commit.
- After a rebase, new versions of reported commits are listed as new, with a warning.
  Matching them to the old ones needs patch IDs, which need file contents.
- A first report covers the whole history, up to `collect.rewrite_walk_limit` (5,000)
  commits. Above that a starting commit is required.
- Each branch has its own checkpoint, so a commit is reported once per branch.
- `.gitattributes` in the work tree can still mark a text file as binary, which hides its
  line counts. The report then shows the file as binary.

## Command line, summaries and MCP server

`cli/main.py` and `mcp/` only read arguments and show results. The work is in `core/`:

| Module | Does | Stores anything? |
|---|---|---|
| `core/access.py` | Finds the repository, grants or withdraws access, creates `config.toml` | Permissions, audit entry |
| `core/daily.py` | The daily report | Report, commits, checkpoint |
| `core/summary.py` | Summaries and standups, read from git each time | No |
| `core/intelligence.py` | Questions about the index, for the MCP tools | No |
| `core/history.py` | Reads stored reports and searches stored commits | No |

**Access.** `init` validates a repository and records the decision without reading history. It
needs an answer in a terminal, or `--yes`. A program run by the user can pass `--yes`, so this
prevents accidents, not a hostile program. Withdrawing works even if the repository is broken.

**Stored reports** are checked against their manifest before they are shown, so an edited report
is refused. A day can have several reports, each holding only what was new. `report` and
`get_daily_report` return all that are not empty.

**MCP.** The transport is standard input and output; no port is opened. A repository must be one
the server was started for (`--repo`, or `allowed_repos` in `config.toml`) *and* be allowed with
`init`. The `repository` argument is compared as text with that list, so no other path is
looked at. Access and settings are read again for every call. Results leave out source code,
emails and message bodies, and hold at most 200 commits with 20 files each. Totals always cover
everything, and `commits_omitted` and `files_omitted` say what was left out. The tools that read the
index are described [below](#questions-from-an-ai-client).

**Limits.**

- Only the checked-out branch is read.
- A summary by date reads the details of every commit on the branch, because dates are not in
  order. This is slower on very large histories.
- `--author` matches whole words of a name, or a full email. Two people with the same name are
  not told apart.
- The MCP package brings web server and cryptography libraries that ChangePlus does not use.

## Data from version 0.1.0

Version 0.1.0 kept its files in other folders. `core/migrate.py` copies them the first time a command needs
them:

```
old folders, read-only ─► temporary folder next to the new one ─► checks ─► one rename ─► new folder
```

- SQLite's backup API copies the database, so changes that are still in the `-wal` file are included and
  unfinished ones are not. One copy stays unchanged in `backups/`; in the other, the folder of each
  report is updated, because the database holds full paths.
- Both copies must pass `PRAGMA integrity_check` and have the same number of rows in every table.
- Settings are copied before data, so a finished data folder means that everything is done. Permissions
  that were withdrawn later therefore cannot come back.
- A permissions file that other users could write is refused, not copied.
- A small JSON file in the data folder records the time, the rows and the backup.

The command of version 0.1.0 is a package of its own, in `compat/`, and is not published. It is not part of `changeplus-dev`,
because uv refuses to install a tool whose command another tool already has.

## Changed functions and classes

`changeplus changes`, `changeplus activity` and `changeplus index` are the only commands that read source
code. The first two store nothing. The index stores names and line numbers.

```
git diff-tree -p ─► changed lines ─┐
git cat-file ─► both versions ─► parser process ─► symbols ─► compare ─► names, line numbers
```

| Module | Does |
|---|---|
| `analysis/languages.py` | The file names that may be read, and those that never are |
| `collectors/patches.py` | Changed lines (as positions only) and file contents |
| `analysis/worker.py`, `parsing.py` | The separate parser process, and what happens when it fails |
| `analysis/syntax.py` | Finds symbols with Tree-sitter. A new language is added here. |
| `analysis/symbols.py` | Compares two versions by name, kind and a checksum of the text |
| `core/changes.py` | Joins the evidence and records what is missing |

**What holds, and the tests that check it**

| Guarantee | Tests |
|---|---|
| Source code is read only with its own permission, which metadata access does not include | `test_source_code_needs_its_own_permission`, `test_source_code_is_a_separate_permission` |
| git is asked only for a fixed list of source file names, so it never returns `.env` or a key | `test_private_and_other_files_are_never_requested`, `test_unlisted_commands_are_refused_before_git_starts` |
| No configured program runs while code is read, and the repository does not change | `test_reading_source_code_runs_no_program_and_changes_nothing` |
| Attributes, settings, file names and file contents cannot hide or fake a change | `test_a_repository_cannot_hide_or_fake_changes` |
| A file that crashes or hangs the parser affects only itself | `test_a_bad_file_does_not_affect_the_others` |
| Source text never appears in the output | `test_no_source_text_or_secret_is_shown` |

**The parser process.** Tree-sitter is C code reading untrusted files. It runs in its own process with an
empty environment, at most 1 GB of memory, 30 seconds for each batch, and no way to write a file. This
limits what a crash can do. It is not a sandbox: code that took over the parser would have the user's
rights. The limits exist only on Linux and macOS.

**File names.** A source file can hold a secret under any name. The list of names that are never opened
is a precaution. What protects other files is that only names, kinds and line numbers leave the parser.

### Related tests and groups

| Module | Does |
|---|---|
| `collectors/trees.py` | Lists the source files of a commit with `git ls-tree` |
| `analysis/references.py` | In the parser process: imports, used names, and what a method is called on |
| `analysis/resolve.py` | Follows imports to files of the repository. One that could mean two files leads nowhere. |
| `analysis/related_tests.py` | Decides which tests are confirmed or possible, with the reason |
| `core/related.py` | Runs this for each commit, in the version of that commit. For removed code, in its parent's. |
| `analysis/grouping.py` | The reasons that connect two commits, and the groups |
| `core/activity.py` | Chooses the commits like `summary` does, and joins everything |

**Groups.** Two commits need one strong reason, or two weak reasons of different kinds. A word,
function or file that many of the commits share is no reason, and neither is one that a commit with
more than 25 files or 40 functions touched. Two groups are joined only if at least a third of all pairs
between them are connected. The limits are constants in `grouping.py`, chosen by reading results.

**How well it works.** This was checked by hand in December 2026 and is not part of the tests:

- *Tests of functions and classes*, in three versions of [Click](https://github.com/pallets/click):
  the confirmed test files were the same as those found by a separate script that uses Python's own
  parser. *Methods:* 60 randomly chosen matches were read, and all were calls on the right class. How
  many are missed was not measured. Nothing was compared with coverage from running the tests.
- *Groups*, in the last 600 commits of Click: 58 groups. 31 were within one pull request. Of the
  other 27, 4 held a commit that did not belong and 3 were doubtful, in the judgement of one reader.
  Click was also used to choose the limits. Most commits that share a large pull request are not
  grouped.
- The last 200 commits of [Zod](https://github.com/colinhacks/zod), which has no merge commits, gave
  31 groups. They were read less closely.

## The repository index

`changeplus index` stores what `changes --tests` and `activity` find, for every commit of a branch.

```
git rev-list --parents ─► branch order ─► common start with what is stored
                                                   │
       100 new commits at a time ─► analyze, tests, reasons, groups ─► one transaction ─► next 100
```

**Tables.** All start with `index_` and are defined, with comments, in
`storage/migrations/003_index.sql`. They do not refer to the tables of the reports, nor those to them, so
the index can be deleted and made again without any effect on a report.

| Table | One row for |
|---|---|
| `index_repositories` | An object store, by its path. Linked worktrees share one. |
| `index_worktrees` | A folder that was indexed, and what it had checked out |
| `index_refs` | A branch, or `HEAD@<sha>` for a worktree without one |
| `index_ref_commits` | A commit's position on a branch |
| `index_commits`, `index_files`, `index_symbols`, `index_tests` | A commit and what it changed. The same for every branch. |
| `index_reasons` | Why two commits of a branch belong together |
| `index_groups`, `index_group_commits` | A group on a branch |
| `index_text` | The search table (FTS5, three letters at a time). It holds no copy of the text. |

**Order.** Git does not promise that old commits keep their places when a branch grows. The order of
`branch_order` does: what a merge brought in stands directly before the merge. Commits after the common
start are removed and added again.

**Steps.** Groups depend on what is rare among the commits that are looked at. So a commit is always compared
within the same window: its step of 100 commits, and the 100 before that. If a step was not full, its
reasons are found again when commits are added. The result does not depend on how often the index was
updated.

**What holds, and the tests in `tests/integration/test_index.py` that check it**

| Guarantee | Tests |
|---|---|
| An index that grew holds the same as a new one, in every table | `test_growing_gives_the_same_as_a_new_index`, `test_merges`, `test_changed_branches` |
| Only new commits are read, and none is stored twice | `test_only_new_commits_are_read`, `test_nothing_is_stored_twice` |
| After an interruption or SIGKILL, what is finished can be used, and the next run continues | `test_an_interrupted_index_continues`, `test_a_killed_index_continues`, `test_an_interrupted_change_of_history` |
| Repositories, clones, branches and worktrees are kept apart | `test_several_repositories`, `test_worktrees_share_commits_but_not_branches`, `test_another_repository_at_the_same_place` |
| Reports, checkpoints and the old search are not affected | `test_reports_are_not_affected`, `test_the_commands` |
| Source text is not stored, and the repository does not change | `test_no_source_text_is_stored`, `test_a_new_index` |
| Names from source code are read and shown only with permission | `test_source_code_is_read_only_with_permission` |

**Without FTS5.** Some builds of SQLite lack it. Search then looks at every row, with the same results
for ordinary text. The search table is not part of the migrations, because one that failed would lock
users out of their reports.

### Speed

Measured in December 2026 with `benchmarks/index.py`, on a laptop with an Intel Core i5-1235U. Refreshes
and searches are the median of five.

| | [Click](https://github.com/pallets/click), 3,460 commits | [Zod](https://github.com/colinhacks/zod), 260 commits (a shallow clone) |
|---|---|---|
| First index, with source code | 120.6 s | 53.0 s |
| First index, without source code | 7.2 s | 0.5 s |
| Nothing new | 0.10 s | 0.03 s |
| Few new commits | 10: 2.1 s | 1: 2.9 s, 10: 5.8 s |
| More new commits | 53: 9.5 s, 414: 30.6 s | 100: 25.7 s |
| Search | 33 to 42 ms | 13 to 15 ms |
| Database | 12.0 MB | 2.0 MB |

Most of the time goes into parsing test files, to find related tests. The test files are parsed anew at
each refresh, which is why even one commit takes a few seconds.

### Questions from an AI client

```
mcp/index_tools.py ─► core/intelligence.py ─► storage/index_reader.py ─► the database, read-only
   arguments, schemas     what may be shown         SQL for one branch
```

`core/intelligence_model.py` has the answers as pydantic models. The MCP SDK publishes them as output
schemas and checks every answer against them.

**Never made, never changed.** `existing_index` opens the database with `read_only`: it is not created or
migrated, SQLite refuses changes (`query_only`), and all reads of one answer are one transaction, so a refresh
in another terminal cannot mix two states. Git is asked only for branches, how far the index is behind, and
what a branch or tag means.

**What is hidden without permission for source code.** The permission is read for every call. Symbols, line
numbers, tests, and reasons other than those from messages, file names and merges are left out. A connection
is shown only if the remaining reasons would be enough for it. A group is left out if code was read for
one of its commits, because its label and members can come from code.

**Paths** in questions are compared with stored names. They are never opened.

| Guarantee | Tests in `tests/integration/test_mcp_index.py` |
|---|---|
| Connecting and asking never makes, updates or upgrades an index | `test_nothing_is_indexed_for_a_client`, `test_an_old_index_is_used_as_it_is`, `test_an_old_database_is_not_upgraded`, `test_reading_cannot_change_the_database` |
| Answers are what changed in git | `test_details_are_what_changed`, `test_the_history_of_a_file_and_a_symbol` |
| Withdrawn permissions count at once | `test_history_access_is_needed_for_every_answer`, `test_nothing_from_code_after_its_permission_was_withdrawn` |
| Repositories are separate | `test_repositories_are_separate` |
| Answers are bounded, and pages are complete | `test_large_answers_are_pages` |
| Text from a repository stays data; no source text, emails or full messages | `test_text_from_the_repository_is_only_data` |

On the Click index above, an answer takes 25 to 110 ms, median of five.

## Backups and upgrades

`storage/backup.py` uses SQLite's backup function, so that a copy includes what is still in the `-wal` file.
A copy is written as `.partial`, checked with `PRAGMA integrity_check`, and then renamed.

- **Upgrade.** A database that has content is copied before the first migration. Without a copy there is
  no upgrade. Each migration is one transaction, with its version number, so an interruption leaves the
  old schema. If it fails, the copy is removed again, as nothing changed.
- **Restore.** The backup is written into the present database through SQLite, not over its file. An old
  `-wal` file can therefore not be mixed in, and other programs that have the database open see either the
  old or the new content. The present database is copied first.

Tests: `tests/unit/test_backup.py`, including an upgrade that is killed halfway and four at the same time.

## Release notes

There is one workflow, `changeplus release`:

```
--base or --since, --head ─► commits ─► collect() ─► sort by message ─► items ─► draft + questions
                                                                                │
      agent, only after --share: get_release_evidence, save_release_draft ─────►│ wording
                                                                                ▼
      person in a terminal: --approve ─► answers ─► read git again ─► checks ─► yes ─► approved/
```

**One folder per run**, `releases/<repository>/<run-id>/` in the data folder. Each file has one
writer:

| File | Written by | When |
|---|---|---|
| `evidence.json`, `manifest.json` | `release --base` or `--since` | Once. The checksum is verified at every read. |
| `consent.json` | `release --share` | After a yes in a terminal. Holds the run ID and the AI host, so it counts for nothing else. |
| `wording.json` | MCP `save_release_draft` | Only with consent, and only if every check passes |
| `answers.json` | `release --approve` | After every answer, so an interrupted session continues |
| `release-notes.draft.md` | All of them | Always made from the files above; removed at approval |
| `approved/` | `release --approve` | Written as `approved.tmp` and renamed, so it is complete or absent |

**Items** (`core/release_items.py`, `analysis/release_groups.py`) use the reasons of `analysis/grouping.py`
and two more that only make sense inside one release: `same_scope`, and `same_topic` (both first lines name
it and both changed one file that few others changed). A commit with a scope never joins another scope. Breaking
changes stay alone. A declared fix leaves the group of a feature unless a reason besides the name connects them.
The members and reasons are stored in `evidence.json`; the section, title and text of an item are worked out from
its commits and the answers. The facts come from the index if one indexed branch has every commit with its
code (`source: "index"`), else from git (`"code"`, up to 200 commits), else from messages and file names
(`"history"`). If code access is withdrawn, stored symbols, tests and code reasons are not shown any more.

**Status** (`core/release_status.py`): `deployed` and `production_verified` have no other source than
`answers.availability`. The word check refuses such claims even if a commit message has them.

**Evidence versions:** 1.0 is a draft of 0.1.0. It has no items, so each commit becomes one when it is read. New
drafts are 1.1.

**What holds, and the tests in `tests/integration/test_release.py` and `test_release_items.py` that check it**

- The evidence has exactly the commits of `git rev-list base..head`, or those of `head` dated in the period,
  each in one section. The period is stored as two UTC instants and used again at approval.
- Each commit is in at most one item and one sentence. A made-up release of 150 commits has no wrong pair.
- There are never more than nine open questions.
- `approved/` appears only when no question is open and the range, read from git again, is
  complete and unchanged. A shallow clone or a missing file list blocks approval.
- No MCP tool can approve, answer or give consent. An agent changes two files, in one run.
- Every tool of `changeplus mcp` only reads. The two release tools need
  `--release-host`, which accepts only the tested hosts in `ReleaseHost`: today, Claude Code. The
  consent text names the host and its provider from that table. To add a host, test its whole
  release workflow first, then add it there.
- An agent's wording is refused if it omits, repeats or adds a commit, or has numbers, dates,
  benefits or promises that the cited messages do not contain.
- A SIGKILL while approving leaves either no final files or all of them. If none, the next
  approval cleans up and continues.
- The daily checkpoint, latest report and next daily report stay the same.

**Known limits**

- The word checks are lists. They miss claims phrased in other words, work only for English, and
  cannot tell whether a sentence means the same as its commit. The approval is the real check.
- The developer may confirm a questioned number or claim. The JSON records who a sentence came
  from: `commit_message`, `reworded_by_agent` or `written_by_developer`.
- "In a terminal" means that input and output are terminals. A program running as the same user
  can imitate one. Nothing on the same account can prevent that; the skill forbids it.
- Lines that git could not count are shown as a notice and do not block approval, because the
  commits, messages and file lists are complete.
- Any shallow clone blocks approval, even if the range itself might be complete.
- Release commits are not stored in the database, so `search` finds them only after a daily
  report.

## Storage: failure handling

What the code guarantees today, with the tests that check it in
`tests/unit/test_storage_failures.py`:

- **Every database failure is a `StorageError`.** This covers opening a file that is
  not a database, a damaged file found at open or at a later read, a data folder that
  cannot be created, and any failed statement or `COMMIT`. The original `sqlite3` or
  `OSError` exception is always kept as `__cause__`. Errors about opening or reading
  carry a hint: move the file aside, or use `--no-history`. ChangePlus never deletes
  or rewrites a damaged database by itself.
- **A failed `COMMIT` is rolled back.** The connection stays usable and no lock is
  held. Example: a constraint that is only checked at `COMMIT`. The checkpoint
  therefore never moves unless the whole final transaction commits.
- **SQLite may already have rolled back.** For example, after SQLITE_FULL it rolls
  back the whole transaction by itself. ChangePlus issues `ROLLBACK` only while
  `in_transaction` is true, so the disk-full error is the one reported.
- **A `ROLLBACK` that itself fails never replaces the original error.** The rollback
  failure is attached to the original as a note. The connection is then closed,
  which discards the open transaction and releases the write lock, and the store
  refuses further work with a `StorageError` that says to open the database again.
- **`first_seen_at`** is the time the commits were collected (`RunResult.collected_at`,
  required, UTC), not the time the run finished.
- **`audit.jsonl`** (no-history mode) is created 0600, like the database. A
  pre-existing file is tightened to 0600 on the next write. The log is never
  redirected through a link. See "Storage: file safety".

Testing note: real SQLite failures are used where SQLite can produce them on demand
(a constraint checked at `COMMIT`, SQLITE_FULL through `PRAGMA max_page_count`, a
non-database file, damaged pages). I/O errors and a failing `ROLLBACK` cannot be
produced on demand, so a `sqlite3.Connection` subclass passed as
`SQLiteStore.open(connection_factory=...)` raises them instead of running the
statement. A real full disk (ENOSPC from the filesystem) is not tested, because it
would need a size-limited filesystem.

## Storage: file safety

ChangePlus keeps commit metadata in its data folder: the history database
`changeplus.db` with its side files (`-wal`, `-shm`, `-journal`), and in no-history
mode the audit log `audit.jsonl`. All file handling goes through one interface,
`changeplus.storage.files`:

- `ensure_private_dir`
- `append_private`
- `prepare_database_file`
- `verify_opened_database`
- `secure_database_files`

The implementation is chosen once per platform: `_posix.py` on Linux and macOS,
`_windows.py` on Windows. Shared checks live in `_common.py`. Every refusal is a
`StorageError` with a hint. ChangePlus never deletes, truncates or replaces a file
to work around a problem.

### Verified guarantees by platform

| Platform | Status |
|---|---|
| **Linux** | **Verified.** Every guarantee below is checked by the tests named with it, run on Linux (ext4, Python 3.12.11, SQLite 3.47.1). |
| macOS | **Not verified.** The same POSIX code is loaded, and the POSIX tests would run there, but they have never been run on macOS. Known gap: macOS access-control lists are checked before the permission bits, so 0600/0700 alone may not keep a file private, and nothing checks for such lists yet. |
| Windows | **No private-storage guarantee.** `_windows.py` keeps ChangePlus usable on a best-effort basis (see "Windows today" below). It has not been run on Windows. |

### Linux guarantees

**The data folder** (`ensure_private_dir`; tests: `TestDataFolder`,
`TestOpenStoreFolderPolicy`):
- A missing folder is created 0700, whatever the umask.
- An existing folder must be a folder owned by the current user. A folder owned by
  anyone else is refused.
- A folder open to other users (any group or other bit) is tightened to 0700 only if
  all of these hold:
  - it is ChangePlus's default location (`Paths.default_location`, set only by
    `Paths.default()`);
  - it is not reached through a symbolic link;
  - it is owned by the user.

  The change is made through a descriptor opened with `O_NOFOLLOW | O_DIRECTORY`,
  after checking that this descriptor is the folder that was inspected.
- Any other loose folder is refused and left unchanged. The error explains why and
  suggests `chmod 700 <folder>`. Custom folders are never modified.
- A data folder that the user placed elsewhere through a symbolic link is followed,
  and its target must meet the same rules. It is never tightened.

**The history database and its side files** (`prepare_database_file`,
`verify_opened_database`, `secure_database_files`; tests:
`TestDatabaseIsNeverRedirected`, `TestDatabaseSwappedWhileOpening`,
`TestRegularDatabaseFiles`, `TestCheckRegularFile`):
1. **Before SQLite opens anything:**
   - Each existing side file must be a regular file with one name, owned by the
     user. A symbolic link, hard link, FIFO or folder is refused before the database
     is created.
   - A new database is created by ChangePlus with `O_CREAT | O_EXCL | O_NOFOLLOW`
     and mode 0600. `O_EXCL` never follows a link, so a dangling link cannot create a
     file elsewhere.
   - An existing database is checked with `lstat` only. It must not be a symbolic
     link, must be a regular file with one name, and must be owned by the user.
2. **Right after `sqlite3.connect`, before anything is written:**
   - `lstat` must show the same file as before (device and inode).
   - SQLite's `PRAGMA database_list`, which reports the opened file with every link
     resolved, must equal the real folder path plus the file name.
3. **After SQLite has read the file:** the database and its side files are checked
   again and tightened to 0600 if needed. A file that is not a database fails before
   this step, so its content and permissions are never changed.

Existing databases keep all their data (`test_existing_database_is_kept_and_tightened`).

**Why existing files are never opened by ChangePlus** (tests:
`test_opening_never_drops_another_connections_lock`): on POSIX, closing any
descriptor for a file drops every lock this process holds on it, including the locks
of another SQLite connection in the same process. Measured with SQLite 3.47.1:
- Closing a descriptor of the database file dropped the shared lock that stops
  another process from switching the database out of WAL mode.
- Closing one of `-shm` dropped the WAL write lock.
- Closing one of `-wal` had no effect.

Both lock tests were confirmed to fail when the code is changed to open and close
those files.

**The audit log** (`append_private`; tests: `TestAuditLogFile`,
`TestAuditLogIsNeverRedirected` in `tests/unit/test_storage_failures.py`):
- The file is opened with `O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW | O_NONBLOCK |
  O_CLOEXEC` and created 0600.
- `fstat` on the open descriptor must show a regular file with one name, owned by
  the user. Then `fchmod 0600` is applied to that same descriptor.
- Symbolic links (including dangling ones), hard links, FIFOs (which never block)
  and folders are refused, and anything they point to is untouched.
- If `fchmod` fails, the descriptor is closed and the write is refused.

**Measured SQLite facts this design relies on, or rules out:**
- SQLite's `nofollow` URI parameter is silently ignored. A database opened with
  `?nofollow=1` through a symbolic link opened normally. Python 3.12's
  `sqlite3.connect` cannot pass SQLite's `SQLITE_OPEN_NOFOLLOW` flag. ChangePlus
  therefore does not rely on SQLite to refuse links.
- SQLite resolves symbolic links in the database path. Through a link it opens, and
  creates `-wal` and `-shm` next to, the link's target. A dangling link made SQLite
  create the target. Both are now refused before SQLite runs.
- This SQLite build refuses a symbolic link at `-wal` or `-shm` by itself. ChangePlus
  does not depend on that: it refuses them first.

### Limitations (Linux)

- **The same-user race.** Between a check and SQLite's own open, or between a check
  and the `chmod` of an existing database or side file, a process running as the
  same user could swap a file for a link or another file.
  - The swap during `connect` is detected afterwards, before anything is written:
    `test_swap_to_a_symlink_is_detected` and
    `test_swap_to_another_regular_file_is_detected`.
  - One sequence is not detectable: a swap that SQLite opens and that is swapped back
    before the check.
  - The `chmod` goes by path, because Linux has no `lchmod` and opening the file
    would break locks (see above). It is followed by a fresh `lstat` that must show
    the same regular file.

  The private, user-owned data folder means only processes running as the user can
  make such a swap. ChangePlus does not defend against code that already runs as
  the user.
- **Only the final path component is protected from links.** Folders above the data
  folder, or a data folder placed elsewhere through a link, are followed.
- **Filesystems without POSIX permissions** (FAT, exFAT, some network and FUSE
  mounts) are not supported for private storage.
  - If `chmod` or `fchmod` fails there, the operation is refused.
  - If the filesystem reports modes it does not enforce, ChangePlus cannot tell,
    and makes no privacy guarantee there.
- **Linux access-control lists:** 0600 and 0700 leave named users and groups no
  effective access. This follows from how Linux applies the mode to the list, and is
  not yet covered by a test.
- **Untested:** a real full disk (ENOSPC), as noted above.

### Windows today (no guarantee)

`_windows.py` exists so ChangePlus keeps working on Windows without claiming
private storage:
- Links and other reparse points are refused only when seen by `lstat` before an
  open, which is a racy check.
- Hard links and non-regular files are refused.
- No access-control list is set or checked.
- SQLite itself follows reparse points.

It has not been run on Windows. `mypy --strict --platform win32` type-checks it.

## Storage: known limits

- **A stored commit is not updated.** It stays as it was first stored, with one exception: a
  commit stored with incomplete evidence is completed when a later run reads all of it.
  `first_seen_at` never changes, and complete evidence is never replaced by incomplete evidence.
- **The journal mode is not read back.** `SQLiteStore.open` asks for WAL, `synchronous=FULL` and
  `foreign_keys=ON`, and does not check what SQLite returns. On a local disk all three were
  confirmed active. SQLite can keep another journal mode without an error on filesystems without
  the shared memory that WAL needs. Do not put the data folder on a network filesystem.
- **A repository is identified by its path only.** A different repository that later appears at
  the same path inherits the stored history and checkpoints of the first. A repository that is
  moved starts a new, empty history.
- **SHA-1 repositories only.** SHA-256 repositories are refused before anything is stored.

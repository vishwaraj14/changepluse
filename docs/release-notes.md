# Release notes and changelogs

`changeplus release` turns the commits between two versions into notes that your readers understand,
and a technical changelog for developers. It asks you what Git cannot know, and creates the final
files only after you approve them. No AI is needed, and nothing is sent or published.

## 1. Create a draft

```sh
changeplus release --base v1.0 --head v1.1 --label 1.1 --audience customer --tone friendly
```

| Option | Meaning |
|---|---|
| `--base` | The previous version: a tag, branch or commit. It is not included. |
| `--since`, `--until` | Instead of `--base`: the first and the last day, as `YYYY-MM-DD`. Both are included. Without `--until`, until today. |
| `--head` | The new version, included. Default: `HEAD`. |
| `--label` | The version name in the title |
| `--audience` | `non-technical` (default), `business`, `customer`, `technical` or `developer` |
| `--tone` | `professional` (default), `friendly`, `formal` or `concise` |

This prints a run ID and the path of a draft. Commits are sorted by what their messages declare, such
as `feat:`, `fix:` or `BREAKING CHANGE:` ([Conventional
Commits](https://www.conventionalcommits.org/)). Other commits become questions, not guesses. Commits that
changed only tests, or only documentation, count as internal.

### Dates

```sh
changeplus release --since 2026-12-01 --until 2026-12-15 --audience technical
```

- A day is a day in your [report timezone](daily-reports.md), whatever timezone a commit was written in. It
  starts at 00:00:00, which belongs to the new day. Days with a clock change have 23 or 25 hours.
- The date is the author date, or the committer date if you set `activity_date = "committer"`. It is the same
  rule as in `changeplus summary`.
- Only commits that are part of `--head` count. The draft keeps the exact start and end time and the head
  commit, so approving it later gives the same commits, also after new ones or a change of the timezone.
- If a merge brought in older work, a notice lists it. It is not in the release, because its date is not in
  the period. Use `--base` if you want everything that is new in a version.

### Items

Commits about the same thing become one item, with one sentence. Each group has reasons, for example the
same scope in `feat(cart): ...`, the same issue number, a topic that both messages name together with a file that
both changed, or code that uses what the other commit added. A shared date, author or folder is not a reason.
A commit without a reason stays alone, and a bug fix is only put with a new feature if something besides the
scope connects them.

If you allowed [reading source code](code-changes.md) and the [index](index-search.md) has all commits of the
release, the index is used. Otherwise up to 200 commits are read from Git. A release never makes or updates the
index. Without the permission, or for more commits, only messages and file names connect commits.

### Who it is for

| Audience | What they get |
|---|---|
| `non-technical`, `business`, `customer` | One sentence for each item. No commit numbers, file names or code. What has only technical wording is left out, and the notes say how much that is. |
| `technical` | Each item with its commits, files, functions, tests, the reason it is one item, and its status |
| `developer` | The technical changelog: the items, then every commit |

## 2. Answer the questions and approve

```sh
changeplus release --approve RUN_ID
```

In a terminal, ChangePlus asks at most nine questions, and only those that this release needs. Then you check
the title and the summary.

1. Have you read the notices, for example about possible duplicates?
2. What kind of changes are the unclear ones? All are in one list. Answer with `1n 2x`, or `ok` for the
   suggestions. `u` means that you do not know; the notes will not describe that change.
3. Are the sentences right for your readers? Press Enter to agree with all, or type a number to change one or
   to make it `internal`.
4. May changes that only have technical wording be left out? This is in the same list.
5. Is what is off by default switched on? This is only asked if a message says so.
6. Who is affected?
7. Must anyone act?
8. Is the release deployed, and was it checked in production?
9. Are there known issues?

It questions words that your readers may not know, and claims that the commit messages do not contain:

```
  Proposed: Cache the product index.
  Your sentence: Product search answers faster.
  Check: "faster" (speed) is not in the commit messages
  Is this true, and right for your readers? [y/N]:
```

### What the notes say about the status

| Status | Known from |
|---|---|
| Implemented in code | Commits that changed product files |
| Configured | Commits that changed a configuration file. What is set in production is not known. |
| Disabled by default | A message that says so, such as "disabled by default" or "behind a flag" |
| Deployed | Only your answer |
| Verified in production | Only your answer |

Everything else is `unknown`. A commit message that says "now live" is not proof: it was written before the
release. If you do not answer, the notes say that it is not confirmed.

Every answer is saved. Press Ctrl+C to stop, and run the same command to continue. At the end you see
the whole text and type `yes`, `change` or `stop`.

## 3. Use the files

After `yes`, ChangePlus creates three files and prints their folder:

| File | For |
|---|---|
| `release-notes.md` | Your readers. Except for developers, it has no commit numbers, file names or code. |
| `technical-changelog.md` | Developers. Every commit of the range, once. |
| `release-notes.json` | Tools. Every sentence with the commits it comes from and who wrote it, and every item with its files, functions, tests, reasons and status. |

`changeplus release --list` shows all drafts and approved releases.

## Optional: let Claude Code improve the wording

```sh
changeplus release --share RUN_ID
```

This asks for your permission to give Claude Code the **full commit messages of this one release**, and the
names of the files, functions and tests they are about. It never gets source code.
Claude Code sends them to Anthropic. Then ask in Claude Code: "Improve the wording of release RUN_ID".

It needs the [Claude Code plugin](../plugins/claude-code/README.md). Claude can only change the draft.
Its wording is refused if it leaves out a commit, or adds numbers, dates, benefits or promises that the
messages do not contain. Only you can answer the questions and approve, in a terminal.

Other AI assistants do not have this.

## Drafts made with 0.1.0

They still open and can be approved. Each commit is its own item, because they were made without groups. Answers
you gave before are kept. Make a new draft to get items.

## When a release cannot be approved

- **Shallow clone:** the history may be incomplete. Run `git fetch --unshallow`, then make a new draft.
- **Missing file lists:** Git could not read some commits, for example in a partial clone. Get the
  missing objects, then make a new draft.
- **The range changed:** the tag or branch now means other commits. Make a new draft.

ChangePlus checks words, not truth. It cannot tell whether a sentence is correct; that is what your
approval is for. The same is true for items: most groups come from what authors wrote, so vague messages give
vague or missing groups.

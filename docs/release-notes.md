# Release notes and changelogs

`changepulse release` turns the commits between two versions into notes that your readers understand,
and a technical changelog for developers. It asks you what Git cannot know, and creates the final
files only after you approve them. No AI is needed, and nothing is sent or published.

## 1. Create a draft

```sh
changepulse release --base v1.0 --head v1.1 --label 1.1 --audience customer --tone friendly
```

| Option | Meaning |
|---|---|
| `--base` | The previous version: a tag, branch or commit. It is not included. |
| `--head` | The new version, included. Default: `HEAD`. |
| `--label` | The version name in the title |
| `--audience` | `non-technical` (default), `business`, `customer` or `developer` |
| `--tone` | `professional` (default), `friendly`, `formal` or `concise` |

This prints a run ID and the path of a draft. Commits are sorted by what their messages declare, such
as `feat:`, `fix:` or `BREAKING CHANGE:` ([Conventional
Commits](https://www.conventionalcommits.org/)). Other commits become questions, not guesses.

## 2. Answer the questions and approve

```sh
changepulse release --approve RUN_ID
```

In a terminal, ChangePulse asks:

- what kind of change an unclear commit is
- whether each sentence is right for your readers; press Enter, type your own, or type `internal` to
  leave it out
- who is affected, whether anyone must act, and whether there are known issues

It questions words that your readers may not know, and claims that the commit messages do not contain:

```
  Proposed: Cache the product index.
  Your sentence: Product search answers faster.
  Check: "faster" (speed) is not in the commit messages
  Is this true, and right for your readers? [y/N]:
```

Every answer is saved. Press Ctrl+C to stop, and run the same command to continue. At the end you see
the whole text and type `yes`, `change` or `stop`.

## 3. Use the files

After `yes`, ChangePulse creates three files and prints their folder:

| File | For |
|---|---|
| `release-notes.md` | Your readers. Except for developers, it has no commit numbers, file names or code. |
| `technical-changelog.md` | Developers. Every commit of the range, once. |
| `release-notes.json` | Tools. Every sentence with the commits it comes from and who wrote it. |

`changepulse release --list` shows all drafts and approved releases.

## Optional: let Claude Code improve the wording

```sh
changepulse release --share RUN_ID
```

This asks for your permission to give Claude Code the **full commit messages of this one release**.
Claude Code sends them to Anthropic. Then ask in Claude Code: "Improve the wording of release RUN_ID".

It needs the [Claude Code plugin](../plugins/claude-code/README.md). Claude can only change the draft.
Its wording is refused if it leaves out a commit, or adds numbers, dates, benefits or promises that the
messages do not contain. Only you can answer the questions and approve, in a terminal.

Other AI assistants do not have this.

## When a release cannot be approved

- **Shallow clone:** the history may be incomplete. Run `git fetch --unshallow`, then make a new draft.
- **Missing file lists:** Git could not read some commits, for example in a partial clone. Get the
  missing objects, then make a new draft.
- **The range changed:** the tag or branch now means other commits. Make a new draft.

ChangePulse checks words, not truth. It cannot tell whether a sentence is correct; that is what your
approval is for.

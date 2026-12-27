# Limitations

What ChangePlus cannot do, and what its reports do not prove.

## Platforms

| Platform | Status |
|---|---|
| Linux | Tested, with git 2.30.9, 2.34.1, 2.44.4 and 2.56.1 |
| macOS | Never tested. See [what is known](#macos-and-windows). |
| Windows | Not supported. Opening a repository is refused. |

Python 3.11 to 3.15 are tested.

### macOS and Windows

We have read the code for these systems and imitated the folders of macOS on Linux, but never run ChangePlus on them.

| | macOS | Windows |
|---|---|---|
| Opening a repository | Should work | Refused: the check that you own it does not exist there |
| Git | A Git from Homebrew should work. Apple's `/usr/bin/git` starts another program, and ChangePlus lets Git start none, so it may fail. | Not tried |
| Folders | One for settings and data, `~/Library/Application Support/changeplus` | Under `AppData` |
| Private files | File permissions are set, but access-control lists are not checked | Not protected |
| Parsing source code | The time limit works. The memory limit may be refused by the system. | No memory limit |
| Database | No difference known; use a local disk | Not tried |
| Claude Code plugin | The start script needs only `sh`, which macOS has | Needs `sh`, which Windows does not have |

In WSL on Windows, ChangePlus should work as on Linux. That is not tested either.

## What reports cover

- Only the checked-out branch, and only commits. Uncommitted work and other branches are missing.
- `search` finds only commits that a daily report has stored. With `--indexed` it finds those of the last
  `changeplus index`, which you run yourself.
- `--author` compares names or a full email. Two people with the same name are not told apart.
- Each branch has its own starting point, so a commit can be reported once per branch.
- After a rebase, commits you already saw are listed again as new.
- Summaries by date read the whole branch, so they are slower in very large repositories.

## What reports do not prove

- **Commit messages are claims.** ChangePlus reports what authors wrote. It does not check what the
  code does.
- **Dates can be set by anyone.** They do not prove when work was done.
- **Line counts do not measure effort or quality.** Do not use them to compare people.

## Changed functions and classes

- Only Python, JavaScript and TypeScript, and only where the code changed, not what the change means.
- A file the parser does not fully understand is marked, and its list may have gaps.
- Related tests are found by reading imports and names. No test is run, and some are missed.
- Groups of commits are suggestions. In two public projects, a few groups held a commit that did not
  belong ([details](architecture.md#related-tests-and-groups)).
- More in [Changed functions and classes](code-changes.md#what-it-does-not-tell-you).

## The index

- The first index of a long history takes minutes. The largest one tried has 18,180
  commits: 20 minutes with source code, 45 seconds without ([benchmarks](benchmarks.md)).
- A repository that is moved to another folder needs a new index. The old one stays until you delete the
  database.
- Search looks for text. It does not know that two words mean the same.
- More in [The index](index-search.md).

## Release notes

- You choose the range with `--base` and `--head`, or with dates. ChangePlus does not find the previous version.
- Items are only as good as the messages. Without scopes, issue numbers or clear words, related commits stay
  apart, and a word with several meanings can join commits that only share an area.
- Deployment is one answer for the whole release. ChangePlus is not connected to any deployment system, and it
  reads "disabled by default" from messages, not from the code.
- The wording checks and the words that count as a topic are English.
- The checks for unsupported claims are lists of English words. They miss claims in other words or
  languages.
- "Only you can approve" protects against mistakes, not against a hostile program that runs as your
  user. Such a program could imitate a terminal.

## Upgrading from version 0.1.0

- Only data on Linux was tested. Links inside the old reports folder are not copied, and are named.
- If you used both versions, their histories are not merged.

## Privacy

- ChangePlus's own commands contact no service. **An AI assistant that you connect sends what it
  receives to its provider.** See [Privacy](../README.md#privacy).
- Secrets are recognized by their shape. An ordinary password in a commit message is not recognized.
- Authors' email addresses are left out, but an address typed in a commit message stays.
- Reports and history are stored unencrypted, readable only by your user.

## Repositories that are refused

These are refused for safety, even when they are harmless:

- repositories whose Git configuration includes another file (`include.path`)
- clones made with `--shared` or `--reference`, or with `--separate-git-dir`
- repositories owned by another user, which includes some container setups
- SHA-256 repositories

The reasons are in the [architecture notes](architecture.md#limitations).

## AI assistants

Claude Code is tested on Linux. [Codex](integrations/codex.md) and [Cursor](integrations/cursor.md) are
partially verified: no answer from a signed-in app has been checked. Grok Build has not been tested.
Cloud versions of these tools cannot reach a server on your computer.

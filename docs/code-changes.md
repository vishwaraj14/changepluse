# Changed functions and classes

`changeplus changes` shows which functions, classes and methods a commit added, modified or removed.
It needs two things that ChangePlus otherwise does without: the parsers, and your permission to read
source code.

## Set up

Install ChangePlus with the `code-intelligence` extra:

```sh
uv tool install "changeplus-dev[code-intelligence]"
```

Then allow it for a repository. This is a separate decision from `changeplus init`:

```sh
changeplus init --code
```

`changeplus init --list` shows where you allowed it. `changeplus init --revoke --code` withdraws only
this, and `changeplus init --revoke` withdraws everything.

## Use

```sh
changeplus changes                          # the newest commit
changeplus changes 4f4fe22                  # one commit, branch or tag
changeplus changes --last 5                 # the newest commits
changeplus changes --from v1.0 --to v1.1    # after v1.0, up to and including v1.1
```

```
- **Fix session refresh**
  `aea15700d9` · Maya · 2026-12-01 UTC
    - modified: src/auth/session.py (+2 -2)
        - modified method Session.refresh (lines 11-12, declaration changed)
```

"Declaration changed" means that something before the body changed: parameters, base classes or
decorators. "Changed places outside these" are changes such as imports. At most 200 commits are
analyzed at a time. `--format json` gives every detail, and how deeply each file was looked at:

| `analysis` | What is known |
|---|---|
| `metadata` | File name, status and line counts |
| `diff` | Also which lines changed |
| `syntax` | Also which functions, classes and methods changed |

If a level cannot be reached, you still get the one before it, and the reason.

## Related tests

`--tests` also looks for the tests that use what changed:

```sh
changeplus changes 4f4fe22 --tests
```

```
  Related tests:

    - tests/test_token.py (confirmed)
        - uses .renew (line 6) of Token, imported from src/auth/tokens.py at line 1
```

| | Meaning |
|---|---|
| `confirmed` | The test file imports from the changed file and uses the changed function, class or method |
| `possible` | It uses only the class around a changed method, calls a method of that name on something unknown, or is only named after the changed file |

For removed code, ChangePlus searches the version before the commit and says so. No test is run, so
this does not show that a test covers the changed lines, or passes.

## Grouped activity

`changeplus activity` puts commits together that belong together, and gives the reason for every
connection:

```sh
changeplus activity                         # the newest 20 commits
changeplus activity --since 2026-12-01      # also --until, --last, --from, --to and --author
```

```
## 1. token, Token.renew

- **Add token renewal**
  `bcaa628938` · Maya · 2026-12-01 UTC · 1 file
    - changed: Token (added), Token.renew (added), Token.drop (added), issue (added)
- **Renew quietly**
  `32fd7ccf8a` · Sam · 2026-12-01 UTC · 1 file
    - changed: Token.renew (modified)

Why they are together:

- `bcaa628938` and `32fd7ccf8a`: modified Token.renew in src/auth/tokens.py, which the other commit added
```

One of these connects two commits:

- one message reverts the other commit, is a `fixup!` of it, or both name the same issue
- one commit mostly continues, tests or removes code that the other added

Or two different ones of these together:

- the first lines of both messages share an unusual word
- both changed the same function or file, or one uses what the other changed
- the same small merge brought in both

Dates, authors and shared folders are never a reason. Commits without a connection are listed on their
own. The title of a group is what its commits have in common, not a description. Without permission to
read source code, or without the parsers, groups come from messages, file names and merges only.

At most 200 commits are grouped at a time. Nothing is saved. To keep the results for a whole branch and
search them, make an [index](index-search.md).

## What it does not tell you

- **What a change means.** It finds where code changed, not what the change does, whether it is correct,
  or what else it affects.
- **Renames of functions.** They appear as one removed and one added function. Renamed files are
  recognized.
- **Changes in other languages.** Python, JavaScript and TypeScript are parsed.
- **Functions inside a call**, such as `const Card = memo(() => ...)`. They count as places outside
  functions and classes.
- **Everything in files the parser does not fully understand.** Those files are marked. The TypeScript
  parser does not know `in` and `out` before type parameters, for example.

- **All related tests or commits.** Tests that reach the code through a fixture, a helper, a base class
  in another file, a command line or a path alias of a build tool are missed or only `possible`. An
  import that could mean two files is ignored.
- **Whether a group is right.** Groups are suggestions. Read the reasons.

A changed comment or changed formatting inside a function counts as a modified function.

## Privacy

Everything happens on your computer. ChangePlus reads the changed source files of the commits you ask
about. For `--tests` and `activity` it also reads test files and package index files, such as
`__init__.py`, that did not change. It keeps names and line numbers while it works. It does not store or show source text. It never opens files
called `.env`, `secrets`, `credentials` or like an SSH key, even if they end in `.py` or `.js`.

# Changed functions and classes

`changepulse changes` shows which functions, classes and methods a commit added, modified or removed.
It needs two things that ChangePulse otherwise does without: the parsers, and your permission to read
source code.

## Set up

Install ChangePulse with the `code-intelligence` extra:

```sh
uv tool install "changepulse-dev[code-intelligence]"
```

Then allow it for a repository. This is a separate decision from `changepulse init`:

```sh
changepulse init --code
```

`changepulse init --list` shows where you allowed it. `changepulse init --revoke --code` withdraws only
this, and `changepulse init --revoke` withdraws everything.

## Use

```sh
changepulse changes                          # the newest commit
changepulse changes 4f4fe22                  # one commit, branch or tag
changepulse changes --last 5                 # the newest commits
changepulse changes --from v1.0 --to v1.1    # after v1.0, up to and including v1.1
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

A changed comment or changed formatting inside a function counts as a modified function.

## Privacy

Everything happens on your computer. ChangePulse reads the changed source files of the commits you ask
about, and keeps names and line numbers. It does not store or show source text. It never opens files
called `.env`, `secrets`, `credentials` or like an SSH key, even if they end in `.py` or `.js`.

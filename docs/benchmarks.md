# Benchmarks

The same questions, asked in four ways: Git commands, the ChangePlus command line without and with an
[index](index-search.md), and the [MCP tools](mcp.md), called directly and by Claude Code. Measured in December 2026 on
a laptop with an Intel Core i5-1235U and Linux.

## In short

- **If you know the right Git command, use it.** It answers in milliseconds, and was right for almost every question.
- **ChangePlus names what Git does not:** the functions and methods in a commit. Git shows the lines, and you read them.
- **An AI assistant gains on a large project, not on a small one.** With 3,460 commits, answers from ChangePlus alone
  took about half the time and half the cost of answers from Git, and were complete. With 611 commits they cost about a
  quarter more, with the same results.
- **An index costs time once:** seconds for hundreds of commits, minutes for thousands.

## The projects

| | Commits | Right answers known from |
|---|---|---|
| Small, made up | 11 | We wrote the commits: a renamed and a deleted file, a merged branch, a refactoring, a commit with only tests, and messages such as "wip" and "fix stuff" |
| Medium, made up | 611 | The same, with 600 other commits around them |
| [Click](https://github.com/pallets/click) | 3,460 | Git, and comparing the text of every version of a function with Python's own parser |
| [pytest](https://github.com/pytest-dev/pytest) | 18,180 | Only used for speed |

## Answers

*Right* is the share of the answer that is correct, and *found* the share of the correct answer that was found. Merge
commits are left out. Every change to the text of a function counts, also to its comments and decorators. Times are the
median of five. The small project gave the same picture as the medium one.

| Question | Project | Git | Command line | With index | MCP tool |
|---|---|---|---|---|---|
| Commits that changed a function | Medium | all right, 19 ms | – | all right, 269 ms | all right, 22 ms |
|  | Click | right 1.00, found 0.96, 105 ms | – | all right, 282 ms | all right, 47 ms |
| Commits that changed a file, also under earlier names | Medium | all right, 17 ms | – | right 1.00, found 0.67, 261 ms | all right, 21 ms |
|  | Click | all right, 32 ms | – | right 1.00, found 0.57, 320 ms | all right, 617 ms |
| Commit that deleted a file | Medium | all right, 16 ms | – | all right, 263 ms | all right, 25 ms |
| Functions and methods in a commit | Medium | wrong | all right, 315 ms | – | all right, 24 ms |
|  | Click | wrong | all right, 366 ms | – | all right, 25 ms |
| Tests that belong to a commit | Medium | all right, 2 ms | all right, 376 ms | – | all right, 25 ms |
| Commits of one piece of work | Medium | all right, 10 ms | – | – | all right, 19 ms |
| Commits of a person in a period | Medium | all right, 7 ms | all right, 290 ms | – | all right, 61 ms |
|  | Click | all right, 6 ms | all right, 587 ms | – | right 1.00, found 0.64, 328 ms |

"–" means that there is no command for it. Without an index, the command line reads at most 200 commits at a time.

What is behind the numbers:

- **Functions of a commit.** Git names only the nearest line that is not indented: `class Session` instead of
  `Session.refresh`. The right lines are in the diff, so a person finds the answer by reading.
- **History of a function.** The command for Git needs the line numbers of today: `git log -L 5,7:src/auth/session.py`.
- **Files under earlier names.** `search --indexed` looks for the words you type, so it does not find commits from
  before a rename. The MCP tool and `git log --follow` do.
- **Commits of a person.** The MCP tool returns at most 100 commits, and says how many it left out.
- **Commits of one piece of work.** Here Git had an easy task, because all messages had the word "coupons".
- **Times.** Starting ChangePlus takes about a quarter of a second. The MCP server is started once.

## Claude Code

Each question was asked in a new session, with only Git and file tools, with only ChangePlus, or with both. Averages
for each question:

| | Medium: 6 questions, 2 times each | Click: 2 questions, 3 times each |
|---|---|---|
| **Git** | right 1.00, found 1.00 · 10.8 s · 95,000 tokens · $0.14 | right 1.00, found 0.98 · 29.9 s · 222,000 tokens · $0.38 |
| **ChangePlus** | right 1.00, found 1.00 · 11.0 s · 105,000 tokens · $0.18 | right 1.00, found 1.00 · 15.9 s · 98,000 tokens · $0.19 |
| **Both** | right 1.00, found 1.00 · 10.7 s · 98,000 tokens · $0.17 | right 1.00, found 1.00 · 28.1 s · 232,000 tokens · $0.36 |

Tokens are all input tokens, most of them from the cache.

- **With both, Claude mostly chose Git,** so having ChangePlus there changed little. To use it, name it in your
  question or start a skill, such as `/changeplus:repository-history`.
- With Git, Claude missed one of 26 commits each time it was asked for the history of a function in Click.
- **These are few runs:** 18 for each way, with one version of Claude Code (2.1.358) and its standard model. In the runs with
  Git, some commands were refused because only simple Git commands were allowed, which made them longer. Take the
  numbers as a first impression.

## Making the index

| | Medium, 611 | Click, 3,460 | pytest, 18,180 |
|---|---|---|---|
| First index, with source code | 6 s | 1 min 56 s | 20 min * |
| First index, without source code | | 7 s | 45 s * |
| Again, nothing new | 0.3 s | 0.3 s | 0.7 s |
| Search | 0.3 s | 0.3 s | 0.4 s |
| Database | | 12 MB | 83 MB |

\* While other programs were working on the same computer.

With source code, most of the time goes into finding the tests that use what changed. The times here include starting
the program. Those in [Architecture](architecture.md#speed) do not.

## Evidence and convenience

These are judgements, not measurements.

| | Git | ChangePlus |
|---|---|---|
| Evidence | The original | SHAs, files and line numbers from Git, and a reason for each connection. Check it with `git show`. |
| Setup | None | Installation, a permission for each repository, an index |
| Knowledge you need | The right command and its options | A question, or one short command |
| Up to date | Always | The index is as new as its last update. It says when it is behind. |
| Languages | All | Functions and tests only for Python, JavaScript and TypeScript |

## Repeat it

```sh
uv run python benchmarks/compare.py                 # the two made-up projects, about 20 seconds
uv run python benchmarks/compare.py /path/to/click  # about 4 minutes
uv run python benchmarks/ask_claude.py FOLDER       # uses your Claude account
uv run python benchmarks/index.py /path/to/project
```

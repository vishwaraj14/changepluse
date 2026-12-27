# Contributing

Thank you for helping. For a larger change, please open an issue first, so that we can agree on the
approach before you write it.

## Set up

You need Linux, git and [uv](https://docs.astral.sh/uv/getting-started/installation/).

```sh
git clone https://github.com/vishwaraj14/changepluse.git
cd changepluse
uv sync --extra dev
```

Run your working copy with `uv run changeplus`. To keep your own settings and history out of it, use
the [demo project](docs/getting-started.md).

## Check your change

```sh
uv run ruff check .
uv run mypy
CHANGEPLUS_TEST_GIT=/usr/bin/git uv run pytest
```

`CHANGEPLUS_TEST_GIT` lists the git programs to test with, separated by `:`. Without it, the tests in
`tests/compat` are skipped. The tests create their own repositories and do not use the network, your
settings or your Git configuration.

| Folder | Tests |
|---|---|
| `tests/unit` | Single modules |
| `tests/integration` | Commands, reports, the MCP server and the examples |
| `tests/security` | Hostile repositories and environments |
| `tests/compat` | What git itself does, on every version you list |

If you change something in `plugins/claude-code` or `.claude-plugin`, and have Claude Code, also run
`claude plugin validate . --strict` and `claude plugin validate plugins/claude-code --strict`.

Maintainers: [Releasing](docs/releasing.md) has the steps for a new version.

## Rules that keep ChangePlus safe

- **Git runs only through** `src/changeplus/collectors/git.py`. A new Git command or option needs a
  security test.
- **Analyzed repositories are never written to**, and none of their code, hooks or configured programs
  run.
- **ChangePlus opens no network connection.**
- **Nothing is invented.** Reports contain what Git recorded. If something is unknown, say so.
- **MCP tools cannot approve a release or give access**, and never take a path.
- **An integration is called tested** only after it was used in the real application.

[Architecture](docs/architecture.md) explains the reasons.

## Pull requests

- Keep each pull request to one subject, with a test that fails without your change.
- Update the documentation and [CHANGELOG.md](CHANGELOG.md) if users will notice the change.
- Use invented names, `example.invalid` addresses and placeholder paths. Never include real secrets,
  company data or paths from your computer.

Contributions are licensed under the [Apache License 2.0](LICENSE).

Report security problems privately, as described in [SECURITY.md](SECURITY.md).

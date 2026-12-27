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

## Change the version

Everything has one version, and `tests/unit/test_versions.py` fails if a place is forgotten. Claude Code gives
users a new plugin only when the version changes, so change it for every release, even if only the plugin is
different.

| File | Value |
|---|---|
| `pyproject.toml` | `version` |
| `pyproject.toml` of the package in `compat/` | `version`, and the version of `changeplus-dev` in both places |
| `plugins/claude-code/.claude-plugin/plugin.json` | `version` |
| `.claude-plugin/marketplace.json` | `version` of the plugin |
| `uv.lock` | Run `uv lock` |

A final version is written the same everywhere: `0.2.0`. Others are not: `0.2.0.dev0` and `0.2.0rc1` in Python
are `0.2.0-dev.0` and `0.2.0-rc.1` in the two JSON files.

Use the next patch version for corrections, and the next minor version for new features or for changes that
users have to react to. The package in `compat/` keeps the command of version 0.1.0 working.

Publish the package on PyPI before the plugin reaches the `main` branch: the plugin's users install the package
first.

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

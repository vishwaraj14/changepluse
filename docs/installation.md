# Installation

The package on PyPI is called `changeplus-dev`. The command is `changeplus`.

## What you need

- **Linux.** Windows refuses to open repositories, and macOS has never been tested. See
  [Limitations](limitations.md#platforms).
- **git.** Tested with 2.30.9, 2.34.1, 2.44.4 and 2.56.1.
- **[uv](https://docs.astral.sh/uv/getting-started/installation/)**, or Python 3.11 or later with
  pip.

An internet connection is needed once, to download the Python packages that ChangePlus uses.

## Install with uv

```sh
uv tool install "changeplus-dev[code-intelligence]"
changeplus --version
```

uv installs it with its dependencies in an environment of its own. If the command is not found, run
`uv tool update-shell` and open a new terminal.

`[code-intelligence]` adds the parsers that show [which functions and classes changed](code-changes.md). Without it,
everything else works.

## Install with pip

Use a virtual environment:

```sh
python3 -m venv ~/.venvs/changeplus
~/.venvs/changeplus/bin/pip install "changeplus-dev[code-intelligence]"
~/.venvs/changeplus/bin/changeplus --version
```

Then use the full path, or add `~/.venvs/changeplus/bin` to your `PATH`.

## Install from source

```sh
git clone https://github.com/vishwaraj14/changepluse.git
cd changepluse
uv build
uv tool install "$(ls dist/changeplus_dev-*.whl)[code-intelligence]"
```

## Upgrade from version 0.1.0

`changeplus-dev` is a new package, so `uv tool upgrade` is not enough: follow the [upgrade steps](upgrading.md). Your settings, permissions, history and reports are
copied by the first command, and nothing is deleted.

## Allow a repository and make a report

```sh
cd /path/to/your/project
changeplus init --author "Your Name"
changeplus daily
```

Use your name as it appears in your commits; `git log -1 --format=%an` shows it for the last one.
If the project has a long history, start later: `changeplus daily --from v1.0`, with any tag, branch
or commit.

## Where files are kept

Nothing is ever written into your repositories.

| Folder | Contents |
|---|---|
| `~/.config/changeplus` | `config.toml` (your settings) and `permissions.toml` (allowed repositories) |
| `~/.local/share/changeplus` | History, daily reports and release notes. Only your user can read it. |

If `XDG_CONFIG_HOME` or `XDG_DATA_HOME` is set, those folders are used instead.

## Update

```sh
uv tool upgrade changeplus-dev
```

If you use the Claude Code plugin, [update it too](../plugins/claude-code/README.md#update).

From source, run `git pull` and then `uv tool install --reinstall .` in your copy of the repository.

## Remove

```sh
uv tool uninstall changeplus-dev
```

The Claude Code plugin is [removed separately](../plugins/claude-code/README.md#remove).
Your settings and reports stay. To remove them too, delete the two folders above.

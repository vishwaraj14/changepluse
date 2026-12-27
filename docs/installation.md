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
uv tool install changeplus-dev
changeplus --version
```

uv installs it with its dependencies in an environment of its own. If the command is not found, run
`uv tool update-shell` and open a new terminal.

To also see [which functions and classes changed](code-changes.md), install the parsers with it:

```sh
uv tool install "changeplus-dev[code-intelligence]"
```

Everything else works without them.

## Install with pip

Use a virtual environment:

```sh
python3 -m venv ~/.venvs/changeplus
~/.venvs/changeplus/bin/pip install changeplus-dev
~/.venvs/changeplus/bin/changeplus --version
```

Then use the full path, or add `~/.venvs/changeplus/bin` to your `PATH`.

## Install from source

```sh
git clone https://github.com/vishwaraj14/changepluse.git
cd changepluse
uv build
uv tool install dist/changeplus_dev-*.whl
```

## Moving from ChangePulse

ChangePlus was called ChangePulse before version 0.2.0. It is the same product.

```sh
uv tool uninstall changepulse-dev
uv tool install changeplus-dev
changeplus summary
```

The first `changeplus` command copies what ChangePulse kept, and tells you so:

| From | To |
|---|---|
| `~/.config/changepulse` | `~/.config/changeplus` |
| `~/.local/share/changepulse` | `~/.local/share/changeplus` |
| `changepulse.db` | `changeplus.db`, and an unchanged copy in `backups/` |

- **The old folders stay.** ChangePlus reads them once and does not change your files in them. SQLite may
  leave two small helper files (`-shm`, `-wal`) next to the old database. Delete the old folders yourself
  when you no longer need them.
- **It happens once.** If a new data folder exists, nothing is copied. If something goes wrong, nothing
  half-done is used, and the next command tries again. `changeplus migrate` shows what was done.
- **To start the copy again,** move both new folders away and run `changeplus migrate`.
- **To go back,** run `uv tool uninstall changeplus-dev` and `uv tool install changepulse-dev==0.1.0`. It
  continues where it was when you moved. What you did with ChangePlus since then is not in it.
- **Do not use both.** Each has its own history after the copy, and they are not merged.

If you upgrade `changepulse-dev` instead, the `changepulse` command keeps working and starts ChangePlus.
Your AI assistant's settings can stay as they are, as long as that package is installed. To move them,
write `changeplus` where they say `changepulse`. In Claude Code, install the
[new plugin](../plugins/claude-code/README.md#install); tools you allowed by name need to be allowed again,
because the plugin's name is part of theirs.

A `.changepulse.toml` file in a repository is still read if there is no `.changeplus.toml`.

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

# Installation

The package on PyPI is called `changepulse-dev`. The command is `changepulse`.

## What you need

- **Linux.** Windows refuses to open repositories, and macOS has never been tested. See
  [Limitations](limitations.md#platforms).
- **git.** Tested with 2.30.9, 2.34.1, 2.44.4 and 2.56.1.
- **[uv](https://docs.astral.sh/uv/getting-started/installation/)**, or Python 3.11 or later with
  pip.

An internet connection is needed once, to download the Python packages that ChangePulse uses.

## Install with uv

```sh
uv tool install changepulse-dev
changepulse --version
```

uv installs it with its dependencies in an environment of its own. If the command is not found, run
`uv tool update-shell` and open a new terminal.

To also see [which functions and classes changed](code-changes.md), install the parsers with it:

```sh
uv tool install "changepulse-dev[code-intelligence]"
```

Everything else works without them.

## Install with pip

Use a virtual environment:

```sh
python3 -m venv ~/.venvs/changepulse
~/.venvs/changepulse/bin/pip install changepulse-dev
~/.venvs/changepulse/bin/changepulse --version
```

Then use the full path, or add `~/.venvs/changepulse/bin` to your `PATH`.

## Install from source

```sh
git clone https://github.com/vishwaraj14/changepluse.git
cd changepluse
uv build
uv tool install dist/changepulse_dev-*.whl
```

## Allow a repository and make a report

```sh
cd /path/to/your/project
changepulse init --author "Your Name"
changepulse daily
```

Use your name as it appears in your commits; `git log -1 --format=%an` shows it for the last one.
If the project has a long history, start later: `changepulse daily --from v1.0`, with any tag, branch
or commit.

## Where files are kept

Nothing is ever written into your repositories.

| Folder | Contents |
|---|---|
| `~/.config/changepulse` | `config.toml` (your settings) and `permissions.toml` (allowed repositories) |
| `~/.local/share/changepulse` | History, daily reports and release notes. Only your user can read it. |

If `XDG_CONFIG_HOME` or `XDG_DATA_HOME` is set, those folders are used instead.

## Update

```sh
uv tool upgrade changepulse-dev
```

From source, run `git pull` and then `uv tool install --reinstall .` in your copy of the repository.

## Remove

```sh
uv tool uninstall changepulse-dev
```

Your settings and reports stay. To remove them too, delete the two folders above.

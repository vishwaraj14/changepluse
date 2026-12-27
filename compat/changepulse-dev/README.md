# Compatibility package for ChangePlus

This package is only for people who installed version 0.1.0. It installs
[ChangePlus](https://github.com/vishwaraj14/changepluse) and keeps the command `changepulse` working, so that
scripts and AI assistants that start it need no change. New users install `changeplus-dev`.

## Switch to the current package

```sh
uv tool uninstall changepulse-dev
uv tool install changeplus-dev
changeplus summary
```

In your AI assistant's settings, write `changeplus` where they say `changepulse`.

## What is copied

The first command copies what version 0.1.0 kept, and tells you so:

| From | To |
|---|---|
| `~/.config/changepulse` | `~/.config/changeplus` |
| `~/.local/share/changepulse` | `~/.local/share/changeplus` |
| `changepulse.db` | `changeplus.db`, and an unchanged copy in `backups/` |

- **The old folders stay.** They are read once, and your files in them are not changed. SQLite may leave two small
  helper files (`-shm`, `-wal`) next to the old database. Delete the old folders yourself when you no longer
  need them.
- **It happens once.** If a new data folder exists, nothing is copied. If something goes wrong, nothing half-done
  is used, and the next command tries again. `changeplus migrate` shows what was done.
- **To start the copy again,** move both new folders away and run `changeplus migrate`.
- **To go back,** run `uv tool uninstall changeplus-dev` and `uv tool install changepulse-dev==0.1.0`. It continues
  where it was when you upgraded. What you did since then is not in it.
- **Do not use both versions.** Each has its own history after the copy, and they are not merged.

A `.changepulse.toml` file in a repository is still read if there is no `.changeplus.toml`.

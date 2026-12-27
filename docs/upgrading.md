# Upgrading from version 0.1.0

ChangePlus 0.2.0 is a new package on PyPI, `changeplus-dev`. Version 0.1.0 was published as `changepulse-dev`, which
gets no new versions, so `uv tool upgrade` does not bring you here. Switch once:

```sh
uv tool uninstall changepulse-dev
uv tool install "changeplus-dev[code-intelligence]"
changeplus summary
```

The last command copies your settings, permissions, history and reports.

## Change the command

The command is `changeplus`. Write it wherever you start `changepulse`: in scripts, scheduled jobs and the settings of
your AI assistants. Commands and options are the same. For AI assistants, see [MCP tools](mcp.md).

## What is copied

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

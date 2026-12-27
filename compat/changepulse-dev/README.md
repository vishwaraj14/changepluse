# ChangePulse is now ChangePlus

The product has a new name. Nothing else about it changed. Install the package with the new name:

```sh
uv tool uninstall changepulse-dev
uv tool install changeplus-dev
changeplus summary
```

The first `changeplus` command copies your settings, history and reports. The old folders stay as they
are.

This package, `changepulse-dev`, only keeps the old command working: `changepulse` starts `changeplus`.
It gets no new features of its own. The project is at
[github.com/vishwaraj14/changepluse](https://github.com/vishwaraj14/changepluse).

# Releasing

For maintainers. Two packages and one plugin have the same version: `changeplus-dev`, the compatibility package in
`compat/`, and the Claude Code plugin, which users install straight from the `main` branch.

## Once: allow GitHub to publish on PyPI

There is no token. PyPI trusts the workflow file `publish.yml` of this repository
([Trusted Publishing](https://docs.pypi.org/trusted-publishers/)).

1. On GitHub, under **Settings > Environments**, there must be an environment `pypi`. Add yourself as a required
   reviewer, so that nothing is published without a click.
2. On PyPI, sign in and open **Publishing**. For a project that does not exist yet, add a *pending publisher*:

   | Field | Value |
   |---|---|
   | PyPI project name | `changeplus-dev` |
   | Owner | `vishwaraj14` |
   | Repository name | `changepluse` |
   | Workflow name | `publish.yml` |
   | Environment name | `pypi` |

   For a project that exists, such as the compatibility package, use **Manage > Publishing** of that project, with the
   same values.

A pending publisher does not reserve the name. Publish soon after adding it.

## Each release

### 1. Set the version

Users of the plugin get an update only when its version changes. Change it for every release.

| File | Value |
|---|---|
| `pyproject.toml` | `version` |
| `pyproject.toml` of the package in `compat/` | `version`, and the version of `changeplus-dev` in both places |
| `plugins/claude-code/.claude-plugin/plugin.json` | `version` |
| `.claude-plugin/marketplace.json` | `version` of the plugin |
| `CHANGELOG.md` | The date instead of "not released" |
| `uv.lock` | Run `uv lock` |

A final version is written the same everywhere: `0.2.0`. Others are not: `0.2.0.dev0` and `0.2.0rc1` in Python are
`0.2.0-dev.0` and `0.2.0-rc.1` in the two JSON files. `tests/unit/test_versions.py` fails if a place is forgotten.

Use the next patch version for corrections, and the next minor version for new features or for changes that users
have to react to.

### 2. Check

```sh
uv run ruff check . && uv run mypy
CHANGEPLUS_TEST_GIT=/usr/bin/git uv run pytest
claude plugin validate . --strict
claude plugin validate plugins/claude-code --strict
rm -rf /tmp/release && uv build --out-dir /tmp/release
uv build "$(dirname compat/*/pyproject.toml)" --out-dir /tmp/release
uvx twine check --strict /tmp/release/*
```

### 3. Publish

The order matters: the compatibility package needs the main one, and the plugin needs it too.

1. Merge into `main` and wait until CI has passed. **From this moment the plugin can be installed**, so do the next
   step right away.
2. On GitHub: **Actions > Publish to PyPI > Run workflow**, branch `main`, package `changeplus-dev`. Approve it.
3. Check it from an empty folder: `uvx --refresh --from changeplus-dev changeplus --version`
4. Run the workflow again for the compatibility package.
5. Tag the commit: `git tag -a v0.2.0 -m "ChangePlus 0.2.0"` and `git push origin v0.2.0`. Create a GitHub release
   from the tag with the text of the changelog.
6. Install the plugin as a user does, with the [commands of its page](../plugins/claude-code/README.md#install).

### If something is wrong

A version on PyPI cannot be replaced. *Yank* it on PyPI, so that new installations avoid it, correct the problem and
release the next patch version. For a problem only in the plugin, a new version on `main` is enough, but keep all
versions the same.

## macOS

ChangePlus has never run there. **Actions > macOS > Run workflow** runs the tests on a Mac of GitHub. Until that has
passed and someone has used it on a real Mac, the documentation must say that macOS is not tested.

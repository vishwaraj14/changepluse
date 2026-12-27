"""One version everywhere: Claude Code gives users an update only when the plugin's changes."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

ROOT = Path(__file__).parents[2]


def test_the_forwarding_package_has_the_same_version() -> None:
    new = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    old = tomllib.loads((ROOT / "compat/changepulse-dev/pyproject.toml").read_text())["project"]
    assert (new["name"], old["name"]) == ("changeplus-dev", "changepulse-dev")
    assert old["version"] == new["version"]
    assert old["dependencies"] == [f"changeplus-dev>={new['version']}"]
    # uv refuses to install a tool whose command another tool already has.
    assert set(new["scripts"]) == {"changeplus"}
    assert set(old["scripts"]) == {"changepulse"}


def test_plugin_version_is_the_package_version() -> None:
    package = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    manifest = ROOT / "plugins/claude-code/.claude-plugin/plugin.json"
    # A development version is written 0.2.0.dev0 for Python and 0.2.0-dev.0 for plugins.
    assert json.loads(manifest.read_text())["version"] == package.replace(".dev", "-dev.")

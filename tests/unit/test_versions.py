"""One version everywhere: Claude Code gives users an update only when the plugin's changes."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]


def test_the_forwarding_package_has_the_same_version() -> None:
    new = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    old = tomllib.loads((ROOT / "compat/changepulse-dev/pyproject.toml").read_text())["project"]
    assert (new["name"], old["name"]) == ("changeplus-dev", "changepulse-dev")
    assert old["version"] == new["version"]
    assert old["classifiers"] == ["Private :: Do Not Upload"], "only changeplus-dev is published"
    assert old["dependencies"] == [f"changeplus-dev>={new['version']}"]
    extra = old["optional-dependencies"]["code-intelligence"]
    assert extra == [f"changeplus-dev[code-intelligence]>={new['version']}"]
    # uv refuses to install a tool whose command another tool already has.
    assert set(new["scripts"]) == {"changeplus"}
    assert set(old["scripts"]) == {"changepulse"}


def _plugin_version(package: str) -> str:
    """0.2.0.dev0 and 0.2.0rc1 for Python are 0.2.0-dev.0 and 0.2.0-rc.1 for plugins."""
    match = re.fullmatch(r"(\d+\.\d+\.\d+)(?:\.?(dev|a|b|rc)(\d+))?", package)
    assert match, f"no plugin version for {package}"
    release, kind, number = match.groups()
    return f"{release}-{kind}.{number}" if kind else release


@pytest.mark.parametrize(
    ("package", "plugin"),
    [("0.2.0", "0.2.0"), ("0.2.0.dev0", "0.2.0-dev.0"), ("1.10.3rc2", "1.10.3-rc.2")],
)
def test_how_versions_are_written(package: str, plugin: str) -> None:
    assert _plugin_version(package) == plugin


def test_the_plugin_and_the_marketplace_have_the_package_version() -> None:
    package = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    plugin = json.loads((ROOT / "plugins/claude-code/.claude-plugin/plugin.json").read_text())
    market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())
    assert plugin["version"] == _plugin_version(package)
    assert [p["version"] for p in market["plugins"]] == [_plugin_version(package)]


def test_the_lock_file_has_the_package_version() -> None:
    package = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    locked = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    assert [p["version"] for p in locked if p["name"] == package["name"]] == [package["version"]]

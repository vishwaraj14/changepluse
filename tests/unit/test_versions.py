"""One version everywhere: Claude Code gives users an update only when the plugin's changes."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

ROOT = Path(__file__).parents[2]


def test_plugin_version_is_the_package_version() -> None:
    package = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    manifest = ROOT / "plugins/claude-code/.claude-plugin/plugin.json"
    # A development version is written 0.2.0.dev0 for Python and 0.2.0-dev.0 for plugins.
    assert json.loads(manifest.read_text())["version"] == package.replace(".dev", "-dev.")

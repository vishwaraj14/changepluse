"""Finding a repository, and granting or withdrawing access to it."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from changepulse.collectors.git import open_repository
from changepulse.config.paths import Paths
from changepulse.config.permissions import (
    set_code_access,
    set_history_access,
    write_private,
)
from changepulse.config.settings import Settings
from changepulse.reports.persist import repository_lock
from changepulse.storage import open_store
from changepulse.storage.files import ensure_private_dir

_CONFIG = """\
# ChangePulse settings. Every line is optional; these are the defaults.

# storage = "sqlite"            # "none" keeps no history (no `daily` checkpoints or search)

[report]
{author}
# timezone = "Asia/Kolkata"     # default: this computer's timezone
# activity_date = "author"      # or "committer"
"""
_NO_AUTHOR = '# author = "Your Name"         # used by standup and by --author me'


def find_repository(start: Path) -> Path:
    """The repository that contains ``start``, like git does it. Only looks for ``.git``."""
    here = Path(os.path.abspath(start))  # noqa: PTH100 - Path.absolute() keeps ".."
    for folder in (here, *here.parents):
        if os.path.lexists(folder / ".git"):
            return folder
    return here


@dataclass(frozen=True, slots=True)
class AccessChange:
    root: Path
    changed: bool


def change_access(
    repository: Path, *, allowed: bool, paths: Paths, settings: Settings, now: datetime,
    git: Path | None = None, code: bool = False,
) -> AccessChange:  # fmt: skip
    """Record the user's decision for one repository. Reads none of its history.

    With ``code``, the decision is about source code only; history access stays as it is.

    Access is given only to a repository that passes validation, but can always be withdrawn.
    """
    root = (
        open_repository(repository, paths=paths, git=git).layout.root
        if allowed else Path(os.path.realpath(repository))
    )  # fmt: skip
    with repository_lock(paths, "permissions"):
        ensure_private_dir(paths.config_dir, may_tighten=paths.default_location)
        record = set_code_access if code else set_history_access
        changed = record(paths.permissions_file, root, allowed=allowed)
    if changed:
        store = open_store(settings.storage, paths)
        try:
            action = f"{'grant' if allowed else 'revoke'}_{'code' if code else 'history'}"
            store.record_audit(now, "user", action, str(root), {})
        finally:
            store.close()
    return AccessChange(root, changed)


def create_config(paths: Paths, author: str | None) -> bool:
    """Write a commented config file, unless there is one. Returns whether it was written."""
    ensure_private_dir(paths.config_dir, may_tighten=paths.default_location)
    if os.path.lexists(paths.config_file):
        return False
    line = _NO_AUTHOR if author is None else f"author = {_toml_string(author)}"
    write_private(paths.config_file, _CONFIG.format(author=line))
    return True


def _toml_string(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'

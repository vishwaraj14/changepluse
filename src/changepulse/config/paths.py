"""Where ChangePulse keeps its own files.

Nothing is ever written into an analyzed repository. On Linux the defaults are
``~/.config/changepulse/`` and ``~/.local/share/changepulse/``; other systems use
their platform's usual folders through ``platformdirs``.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import platformdirs

APP_NAME = "changepulse"


@dataclass(frozen=True, slots=True)
class Paths:
    """ChangePulse's config and data folders. Construct with :meth:`default` or explicitly in tests.

    ``default_location`` is true only for the folders ChangePulse chose itself
    (:meth:`default`). Only then may ChangePulse tighten an existing data folder that
    is open to other users; a folder chosen any other way is refused instead.
    """

    config_dir: Path
    data_dir: Path
    default_location: bool = False

    @classmethod
    def default(cls) -> Paths:
        return cls(
            config_dir=Path(platformdirs.user_config_dir(APP_NAME, appauthor=False)),
            data_dir=Path(platformdirs.user_data_dir(APP_NAME, appauthor=False)),
            default_location=True,
        )

    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.toml"

    @property
    def permissions_file(self) -> Path:
        return self.config_dir / "permissions.toml"

    @property
    def database_file(self) -> Path:
        return self.data_dir / "changepulse.db"

    @property
    def reports_dir(self) -> Path:
        return self.data_dir / "reports"

    @property
    def releases_dir(self) -> Path:
        return self.data_dir / "releases"

    @property
    def locks_dir(self) -> Path:
        return self.data_dir / "locks"

    @property
    def git_home_dir(self) -> Path:
        """A folder that stays empty: git's HOME, PATH, hooks and working folder."""
        return self.data_dir / "git-home"

    @property
    def audit_log(self) -> Path:
        """Append-only audit log used in no-history mode."""
        return self.data_dir / "audit.jsonl"


def repo_key(canonical_root: str) -> str:
    """A stable 12-hex identifier for a repository, from its canonical root path.

    Used for lock files and report folders, so it works with and without SQLite.
    """
    return hashlib.sha256(canonical_root.encode("utf-8", errors="surrogateescape")).hexdigest()[:12]


_SLUG_UNSAFE = re.compile(r"[^a-z0-9]+")


def repo_slug(display_name: str) -> str:
    """A short, filesystem-safe name for report folders: lowercase ASCII, digits and '-'."""
    ascii_bytes = unicodedata.normalize("NFKD", display_name).encode("ascii", "ignore")
    slug = _SLUG_UNSAFE.sub("-", ascii_bytes.decode("ascii").lower()).strip("-")[:40].strip("-")
    return slug or "repo"


def repo_reports_dir(paths: Paths, display_name: str, canonical_root: str) -> Path:
    """``<reports>/<repo-slug>-<repo-key>/``."""
    return paths.reports_dir / _repo_folder(display_name, canonical_root)


def repo_releases_dir(paths: Paths, display_name: str, canonical_root: str) -> Path:
    return paths.releases_dir / _repo_folder(display_name, canonical_root)


def _repo_folder(display_name: str, canonical_root: str) -> str:
    return f"{repo_slug(display_name)}-{repo_key(canonical_root)}"

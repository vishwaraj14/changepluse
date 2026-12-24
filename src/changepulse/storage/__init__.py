"""History storage: an optional local SQLite file, or nothing."""

from __future__ import annotations

from changepulse.config.paths import Paths
from changepulse.config.settings import StorageMode
from changepulse.storage.db import (
    CommitQuery,
    CompleteStats,
    FoundCommit,
    NullStore,
    RunResult,
    SQLiteStore,
    Store,
)


def open_store(storage: StorageMode, paths: Paths, *, no_history: bool = False) -> Store:
    """Open the configured store. ``--no-history`` always wins over config."""
    if no_history or storage is StorageMode.NONE:
        return NullStore(paths.audit_log, may_tighten_dir=paths.default_location)
    return SQLiteStore.open(paths.database_file, may_tighten_dir=paths.default_location)


__all__ = [
    "CommitQuery",
    "CompleteStats",
    "FoundCommit",
    "NullStore",
    "RunResult",
    "SQLiteStore",
    "Store",
    "open_store",
]

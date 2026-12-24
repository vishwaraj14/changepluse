"""Upgrading a version 1 database keeps its data and marks nothing as incomplete."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from changepulse.storage.db import SQLiteStore, load_migrations, migrate


def test_upgrade_from_version_one(tmp_path: Path) -> None:
    folder = tmp_path / "data"
    folder.mkdir(mode=0o700)
    path = folder / "changepulse.db"
    conn = sqlite3.connect(path, isolation_level=None)
    migrate(conn, load_migrations()[:1])
    conn.execute("INSERT INTO repositories VALUES (1, '/work/a', 'a', 'sha1', 'x')")
    conn.execute(
        "INSERT INTO commits (repo_id, sha, parents, author_name, author_email, author_date,"
        " author_offset, committer_name, committer_email, committer_date, committer_offset,"
        " subject, body, message_lossy, first_seen_at)"
        " VALUES (1, ?, '[]', 'n', 'e', 'd', 0, 'n', 'e', 'd', 0, 's', 'b', 0, 'seen')",
        ("a" * 40,),
    )
    conn.close()
    path.chmod(0o600)
    store = SQLiteStore.open(path)
    try:
        rows = store._read("SELECT sha, first_seen_at, incomplete FROM commits")
        assert [tuple(r) for r in rows] == [("a" * 40, "seen", "[]")]
        assert store.run_warnings("none") == []
    finally:
        store.close()

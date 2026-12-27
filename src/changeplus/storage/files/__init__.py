"""Safe handling of ChangePlus's own files: the data folder, the history database and
the audit log. One interface; the implementation is chosen once, per platform.

Guarantees are verified on Linux only. The same POSIX implementation is loaded on
macOS but is not verified there; Windows gets a best-effort module with no
private-storage guarantee. See docs/architecture.md, "Storage: file safety".

Every refusal raises :class:`~changeplus.models.StorageError` with a hint. Nothing
is ever deleted, truncated or replaced to work around a problem.

The interface:

``ensure_private_dir(path, *, may_tighten)``
    Create the data folder private (0700) or check an existing one. A folder open to
    other users is tightened only if ``may_tighten`` (ChangePlus chose the location)
    and it is safe; otherwise it is refused.
``append_private(path, data)``
    Append bytes to the audit log, which must be a private regular file with one name.
``check_owned_file(path)``
    Check an existing database and its side files without creating or changing anything.
``prepare_database_file(path)``
    Before SQLite opens the database: create it private, or check the existing file
    and its side files. Returns the identity of the file that was checked.
``verify_opened_database(conn, path, identity)``
    Right after ``sqlite3.connect``: confirm SQLite opened that same file.
``secure_database_files(path, identity)``
    After SQLite has read the file: re-check it and its side files and make them 0600.
"""

from __future__ import annotations

import sys

from changeplus.storage.files._common import FileIdentity

if sys.platform == "win32":
    from changeplus.storage.files._windows import (
        append_private,
        check_owned_file,
        ensure_private_dir,
        prepare_database_file,
        secure_database_files,
        verify_opened_database,
    )
else:
    from changeplus.storage.files._posix import (
        append_private,
        check_owned_file,
        ensure_private_dir,
        prepare_database_file,
        secure_database_files,
        verify_opened_database,
    )

__all__ = [
    "FileIdentity",
    "append_private",
    "check_owned_file",
    "ensure_private_dir",
    "prepare_database_file",
    "secure_database_files",
    "verify_opened_database",
]

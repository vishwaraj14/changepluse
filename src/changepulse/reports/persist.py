"""Crash-safe report files, the per-repository lock, and recovery.

A report folder appears under its final name complete or not at all. The checkpoint moves
only afterwards, in the database, so an interrupted run is simply repeated.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from datetime import datetime
from pathlib import Path

from filelock import FileLock, Timeout

from changepulse.config.paths import Paths
from changepulse.models import PersistError, Run, RunInProgressError, RunKind, RunStatus
from changepulse.storage import Store
from changepulse.storage.files import ensure_private_dir

MANIFEST = "manifest.json"
LATEST = "latest.json"
_TEMPORARY = ".tmp"
_ORPHANED = "orphaned"
_READ = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
_NEW_FILE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)


def to_json(value: object) -> bytes:
    """The one JSON form ChangePulse writes: stable key order, UTF-8, a final newline."""
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


@contextmanager
def repository_lock(paths: Paths, key: str) -> Iterator[None]:
    """Allow one run per repository at a time. The system frees the lock if a run dies."""
    ensure_private_dir(paths.data_dir, may_tighten=paths.default_location)
    ensure_private_dir(paths.locks_dir, may_tighten=False)
    lock = FileLock(paths.locks_dir / f"{key}.lock", mode=0o600)
    try:
        lock.acquire(timeout=0)
    except Timeout as exc:
        raise RunInProgressError(
            "another ChangePulse run is working on this repository",
            hint="wait for it to finish, then try again",
        ) from exc
    try:
        yield
    finally:
        lock.release()


def _sync_folder(folder: Path) -> None:
    if sys.platform != "win32":
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _write_new(path: Path, data: bytes) -> None:
    with os.fdopen(os.open(path, _NEW_FILE, 0o600), "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def prepare_folder(paths: Paths, folder: Path) -> None:
    ensure_private_dir(paths.data_dir, may_tighten=paths.default_location)
    ensure_private_dir(folder.parent, may_tighten=False)
    ensure_private_dir(folder, may_tighten=False)


def write_report(folder: Path, run_id: str, files: Mapping[str, bytes]) -> Path:
    """Write a complete report folder and move it into place in one step."""
    final, temporary = folder / run_id, folder / f"{run_id}{_TEMPORARY}"
    if os.path.lexists(final):
        raise PersistError(f"the report folder for run {run_id} already exists")
    digests = {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())}
    try:
        temporary.mkdir(mode=0o700)
        for name, data in files.items():
            _write_new(temporary / name, data)
        _write_new(temporary / MANIFEST, to_json({"run_id": run_id, "sha256": digests}))
        for name, digest in digests.items():
            if hashlib.sha256((temporary / name).read_bytes()).hexdigest() != digest:
                raise PersistError(f"{name} was not written correctly")
        _sync_folder(temporary)
        temporary.rename(final)
        _sync_folder(folder)
    except OSError as exc:
        raise PersistError(f"cannot write the report: {exc.strerror}") from exc
    return final


def read_report_file(folder: Path, name: str) -> bytes:
    """Read one file of a finished report, refusing a file that changed since."""
    try:
        with os.fdopen(os.open(folder / MANIFEST, _READ), "rb") as handle:
            expected = json.loads(handle.read())["sha256"][name]
        with os.fdopen(os.open(folder / name, _READ), "rb") as handle:
            data = handle.read()
    except OSError as exc:
        raise PersistError(f"cannot read the stored report: {exc.strerror}") from exc
    except (ValueError, KeyError, TypeError) as exc:
        raise PersistError("the stored report's manifest is damaged") from exc
    if hashlib.sha256(data).hexdigest() != expected:
        raise PersistError("the stored report was changed after ChangePulse wrote it")
    return data


def write_latest(folder: Path, run_id: str) -> None:
    """Point ``latest.json`` at the newest report. Only a convenience for people and tools."""
    replace_file(folder / LATEST, to_json({"run_id": run_id}), sync=False)


def replace_file(path: Path, data: bytes, *, sync: bool = True) -> None:
    """Write a private file in one step: a crash leaves the old one or the new one."""
    temporary = path.with_name(f"{path.name}{_TEMPORARY}")
    try:
        temporary.unlink(missing_ok=True)
        _write_new(temporary, data)
        temporary.replace(path)
        if sync:
            _sync_folder(path.parent)
    except OSError as exc:
        raise PersistError(f"cannot update {path.name}: {exc.strerror}") from exc


def read_file(path: Path) -> bytes | None:
    """A file's content, or ``None`` if there is none. Links are not followed."""
    try:
        with os.fdopen(os.open(path, _READ), "rb") as handle:
            return handle.read()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise PersistError(f"cannot read {path.name}: {exc.strerror}") from exc


def discard_unfinished(folder: Path, name: str) -> None:
    """Remove what an interrupted :func:`write_report` left behind."""
    leftover = folder / f"{name}{_TEMPORARY}"
    try:
        if leftover.is_dir() and not leftover.is_symlink():
            shutil.rmtree(leftover)
        else:
            leftover.unlink(missing_ok=True)
    except OSError as exc:
        raise PersistError(f"cannot clean up {leftover.name}: {exc.strerror}") from exc


def recover(
    store: Store, repo_id: int, folder: Path, now: datetime, kind: RunKind = RunKind.DAILY
) -> None:
    """Tidy up after interrupted runs of one kind, whose reports are in ``folder``.

    Only call while holding the repository lock.
    """

    def runs(status: RunStatus) -> list[Run]:
        return [run for run in store.runs_with_status(repo_id, status) if run.kind is kind]

    try:
        for leftover in folder.glob(f"*{_TEMPORARY}"):
            if leftover.is_dir() and not leftover.is_symlink():
                shutil.rmtree(leftover)
            else:
                leftover.unlink()
        for run in runs(RunStatus.RUNNING):
            # The lock is free, so this run is dead. Its report was never recorded.
            if (folder / run.id).exists():
                ensure_private_dir(folder / _ORPHANED, may_tighten=False)
                (folder / run.id).rename(folder / _ORPHANED / run.id)
            store.fail_run(run.id, "the run was interrupted", now)
    except OSError as exc:
        raise PersistError(f"cannot clean up after an interrupted run: {exc.strerror}") from exc
    complete = runs(RunStatus.COMPLETE)
    for run in complete:
        if run.output_dir is not None and not Path(run.output_dir).is_dir():
            store.mark_files_missing(run.id)
    present = [run for run in complete if (folder / run.id).is_dir()]
    if present:
        with suppress(PersistError):  # a convenience; it must not stop a run
            write_latest(folder, present[-1].id)

"""Repository validation: is this a repository ChangePulse may read?

Everything here is decided before git runs inside the repository, and
:func:`verify_unchanged` repeats the cheap parts around every git call.

The aim is that access granted to one folder never reads another repository: objects may
not be borrowed, ``.git`` may not lead elsewhere, and config may not include other files.

Verified on Linux. The same code loads on macOS, where it has not been tested. On Windows
it refuses to run, because the ownership checks have no implementation there.
"""

from __future__ import annotations

import os
import re
import stat
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from changepulse.models import (
    NotARepositoryError,
    RepositoryChangedError,
    UnsafeRepositoryError,
    UnsupportedRepositoryError,
)
from changepulse.security.redact import safe_diagnostic

ConfigEntry = tuple[str, str | None]
"""One config key and its value; ``None`` for a key written without ``=``."""

ConfigReader = Callable[[Path], list[ConfigEntry]]
"""Reads one config file without following includes and without opening the repository."""

CONFIG_KEYS = (
    r"^(core\.(bare|worktree)|extensions\..*|include\..*|includeif\..*"
    r"|remote\..*\.(promisor|partialclonefilter)|[^.]+)$"
)
"""The only keys validation needs, so other values (such as URLs) are never read. The last
alternative finds a key outside any section, which git accepts but complains about."""

_MAX_LINK_FILE = 64 * 1024
_MAX_SHALLOW_FILE = 16 * 1024 * 1024
_SHA = re.compile(r"[0-9a-f]{40}")
_KNOWN_EXTENSIONS = {
    "noop", "noop-v1", "objectformat", "partialclone", "preciousobjects",
    "refstorage", "relativeworktrees", "worktreeconfig",
}  # fmt: skip
_NO_SYMLINKS = ("config", "config.worktree", "HEAD", "objects", "refs", "packed-refs",
                "shallow", "commondir", "gitdir")  # fmt: skip

Stamp = tuple[int, ...] | None


@dataclass(frozen=True, slots=True)
class RepositoryLayout:
    """A validated repository. ``git_dir`` differs from ``common_dir`` in a linked worktree."""

    root: Path
    git_dir: Path
    common_dir: Path
    partial_clone: bool
    shallow: bool
    has_grafts: bool
    stamps: tuple[tuple[Path, Stamp], ...]

    @property
    def objects_dir(self) -> Path:
        return self.common_dir / "objects"


def _unsafe(message: str, hint: str | None = None) -> UnsafeRepositoryError:
    return UnsafeRepositoryError(message, hint=hint)


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, ValueError) as exc:
        raise NotARepositoryError(f"cannot inspect {safe_diagnostic(path)}") from exc


def _stamp(path: Path) -> Stamp:
    """Which file this is. For a regular file, also whether its content may have changed."""
    info = _lstat(path)
    if info is None:
        return None
    identity = (info.st_dev, info.st_ino, info.st_uid, stat.S_IFMT(info.st_mode))
    if stat.S_ISREG(info.st_mode):
        return (*identity, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return identity


def _read_link_file(path: Path, limit: int = _MAX_LINK_FILE) -> bytes | None:
    """Read a small regular file, never following a link or blocking on a FIFO."""
    info = _lstat(path)
    if info is None:
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise _unsafe(f"{safe_diagnostic(path)} is not a regular file")
            data = handle.read(limit + 1)
    except OSError as exc:
        raise _unsafe(f"cannot safely read {safe_diagnostic(path)}") from exc
    if len(data) > limit:
        raise _unsafe(f"{safe_diagnostic(path)} is unexpectedly large")
    return data


def _path_in(data: bytes, base: Path) -> Path:
    """A path git stored in a file: one line, relative to ``base`` unless absolute."""
    text = data.rstrip(b"\r\n")
    if not text or b"\0" in text:
        raise _unsafe("the repository contains an invalid git folder link")
    return base / os.fsdecode(text)


def _resolve(path: Path) -> Path:
    return Path(os.path.realpath(path))


def _current_user() -> int:
    if sys.platform != "win32":
        return os.geteuid()
    else:  # this form lets type checkers check both platforms
        raise UnsupportedRepositoryError("repository checks are not implemented on Windows")


def _check_owner(paths: Iterable[Path]) -> None:
    uid = _current_user()
    for path in paths:
        info = _lstat(path)
        if info is not None and info.st_uid != uid:
            raise _unsafe(
                f"{safe_diagnostic(path)} is owned by another user",
                "ChangePulse reads only repositories you own; use a clone of your own",
            )


def _check_no_symlinks(git_dir: Path) -> None:
    for name in _NO_SYMLINKS:
        info = _lstat(git_dir / name)
        if info is not None and stat.S_ISLNK(info.st_mode):
            raise _unsafe(f"{safe_diagnostic(git_dir / name)} is a symbolic link")


def _borrowed(detail: str) -> UnsafeRepositoryError:
    return _unsafe(
        f"the repository borrows objects from another location ({detail})",
        "make it self-contained, for example with a normal clone (without --shared or "
        "--reference)",
    )


def _check_alternates(objects: Path) -> None:
    for folder in (objects, objects / "info", objects / "pack"):
        info = _lstat(folder)
        if info is not None and stat.S_ISLNK(info.st_mode):
            raise _borrowed(f"{folder.name} is a symbolic link")
    for name in ("alternates", "http-alternates"):
        for line in (_read_link_file(objects / "info" / name) or b"").splitlines():
            if line.strip() and not line.startswith(b"#"):
                raise _borrowed(f"objects/info/{name}")


def _check_object_links(objects: Path) -> None:
    """Refuse a symlink anywhere in the object store (two levels: folders, then files)."""
    pending = [objects]
    while pending:
        folder = pending.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if entry.is_symlink():
                        raise _borrowed(f"a symbolic link in {folder.name}")
                    if entry.is_dir(follow_symlinks=False):
                        pending.append(Path(entry.path))
        except FileNotFoundError:
            continue  # git may tidy its object store at any time
        except OSError as exc:
            raise _unsafe(f"cannot inspect {safe_diagnostic(folder)}") from exc


def _is_true(value: str | None) -> bool:
    """git's boolean rules, reading anything unclear as true (the stricter answer here)."""
    return value is None or value.strip().lower() not in {"", "false", "no", "off", "0"}


def _last(entries: list[ConfigEntry], key: str) -> ConfigEntry | None:
    return next((entry for entry in reversed(entries) if entry[0] == key), None)


def _check_config(entries: list[ConfigEntry]) -> None:
    for key, value in entries:
        section, dot, name = key.partition(".")
        if not dot:
            raise _unsafe("the repository's git config is malformed (a key outside any section)")
        if section in {"include", "includeif"}:
            raise _unsafe(
                "the repository's git config includes another file (include.path or includeIf)",
                "ChangePulse does not read repositories whose own config pulls in other files",
            )
        if section != "extensions":
            continue
        text = (value or "").lower()
        if name == "objectformat" and text != "sha1":
            raise UnsupportedRepositoryError("SHA-256 repositories are not supported yet")
        if name not in _KNOWN_EXTENSIONS or (
            name == "refstorage" and text not in {"files", "reftable"}
        ):
            raise UnsupportedRepositoryError(
                f"the repository uses an unknown git extension: {safe_diagnostic(name)}"
            )


def _locate_git_dir(root: Path) -> tuple[Path, bool]:
    """The git folder for ``root``, and whether ``.git`` is a file pointing to it."""
    dot_git = root / ".git"
    info = _lstat(dot_git)
    if info is None:
        raise NotARepositoryError(
            f"{safe_diagnostic(root)} is not the top folder of a git work tree",
            hint="give the folder that contains .git; bare repositories are not supported",
        )
    if stat.S_ISLNK(info.st_mode):
        raise _unsafe(f"{safe_diagnostic(dot_git)} is a symbolic link")
    if stat.S_ISDIR(info.st_mode):
        return dot_git, False
    data = _read_link_file(dot_git) or b""
    prefix = b"gitdir: "
    if not data.startswith(prefix):
        raise NotARepositoryError(f"{safe_diagnostic(dot_git)} is not a git folder or link")
    return _resolve(_path_in(data[len(prefix) :], root)), True


def _locate_common_dir(root: Path, git_dir: Path, *, is_link: bool) -> Path:
    """The shared git folder: different from ``git_dir`` only for a genuine linked worktree."""
    data = _read_link_file(git_dir / "commondir")
    if data is None:
        return git_dir
    common = _resolve(_path_in(data, git_dir))
    back = _read_link_file(git_dir / "gitdir")
    genuine = is_link and back is not None and git_dir.parent == common / "worktrees"
    if genuine and back is not None:
        target = _path_in(back, git_dir)
        genuine = target.name == ".git" and _resolve(target.parent) == root
    if not genuine:
        raise _borrowed("a commondir file that does not belong to a linked worktree")
    return common


def inspect_repository(path: str | Path, read_config: ConfigReader) -> RepositoryLayout:
    """Validate the repository at ``path`` and describe it. Never runs git inside it."""
    _current_user()  # refuses unsupported platforms before anything is read
    try:
        root = Path(path).resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise NotARepositoryError(f"cannot open {safe_diagnostic(path)}") from exc
    if not root.is_dir():
        raise NotARepositoryError(f"{safe_diagnostic(root)} is not a folder")

    _check_owner([root, root / ".git"])
    git_dir, is_link = _locate_git_dir(root)
    common_dir = _locate_common_dir(root, git_dir, is_link=is_link)
    linked_worktree = common_dir != git_dir
    objects = common_dir / "objects"
    configs = [common_dir / "config", git_dir / "config.worktree"]
    watched = [root, root / ".git", git_dir, common_dir, objects, *configs,
               git_dir / "commondir", common_dir / "commondir", common_dir / "shallow",
               objects / "info" / "alternates", objects / "info" / "http-alternates"]  # fmt: skip
    stamps = tuple((item, _stamp(item)) for item in dict.fromkeys(watched))

    _check_owner([git_dir, common_dir, objects, *configs])
    for folder in {git_dir, common_dir}:
        _check_no_symlinks(folder)
    if linked_worktree and _lstat(common_dir / "commondir") is not None:
        raise _borrowed("a chained commondir file")
    for needed in (git_dir / "HEAD", objects, common_dir / "refs"):
        if _lstat(needed) is None:
            raise NotARepositoryError(f"{safe_diagnostic(git_dir)} is not a complete git folder")
    _check_alternates(objects)
    _check_object_links(objects)

    shared, own = ([*read_config(c)] if _lstat(c) is not None else [] for c in configs)
    _check_config([*shared, *own])
    # git ignores the shared core.bare and core.worktree inside a linked worktree.
    effective = own if linked_worktree else [*shared, *own]
    bare = _last(effective, "core.bare")
    if bare is not None and _is_true(bare[1]):
        raise NotARepositoryError("bare repositories are not supported")
    worktree = _last(effective, "core.worktree")
    if worktree is not None:
        if not worktree[1] or _resolve(git_dir / worktree[1]) != root:
            raise _unsafe("the repository's core.worktree names a different folder")
    elif is_link and not linked_worktree:
        raise _unsafe(
            f"{safe_diagnostic(root / '.git')} points to a git folder that does not point back",
            "ChangePulse accepts linked worktrees and submodules, but not other redirected "
            ".git files",
        )

    entries = [*shared, *own]
    shallow = _lstat(common_dir / "shallow")
    layout = RepositoryLayout(
        root=root,
        git_dir=git_dir,
        common_dir=common_dir,
        partial_clone=any(
            key == "extensions.partialclone"
            or key.endswith(".partialclonefilter")
            or (key.endswith(".promisor") and _is_true(value))
            for key, value in entries
        ),
        shallow=shallow is not None and shallow.st_size > 0,
        has_grafts=_lstat(common_dir / "info" / "grafts") is not None,
        stamps=stamps,
    )
    verify_unchanged(layout)
    return layout


def shallow_boundaries(layout: RepositoryLayout) -> frozenset[str]:
    """The commits where a shallow clone's history was cut off."""
    data = _read_link_file(layout.common_dir / "shallow", _MAX_SHALLOW_FILE) or b""
    shas = data.decode("ascii", "replace").split()
    if not all(_SHA.fullmatch(sha) for sha in shas):
        raise _unsafe("the repository's shallow file is malformed")
    return frozenset(shas)


def verify_unchanged(layout: RepositoryLayout) -> None:
    """Confirm the repository is still the one that was validated."""
    if any(_stamp(path) != stamp for path, stamp in layout.stamps):
        raise RepositoryChangedError(
            "the repository's structure or git config changed while it was being read",
            hint="run the command again",
        )
    _check_alternates(layout.objects_dir)

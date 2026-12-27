"""The safe Git runner: the only place ChangePulse starts git.

The analyzed repository is hostile input. git can run programs, reach the network or write
files because of a repository's config, attributes and hooks, or because of an option or an
inherited variable. So:

* only listed read-only subcommands run, each with a fixed list of options;
* nothing is inherited from the environment, and user and system git config is not read;
* overrides on every call take precedence over the repository's config;
* the repository is validated first, and checked again around every call;
* git's error text is matched against known failures and then discarded, because it can
  hold content of files the repository names.

This blocks specific, tested routes. It is not an operating-system sandbox.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO

from changepulse.analysis.languages import CODE_PATHS
from changepulse.config.paths import Paths
from changepulse.config.permissions import code_access_granted, history_access_granted
from changepulse.models import (
    CodeAccessRequiredError,
    GitCommandRefusedError,
    GitError,
    GitOutputLimitError,
    GitTimeoutError,
    GitUnavailableError,
    MissingObjectError,
    SetupRequiredError,
    StorageError,
    UnknownRefError,
    UnsafeRepositoryError,
)
from changepulse.security.paths import (
    CONFIG_KEYS,
    ConfigEntry,
    RepositoryLayout,
    inspect_repository,
    verify_unchanged,
)
from changepulse.security.redact import safe_diagnostic
from changepulse.storage.files import ensure_private_dir

MINIMUM_GIT = (2, 30)

LOG_FORMAT = "%H%x00%P%x00%an%x00%ae%x00%aI%x00%cn%x00%ce%x00%cI%x00%e%x00%s%x00%B"
"""The 11 fields read for every commit."""

REF_FORMAT = "%(objectname)%00%(objecttype)%00%(*objectname)%00%(refname)"
"""One ref per line: object, its type, what an annotated tag points to, and the name."""

_PROTOCOLS = ("file", "git", "ssh", "http", "https", "ext")
_STDERR_KEPT = 64 * 1024
_CHUNK = 64 * 1024


@dataclass(frozen=True, slots=True)
class GitLimits:
    check_seconds: float = 10
    history_seconds: float = 120
    output_bytes: int = 64 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class GitProgram:
    path: Path
    version: tuple[int, int]


@dataclass(frozen=True, slots=True)
class GitResult:
    stdout: bytes
    exit_code: int
    reported_problem: bool
    """git exited normally but wrote to stderr: treat the output as possibly incomplete."""


# ---------------------------------------------------------------------------
# Which commands may run
# ---------------------------------------------------------------------------

_SHA = r"[0-9a-f]{40}"
_SHA_LINE = re.compile(_SHA)


@dataclass(frozen=True, slots=True)
class _Command:
    """One allowed form of a subcommand. ``required`` options must all be present."""

    required: frozenset[str] = frozenset()
    optional: frozenset[str] = frozenset()
    numeric: frozenset[str] = frozenset()  # options written as --name=<digits>
    operand: str | None = None
    operands: tuple[int, int] = (0, 0)
    reads_shas: bool = False
    exit_codes: frozenset[int] = frozenset({0})
    history: bool = True
    code: bool = False  # returns source code, which needs its own permission
    tail: tuple[str, ...] = ()  # must end the arguments, exactly as written here

    def accepts(self, args: Sequence[str], *, has_shas: bool) -> bool:
        if has_shas != self.reads_shas:
            return False
        if self.tail:
            if tuple(args[-len(self.tail) :]) != self.tail:
                return False
            args = args[: -len(self.tail)]
        count = next((i for i, a in enumerate(args) if not a.startswith("-")), len(args))
        options, operands = args[:count], args[count:]
        plain = {o for o in options if not self._is_numeric(o)}
        low, high = self.operands
        return (
            self.required <= plain <= self.required | self.optional
            and low <= len(operands) <= high
            and all(self.operand and re.fullmatch(self.operand, o) for o in operands)
        )

    def _is_numeric(self, option: str) -> bool:
        name, _, value = option.partition("=")
        return name in self.numeric and re.fullmatch(r"[0-9]{1,9}", value) is not None


_NUMSTAT = frozenset({"-z", "-r", "-M", "--numstat", "--no-ext-diff", "--no-textconv"})
_RAW_ONLY = frozenset({"-z", "-r", "--raw", "--no-ext-diff", "--no-textconv"})
_DIFF_EXTRA = frozenset({"--root", "--always", "--no-color", "--submodule=short"})
_WITH_RAW = _DIFF_EXTRA | {"--raw"}
# Only source files with a known ending are named, so git never shows any other file's content.
# --text: an attribute in the repository cannot hide a source file by calling it binary.
_PATCH = frozenset({"-r", "-M", "--root", "--always", "--raw", "-p", "--unified=0",
                    "--inter-hunk-context=0", "--diff-algorithm=myers", "--full-index", "--text",
                    "--no-color", "--no-ext-diff", "--no-textconv"})  # fmt: skip
_CODE_ONLY = ("--", *CODE_PATHS)
_YES_NO = frozenset({0, 1})

_COMMANDS: dict[str, tuple[_Command, ...]] = {
    "rev-parse": (
        _Command(required=frozenset({"--show-toplevel"}), history=False),
        _Command(required=frozenset({"--absolute-git-dir"}), history=False),
    ),  # resolving a ref has its own method, resolve_ref
    "rev-list": (
        _Command(
            optional=frozenset({"--topo-order", "--reverse", "--count"}),
            numeric=frozenset({"--max-count"}),
            operand=rf"\^?{_SHA}|{_SHA}\.\.{_SHA}",
            operands=(1, 1000),
        ),
    ),
    "log": (
        _Command(
            required=frozenset({"--no-walk=unsorted", "--stdin", "-z", "--no-mailmap",
                                "--no-color", f"--format={LOG_FORMAT}"}),
            reads_shas=True,
        ),
    ),
    "diff-tree": (
        _Command(required=_NUMSTAT | {"--stdin"}, optional=_WITH_RAW, reads_shas=True),
        _Command(required=_NUMSTAT, optional=_WITH_RAW, operand=_SHA, operands=(2, 2)),
        # Without line counts and renames, only folder listings are read, never file content.
        _Command(required=_RAW_ONLY | {"--stdin"}, optional=_DIFF_EXTRA, reads_shas=True),
        _Command(required=_RAW_ONLY, optional=_DIFF_EXTRA, operand=_SHA, operands=(2, 2)),
        _Command(required=_PATCH | {"--stdin"}, reads_shas=True, code=True, tail=_CODE_ONLY),
        _Command(required=_PATCH, operand=_SHA, operands=(2, 2), code=True, tail=_CODE_ONLY),
    ),
    "cat-file": (
        _Command(required=frozenset({"--batch"}), reads_shas=True, code=True),
        _Command(required=frozenset({"--batch-check"}), reads_shas=True),
        _Command(required=frozenset({"-t"}), operand=_SHA, operands=(1, 1)),
        # `cat-file commit <sha>`: git refuses anything that is not a commit, such as a file.
        _Command(operand=rf"commit|{_SHA}", operands=(2, 2)),
    ),
    "ls-tree": (  # names of files, never their content
        _Command(required=frozenset({"-r", "-z", "--full-tree"}), operand=_SHA, operands=(1, 1)),
    ),
    "symbolic-ref": (
        _Command(required=frozenset({"-q"}), operand="HEAD", operands=(1, 1), exit_codes=_YES_NO),
    ),
    "merge-base": (
        _Command(operand=_SHA, operands=(2, 2), exit_codes=_YES_NO),
        _Command(required=frozenset({"--is-ancestor"}), operand=_SHA, operands=(2, 2),
                 exit_codes=_YES_NO),
    ),
    "for-each-ref": (
        _Command(required=frozenset({f"--format={REF_FORMAT}"}), operand="refs/(heads|tags)",
                 operands=(1, 2)),
    ),
}  # fmt: skip


def _find_command(subcommand: str, args: Sequence[str], shas: Sequence[str] | None) -> _Command:
    for command in _COMMANDS.get(subcommand, ()):
        if command.accepts(args, has_shas=shas is not None):
            break
    else:
        raise GitCommandRefusedError(
            f"git {safe_diagnostic(subcommand)} with these options is not in ChangePulse's "
            "read-only list"
        )
    # From git 2.42, --stdin also accepts options, so only full SHAs may pass.
    if shas is not None and (
        len(set(shas)) != len(shas) or not all(_SHA_LINE.fullmatch(s) for s in shas)
    ):
        raise GitCommandRefusedError("git input must be full commit SHAs, each given once")
    return command


# ---------------------------------------------------------------------------
# Environment and overrides
# ---------------------------------------------------------------------------


def _environment(empty: Path, root: Path | None) -> dict[str, str]:
    """The whole environment git gets. Nothing is inherited."""
    nothing = str(empty / "does-not-exist")
    env = {
        "HOME": str(empty),
        "XDG_CONFIG_HOME": str(empty),
        "PATH": str(empty),  # ssh, gpg and pagers cannot be found by name
        # git cannot start another git either. Without this, git 2.30 answers a missing
        # object with a `git fetch` that edits the repository's config before it is refused.
        "GIT_EXEC_PATH": str(empty),
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": nothing,  # git 2.32+; the empty HOME covers older versions
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_GRAFT_FILE": nothing,
        # Without an index git cannot take a file from the work tree instead of history.
        "GIT_INDEX_FILE": nothing,
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_PAGER": "cat",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_ALLOW_PROTOCOL": "",  # an empty list: no transport at all
    }
    if root is not None:
        env["GIT_CEILING_DIRECTORIES"] = str(root.parent)
    return env


def _overrides(empty: Path) -> list[str]:
    settings = [
        "core.fsmonitor=",  # empty is off everywhere; old versions run "false" as a program
        f"core.hooksPath={empty}",
        "core.pager=cat",
        "core.commitGraph=false",  # a forged commit-graph can hide commits
        "core.bigFileThreshold=512m",  # both of these can turn text files into binary ones
        "core.attributesFile=",
        "core.quotePath=false",
        "diff.submodule=short",
        "diff.renameLimit=1000",  # the same on every version, whatever the repository says
        "log.showSignature=false",
        "mailmap.file=",
        "mailmap.blob=",
        "i18n.logOutputEncoding=UTF-8",
        "protocol.allow=never",
        *(f"protocol.{name}.allow=never" for name in _PROTOCOLS),
    ]
    return ["--no-pager", *(part for s in settings for part in ("-c", s))]


# ---------------------------------------------------------------------------
# Running a process
# ---------------------------------------------------------------------------


class _Reader(threading.Thread):
    """Drains one pipe, keeping at most ``limit`` bytes."""

    def __init__(self, pipe: IO[bytes], limit: int, overflow: threading.Event | None) -> None:
        super().__init__(daemon=True)
        self._pipe, self._limit, self._overflow = pipe, limit, overflow
        self.data = bytearray()

    def run(self) -> None:
        try:
            while chunk := os.read(self._pipe.fileno(), _CHUNK):
                if len(self.data) + len(chunk) > self._limit:
                    if self._overflow is not None:
                        self._overflow.set()
                        return
                    chunk = chunk[: self._limit - len(self.data)]
                self.data += chunk
        except (OSError, ValueError):
            return  # the pipe was closed after git was stopped


def _write_input(pipe: IO[bytes], data: bytes) -> None:
    try:
        with pipe:
            pipe.write(data)
    except (OSError, ValueError):
        return  # git stopped reading; its exit code says why


def _kill(process: subprocess.Popen[bytes]) -> None:
    """Stop git and anything it started. Only called before git has been reaped."""
    try:
        if sys.platform == "win32":
            process.kill()
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        process.kill()
    process.wait()


def _execute(
    argv: Sequence[str], env: dict[str, str], *, cwd: Path, stdin: bytes, what: str,
    seconds: float, output_bytes: int,
) -> tuple[int, bytes, bytes]:  # fmt: skip
    """Run one process to completion or raise. Partial output is never returned."""
    try:
        process = subprocess.Popen(  # noqa: S603 - fixed argument list, no shell
            list(argv), env=env, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, start_new_session=True,
        )  # fmt: skip
    except (OSError, ValueError) as exc:
        raise GitUnavailableError(f"cannot start git ({type(exc).__name__})") from exc
    assert process.stdin and process.stdout and process.stderr  # noqa: S101 - all are PIPE
    overflow = threading.Event()
    out = _Reader(process.stdout, output_bytes, overflow)
    err = _Reader(process.stderr, _STDERR_KEPT, None)
    writer = threading.Thread(target=_write_input, args=(process.stdin, stdin), daemon=True)
    deadline = time.monotonic() + seconds
    try:
        for thread in (out, err, writer):
            thread.start()
        # The pipes close when git and everything it started are done with them.
        out.join(max(0, deadline - time.monotonic()))
        if overflow.is_set():
            raise GitOutputLimitError(f"{what} printed more than {output_bytes} bytes")
        err.join(max(0, deadline - time.monotonic()))
        if out.is_alive() or err.is_alive():
            raise GitTimeoutError(f"{what} did not finish within {seconds:g} seconds")
        try:
            code = process.wait(max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as exc:
            raise GitTimeoutError(f"{what} did not finish within {seconds:g} seconds") from exc
    finally:
        if process.returncode is None:
            _kill(process)
        for thread in (out, err, writer):
            thread.join(1)
        for pipe, thread in ((process.stdout, out), (process.stderr, err)):
            if not thread.is_alive():
                pipe.close()
    return code, bytes(out.data), bytes(err.data)


_MISSING = re.compile(
    rb"missing (?:object|blob|tree|commit)|bad object|unable to read (?:tree|[0-9a-f]{40})"
    rb"|could not fetch|lazy fetching disabled|promisor[- ]remote|transport '[^']*' not allowed"
    rb"|failed to (?:traverse|read object)|[Cc]ould not read|object file .* is empty"
)
_OWNERSHIP = re.compile(rb"dubious ownership|unsafe repository")


def _failure(what: str, code: int, stderr: bytes) -> GitError:
    """Turn a failed command into an error, using git's text only to choose which one."""
    if _OWNERSHIP.search(stderr):
        return UnsafeRepositoryError(
            "git refused the repository because another user owns part of it",
            hint="ChangePulse reads only repositories you own; use a clone of your own",
        )
    if _MISSING.search(stderr):
        return MissingObjectError(
            f"{what} needs an object that is not in the local repository",
            hint="ChangePulse never downloads objects; run git fsck to check the repository",
        )
    if code < 0:
        return GitError(f"{what} was stopped by signal {-code}")
    return GitError(f"{what} failed (exit code {code})", hint="run git fsck in the repository")


# ---------------------------------------------------------------------------
# The git program and the empty folder
# ---------------------------------------------------------------------------


def _prepare_empty_folder(paths: Paths) -> Path:
    ensure_private_dir(paths.data_dir, may_tighten=paths.default_location)
    ensure_private_dir(paths.git_home_dir, may_tighten=False)
    empty = Path(os.path.realpath(paths.git_home_dir))
    _require_empty(empty)
    return empty


def _require_empty(folder: Path) -> None:
    try:
        with os.scandir(folder) as entries:
            occupied = next(entries, None) is not None
    except OSError as exc:
        raise StorageError(f"cannot inspect {safe_diagnostic(folder)}") from exc
    if occupied:
        raise StorageError(
            f"{safe_diagnostic(folder)} must stay empty, but it contains files",
            hint="git would read them as its configuration; move them elsewhere",
        )


def _locate_git(explicit: Path | None) -> Path:
    if explicit is not None:
        if not explicit.is_absolute():
            raise GitUnavailableError("the git program must be given as an absolute path")
        found: str | None = str(explicit)
    else:
        folders = [f for f in os.environ.get("PATH", "").split(os.pathsep) if Path(f).is_absolute()]
        found = shutil.which("git", path=os.pathsep.join(folders)) if folders else None
    if found is None or not Path(found).is_file() or not os.access(found, os.X_OK):
        raise GitUnavailableError(
            "git was not found" if explicit is None
            else f"{safe_diagnostic(explicit)} is not a program",
            hint="install git 2.30 or later",
        )  # fmt: skip
    return Path(found)


def _read_version(git: Path, empty: Path, limits: GitLimits) -> GitProgram:
    code, out, _ = _execute(
        [str(git), "--version"], _environment(empty, None), cwd=empty, stdin=b"",
        what="git --version", seconds=limits.check_seconds, output_bytes=_STDERR_KEPT,
    )  # fmt: skip
    match = re.match(rb"git version (\d{1,4})\.(\d{1,4})", out)
    if code != 0 or match is None:
        raise GitUnavailableError(f"{safe_diagnostic(git)} does not behave like git")
    version = (int(match[1]), int(match[2]))
    if version < MINIMUM_GIT:
        raise GitUnavailableError(
            f"git {version[0]}.{version[1]} is too old", hint="install git 2.30 or later"
        )
    return GitProgram(git, version)


def _read_config(git: Path, empty: Path, limits: GitLimits, file: Path) -> list[ConfigEntry]:
    """Read the keys validation needs, outside any repository and without includes."""
    code, out, err = _execute(
        [str(git), "config", "--file", str(file), "--no-includes", "-z", "--get-regexp",
         CONFIG_KEYS],
        _environment(empty, empty), cwd=empty, stdin=b"", what="reading the git config",
        seconds=limits.check_seconds, output_bytes=limits.output_bytes,
    )  # fmt: skip
    # git reports some malformed lines but still exits with 0, so any complaint counts.
    if code not in _YES_NO or err.strip():
        raise UnsafeRepositoryError(
            "the repository's git config is malformed or cannot be read",
            hint="git config --local --list shows the problem",
        )
    entries: list[ConfigEntry] = []
    for item in out.split(b"\0")[:-1]:
        key, separator, value = item.decode("utf-8", "surrogateescape").partition("\n")
        entries.append((key, value if separator else None))
    return entries


# ---------------------------------------------------------------------------
# The repository
# ---------------------------------------------------------------------------

_MAX_REF = 1024


class GitRepository:
    """A validated repository. Create it with :func:`open_repository`."""

    def __init__(
        self, layout: RepositoryLayout, program: GitProgram, empty: Path, limits: GitLimits,
        *, history_allowed: bool, code_allowed: bool = False,
    ) -> None:  # fmt: skip
        self.layout = layout
        self.program = program
        self.history_allowed = history_allowed
        self.code_allowed = history_allowed and code_allowed
        self._empty = empty
        self._limits = limits

    def run(self, subcommand: str, *args: str, shas: Sequence[str] | None = None) -> GitResult:
        """Run one listed read-only command. ``shas`` go to git's standard input."""
        command = _find_command(subcommand, args, shas)
        if command.history:
            self.require_history()
        if command.code:
            self.require_code()
        if shas is not None and not shas:
            return GitResult(b"", 0, reported_problem=False)  # git log would show HEAD instead
        stdin = "".join(f"{sha}\n" for sha in shas or ()).encode("ascii")
        code, out, err = self._call(subcommand, args, stdin, history=command.history)
        # Some versions only warn about a missing object and exit with 0.
        if code not in command.exit_codes or _MISSING.search(err):
            raise _failure(f"git {subcommand}", code, err)
        return GitResult(out, code, reported_problem=bool(err.strip()))

    def resolve_ref(self, ref: str) -> str:
        """Turn a user-supplied branch, tag or commit into a full commit SHA."""
        shown = safe_diagnostic(ref)
        unknown = UnknownRefError(
            f"there is no branch, tag or commit called {shown}",
            hint="git branch --all and git tag --list show what exists locally",
        )
        if (
            not ref or len(ref) > _MAX_REF or ref.startswith("-") or ":" in ref or "{/" in ref
            or not ref.isprintable()
        ):  # fmt: skip
            raise unknown
        self.require_history()
        args = ("--verify", "--end-of-options", f"{ref}^{{commit}}")
        code, out, err = self._call("rev-parse", args, b"", history=False)
        sha = out.decode("ascii", "replace").removesuffix("\n")
        if code == 0 and _SHA_LINE.fullmatch(sha):
            return sha
        failure = _failure("git rev-parse", code, err)
        # Any ordinary failure here means git could not resolve the name.
        raise unknown if code >= 0 and type(failure) is GitError else failure

    def require_history(self) -> None:
        """Raise unless repository access was granted."""
        if not self.history_allowed:
            raise SetupRequiredError(
                f"ChangePulse may not read the history of {safe_diagnostic(self.layout.root)} yet",
                hint="run changepulse init in the repository to allow it",
            )

    def require_code(self) -> None:
        """Raise unless the user allowed reading source code, a separate decision."""
        self.require_history()
        if not self.code_allowed:
            raise CodeAccessRequiredError(
                f"ChangePulse may not read the source code of {safe_diagnostic(self.layout.root)}",
                hint="run changepulse init --code in the repository to allow it",
            )

    def _call(
        self, subcommand: str, args: Sequence[str], stdin: bytes, *, history: bool
    ) -> tuple[int, bytes, bytes]:
        _require_empty(self._empty)
        verify_unchanged(self.layout)
        root = self.layout.root
        limits = self._limits
        try:
            return _execute(
                [str(self.program.path), *_overrides(self._empty), "-C", str(root), subcommand,
                 *args],
                _environment(self._empty, root), cwd=self._empty, stdin=stdin,
                what=f"git {subcommand}", output_bytes=limits.output_bytes,
                seconds=limits.history_seconds if history else limits.check_seconds,
            )  # fmt: skip
        finally:
            verify_unchanged(self.layout)  # raising here discards the output

    def _confirm_location(self) -> None:
        """git must agree with the validation about which repository this is."""
        for option, expected in (
            ("--show-toplevel", self.layout.root),
            ("--absolute-git-dir", self.layout.git_dir),
        ):
            answer = self.run("rev-parse", option).stdout.removesuffix(b"\n")
            if os.path.realpath(answer) != os.fsencode(expected):
                raise UnsafeRepositoryError("git would read a different repository than expected")


def open_repository(
    path: str | Path, *, paths: Paths, git: Path | None = None, limits: GitLimits | None = None
) -> GitRepository:
    """Validate a repository and prepare to read it.

    Works without repository access, as ``init`` needs; commands that read history then
    raise :class:`SetupRequiredError` without starting git.
    """
    limits = limits or GitLimits()
    program_path = _locate_git(git)
    _refuse_git_inside(program_path, path)
    empty = _prepare_empty_folder(paths)
    program = _read_version(program_path, empty, limits)
    layout = inspect_repository(
        path, lambda file: _read_config(program.path, empty, limits, file)
    )
    allowed = history_access_granted(paths.permissions_file, layout.root)
    code = code_access_granted(paths.permissions_file, layout.root)
    repository = GitRepository(
        layout, program, empty, limits, history_allowed=allowed, code_allowed=code
    )
    repository._confirm_location()
    return repository


def _refuse_git_inside(git: Path, repository: str | Path) -> None:
    """Never run a program that the analyzed repository supplies."""
    try:
        root = os.path.realpath(repository)
    except (OSError, ValueError):
        return  # inspect_repository reports the bad path
    for candidate in (git, Path(os.path.realpath(git))):
        if candidate.is_relative_to(root):
            raise GitUnavailableError("the git program is inside the repository being analyzed")

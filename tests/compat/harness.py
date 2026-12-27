"""Shared helpers for the git behaviour tests.

These tests call git directly and import nothing from ChangePlus, so they check git
itself. The hardening below is written out again on purpose: if git does not behave as
ChangePlus assumes, these tests show it separately from ChangePlus's own code.
"""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TIMEOUT = 60
LOG_FORMAT = "%H%x00%P%x00%an%x00%ae%x00%aI%x00%cn%x00%ce%x00%cI%x00%e%x00%s%x00%B"
NAMED_PROTOCOLS = ("file", "git", "ssh", "http", "https", "ext")
UNKNOWN_HELPER = "cpcanary"  # an unknown remote helper: <name>::<address>
_SHA = re.compile(rb"[0-9a-f]{40}")
_ENTRY = re.compile(rb"(\d+|-)\t(\d+|-)\t(.*)", re.DOTALL)


# ---------------------------------------------------------------------------
# Git binaries
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GitBin:
    path: str
    version_text: str

    @property
    def version(self) -> tuple[int, ...]:
        match = re.search(r"(\d+)\.(\d+)\.(\d+)", self.version_text)
        assert match, self.version_text
        return tuple(int(x) for x in match.groups())

    @property
    def label(self) -> str:
        v = ".".join(map(str, self.version))
        if "/git-staging/" in self.path:
            return f"{v}-ubuntu-libcurl"
        if re.search(r"/change(plus|pulse)-dev/git/", self.path):  # the old folder still works
            return f"{v}-original"
        return f"{v}-system"


def discover_git_bins() -> list[GitBin]:
    raw = os.environ.get("CHANGEPLUS_TEST_GIT", "")
    bins = []
    for path in [p for p in raw.split(os.pathsep) if p]:
        out = subprocess.run([path, "--version"], capture_output=True, text=True, check=True, env=base_env(Path("/nonexistent")))
        bins.append(GitBin(path, out.stdout.strip()))
    return bins


# ---------------------------------------------------------------------------
# Environments and the hardened invocation
# ---------------------------------------------------------------------------


def base_env(home: Path, extra_path: Sequence[Path] = ()) -> dict[str, str]:
    """A minimal environment: nothing inherited, empty HOME, no system config."""
    path = os.pathsep.join([*(str(p) for p in extra_path), "/usr/bin", "/bin"])
    return {
        "PATH": path,
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }


def hardened_env(home: Path, extra_path: Sequence[Path] = (), *, layer3: bool = True) -> dict[str, str]:
    """The variables ChangePlus sets."""
    env = base_env(home, extra_path)
    env.update(
        {
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_PAGER": "cat",
            "GIT_NO_REPLACE_OBJECTS": "1",
            "GIT_NO_LAZY_FETCH": "1",
        }
    )
    if layer3:
        env["GIT_ALLOW_PROTOCOL"] = ""  # layer 3: an empty allowlist
    return env


def layer1() -> list[str]:
    return ["-c", "protocol.allow=never"]


def layer2() -> list[str]:
    out: list[str] = []
    for name in NAMED_PROTOCOLS:
        out += ["-c", f"protocol.{name}.allow=never"]
    return out


def hardened_c(hooks_dir: Path) -> list[str]:
    """Every '-c' override, including protocol layers 1 and 2."""
    return [
        "--no-pager",
        "-c", "core.fsmonitor=false",
        "-c", f"core.hooksPath={hooks_dir}",
        "-c", "diff.submodule=short",
        "-c", "log.showSignature=false",
        "-c", "core.pager=cat",
        "-c", "mailmap.file=",
        "-c", "mailmap.blob=",
        *layer1(),
        *layer2(),
        "-c", "core.quotePath=false",
        "-c", "i18n.logOutputEncoding=UTF-8",
    ]  # fmt: skip


@dataclass
class Result:
    argv: list[str]
    env_overrides: dict[str, str]
    returncode: int
    stdout: bytes
    stderr: bytes

    @property
    def stderr_text(self) -> str:
        return self.stderr.decode("utf-8", "replace")


def run(
    argv: Sequence[str],
    env: Mapping[str, str],
    *,
    stdin: bytes | None = None,
    cwd: Path | None = None,
    check: bool = False,
) -> Result:
    proc = subprocess.run(
        list(argv), env=dict(env), input=stdin, capture_output=True, timeout=TIMEOUT, cwd=cwd, check=False
    )
    result = Result(list(argv), {k: v for k, v in env.items() if k not in ("PATH", "HOME", "XDG_CONFIG_HOME")},
                    proc.returncode, proc.stdout, proc.stderr)  # fmt: skip
    if check and proc.returncode != 0:
        raise AssertionError(f"{argv} failed ({proc.returncode}): {result.stderr_text}")
    return result


# ---------------------------------------------------------------------------
# Fixture repository, built with fast-import so SHAs are reproducible
# ---------------------------------------------------------------------------


@dataclass
class FCommit:
    name: str
    branch: str
    message: bytes
    author_epoch: int
    author_tz: str
    committer_epoch: int
    ops: list[tuple[str, bytes, bytes | None]]  # ("M", path, content) | ("D", path, None)
    from_: str | None = None
    merge: str | None = None
    # expected numstat entries: (added, deleted, path, old_path or None)
    expect: list[tuple[str, str, bytes, bytes | None]] = field(default_factory=list)


def _quote_path(path: bytes) -> bytes:
    """fast-import C-style quoting for paths with special bytes."""
    if all(32 < b < 127 and b != 0x22 and b != 0x5C for b in path) and not path.startswith(b'"'):
        return path
    out = bytearray(b'"')
    for b in path:
        if b == 0x22:
            out += b'\\"'
        elif b == 0x5C:
            out += b"\\\\"
        elif b == 0x09:
            out += b"\\t"
        elif b == 0x0A:
            out += b"\\n"
        elif 32 <= b < 127:
            out.append(b)
        else:
            out += b"\\%03o" % b
    out += b'"'
    return bytes(out)


def _lines(content: bytes) -> int:
    return content.count(b"\n")


def fixture_commits() -> list[FCommit]:
    t = 1_700_000_000
    root_files: list[tuple[bytes, bytes]] = [
        (b"README", b"hello\n"),
        (b"tab\tname.txt", b"tab\n"),
        (b"new\nline.txt", b"newline\n"),
        (b"0123456789abcdef0123456789abcdef01234567", b"hex named\n"),
        (b"-leading-dash.txt", b"dash 1\ndash 2\ndash 3\n"),
        (b"binary.bin", b"\x00\x01\x02\xff\x00"),
        ("ünïcode.txt".encode(), b"u\n"),
        (b"space name.txt", b"s\n"),
        (b"bad-\xff.txt", b"invalid utf-8 name\n"),
    ]
    commits = [
        FCommit(
            "root", "main", b"Root commit\n\nBody line 1\nBody line 2\n\nSigned-off-by: A <a@example.invalid>\n",
            t, "+0000", t + 10, [("M", p, c) for p, c in root_files],
            expect=[("-" if b"\x00" in c else str(_lines(c)), "-" if b"\x00" in c else "0", p, None) for p, c in root_files],
        ),
        FCommit(
            "crlf_rename", "main", b"CRLF subject\r\n\r\nBody with CRLF\r\nTrailer: x\r\n",
            t + 100, "+0530", t + 5000,
            [("M", b"README", b"hello\nworld\n"), ("D", b"-leading-dash.txt", None),
             ("M", b"renamed.txt", b"dash 1\ndash 2\ndash 3\n")],
            expect=[("1", "0", b"README", None), ("0", "0", b"renamed.txt", b"-leading-dash.txt")],
        ),
        FCommit("empty", "main", b"Empty commit\n", t + 200, "-0800", t + 200, []),
        FCommit(
            "empty_message", "main", b"", t + 300, "+0000", t + 300,
            [("M", b"README", b"hello\nworld\nagain\n")], expect=[("1", "0", b"README", None)],
        ),
        FCommit(
            "side", "side", b"Side change\n", t + 400, "+0000", t + 400, [("M", b"side.txt", b"side\n")],
            from_="crlf_rename", expect=[("1", "0", b"side.txt", None)],
        ),
        FCommit(
            "merge", "main", b"Merge side\n\nMultiline\nmerge body\n", t + 500, "+0000", t + 500,
            [("M", b"side.txt", b"side\n")], from_="empty_message", merge="side",
        ),
    ]  # fmt: skip
    for i in range(500):
        content = f"{i}\n".encode()
        expect: list[tuple[str, str, bytes, bytes | None]]
        expect = [("1", "0", b"counter.txt", None)] if i == 0 else [("1", "1", b"counter.txt", None)]
        commits.append(
            FCommit(f"c{i}", "main", f"Counter {i}\n".encode(), t + 1000 + i, "+0000", t + 1000 + i,
                    [("M", b"counter.txt", content)], expect=expect)  # fmt: skip
        )
    return commits


@dataclass
class Fixture:
    path: Path
    shas: dict[str, str]
    commits: list[FCommit]

    def sha(self, name: str) -> str:
        return self.shas[name]


def build_fixture(git: GitBin, dest: Path, home: Path) -> Fixture:
    commits = fixture_commits()
    env = base_env(home)
    run([git.path, "init", "-q", str(dest)], env, check=True)
    marks = {c.name: i + 1 for i, c in enumerate(commits)}
    stream = bytearray()
    for c in commits:
        stream += f"commit refs/heads/{c.branch}\nmark :{marks[c.name]}\n".encode()
        stream += f"author A U Thor <author@example.invalid> {c.author_epoch} {c.author_tz}\n".encode()
        stream += f"committer C O Mitter <committer@example.invalid> {c.committer_epoch} +0000\n".encode()
        stream += b"data %d\n" % len(c.message) + c.message + b"\n"
        if c.from_:
            stream += f"from :{marks[c.from_]}\n".encode()
        if c.merge:
            stream += f"merge :{marks[c.merge]}\n".encode()
        for op, path, content in c.ops:
            if op == "M":
                assert content is not None
                stream += b"M 100644 inline " + _quote_path(path) + b"\n"
                stream += b"data %d\n" % len(content) + content + b"\n"
            else:
                stream += b"D " + _quote_path(path) + b"\n"
        stream += b"\n"
    marks_file = dest / ".git" / "cp-marks"
    run([git.path, "-C", str(dest), "fast-import", "--quiet", f"--export-marks={marks_file}"], env,
        stdin=bytes(stream), check=True)  # fmt: skip
    by_mark = dict(line.split() for line in marks_file.read_text().splitlines())
    marks_file.unlink()
    run([git.path, "-C", str(dest), "symbolic-ref", "HEAD", "refs/heads/main"], env, check=True)
    return Fixture(dest, {c.name: by_mark[f":{marks[c.name]}"] for c in commits}, commits)


# ---------------------------------------------------------------------------
# Parsers used to check git's output layout (test-local, not ChangePlus code)
# ---------------------------------------------------------------------------


def split_log_records(out: bytes) -> list[list[bytes]]:
    parts = out.split(b"\0")
    if parts and parts[-1] == b"":
        parts = parts[:-1]
    assert len(parts) % 11 == 0, f"{len(parts)} fields is not a multiple of 11"
    return [parts[i : i + 11] for i in range(0, len(parts), 11)]


def parse_diff_tree_stdin(out: bytes, expected_shas: Sequence[str]) -> dict[str, list[tuple[str, str, bytes, bytes | None]]]:
    """A stateful parser: a header (the expected next SHA), then entries."""
    tokens = out.split(b"\0")
    if tokens and tokens[-1] == b"":
        tokens = tokens[:-1]
    result: dict[str, list[tuple[str, str, bytes, bytes | None]]] = {}
    i, current = 0, None
    pending = list(expected_shas)
    while i < len(tokens):
        tok = tokens[i]
        if pending and tok == pending[0].encode():
            current = pending.pop(0)
            result[current] = []
            i += 1
            continue
        m = _ENTRY.fullmatch(tok)
        assert current is not None and m is not None, f"unexpected token {tok!r} after {current}"
        added, deleted, path = m.group(1).decode(), m.group(2).decode(), m.group(3)
        if path == b"":  # rename/copy: old and new path follow as two fields
            result[current].append((added, deleted, tokens[i + 2], tokens[i + 1]))
            i += 3
        else:
            result[current].append((added, deleted, path, None))
            i += 1
    assert not pending, f"no header for {pending}"
    return result


def parse_numstat_entries(out: bytes) -> list[tuple[str, str, bytes, bytes | None]]:
    tokens = out.split(b"\0")
    if tokens and tokens[-1] == b"":
        tokens = tokens[:-1]
    entries: list[tuple[str, str, bytes, bytes | None]] = []
    i = 0
    while i < len(tokens):
        m = _ENTRY.fullmatch(tokens[i])
        assert m is not None, tokens[i]
        if m.group(3) == b"":
            entries.append((m.group(1).decode(), m.group(2).decode(), tokens[i + 2], tokens[i + 1]))
            i += 3
        else:
            entries.append((m.group(1).decode(), m.group(2).decode(), m.group(3), None))
            i += 1
    return entries


# ---------------------------------------------------------------------------
# Network detectors: TCP listeners that record connections, and canary programs
# ---------------------------------------------------------------------------


class Listener:
    """A loopback TCP listener that records every connection and closes it."""

    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.connections = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except (TimeoutError, OSError):
                continue
            self.connections += 1
            conn.close()

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2)
        self.sock.close()


def write_canary(path: Path, marker: Path) -> Path:
    """A program that records that it ran, then fails."""
    path.write_text(f'#!/bin/sh\necho "$0 $*" >> "{marker}"\nexit 1\n', encoding="utf-8")
    path.chmod(0o755)
    return path


# ---------------------------------------------------------------------------
# Evidence
# ---------------------------------------------------------------------------


def record(evidence_path: str | None, **item: Any) -> None:
    """Append one evidence record (JSON line) when CHANGEPLUS_GIT_EVIDENCE is set."""
    if not evidence_path:
        return
    with open(evidence_path, "a", encoding="utf-8") as handle:  # noqa: PTH123
        handle.write(json.dumps(item, default=lambda o: o.decode("utf-8", "backslashreplace") if isinstance(o, bytes) else str(o)) + "\n")

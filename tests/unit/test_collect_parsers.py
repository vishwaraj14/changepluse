"""The parsers refuse anything unexpected and never put a value in the wrong field."""

from __future__ import annotations

import pytest

from changepulse.collectors.files import parse_changes
from changepulse.collectors.log import parse_log
from changepulse.models import FileStatus, GitParseError

A, B, C = "a" * 40, "b" * 40, "c" * 40
WHEN = "2026-12-01T10:00:00Z"


def record(sha: str, *, parents: str = "", date: str = WHEN, body: str = "S\n\nbody\n") -> bytes:
    fields = [sha, parents, "N", "e", date, "N", "e", WHEN, "", "S", body]
    return "\0".join(fields).encode() + b"\0"


def entry(status: str, *paths: bytes) -> bytes:
    zero = "0" * 40
    return f":100644 100644 {zero} {zero} {status}".encode() + b"\0" + b"\0".join(paths) + b"\0"


def head(sha: str) -> bytes:
    return sha.encode() + b"\0"


def test_log_with_and_without_a_final_separator() -> None:
    data = record(A) + record(B, parents=f"{A} {C}")
    for output in (data, data[:-1]):
        first, second = parse_log(output, [A, B])
        assert first.is_root
        assert second.parents == (A, C)
    assert parse_log(b"", []) == []


@pytest.mark.parametrize(
    "output",
    [
        b"", record(A), record(B) + record(A), record(A) + record(B) + b"extra\0",
        record(A) + record(B, body="hidden\0rest"), record(A) + record(B, date="%aI"),
        record(A) + record(B, date="10000-01-01T00:00:00Z"),
        record(A) + record(B, parents="short"), record(A) + record(B, parents=f"{C} {C}"),
    ],
)  # fmt: skip
def test_log_problems_stop_parsing(output: bytes) -> None:
    with pytest.raises(GitParseError) as caught:
        parse_log(output, [A, B])
    if output.startswith(record(A)):
        assert (f"last good commit is {A}" in str(caught.value)) or "extra" in str(caught.value)


def test_changes() -> None:
    output = (
        head(A) + head(B)
        + entry("M", b"x") + entry("R090", b"old", b"new") + entry("A", A.encode())
        + b"1\t2\tx\0" + b"3\t4\t\0old\0new\0" + b"-\t-\t" + A.encode() + b"\0"
        + head(C)
    )  # fmt: skip
    result = parse_changes(output, [A, B, C])
    assert result[A] == result[C] == ()
    x, renamed, binary = result[B]
    assert (x.insertions, x.deletions) == (1, 2)
    assert (renamed.status, renamed.old_path_bytes, renamed.path_bytes) == (
        FileStatus.RENAMED, b"old", b"new",
    )  # fmt: skip
    assert binary.is_binary
    assert binary.path_bytes == A.encode()


@pytest.mark.parametrize(
    "output",
    [
        b"", head(B), head(A) + head(B), head(A) + entry("M", b"x"),
        head(A) + entry("M", b"x") + b"1\t1\ty\0", head(A) + entry("M", b"x") + b"1\t1\n\0",
        head(A) + entry("R100", b"o", b"n") + b"1\t1\t\0n\0o\0",
        head(A) + entry("Q", b"x") + b"1\t1\tx\0", head(A) + b"1\t1\tx\0",
        head(A) + b":junk\0x\0", head(A) + entry("M", b"") + b"1\t1\t\0",
    ],
)  # fmt: skip
def test_change_problems_stop_parsing(output: bytes) -> None:
    with pytest.raises(GitParseError):
        parse_changes(output, [A])

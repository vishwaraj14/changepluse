"""``git diff-tree --stdin --always`` with ``-z -r -M --root --numstat``."""

from __future__ import annotations

import random
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.compat.harness import (
    Fixture,
    GitBin,
    hardened_c,
    hardened_env,
    parse_diff_tree_stdin,
    parse_numstat_entries,
    record,
    run,
)

DIFF_FLAGS = ["-z", "-r", "-M", "--numstat", "--no-ext-diff", "--no-textconv"]


def stdin_argv(git: GitBin, repo: Path, hooks: Path) -> list[str]:
    return [git.path, *hardened_c(hooks), "-C", str(repo), "diff-tree", "--stdin", *DIFF_FLAGS[:3], "--root",
            "--always", *DIFF_FLAGS[3:]]  # fmt: skip


def non_merges(fx: Fixture) -> list[str]:
    return [fx.sha(c.name) for c in fx.commits if c.merge is None]


@pytest.mark.parametrize("order", ["topological", "reversed", "shuffled"])
def test_header_for_every_commit_in_input_order(
    git_bin: GitBin, order: str, fixture_for: Callable[[GitBin], Fixture], home: Path, hooks_dir: Path, evidence: str | None
) -> None:
    fx = fixture_for(git_bin)
    shas = non_merges(fx)
    if order == "reversed":
        shas = list(reversed(shas))
    elif order == "shuffled":
        random.Random(99).shuffle(shas)
    argv = stdin_argv(git_bin, fx.path, hooks_dir)
    res = run(argv, hardened_env(home), stdin=("\n".join(shas) + "\n").encode())
    assert res.returncode == 0, res.stderr_text
    parsed = parse_diff_tree_stdin(res.stdout, shas)
    expected = {fx.sha(c.name): c.expect for c in fx.commits if c.merge is None}
    mismatches = [s for s in shas if sorted(parsed[s], key=repr) != sorted(expected[s], key=repr)]
    ok = list(parsed) == shas and not mismatches
    record(evidence, behaviour="diff-tree --stdin --always: header per commit, input order", git=git_bin.label,
           order=order, command=argv, commits=len(shas), expected="header = next SHA for every commit; entries as fixture",
           actual=f"headers_in_order={list(parsed) == shas} mismatched_commits={len(mismatches)}", passed=ok)  # fmt: skip
    assert list(parsed) == shas
    assert not mismatches, mismatches[:3]


def test_explicit_cases(
    git_bin: GitBin, fixture_for: Callable[[GitBin], Fixture], home: Path, hooks_dir: Path, evidence: str | None
) -> None:
    """Empty commit, root commit, rename, binary, 40-hex name, tab and newline names."""
    fx = fixture_for(git_bin)
    shas = [fx.sha(n) for n in ("empty", "root", "crlf_rename")]
    res = run(stdin_argv(git_bin, fx.path, hooks_dir), hardened_env(home), stdin=("\n".join(shas) + "\n").encode())
    assert res.returncode == 0, res.stderr_text
    parsed = parse_diff_tree_stdin(res.stdout, shas)
    root = {e[2]: e for e in parsed[fx.sha("root")]}
    checks = {
        "empty commit: header, no entries": parsed[fx.sha("empty")] == [],
        "root commit: all 9 files added": len(root) == 9 and all(e[1] in ("0", "-") for e in root.values()),
        "binary is -\\t-": root.get(b"binary.bin", ("", ""))[:2] == ("-", "-"),
        "40-hex file name is an entry": b"0123456789abcdef0123456789abcdef01234567" in root,
        "tab in name": b"tab\tname.txt" in root,
        "newline in name": b"new\nline.txt" in root,
        "invalid UTF-8 name raw": b"bad-\xff.txt" in root,
        "unicode name raw (quotePath=false)": "ünïcode.txt".encode() in root,
        "rename: old then new": ("0", "0", b"renamed.txt", b"-leading-dash.txt") in parsed[fx.sha("crlf_rename")],
    }
    failed = [k for k, v in checks.items() if not v]
    raw_head = res.stdout[:400].decode("utf-8", "backslashreplace")
    record(evidence, behaviour="diff-tree explicit cases", git=git_bin.label, actual=checks, raw_prefix=raw_head,
           passed=not failed)  # fmt: skip
    assert not failed, failed


def test_merge_against_first_parent(
    git_bin: GitBin, fixture_for: Callable[[GitBin], Fixture], home: Path, hooks_dir: Path, evidence: str | None
) -> None:
    fx = fixture_for(git_bin)
    first_parent, merge = fx.sha("empty_message"), fx.sha("merge")
    argv = [git_bin.path, *hardened_c(hooks_dir), "-C", str(fx.path), "diff-tree", *DIFF_FLAGS, first_parent, merge]
    res = run(argv, hardened_env(home))
    assert res.returncode == 0, res.stderr_text
    entries = parse_numstat_entries(res.stdout)
    ok = entries == [("1", "0", b"side.txt", None)]
    record(evidence, behaviour="diff-tree merge vs first parent (separate call)", git=git_bin.label, command=argv,
           expected=[["1", "0", "side.txt", None]], actual=entries, passed=ok)  # fmt: skip
    assert ok, entries

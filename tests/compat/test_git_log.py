"""``git log --no-walk=unsorted --stdin`` with the 11-field ``-z`` format."""

from __future__ import annotations

import random
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.compat.harness import (
    LOG_FORMAT,
    Fixture,
    GitBin,
    hardened_c,
    hardened_env,
    record,
    run,
    split_log_records,
)


def iso(epoch: int, offset_minutes: int) -> set[bytes]:
    """Accepted %aI output: local time in the recorded offset, strict ISO 8601.

    A zero offset may be printed as ``Z`` (git 2.56.1) or
    ``+00:00`` (earlier versions). Non-zero offsets have exactly one accepted form.
    """
    zone = timezone(timedelta(minutes=offset_minutes))
    text = datetime.fromtimestamp(epoch, zone).isoformat()
    if offset_minutes == 0:
        assert text.endswith("+00:00")
        return {text.encode(), (text[: -len("+00:00")] + "Z").encode()}
    return {text.encode()}


def log_argv(git: GitBin, repo: Path, hooks: Path) -> list[str]:
    return [git.path, *hardened_c(hooks), "-C", str(repo), "log", "--no-walk=unsorted", "--stdin", "-z",
            "--no-mailmap", "--no-color", f"--format={LOG_FORMAT}"]  # fmt: skip


def topo_order(git: GitBin, fx: Fixture, home: Path, hooks: Path) -> list[str]:
    out = run([git.path, *hardened_c(hooks), "-C", str(fx.path), "rev-list", "--topo-order", "--reverse",
               "HEAD"], hardened_env(home), check=True)  # fmt: skip
    return out.stdout.decode().split()


def order_cases(fx: Fixture, topo: list[str]) -> dict[str, list[str]]:
    shuffled = list(topo)
    random.Random(1234).shuffle(shuffled)
    special = [fx.sha(n) for n in ("merge", "root", "empty", "empty_message", "side")]
    return {
        "oldest_first_all": topo,
        "newest_first_all": list(reversed(topo)),
        "shuffled_all": shuffled,
        "root_merge_empty_mixed": special,
        "batch_of_500": topo[-500:],
    }


@pytest.mark.parametrize("case", ["oldest_first_all", "newest_first_all", "shuffled_all", "root_merge_empty_mixed", "batch_of_500"])
def test_unique_shas_in_input_order(
    git_bin: GitBin, case: str, fixture_for: Callable[[GitBin], Fixture], home: Path, hooks_dir: Path, evidence: str | None
) -> None:
    fx = fixture_for(git_bin)
    topo = topo_order(git_bin, fx, home, hooks_dir)
    assert len(topo) == 506
    shas = order_cases(fx, topo)[case]
    argv = log_argv(git_bin, fx.path, hooks_dir)
    res = run(argv, hardened_env(home), stdin=("\n".join(shas) + "\n").encode())
    records = split_log_records(res.stdout) if res.returncode == 0 else []
    got = [r[0].decode() for r in records]
    ok = res.returncode == 0 and got == shas
    record(evidence, behaviour="log --no-walk=unsorted --stdin: unique SHAs", git=git_bin.label, case=case,
           command=argv, stdin_count=len(shas), expected="each input SHA exactly once, in input order, no others",
           actual=f"exit={res.returncode} records={len(records)} order_matches={got == shas}", passed=ok)  # fmt: skip
    assert res.returncode == 0, res.stderr_text
    assert got == shas


def test_fields_are_exact(
    git_bin: GitBin, fixture_for: Callable[[GitBin], Fixture], home: Path, hooks_dir: Path, evidence: str | None
) -> None:
    """Empty subject, multiline body, CRLF, parents of root and merge, ISO dates with offsets."""
    fx = fixture_for(git_bin)
    names = ["root", "crlf_rename", "empty", "empty_message", "merge"]
    shas = [fx.sha(n) for n in names]
    res = run(log_argv(git_bin, fx.path, hooks_dir), hardened_env(home), stdin=("\n".join(shas) + "\n").encode())
    assert res.returncode == 0, res.stderr_text
    recs = dict(zip(names, split_log_records(res.stdout), strict=True))
    by_name = {c.name: c for c in fx.commits}
    checks = {
        "root parents empty": recs["root"][1] == b"",
        "merge has two parents": recs["merge"][1].split() == [fx.sha("empty_message").encode(), fx.sha("side").encode()],
        "author fields": recs["root"][2:4] == [b"A U Thor", b"author@example.invalid"],
        "committer fields": recs["root"][5:7] == [b"C O Mitter", b"committer@example.invalid"],
        "author date +05:30 kept": recs["crlf_rename"][4] in iso(by_name["crlf_rename"].author_epoch, 330),
        "committer date, zero offset as Z or +00:00": recs["crlf_rename"][7] in iso(by_name["crlf_rename"].committer_epoch, 0),
        "author date, zero offset as Z or +00:00": recs["root"][4] in iso(by_name["root"].author_epoch, 0),
        "author date -08:00 kept": recs["empty"][4] in iso(by_name["empty"].author_epoch, -480),
        "encoding empty": recs["root"][8] == b"",
        "CRLF body exact": recs["crlf_rename"][10] == by_name["crlf_rename"].message,
        "multiline body with trailer exact": recs["root"][10] == by_name["root"].message,
        "subject of multiline": recs["root"][9] == b"Root commit",
        "empty subject": recs["empty_message"][9] == b"",
        "empty body": recs["empty_message"][10] == b"",
        "merge body exact": recs["merge"][10] == by_name["merge"].message,
    }
    failed = [k for k, v in checks.items() if not v]
    record(evidence, behaviour="log -z 11-field format", git=git_bin.label, expected="all field checks true",
           actual={k: v for k, v in checks.items()}, raw={n: [f.decode("utf-8", "backslashreplace") for f in r] for n, r in recs.items()},
           passed=not failed)  # fmt: skip
    assert not failed, failed


def duplicate_behaviour(git: GitBin, fx: Fixture, home: Path, hooks: Path) -> list[str]:
    a, b, c = fx.sha("root"), fx.sha("merge"), fx.sha("c10")
    res = run(log_argv(git, fx.path, hooks), hardened_env(home), stdin=f"{a}\n{b}\n{a}\n{c}\n{b}\n{b}\n".encode())
    assert res.returncode == 0, res.stderr_text
    return [r[0].decode() for r in split_log_records(res.stdout)]


def test_duplicate_input_is_recorded_and_identical_across_versions(
    all_git_bins: list[GitBin], fixture_for: Callable[[GitBin], Fixture], tmp_path: Path, evidence: str | None
) -> None:
    """The collector de-duplicates before calling git; git's own handling is recorded and must not vary."""
    if not all_git_bins:
        pytest.skip("CHANGEPULSE_TEST_GIT not set")
    results: dict[str, list[str]] = {}
    for git in all_git_bins:
        home, hooks = tmp_path / f"h-{git.label}", tmp_path / f"k-{git.label}"
        home.mkdir()
        hooks.mkdir()
        fx = fixture_for(git)
        names = {fx.sha("root"): "root", fx.sha("merge"): "merge", fx.sha("c10"): "c10"}
        results[git.label] = [names[s] for s in duplicate_behaviour(git, fx, home, hooks)]
    distinct = {tuple(v) for v in results.values()}
    record(evidence, behaviour="log --no-walk=unsorted --stdin: duplicate SHAs in input",
           input="root, merge, root, c10, merge, merge", per_version=results,
           expected="identical on every version", passed=len(distinct) == 1)  # fmt: skip
    assert len(distinct) == 1, results

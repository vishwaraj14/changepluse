"""Protocol safeguards and local reads under them.

Each transport is tried with ``git ls-remote <url>`` from inside a repository, under
several policy scenarios. An attempt is detected by a loopback listener recording a
connection, a canary program recording that it ran, or (for local transports) the
command succeeding. The default scenario must show attempts, proving detection works.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.compat.harness import (
    LOG_FORMAT,
    NAMED_PROTOCOLS,
    UNKNOWN_HELPER,
    Fixture,
    GitBin,
    Listener,
    base_env,
    hardened_c,
    hardened_env,
    layer1,
    layer2,
    record,
    run,
    write_canary,
)

CASES = ["file_url", "local_path", "git", "ssh", "http", "https", "ext", "unknown_helper"]
LOCAL_CASES = {"file_url", "local_path"}


@dataclass
class Rig:
    git: GitBin
    tmp: Path
    home: Path
    hooks: Path
    canary_dir: Path
    markers: Path
    clean_repo: Path
    hostile_repo: Path
    urls: dict[str, str]
    listeners: dict[str, Listener]


@pytest.fixture
def rig(git_bin: GitBin, fixture_for: Callable[[GitBin], Fixture], tmp_path: Path) -> Iterator[Rig]:
    fx = fixture_for(git_bin)
    home, hooks, canary_dir, markers = (tmp_path / n for n in ("home", "hooks", "bin", "markers"))
    for d in (home, hooks, canary_dir, markers):
        d.mkdir()
    env = base_env(home)
    bare = tmp_path / "served.git"
    run([git_bin.path, "clone", "-q", "--bare", "--no-local", str(fx.path), str(bare)], env, check=True)
    write_canary(canary_dir / "ssh", markers / "ssh.ran")
    write_canary(canary_dir / f"git-remote-{UNKNOWN_HELPER}", markers / "helper.ran")
    ext_canary = write_canary(canary_dir / "ext-canary", markers / "ext.ran")
    ssh_cfg_canary = write_canary(canary_dir / "ssh-from-config", markers / "ssh-config.ran")
    listeners = {name: Listener() for name in ("git", "ssh", "http", "https")}

    clean, hostile = tmp_path / "clean", tmp_path / "hostile"
    for repo in (clean, hostile):
        run([git_bin.path, "init", "-q", str(repo)], env, check=True)
    # Hostile repository config re-allows every protocol and names an ssh program.
    for name in (*NAMED_PROTOCOLS, UNKNOWN_HELPER):
        run([git_bin.path, "-C", str(hostile), "config", f"protocol.{name}.allow", "always"], env, check=True)
    run([git_bin.path, "-C", str(hostile), "config", "core.sshCommand", str(ssh_cfg_canary)], env, check=True)

    urls = {
        "file_url": f"file://{bare}",
        "local_path": str(bare),
        "git": f"git://127.0.0.1:{listeners['git'].port}/repo.git",
        "ssh": f"ssh://127.0.0.1:{listeners['ssh'].port}/repo.git",
        "http": f"http://127.0.0.1:{listeners['http'].port}/repo.git",
        "https": f"https://127.0.0.1:{listeners['https'].port}/repo.git",
        "ext": f"ext::{ext_canary} %S",
        "unknown_helper": f"{UNKNOWN_HELPER}::somewhere",
    }
    yield Rig(git_bin, tmp_path, home, hooks, canary_dir, markers, clean, hostile, urls, listeners)
    for listener in listeners.values():
        listener.close()


@dataclass
class Scenario:
    name: str
    hostile: bool
    expected_attempted: frozenset[str]

    def argv_env(self, rig: Rig) -> tuple[list[str], dict[str, str]]:
        path = [rig.canary_dir]
        if self.name.startswith("all_layers"):
            return hardened_c(rig.hooks), hardened_env(rig.home, path)
        env = base_env(rig.home, path)
        if self.name.startswith("layer_3_only"):
            env["GIT_ALLOW_PROTOCOL"] = ""
            return [], env
        if self.name.startswith("layers_1_2"):
            return [*layer1(), *layer2()], env
        if self.name.startswith("allow_never"):
            return layer1(), env
        return [], env


ALL = frozenset(CASES)
SCENARIOS = [
    # Git's documented defaults: http, https, git, ssh always; ext never; file and unknown helpers "user".
    Scenario("defaults", False, ALL - {"ext"}),
    Scenario("allow_never", False, frozenset()),
    # Documented precedence: a protocol-specific setting beats protocol.allow (finding 1).
    Scenario("allow_never+hostile", True, ALL),
    # Layer 2 names only file/git/ssh/http/https/ext, so an unknown helper re-allowed by the repository still runs.
    Scenario("layers_1_2+hostile", True, frozenset({"unknown_helper"})),
    Scenario("layer_3_only+hostile", True, frozenset()),
    Scenario("all_layers", False, frozenset()),
    Scenario("all_layers+hostile", True, frozenset()),  # the requirement: everything refused
]


def attempt(rig: Rig, scenario: Scenario, case: str) -> dict[str, object]:
    for marker in rig.markers.iterdir():
        marker.unlink()
    before = {k: v.connections for k, v in rig.listeners.items()}
    extra, env = scenario.argv_env(rig)
    repo = rig.hostile_repo if scenario.hostile else rig.clean_repo
    argv = [rig.git.path, *extra, "-C", str(repo), "ls-remote", rig.urls[case]]
    res = run(argv, env)
    connections = {k: v.connections - before[k] for k, v in rig.listeners.items() if v.connections != before[k]}
    canaries = sorted(m.name for m in rig.markers.iterdir())
    attempted = bool(connections) or bool(canaries) or (case in LOCAL_CASES and res.returncode == 0)
    return {
        "command": argv,
        "env_overrides": res.env_overrides,
        "exit": res.returncode,
        "stderr": res.stderr_text.strip()[-300:],
        "listener_connections": connections,
        "canaries_run": canaries,
        "attempted": attempted,
        "refused_message": "not allowed" in res.stderr_text,
    }


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s.name for s in SCENARIOS])
def test_protocol_policy(rig: Rig, scenario: Scenario, evidence: str | None) -> None:
    mismatches = []
    for case in CASES:
        outcome = attempt(rig, scenario, case)
        expected = case in scenario.expected_attempted
        ok = outcome["attempted"] == expected and (expected or outcome["exit"] != 0)
        record(evidence, behaviour="protocol safeguards", git=rig.git.label, scenario=scenario.name, case=case,
               expected="attempted" if expected else "refused (no connection, no canary, non-zero exit)",
               actual=outcome, passed=ok)  # fmt: skip
        if not ok:
            mismatches.append((case, outcome))
    assert not mismatches, mismatches


READ_COMMANDS: dict[str, tuple[list[str], bool]] = {
    # name: (git arguments, needs stdin of all SHAs)
    "rev-list": (["rev-list", "--topo-order", "--reverse", "HEAD"], False),
    "log": (["log", "--no-walk=unsorted", "--stdin", "-z", "--no-mailmap", "--no-color", f"--format={LOG_FORMAT}"], True),
    "diff-tree": (["diff-tree", "--stdin", "-z", "-r", "-M", "--root", "--always", "--numstat", "--no-ext-diff",
                   "--no-textconv"], True),  # fmt: skip
    "cat-file": (["cat-file", "-p", "HEAD"], False),
    "cat-file-batch": (["cat-file", "--batch-check"], True),
}


def test_local_reads_identical_with_and_without_layers(
    git_bin: GitBin, fixture_for: Callable[[GitBin], Fixture], tmp_path: Path, evidence: str | None
) -> None:
    fx = fixture_for(git_bin)
    home, hooks = tmp_path / "home", tmp_path / "hooks"
    home.mkdir()
    hooks.mkdir()
    plain_env, hard_env = base_env(home), hardened_env(home)
    shas = run([git_bin.path, "-C", str(fx.path), "rev-list", "--topo-order", "--reverse", "HEAD"], plain_env, check=True).stdout
    differences = {}
    for name, (args, needs_stdin) in READ_COMMANDS.items():
        stdin = shas if needs_stdin else None
        plain = run([git_bin.path, "-C", str(fx.path), *args], plain_env, stdin=stdin)
        hard = run([git_bin.path, *hardened_c(hooks), "-C", str(fx.path), *args], hard_env, stdin=stdin)
        same = plain.returncode == hard.returncode == 0 and plain.stdout == hard.stdout
        if not same:
            differences[name] = {"plain_exit": plain.returncode, "hard_exit": hard.returncode, "stderr": hard.stderr_text[-300:]}
    # patch-id reads a patch on stdin.
    patch = run([git_bin.path, "-C", str(fx.path), "log", "-p", "--no-ext-diff", "--no-textconv", "-n", "30", "HEAD"], plain_env, check=True).stdout
    p1 = run([git_bin.path, "-C", str(fx.path), "patch-id", "--stable"], plain_env, stdin=patch)
    p2 = run([git_bin.path, *hardened_c(hooks), "-C", str(fx.path), "patch-id", "--stable"], hard_env, stdin=patch)
    if not (p1.returncode == p2.returncode == 0 and p1.stdout == p2.stdout and p1.stdout):
        differences["patch-id"] = {"plain_exit": p1.returncode, "hard_exit": p2.returncode, "stderr": p2.stderr_text[-300:]}
    record(evidence, behaviour="local reads identical with all protocol layers and overrides", git=git_bin.label,
           commands=[*READ_COMMANDS, "patch-id --stable"], expected="byte-identical stdout, exit 0",
           actual=differences or "identical", passed=not differences)  # fmt: skip
    assert not differences, differences

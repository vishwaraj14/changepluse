"""``GIT_NO_LAZY_FETCH=1`` and partial clones.

A partial clone's promisor remote is pointed at a loopback listener (``git://``) or at
a canary upload-pack (``file://``). Reading a missing object must:

* without the variable (control): attempt a fetch, on every version, proving detection;
* with the variable: behave in exactly one of two ways, recorded per build —
  "honoured" (fails with no connection and no canary) or "no effect" (fetch attempted).
  Upstream 2.44 and later must be honoured. Other builds are judged by behaviour, not
  version number (Ubuntu's 2.34.1 honours it through a backport);
* with the full hardening: refuse the fetch on every version.

On every version, the fallback's inputs are checked: the partial clone is detectable
from config, and metadata-only commands trigger no fetch.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.compat.harness import (
    LOG_FORMAT,
    Fixture,
    GitBin,
    Listener,
    base_env,
    hardened_c,
    hardened_env,
    record,
    run,
    write_canary,
)

FILTERS = ["blob:none", "tree:0"]
PROMISORS = ["git_listener", "file_canary_upload_pack"]


@dataclass
class Partial:
    git: GitBin
    repo: Path
    missing: str
    home: Path
    hooks: Path
    markers: Path
    listener: Listener
    shas: list[str]


@pytest.fixture(params=[(f, p) for f in FILTERS for p in PROMISORS], ids=lambda x: f"{x[0]}-{x[1]}")
def partial(request: pytest.FixtureRequest, git_bin: GitBin, fixture_for: Callable[[GitBin], Fixture], tmp_path: Path):  # type: ignore[no-untyped-def]
    filt, promisor = request.param
    fx = fixture_for(git_bin)
    home, hooks, markers = tmp_path / "home", tmp_path / "hooks", tmp_path / "markers"
    for d in (home, hooks, markers):
        d.mkdir()
    env = base_env(home)
    src = tmp_path / "src.git"
    run([git_bin.path, "clone", "-q", "--bare", "--no-local", str(fx.path), str(src)], env, check=True)
    run([git_bin.path, "-C", str(src), "config", "uploadpack.allowFilter", "true"], env, check=True)
    run([git_bin.path, "-C", str(src), "config", "uploadpack.allowAnySHA1InWant", "true"], env, check=True)
    pc = tmp_path / "partial.git"
    run([git_bin.path, "clone", "-q", "--bare", f"--filter={filt}", f"file://{src}", str(pc)], env, check=True)
    spec = "HEAD:README" if filt == "blob:none" else "HEAD^{tree}"
    missing = run([git_bin.path, "-C", str(src), "rev-parse", spec], env, check=True).stdout.decode().strip()
    listener = Listener()
    if promisor == "git_listener":
        run([git_bin.path, "-C", str(pc), "config", "remote.origin.url", f"git://127.0.0.1:{listener.port}/repo.git"], env, check=True)
    else:
        canary = write_canary(tmp_path / "upload-pack-canary", markers / "upload-pack.ran")
        run([git_bin.path, "-C", str(pc), "config", "remote.origin.uploadpack", str(canary)], env, check=True)
        # Test setup only: make sure the control run is not refused by file-protocol policy.
        run([git_bin.path, "-C", str(pc), "config", "protocol.file.allow", "always"], env, check=True)
    shas = run([git_bin.path, "-C", str(fx.path), "rev-list", "--topo-order", "--reverse", "HEAD"], env, check=True).stdout.decode().split()
    yield Partial(git_bin, pc, missing, home, hooks, markers, listener, shas)
    listener.close()


def observe(p: Partial, argv: list[str], env: dict[str, str], stdin: bytes | None = None) -> dict[str, object]:
    for marker in p.markers.iterdir():
        marker.unlink()
    before = p.listener.connections
    res = run(argv, env, stdin=stdin)
    connections = p.listener.connections - before
    canaries = sorted(m.name for m in p.markers.iterdir())
    return {
        "command": argv,
        "env_overrides": res.env_overrides,
        "exit": res.returncode,
        "stdout_bytes": len(res.stdout),
        "stderr": res.stderr_text.strip()[-300:],
        "listener_connections": connections,
        "canaries_run": canaries,
        "fetch_attempted": connections > 0 or bool(canaries),
    }


def test_missing_object_read(partial: Partial, evidence: str | None) -> None:
    p = partial
    read = [p.git.path, "-C", str(p.repo), "cat-file", "-p", p.missing]
    control = observe(p, read, base_env(p.home))
    with_var_env = base_env(p.home) | {"GIT_NO_LAZY_FETCH": "1"}
    with_var = observe(p, read, with_var_env)
    hardened = observe(p, [p.git.path, *hardened_c(p.hooks), "-C", str(p.repo), "cat-file", "-p", p.missing], hardened_env(p.home))
    # Support is judged by behaviour, not by version number.
    honoured = with_var["fetch_attempted"] is False and with_var["exit"] != 0
    no_effect = with_var["fetch_attempted"] is True
    classification = "honoured" if honoured else "no effect" if no_effect else "neither (unexpected)"
    checks = {
        "control attempts a fetch (detection works)": control["fetch_attempted"] is True,
        "with GIT_NO_LAZY_FETCH=1: exactly one of honoured / no effect": honoured != no_effect,
        "upstream 2.44 and later: honoured": honoured or p.git.version < (2, 44, 0),
        "full hardening: no fetch, read fails": hardened["fetch_attempted"] is False and hardened["exit"] != 0,
    }
    record(evidence, behaviour="GIT_NO_LAZY_FETCH on a missing object", git=p.git.label, missing=p.missing,
           classification=classification, control=control, with_variable=with_var, full_hardening=hardened,
           checks=checks, passed=all(checks.values()))  # fmt: skip
    assert all(checks.values()), checks


def test_fallback_inputs(partial: Partial, evidence: str | None) -> None:
    """Partial clone detectable from config; metadata-only commands fetch nothing, even without the variable."""
    p = partial
    env = base_env(p.home)
    cfg = {
        key: run([p.git.path, "-C", str(p.repo), "config", "--get", key], env).stdout.decode().strip()
        for key in ("extensions.partialClone", "remote.origin.promisor", "remote.origin.partialclonefilter")
    }
    rev_list = observe(p, [p.git.path, "-C", str(p.repo), "rev-list", "--topo-order", "--reverse", "HEAD"], env)
    log = observe(p, [p.git.path, "-C", str(p.repo), "log", "--no-walk=unsorted", "--stdin", "-z", "--no-mailmap",
                      "--no-color", f"--format={LOG_FORMAT}"], env, stdin=("\n".join(p.shas) + "\n").encode())  # fmt: skip
    checks = {
        # "extensions.partialClone or a promisor remote". Record both; either suffices.
        "partial clone detectable (extensions.partialClone or remote.<name>.promisor)":
            cfg["extensions.partialClone"] != "" or cfg["remote.origin.promisor"] == "true",
        "rev-list: exit 0, no fetch": rev_list["exit"] == 0 and rev_list["fetch_attempted"] is False,
        "log metadata: exit 0, no fetch": log["exit"] == 0 and log["fetch_attempted"] is False,
    }
    record(evidence, behaviour="partial clone fallback inputs", git=p.git.label, config=cfg, rev_list=rev_list,
           log=log, checks=checks, passed=all(checks.values()))  # fmt: skip
    assert all(checks.values()), checks

"""The demo project of the getting started guide, used the way the guide says."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.security.conftest import Lab

CREATE = Path(__file__).parents[2] / "examples/demo/create.sh"


@pytest.mark.skipif(sys.platform != "linux", reason="the script needs GNU date")
def test_the_demo_works_and_stays_in_its_folder(lab: Lab) -> None:
    home, demo = lab.tmp / "home", lab.tmp / "a demo"
    home.mkdir()
    # Settings that would break or leak into the demo if the script used them.
    (home / ".gitconfig").write_text("[commit]\n\tgpgSign = true\n[user]\n\tname = Real Name\n")
    env = {"HOME": str(home), "PATH": f"{lab.git_path.parent}:{os.defpath}", "GIT_DIR": "/nowhere"}

    def run(*command: str, cwd: Path = lab.tmp) -> str:
        done = subprocess.run(
            command, cwd=cwd, env=env, text=True, capture_output=True, timeout=60, check=False
        )
        assert done.returncode == 0, done.stderr
        return done.stdout

    assert str(demo / "shop") in run("bash", str(CREATE), str(demo))
    assert "Real Name" not in lab.plain(demo / "shop", "log", "--format=%an %cn").stdout.decode()
    del env["GIT_DIR"]

    def changepulse(*args: str) -> str:
        line = 'source "$1" && shift && exec "$@"'
        command = (sys.executable, "-m", "changepulse", *args)
        return run("bash", "-c", line, "-", str(demo / "env.sh"), *command, cwd=demo / "shop")

    changepulse("init", "--yes", "--author", "Maya Rao")
    assert "9 commits by 2 authors" in changepulse("daily")
    assert "No changes." in changepulse("daily")
    assert "8 commits by 2 authors" in changepulse("summary", "--from", "v1.0", "--to", "v1.1")
    assert "Sam Cole" not in changepulse("standup", "--author", "me")
    assert "password reset" in changepulse("search", "login")
    assert "unclassified: 1" in changepulse("release", "--base", "v1.0", "--head", "v1.1")
    assert [p.name for p in home.iterdir()] == [".gitconfig"]

    again = subprocess.run(("/bin/bash", str(CREATE), str(demo)), env=env, check=False,
                           capture_output=True, text=True)  # fmt: skip
    assert again.returncode == 1
    assert "already exists" in again.stderr

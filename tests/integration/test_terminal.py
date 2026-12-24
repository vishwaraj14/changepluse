"""What a person sees: commit messages as they were written, without Markdown escapes."""

from __future__ import annotations

import os
import pty
import re
import subprocess
import sys
from pathlib import Path

from changepulse.config.paths import Paths
from tests.integration.test_collect import commit
from tests.security.conftest import Lab, allow

ORDINARY = "feat(cart)!: add coupon codes (see #12)"
UNUSUAL = r"fix_it *now* [link](x) `code` <b>x</b> a|b C:\dir_a"


def test_commit_messages_are_shown_as_written(lab: Lab) -> None:
    repo, home = lab.repo(), lab.tmp / "home"
    for message in (ORDINARY, UNUSUAL):
        commit(lab, repo, message)
    allow(Paths(home / ".config/changepulse", home / ".local/share/changepulse"), repo)
    env = {"HOME": str(home), "PATH": str(lab.git_path.parent), "TZ": "UTC", "TERM": "xterm",
           "COLUMNS": "200"}  # fmt: skip

    def run(args: tuple[str, ...], *, terminal: bool) -> str:
        command = [sys.executable, "-m", "changepulse", *args]
        if not terminal:
            return subprocess.run(command, cwd=repo, env=env, text=True, check=True, timeout=60,
                                  capture_output=True).stdout  # fmt: skip
        return in_terminal(command, repo, env)

    day = run(("summary", "--last", "1", "--format", "json"), terminal=False)
    found = re.search(r'"utc": "(\d{4}-\d\d-\d\d)', day)
    assert found is not None
    for args in (("daily",), ("report",), ("summary", "--last", "2"), ("search", "a"),
                 ("standup", "--date", found[1])):  # fmt: skip
        shown = run(args, terminal=True)
        assert ORDINARY in shown, args
        assert UNUSUAL in shown, args
        # Piped output is Markdown, where an ordinary message needs no escapes either.
        if args != ("daily",):  # it has nothing new the second time
            assert ORDINARY in run(args, terminal=False), args


def in_terminal(command: list[str], cwd: Path, env: dict[str, str]) -> str:
    ours, theirs = pty.openpty()
    with subprocess.Popen(command, cwd=cwd, env=env, stdin=theirs, stdout=theirs) as process:
        os.close(theirs)
        output = b""
        while True:
            try:
                piece = os.read(ours, 65536)
            except OSError:  # Linux reports the end of a terminal this way
                break
            if not piece:
                break
            output += piece
        os.close(ours)
        assert process.wait(timeout=60) == 0
    return re.sub(r"\x1b\[[0-9;?]*[a-zA-Z]", "", output.decode())

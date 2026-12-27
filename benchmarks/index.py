"""How long a first index takes, and how long later ones do.

    uv run python benchmarks/index.py /path/to/a/repository

Works on a clone in a temporary folder, with its own settings and database. Nothing else is touched.
Commits are taken from the branch that is checked out. Allow a few minutes for each 3,000 commits.
"""

from __future__ import annotations

import argparse
import os
import shutil
import statistics
import subprocess
import tempfile
import time
from pathlib import Path

from changeplus.config.paths import Paths
from changeplus.config.permissions import set_code_access, set_history_access
from changeplus.core.indexing import refresh_index, search_index

NEW = (0, 1, 10, 100)  # commits since the last refresh
AGAIN = 5  # times each of them is measured


def git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=True)  # fmt: skip
    return done.stdout.strip()


def timed(repo: Path, paths: Paths) -> tuple[float, int]:
    start = time.perf_counter()
    change = refresh_index(repo, paths=paths)
    return time.perf_counter() - start, change.read


def folders(root: Path, repo: Path, *, code: bool) -> Paths:
    paths = Paths(root / "config", root / "data")
    paths.config_dir.mkdir(parents=True, mode=0o700)
    set_history_access(paths.permissions_file, repo, allowed=True)
    set_code_access(paths.permissions_file, repo, allowed=code)
    return paths


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    source = parser.parse_args().repository.resolve()
    with tempfile.TemporaryDirectory(prefix="changeplus-benchmark-") as name:
        work = Path(os.path.realpath(name))
        repo = work / "repo"
        git(work, "clone", "-q", "--no-hardlinks", str(source), str(repo))
        tip, branch = git(repo, "rev-parse", "HEAD"), git(repo, "symbolic-ref", "HEAD")

        without = folders(work / "messages", repo, code=False)
        seconds, count = timed(repo, without)
        print(f"first index, without source code: {count} commits in {seconds:.1f} s")
        paths = folders(work / "code", repo, code=True)
        seconds, count = timed(repo, paths)
        size = paths.database_file.stat().st_size / 1_000_000
        print(f"first index, with source code:    {count} commits in {seconds:.1f} s "
              f"({count / seconds:.0f} a second, {size:.1f} MB)")  # fmt: skip

        for new in NEW:
            # An index that ends that many commits earlier. The branch then moves on to its tip.
            line = git(repo, "rev-list", "--first-parent", f"--max-count={new + 1}", tip).split()
            git(repo, "update-ref", branch, line[new])
            refresh_index(repo, paths=paths)
            kept = work / "kept"
            shutil.rmtree(kept, ignore_errors=True)
            shutil.copytree(paths.data_dir, kept)
            git(repo, "update-ref", branch, tip)
            times = []
            for _ in range(AGAIN):
                shutil.rmtree(paths.data_dir)
                shutil.copytree(kept, paths.data_dir)
                seconds, read = timed(repo, paths)
                times.append(seconds)
            print(f"refresh with {read:>4} new commits: median {statistics.median(times):.2f} s "
                  f"({min(times):.2f} to {max(times):.2f})")  # fmt: skip

        for text in ("fix", "parser option", "zzzznothing"):
            times = []
            for _ in range(AGAIN):
                start = time.perf_counter()
                found = search_index(repo, text, paths=paths)
                times.append(time.perf_counter() - start)
            print(f"search for {text!r}: {len(found.commits)} shown, "
                  f"median {statistics.median(times) * 1000:.0f} ms")  # fmt: skip


if __name__ == "__main__":
    main()

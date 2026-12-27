"""The same questions to git, to the command line without and with an index, and to the MCP tools.

    uv run python benchmarks/compare.py                      # a small and a medium made-up project
    uv run python benchmarks/compare.py /path/to/click       # a clone of github.com/pallets/click

The right answers of the made-up projects are known, because the commits are written here. Those of
Click are found by comparing every version of a function with Python's own parser. Neither uses
ChangePlus. Everything is written to a temporary folder. Results are JSON, one line per question.

Each answer is a set. ``precision`` is the share of the answer that is right, and ``recall`` the
share of the right answer that was found. Times are the median of five, with the start of the
program for the commands, and without it for the MCP tools, whose server keeps running.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
import warnings
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anyio
from mcp import Client, StdioServerParameters

Answer = set[str]
AGAIN = 5
PEOPLE = {"Ann": "ann@example.invalid", "Ben": "ben@example.invalid", "Cem": "cem@example.invalid"}


@dataclass(frozen=True)
class Subject:
    """What is asked about, with the right answers by question."""

    function: str  # as ChangePlus writes it
    lines: str  # its first and last line today, for git log -L
    file: str
    tested_file: str
    deleted_file: str
    commit: str
    author: str
    since: str
    until: str
    topic: str | None
    last: int  # commits on the branch
    truth: Mapping[str, Answer]


class Repo:
    def __init__(self, path: Path) -> None:
        self.path, self.hour = path, 0

    def git(self, *args: str, env: Mapping[str, str] | None = None) -> str:
        done = subprocess.run(
            ["git", "-C", str(self.path), *args],
            capture_output=True,
            text=True,
            env={**os.environ, **(env or {})},
            check=False,
        )
        if done.returncode:
            raise SystemExit(f"git {args}: {done.stderr}")
        return done.stdout

    def commit(self, who: str, message: str, files: Mapping[str, str | None]) -> str:
        for name, text in files.items():
            file = self.path / name
            if text is None:
                file.unlink()
            else:
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message, env=self.who(who))
        return self.git("rev-parse", "HEAD").strip()

    def who(self, name: str) -> dict[str, str]:
        self.hour += 1
        stamp = f"{1_767_225_600 + self.hour * 3600} +0000"  # 2026-01-01, then hour by hour
        return {
            "GIT_AUTHOR_NAME": name,
            "GIT_AUTHOR_EMAIL": PEOPLE[name],
            "GIT_AUTHOR_DATE": stamp,
            "GIT_COMMITTER_NAME": name,
            "GIT_COMMITTER_EMAIL": PEOPLE[name],
            "GIT_COMMITTER_DATE": stamp,
            "GIT_CONFIG_GLOBAL": "/dev/null",
        }


SESSION = """class Session:
    def __init__(self, age):
        self.age = age

    def refresh(self):
        self.age = 0

    def expired(self):
        return self.age > 30
"""
SESSION_TEST = """from src.auth.session import Session


def test_refresh():
    s = Session(9)
    s.refresh()
    assert s.age == 0
"""
TOTALS_TEST = """from src.cart.totals import total


def test_total():
    assert total([1, 2]) == 3
"""
TOTALS = (
    "def total(prices):\n    return sum(prices)\n\n\ndef count(prices):\n    return len(prices)\n"
)


def made_up(folder: Path, others: int) -> Subject:
    """Renames, a deletion, a merged branch, a refactoring, tests alone and empty messages."""
    folder.mkdir()
    repo = Repo(folder)
    repo.git("init", "-q", "-b", "main")

    def noise(part: int) -> None:
        for n in range(others * part // 4, others * (part + 1) // 4):
            who = tuple(PEOPLE)[n % 3]
            text = f"def step_{n % 7}(value):\n    return value + {n}\n"
            repo.commit(
                who,
                f"Update report {n % 40} for case {n}",
                {f"src/reports/report_{n % 40}.py": text},
            )

    add = repo.commit(
        "Ann",
        "feat(auth): add sessions",
        {
            "src/auth/session.py": SESSION,
            "src/legacy.py": "def export():\n    pass\n",
            "src/__init__.py": "",
            "src/auth/__init__.py": "",
            "src/cart/__init__.py": "",
        },
    )
    repo.commit(
        "Ann",
        "test(auth): cover sessions",
        {"tests/test_session.py": SESSION_TEST},
    )
    noise(0)
    totals = repo.commit(
        "Ben",
        "feat(cart): add totals",
        {
            "src/cart/totals.py": TOTALS,
            "tests/test_totals.py": TOTALS_TEST,
        },
    )
    slower = SESSION.replace("self.age = 0\n\n", "self.age = 0\n        self.seen = True\n\n")
    wip = repo.commit("Ben", "wip", {"src/auth/session.py": slower})
    noise(1)
    move = repo.commit(
        "Cem",
        "refactor(cart): move totals into pricing",
        {
            "src/cart/totals.py": None,
            "src/cart/pricing.py": TOTALS,
            "tests/test_totals.py": TOTALS_TEST.replace("totals", "pricing", 1),
        },
    )
    repo.git("checkout", "-q", "-b", "coupons")
    coupon = "def apply(price, code):\n    return price - 5\n"
    first = repo.commit("Ann", "feat(cart): add coupons", {"src/cart/coupons.py": coupon})
    second = repo.commit(
        "Ann",
        "fix(cart): reject expired coupons",
        {
            "src/cart/coupons.py": coupon.replace(
                "price - 5", "price - 5 if code != 'OLD' else price"
            )
        },
    )
    repo.git("checkout", "-q", "main")
    noise(2)
    repo.git(
        "merge", "-q", "--no-ff", "-m", "Merge branch 'coupons'", "coupons", env=repo.who("Ann")
    )
    stuff = repo.commit(
        "Cem",
        "fix stuff",
        {"src/cart/pricing.py": TOTALS.replace("sum(prices)", "round(sum(prices), 2)")},
    )
    gone = repo.commit("Ben", "chore: clean up", {"src/legacy.py": None})
    noise(3)
    repo.commit(
        "Ann",
        "fix(auth): end a session at exactly 30 minutes",
        {"src/auth/session.py": slower.replace("> 30", ">= 30")},
    )
    day = repo.git("log", "-1", "--format=%as", wip).strip()
    # Merges are left out on both sides: they repeat the work of the commits they bring in.
    log = repo.git("log", "--no-merges", "--format=%H %an %as").splitlines()
    ben = {s for s, who, when in map(str.split, log) if who == "Ben" and when == day}
    return Subject(
        "Session.refresh",
        _lines(slower, "Session.refresh"),
        "src/cart/pricing.py",
        "src/auth/session.py",
        "src/legacy.py",
        wip,
        "Ben",
        day,
        day,
        "coupons",
        int(repo.git("rev-list", "--count", "HEAD")),
        {
            "function": {add, wip},
            "file": {totals, move, stuff},
            "deleted": {gone},
            "symbols": {"Session.refresh"},
            "tests": {"tests/test_session.py"},
            "work": {first, second},
            "person": ben,
        },
    )


def _functions(source: str) -> dict[str, list[tuple[int, int]]]:
    """First and last line of every function and method; several if a name is defined again."""
    found: dict[str, list[tuple[int, int]]] = {}

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                first = min([child.lineno, *(d.lineno for d in child.decorator_list)])
                place = first, child.end_lineno or first
                found.setdefault(prefix + child.name, []).append(place)
            elif isinstance(child, ast.ClassDef):
                walk(child, f"{prefix}{child.name}.")
            else:
                walk(child, prefix)

    walk(ast.parse(source), "")
    return found


def _texts(source: str) -> dict[str, str]:
    """The text of every function. A changed comment or a new format is a change, as in git."""
    lines = source.splitlines()
    return {
        name: "\n".join("\n".join(lines[a - 1 : b]) for a, b in places)
        for name, places in _functions(source).items()
    }


def _lines(source: str, name: str) -> str:
    places = _functions(source)[name]
    return f"{places[0][0]},{places[-1][1]}"


def click(folder: Path) -> Subject:
    """Questions whose answers can be worked out from Click's history without ChangePlus."""
    repo, name, file = Repo(folder), "Context.invoke", "src/click/core.py"
    names = (file, "click/core.py", "click.py")
    changed = set()
    before: dict[str, str | None] = {}
    log = repo.git("log", "--no-merges", "--full-history", "--format=%H %P", "--", *names)

    def version(sha: str) -> str | None:
        if sha not in before:
            before[sha] = None
            for path in names:
                if source := _show(repo, sha, path):
                    before[sha] = _texts(source).get(name)
                    break
        return before[sha]

    for line in log.splitlines():
        sha, *parents = line.split()
        if version(sha) != (version(parents[0]) if parents else None):
            changed.add(sha)
    newest = sorted(changed, key=lambda x: int(repo.git("log", "-1", "--format=%at", x)))
    symbols: set[str] = set()
    while not 0 < len(symbols) <= 20:  # a list that a person can read
        commit = newest.pop()
        paths = repo.git("show", "--format=", "--name-only", commit).split()
        symbols = {n for p in paths if p.endswith(".py") for n in _changed(repo, commit, p)}
    follow = repo.git("log", "--follow", "--no-merges", "--format=%H", "--", file).split()
    who, day = repo.git("log", "-1", "--format=%an|%as", commit).strip().split("|")
    everyone = repo.git(
        "log", "--no-merges", "--format=%H|%an|%ad", "--date=format:%Y"
    ).splitlines()
    year = day[:4]
    mine = {s for s, a, w in (x.split("|") for x in everyone) if a == who and w == year}
    return Subject(
        name,
        _lines(repo.git("show", f"HEAD:{file}"), name),
        file,
        file,
        "",
        commit,
        who,
        f"{year}-01-01",
        f"{year}-12-31",
        None,
        int(repo.git("rev-list", "--count", "HEAD")),
        {"function": changed, "file": set(follow), "symbols": symbols, "person": mine},
    )


def _show(repo: Repo, sha: str, path: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo.path), "show", f"{sha}:{path}"],
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    return done.stdout if done.returncode == 0 else ""


def _changed(repo: Repo, sha: str, path: str) -> set[str]:
    old, new = (_texts(_show(repo, ref, path)) for ref in (f"{sha}^", sha))
    return {n for n in old.keys() | new.keys() if old.get(n) != new.get(n)}


# -- the four ways ------------------------------------------------------------------------


class Ways:
    def __init__(self, repo: Path, home: Path, s: Subject) -> None:
        self.repo, self.s, self.sizes = repo, s, dict[str, int]()
        self.env = {
            **os.environ,
            "XDG_CONFIG_HOME": f"{home}/c",
            "XDG_DATA_HOME": f"{home}/d",
            "TZ": "UTC",
            "NO_COLOR": "1",
        }
        self.read = 0

    def run(self, *args: str) -> str:
        done = subprocess.run(
            args, cwd=self.repo, env=self.env, capture_output=True, text=True, check=False
        )
        if done.returncode:
            raise SystemExit(f"{args}: {done.stderr}{done.stdout}")
        self.read = len(done.stdout.encode())
        return done.stdout

    def plus(self, *args: str) -> dict[str, Any]:
        text = self.run(sys.executable, "-m", "changeplus", *args, "--format", "json")
        return dict(json.loads(text)["results"][0])

    def git(self) -> dict[str, Callable[[], Answer]]:
        s, git = self.s, ("git", "--no-pager")
        fmt = ("--no-merges", "--format=%H")

        def symbols() -> Answer:
            # What git itself says: the line behind @@, the nearest one that is not indented.
            text = self.run(*git, "show", "--format=", "-U0", s.commit, "--", "*.py")
            places = [x.split("@@")[2].strip() for x in text.splitlines() if x.startswith("@@")]
            return {
                p.removeprefix("def ").removeprefix("class ").split("(")[0].rstrip(":")
                for p in places
                if p
            }

        module = Path(s.tested_file).with_suffix("").as_posix().replace("/", ".")
        where = s.file if s.function.startswith("Context") else s.tested_file
        return {
            "function": lambda: set(
                self.run(*git, "log", *fmt, "-s", "-L", f"{s.lines}:{where}").split()
            ),
            "file": lambda: set(self.run(*git, "log", *fmt, "--follow", "--", s.file).split()),
            "deleted": lambda: set(
                self.run(*git, "log", *fmt, "--diff-filter=D", "--", s.deleted_file).split()
            ),
            "symbols": symbols,
            "tests": lambda: set(self.run(*git, "grep", "-l", module, "--", "tests").split()),
            "work": lambda: set(self.run(*git, "log", *fmt, "-i", f"--grep={s.topic}").split()),
            "person": lambda: set(
                self.run(
                    *git,
                    "log",
                    *fmt,
                    f"--author={s.author}",
                    f"--since={s.since} 00:00",
                    f"--until={s.until} 23:59:59",
                ).split()
            ),
        }

    def _symbols(self) -> Answer:
        (commit,) = self.plus("changes", self.s.commit)["commits"]
        return {x["name"] for f in commit["files"] for x in f["symbols"] if x["kind"] != "class"}

    def _person(self) -> Answer:
        s = self.s
        found = self.plus("summary", "--author", s.author, "--since", s.since, "--until", s.until)
        return {c["sha"] for c in found["commits"]}

    def _work(self) -> Answer:
        groups = self.plus("activity", "--last", str(self.s.last))["groups"]
        some = min(self.s.truth["work"])
        return {c for g in groups if some in g["commits"] for c in g["commits"]}

    def without_index(self) -> dict[str, Callable[[], Answer]]:
        def function() -> Answer:
            found = self.plus("changes", "--last", str(self.s.last))["commits"]
            return {
                c["sha"]
                for c in found
                for f in c["files"]
                for x in f["symbols"]
                if x["name"] == self.s.function
            }

        def tests() -> Answer:
            (commit,) = self.plus("changes", self.s.commit, "--tests")["commits"]
            return {t["path"] for t in commit["related_tests"]["tests"]}

        ways = {"symbols": self._symbols, "person": self._person, "tests": tests}
        # Both read at most 200 commits at a time, so they cannot search a longer history.
        whole = {"function": function, "work": self._work}
        return ways if self.s.last > 200 else ways | whole

    def with_index(self) -> dict[str, Callable[[], Answer]]:
        def search(where: str, text: str) -> list[dict[str, Any]]:
            found = self.plus("search", "--indexed", "--in", where, "--limit", "1000", text)
            return list(found["commits"])

        def deleted() -> Answer:
            return {
                c["sha"]
                for c in search("files", self.s.deleted_file)
                if any(f["status"] in ("D", "deleted") for f in c["matching_files"])
            }

        return {
            "function": lambda: {
                c["sha"]
                for c in search("symbols", self.s.function)
                if any(x["name"] == self.s.function for x in c["matching_symbols"])
            },
            "file": lambda: {c["sha"] for c in search("files", self.s.file)},
            "deleted": deleted,
        }

    async def tools(self, client: Client, question: str) -> Answer:
        s = self.s

        async def pages(tool: str, key: str, **arguments: object) -> list[dict[str, Any]]:
            found, offset = [], 0
            while True:
                answer = await client.call_tool(tool, {**arguments, "offset": offset})
                if answer.is_error or answer.structured_content is None:
                    raise SystemExit(f"{tool}: {answer.content}")
                self.read += len(json.dumps(answer.structured_content).encode())
                found += answer.structured_content[key]
                if (following := answer.structured_content["next_offset"]) is None:
                    return found
                offset = following

        self.read = 0
        match question:
            case "function":
                where = s.file if s.function.startswith("Context") else s.tested_file
                found = await pages(
                    "get_code_history", "changes", symbol=s.function, file=where, limit=50
                )
                return {c["sha"] for c in found}
            case "file" | "deleted":
                file = s.file if question == "file" else s.deleted_file
                found = await pages("get_code_history", "changes", file=file, limit=50)
                gone = {c["sha"] for c in found if c["file"]["change"] == "deleted"}
                return {c["sha"] for c in found} if question == "file" else gone
            case "symbols":
                files = await pages("get_commit_details", "files", commit=s.commit)
                return {x["name"] for f in files for x in f["symbols"] if x["kind"] != "class"}
            case "tests":
                found = await pages("get_related_tests", "tests", file=s.tested_file)
                return {t["path"] for t in found}
            case "work":
                some = min(s.truth["work"])
                found = await pages("get_related_commits", "related", commit=some)
                return {some} | {c["sha"] for c in found if c["same_group"]}
            case _:
                answer = await client.call_tool(
                    "get_activity_summary", {"author": s.author, "since": s.since, "until": s.until}
                )
                assert answer.structured_content is not None  # noqa: S101
                self.read = len(json.dumps(answer.structured_content).encode())
                return {c["sha"] for c in answer.structured_content["commits"]}


def report(  # noqa: PLR0917
    project: str, way: str, question: str, truth: Answer, got: Answer, times: list[float], read: int
) -> None:
    right = len(truth & got)
    print(
        json.dumps(
            {
                "project": project,
                "way": way,
                "question": question,
                "precision": round(right / len(got), 2) if got else None,
                "recall": round(right / len(truth), 2),
                "answer": len(got),
                "right": len(truth),
                "ms": round(statistics.median(times) * 1000),
                "bytes": read,
            }
        ),
        flush=True,
    )


def measure(project: str, repo: Path, home: Path, s: Subject) -> None:
    ways = Ways(repo, home, s)
    plus = (sys.executable, "-m", "changeplus")
    ways.run(*plus, "init", "--yes", "--code")
    merges = set(ways.run("git", "log", "--merges", "--format=%H").split())
    for way, functions in (("git", ways.git()), ("cli", ways.without_index()), ("index", {})):
        if way == "index":
            for name in ("first index", "nothing new"):
                start = time.perf_counter()
                ways.run(*plus, "index")
                print(
                    json.dumps(
                        {
                            "project": project,
                            "way": name,
                            "commits": s.last,
                            "ms": round((time.perf_counter() - start) * 1000),
                        }
                    ),
                    flush=True,
                )
            functions = ways.with_index()  # noqa: PLW2901
        for question, truth in s.truth.items():
            if question in functions:
                times = []
                for _ in range(AGAIN):
                    start = time.perf_counter()
                    got = functions[question]()
                    times.append(time.perf_counter() - start)
                report(project, way, question, truth, got - merges, times, ways.read)

    async def ask() -> None:
        server = StdioServerParameters(
            command=sys.executable, args=["-m", "changeplus", "mcp"], cwd=repo, env=ways.env
        )
        async with Client(server) as client:
            for question, truth in s.truth.items():
                times = []
                for _ in range(AGAIN):
                    start = time.perf_counter()
                    got = await ways.tools(client, question)
                    times.append(time.perf_counter() - start)
                report(project, "mcp", question, truth, got - merges, times, ways.read)

    anyio.run(ask)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    warnings.simplefilter("ignore", SyntaxWarning)  # old source files
    parser.add_argument("click", type=Path, nargs="?")
    given = parser.parse_args().click
    with tempfile.TemporaryDirectory(prefix="changeplus-compare-") as name:
        work = Path(os.path.realpath(name))
        if given:
            repo = work / "click"
            subprocess.run(
                ["git", "clone", "-q", "--no-hardlinks", str(given), str(repo)], check=True
            )
            measure("click", repo, work / "home", click(repo))
            return
        for project, others in (("small", 0), ("medium", 600)):
            subject = made_up(work / project, others)
            measure(project, work / project, work / f"{project}-home", subject)


if __name__ == "__main__":
    main()

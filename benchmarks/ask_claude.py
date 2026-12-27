"""The same questions to Claude Code: with git, with ChangePlus, and with both to choose from.

    uv run python benchmarks/ask_claude.py WORK_FOLDER [--click CLONE] [--times 2]

Needs Claude Code (``claude``, or its path in ``CLAUDE``), signed in. It uses your Claude account:
about 0.15 dollars a question in December 2026. Your Claude Code settings are not loaded. The
projects, the right answers and ChangePlus's settings are made in WORK_FOLDER, as in compare.py.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from compare import Subject, click, made_up

PLUGIN = Path(__file__).parents[1] / "plugins/claude-code"
GIT = ["Bash(git:*)", "Read", "Grep", "Glob"]


def questions(s: Subject) -> dict[str, str]:
    shas = "the full SHAs of the commits, separated by commas"
    names = "their names, such as `Class.method` or `function`, separated by commas"
    texts = {
        "function": (f"Which commits added or changed the code of `{s.function}`?", shas),
        "file": (f"Which commits changed {s.file}, also under earlier names?", shas),
        "symbols": (f"Which functions and methods did commit {s.commit[:10]} change?", names),
        "tests": (f"Which test files use {s.tested_file}?", "their paths, separated by commas"),
        "work": ("Which commits belong to the work on coupons?", shas),
        "person": (f"Which commits did {s.author} make from {s.since} to {s.until}?", shas),
    }
    return {
        key: f"{text} Leave out merge commits. End your answer with one line: ANSWER: {form}"
        for key, (text, form) in texts.items()
        if key in s.truth and len(s.truth[key]) <= 40
    }


def ask(repo: Path, home: Path, question: str, way: str) -> dict[str, object]:
    tools = ["Skill(changeplus:*)", "mcp__plugin_changeplus_changeplus"]
    allowed = {"git": GIT, "changeplus": tools, "both": GIT + tools}[way]
    command = [
        os.environ.get("CLAUDE", "claude"), "-p", question, "--output-format", "stream-json",
        "--verbose", "--setting-sources", "", "--no-session-persistence", "--max-budget-usd", "1",
        *([] if way == "git" else ["--plugin-dir", str(PLUGIN)]), "--allowedTools", *allowed,
        *(["--disallowedTools", "Bash", "Read", "Grep", "Glob"] if way == "changeplus" else []),
    ]  # fmt: skip
    env = {**os.environ, "TZ": "UTC", "PATH": f"{home}/bin:{os.environ['PATH']}"}
    start = time.perf_counter()
    done = subprocess.run(command, cwd=repo, env=env, stdin=subprocess.DEVNULL, timeout=300,
                          capture_output=True, text=True, check=False)  # fmt: skip
    lines = [json.loads(x) for x in done.stdout.splitlines()]
    used = [
        part["name"].rpartition("__")[2]
        for x in lines if x["type"] == "assistant"
        for part in x["message"]["content"] if part["type"] == "tool_use"
    ]  # fmt: skip
    result = lines[-1]
    use = result["usage"]
    return {
        "text": str(result.get("result"))[-3000:], "used": used,
        "seconds": round(time.perf_counter() - start, 1),
        "turns": result["num_turns"], "dollars": round(result["total_cost_usd"], 3),
        "tokens_in": use["input_tokens"] + use["cache_creation_input_tokens"]
        + use["cache_read_input_tokens"], "tokens_out": use["output_tokens"],
        "denied": len(result.get("permission_denials", [])),
    }  # fmt: skip


def score(text: str, truth: set[str]) -> tuple[float, float]:
    line = next((x for x in reversed(text.splitlines()) if "ANSWER:" in x), "")
    parts = re.split(r"[,\s]+", line.partition("ANSWER:")[2].replace("*", ""))
    given = {p.strip("`.()") for p in parts} - {""}
    right = {t for t in truth for g in given if t == g or (len(g) >= 7 and t.startswith(g))}
    return (round(len(right) / len(given), 2) if given else 0.0, round(len(right) / len(truth), 2))


def prepare(repo: Path, home: Path) -> None:
    (home / "bin").mkdir(parents=True)
    program = home / "bin/changeplus"
    program.write_text(
        f"#!/bin/sh\nexport XDG_CONFIG_HOME='{home}/c' XDG_DATA_HOME='{home}/d'\n"
        f"exec '{sys.executable}' -m changeplus \"$@\"\n"
    )
    program.chmod(0o755)
    for args in (["init", "--yes", "--code"], ["index"]):
        subprocess.run([str(program), *args], cwd=repo, check=True, capture_output=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    warnings.simplefilter("ignore", SyntaxWarning)  # old source files
    parser.add_argument("work", type=Path)
    parser.add_argument("--click", type=Path)
    parser.add_argument("--times", type=int, default=2)
    parser.add_argument("--only", help="One of the two projects: medium or click.")
    parser.add_argument("--question", help="Only this one, such as function.")
    parser.add_argument("--ways", default="git,changeplus,both")
    given = parser.parse_args()
    given.work.mkdir(parents=True)
    work = given.work.resolve()
    subjects = {}
    if given.only != "click":
        subjects["medium"] = made_up(work / "medium", 600)
    if given.click and given.only != "medium":
        clone = ["git", "clone", "-q", "--no-hardlinks", str(given.click), str(work / "click")]
        subprocess.run(clone, check=True)
        subjects["click"] = click(work / "click")
    for name in subjects:
        prepare(work / name, work / f"{name}-home")

    def one(job: tuple[str, str, str, str]) -> None:
        name, key, text, way = job
        answer = ask(work / name, work / f"{name}-home", text, way)
        precision, recall = score(str(answer["text"]), set(subjects[name].truth[key]))
        line = {"project": name, "question": key, "way": way}
        print(json.dumps({**line, "precision": precision, "recall": recall, **answer}), flush=True)

    jobs = [
        (name, key, text, way)
        for _ in range(given.times)
        for name, s in subjects.items()
        for key, text in questions(s).items()
        if given.question in (None, key)
        for way in given.ways.split(",")
    ]
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(one, jobs))


if __name__ == "__main__":
    main()

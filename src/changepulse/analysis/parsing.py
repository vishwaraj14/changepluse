"""Running the parser process and reading its answers."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from changepulse.analysis import worker
from changepulse.analysis.references import Import, References
from changepulse.analysis.syntax import GRAMMARS, Parsed, Symbol

_SECONDS = 30.0
_BATCH_FILES = 100
_BATCH_BYTES = 4 * 1024 * 1024
_GIVE_UP_AFTER = 3


@dataclass(frozen=True, slots=True)
class Source:
    language: str
    content: bytes
    references: bool = False


def parser_installed() -> bool:
    """Whether the packages of the ``code-intelligence`` extra are there."""
    modules = {"tree_sitter", *(g.module for g in GRAMMARS.values())}
    return all(importlib.util.find_spec(name) is not None for name in modules)


def parse_all(sources: Sequence[Source], *, seconds: float = _SECONDS) -> list[Parsed | str]:
    """One answer for each source, in order: what it contains, or why that is unknown.

    When the process dies or hangs, the file it was working on is tried once more by itself.
    After several such files the rest are not tried.
    """
    answers: list[Parsed | str] = []
    failures = 0
    while len(answers) < len(sources):
        rest = sources[len(answers) :]
        if failures >= _GIVE_UP_AFTER:
            return answers + ["parser_gave_up"] * len(rest)
        batch, size = [rest[0]], len(rest[0].content)
        for source in rest[1:_BATCH_FILES]:
            size += len(source.content)
            if size > _BATCH_BYTES:
                break
            batch.append(source)
        got = _run(batch, seconds)
        answers += got
        if not got:  # the first file of a new process is to blame
            answers.append("parser_failed")
            failures += 1
    return answers


def _run(batch: Sequence[Source], seconds: float) -> list[Parsed | str]:
    """Answers up to the first file that ended the process."""
    data = b"".join(
        json.dumps({"language": s.language, "size": len(s.content), "references": s.references})
        .encode() + b"\n" + s.content
        for s in batch
    )
    path = json.dumps([p for p in sys.path if Path(p).is_absolute()])
    try:
        done = subprocess.run(  # noqa: S603 - this Python and a file of this package
            [sys.executable, "-I", "-S", "-B", worker.__file__, path], input=data, env={},
            cwd=Path(worker.__file__).anchor, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            timeout=seconds, check=False,
        )  # fmt: skip
        output = done.stdout
    except subprocess.TimeoutExpired as exc:
        output = exc.output or b""
    except OSError:
        return []
    lines = output.split(b"\n")[:-1]  # the last one is empty or was cut off
    return [_answer(line) for line in lines[: len(batch)]]


def _answer(line: bytes) -> Parsed | str:
    try:
        data = json.loads(line)
        if "failed" in data:
            return str(data["failed"])
        return Parsed(tuple(Symbol(*s) for s in data["symbols"]), bool(data["errors"]),
                      _references(data.get("references")))  # fmt: skip
    except (ValueError, TypeError, KeyError):
        return "parser_failed"


def _pairs(data: dict[str, list[list[Any]]]) -> dict[str, list[tuple[int, str]]]:
    return {name: [(line, text) for line, text in found] for name, found in data.items()}


def _references(data: dict[str, Any] | None) -> References | None:
    if data is None:
        return None
    return References(
        [Import(**i) for i in data["imports"]], [(m, n) for m, n in data["stars"]],
        data["uses"], _pairs(data["attributes"]), _pairs(data["bindings"]), data["default"],
    )  # fmt: skip

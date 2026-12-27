"""The Codex and Cursor examples, started as a real process the way those apps start them."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client, StdioServerParameters
from mcp.types import CallToolResult

from changeplus.config.paths import Paths
from changeplus.core.daily import DailyRequest, run_daily
from changeplus.core.indexing import refresh_index
from tests.security.conftest import Lab, allow

ROOT = Path(__file__).parents[2]
CODEX = tomllib.loads((ROOT / "examples/codex/.codex/config.toml").read_text())
CURSOR = json.loads((ROOT / "examples/cursor/.cursor/mcp.json").read_text())
RULE = (ROOT / "examples/cursor/.cursor/rules/changeplus.mdc").read_text()
SKILL = (ROOT / ".agents/skills/changeplus-daily-summary/SKILL.md").read_text()
CLAUDE_SKILL = (ROOT / "plugins/claude-code/skills/daily-summary/SKILL.md").read_text()
DAILY = {"get_activity_summary", "list_recent_activity", "get_daily_report"}
READ_ONLY = DAILY | {
    "get_index_status", "get_repository_overview", "search_history", "get_commit_details",
    "get_code_history", "get_related_tests", "get_related_commits", "get_related_files",
    "list_feature_groups",
}  # fmt: skip
PLACEHOLDER = "/absolute/path/to/your/project"

codex = CODEX["mcp_servers"]["changeplus"]
cursor = CURSOR["mcpServers"]["changeplus"]


Call = tuple[str, dict[str, Any]]


class Host:
    """Starts ``changeplus mcp`` with an example's arguments and its own home folder."""

    def __init__(self, lab: Lab) -> None:
        self.lab, self.home = lab, lab.tmp / "host-home"
        self.paths = Paths(
            self.home / ".config/changeplus", self.home / ".local/share/changeplus"
        )
        self.env = {"HOME": str(self.home), "PATH": str(lab.git_path.parent), "TZ": "UTC"}

    def __call__(
        self, args: Sequence[str], cwd: Path, *calls: Call
    ) -> tuple[set[str], list[CallToolResult]]:
        server = StdioServerParameters(
            command=sys.executable, args=["-m", "changeplus", *args], cwd=cwd,
            env=self.env,
        )  # fmt: skip

        async def go() -> tuple[set[str], list[CallToolResult]]:
            with anyio.fail_after(30):
                async with Client(server) as client:
                    tools = {t.name for t in (await client.list_tools()).tools}
                    return tools, [await client.call_tool(name, a) for name, a in calls]

        return anyio.run(go)

    def refusal(self, args: Sequence[str], cwd: Path) -> str:
        """The error of a server that does not start."""
        done = subprocess.run(
            [sys.executable, "-m", "changeplus", *args], cwd=cwd, env=self.env, text=True,
            stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False,
        )  # fmt: skip
        assert done.returncode != 0
        assert done.stdout == ""
        return done.stderr


@pytest.fixture
def host(lab: Lab) -> Host:
    return Host(lab)


def cursor_args(project: Path) -> list[str]:
    return [a.replace(PLACEHOLDER, str(project)) for a in cursor["args"]]


def data(result: CallToolResult) -> dict[str, Any]:
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return dict(result.structured_content)


@pytest.mark.parametrize("app", ["codex", "cursor"])
def test_the_daily_tools_answer_with_real_commits(lab: Lab, host: Host, app: str) -> None:
    repo = lab.repo("my-app")
    allow(host.paths, repo)
    run_daily(DailyRequest(repo), paths=host.paths, git=lab.git_path)
    # Codex starts the server in the project; for Cursor only the path in the file counts.
    args, cwd = (codex["args"], repo) if app == "codex" else (cursor_args(repo), lab.tmp)
    tools, answers = host(
        args, cwd, ("get_activity_summary", {"since": "2026-12-01", "until": "2026-12-01"}),
        ("list_recent_activity", {"count": 2}), ("get_daily_report", {}),
    )  # fmt: skip
    assert tools == READ_ONLY
    period, recent, reports = map(data, answers)
    history = lab.shas(repo)[::-1]
    assert [c["sha"] for c in period["commits"]] == history
    assert [c["sha"] for c in recent["commits"]] == history[-2:]
    assert [c["sha"] for c in reports["reports"][0]["commits"]] == history
    assert {period["repository"], recent["repository"]} == {"my-app"}


def test_the_index_is_used_but_not_made(lab: Lab, host: Host) -> None:
    """Over standard input and output, as an assistant does it."""
    repo = lab.repo("my-app")
    allow(host.paths, repo)
    asked: tuple[Call, ...] = (
        ("get_index_status", {}), ("search_history", {"text": "c"}),
        ("get_commit_details", {"commit": "HEAD"}),
    )  # fmt: skip
    _, (status, *refused) = host(codex["args"], repo, *asked)
    assert data(status)["indexed"] is False
    assert all(r.is_error and "changeplus index" in str(r.content) for r in refused)
    refresh_index(repo, paths=host.paths, git=lab.git_path)
    _, (status, found, details) = host(codex["args"], repo, *asked)
    assert data(status)["branches"][0]["up_to_date"]
    assert data(found)["index"]["indexed_commits"] == len(lab.shas(repo))
    assert data(details)["commit"]["sha"] == lab.shas(repo)[0]


def test_codex_uses_the_repository_of_the_working_folder(lab: Lab, host: Host) -> None:
    repo, other = lab.repo("one"), lab.repo("two")
    allow(host.paths, repo)
    inside = repo / "src/deep"
    inside.mkdir(parents=True)
    ask: Call = ("list_recent_activity", {"count": 1})
    _, (answer, named) = host(
        codex["args"], inside, ask, ("list_recent_activity", {"repository": str(other)})
    )
    assert data(answer)["repository"] == "one"
    assert named.is_error
    assert "not available here" in str(named.content)
    _, (refused,) = host(codex["args"], other, ask)
    assert refused.is_error
    assert "setup_required" in str(refused.content)
    _, (nowhere,) = host(codex["args"], lab.tmp, ask)
    assert nowhere.is_error


def test_cursor_stays_with_the_project_in_its_file(lab: Lab, host: Host) -> None:
    allowed, project = lab.repo("allowed"), lab.repo("project")
    allow(host.paths, allowed)
    ask: Call = ("list_recent_activity", {"count": 1})
    # Even when it is started inside a repository that is allowed.
    _, (refused, named) = host(
        cursor_args(project), allowed, ask, ("list_recent_activity", {"repository": "allowed"})
    )
    assert "setup_required" in str(refused.content)
    assert "not available here" in str(named.content)


@pytest.mark.parametrize("folder", ["${workspaceFolder}", PLACEHOLDER, "missing/x", "file.txt"])
def test_a_wrong_project_folder_never_reaches_another_repository(
    lab: Lab, host: Host, folder: str
) -> None:
    repo = lab.repo()
    allow(host.paths, repo)
    assert "is not a folder" in host.refusal(["mcp", "--repo", folder], repo)


def test_release_tools_do_not_exist_for_these_apps(lab: Lab, host: Host) -> None:
    repo = lab.repo()
    allow(host.paths, repo)
    for args in (codex["args"], cursor_args(repo)):
        assert "--release-host" not in args
        run_id = "20261203T090000Z-00000000"
        _, answers = host(args, repo, ("get_release_evidence", {"run_id": run_id}),
                          ("save_release_draft", {"run_id": run_id, "wording": {}}))  # fmt: skip
        for answer in answers:
            assert answer.is_error
            assert "Unknown tool" in str(answer.content)
    for app in ("codex", "cursor"):  # not tested yet, so the server does not start for them
        assert "Invalid value" in host.refusal(["mcp", "--release-host", app], repo)


def test_example_files() -> None:
    assert set(codex["enabled_tools"]) == READ_ONLY
    assert codex["args"] == ["mcp"]
    assert cursor["args"] == ["mcp", "--repo", PLACEHOLDER]
    assert codex["command"] == cursor["command"]
    assert Path(codex["command"]).is_absolute()
    # The files are for everyone: no path of the person who wrote them.
    for text in (json.dumps([CODEX, CURSOR]), RULE, SKILL):
        assert not re.search(r"/(home|Users)/", text)
    # Nothing here lets a tool run without the app's own approval.
    assert set(codex) == {"command", "args", "enabled_tools"}
    assert set(cursor) == {"type", "command", "args"}
    assert "alwaysApply: false" in RULE
    named = r"`((?:get|list|save|search)_\w+)`"
    assert set(re.findall(named, RULE)) == READ_ONLY
    assert set(re.findall(named, SKILL)) == DAILY


def test_shared_skill_is_the_claude_code_skill() -> None:
    assert SKILL.startswith("---\nname: changeplus-daily-summary\ndescription: ")
    assert SKILL.split("---\n", 2)[2] == CLAUDE_SKILL.split("---\n", 2)[2]
    assert "claude" not in SKILL.casefold()

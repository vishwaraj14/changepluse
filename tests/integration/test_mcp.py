"""The MCP server through the SDK's own client: evidence, limits and refusals."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp import Client
from mcp.types import CallToolResult, TextContent

from changeplus.core.daily import DailyRequest, run_daily
from changeplus.core.release_model import ReleaseHost
from changeplus.mcp.server import build_server
from tests.integration.test_collect import commit
from tests.security.conftest import Lab, allow

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
TOOLS = {"get_activity_summary", "list_recent_activity", "get_daily_report"}
INDEX_TOOLS = {
    "get_index_status", "get_repository_overview", "search_history", "get_commit_details",
    "get_code_history", "get_related_tests", "get_related_commits", "get_related_files",
    "list_feature_groups",
}  # fmt: skip
RELEASE_TOOLS = {"get_release_evidence", "save_release_draft"}
PLUGIN = Path(__file__).parents[2] / "plugins/claude-code"


@pytest.fixture(autouse=True)
def _utc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TZ", "UTC")


def call(lab: Lab, repos: list[Path], tool: str, **arguments: object) -> CallToolResult:
    server = build_server(repos, paths=lab.paths, git=lab.git_path, clock=lambda: NOW)

    async def go() -> CallToolResult:
        async with Client(server, raise_exceptions=True) as client:
            return await client.call_tool(tool, dict(arguments))

    return anyio.run(go)


def good(lab: Lab, repo: Path, tool: str, **arguments: object) -> dict[str, Any]:
    result = call(lab, [repo], tool, **arguments)
    assert not result.is_error, result.content
    assert result.structured_content is not None
    return dict(result.structured_content)


def refused(lab: Lab, repos: list[Path], tool: str, **arguments: object) -> str:
    result = call(lab, repos, tool, **arguments)
    assert result.is_error
    assert isinstance(result.content[0], TextContent)
    return result.content[0].text


def shas(data: dict[str, Any]) -> list[str]:
    return [c["sha"] for c in data["commits"]]


@pytest.mark.parametrize("host", [None, ReleaseHost.CLAUDE_CODE])
def test_only_one_tool_writes(lab: Lab, host: ReleaseHost | None) -> None:
    server = build_server([lab.repo()], paths=lab.paths, git=lab.git_path, release_host=host)

    async def go() -> None:
        async with Client(server) as client:
            tools = (await client.list_tools()).tools
            expected = TOOLS | INDEX_TOOLS | (RELEASE_TOOLS if host else set())
            assert {t.name for t in tools} == expected
            for tool in tools:
                assert tool.annotations is not None
                assert tool.annotations.read_only_hint is (tool.name != "save_release_draft")
                assert not {"path", "command", "args"} & set(tool.input_schema["properties"])
            assert not (await client.list_resources()).resources
            assert not (await client.list_prompts()).prompts

    anyio.run(go)


def test_answers_match_git(lab: Lab, snapshot: Callable[[Path], object]) -> None:
    repo = lab.repo()
    allow(lab.paths, repo)
    old = lab.shas(repo)
    commit(lab, repo, "by ben", GIT_AUTHOR_NAME="Ben", GIT_AUTHOR_EMAIL="b@example.invalid")
    all_shas = lab.shas(repo)[::-1]
    before = snapshot(repo)

    today = good(lab, repo, "get_activity_summary")
    assert shas(today) == all_shas
    assert today["totals"]["commits"] == 4
    assert today["commits_by_author"] == {"Ada": 3, "Ben": 1}
    assert today["selection"] == {"type": "dates", "since": "2026-12-01", "until": "2026-12-01"}
    assert shas(good(lab, repo, "get_activity_summary", author="ben")) == all_shas[-1:]
    november = good(lab, repo, "get_activity_summary", since="2026-11-01", until="2026-11-30")
    assert shas(november) == []
    between = good(lab, repo, "get_activity_summary", from_commit=old[1], to_commit="HEAD")
    assert shas(between) == all_shas[2:]
    assert between["selection"]["from_is_included"] is False
    recent = good(lab, repo, "list_recent_activity", count=2)
    assert shas(recent) == all_shas[-2:]
    assert "files" in recent["commits"][0]
    assert snapshot(repo) == before


def test_daily_report_is_read_and_never_made(lab: Lab) -> None:
    repo = lab.repo()
    allow(lab.paths, repo)
    assert "report_not_found" in refused(lab, [repo], "get_daily_report")
    assert not lab.paths.database_file.exists()
    run = run_daily(DailyRequest(repo), paths=lab.paths, git=lab.git_path, clock=lambda: NOW)
    reports = good(lab, repo, "get_daily_report", report_date="2026-12-01")["reports"]
    assert [r["id"] for r in reports] == [run.run_id]
    assert shas(reports[0]) == lab.shas(repo)[::-1]
    assert "report_not_found" in refused(lab, [repo], "get_daily_report", report_date="2026-12-02")


def test_two_locks(lab: Lab) -> None:
    mine, other = lab.repo("mine"), lab.repo("other")
    for tool in sorted(TOOLS):
        assert "setup_required" in refused(lab, [mine], tool)
    allow(lab.paths, other)  # allowed by the user, but not served here
    for name in ("other", str(other), "../other", "/etc", f"{mine}/../other", ""):
        text = refused(lab, [mine], "list_recent_activity", repository=name)
        assert "not available here" in text
        assert "available: mine" in text
    # Served and allowed, by name and by path.
    for name in ("other", str(other)):
        assert not call(lab, [mine, other], "list_recent_activity", repository=name).is_error


def test_access_can_be_withdrawn_while_running(lab: Lab) -> None:
    repo = lab.repo()
    allow(lab.paths, repo)
    server = build_server([repo], paths=lab.paths, git=lab.git_path)

    async def go() -> None:
        async with Client(server) as client:
            assert not (await client.call_tool("list_recent_activity", {})).is_error
            lab.paths.permissions_file.unlink()
            assert (await client.call_tool("list_recent_activity", {})).is_error

    anyio.run(go)


@pytest.mark.parametrize(
    "arguments",
    [{"since": "yesterday"}, {"since": "2026-13-01"}, {"max_commits": 0}, {"max_commits": 9999},
     {"from_commit": "--output=/tmp/x"}, {"from_commit": "HEAD:a.txt"}, {"to_commit": "HEAD"},
     {"from_commit": "HEAD", "since": "2026-12-01"}, {"from_commit": "x" * 300}],
)  # fmt: skip
def test_bad_arguments(lab: Lab, arguments: dict[str, object]) -> None:
    repo = lab.repo()
    allow(lab.paths, repo)
    assert "Traceback" not in refused(lab, [repo], "get_activity_summary", **arguments)


def test_output_is_bounded_and_says_what_is_missing(lab: Lab) -> None:
    repo = lab.repo()
    allow(lab.paths, repo)
    for number in range(25):
        (repo / f"f{number}").write_text("x\n")
    big = commit(lab, repo, "many files")
    data = good(lab, repo, "get_activity_summary", max_commits=1)
    assert shas(data) == [big]
    assert data["commits_omitted"] == 3
    assert data["totals"]["commits"] == 4
    newest = good(lab, repo, "list_recent_activity", count=1)["commits"][0]
    assert (len(newest["files"]), newest["files_omitted"], newest["files_changed"]) == (20, 5, 25)


def test_no_source_emails_bodies_or_secrets(lab: Lab) -> None:
    repo = lab.repo()
    allow(lab.paths, repo)
    token = "ghp_" + "Q7" * 18
    (repo / "code.py").write_text("SOURCE_MARKER = 1\n")
    commit(lab, repo, f"subject {token}\n\nBODY_MARKER")
    run_daily(DailyRequest(repo), paths=lab.paths, git=lab.git_path, clock=lambda: NOW)
    for tool in sorted(TOOLS):
        text = json.dumps(good(lab, repo, tool))
        assert "[REDACTED:github-token]" in text
        for hidden in (token, "SOURCE_MARKER", "BODY_MARKER", "@example.invalid", str(lab.tmp)):
            assert hidden not in text, (tool, hidden)


def test_plugin_matches_the_server() -> None:
    skill = (PLUGIN / "skills/daily-summary/SKILL.md").read_text()
    assert set(re.findall(r"mcp__plugin_changeplus_changeplus__(\w+)", skill)) == TOOLS
    assert set(re.findall(r"`((?:get|list)_\w+)`", skill)) <= TOOLS
    history = (PLUGIN / "skills/repository-history/SKILL.md").read_text()
    assert set(re.findall(r"mcp__plugin_changeplus_changeplus__(\w+)", history)) == INDEX_TOOLS
    assert set(re.findall(r"`((?:get|list|search)_\w+)`", history)) == INDEX_TOOLS
    release = (PLUGIN / "skills/release-notes/SKILL.md").read_text()
    tools = set(re.findall(r"mcp__plugin_changeplus_changeplus__(\w+)", release))
    assert tools == RELEASE_TOOLS
    config = json.loads((PLUGIN / ".mcp.json").read_text())["mcpServers"]["changeplus"]
    assert config["args"][0] == "mcp"
    assert config["args"][-2:] == ["--release-host", ReleaseHost.CLAUDE_CODE.value]
    assert json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text())["name"] == "changeplus"

"""Standup updates and search results: what git recorded. Nothing is guessed."""

from __future__ import annotations

from datetime import date

from changepulse.core.dates import format_utc
from changepulse.core.history import SearchResult
from changepulse.core.summary import Standup
from changepulse.models import Commit
from changepulse.reports.snapshot import SCHEMA_VERSION, escape

_PATHS_SHOWN = 5
_BLOCKERS = "Git does not record blockers or plans. Add them yourself."


def _day_name(day: date) -> str:
    return f"{day:%A}, {day.isoformat()}"


def _lines(standup: Standup, commits: list[Commit], empty: str) -> list[str]:
    work = [c for c in commits if not c.is_merge]
    lines = []
    for commit in work:
        who = "" if standup.author else f" ({escape(commit.author.name) or 'unknown author'})"
        subject = escape(commit.subject) or "(no commit message)"
        lines.append(f"- {subject}{who} `{commit.sha[:10]}`")
    merges = len(commits) - len(work)
    if merges:
        lines.append(f"- and {merges} merge{'s' if merges > 1 else ''}")
    return lines or [empty]


def standup_markdown(standup: Standup) -> str:
    snapshot = standup.snapshot
    who = escape(standup.author) if standup.author else "all authors"
    lines = [f"# Standup: {escape(snapshot.repository)}", "",
             f"{_day_name(standup.day)} · {who} · {escape(snapshot.ref)}", ""]  # fmt: skip
    if standup.previous_day is None:
        lines += ["## Before", "", "No commits in the 7 days before."]
    else:
        lines += [f"## {_day_name(standup.previous_day)}", "",
                  *_lines(standup, standup.commits(standup.previous_day), "")]  # fmt: skip
    lines += ["", f"## {_day_name(standup.day)}", "",
              *_lines(standup, standup.commits(standup.day), "No commits yet."),
              "", "## Blockers and next steps", "", _BLOCKERS]  # fmt: skip
    if snapshot.warnings:
        lines += ["", "## Please note", "", *(f"- {w.message}" for w in snapshot.warnings)]
    return "\n".join(lines) + "\n"


def standup_dict(standup: Standup) -> dict[str, object]:
    def brief(day: date | None) -> list[dict[str, object]]:
        return [
            {"sha": c.sha, "subject": c.subject, "author": c.author.name, "merge": c.is_merge}
            for c in standup.commits(day)
        ]

    previous = standup.previous_day
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "standup",
        "repository": standup.snapshot.repository,
        "ref": standup.snapshot.ref,
        "author": standup.author,
        "timezone": standup.snapshot.zone.key,
        "previous": {"date": previous.isoformat() if previous else None,
                     "commits": brief(previous) if previous else []},
        "current": {"date": standup.day.isoformat(), "commits": brief(standup.day)},
        "blockers": None,
        "warnings": [{"code": w.code, "message": w.message} for w in standup.snapshot.warnings],
    }  # fmt: skip


def search_markdown(result: SearchResult) -> str:
    lines = [f"# Search: {escape(result.repository)}", ""]
    for found in result.found:
        gone = "" if found.on_branch else " · no longer on a branch"
        lines += [f"- **{escape(found.subject) or '(no commit message)'}**",
                  f"  `{found.sha[:10]}` · {escape(found.author) or 'unknown author'} · "
                  f"{found.author_date:%Y-%m-%d} UTC{gone}"]  # fmt: skip
        lines += [f"    - {escape(path)}" for path in found.matching_paths[:_PATHS_SHOWN]]
    if not result.found:
        lines.append("No stored commit matches.")
    lines += ["", f"Searched the {result.stored_commits} commits that daily reports have stored."]
    return "\n".join(lines) + "\n"


def search_dict(result: SearchResult) -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "search",
        "repository": result.repository,
        "stored_commits": result.stored_commits,
        "commits": [
            {"sha": f.sha, "subject": f.subject, "author": f.author,
             "author_date": format_utc(f.author_date), "matching_paths": list(f.matching_paths),
             "on_branch": f.on_branch}
            for f in result.found
        ],
    }  # fmt: skip

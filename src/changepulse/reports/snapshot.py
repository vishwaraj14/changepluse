"""The deterministic report: what changed, as recorded by git.

No categories, no judgement and no AI. The same input always gives the same bytes.
Emails and commit bodies are left out.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from changepulse import __version__
from changepulse.core.dates import activity_label, format_utc, offset_text
from changepulse.models import (
    ActivityDateField,
    CollectionWarning,
    Commit,
    FileChange,
    FileStatus,
    GitTimestamp,
    IncompleteReason,
    ReportMode,
)
from changepulse.reports.persist import to_json
from changepulse.security.redact import visible

SCHEMA_VERSION = "1.0"
_FILES_SHOWN = 15
_TOP_FILES = 10
_STATUS_WORDS = {
    FileStatus.ADDED: "added", FileStatus.COPIED: "copied", FileStatus.DELETED: "deleted",
    FileStatus.MODIFIED: "modified", FileStatus.RENAMED: "renamed",
    FileStatus.TYPE_CHANGED: "type changed", FileStatus.UNMERGED: "unmerged",
    FileStatus.UNKNOWN: "unknown",
}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Selection:
    """How the commits of a summary were chosen: in words, and as data for JSON."""

    text: str
    details: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Everything the report shows. ``selection`` is set for summaries, not daily reports."""

    repository: str
    ref: str
    mode: ReportMode
    day: date
    zone: ZoneInfo
    activity_field: ActivityDateField
    generated_at: datetime
    from_sha: str | None
    to_sha: str | None
    commits: tuple[Commit, ...]
    file_changes: tuple[FileChange, ...]
    late: frozenset[str] = frozenset()
    labels: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    clock_skew: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    warnings: tuple[CollectionWarning, ...] = ()
    selection: Selection | None = None

    def files_by_commit(self) -> dict[str, list[FileChange]]:
        grouped: dict[str, list[FileChange]] = defaultdict(list)
        for change in self.file_changes:
            grouped[change.sha].append(change)
        return grouped


@dataclass(frozen=True, slots=True)
class Totals:
    """Line and file totals leave merges out, because their changes are already counted."""

    commits: int
    merges: int
    authors: int
    files: int
    insertions: int
    deletions: int
    complete: bool


def totals(snapshot: Snapshot) -> Totals:
    merges = {c.sha for c in snapshot.commits if c.is_merge}
    counted = [f for f in snapshot.file_changes if f.sha not in merges]
    return Totals(
        commits=len(snapshot.commits),
        merges=len(merges),
        authors=len({(c.author.name, c.author.email) for c in snapshot.commits}),
        files=len({f.path_bytes for f in counted}),
        insertions=sum(f.insertions or 0 for f in counted),
        deletions=sum(f.deletions or 0 for f in counted),
        complete=not any(c.incomplete for c in snapshot.commits),
    )


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------


def _when(stamp: GitTimestamp) -> dict[str, str]:
    return {"utc": format_utc(stamp.utc), "recorded_offset": offset_text(stamp.offset_minutes)}


def _file_json(change: FileChange) -> dict[str, object]:
    return {
        "path": change.path_display,
        "old_path": change.old_path_bytes.decode("utf-8", "backslashreplace")
        if change.old_path_bytes is not None
        else None,
        "status": _STATUS_WORDS[change.status],
        "insertions": change.insertions,
        "deletions": change.deletions,
        "binary": change.is_binary,
        "line_counts_known": change.stats_reliable,
    }


def as_dict(snapshot: Snapshot) -> dict[str, object]:
    files, total = snapshot.files_by_commit(), totals(snapshot)
    chosen: dict[str, object] = (
        {"kind": "daily", "mode": snapshot.mode.value} if snapshot.selection is None
        else {"kind": "summary", "selection": dict(snapshot.selection.details)}
    )  # fmt: skip
    return {
        "schema_version": SCHEMA_VERSION,
        "generator": {"name": "changepulse", "version": __version__},
        **chosen,
        "repository": visible(snapshot.repository),
        "ref": visible(snapshot.ref),
        "date": snapshot.day.isoformat(),
        "timezone": snapshot.zone.key,
        "dates_shown": activity_label(snapshot.activity_field),
        "generated_at": format_utc(snapshot.generated_at),
        "range": {"after": snapshot.from_sha, "up_to": snapshot.to_sha},
        "totals": {
            "commits": total.commits, "merges": total.merges, "authors": total.authors,
            "files_changed": total.files, "insertions": total.insertions,
            "deletions": total.deletions, "complete": total.complete,
        },
        "warnings": [
            {"code": w.code, "message": w.message, "details": w.details}
            for w in snapshot.warnings
        ],
        "commits": [
            {
                "sha": c.sha,
                "parents": list(c.parents),
                "merge": c.is_merge,
                "refs": [visible(label) for label in snapshot.labels.get(c.sha, ())],
                "subject": c.subject,
                "author": c.author.name,
                "author_date": _when(c.author_date),
                "committer": c.committer.name,
                "committer_date": _when(c.committer_date),
                "arrived_late": c.sha in snapshot.late,
                "clock_skew": list(snapshot.clock_skew.get(c.sha, ())),
                "incomplete": [reason.value for reason in c.incomplete],
                "files": [_file_json(f) for f in files.get(c.sha, [])],
            }
            for c in snapshot.commits
        ],
    }  # fmt: skip


def render_json(snapshot: Snapshot) -> bytes:
    return to_json(as_dict(snapshot))


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------

# Only what Markdown would read as formatting, so that "feat(cart)!: add my_file" stays as it is.
# Parentheses and "!" matter only next to brackets, which are escaped. "_" inside a word, and "#"
# and ">" inside a line, mean nothing. "-" and "+" only matter at the start of a line, where
# untrusted text is never placed.
_MARKDOWN = re.compile(r"[\\`*\[\]|~]|(?<![^\W_])_|_(?![^\W_])|^[#>]|#(?=#*\s*$)")
_HTML = re.compile(r"&(?=#?\w+;)|<(?=[A-Za-z/!?])")


def escape(text: str) -> str:
    """Show untrusted text literally: no Markdown, no HTML, no hidden characters."""
    text = _MARKDOWN.sub(r"\\\g<0>", visible(text))
    return _HTML.sub(lambda found: "&amp;" if found[0] == "&" else "&lt;", text)


def _counts(insertions: int, deletions: int) -> str:
    return f"+{insertions} -{deletions}"


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _local(stamp: GitTimestamp, zone: ZoneInfo) -> str:
    try:
        return stamp.utc.astimezone(zone).strftime("%Y-%m-%d %H:%M")
    except OverflowError:  # a recorded date at the very edge of what can be represented
        return stamp.utc.replace(tzinfo=timezone(timedelta(0))).isoformat()


def _file_line(change: FileChange) -> str:
    name = escape(change.path_display)
    if change.old_path_bytes is not None:
        old = change.old_path_bytes.decode("utf-8", "backslashreplace")
        name = f"{escape(old)} → {name}"
    if not change.stats_reliable:
        detail = "line counts unknown"
    elif change.is_binary:
        detail = "binary"
    else:
        detail = _counts(change.insertions or 0, change.deletions or 0)
    return f"    - {_STATUS_WORDS[change.status]}: {name} ({detail})"


def commit_lines(snapshot: Snapshot, commit: Commit, files: Sequence[FileChange]) -> list[str]:
    when = commit.activity_date(snapshot.activity_field)
    facts = [f"`{commit.sha[:10]}`", escape(commit.author.name) or "unknown author",
             _local(when, snapshot.zone)]  # fmt: skip
    if commit.is_merge:
        facts.append(f"merge of {len(commit.parents)} parents, compared with the first")
    unknown = {IncompleteReason.SHALLOW_BOUNDARY, IncompleteReason.FILE_LIST_MISSING}
    if unknown & set(commit.incomplete):
        facts.append("**changed files unknown**")
    elif commit.incomplete:
        facts.append(f"{_plural(len(files), 'file')}, **line counts unknown**")
    else:
        added, removed = (sum(getattr(f, n) or 0 for f in files) for n in
                          ("insertions", "deletions"))  # fmt: skip
        facts.append(f"{_plural(len(files), 'file')}, {_counts(added, removed)}")
    labels = snapshot.labels.get(commit.sha, ())
    if labels:
        facts.append(", ".join(escape(label) for label in labels))
    if snapshot.clock_skew.get(commit.sha):
        facts.append("dates look inconsistent")
    lines = [f"- **{escape(commit.subject) or '(no commit message)'}**", f"  {' · '.join(facts)}"]
    lines += [_file_line(f) for f in files[:_FILES_SHOWN]]
    if len(files) > _FILES_SHOWN:
        lines.append(f"    - and {len(files) - _FILES_SHOWN} more, listed in report.json")
    return lines


def _summary(snapshot: Snapshot) -> list[str]:
    total = totals(snapshot)
    at_least = "" if total.complete else "at least "
    lines = [
        f"- {_plural(total.commits, 'commit')} by {_plural(total.authors, 'author')}"
        + (f", including {_plural(total.merges, 'merge')}" if total.merges else ""),
        f"- {at_least}{_plural(total.files, 'file')} changed, "
        f"{at_least}{_counts(total.insertions, total.deletions)} lines"
        + (" (merges not counted twice)" if total.merges else ""),
    ]
    if snapshot.late:
        lines.append(f"- {_plural(len(snapshot.late), 'commit')} arrived late")
    return lines


def _people_and_files(snapshot: Snapshot) -> list[str]:
    people = Counter((c.author.name, c.author.email) for c in snapshot.commits)
    lines = ["", "## Who", ""]
    for (name, _), count in sorted(people.items(), key=lambda p: (-p[1], p[0])):
        lines.append(f"- {escape(name) or 'unknown author'}: {_plural(count, 'commit')}")
    merges = {c.sha for c in snapshot.commits if c.is_merge}
    churn: Counter[bytes] = Counter()
    names: dict[bytes, str] = {}
    for change in snapshot.file_changes:
        lines_changed = (change.insertions or 0) + (change.deletions or 0)
        if change.sha not in merges and lines_changed:
            churn[change.path_bytes] += lines_changed
            names[change.path_bytes] = change.path_display
    if churn:
        ranked = sorted(churn.items(), key=lambda p: (-p[1], p[0]))[:_TOP_FILES]
        lines += ["", "## Most changed files", ""]
        lines += [f"- {escape(names[path])}: {_plural(count, 'line')}" for path, count in ranked]
    return lines


def render_markdown(snapshot: Snapshot) -> bytes:
    dates = activity_label(snapshot.activity_field)
    what = (
        "new since the last report" if snapshot.mode is ReportMode.DISCOVERY
        else f"commits whose {dates} is {snapshot.day.isoformat()}"
    )  # fmt: skip
    title = "Daily change report"
    if snapshot.selection is not None:
        title, what = "Change summary", escape(snapshot.selection.text)
    # A summary's own date is only when it was made, which the last line says.
    dated = f"**{snapshot.day.isoformat()}** · " if snapshot.selection is None else ""
    lines = [
        f"# {title}: {escape(snapshot.repository)}",
        "",
        f"{dated}{escape(snapshot.ref)} · {what}",
        "",
    ]
    if snapshot.commits:
        lines += ["## Summary", "", *_summary(snapshot)]
    else:
        nothing = "No changes." if snapshot.selection is None else "No commits match."
        lines.append(nothing if snapshot.to_sha else "This repository has no commits yet.")
    if snapshot.warnings:
        lines += ["", "## Please note", ""]
        for warning in snapshot.warnings:
            shas = warning.details.get("commits", [])
            shown = ", ".join(f"`{sha[:10]}`" for sha in shas[:5])
            more = f" and {len(shas) - 5} more" if len(shas) > 5 else ""
            lines.append(f"- {warning.message}" + (f" Affects {shown}{more}." if shown else ""))
    files = snapshot.files_by_commit()
    for title, group in (
        ("Arrived late", [c for c in snapshot.commits if c.sha in snapshot.late]),
        ("Commits", [c for c in snapshot.commits if c.sha not in snapshot.late]),
    ):
        if not group:
            continue
        lines += ["", f"## {title}", ""]
        if title == "Arrived late":
            lines += ["Dated before the previous report, but not in the repository then.", ""]
        for commit in group:
            lines += commit_lines(snapshot, commit, files.get(commit.sha, []))
    if snapshot.commits:
        lines += _people_and_files(snapshot)
    first = f"after `{snapshot.from_sha[:10]}` " if snapshot.from_sha else ""
    last = f"up to `{snapshot.to_sha[:10]}`" if snapshot.to_sha else "no commits"
    lines += [
        "",
        "---",
        "",
        f"Range: {first}{last}. Commits are listed oldest first. Times are in "
        f"{snapshot.zone.key} and use the {dates}, which anyone can set and which does not "
        "prove when work was done.",
        "",
        f"Generated by ChangePulse {__version__} at {format_utc(snapshot.generated_at)}, "
        "from local git data only.",
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


def render(snapshot: Snapshot) -> dict[str, bytes]:
    return {"report.md": render_markdown(snapshot), "report.json": render_json(snapshot)}


def repository_name(root: Path) -> str:
    return root.name or "repository"

"""Reporting dates and timezones.

Rules implemented here:

* Commit dates are unverified metadata. They are parsed exactly, kept with their
  recorded offset, and never used for ordering.
* The reporting zone is an IANA name. Without one, the system zone is used; if that
  cannot be resolved, UTC is used with a warning.
* Day D in zone Z is the half-open interval [first instant whose local date is D,
  first instant whose local date is D+1), in UTC. DST days are 23 or 25 hours long, a
  commit at exactly 00:00:00 belongs to the new day, and where DST skips midnight the
  day starts at the first instant that exists. A day that a zone skipped entirely is
  an empty window.
* "The last 24 hours" is never used as a stand-in for a day.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from changepulse.models import ActivityDateField, Commit, DateError, GitTimestamp

# ---------------------------------------------------------------------------
# Zones
# ---------------------------------------------------------------------------

# IANA keys: letters, digits, '_', '-', '+', separated by '/'. No dots, so no '..'.
_ZONE_KEY_RE = re.compile(r"[A-Za-z0-9_+\-]+(?:/[A-Za-z0-9_+\-]+)*")


def load_zone(name: str) -> ZoneInfo:
    """Load an IANA zone by name, refusing anything that is not a plain zone key."""
    if not isinstance(name, str) or _ZONE_KEY_RE.fullmatch(name) is None:
        raise DateError(
            f"{name!r} is not an IANA timezone name",
            hint="use a name such as 'Asia/Kolkata', 'Europe/London' or 'UTC'",
        )
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise DateError(
            f"unknown timezone {name!r}",
            hint="use an IANA name such as 'Asia/Kolkata'; on Windows, install the "
            "'tzdata' package",
        ) from exc


class ZoneSource(StrEnum):
    CONFIG = "config"
    SYSTEM = "system"
    FALLBACK = "fallback"


@dataclass(frozen=True, slots=True)
class ResolvedZone:
    """The reporting zone, where it came from, and any warning to show."""

    name: str
    zone: ZoneInfo
    source: ZoneSource
    warning: str | None = None


def _zone_key_from_path(target: str) -> str | None:
    marker = "zoneinfo/"
    index = target.rfind(marker)
    if index == -1:
        return None
    return target[index + len(marker) :]


def _try_zone(name: str | None) -> ZoneInfo | None:
    if not name:
        return None
    try:
        return load_zone(name)
    except DateError:
        return None


def system_zone_name(
    *,
    environ: Mapping[str, str] | None = None,
    localtime: Path = Path("/etc/localtime"),
    timezone_file: Path = Path("/etc/timezone"),
) -> str | None:
    """The system zone as an IANA name, or ``None`` if it cannot be determined.

    Checked in order: the ``TZ`` variable (when it holds an IANA name), the
    ``/etc/localtime`` symlink target, then ``/etc/timezone``. Windows zone names are
    not IANA names, so on Windows this usually returns ``None`` and UTC is used.
    """
    env = os.environ if environ is None else environ
    tz_var = env.get("TZ", "").strip().removeprefix(":")
    if _try_zone(tz_var) is not None:
        return tz_var
    try:
        if localtime.is_symlink():
            key = _zone_key_from_path(os.readlink(localtime))
            if _try_zone(key) is not None:
                return key
    except OSError:
        pass
    try:
        key = timezone_file.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        key = ""
    if _try_zone(key) is not None:
        return key
    return None


def resolve_report_zone(configured: str | None, *, system_name: str | None = None) -> ResolvedZone:
    """Pick the reporting zone: config first, then the system zone, then UTC.

    An invalid configured name is an error, never silently replaced.
    ``system_name`` is the already-detected system zone (see :func:`system_zone_name`).
    """
    if configured is not None:
        return ResolvedZone(configured, load_zone(configured), ZoneSource.CONFIG)
    zone = _try_zone(system_name)
    if system_name is not None and zone is not None:
        return ResolvedZone(system_name, zone, ZoneSource.SYSTEM)
    return ResolvedZone(
        "UTC",
        ZoneInfo("UTC"),
        ZoneSource.FALLBACK,
        warning="the system timezone could not be resolved to an IANA name, so UTC is "
        "used; set report.timezone (for example 'Asia/Kolkata')",
    )


# ---------------------------------------------------------------------------
# Day windows
# ---------------------------------------------------------------------------


def parse_report_date(text: str) -> date:
    """Parse a report date given as ``YYYY-MM-DD``, and nothing else."""
    if not isinstance(text, str) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) is None:
        raise DateError(f"{text!r} is not a date in YYYY-MM-DD form")
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise DateError(f"{text!r} is not a valid calendar date") from exc


def _local_date(instant: datetime, zone: ZoneInfo) -> date:
    return instant.astimezone(zone).date()


def start_of_day(day: date, zone: ZoneInfo) -> datetime:
    """The first UTC instant whose local date in ``zone`` is ``day`` or later."""
    naive = datetime.combine(day, time())
    earlier = naive.replace(tzinfo=zone, fold=0).astimezone(UTC)
    later = naive.replace(tzinfo=zone, fold=1).astimezone(UTC)
    exact = [
        u for u in (earlier, later) if u.astimezone(zone).replace(tzinfo=None) == naive
    ]
    if exact:
        # Midnight exists (once, or twice when clocks go back across it): take the first.
        return min(exact)
    # Midnight does not exist: a forward jump skips it. The day starts at the jump.
    # Search between the two interpretations, where local date goes from < day to >= day.
    lo, hi = min(earlier, later), max(earlier, later)
    if _local_date(lo, zone) >= day or _local_date(hi, zone) < day:
        raise DateError(f"could not find the start of {day} in {zone.key}")
    step = timedelta(microseconds=1)
    while hi - lo > step:
        mid = lo + (hi - lo) / 2
        if _local_date(mid, zone) >= day:
            hi = mid
        else:
            lo = mid
    return hi


@dataclass(frozen=True, slots=True)
class DayWindow:
    """Day ``day`` in zone ``zone_name``: the half-open UTC interval [start, end)."""

    day: date
    zone_name: str
    start: datetime
    end: datetime

    @property
    def duration(self) -> timedelta:
        return self.end - self.start

    def contains(self, instant: datetime) -> bool:
        if instant.tzinfo is None:
            raise DateError("cannot compare a naive datetime with a day window")
        return self.start <= instant < self.end


def day_window(day: date, zone: ZoneInfo) -> DayWindow:
    """The UTC interval of ``day`` in ``zone``."""
    end = start_of_day(day + timedelta(days=1), zone)
    return DayWindow(day, zone.key, start_of_day(day, zone), end)


# ---------------------------------------------------------------------------
# Commit timestamps
# ---------------------------------------------------------------------------

# Strict ISO 8601 as Git prints it with %aI / %cI. Offsets up to +/-99:59 are accepted
# because Git stores whatever offset a commit object contains.
_GIT_ISO_RE = re.compile(
    r"(?P<date>\d{4}-\d{2}-\d{2})T(?P<time>\d{2}:\d{2}:\d{2})"
    r"(?:(?P<z>Z)|(?P<sign>[+-])(?P<oh>\d{2}):(?P<om>\d{2}))"
)


def parse_git_timestamp(text: str) -> GitTimestamp:
    """Parse a strict ISO 8601 commit date (``%aI``) into a UTC instant and offset."""
    match = _GIT_ISO_RE.fullmatch(text) if isinstance(text, str) else None
    if match is None:
        raise DateError(f"{text!r} is not a strict ISO 8601 commit date")
    try:
        local = datetime.fromisoformat(f"{match['date']}T{match['time']}")
    except ValueError as exc:
        raise DateError(f"{text!r} is not a valid date and time") from exc
    if match["z"]:
        offset = 0
    else:
        minutes = int(match["om"])
        if minutes > 59:
            raise DateError(f"{text!r} has an invalid offset")
        offset = int(match["oh"]) * 60 + minutes
        if match["sign"] == "-":
            offset = -offset
    try:
        utc = (local - timedelta(minutes=offset)).replace(tzinfo=UTC)
    except OverflowError as exc:
        raise DateError(f"{text!r} is outside the supported date range") from exc
    return GitTimestamp(utc, offset)


def format_utc(instant: datetime) -> str:
    """Fixed, sortable UTC text form used in storage and JSON: ``YYYY-MM-DDTHH:MM:SS.ffffffZ``."""
    if instant.utcoffset() != timedelta(0):
        raise DateError("format_utc needs a UTC datetime")
    # isoformat always zero-pads the year to four digits (strftime's %Y does not on glibc).
    text = instant.replace(tzinfo=None).isoformat(timespec="microseconds")
    return f"{text}Z"


_STORED_UTC_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}Z")


def parse_utc(text: str) -> datetime:
    """Inverse of :func:`format_utc`."""
    if not isinstance(text, str) or _STORED_UTC_RE.fullmatch(text) is None:
        raise DateError(f"{text!r} is not a stored UTC timestamp")
    try:
        return datetime.fromisoformat(text[:-1]).replace(tzinfo=UTC)
    except ValueError as exc:
        raise DateError(f"{text!r} is not a stored UTC timestamp") from exc


# ---------------------------------------------------------------------------
# Modes, late arrival and clock skew
# ---------------------------------------------------------------------------


def activity_label(which: ActivityDateField) -> str:
    """How reports name the date they used."""
    return f"{which.value} date (from commit metadata)"


def select_activity(
    commits: Iterable[Commit], window: DayWindow, which: ActivityDateField
) -> tuple[Commit, ...]:
    """Activity mode: commits whose activity date falls in ``window``, in input order.

    Input order is topological; this function only filters, never re-sorts.
    """
    return tuple(c for c in commits if window.contains(c.activity_date(which).utc))


def find_late_arrivals(
    commits: Iterable[Commit], previous_report_at: datetime | None, which: ActivityDateField
) -> tuple[Commit, ...]:
    """Discovery mode: newly found commits whose activity date is before the previous report.

    ``commits`` must already be the unreported commits for this ref. With no previous
    report, nothing is late.
    """
    if previous_report_at is None:
        return ()
    if previous_report_at.tzinfo is None:
        raise DateError("previous_report_at must be timezone-aware")
    return tuple(c for c in commits if c.activity_date(which).utc < previous_report_at)


class SkewFlag(StrEnum):
    AUTHOR_IN_FUTURE = "author_date_in_future"
    COMMITTER_IN_FUTURE = "committer_date_in_future"
    AUTHOR_BEFORE_PARENT = "author_date_before_parent"
    COMMITTER_BEFORE_PARENT = "committer_date_before_parent"


def detect_clock_skew(
    commit: Commit,
    parents: Mapping[str, Commit],
    now: datetime,
    *,
    future_tolerance: timedelta = timedelta(0),
) -> tuple[SkewFlag, ...]:
    """Flag dates in the future and dates earlier than a parent's same date.

    These are signals about metadata, not errors. Rebased commits often keep an
    author date older than their new parent's, so reports should explain
    ``author_date_before_parent`` rather than treat it as suspicious.
    Parents missing from ``parents`` (outside the collected range) are skipped.
    """
    if now.tzinfo is None:
        raise DateError("now must be timezone-aware")
    flags: list[SkewFlag] = []
    limit = now + future_tolerance
    if commit.author_date.utc > limit:
        flags.append(SkewFlag.AUTHOR_IN_FUTURE)
    if commit.committer_date.utc > limit:
        flags.append(SkewFlag.COMMITTER_IN_FUTURE)
    known = [parents[p] for p in commit.parents if p in parents]
    if any(commit.author_date.utc < p.author_date.utc for p in known):
        flags.append(SkewFlag.AUTHOR_BEFORE_PARENT)
    if any(commit.committer_date.utc < p.committer_date.utc for p in known):
        flags.append(SkewFlag.COMMITTER_BEFORE_PARENT)
    return tuple(flags)


def offset_text(minutes: int) -> str:
    """A recorded offset as Git writes it: ``+0530``, ``-0800``, ``+9959``."""
    sign = "-" if minutes < 0 else "+"
    hours, mins = divmod(abs(minutes), 60)
    return f"{sign}{hours:02d}{mins:02d}"


__all__ = [
    "DayWindow",
    "ResolvedZone",
    "SkewFlag",
    "ZoneSource",
    "activity_label",
    "day_window",
    "detect_clock_skew",
    "find_late_arrivals",
    "format_utc",
    "load_zone",
    "offset_text",
    "parse_git_timestamp",
    "parse_report_date",
    "parse_utc",
    "resolve_report_zone",
    "select_activity",
    "start_of_day",
    "system_zone_name",
]

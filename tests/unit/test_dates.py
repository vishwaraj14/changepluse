"""Date and timezone semantics."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from changepulse.core.dates import (
    SkewFlag,
    ZoneSource,
    activity_label,
    day_window,
    detect_clock_skew,
    find_late_arrivals,
    format_utc,
    load_zone,
    offset_text,
    parse_git_timestamp,
    parse_report_date,
    parse_utc,
    resolve_report_zone,
    select_activity,
    start_of_day,
    system_zone_name,
)
from changepulse.models import ActivityDateField, DateError
from tests.conftest import CommitFactory, sha_for

H = timedelta(hours=1)
US = timedelta(microseconds=1)


def all_days(year: int) -> list[date]:
    d, out = date(year, 1, 1), []
    while d.year == year:
        out.append(d)
        d += timedelta(days=1)
    return out


# ---------------------------------------------------------------------------
# Zones
# ---------------------------------------------------------------------------


class TestLoadZone:
    @pytest.mark.parametrize("name", ["UTC", "Asia/Kolkata", "America/Argentina/Buenos_Aires", "Etc/GMT+5"])
    def test_valid(self, name: str) -> None:
        assert load_zone(name).key == name

    @pytest.mark.parametrize(
        "name",
        ["", "../etc/passwd", "/etc/localtime", "Asia/../Kolkata", "Asia/Kolkata/", "Not/AZone", "UTC "],
    )
    def test_refused(self, name: str) -> None:
        with pytest.raises(DateError):
            load_zone(name)


class TestSystemZone:
    def test_tz_variable_wins(self, tmp_path: Path) -> None:
        missing = tmp_path / "none"
        assert system_zone_name(environ={"TZ": "Asia/Kolkata"}, localtime=missing, timezone_file=missing) == "Asia/Kolkata"
        assert system_zone_name(environ={"TZ": ":Europe/London"}, localtime=missing, timezone_file=missing) == "Europe/London"

    def test_localtime_symlink(self, tmp_path: Path) -> None:
        link = tmp_path / "localtime"
        link.symlink_to("/usr/share/zoneinfo/Europe/Paris")
        assert system_zone_name(environ={"TZ": "garbage!"}, localtime=link, timezone_file=tmp_path / "x") == "Europe/Paris"

    def test_macos_style_symlink(self, tmp_path: Path) -> None:
        link = tmp_path / "localtime"
        link.symlink_to("/var/db/timezone/zoneinfo/America/New_York")
        assert system_zone_name(environ={}, localtime=link, timezone_file=tmp_path / "x") == "America/New_York"

    def test_timezone_file(self, tmp_path: Path) -> None:
        tz_file = tmp_path / "timezone"
        tz_file.write_text("Australia/Lord_Howe\n", encoding="utf-8")
        assert system_zone_name(environ={}, localtime=tmp_path / "x", timezone_file=tz_file) == "Australia/Lord_Howe"

    def test_unresolvable(self, tmp_path: Path) -> None:
        bad = tmp_path / "timezone"
        bad.write_text("Pacific Standard Time\n", encoding="utf-8")  # a Windows name
        assert system_zone_name(environ={}, localtime=tmp_path / "x", timezone_file=bad) is None


class TestResolveReportZone:
    def test_config_first(self) -> None:
        resolved = resolve_report_zone("Asia/Kolkata", system_name="Europe/London")
        assert (resolved.name, resolved.source, resolved.warning) == ("Asia/Kolkata", ZoneSource.CONFIG, None)

    def test_invalid_config_is_an_error_not_a_fallback(self) -> None:
        with pytest.raises(DateError):
            resolve_report_zone("Mars/Olympus", system_name="Europe/London")

    def test_system_second(self) -> None:
        assert resolve_report_zone(None, system_name="Europe/London").source is ZoneSource.SYSTEM

    def test_utc_fallback_warns(self) -> None:
        resolved = resolve_report_zone(None, system_name=None)
        assert resolved.name == "UTC" and resolved.source is ZoneSource.FALLBACK
        assert resolved.warning and "report.timezone" in resolved.warning


# ---------------------------------------------------------------------------
# Day windows
# ---------------------------------------------------------------------------


ZONES_2026 = [
    "UTC",
    "Europe/London",
    "America/New_York",
    "Asia/Kolkata",
    "Australia/Lord_Howe",
    "Pacific/Chatham",
    "America/Havana",
    "America/Santiago",
    "Asia/Tehran",
    "Pacific/Kiritimati",
    "Pacific/Pago_Pago",
]


class TestDayWindowInvariants:
    @pytest.mark.parametrize("zone_name", ZONES_2026)
    def test_every_day_of_2026(self, zone_name: str) -> None:
        """For every day: start is the first instant with that local date, and days tile."""
        zone = ZoneInfo(zone_name)
        previous_end: datetime | None = None
        for d in all_days(2026):
            window = day_window(d, zone)
            assert window.start.astimezone(zone).date() >= d
            assert (window.start - US).astimezone(zone).date() < d
            assert window.start <= window.end
            if previous_end is not None:
                assert window.start == previous_end, "days must tile with no gap or overlap"
            previous_end = window.end


class TestDayLengths:
    @pytest.mark.parametrize(
        ("zone_name", "lengths"),
        [
            ("UTC", {24 * H}),
            ("Asia/Kolkata", {24 * H}),
            ("Europe/London", {23 * H, 24 * H, 25 * H}),
            ("Pacific/Chatham", {23 * H, 24 * H, 25 * H}),
            ("Australia/Lord_Howe", {timedelta(hours=23, minutes=30), 24 * H, timedelta(hours=24, minutes=30)}),
        ],
    )
    def test_distinct_lengths_in_2026(self, zone_name: str, lengths: set[timedelta]) -> None:
        zone = ZoneInfo(zone_name)
        assert {day_window(d, zone).duration for d in all_days(2026)} == lengths

    def test_london_spring_and_autumn(self) -> None:
        london = ZoneInfo("Europe/London")
        spring = day_window(date(2026, 3, 29), london)
        autumn = day_window(date(2026, 10, 25), london)
        assert spring.duration == 23 * H
        assert spring.start == datetime(2026, 3, 29, 0, 0, tzinfo=UTC)
        assert autumn.duration == 25 * H
        assert autumn.start == datetime(2026, 10, 24, 23, 0, tzinfo=UTC)

    def test_kolkata_half_hour_offset(self) -> None:
        window = day_window(date(2026, 12, 21), ZoneInfo("Asia/Kolkata"))
        assert window.start == datetime(2026, 12, 20, 18, 30, tzinfo=UTC)
        assert window.end == datetime(2026, 12, 21, 18, 30, tzinfo=UTC)

    def test_chatham_quarter_hour_offset(self) -> None:
        # Chatham standard time is +12:45 (June is winter there).
        window = day_window(date(2026, 6, 15), ZoneInfo("Pacific/Chatham"))
        assert window.start == datetime(2026, 6, 14, 11, 15, tzinfo=UTC)

    @pytest.mark.parametrize("zone_name", ["America/Havana", "America/Santiago"])
    def test_dst_that_skips_midnight(self, zone_name: str) -> None:
        """Some day in 2026 starts at the first instant that exists, not at 00:00."""
        zone = ZoneInfo(zone_name)
        skipped = [d for d in all_days(2026) if day_window(d, zone).start.astimezone(zone).time() != datetime.min.time()]
        assert skipped, f"{zone_name} should skip midnight once in 2026"
        for d in skipped:
            window = day_window(d, zone)
            local_start = window.start.astimezone(zone)
            assert local_start.date() == d and local_start.hour == 1 and local_start.minute == 0
            assert window.duration == 23 * H

    def test_day_skipped_entirely_is_empty(self) -> None:
        """Samoa skipped 30 December 2011 when it crossed the date line."""
        apia = ZoneInfo("Pacific/Apia")
        assert day_window(date(2011, 12, 30), apia).duration == timedelta(0)
        assert day_window(date(2011, 12, 29), apia).duration == 24 * H
        assert day_window(date(2011, 12, 31), apia).duration == 24 * H

    def test_midnight_belongs_to_the_new_day(self) -> None:
        zone = ZoneInfo("Asia/Kolkata")
        today, tomorrow = day_window(date(2026, 12, 21), zone), day_window(date(2026, 12, 22), zone)
        midnight = tomorrow.start
        assert not today.contains(midnight)
        assert tomorrow.contains(midnight)
        assert today.contains(midnight - US)  # 23:59:59.999999

    def test_contains_refuses_naive(self) -> None:
        with pytest.raises(DateError):
            day_window(date(2026, 1, 1), ZoneInfo("UTC")).contains(datetime(2026, 1, 1))

    def test_start_of_day_matches_window(self) -> None:
        zone = ZoneInfo("Europe/London")
        assert start_of_day(date(2026, 3, 29), zone) == day_window(date(2026, 3, 29), zone).start


class TestParseReportDate:
    def test_valid(self) -> None:
        assert parse_report_date("2026-12-21") == date(2026, 12, 21)

    @pytest.mark.parametrize("text", ["2026-2-1", "2026-02-30", "21-12-2026", "2026-12-21T00:00", "today", ""])
    def test_invalid(self, text: str) -> None:
        with pytest.raises(DateError):
            parse_report_date(text)


# ---------------------------------------------------------------------------
# Commit timestamps
# ---------------------------------------------------------------------------


class TestParseGitTimestamp:
    @pytest.mark.parametrize(
        ("text", "utc", "offset"),
        [
            ("2026-12-21T10:00:00+05:30", datetime(2026, 12, 21, 4, 30, tzinfo=UTC), 330),
            ("2026-12-21T10:00:00Z", datetime(2026, 12, 21, 10, 0, tzinfo=UTC), 0),
            ("2026-12-21T10:00:00-08:00", datetime(2026, 12, 21, 18, 0, tzinfo=UTC), -480),
            ("2026-06-15T10:00:00+12:45", datetime(2026, 6, 14, 21, 15, tzinfo=UTC), 765),
            ("1970-01-01T00:00:00+00:00", datetime(1970, 1, 1, tzinfo=UTC), 0),
            ("1969-12-31T23:59:59+00:00", datetime(1969, 12, 31, 23, 59, 59, tzinfo=UTC), 0),
            ("2100-01-01T00:00:00+00:00", datetime(2100, 1, 1, tzinfo=UTC), 0),
            # Git accepts offsets Python's timezone cannot hold.
            ("2026-01-02T00:00:00+99:59", datetime(2025, 12, 28, 20, 1, tzinfo=UTC), 5999),
            ("2026-01-01T00:00:00-99:59", datetime(2026, 1, 5, 3, 59, tzinfo=UTC), -5999),
        ],
    )
    def test_valid(self, text: str, utc: datetime, offset: int) -> None:
        parsed = parse_git_timestamp(text)
        assert parsed.utc == utc and parsed.offset_minutes == offset

    @pytest.mark.parametrize(
        "text",
        [
            "2026-12-21 10:00:00+05:30",
            "2026-12-21T10:00:00",
            "2026-12-21T10:00:00+0530",
            "2026-02-30T10:00:00Z",
            "2026-12-21T25:00:00Z",
            "2026-12-21T10:00:00+05:60",
            "0000-01-01T00:00:00Z",
            "0001-01-01T00:00:00+01:00",  # before year 1 in UTC
            "9999-12-31T23:59:59-01:00",  # after year 9999 in UTC
            "",
        ],
    )
    def test_invalid(self, text: str) -> None:
        with pytest.raises(DateError):
            parse_git_timestamp(text)

    @pytest.mark.parametrize(("minutes", "text"), [(330, "+0530"), (-480, "-0800"), (0, "+0000"), (5999, "+9959")])
    def test_offset_text(self, minutes: int, text: str) -> None:
        assert offset_text(minutes) == text


class TestStoredUtc:
    @pytest.mark.parametrize(
        "instant",
        [
            datetime(2026, 12, 21, 18, 30, tzinfo=UTC),
            datetime(1, 1, 1, tzinfo=UTC),
            datetime(9999, 12, 31, 23, 59, 59, 999999, tzinfo=UTC),
        ],
    )
    def test_round_trip_and_fixed_width(self, instant: datetime) -> None:
        text = format_utc(instant)
        assert len(text) == 27 and text.endswith("Z")
        assert parse_utc(text) == instant

    def test_sortable(self) -> None:
        a, b = datetime(999, 1, 1, tzinfo=UTC), datetime(2026, 1, 1, tzinfo=UTC)
        assert format_utc(a) < format_utc(b)

    def test_refuses_non_utc_and_bad_text(self) -> None:
        with pytest.raises(DateError):
            format_utc(datetime(2026, 1, 1))
        for bad in ["2026-01-01T00:00:00Z", "2026-01-01 00:00:00.000000Z", "x"]:
            with pytest.raises(DateError):
                parse_utc(bad)


# ---------------------------------------------------------------------------
# Modes, late arrival, clock skew
# ---------------------------------------------------------------------------


class TestActivityMode:
    def test_selects_by_author_date_in_report_zone(self, make_commit: CommitFactory) -> None:
        zone = ZoneInfo("Asia/Kolkata")
        window = day_window(date(2026, 12, 21), zone)  # 2026-12-20T18:30Z .. 2026-12-21T18:30Z
        inside_early = make_commit(1, author_utc=window.start)  # exactly 00:00 local
        inside_late = make_commit(2, author_utc=window.end - US)  # 23:59:59.999999 local
        before = make_commit(3, author_utc=window.start - US)
        after = make_commit(4, author_utc=window.end)  # 00:00 next day
        commits = [after, inside_late, before, inside_early]  # topological order is preserved
        assert select_activity(commits, window, ActivityDateField.AUTHOR) == (inside_late, inside_early)

    def test_author_offset_differs_from_report_zone(self, make_commit: CommitFactory) -> None:
        """A commit at 23:00 -08:00 on the 20th is the 21st in Kolkata."""
        utc = parse_git_timestamp("2026-12-20T23:00:00-08:00").utc  # 2026-12-21T07:00Z
        commit = make_commit(1, author_utc=utc, author_offset=-480)
        window = day_window(date(2026, 12, 21), ZoneInfo("Asia/Kolkata"))
        assert select_activity([commit], window, ActivityDateField.AUTHOR) == (commit,)

    def test_committer_field(self, make_commit: CommitFactory) -> None:
        window = day_window(date(2026, 12, 21), ZoneInfo("UTC"))
        commit = make_commit(
            1,
            author_utc=datetime(2026, 12, 1, tzinfo=UTC),
            committer_utc=datetime(2026, 12, 21, 12, tzinfo=UTC),
        )
        assert select_activity([commit], window, ActivityDateField.AUTHOR) == ()
        assert select_activity([commit], window, ActivityDateField.COMMITTER) == (commit,)

    def test_label_names_the_date(self) -> None:
        assert activity_label(ActivityDateField.AUTHOR) == "author date (from commit metadata)"


class TestLateArrivals:
    def test_commit_authored_before_previous_report(self, make_commit: CommitFactory) -> None:
        previous_report = datetime(2026, 12, 20, 18, 0, tzinfo=UTC)
        late = make_commit(1, author_utc=datetime(2026, 12, 20, 9, 0, tzinfo=UTC))
        fresh = make_commit(2, author_utc=datetime(2026, 12, 21, 9, 0, tzinfo=UTC))
        assert find_late_arrivals([late, fresh], previous_report, ActivityDateField.AUTHOR) == (late,)

    def test_no_previous_report_means_nothing_late(self, make_commit: CommitFactory) -> None:
        assert find_late_arrivals([make_commit(1)], None, ActivityDateField.AUTHOR) == ()

    def test_refuses_naive(self, make_commit: CommitFactory) -> None:
        with pytest.raises(DateError):
            find_late_arrivals([make_commit(1)], datetime(2026, 1, 1), ActivityDateField.AUTHOR)


class TestClockSkew:
    def test_future_dates(self, make_commit: CommitFactory, now: datetime) -> None:
        commit = make_commit(1, author_utc=now + H, committer_utc=now + 2 * H)
        assert detect_clock_skew(commit, {}, now) == (SkewFlag.AUTHOR_IN_FUTURE, SkewFlag.COMMITTER_IN_FUTURE)
        assert detect_clock_skew(commit, {}, now, future_tolerance=3 * H) == ()

    def test_child_dated_before_parent(self, make_commit: CommitFactory, now: datetime) -> None:
        parent = make_commit(1, author_utc=now - H)
        child = make_commit(2, parents=(sha_for(1),), author_utc=now - 2 * H)
        assert detect_clock_skew(child, {parent.sha: parent}, now) == (
            SkewFlag.AUTHOR_BEFORE_PARENT,
            SkewFlag.COMMITTER_BEFORE_PARENT,
        )

    def test_parent_outside_range_is_skipped(self, make_commit: CommitFactory, now: datetime) -> None:
        child = make_commit(2, parents=(sha_for(1),), author_utc=now - 2 * H)
        assert detect_clock_skew(child, {}, now) == ()

    def test_normal_commit_has_no_flags(self, make_commit: CommitFactory, now: datetime) -> None:
        parent = make_commit(1, author_utc=now - 2 * H)
        child = make_commit(2, parents=(sha_for(1),), author_utc=now - H)
        assert detect_clock_skew(child, {parent.sha: parent}, now) == ()

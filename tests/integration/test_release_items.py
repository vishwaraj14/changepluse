"""Release items: which commits, what belongs together, what is asked, and what is only claimed."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from hashlib import sha256
from itertools import combinations
from pathlib import Path
from typing import Any

import pytest

from changeplus.analysis.parsing import parser_installed
from changeplus.config.permissions import set_code_access, set_history_access
from changeplus.config.settings import ReportSettings, Settings
from changeplus.core.indexing import refresh_index
from changeplus.core.release import Release, ReleaseDesk, ReleaseRequest, Review, start_release
from changeplus.core.release_model import (
    Answers,
    Audience,
    Availability,
    ReleaseHost,
    Reply,
    Section,
)
from changeplus.models import ActivityDateField, ConfigError, ReleaseError
from tests import big_release, synthetic
from tests.integration.test_activity import STORY
from tests.integration.test_collect import commit
from tests.integration.test_release import Agent, Terminal, World, shell, terminal, world
from tests.security.conftest import Lab, Snapshot, allow

__all__ = ["shell", "terminal", "world"]
NOW = datetime(2026, 12, 27, 9, 0, tzinfo=UTC)
UTC_DAYS = Settings(report=ReportSettings(timezone="UTC"))
needs_parser = pytest.mark.skipif(not parser_installed(), reason="needs code-intelligence")
Pairs = set[tuple[str, str]]


def start(lab: Lab, repo: Path, *, settings: Settings = UTC_DAYS, **options: Any) -> Release:
    return start_release(ReleaseRequest(repo, **options), paths=lab.paths, settings=settings,
                         git=lab.git_path, clock=lambda: NOW)  # fmt: skip


def desk(lab: Lab, repo: Path, settings: Settings = UTC_DAYS) -> ReleaseDesk:
    return ReleaseDesk(repo, paths=lab.paths, settings=settings, git=lab.git_path,
                       clock=lambda: NOW)  # fmt: skip


def together(groups: list[list[str]]) -> Pairs:
    return {p for g in groups for p in combinations(sorted(g), 2)}


def agree(review: Review, **changes: Any) -> None:
    """Agree with every sentence, and say that everything of an unknown kind is internal."""
    unknown = {c.sha: Section.INTERNAL for c in review.release.unclassified()}
    review.save(Answers(sections=unknown))
    review.save(Answers(**{
        "sections": unknown, "entries": tuple(review.release.proposals()),
        "left_out": tuple(c.sha for p in review.release.unwritten() for c in p.changes),
        "impact": Reply(state="left_out"), "action": Reply(state="text", text="Sign in first."),
        "known_issues": Reply(state="left_out"),
        "acknowledged": tuple(n.code for n in review.release.evidence.notices), **changes,
    }))  # fmt: skip


def approve(lab: Lab, repo: Path, release: Release, **changes: Any) -> dict[str, str]:
    with desk(lab, repo).review(release.evidence.run_id) as review:
        agree(review, **changes)
        folder = review.approve()
    return {p.name: p.read_text() for p in folder.iterdir()}


@pytest.fixture
def big(lab: Lab) -> tuple[Path, str]:
    repo, base = big_release.build(lab)
    allow(lab.paths, repo)
    return repo, base


# -- the release of 150 commits ---------------------------------------------------------------


def test_150_commits_become_a_short_release(
    lab: Lab, big: tuple[Path, str], snapshot: Snapshot
) -> None:
    repo, base = big
    before = snapshot(repo)
    release = start(lab, repo, base=base)
    steps = big_release.steps()
    assert len(release.evidence.changes) == len(steps) == 151
    truth: dict[str, list[str]] = {}
    for step, change in zip(steps, release.evidence.changes, strict=True):
        if step.topic is not None:
            truth.setdefault(step.topic, []).append(change.sha)
    right = together(list(truth.values()))
    found = together([list(i.commits) for i in release.items])
    assert found - right == set()  # nothing is put together that does not belong together
    assert len(found & right) / len(right) >= 0.95

    # Every group has a reason for each of its commits.
    for item in release.items:
        linked = {s for x in item.connections for s in (x.first, x.second)}
        assert len(item.commits) == 1 or linked == set(item.commits)
        assert all(x.text for x in item.connections)
    # Each commit is in one item, and each told one in one sentence.
    listed = [s for i in release.items for s in i.commits]
    assert len(listed) == len(set(listed)) == 151
    told = [s for e in release.proposals() for s in e.commits]
    assert len(told) == len(set(told))
    assert len(release.proposals()) < 151 / 3
    assert len(release.questions()) <= 8
    assert snapshot(repo) == before
    files = approve(lab, repo, release)
    data = json.loads(files["release-notes.json"])
    assert len(data["items"]) == len(release.items)
    assert files["release-notes.md"].count("\n- ") == len(release.proposals())
    for change in release.evidence.changes:
        assert files["technical-changelog.md"].count(f"(`{change.sha[:10]}`)") == 1
    assert snapshot(repo) == before


@pytest.mark.parametrize("audience", Audience)
def test_never_more_than_ten_questions(
    lab: Lab, big: tuple[Path, str], audience: Audience
) -> None:
    repo, base = big
    lab.plain(repo, "commit", "-q", "--allow-empty", "-m", "feat: x\xff ghp_" + "Q7" * 18)
    release = start(lab, repo, base=base, audience=audience)
    asked = release.open_questions()
    assert 0 < len(asked) <= 10
    assert len({q.code for q in asked}) == len(asked)
    assert release.evidence.notices


def test_an_unrelated_fix_stays_a_fix(lab: Lab, big: tuple[Path, str]) -> None:
    repo, base = big
    release = start(lab, repo, base=base)
    fixes = [e for e in release.proposals() if e.section is Section.FIXES]
    assert len(fixes) == 8
    assert all(len(e.commits) == 1 for e in fixes)


# -- what belongs together --------------------------------------------------------------------


def grouped(lab: Lab, *steps: tuple[str, str]) -> tuple[Release, list[set[int]]]:
    made = [big_release.Step(message, (path,)) for message, path in steps]
    repo, base = big_release.build(lab, "small", made=made)
    allow(lab.paths, repo)
    release = start(lab, repo, base=base)
    place = {c.sha: n for n, c in enumerate(release.evidence.changes)}
    return release, [{place[s] for s in i.commits} for i in release.items if len(i.commits) > 1]


@pytest.mark.parametrize(
    ("steps", "expected"),
    [
        # One scope, however it is written.
        ([("feat(Price-List): a", "a"), ("feat(price_list): b", "b")], [{0, 1}]),
        # A scope that says nothing.
        ([("feat(ui): a", "a"), ("feat(ui): b", "b")], []),
        ([("feat(api): a", "a"), ("feat(api): b", "b")], []),
        # A name and a file together, but neither of them alone.
        ([("feat(vault): a", "v.txt"), ("Open the vault twice", "v.txt")], [{0, 1}]),
        ([("feat(vault): a", "v.txt"), ("Open the vault twice", "w.txt")], []),
        ([("feat(vault): a", "v.txt"), ("Open the door twice", "v.txt")], []),
        # "Check-in" and the scope "checkin" are the same word.
        ([("feat(checkin): a", "s.txt"), ("New Check-in letter", "s.txt")], [{0, 1}]),
        # Two scopes are never one feature, even with an issue in common.
        ([("feat(cart): a #7", "a"), ("feat(vault): b #7", "a")], []),
        ([("feat: open slowly #7", "a"), ("fix: close quickly #7", "b")], [{0, 1}]),
    ],
)
def test_grouping(lab: Lab, steps: list[tuple[str, str]], expected: list[set[int]]) -> None:
    assert grouped(lab, *steps)[1] == expected


def test_the_same_change_twice_is_told_once(lab: Lab, world: World) -> None:
    when = {"GIT_AUTHOR_DATE": "2026-12-02T10:00:00Z"}
    (world.repo / "a.txt").write_text("1")
    first = commit(lab, world.repo, "feat: share a basket", **when)
    lab.plain(world.repo, "checkout", "-q", "-b", "side", world.chore)
    (world.repo / "a.txt").write_text("1")
    second = commit(lab, world.repo, "feat: share a basket", GIT_COMMITTER_DATE="2026-12-05T10:00Z",
                    **when)  # fmt: skip
    lab.plain(world.repo, "checkout", "-q", "main")
    lab.plain(world.repo, "merge", "-q", "--no-ff", "-m", "Merge side", "side")
    release = world.start()
    entries = [e for e in release.proposals() if "basket" in e.text]
    assert [set(e.commits) for e in entries] == [{first, second}]
    assert entries[0].text.count("hare a basket") == 1
    assert "possible_duplicates" in {n.code for n in release.evidence.notices}


def test_tests_reverts_and_breaking_changes(lab: Lab) -> None:
    release, groups = grouped(
        lab, ("feat(vault): open it", "v.txt"), ("feat(vault): check it", "tests/test_v.py"),
        ("feat(vault)!: ask for a key", "v.txt"), ("test(vault): more", "tests/test_v.py"),
    )  # fmt: skip
    assert groups == [{0, 1, 3}]
    placed = [release.placed[c.sha] for c in release.evidence.changes]
    assert placed == [Section.FEATURES, Section.INTERNAL, Section.BREAKING, Section.INTERNAL]
    assert [len(e.commits) for e in release.proposals()] == [1, 1]


def test_technical_wording_is_left_out_and_said_so(lab: Lab) -> None:
    release, _ = grouped(lab, ("feat: set row_count in table.py", "a"), ("feat: a quiet mode", "b"))
    assert [e.text for e in release.proposals()] == ["A quiet mode."]
    assert any("only technical wording" in q and "row_count" in q for q in release.questions())
    repo = lab.tmp / "small"
    with pytest.raises(ReleaseError, match="only technical wording"):
        approve(lab, repo, release, left_out=())
    files = approve(lab, repo, release)
    assert "row_count" not in files["release-notes.md"]
    assert "1 other change described only in the technical changelog" in files["release-notes.md"]
    assert "row" in files["technical-changelog.md"]


# -- dates -----------------------------------------------------------------------------------


def dated(lab: Lab, *when: str, name: str = "dated") -> Path:
    """A repository with a commit for each author date."""
    repo = lab.repo(name)
    for text in when:
        commit(lab, repo, f"feat: {text}", GIT_AUTHOR_DATE=text,
               GIT_COMMITTER_DATE="2026-12-20T12:00:00Z")  # fmt: skip
    allow(lab.paths, repo)
    return repo


def chosen(release: Release) -> list[str]:
    return [c.description for c in release.evidence.changes]


def test_both_days_are_included(lab: Lab) -> None:
    times = ["2026-12-09T23:59:59Z", "2026-12-10T00:00:00Z", "2026-12-11T23:59:59Z",
             "2026-12-12T00:00:00Z"]  # fmt: skip
    repo = dated(lab, *times)
    release = start(lab, repo, since=date(2026, 12, 10), until=date(2026, 12, 11))
    assert chosen(release) == times[1:3]
    selection = release.evidence.selection
    assert selection is not None
    assert (selection.start, selection.end) == (
        "2026-12-10T00:00:00.000000Z", "2026-12-12T00:00:00.000000Z")  # fmt: skip
    assert (release.evidence.base, release.evidence.base_sha) == (None, None)


def test_the_report_timezone_decides(lab: Lab) -> None:
    # Midnight in Kolkata is 18:30 UTC. The offset written in the commit does not matter.
    times = ["2026-12-09T18:29:59+0000", "2026-12-10T00:00:00+0530", "2026-12-10T10:29:59-0800"]
    repo = dated(lab, *times, "2026-12-10T10:30:00-0800")
    there = Settings(report=ReportSettings(timezone="Asia/Kolkata"))
    day = date(2026, 12, 10)
    release = start(lab, repo, settings=there, since=day, until=day)
    assert chosen(release) == times[1:]
    # Another timezone later does not change what this draft is about.
    with desk(lab, repo).review(release.evidence.run_id) as review:
        assert chosen(review.release) == times[1:]


def test_a_day_of_25_hours(lab: Lab) -> None:
    times = ["2026-10-24T22:59:59Z", "2026-10-24T23:00:00Z", "2026-10-25T23:59:59Z",
             "2026-10-26T00:00:00Z"]  # fmt: skip
    repo = dated(lab, *times)
    there = Settings(report=ReportSettings(timezone="Europe/London"))
    day = date(2026, 10, 25)
    assert chosen(start(lab, repo, settings=there, since=day, until=day)) == times[1:3]


def test_the_committer_date_can_decide(lab: Lab) -> None:
    repo = dated(lab, "2026-01-01T00:00:00Z")
    day: dict[str, Any] = {"since": date(2026, 12, 20), "until": date(2026, 12, 20)}
    with pytest.raises(ReleaseError, match="no commits"):
        start(lab, repo, **day)
    other = Settings(report=ReportSettings(
        timezone="UTC", activity_date=ActivityDateField.COMMITTER))  # fmt: skip
    assert chosen(start(lab, repo, settings=other, **day)) == ["2026-01-01T00:00:00Z"]


def test_new_commits_do_not_change_a_draft(lab: Lab) -> None:
    repo = dated(lab, "2026-12-10T10:00:00Z")
    release = start(lab, repo, since=date(2026, 12, 10))
    selection = release.evidence.selection
    assert selection is not None
    assert selection.until == "2026-12-27"  # today
    commit(lab, repo, "feat: later", GIT_AUTHOR_DATE="2026-12-11T10:00:00Z")
    files = approve(lab, repo, release)
    data = json.loads(files["release-notes.json"])
    assert data["commit_count"] == 1
    assert data["range"]["dates"]["until"] == "2026-12-27"
    assert data["range"]["base"] is None
    assert "2026-12-10 to 2026-12-27, both included" in files["technical-changelog.md"]


def test_older_work_that_was_merged_is_named(lab: Lab) -> None:
    repo = dated(lab, "2026-12-01T10:00:00Z", "2026-12-10T10:00:00Z")
    lab.plain(repo, "checkout", "-q", "-b", "side", "HEAD~1")
    old = commit(lab, repo, "feat: old", GIT_AUTHOR_DATE="2026-12-02T10:00:00Z")
    lab.plain(repo, "checkout", "-q", "main")
    lab.plain(repo, "merge", "-q", "--no-ff", "-m", "Merge side", "side",
              env={"GIT_AUTHOR_DATE": "2026-12-11T10:00:00Z"})  # fmt: skip
    release = start(lab, repo, since=date(2026, 12, 9))
    assert old not in {c.sha for c in release.evidence.changes}
    (notice,) = release.evidence.notices
    assert (notice.code, notice.commits) == ("older_work", (old,))


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({}, "not both"),
        ({"base": "HEAD~1", "since": date(2026, 12, 1)}, "not both"),
        ({"base": "HEAD~1", "until": date(2026, 12, 1)}, "needs a start date"),
        ({"since": date(2026, 12, 9), "until": date(2026, 12, 8)}, "before"),
        ({"since": date(2027, 1, 1)}, "in the future"),
    ],
)
def test_dates_that_make_no_sense(lab: Lab, options: dict[str, Any], message: str) -> None:
    repo = dated(lab, "2026-12-10T10:00:00Z")
    with pytest.raises(ConfigError, match=message):
        start(lab, repo, **options)


def test_dates_on_the_command_line(terminal: Terminal) -> None:
    out = terminal("--since", "2000-01-01")
    assert "both included" in out
    assert "7 commits" in out
    for bad in (["--since", "yesterday"], ["--until", "2026-12-01"],
                ["--base", "HEAD~1", "--since", "2026-12-01"],
                ["--list", "--since", "2026-12-01"]):  # fmt: skip
        terminal(*bad, exit_code=1)


# -- what is only claimed ----------------------------------------------------------------------


def test_commits_never_prove_that_something_is_live(lab: Lab) -> None:
    release, _ = grouped(
        lab, ("feat: search is now live, deployed in production", "src/find.py"),
        ("feat: try video\n\nIt is disabled by default.", "config/settings.yaml"),
    )  # fmt: skip
    repo = lab.tmp / "small"
    with desk(lab, repo).review(release.evidence.run_id) as review:
        found = review.check("Search is now live.", [release.evidence.changes[0].sha])
        assert [p.code for p in found] == ["unverified_status"]
    files = approve(lab, repo, release)
    data = json.loads(files["release-notes.json"])
    first, second = (i["status"] for i in data["items"])
    assert first["implemented"]["value"] == "yes"
    assert first["configured"]["value"] == "unknown"
    assert second["configured"]["value"] == "yes"
    assert (first["disabled_by_default"]["value"], second["disabled_by_default"]["value"]) == (
        "unknown", "yes")  # fmt: skip
    assert "disabled by default" in second["disabled_by_default"]["evidence"]
    for status in (first, second):
        for name in ("deployed", "production_verified"):
            assert (status[name]["value"], status[name]["basis"]) == ("unknown", "none")
    assert "not confirmed whether these changes are live" in files["release-notes.md"]
    assert "Off by default. It is not confirmed" in files["release-notes.md"]


@pytest.mark.parametrize(
    ("answer", "deployed", "verified", "text"),
    [
        (Availability.UNKNOWN, "unknown", "unknown", "It is not confirmed"),
        (Availability.NOT_DEPLOYED, "no", "no", "are not live yet"),
        (Availability.DEPLOYED, "yes", "unknown", "has confirmed that these changes are live."),
        (Availability.VERIFIED, "yes", "yes", "checked that they work"),
    ],
)
def test_only_the_developer_says_what_is_deployed(
    lab: Lab, answer: Availability, deployed: str, verified: str, text: str
) -> None:
    release, _ = grouped(lab, ("feat: a quiet mode", "a.txt"))
    files = approve(lab, lab.tmp / "small", release, availability=answer)
    data = json.loads(files["release-notes.json"])
    status = data["items"][0]["status"]
    assert (status["deployed"]["value"], status["production_verified"]["value"]) == (
        deployed, verified)  # fmt: skip
    assert text in files["release-notes.md"]


def test_off_by_default_is_said_once(lab: Lab) -> None:
    release, _ = grouped(lab, ("feat: video calls, off by default", "a.py"))
    repo = lab.tmp / "small"
    notes = approve(lab, repo, release, switched="off")["release-notes.md"]
    assert "Video calls, off by default. *It is not switched on yet.*" in notes
    again = start(lab, repo, base="HEAD~1")
    assert "switched" not in approve(lab, repo, again, switched="on")["release-notes.md"]


# -- audiences --------------------------------------------------------------------------------


def test_what_each_audience_sees(lab: Lab) -> None:
    grouped(lab, ("feat(vault): open it with a key", "src/vault.py"),
            ("feat(vault): show who opened it", "src/log.py"),
            ("feat(vault): check it", "tests/test_vault.py"))  # fmt: skip
    repo, base = lab.tmp / "small", "HEAD~3"
    notes = {a: approve(lab, repo, start(lab, repo, base=base, audience=a))["release-notes.md"]
             for a in Audience}  # fmt: skip
    for audience in (Audience.NON_TECHNICAL, Audience.BUSINESS, Audience.CUSTOMER):
        text = notes[audience]
        assert "**Vault:** open it with a key; show who opened it." in text
        assert not [w for w in ("vault.py", "Commits", "feat(", "scope") if w in text]
    technical = notes[Audience.TECHNICAL]
    for part in ("### Vault", "Files (3)", "vault.py", "Tests (1)", "Deployed: unknown",
                 "Together because"):  # fmt: skip
        assert part in technical.replace("\\", "")
    assert "### Vault" in notes[Audience.DEVELOPER]
    assert "Technical changelog" in notes[Audience.DEVELOPER]


# -- the index and permission to read code -----------------------------------------------------


@pytest.fixture
def story(lab: Lab) -> Path:
    repo = synthetic.build(lab, "story", STORY)
    lab.paths.config_dir.mkdir(mode=0o700, exist_ok=True)
    set_history_access(lab.paths.permissions_file, repo, allowed=True)
    set_code_access(lab.paths.permissions_file, repo, allowed=True)
    return repo


@needs_parser
def test_the_index_and_git_give_the_same(lab: Lab, story: Path) -> None:
    base = lab.shas(story)[-1]
    live = start(lab, story, base=base).evidence
    assert live.source == "code"
    refresh_index(story, paths=lab.paths, git=lab.git_path)
    before = lab.paths.database_file.stat().st_size
    indexed = start(lab, story, base=base).evidence
    assert indexed.source == "index"
    assert indexed.code == live.code
    assert [i.commits for i in indexed.items or ()] == [i.commits for i in live.items or ()]
    assert any(c.symbols for c in indexed.code)
    assert any(c.tests for c in indexed.code)
    # Commits that are newer than the index: git is read, and the index stays as it is.
    commit(lab, story, "feat: newer")
    assert start(lab, story, base=base).evidence.source == "code"
    assert lab.paths.database_file.stat().st_size <= before + 65536


@needs_parser
def test_withdrawn_permission_hides_what_code_showed(lab: Lab, story: Path) -> None:
    release = start(lab, story, base=lab.shas(story)[-1], audience=Audience.TECHNICAL)
    names = {s.name for c in release.evidence.code for s in c.symbols}
    assert names
    set_code_access(lab.paths.permissions_file, story, allowed=False)
    hidden = desk(lab, story).get(release.evidence.run_id)
    assert hidden.evidence.code == ()
    assert [i.commits for i in hidden.items] == [i.commits for i in release.items]
    files = approve(lab, story, hidden)
    assert "Functions and classes" not in files["release-notes.md"]
    data = json.loads(files["release-notes.json"])
    assert not any(i["symbols"] or i["tests"] for i in data["items"])
    assert not [x for i in data["items"] for x in i["connections"] if x["code"].startswith("use")]


def test_without_permission_no_code_is_used(lab: Lab, story: Path) -> None:
    set_code_access(lab.paths.permissions_file, story, allowed=False)
    evidence = start(lab, story, base=lab.shas(story)[-1]).evidence
    assert (evidence.source, evidence.code) == ("history", ())


# -- drafts of 0.1.0 ----------------------------------------------------------------------------


def make_old(folder: Path) -> None:
    """Rewrite the evidence of a draft the way 0.1.0 stored it."""
    data = json.loads((folder / "evidence.json").read_text())
    for new in ("selection", "items", "code", "source"):
        del data[new]
    data["schema_version"] = "1.0"
    text = json.dumps(data).encode()
    (folder / "evidence.json").write_bytes(text)
    (folder / "manifest.json").write_text(json.dumps(
        {"run_id": data["run_id"], "sha256": {"evidence.json": sha256(text).hexdigest()}}
    ))  # fmt: skip


def test_an_old_draft_still_works(world: World, terminal: Terminal) -> None:
    release = world.desk().get(terminal.draft())
    make_old(release.folder)
    run_id = release.evidence.run_id
    kinds = {world.plain: Section.IMPROVEMENTS}
    old = world.desk().get(run_id)
    assert old.evidence.items is None
    assert [len(i.commits) for i in old.items] == [1] * 4
    with world.desk().review(run_id) as review:
        review.save(Answers(sections=kinds))
        entries = tuple(review.release.proposals())
    assert len(entries) == 3
    # The answers as 0.1.0 wrote them, with everything answered.
    (release.folder / "answers.json").write_text(json.dumps({
        "sections": {k: v.value for k, v in kinds.items()},
        "entries": [e.model_dump(mode="json") for e in entries],
        "impact": {"state": "left_out", "text": ""}, "action": {"state": "none", "text": ""},
        "known_issues": {"state": "none", "text": ""}, "title": "Shop", "summary": "News.",
        "acknowledged": [],
    }))  # fmt: skip
    out = terminal("--approve", run_id, answers=["u", "yes"])  # only what is new is asked
    assert "Approved" in out
    notes = (release.folder / "approved" / "release-notes.md").read_text()
    assert "coupon codes" in notes


# -- the terminal ------------------------------------------------------------------------------


def test_many_commits_are_sorted_in_one_answer(world: World, terminal: Terminal) -> None:
    extra = [world.add(n, m) for n, m in (("a", "stuff"), ("b", "Add a clock"), ("c", "SS1"))]
    run_id = terminal.draft()
    out = terminal("--approve", run_id, answers=["9n", "1q", "", "ok", "1n", "2u x"], exit_code=1)
    assert out.count("Please type one of") == 3
    assert "Still open: 2, 4" not in out.split("Please type one of")[0]
    release = world.desk().get(run_id)
    assert [release.answers.sections[s] for s in extra] == [
        Section.UNCLASSIFIED, Section.FEATURES, Section.INTERNAL]  # fmt: skip
    assert not release.unclassified()
    assert not any("What kind" in q for q in release.questions())


def test_a_sentence_can_be_changed_or_left_out(world: World, terminal: Terminal) -> None:
    run_id = terminal.draft()
    answers = ["x", "7", "1", "Pay with a coupon code.", "2", "internal", ""]
    terminal("--approve", run_id, answers=answers, exit_code=1)
    release = world.desk().get(run_id)
    assert [e.text for e in release.answers.entries] == ["Pay with a coupon code."]
    assert release.placed[world.fix] is Section.INTERNAL
    assert not release.approved


# -- MCP ----------------------------------------------------------------------------------------


def test_the_agent_gets_items_and_the_old_fields(world: World) -> None:
    more = world.add("more", "feat(cart): show the discount")
    release = world.start()
    run_id = release.evidence.run_id
    world.desk().share(run_id, ReleaseHost.CLAUDE_CODE)
    agent = Agent(world)
    seen = agent.good("get_release_evidence", run_id=run_id)
    assert {"run_id", "repository", "label", "audience", "tone", "approved", "range", "notices",
            "sections", "commits", "next_offset", "questions_for_the_developer",
            "question_count"} <= set(seen)  # fmt: skip
    for one in seen["commits"]:
        assert {"sha", "section", "needs_entry", "message", "message_cut", "note"} <= set(one)
    cart = next(i for i in seen["items"] if world.feature in i["commits"])
    assert (cart["title"], cart["commits"]) == ("Cart", [world.feature, more])
    assert cart["together_because"]["first"] == ['both authors wrote the scope "cart"']
    assert cart["status"]["deployed"] == "unknown"
    assert "SOURCE_MARKER" not in json.dumps(seen)

    entries = [
        {"section": "features", "text": "Cart: use coupon codes and see the discount.",
         "commits": [world.feature, more]},
        {"section": "fixes", "text": "Round totals.", "commits": [world.fix]},
        {"section": "improvements", "text": "Update login text.", "commits": [world.plain]},
    ]  # fmt: skip
    live = [{**entries[0], "text": "Coupon codes are now live."}, *entries[1:]]
    text = agent.refused("save_release_draft", run_id=run_id, wording={"entries": live})
    assert "unverified_status" in text
    agent.good("save_release_draft", run_id=run_id, wording={"entries": entries})
    draft = (release.folder / "release-notes.draft.md").read_text()
    assert "**Cart:** use coupon codes and see the discount." in draft



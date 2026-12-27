"""Related tests and grouped commits in real repositories."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date
from pathlib import Path

import pytest

from changepulse.analysis.related_tests import Confidence, RelatedTest
from changepulse.core import changes, related
from changepulse.core.activity import Activity, group_activity
from changepulse.core.changes import ChangesRequest
from changepulse.core.related import analyze_with_tests
from changepulse.core.summary import SummaryRequest
from changepulse.models import ConfigError, RangeTooLargeError, SetupRequiredError
from changepulse.reports.changes import changes_dict, changes_markdown
from changepulse.reports.groups import groups_dict, groups_markdown
from tests import synthetic
from tests.integration.test_cli import Shell, shell  # noqa: F401 - a fixture
from tests.security.conftest import Lab, allow
from tests.synthetic import Step

pytest.importorskip("tree_sitter")

CODE = """\
class Token:
    def renew(self):
        return "SOURCE_MARKER"

    def drop(self):
        pass


def issue(user):
    return Token()
"""
CODE_TEST = """\
from auth.token import Token, issue


def test_renew():
    token = Token()
    assert token.renew()


def test_issue():
    assert issue("ann")
"""
STORY = (
    Step("Maya", "Start", {"README.md": "# Shop\n", "src/cart.py": "def total():\n    return 1\n",
                           "src/auth/__init__.py": ""}),
    Step("Maya", "Add token renewal", {"src/auth/token.py": CODE}),
    Step("Sam", "Show totals in euro", {"src/cart.py": "def total():\n    return 'EUR'\n"}),
    Step("Lin", "Check what tokens do", {"tests/test_token.py": CODE_TEST}),
    Step("Maya", "Move it", move=("src/auth/token.py", "src/auth/tokens.py"),
         write={"tests/test_token.py": CODE_TEST.replace("auth.token", "auth.tokens")}),
    Step("Sam", "Renew quietly", {"src/auth/tokens.py": CODE.replace('"SOURCE_MARKER"', "True")}),
    Step("Lin", "Write about refunds", {"docs/refunds.md": "# Refunds\n"}),
    Step("Sam", "Remove issue", {
        "src/auth/tokens.py": CODE.replace('"SOURCE_MARKER"', "True").split("\n\n\n")[0] + "\n"}),
)  # fmt: skip


@pytest.fixture
def story(lab: Lab) -> Path:
    return synthetic.build(lab, steps=STORY)


def look(lab: Lab, repo: Path, *, code: bool = True, **choice: object) -> Activity:
    allow(lab.paths, repo, code=code)
    return group_activity(SummaryRequest(repo, **(choice or {"last": 50})),  # type: ignore[arg-type]
                          paths=lab.paths, git=lab.git_path)  # fmt: skip


def subjects(result: Activity) -> list[list[str]]:
    return [[result.facts[i].subject for i in g.members] for g in result.groups]


def found_for(result: Activity, subject: str) -> dict[str, RelatedTest]:
    index = next(i for i, f in enumerate(result.facts) if f.subject == subject)
    return {t.path: t for t in result.tests[index].tests}


def test_related_work_is_grouped_and_the_rest_is_not(
    lab: Lab, story: Path, snapshot: Callable[[Path], object]
) -> None:
    before = snapshot(story)
    result = look(lab, story)
    assert snapshot(story) == before
    assert subjects(result) == [
        ["Add token renewal", "Check what tokens do", "Renew quietly", "Remove issue"]
    ]
    assert [result.facts[i].subject for i in result.alone()] == [
        "Start", "Show totals in euro", "Move it", "Write about refunds",
    ]  # fmt: skip
    texts = {r.text for link in result.groups[0].links for r in link.reasons}
    # across the rename of token.py
    assert "modified Token.renew in src/auth/tokens.py, which the other commit added" in texts
    assert "removed issue in src/auth/tokens.py, which the other commit added" in texts
    assert ("changed line 10 of tests/test_token.py uses issue from src/auth/token.py, which the "
            "other commit added") in texts  # fmt: skip


def test_related_tests_of_new_changed_moved_and_removed_code(lab: Lab, story: Path) -> None:
    result = look(lab, story)
    assert found_for(result, "Add token renewal") == {}, "the test did not exist yet"
    renewed = found_for(result, "Renew quietly")["tests/test_token.py"]
    assert (renewed.confidence, renewed.changed_too, renewed.before) == (
        Confidence.CONFIRMED, False, False,
    )  # fmt: skip
    (reason,) = renewed.reasons
    assert (reason.code, reason.path, reason.lines, reason.import_line, reason.tests) == (
        "uses_member", "src/auth/tokens.py", (6,), 1, ("test_renew",),
    )  # fmt: skip
    gone = found_for(result, "Remove issue")["tests/test_token.py"]
    assert (gone.confidence, gone.before) == (Confidence.CONFIRMED, True)
    assert gone.reasons[0].symbol == "issue"
    for subject in ("Show totals in euro", "Move it", "Write about refunds"):
        assert found_for(result, subject) == {}


def test_a_deleted_file_is_searched_under_its_old_name(lab: Lab) -> None:
    drop = Step("Sam", "Drop", delete="src/auth/tokens.py")
    repo = synthetic.build(lab, steps=(*STORY[:5], drop))
    found = found_for(look(lab, repo), "Drop")["tests/test_token.py"]
    assert found.before
    assert {r.symbol for r in found.reasons} == {"Token", "Token.renew", "issue"}


def test_the_shop_has_no_false_groups(lab: Lab) -> None:
    """Nearby commits by one person in one folder, all after a commit that created everything."""
    result = look(lab, synthetic.build(lab))
    assert subjects(result) == []
    validated = found_for(result, "Add authentication validation")
    assert validated == {}, "the test came later"


def test_a_new_file_at_an_old_path_is_another_file(lab: Lab) -> None:
    first, second = "def run(): return 1\n", "def run(): return 2\n"
    repo = synthetic.build(lab, steps=(
        Step("A", "Start", {"README.md": "x\n"}),
        Step("A", "One", {"job.py": first}),
        Step("A", "Two", delete="job.py"),
        Step("A", "Three", {"job.py": second}),
        Step("A", "Four", {"job.py": "def run(): return 3\n"}),
    ))  # fmt: skip
    assert subjects(look(lab, repo)) == [["One", "Two"], ["Three", "Four"]]


def _branch(lab: Lab, count: int) -> Path:
    repo = lab.repo()
    lab.plain(repo, "checkout", "-q", "-b", "side")
    for n in range(count):
        with (repo / "side.txt").open("a") as file:
            file.write(f"{n}\n")
        lab.plain(repo, "add", ".")
        lab.plain(repo, "commit", "-q", "-m", f"part{n}x")
    lab.plain(repo, "checkout", "-q", "main")
    (repo / "main.txt").write_text("m\n")
    lab.plain(repo, "add", ".")
    lab.plain(repo, "commit", "-q", "-m", "meanwhile")
    lab.plain(repo, "merge", "-q", "--no-ff", "-m", "Merge pull request #1 from side", "side")
    return repo


def test_commits_of_one_pull_request(lab: Lab) -> None:
    result = look(lab, _branch(lab, 3), code=False)
    assert subjects(result) == [["part0x", "part1x", "part2x"]]
    codes = {r.code for link in result.groups[0].links for r in link.reasons}
    assert codes == {"same_merge", "same_file"}
    assert "1 merge (not listed)" in groups_markdown(result)
    assert len(groups_dict(result)["merges"]) == 1  # type: ignore[arg-type]


def test_a_shallow_clone_makes_no_claim_about_merges(lab: Lab) -> None:
    source = _branch(lab, 3)
    clone = lab.tmp / "shallow"
    lab.plain(lab.tmp, "clone", "-q", "--depth", "3", f"file://{source}", str(clone))
    assert subjects(look(lab, clone, code=False)) == []


def test_every_connection_has_a_reason_in_the_output(lab: Lab, story: Path) -> None:
    result = look(lab, story)
    data = json.loads(json.dumps(groups_dict(result)))
    (found,) = data["groups"]
    assert set(found["commits"]) == {c for x in found["connections"] for c in x["commits"]}
    for connection in found["connections"]:
        assert connection["reasons"]
        assert all(r["message"] and r["evidence"] for r in connection["reasons"])
    shown = [t for c in data["commits"] for t in c["related_tests"]["tests"]]
    assert shown
    assert all(r["message"] and r["path"] for t in shown for r in t["reasons"])
    assert set(data["not_grouped"]) | set(found["commits"]) == {c["sha"] for c in data["commits"]}
    text = groups_markdown(result)
    for part in ("## 1. ", "Why they are together:", "Related tests:", "## On their own",
                 "Groups are suggestions", "They were not run"):  # fmt: skip
        assert part in text


def test_no_source_text_is_shown(lab: Lab, story: Path) -> None:
    result = look(lab, story)
    listed = analyze_with_tests(ChangesRequest(story, last=9), paths=lab.paths, git=lab.git_path)
    for text in (json.dumps(groups_dict(result)), groups_markdown(result),
                 json.dumps(changes_dict(listed)), changes_markdown(listed)):  # fmt: skip
        assert "SOURCE_MARKER" not in text
        assert "ann" not in text
        assert "tests/test_token.py" in text


def test_without_permission_no_code_is_read(
    lab: Lab, story: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: object, **__: object) -> None:
        raise AssertionError("source code was read")

    for module, name in ((related, "read_contents"), (related, "source_files"),
                         (changes, "read_contents"), (changes, "read_code_changes")):  # fmt: skip
        monkeypatch.setattr(module, name, refuse)
    result = look(lab, story, code=False)
    assert all(t.tests == () for t in result.tests)
    text = groups_markdown(result)
    assert "init --code" in text
    assert "Tests were not looked for" in text
    allow(lab.paths, lab.repo("other"))
    lab.paths.permissions_file.write_text("version = 1\n")
    with pytest.raises(SetupRequiredError):
        group_activity(SummaryRequest(story, last=1), paths=lab.paths, git=lab.git_path)


def test_without_the_parsers_messages_and_files_remain(
    lab: Lab, story: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(changes, "parser_installed", lambda: False)
    text = groups_markdown(look(lab, story))
    assert "changepulse-dev[code-intelligence]" in text
    assert "Tests were not looked for" in text


def test_limits_and_choices(lab: Lab, story: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    days = look(lab, story, since=date(2026, 12, 1), until=date(2026, 12, 1))
    assert len(days.commits) == len(STORY)
    assert len(look(lab, story, last=3, author="Sam").commits) == 3
    assert look(lab, story, from_ref="HEAD~2").alone() == [0, 1]
    assert "No commits match." in groups_markdown(look(lab, story, since=date(2027, 1, 1),
                                                       until=date(2027, 1, 2)))  # fmt: skip
    monkeypatch.setattr("changepulse.core.activity.MAX_COMMITS", 3)
    with pytest.raises(RangeTooLargeError, match="at most 3"):
        look(lab, story)
    with pytest.raises(ConfigError):
        look(lab, story, last=2, from_ref="HEAD~1")


def test_commands(
    lab: Lab, story: Path, shell: Shell, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.chdir(story)
    assert "changepulse init" in shell("activity", exit_code=1).stderr
    shell("init", "--yes", "--code")
    assert "4 in 1 group, 4 on their own" in shell("activity").stdout
    data = shell.json("activity", "--from", "HEAD~3")["results"][0]
    assert data["kind"] == "grouped_activity"
    assert data["selection"]["type"] == "commit_range"
    plain = shell("changes", "HEAD").stdout
    assert "elated tests" not in plain
    assert "related_tests" not in shell.json("changes")["results"][0]["commits"][0]
    text = shell("changes", "HEAD", "--tests").stdout
    assert text.startswith(plain.split("\n---")[0].rstrip())
    assert "tests/test_token.py (confirmed, in the version before this commit)" in text
    assert "No related tests found." in shell("changes", "HEAD~5", "--tests").stdout


def test_consent_mentions_unchanged_test_files(
    lab: Lab, shell: Shell, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.chdir(lab.repo())
    result = shell("init", "--code", exit_code=1)
    assert "test\n  files and package index files" in result.stdout
    assert "that did not change" in result.stdout

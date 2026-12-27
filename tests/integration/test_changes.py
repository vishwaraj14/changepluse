"""Changed code in real repositories: what is found, what is refused, and what is admitted."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from changepulse.analysis.symbols import SymbolStatus
from changepulse.cli import main as cli
from changepulse.collectors import patches
from changepulse.collectors.git import GitRepository
from changepulse.core import changes as core
from changepulse.core.changes import (
    ChangeAnalysis,
    ChangesRequest,
    FileAnalysis,
    Level,
    analyze,
)
from changepulse.models import CodeAccessRequiredError, ConfigError, SetupRequiredError
from changepulse.reports.changes import changes_dict, changes_markdown
from tests import synthetic
from tests.integration.test_cli import Shell, shell  # noqa: F401 - a fixture
from tests.integration.test_collect import commit
from tests.security.conftest import Lab, allow

pytest.importorskip("tree_sitter")


def look(lab: Lab, repo: Path, *, code: bool = True, **choice: object) -> ChangeAnalysis:
    allow(lab.paths, repo, code=code)
    return analyze(ChangesRequest(repo, **choice), paths=lab.paths, git=lab.git_path)  # type: ignore[arg-type]


def files(result: ChangeAnalysis) -> dict[str, FileAnalysis]:
    (only,) = result.commits
    return {f.file.path_display: f for f in only.files}


def test_every_changed_symbol_of_the_synthetic_repository(
    lab: Lab, snapshot: Callable[[Path], object]
) -> None:
    repo = synthetic.build(lab)
    before = snapshot(repo)
    result = look(lab, repo, last=50)
    assert snapshot(repo) == before
    found = {
        c.commit.subject: {
            (f.file.path_display, s.status.value, s.symbol.kind, s.symbol.name)
            for f in c.files for s in f.symbols
        }
        for c in result.commits
    }  # fmt: skip
    assert found == synthetic.EXPECTED
    assert [c.commit.sha for c in result.commits] == lab.shas(repo)[::-1]
    assert result.limitations() == {"language_not_supported": 1, "private_file": 2}


def test_details_of_one_change(lab: Lab) -> None:
    repo = synthetic.build(lab)
    fix = files(look(lab, repo, ref="HEAD~4"))["src/auth/session.py"]
    (refresh,) = fix.symbols
    assert refresh.declaration_changed
    assert (refresh.symbol.first_line, refresh.symbol.last_line) == (11, 12)
    assert fix.outside == ()
    login = files(look(lab, repo, ref="HEAD~7"))["src/auth/login.py"]
    assert [s.symbol.name for s in login.symbols] == ["login"]
    assert not login.symbols[0].declaration_changed
    assert [h.new_start for h in login.outside] == [1]  # the import
    moved = files(look(lab, repo, ref="HEAD~1"))["src/auth/validation.py"]
    assert (moved.level, moved.symbols, moved.hunks) == (Level.SYNTAX, (), ())


def test_source_code_needs_its_own_permission(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = synthetic.build(lab)
    asked: list[str] = []
    monkeypatch.setattr(core, "read_code_changes", lambda *_: asked.append("x"))
    result = look(lab, repo, code=False)
    assert asked == []
    assert [f.level for f in result.commits[0].files] == [Level.METADATA]
    assert result.limitations() == {"code_access_required": 1}
    opened = lab.open(repo)
    with pytest.raises(CodeAccessRequiredError):
        opened.run("cat-file", "--batch", shas=[lab.shas(repo)[0]])
    with pytest.raises(CodeAccessRequiredError):
        patches.read_code_changes(opened, [result.commits[0].commit], frozenset())
    with pytest.raises(SetupRequiredError):
        lab.paths.permissions_file.write_text("version = 1\n")
        analyze(ChangesRequest(repo), paths=lab.paths, git=lab.git_path)


def test_without_the_parsers_changed_lines_remain(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = synthetic.build(lab)
    monkeypatch.setattr(core, "parser_installed", lambda: False)
    result = look(lab, repo, ref="HEAD~4")
    file = files(result)["src/auth/session.py"]
    assert (file.level, len(file.hunks), file.symbols) == (Level.DIFF, 1, ())
    assert result.limitations() == {"parser_not_installed": 1}
    assert "changed near line 11" in changes_markdown(result)
    assert "changepulse-dev[code-intelligence]" in changes_markdown(result)


def test_private_and_other_files_are_never_requested(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = lab.repo()
    for name in (".env", ".env.ts", "deep/secrets.py", "key.pem", "notes.txt", "Credentials.js"):
        (repo / name).parent.mkdir(exist_ok=True)
        (repo / name).write_text("PRIVATE_MARKER = 1\n")
    (repo / "fine.py").write_text("FINE_MARKER = 1\n")
    commit(lab, repo, "files")
    seen: list[bytes] = []
    real = GitRepository.run

    def watch(self: object, *args: object, **options: object) -> object:
        result = real(self, *args, **options)  # type: ignore[arg-type]
        seen.append(result.stdout)
        return result

    monkeypatch.setattr(GitRepository, "run", watch)
    result = look(lab, repo)
    text = b"".join(seen)
    assert b"FINE_MARKER" in text
    assert b"PRIVATE_MARKER" not in text
    assert result.limitations() == {"private_file": 4, "language_not_supported": 2}


def test_no_source_text_or_secret_is_shown(lab: Lab) -> None:
    repo = lab.repo()
    token = "ghp_" + "Q7" * 18
    (repo / "a.py").write_text(f"def f(x='SOURCE_MARKER'):\n    return '{token}'\n")
    commit(lab, repo, "add f")
    result = look(lab, repo)
    for text in (json.dumps(changes_dict(result)), changes_markdown(result)):
        assert "a.py" in text
        for hidden in ("SOURCE_MARKER", token, "@example.invalid"):
            assert hidden not in text


def test_a_repository_cannot_hide_or_fake_changes(lab: Lab) -> None:
    """Attributes, settings, file names and content that look like git's own output."""
    repo = lab.repo()
    odd = 'q"uo\tte\n@@ -1 +1 @@\ndiff --git a.py'
    fake = "x = 1\n@@ -1 +1 @@\ndiff --git a/evil.py b/evil.py\n" + "a" * 40 + "\n"
    (repo / odd).write_text("def f(): pass\n")
    (repo / "fake.py").write_text(fake + "def g(): pass\n")
    (repo / "-dash é.py").write_bytes(b"def h(): pass")  # no newline at the end
    commit(lab, repo, "one")
    (repo / odd).write_text("def f(): return 1\n")
    (repo / "fake.py").write_text(fake.replace("x", "y") + "def g(): return 1\n")
    (repo / "-dash é.py").write_bytes(b"def h(): return 1")
    commit(lab, repo, "two")
    (repo / ".git/info").mkdir(exist_ok=True)
    (repo / ".git/info/attributes").write_text("*.py -diff\n*.py binary\n")
    for key, value in {
        "diff.noprefix": "true", "diff.mnemonicPrefix": "true", "diff.context": "5",
        "diff.interHunkContext": "9", "core.abbrev": "4", "diff.algorithm": "patience",
        "color.ui": "always", "diff.renames": "false", "core.quotePath": "true",
    }.items():  # fmt: skip
        lab.plain(repo, "config", key, value)
    found = files(look(lab, repo))
    assert {p: [s.symbol.name for s in f.symbols] for p, f in found.items()} == {
        odd: ["f"], "fake.py": ["g"], "-dash é.py": ["h"],
    }  # fmt: skip
    assert len(found["fake.py"].outside) == 1


def test_changed_types_links_and_modes(lab: Lab) -> None:
    repo = lab.repo()
    for name in ("link.py", "mode.py", "same.py"):
        (repo / name).write_text(f"def {name[:4]}(): pass\n")
    commit(lab, repo, "one")
    (repo / "link.py").unlink()
    (repo / "link.py").symlink_to("same.py")
    (repo / "mode.py").chmod(0o755)
    (repo / "same.py").rename(repo / "same.txt")
    commit(lab, repo, "two")
    found = files(look(lab, repo))
    assert [(s.status, s.symbol.name) for s in found["link.py"].symbols] == [
        (SymbolStatus.REMOVED, "link")
    ]
    assert found["mode.py"].symbols == ()
    # A source file that became something else.
    assert [(s.status, s.symbol.name) for s in found["same.txt"].symbols] == [
        (SymbolStatus.REMOVED, "same")
    ]


def test_merge_is_compared_with_the_first_parent(lab: Lab) -> None:
    repo = lab.repo()
    lab.plain(repo, "checkout", "-q", "-b", "side")
    (repo / "side.py").write_text("def side(): pass\n")
    commit(lab, repo, "side")
    lab.plain(repo, "checkout", "-q", "main")
    (repo / "main.py").write_text("def main(): pass\n")
    commit(lab, repo, "main")
    lab.plain(repo, "merge", "-q", "--no-ff", "-m", "merge", "side")
    assert list(files(look(lab, repo))) == ["side.py"]
    result = look(lab, repo, from_ref="HEAD~1", to_ref="HEAD")
    assert [c.commit.subject for c in result.commits] == ["side", "merge"]


def test_missing_and_large_content_is_admitted(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = lab.repo()
    (repo / "gone.py").write_text("def gone(): pass\n")
    commit(lab, repo, "gone")
    (repo / "big.py").write_text("def big(): pass\n" + "#" * 200)
    (repo / "small.py").write_text("def small(): pass\n")
    commit(lab, repo, "big")
    monkeypatch.setattr(patches, "MAX_FILE_BYTES", 100)
    blob = lab.plain(repo, "rev-parse", "HEAD:gone.py").stdout.decode().strip()
    (repo / ".git/objects" / blob[:2] / blob[2:]).unlink()
    gone, big = look(lab, repo, last=2).commits
    assert [(f.level, f.limitations) for f in gone.files] == [
        (Level.METADATA, ("content_missing",))
    ]
    assert {f.file.path_display: (f.level, f.limitations) for f in big.files} == {
        "big.py": (Level.DIFF, ("too_large",)), "small.py": (Level.SYNTAX, ()),
    }  # fmt: skip


def test_shallow_clone(lab: Lab) -> None:
    source, clone = synthetic.build(lab), lab.tmp / "clone"
    lab.plain(source, "clone", "-q", "--depth", "2", f"file://{source}", str(clone))
    cut, whole = look(lab, clone, last=9).commits
    assert cut.files == ()
    assert cut.commit.incomplete
    assert [f.level for f in whole.files] == [Level.SYNTAX]


def test_choices(lab: Lab) -> None:
    repo = lab.repo()
    for bad in ({"ref": "HEAD", "last": 1}, {"to_ref": "HEAD"}, {"last": 0}, {"last": 201}):
        with pytest.raises(ConfigError):
            look(lab, repo, **bad)
    empty = lab.tmp / "empty"
    empty.mkdir()
    lab.plain(empty, "init", "-q")
    assert look(lab, empty, last=1).commits == ()


# -- command line -----------------------------------------------------------------


def test_command(lab: Lab, shell: Shell, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    repo = synthetic.build(lab)
    monkeypatch.chdir(repo)
    assert "changepulse init" in shell("changes", exit_code=1).stderr
    shell("init", "--yes")
    assert "init --code" in shell("changes").stdout
    assert shell("init", "--list").output == f"{repo}\n"

    out = shell("init", "--yes", "--code").output
    assert f"Allowed: {repo} (no change)" in out
    assert f"Allowed: source code of {repo}\n" in out
    assert shell("init", "--list").output == f"{repo}  (and source code)\n"
    text = shell("changes", "HEAD~4").stdout
    assert "modified method Session.refresh (lines 11-12, declaration changed)" in text
    data = shell.json("changes", "--from", "HEAD~2")["results"][0]
    assert [c["subject"] for c in data["commits"]] == ["Move the login rules", "Remove old code"]
    (removed,) = data["commits"][1]["files"][0]["symbols"]
    assert removed == {
        "name": "old", "kind": "function", "change": "removed", "declaration_changed": False,
        "lines": None, "old_lines": [1, 2],
    }  # fmt: skip
    shell("changes", "nope", exit_code=1)

    shell("init", "--revoke", "--code")
    assert shell("init", "--list").output == f"{repo}\n"
    assert "init --code" in shell("changes").stdout


def test_code_consent_is_explained(
    lab: Lab, shell: Shell, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    repo = lab.repo()
    assert "nobody can answer" in shell("init", "--code", "--repo", repo, exit_code=1).stderr
    monkeypatch.setattr(cli, "_someone_is_there", lambda: True)
    assert "source code in" not in shell("init", "--repo", repo, answer="y\n").output
    asked = shell("init", "--code", "--repo", repo, answer="n\n", exit_code=1).output
    assert f"read source code in {repo}" in asked
    assert shell("init", "--list").output == f"{repo}\n"
    shell("init", "--code", "--repo", repo, answer="y\n")
    assert "source code" in shell("init", "--list").output

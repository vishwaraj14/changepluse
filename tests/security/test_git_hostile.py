"""Hostile repositories and environments.

Each attack is first shown to work with ordinary git, so a passing test means the runner
blocked it, not that the attack was built wrongly.
"""

from __future__ import annotations

import os
import struct
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from changepulse.analysis.languages import CODE_PATHS
from changepulse.collectors.git import LOG_FORMAT, REF_FORMAT, GitRepository
from changepulse.collectors.patches import PATCH
from changepulse.collectors.trees import source_files
from changepulse.models import GitError, MissingObjectError
from tests.compat.harness import Listener, write_canary
from tests.security.conftest import Lab, Snapshot, allow

LOG = ("--no-walk=unsorted", "--stdin", "-z", "--no-mailmap", "--no-color",
       f"--format={LOG_FORMAT}")  # fmt: skip
DIFF = ("--stdin", "-z", "-r", "-M", "--root", "--always", "--numstat", "--no-ext-diff",
        "--no-textconv")  # fmt: skip


def read_everything(repo: GitRepository) -> dict[str, bytes]:
    """Every command form the runner allows."""
    tip = repo.resolve_ref("HEAD")
    shas = repo.run("rev-list", "--topo-order", "--reverse", tip).stdout.decode().split()
    return {
        "rev-list": "\n".join(shas).encode(),
        "range": repo.run("rev-list", "--count", f"{shas[0]}..{tip}").stdout,
        "log": repo.run("log", *LOG, shas=shas).stdout,
        "diff-tree": repo.run("diff-tree", *DIFF, "--submodule=short", shas=shas).stdout,
        "pair": repo.run("diff-tree", *[o for o in DIFF if o != "--stdin"], shas[0], tip).stdout,
        "batch": repo.run("cat-file", "--batch-check", shas=shas).stdout,
        "type": repo.run("cat-file", "-t", tip).stdout,
        "head": repo.run("symbolic-ref", "-q", "HEAD").stdout,
        "base": repo.run("merge-base", shas[0], tip).stdout,
        "ancestor": str(repo.run("merge-base", "--is-ancestor", shas[0], tip).exit_code).encode(),
        "refs": repo.run(
            "for-each-ref", f"--format={REF_FORMAT}", "refs/heads", "refs/tags"
        ).stdout,
    }


@pytest.fixture
def listener() -> Iterator[Listener]:
    server = Listener()
    yield server
    server.close()


def test_reads_match_ordinary_git_and_change_nothing(lab: Lab, snapshot: Snapshot) -> None:
    repo = lab.repo()
    lab.plain(repo, "tag", "-a", "v1", "-m", "tag")
    before = snapshot(repo)
    result = read_everything(lab.open(repo))
    assert snapshot(repo) == before
    shas = lab.shas(repo)
    assert result["rev-list"].decode().split() == shas[::-1]
    stdin = "".join(f"{s}\n" for s in shas[::-1]).encode()
    assert result["log"] == lab.plain(repo, "log", *LOG, stdin=stdin).stdout
    assert result["diff-tree"] == lab.plain(repo, "diff-tree", *DIFF, stdin=stdin).stdout
    assert result["head"] == b"refs/heads/main\n"
    assert result["ancestor"] == b"0"
    assert b"refs/tags/v1" in result["refs"]


def _plant_programs(lab: Lab, repo: Path) -> tuple[Path, set[str]]:
    """Point every known program-running setting at a canary."""
    markers, bin_dir = lab.tmp / "markers", lab.tmp / "canaries"
    markers.mkdir()
    bin_dir.mkdir()

    def canary(name: str) -> str:
        return str(write_canary(bin_dir / name, markers / name))

    hooks = lab.tmp / "hooks"
    hooks.mkdir()
    for hook in ("pre-commit", "post-index-change", "reference-transaction", "post-checkout"):
        write_canary(hooks / hook, markers / "hook")
    settings = {
        "core.fsmonitor": canary("fsmonitor"),
        "core.hooksPath": str(hooks),
        "core.pager": canary("pager"),
        "pager.log": canary("pager-log"),
        "pager.rev-list": canary("pager-rev-list"),
        "diff.external": canary("diff-external"),
        "diff.cmd.command": canary("diff-command"),
        "diff.conv.textconv": canary("textconv"),
        "filter.f.clean": canary("filter-clean"),
        "filter.f.smudge": canary("filter-smudge"),
        "gpg.program": canary("gpg"),
        "log.showSignature": "true",
        "core.sshCommand": canary("ssh"),
        "core.gitProxy": canary("git-proxy"),
        "core.askPass": canary("askpass"),
        "credential.helper": canary("credential"),
        "core.editor": canary("editor"),
        "core.alternateRefsCommand": canary("alternate-refs"),
        "trailer.x.command": canary("trailer"),
        "trailer.x.key": "Signed-off-by",
        "alias.log": f"!{canary('alias')}",
        "hook.evil.command": canary("config-hook"),
        "hook.evil.event": "reference-transaction",
        "protocol.allow": "always",
        "protocol.ext.allow": "always",
    }
    for key, value in settings.items():
        lab.plain(repo, "config", key, value)
    (repo / ".git/info").mkdir(exist_ok=True)
    (repo / ".git/info/attributes").write_text(
        "file.txt diff=conv filter=f\nnew1.txt diff=cmd\n*.txt filter=f\n"
    )
    return markers, {"fsmonitor", "hook", "pager", "pager-log", "diff-external", "diff-command",
                     "textconv", "filter-clean", "gpg", "ssh", "git-proxy",
                     "credential"}  # fmt: skip


def _signed_commit(lab: Lab, repo: Path) -> None:
    raw = lab.plain(repo, "cat-file", "commit", "HEAD").stdout
    head, body = raw.split(b"\n\n", 1)
    parent = lab.shas(repo)[0].encode()
    head = b"\n".join(li for li in head.split(b"\n") if not li.startswith(b"parent "))
    first, rest = head.split(b"\n", 1)
    sig = b"gpgsig -----BEGIN PGP SIGNATURE-----\n \n iQ==\n -----END PGP SIGNATURE-----"
    raw = first + b"\nparent " + parent + b"\n" + rest + b"\n" + sig + b"\n\n" + body
    sha = lab.plain(repo, "hash-object", "-t", "commit", "-w", "--stdin", stdin=raw).stdout
    lab.plain(repo, "update-ref", "refs/heads/main", sha.decode().strip())


def test_no_configured_program_runs(lab: Lab, snapshot: Snapshot) -> None:
    repo = lab.repo()
    _signed_commit(lab, repo)
    clean = read_everything(lab.open(repo))
    markers, must_fire = _plant_programs(lab, repo)
    before = snapshot(repo)

    assert read_everything(lab.open(repo)) == clean
    # git must not even try: a failed attempt would show up as an error message.
    sha = lab.shas(repo)[0]
    assert not lab.open(repo).run("diff-tree", *DIFF, shas=[sha]).reported_problem
    assert [m.name for m in markers.iterdir()] == []
    assert snapshot(repo) == before

    # The control: ordinary git runs these programs in the same repository.
    def plain(*args: str, stdin: bytes = b"") -> None:
        lab.plain(repo, *args, stdin=stdin, check=False)

    plain("status")
    for args in (["-p", "log", "-1"], ["log", "-1"]):  # pagers run only on a terminal
        primary, secondary = os.openpty()
        subprocess.run([str(lab.git_path), "-C", str(repo), *args], env={**lab.env, "TERM": "x"},
                       stdin=subprocess.DEVNULL, stdout=secondary, stderr=subprocess.DEVNULL,
                       timeout=30, check=False)  # fmt: skip
        os.close(secondary)
        os.close(primary)
    plain("diff", "HEAD~2", "HEAD~1", "--", "file.txt")
    plain("log", "-p", "--ext-diff", "--no-show-signature", "-1", "HEAD~2", "--", "new1.txt")
    plain("-c", "diff.external=", "log", "-p", "--no-ext-diff", "HEAD~1", "--", "file.txt")
    plain("log", "--show-signature", "-1")
    plain("ls-remote", "ssh://example.invalid/x")
    plain("ls-remote", "git://example.invalid/x")
    plain("credential", "fill", stdin=b"protocol=https\nhost=example.invalid\n\n")
    (repo / "file.txt").write_text("changed\n")
    plain("add", "file.txt")
    plain("commit", "-q", "-m", "x")
    fired = {m.name for m in markers.iterdir()}
    assert must_fire <= fired, must_fire - fired


def test_inherited_environment_is_ignored(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, other = lab.repo(), lab.repo("other")
    lab.plain(other, "commit", "-q", "--allow-empty", "-m", "other")
    expected = read_everything(lab.open(repo))
    marker, trace = lab.tmp / "ran", lab.tmp / "trace"
    canary = str(write_canary(lab.tmp / "canary", marker))
    hostile = {
        "GIT_DIR": str(other / ".git"), "GIT_WORK_TREE": str(other),
        "GIT_OBJECT_DIRECTORY": str(other / ".git/objects"),
        "GIT_ALTERNATE_OBJECT_DIRECTORIES": str(other / ".git/objects"),
        "GIT_EXTERNAL_DIFF": canary, "GIT_SSH_COMMAND": canary, "GIT_ASKPASS": canary,
        "GIT_PAGER": canary, "GIT_EXEC_PATH": str(lab.tmp), "GIT_TRACE": str(trace),
        "GIT_TRACE2_EVENT": str(trace), "GIT_CONFIG_PARAMETERS": "'core.bare=true'",
        "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.bare", "GIT_CONFIG_VALUE_0": "true",
        "GIT_ALLOW_PROTOCOL": "file:git:http:https:ssh:ext", "GIT_NO_LAZY_FETCH": "0",
        "HTTP_PROXY": "http://127.0.0.1:9", "HTTPS_PROXY": "http://127.0.0.1:9",
        "LD_LIBRARY_PATH": str(lab.tmp), "LC_ALL": "de_DE.UTF-8",
    }  # fmt: skip
    for key, value in hostile.items():
        monkeypatch.setenv(key, value)
    assert read_everything(lab.open(repo)) == expected
    assert not marker.exists()
    assert not trace.exists()


def test_global_and_system_config_are_not_read(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, home = lab.repo(), lab.tmp / "user-home"
    (home / ".config/git").mkdir(parents=True)
    broken = "this is not valid git config\n"
    for file in (home / ".gitconfig", home / ".config/git/config", lab.tmp / "system"):
        file.write_text(broken)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / ".gitconfig"))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(lab.tmp / "system"))
    control = lab.plain(repo, "rev-parse", "HEAD", env={"HOME": str(home)}, check=False)
    assert control.returncode != 0
    assert read_everything(lab.open(repo))["type"] == b"commit\n"


def test_repository_config_cannot_change_the_output(lab: Lab) -> None:
    repo = lab.repo()
    expected = read_everything(lab.open(repo))
    attributes, order = lab.tmp / "attributes", lab.tmp / "order"
    attributes.write_text("* -diff\n")
    order.write_text("new*\n")
    for key, value in {
        "core.bigFileThreshold": "1", "core.attributesFile": str(attributes),
        "diff.orderFile": str(order), "color.ui": "always", "log.showRoot": "false",
        "log.follow": "true", "log.diffMerges": "separate", "format.pretty": "raw",
        "core.abbrev": "4", "log.date": "raw", "log.mailmap": "true", "diff.renames": "false",
        "mailmap.file": str(attributes), "diff.relative": "true",
        "core.notesRef": "refs/heads/main",
        "i18n.logOutputEncoding": "UTF-16",
    }.items():  # fmt: skip
        lab.plain(repo, "config", key, value)
    assert read_everything(lab.open(repo)) == expected


def test_history_cannot_be_rewritten_locally(lab: Lab) -> None:
    """Grafts, replace refs and a forged commit-graph must not hide commits."""
    repo = lab.repo()
    tip, middle, root = lab.shas(repo)
    expected = read_everything(lab.open(repo))

    lab.plain(repo, "replace", tip, root)
    assert lab.shas(repo) != [tip, middle, root]
    assert read_everything(lab.open(repo)) == expected
    lab.plain(repo, "replace", "-d", tip)

    grafts = repo / ".git/info/grafts"
    grafts.parent.mkdir(exist_ok=True)
    grafts.write_text(f"{tip}\n")
    assert lab.shas(repo) == [tip]
    opened = lab.open(repo)
    assert opened.layout.has_grafts
    assert read_everything(opened) == expected
    grafts.unlink()

    lab.plain(repo, "commit-graph", "write", "--reachable")
    _forge_commit_graph(repo / ".git/objects/info/commit-graph", tip)
    assert read_everything(lab.open(repo)) == expected


def _forge_commit_graph(file: Path, tip: str) -> None:
    data = bytearray(file.read_bytes())
    chunks = {}
    for i in range(data[6] + 1):
        at = 8 + 12 * i
        chunks[bytes(data[at : at + 4])] = struct.unpack(">Q", data[at + 4 : at + 12])[0]
    names, position = chunks[b"OIDL"], 0
    while data[names + 20 * position : names + 20 * position + 20] != bytes.fromhex(tip):
        position += 1
    parent = chunks[b"CDAT"] + 36 * position + 20
    data[parent : parent + 4] = struct.pack(">I", 0x70000000)  # "no parent"
    file.chmod(0o644)
    file.write_bytes(data)


def test_missing_objects_are_never_fetched(
    lab: Lab, listener: Listener, snapshot: Snapshot
) -> None:
    """Also: git 2.30 edits the repository's config when it tries to fetch."""
    repo = lab.repo()
    shas = lab.shas(repo)
    blob = lab.plain(repo, "rev-parse", "HEAD:file.txt").stdout.decode().strip()
    (repo / ".git/objects" / blob[:2] / blob[2:]).unlink()
    for key, value in {
        "core.repositoryFormatVersion": "1", "extensions.partialClone": "origin",
        "remote.origin.url": f"git://127.0.0.1:{listener.port}/x", "remote.origin.promisor": "true",
        "protocol.git.allow": "always",
    }.items():  # fmt: skip
        lab.plain(repo, "config", key, value)

    before = snapshot(repo)
    opened = lab.open(repo)
    assert opened.layout.partial_clone
    with pytest.raises(MissingObjectError) as caught:
        opened.run("diff-tree", *DIFF, shas=shas)
    assert "never downloads" in str(caught.value)
    assert opened.run("log", *LOG, shas=shas).stdout  # metadata is still available
    assert listener.connections == 0
    assert snapshot(repo) == before

    lab.plain(repo, "cat-file", "-p", blob, check=False)
    assert listener.connections > 0, "control: ordinary git must try to fetch"


def test_error_text_from_git_never_reaches_the_user(lab: Lab) -> None:
    repo = lab.repo()
    opened = lab.open(repo)
    (repo / ".git/packed-refs").write_text("root:supersecretvalue:0\n")
    control = lab.plain(repo, "for-each-ref", check=False)
    assert b"supersecretvalue" in control.stderr
    with pytest.raises(GitError) as caught:
        opened.run("for-each-ref", f"--format={REF_FORMAT}", "refs/heads")
    seen: BaseException | None = caught.value
    while seen is not None:
        assert "supersecret" not in f"{seen!s} {seen!r} {vars(seen)}"
        seen = seen.__cause__ or seen.__context__


def test_git_cannot_climb_to_a_surrounding_repository(lab: Lab) -> None:
    outer = lab.repo()
    inner = outer / "inner"
    (inner / ".git/objects").mkdir(parents=True)
    (inner / ".git/refs").mkdir()
    (inner / ".git/HEAD").write_text("garbage\n")
    assert lab.plain(inner, "rev-parse", "HEAD").returncode == 0  # reads the outer one
    with pytest.raises(GitError):
        lab.open(inner)


def test_path_with_colon_and_spaces(lab: Lab) -> None:
    repo = lab.tmp / "a:b c"
    lab.repo().rename(repo)
    assert len(read_everything(lab.open(repo))["rev-list"].split()) == 3


def test_reading_source_code_runs_no_program_and_changes_nothing(
    lab: Lab, snapshot: Snapshot
) -> None:
    repo = lab.repo()
    for text in ("def f(): pass\n", "def f(): return 1\n"):
        (repo / "a.py").write_text(text)
        lab.plain(repo, "add", ".")
        lab.plain(repo, "commit", "-q", "-m", "code")
    tip, parent = lab.shas(repo)[:2]
    blob = lab.plain(repo, "rev-parse", "HEAD:a.py").stdout.decode().strip()
    markers, _ = _plant_programs(lab, repo)
    (repo / ".git/info/attributes").write_text("*.py diff=conv filter=f\n")
    allow(lab.paths, repo, code=True)
    opened = lab.open(repo, granted=False)
    before = snapshot(repo)
    for patch in (opened.run("diff-tree", "--stdin", *PATCH, "--", *CODE_PATHS, shas=[tip]),
                  opened.run("diff-tree", *PATCH, parent, tip, "--", *CODE_PATHS)):  # fmt: skip
        assert b"+def f(): return 1\n" in patch.stdout
        assert not patch.reported_problem
    assert opened.run("cat-file", "--batch", shas=[blob]).stdout.endswith(b"def f(): return 1\n\n")
    assert source_files(opened, tip) == {"a.py": blob}
    assert list(markers.iterdir()) == []
    assert snapshot(repo) == before
    lab.plain(repo, "log", "-p", "-1", "--textconv", check=False)
    lab.plain(repo, "-c", "diff.external=", "log", "-p", "-1", "--textconv", check=False)
    assert (markers / "textconv").exists(), "control: ordinary git must run the program"


def test_listed_source_files(lab: Lab) -> None:
    """Links, submodules and private files are left out, and unusual names stay whole."""
    repo = lab.repo()
    (repo / "deep").mkdir()
    for name in ("deep/a.py", "deep/two\nlines.ts", "secrets.py", ".env.js", "notes.txt"):
        (repo / name).write_text("x = 1\n")
    (repo / "link.py").symlink_to("/etc/passwd")
    lab.plain(repo, "add", ".")
    lab.plain(repo, "update-index", "--add", "--cacheinfo", f"160000,{lab.shas(repo)[0]},sub.py")
    lab.plain(repo, "commit", "-q", "-m", "files")
    assert set(source_files(lab.open(repo), lab.shas(repo)[0])) == {
        "deep/a.py", "deep/two\nlines.ts",
    }  # fmt: skip

"""Symbols found in source text, compared between versions, and the parser's own process."""

from __future__ import annotations

import resource
import subprocess
import sys

import pytest

from changeplus.analysis import worker
from changeplus.analysis.languages import is_private, language_of
from changeplus.analysis.parsing import Source, parse_all
from changeplus.analysis.symbols import compare
from changeplus.analysis.syntax import MAX_SYMBOLS, Parsed, extract

pytest.importorskip("tree_sitter")


def names(language: str, text: str) -> list[tuple[str, str, int, int]]:
    found = extract(language, text.encode())
    assert not found.syntax_errors
    return [(s.kind, s.name, s.first_line, s.last_line) for s in found.symbols]


def changes(language: str, old: str, new: str) -> set[tuple[str, str, bool]]:
    before, after = (extract(language, t.encode()).symbols for t in (old, new))
    return {(c.status.value, c.symbol.name, c.declaration_changed) for c in compare(before, after)}


def test_python() -> None:
    assert names("python", '''\
@decorated
class A(Base):
    x = lambda: 1

    @property
    def m(self):
        def inner(): pass
        return inner

    class Inner:
        async def n(self): pass

if True:
    def ünï(): pass
''') == [
        ("class", "A", 1, 11), ("method", "A.m", 5, 8), ("function", "A.m.inner", 7, 7),
        ("class", "A.Inner", 10, 11), ("method", "A.Inner.n", 11, 11), ("function", "ünï", 14, 14),
    ]  # fmt: skip


def test_typescript_and_javascript() -> None:
    assert [n[:2] for n in names("typescript", """\
export default function () {}
export const a = () => 1, b = 2;
export abstract class K<T> extends B {
  static x = () => 1; abstract q(): void; get v() { return 1 } #p() {} ["c"]() {} constructor() {}
}
interface I { m(): void }
type T1 = string; enum E { A }
namespace N { export function g() {} }
Foo.prototype.bar = function () {};
const o = { k: () => 1 };
declare function dd(): void;
""")] == [
        ("function", "default"), ("function", "a"), ("class", "K"), ("method", "K.x"),
        ("method", "K.q"), ("method", "K.v"), ("method", "K.#p"), ("method", "K.constructor"),
        ("interface", "I"), ("method", "I.m"), ("type", "T1"), ("enum", "E"), ("namespace", "N"),
        ("function", "N.g"), ("function", "Foo.prototype.bar"), ("function", "k"),
        ("function", "dd"),
    ]  # fmt: skip
    assert names("tsx", "export const C = () => (\n  <p/>\n);\n") == [("function", "C", 1, 3)]
    assert names("javascript", "class A { static f = () => <p/>; }\n")[1][:2] == ("method", "A.f")


def test_only_real_changes_count() -> None:
    old = "class A:\n    def a(self):\n        return 1\n\n    def b(self):\n        return 2\n"
    moved = "class A:\n    def b(self):\n        return 2\n\n\n    def a(self):\n        return 1\n"
    assert changes("python", old, moved) == set()
    assert changes("python", old, "import x\n\n" + old) == set()
    body = old.replace("return 1", "return 3")
    assert changes("python", old, body) == {("modified", "A.a", False)}
    assert changes("python", old, old.replace("def a(self)", "def a(self, x)")) == {
        ("modified", "A.a", True)
    }
    assert changes("python", old, old.replace("class A:", "class A(B):")) == {
        ("modified", "A", True)
    }
    assert changes("python", old, old.replace("def a", "def c")) == {
        ("added", "A.c", False), ("removed", "A.a", False),
    }  # fmt: skip
    # Indentation has a meaning in Python.
    deeper = "def f():\n    if x:\n        a()\n    b()\n"
    assert changes("python", deeper, deeper.replace("    b()", "        b()")) == {
        ("modified", "f", False)
    }


def test_names_used_twice() -> None:
    old = "function f(a: string): void;\nfunction f(a: any) {}\n"
    assert changes("typescript", old, "function f(a: number): void;\n" + old) == {
        ("added", "f", False)
    }


def test_broken_code_is_reported_and_the_rest_is_found() -> None:
    found = extract("python", b"def f(:\n  x=\nclass B:\n  def ok(self): pass\n")
    assert found.syntax_errors
    assert "B.ok" in [s.name for s in found.symbols]


@pytest.mark.parametrize(
    "content", [b"", b"\0\1\2\xff\xfe", b"\xef\xbb\xbfdef f(): pass\r\n", b"(" * 200_000]
)
def test_strange_files(content: bytes) -> None:
    (answer,) = parse_all([Source("python", content)])
    assert isinstance(answer, Parsed)


def test_which_files() -> None:
    assert [language_of(p) for p in ("a.py", "x/B.TSX", "a.mjs", "a.txt", "py", ".py")] == [
        "python", "tsx", "javascript", None, None, None,
    ]  # fmt: skip
    for name in (".env", "x/.env.ts", "Secrets.py", "credentials.js", "id_rsa.py"):
        assert is_private(name), name
    for name in ("environment.py", "test_credentials.py", "secretsanta.py", ".envoy/a.py"):
        assert not is_private(name), name


# -- the parser process ---------------------------------------------------------

GOOD = Source("python", b"def f(): pass\n")

FAKE_WORKER = """\
import json, os, sys, time
source = sys.stdin.buffer
while line := source.readline():
    content = source.read(json.loads(line)["size"])
    if content == b"crash": os.abort()
    if content == b"hang": time.sleep(60)
    if content == b"garbage": print("{"); continue
    print(json.dumps({"errors": False, "symbols": []}), flush=True)
"""


@pytest.fixture
def fake_worker(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    file = tmp_path_factory.mktemp("worker") / "worker.py"
    file.write_text(FAKE_WORKER)
    monkeypatch.setattr(worker, "__file__", str(file))


@pytest.mark.usefixtures("fake_worker")
@pytest.mark.parametrize("bad", [b"crash", b"hang", b"garbage"])
def test_a_bad_file_does_not_affect_the_others(bad: bytes) -> None:
    answers = parse_all([GOOD, Source("python", bad), GOOD], seconds=1)
    assert [a if isinstance(a, str) else "ok" for a in answers] == ["ok", "parser_failed", "ok"]


@pytest.mark.usefixtures("fake_worker")
def test_many_bad_files_do_not_take_forever() -> None:
    answers = parse_all([Source("python", b"crash")] * 5 + [GOOD])
    assert answers == ["parser_failed"] * 3 + ["parser_gave_up"] * 3


def test_too_many_symbols() -> None:
    many = Source("python", b"def f(): pass\n" * (MAX_SYMBOLS + 1))
    assert parse_all([many, GOOD])[0] == "too_many_symbols"


def test_a_refused_memory_limit_is_accepted_only_outside_linux(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[int] = []

    def refuse_memory(what: int, limits: tuple[int, int]) -> None:
        asked.append(what)
        if what == resource.RLIMIT_AS:
            raise ValueError("current limit exceeds maximum limit")

    monkeypatch.setattr(resource, "setrlimit", refuse_memory)
    with pytest.raises(ValueError, match="maximum limit"):
        worker._limit()
    monkeypatch.setattr(sys, "platform", "darwin")
    asked.clear()
    worker._limit()
    assert asked == [resource.RLIMIT_AS, resource.RLIMIT_CORE, resource.RLIMIT_FSIZE]


def test_the_process_is_limited_and_inherits_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PYTHONSTARTUP", "x")
    seen: dict[str, object] = {}
    real = subprocess.run

    def watch(*args: object, **options: object) -> object:
        seen.update(options)
        return real(*args, **options)  # type: ignore[call-overload]

    monkeypatch.setattr(subprocess, "run", watch)
    assert isinstance(parse_all([GOOD])[0], Parsed)
    assert seen["env"] == {}
    script = (
        "from changeplus.analysis import worker; worker._limit()\n"
        "try: x = bytearray(2 * 1024**3)\n"
        "except MemoryError: print('no memory')\n"
        "import tempfile\n"
        "try:\n  f = tempfile.TemporaryFile(); f.write(b'x'); f.flush()\n"
        "except OSError: print('no files')\n"
    )
    done = real([sys.executable, "-c", script], capture_output=True, text=True, check=False)
    assert done.stdout == "no memory\nno files\n"


def test_without_the_packages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "path", [p for p in sys.path if "site-packages" not in p])
    assert parse_all([GOOD]) == ["parser_not_installed"]

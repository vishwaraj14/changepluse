"""Which tests are found for a changed symbol, and which are not."""

from __future__ import annotations

import pytest

from changepulse.analysis import related_tests
from changepulse.analysis.languages import language_of
from changepulse.analysis.related_tests import (
    FEW_TESTS,
    Changed,
    Confidence,
    RelatedTest,
    find_related,
    is_test,
)
from changepulse.analysis.resolve import Tree, View
from changepulse.analysis.syntax import extract

pytest.importorskip("tree_sitter")

SESSION = """\
class Session:
    def refresh(self): pass
    def close(self): pass
def make(): pass
"""


def related(files: dict[str, str], *symbols: str, path: str = "src/auth/session.py",
            changed: frozenset[str] = frozenset()) -> dict[str, RelatedTest]:  # fmt: skip
    parsed = {
        p: extract(language_of(p) or "", text.encode(), references=True)
        for p, text in files.items()
    }
    tree = Tree(dict.fromkeys(files, "0"), parsed)
    found = find_related(
        tree, lambda p: View(tree, p), [Changed(path, s) for s in symbols], changed
    )
    return {t.path: t for t in found}


def python(test: str, *symbols: str) -> RelatedTest | None:
    files = {"src/auth/session.py": SESSION, "tests/test_it.py": test}
    return related(files, *symbols).get("tests/test_it.py")


@pytest.mark.parametrize("text", [
    "from auth.session import make\ndef test_a(): make()\n",
    "from auth.session import make as build\ndef test_a(): build()\n",
    "import auth.session\ndef test_a(): auth.session.make()\n",
    "import auth.session as s\ndef test_a(): s.make()\n",
    "from auth import session\ndef test_a(): session.make()\n",
    "from src.auth.session import make\ndef test_a(): make()\n",
    "from auth.session import *\ndef test_a(): make()\n",
    "def test_a():\n    from auth.session import make\n    make()\n",
])  # fmt: skip
def test_every_way_to_import_a_function(text: str) -> None:
    found = python(text, "make")
    assert found is not None
    assert found.confidence is Confidence.CONFIRMED
    (reason,) = found.reasons
    assert reason.code == "uses_symbol"
    assert reason.symbol == "make"
    assert reason.lines == (text.count("\n"),)
    assert reason.tests == ("test_a",)
    assert reason.import_line in (1, 2)
    assert "src/auth/session.py" in reason.text


@pytest.mark.parametrize("text", [
    "def make(): pass\ndef test_a(): make()\n",  # its own function of that name
    "from other import make\ndef test_a(): make()\n",
    "from auth.session import make\ndef test_a(make): make()\n",  # a fixture of that name
    "from auth.session import make\ndef test_a(): pass\n",  # imported, never used
    "from auth.session import Session\ndef test_a(): Session()\n",
    "def test_a(): 'make'  # make()\n",
    "import json\ndef test_a(): json.make()\n",
])  # fmt: skip
def test_the_same_name_is_not_enough(text: str) -> None:
    assert python(text, "make") is None


def test_names_passed_on_by_a_package() -> None:
    text = "import auth\ndef test_a(): auth.make()\n"
    files = {"src/auth/session.py": SESSION, "src/auth/__init__.py": "from .session import make\n",
             "tests/test_it.py": text}  # fmt: skip
    assert related(files, "make")["tests/test_it.py"].confidence is Confidence.CONFIRMED
    files["src/auth/__init__.py"] = "from .session import make\ndef make(): pass\n"
    assert related(files, "make") == {}, "the package has its own function of that name"


@pytest.mark.parametrize("text", [
    "from auth.session import Session\ndef test_a(): Session().refresh()\n",
    "from auth.session import Session\ndef test_a():\n    s = Session()\n    s.refresh()\n",
    "from auth.session import Session\ndef test_a():\n    with Session() as s:\n        s.refresh()\n",
    "from auth.session import Session\ndef test_a(s: Session): s.refresh()\n",
    "from auth.session import Session\nclass Mine(Session):\n    def go(self): self.refresh()\n",
    "from auth.session import Session\nclass Mine(Session): pass\n"
    "def test_a():\n    m = Mine()\n    m.refresh()\n",
    "import auth.session\ns = auth.session.Session()\ndef test_a(): s.refresh()\n",
])  # fmt: skip
def test_a_method_needs_to_be_called_on_its_class(text: str) -> None:
    found = python(text, "Session.refresh")
    assert found is not None
    assert (found.confidence, found.reasons[0].code) == (Confidence.CONFIRMED, "uses_member")


@pytest.mark.parametrize(("text", "code"), [
    ("def test_a(page): Session(); page.refresh()\n", "uses_name"),
    ("def test_a():\n    s = Page()\n    Session()\n    s.refresh()\n", "uses_name"),
    ("def make():\n    s = Session()\ndef test_a(s): s.refresh()\n", "uses_enclosing"),
    ("def test_a(): Session()\n", "uses_enclosing"),
])  # fmt: skip
def test_an_unclear_method_call_is_only_possible(text: str, code: str) -> None:
    found = python("from auth.session import Session\n" + text, "Session.refresh")
    assert found is not None
    assert (found.confidence, found.reasons[0].code) == (Confidence.POSSIBLE, code)


def test_a_method_without_its_class_is_nothing() -> None:
    assert python("def test_a(page): page.refresh()\n", "Session.refresh") is None


def test_a_class_that_many_tests_use_says_little() -> None:
    uses = "from auth.session import Session\ndef test_a(): Session()\n"
    files = {"src/auth/session.py": SESSION}
    files |= {f"tests/test_{i}.py": uses for i in range(FEW_TESTS)}
    assert len(related(files, "Session.refresh")) == FEW_TESTS
    files["tests/test_more.py"] = uses
    assert related(files, "Session.refresh") == {}
    changed = frozenset({"tests/test_more.py"})
    assert list(related(files, "Session.refresh", changed=changed)) == ["tests/test_more.py"]
    assert len(related(files, "Session")) == FEW_TESTS + 1, "the class itself changed"


def test_file_names_are_a_weak_sign_and_must_be_unique() -> None:
    files = {"src/auth/session.py": SESSION, "tests/test_session.py": "def test_a(): pass\n",
             "tests/session_test.py": "", "tests/test_sessions.py": "", "web/session.ts": ""}  # fmt: skip
    found = related(files, "make")
    assert set(found) == {"tests/test_session.py", "tests/session_test.py"}
    assert {t.confidence for t in found.values()} == {Confidence.POSSIBLE}
    assert found["tests/test_session.py"].reasons[0].code == "name"
    assert related({**files, "src/web/session.py": ""}, "make") == {}


def test_changed_tests_have_no_tests_of_their_own() -> None:
    files = {"tests/test_a.py": "def helper(): pass\n",
             "tests/test_b.py": "from tests.test_a import helper\ndef test(): helper()\n"}  # fmt: skip
    assert related(files, "helper", path="tests/test_a.py") == {}


@pytest.mark.parametrize("text", [
    "import {Cart} from './cart';\ntest('x', () => { new Cart().add(); });\n",
    "import {Cart as C} from './cart.js';\ntest('x', () => { const c = new C(); c.add(); });\n",
    "import * as shop from './cart';\ntest('x', () => { const c = new shop.Cart(); c.add(); });\n",
    "const {Cart} = require('./cart');\nit('x', () => { const c = new Cart(); c.add(); });\n",
    "import {Cart} from './index';\nconst c = new Cart();\ntest('x', () => c.add());\n",
])  # fmt: skip
def test_typescript(text: str) -> None:
    files = {"src/cart.ts": "export class Cart { add() {} }\n", "src/cart.test.ts": text,
             "src/index.ts": "export {Cart} from './cart';\n"}  # fmt: skip
    found = related(files, "Cart.add", path="src/cart.ts")["src/cart.test.ts"]
    assert found.confidence is Confidence.CONFIRMED
    other = {**files, "src/cart.test.ts": text.replace("./", "cart-package/")}
    assert related(other, "Cart.add", path="src/cart.ts")["src/cart.test.ts"].reasons[0].code == (
        "name"
    )


def test_an_import_with_two_meanings_leads_nowhere() -> None:
    text = "from pay.api import charge\ndef test_a(): charge()\n"
    files = {"one/pay/api.py": "def charge(): pass\n", "tests/test_it.py": text}
    assert related(files, "charge", path="one/pay/api.py")
    files["two/pay/api.py"] = "def charge(): pass\n"
    assert related(files, "charge", path="one/pay/api.py") == {}


def test_a_standard_module_is_not_a_file_of_the_repository() -> None:
    text = "import email.utils\ndef test_a(): email.utils.parse()\n"
    files = {"app/email/utils.py": "def parse(): pass\n", "tests/test_it.py": text}
    assert related(files, "parse", path="app/email/utils.py") == {}


def test_imports_in_a_circle_end() -> None:
    files = {"a/__init__.py": "from b import x\n", "b/__init__.py": "from a import x\n",
             "tests/test_it.py": "from a import x\ndef test_a(): x()\n"}  # fmt: skip
    assert related(files, "x", path="a/__init__.py")


@pytest.mark.parametrize(("path", "test", "name"), [
    ("tests/test_login.py", True, "login"),
    ("pkg/login_test.py", True, "login"),
    ("src/a.test.ts", True, "a"),
    ("src/a.spec.jsx", True, "a"),
    ("src/__tests__/a.js", True, "a"),
    ("tests/helpers.py", False, "helpers"),
    ("src/latest.py", False, "latest"),
    ("src/contest.py", False, "contest"),
    ("src/testing.py", False, "testing"),
])  # fmt: skip
def test_what_counts_as_a_test(path: str, test: bool, name: str) -> None:
    assert (is_test(path), related_tests.tested_name(path)) == (test, name)

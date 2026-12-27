"""A small made-up shop with three contributors, related work, and every kind of file change.

``EXPECTED`` was written by hand from the sources below, not copied from ChangePulse's output.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from tests.security.conftest import Lab

SESSION_1 = '''\
"""Sessions."""

import time


class Session:
    def __init__(self, user):
        self.user = user
        self.started = time.time()

    def refresh(self):
        self.started = time.time()
'''
SESSION_2 = SESSION_1 + '''
    @property
    def expired(self):
        return time.time() - self.started > 3600
'''
SESSION_3 = SESSION_2.replace("def refresh(self):\n", "def refresh(self, now=None):\n").replace(
    "        self.started = time.time()\n\n    @property",
    "        self.started = now or time.time()\n\n    @property",
)
LOGIN_1 = '''\
def login(name, password):
    return bool(name)


def logout(session):
    session.user = None
'''
LOGIN_2 = '''\
from auth.rules import valid_name


def login(name, password):
    return valid_name(name) and bool(password)


def logout(session):
    session.user = None
'''
LOGIN_TEST = '''\
from auth.login import login


def test_login():
    assert login("ann", "secret")
    assert not login("ann", "")
'''
CART_1 = '''\
export interface Item { price: number }

export class Cart {
  items: Item[] = [];
  add(item: Item): void { this.items.push(item); }
  total(): number { return this.items.reduce((s, i) => s + i.price, 0); }
}

export const format = (n: number) => `$${n}`;
'''
CART_2 = CART_1.replace("s + i.price, 0); }", "s + i.price, 0); }\n  count = () => 1;").replace(
    "`$${n}`", "`$${n.toFixed(2)}`"
)
BADGE = "export const Badge = ({ n }) => <b>{n}</b>;\n\nexport default function () {}\n"


@dataclass(frozen=True)
class Step:
    author: str
    message: str
    write: dict[str, str] = field(default_factory=dict)
    move: tuple[str, str] | None = None
    delete: str | None = None


STEPS = (
    Step("Maya", "Start the shop", {
        "src/auth/session.py": SESSION_1, "src/auth/login.py": LOGIN_1, "src/cart.ts": CART_1,
        "src/legacy.py": "def old():\n    return 1\n", "README.md": "# Shop\n", ".env": "KEY=1\n",
    }),
    Step("Sam", "Add authentication validation", {
        "src/auth/login.py": LOGIN_2,
        "src/auth/rules.py": "def valid_name(name):\n    return name.isalnum()\n",
    }),
    Step("Maya", "Add session expiry handling", {"src/auth/session.py": SESSION_2}),
    Step("Sam", "Update login tests", {
        "tests/test_login.py": LOGIN_TEST,
    }),
    Step("Maya", "Fix session refresh", {"src/auth/session.py": SESSION_3}),
    Step("Lin", "Show prices with two decimals", {"src/cart.ts": CART_2}),
    Step("Lin", "Add a badge", {"web/Badge.jsx": BADGE, ".env": "KEY=2\n"}),
    Step("Sam", "Move the login rules", move=("src/auth/rules.py", "src/auth/validation.py"),
         write={"src/auth/login.py": LOGIN_2.replace("auth.rules", "auth.validation")}),
    Step("Lin", "Remove old code", delete="src/legacy.py"),
)  # fmt: skip

EXPECTED: dict[str, set[tuple[str, str, str, str]]] = {
    "Start the shop": {
        ("src/auth/session.py", "added", "class", "Session"),
        ("src/auth/session.py", "added", "method", "Session.__init__"),
        ("src/auth/session.py", "added", "method", "Session.refresh"),
        ("src/auth/login.py", "added", "function", "login"),
        ("src/auth/login.py", "added", "function", "logout"),
        ("src/cart.ts", "added", "interface", "Item"),
        ("src/cart.ts", "added", "class", "Cart"),
        ("src/cart.ts", "added", "method", "Cart.add"),
        ("src/cart.ts", "added", "method", "Cart.total"),
        ("src/cart.ts", "added", "function", "format"),
        ("src/legacy.py", "added", "function", "old"),
    },
    "Add authentication validation": {
        ("src/auth/login.py", "modified", "function", "login"),
        ("src/auth/rules.py", "added", "function", "valid_name"),
    },
    "Add session expiry handling": {("src/auth/session.py", "added", "method", "Session.expired")},
    "Update login tests": {("tests/test_login.py", "added", "function", "test_login")},
    "Fix session refresh": {("src/auth/session.py", "modified", "method", "Session.refresh")},
    "Show prices with two decimals": {
        ("src/cart.ts", "added", "method", "Cart.count"),
        ("src/cart.ts", "modified", "function", "format"),
    },
    "Add a badge": {
        ("web/Badge.jsx", "added", "function", "Badge"),
        ("web/Badge.jsx", "added", "function", "default"),
    },
    "Move the login rules": set(),
    "Remove old code": {("src/legacy.py", "removed", "function", "old")},
}


def build(lab: Lab, name: str = "shop", steps: tuple[Step, ...] = STEPS) -> Path:
    """The repository, with one commit an hour."""
    repo = lab.tmp / name
    repo.mkdir()
    lab.plain(repo, "init", "-q")
    lab.plain(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    for hour, step in enumerate(steps, start=8):
        if step.move:
            lab.plain(repo, "mv", *step.move)
        if step.delete:
            (repo / step.delete).unlink()
        for path, text in step.write.items():
            (repo / path).parent.mkdir(parents=True, exist_ok=True)
            (repo / path).write_text(text)
        when = f"2026-12-01T{hour:02}:00:00Z"
        lab.plain(repo, "add", "-A")
        lab.plain(repo, "commit", "-q", "-m", step.message, env={
            "GIT_AUTHOR_NAME": step.author, "GIT_COMMITTER_NAME": step.author,
            "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when,
        })  # fmt: skip
    return repo

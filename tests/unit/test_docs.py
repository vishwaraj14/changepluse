"""The documentation has no broken relative links and nothing from one person's computer."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
PAGES = sorted(
    page
    for pattern in (
        "*.md",
        "docs/**/*.md",
        "plugins/**/*.md",
        "examples/**/*.md",
        ".agents/**/*.md",
    )
    for page in ROOT.glob(pattern)
)


def _anchors(page: Path) -> set[str]:
    """The names GitHub gives to the headings of a page."""
    text = re.sub(r"^```.*?^```", "", page.read_text(), flags=re.M | re.S)
    heads = re.findall(r"^#+ (.+)$", text, flags=re.M)
    return {re.sub(r"[^\w\- ]", "", head.casefold()).strip().replace(" ", "-") for head in heads}


@pytest.mark.parametrize("page", PAGES, ids=lambda p: str(p.relative_to(ROOT)))
def test_links_and_paths(page: Path) -> None:
    text = page.read_text()
    for link in re.findall(r"\]\(([^)\s]+)\)", text):
        if link.startswith("https://"):
            continue
        assert ":" not in link, f"not a relative link: {link}"
        name, _, anchor = link.partition("#")
        target = (page.parent / name).resolve() if name else page
        assert target.exists(), f"broken link: {link}"
        assert target.is_relative_to(ROOT), f"outside the repository: {link}"
        if anchor:
            assert anchor in _anchors(target), f"no such heading: {link}"
    assert not re.search(r"(/home/|/Users/|[A-Z]:\\)\w", text), "a path from someone's computer"


def _published() -> dict[str, str]:
    """Every file that goes to GitHub or PyPI, without the tests."""
    top = ("*.md", "*.toml", ".agents/**/*", ".claude-plugin/*", ".github/**/*", "compat/**/*",
           "docs/**/*", "examples/**/*", "plugins/**/*", "src/**/*")  # fmt: skip
    files = {f for pattern in top for f in ROOT.glob(pattern)
             if f.is_file() and "__pycache__" not in f.parts}  # fmt: skip
    return {f.relative_to(ROOT).as_posix(): f.read_text(errors="replace") for f in files}


def test_the_product_has_one_name() -> None:
    """The names of 0.1.0's package, command and folders stay only where its users need them."""
    needed = {
        ".github/workflows/ci.yml": "tests the compatibility package",
        ".github/workflows/publish.yml": "publishes the compatibility package",
        "CHANGELOG.md": "how to upgrade from 0.1.0, and where 0.1.0 is",
        "compat/changepulse-dev/README.md": "the compatibility package",
        "compat/changepulse-dev/pyproject.toml": "the compatibility package",
        "compat/changepulse-dev/src/changepulse/__main__.py": "the compatibility package",
        "src/changeplus/config/settings.py": "reads a file that 0.1.0's users have",
        "src/changeplus/core/migrate.py": "reads the folders of 0.1.0",
    }
    found = {name for name, text in _published().items()
             if re.search(r"change[-_ ]?pulse", text, re.I)}  # fmt: skip
    assert found == set(needed)
    for name, text in _published().items():
        assert not re.search(r"Change[-_ ]?Pulse|CHANGE[-_ ]?PULSE", text), name
        assert not re.search(
            r"(formerly|previously) (known|called|named)|is now (called )?ChangePlus|"
            r"\b(old|new|former) name of (the product|ChangePlus)|was called", text, re.I,
        ), name  # fmt: skip


def test_all_pages_are_found() -> None:
    assert {"README.md", "limitations.md", "codex.md"} <= {page.name for page in PAGES}

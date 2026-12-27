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


def test_the_old_name_is_only_where_it_is_needed() -> None:
    """For moving from it, and in the history of 0.1.0."""
    expected = {
        ".github/workflows/ci.yml", ".github/workflows/publish.yml", "CHANGELOG.md",
        "CONTRIBUTING.md", "README.md", "docs/architecture.md", "docs/installation.md",
        "docs/limitations.md", "plugins/claude-code/README.md", "src/changeplus/cli/main.py",
        "src/changeplus/config/settings.py", "src/changeplus/core/migrate.py",
        "tests/integration/test_migrate.py", "tests/unit/test_versions.py",
    }  # fmt: skip
    top = ("*.md", "*.toml", ".agents/**/*", ".github/**/*", "docs/**/*", "examples/**/*",
           "plugins/**/*", "src/**/*", "tests/**/*")  # fmt: skip
    files = {f for pattern in top for f in ROOT.glob(pattern)
             if f.is_file() and "__pycache__" not in f.parts}  # fmt: skip
    old = re.compile(rb"change[-_ ]?pulse", re.I)
    found = {f.relative_to(ROOT).as_posix() for f in files if old.search(f.read_bytes())}
    assert found <= expected, found - expected


def test_all_pages_are_found() -> None:
    assert {"README.md", "limitations.md", "codex.md"} <= {page.name for page in PAGES}

"""Reads Markdown the way GitHub does, to check what a report really shows."""

from __future__ import annotations

from markdown_it import MarkdownIt
from markdown_it.token import Token

GITHUB = MarkdownIt("commonmark").enable(["strikethrough", "table"])


def inline(tokens: list[Token]) -> list[Token]:
    return [child for token in tokens for child in token.children or []]


def assert_no_foreign_markup(text: str) -> None:
    """No link, image or HTML: ChangePulse's reports never contain them."""
    tokens = GITHUB.parse(text)
    kinds = {token.type for token in [*tokens, *inline(tokens)]}
    assert not kinds & {"link_open", "image", "html_inline", "html_block", "s_open", "fence"}


def shown(text: str) -> str:
    """The characters a reader sees."""
    return "\n".join(
        "".join(child.content for child in token.children or []) for token in GITHUB.parse(text)
    )

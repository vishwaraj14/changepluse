"""Commit text in reports: readable as it is, and never read as Markdown or HTML."""

from __future__ import annotations

import pytest

from changepulse.reports.snapshot import escape
from tests.markup import GITHUB, inline


@pytest.mark.parametrize("text", [
    "feat(cart): add coupon codes at checkout", "feat(api)!: require a token for /orders",
    "Fix #12 (see {docs}), wow!", "rename old_name.py to new_name.py", "speed > 2 & size < 3",
])  # fmt: skip
def test_ordinary_messages_are_not_changed(text: str) -> None:
    assert escape(text) == text


HOSTILE = [
    "feat(cart)!: add *stars* and **more**", "[link](https://example.invalid)", "![image](x.png)",
    "[ref][1]", "<https://example.invalid>", "<b>bold</b> <!-- hidden -->", "<script>x</script>",
    "`code` ``more``", "_a_ __b__ snake_case _x_y_ é_é", "~~gone~~ ~one~", "&lt;b&gt; &#42; &copy;",
    "# title", "> quote", "title ##", "title #", "a|b", r"C:\dir_a\*b\\", r"\[x](y)", "a \\", "*", "_",
    "[a]: https://example.invalid", "(x)[y](z)", "![a][b]", "a*b*c _d*e_f*",
]  # fmt: skip


@pytest.mark.parametrize("text", HOSTILE)
@pytest.mark.parametrize(
    "place", ["- **{}**", "# Standup: {}", "- {}", "x\n\n{}\n\nx", "- by {}, x"]
)
def test_hostile_messages_are_shown_literally(place: str, text: str) -> None:
    def allowed(shape: str) -> list[str]:
        return [t.type for t in inline(GITHUB.parse(place.format(shape))) if t.content == ""]

    tokens = GITHUB.parse(place.format(escape(text)))
    children = inline(tokens)
    # The same structure as an ordinary word gives, and exactly the original characters.
    assert [t.type for t in tokens] == [t.type for t in GITHUB.parse(place.format("word"))]
    assert {t.type for t in children} <= {"text", "strong_open", "strong_close", "text_special"}
    assert [t.type for t in children if t.content == ""] == allowed("word")
    shown = "".join(t.content for t in children)
    assert shown.replace("\n", "") == "".join(
        t.content for t in inline(GITHUB.parse(place.format("word")))
    ).replace("word", text)

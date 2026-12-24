"""Wording that its commits do not support is found."""

from __future__ import annotations

import pytest

from changepulse.core.release_check import check_text, check_wording
from changepulse.core.release_model import (
    Audience,
    Change,
    Entry,
    Evidence,
    Section,
    Tone,
    Wording,
)
from tests.conftest import sha_for

MESSAGE = "feat(cart): add coupon codes at checkout\n\nOne code per order, up to 20%."


def codes(text: str, support: str = MESSAGE, audience: Audience = Audience.NON_TECHNICAL,
          tone: Tone = Tone.PROFESSIONAL) -> set[str]:  # fmt: skip
    found = check_text(text, [support], audience=audience, tone=tone, paths=["src/cart/pay.py"])
    return {p.code for p in found}


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("Checkout is 40% shorter.", "unsupported_number"),
        ("Three new coupon codes.", "unsupported_number"),
        ("Thousands of shoppers use coupons.", "unsupported_number"),
        ("Checkout is faster.", "unsupported_claim"),
        ("Coupons are easy to use.", "unsupported_claim"),
        ("Coupons will increase sales.", "unsupported_claim"),
        ("All customers can use coupons.", "unsupported_claim"),
        ("Coupons arrive in January.", "unsupported_claim"),
        ("More is coming soon.", "unsupported_claim"),
        ("No action is required.", "unsupported_claim"),
        ("There are no known issues.", "unsupported_claim"),
        ("A more secure checkout.", "unsupported_claim"),
        ("The most requested change.", "unsupported_claim"),
        ("See https://example.invalid", "link"),
        ("Coupons (a1b2c3d4).", "technical_text"),
        ("feat: coupons.", "technical_text"),
        ("Changed pay.py for coupons.", "technical_text"),
        ("Changed apply_coupon for you.", "technical_text"),
        ("The API takes coupons.", "technical_word"),
        ("Coupons.\nMore.", "bad_text"),
        ("  ", "bad_text"),
    ],
)
def test_unsupported_wording_is_found(text: str, code: str) -> None:
    assert code in codes(text)


@pytest.mark.parametrize(
    "text",
    ["You can enter coupon codes at checkout.", "Enter one code per order, up to 20%.",
     "Shoppers can now use coupons when they pay."],
)  # fmt: skip
def test_supported_wording_passes(text: str) -> None:
    assert codes(text) == set()


def test_support_audience_and_tone() -> None:
    assert codes("Search is faster.", "perf: faster search") == set()
    assert codes("The API in pay.py.", audience=Audience.DEVELOPER) == set()
    long = "Coupon codes work at checkout. " * 6
    assert codes(long.strip()) == set()
    assert codes(long.strip(), tone=Tone.CONCISE) == {"too_long"}


def _evidence() -> Evidence:
    sections = [Section.FEATURES, Section.FIXES, Section.UNCLASSIFIED, Section.INTERNAL]
    changes = tuple(
        Change(sha=sha_for(n), section=s, declared=True, subject="s", message="add coupons",
               description="d", author="Ada", date="2026-12-01T00:00:00Z")
        for n, s in enumerate(sections, start=1)
    )  # fmt: skip
    return Evidence(
        run_id="r", created_at="c", repository="shop", base="a", base_sha=sha_for(9), head="b",
        head_sha=sha_for(4), head_tags=(), label="1.4", audience=Audience.NON_TECHNICAL,
        tone=Tone.PROFESSIONAL, changes=changes, notices=(),
    )  # fmt: skip


def entry(section: Section, *numbers: int, text: str = "Coupons work.") -> Entry:
    return Entry(section=section, text=text, commits=tuple(sha_for(n) for n in numbers))


FULL = (entry(Section.FEATURES, 1), entry(Section.FIXES, 2), entry(Section.IMPROVEMENTS, 3))


@pytest.mark.parametrize(
    ("entries", "code"),
    [
        (FULL[:2], "commit_omitted"),
        ((*FULL, entry(Section.FEATURES, 7)), "not_in_range"),
        ((*FULL, entry(Section.FEATURES, 1)), "used_twice"),
        ((entry(Section.FEATURES, 1, 2), FULL[2]), "wrong_section"),
        ((*FULL, entry(Section.INTERNAL, 4)), "wrong_section"),
        ((*FULL, entry(Section.FEATURES, 4)), "wrong_section"),
    ],
)
def test_agent_entries_must_match_the_range(entries: tuple[Entry, ...], code: str) -> None:
    found = check_wording(_evidence(), Wording(entries=entries), {})
    assert code in {p.code for p in found}


def test_agent_wording_as_a_whole() -> None:
    evidence = _evidence()
    good = Wording(title="Shop 1.4", summary="It has 3 changes.", entries=FULL)
    assert check_wording(evidence, good, {}) == []
    bad = good.model_copy(update={"impact": "Saves 5 hours."})
    assert {p.code for p in check_wording(evidence, bad, {})} == {
        "unsupported_claim", "unsupported_number"}  # fmt: skip
    # The developer's decision counts more than the agent's suggestion.
    decided = check_wording(evidence, good, {sha_for(3): Section.INTERNAL})
    assert {p.code for p in decided} == {"wrong_section"}

"""What is known about whether an item is finished, switched on and live.

Commits show what is in the code. They cannot show that anything was deployed, works in production
or is switched on there, so for those only the developer's answer counts. Without one it is unknown.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal

from changeplus.analysis.related_tests import is_test
from changeplus.core.release_model import Answers, Availability, Change

Value = Literal["yes", "no", "unknown"]

_CONFIG = re.compile(
    r"(settings|config|configuration|conf|features?|flags|toggles)(\.[\w-]+)*\.\w+"
    r"|\.env[\w.-]*|.*\.(ini|cfg|conf|toml|ya?ml|properties|tf|tfvars)|Dockerfile[\w.-]*", re.I
)  # fmt: skip
_NOT_CONFIG = re.compile(
    r"pyproject\.toml|.*lock.*|(\.pre-commit-config|mkdocs|\.readthedocs)\.ya?ml|tox\.ini", re.I
)
_DOCS = re.compile(r"(^|/)(docs?|\.github)/|\.(md|mdx|rst|adoc|txt)$|(^|/)(LICENSE|AUTHORS)$", re.I)
_OFF = re.compile(
    r"\b(disabled|off|inactive|hidden) by default\b|\bnot (yet )?(enabled|active) by default\b"
    r"|\bopt[- ]in\b|\bbehind (an? |the )?([\w-]+ ){0,3}(flag|toggle|switch)\b"
    r"|\bdefaults? to (off|false|disabled)\b", re.I,
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class State:
    """``basis`` is where the value comes from: ``commits``, ``developer`` or ``none``."""

    name: str
    value: Value
    basis: Literal["commits", "developer", "none"]
    evidence: str


def is_document(path: str) -> bool:
    return _DOCS.search(path) is not None


def says_off(text: str) -> str | None:
    found = _OFF.search(text)
    return " ".join(found[0].split()) if found else None


def off_by_default(change: Change) -> str | None:
    """The words of the message that say so."""
    return says_off(change.message)


def _is_config(path: str) -> bool:
    name = PurePosixPath(path).name
    return (_CONFIG.fullmatch(name) is not None and not _NOT_CONFIG.fullmatch(name)
            and not is_test(path) and not is_document(path))  # fmt: skip


def status_of(changes: Sequence[Change], answers: Answers) -> tuple[State, ...]:
    """The five states of an item with these commits, in a fixed order."""
    paths = dict.fromkeys(p for c in changes for p in c.files)
    product = [p for p in paths if not is_test(p) and not is_document(p)]
    config = [p for p in paths if _is_config(p)]
    said = [(c, words) for c in changes if (words := off_by_default(c))]
    implemented = (
        State("implemented", "yes", "commits", f"{len(product)} files changed, such as "
              f"{product[0]}" if len(product) > 1 else f"{product[0]} changed")
        if product else State("implemented", "unknown", "none", "no product file changed")
    )  # fmt: skip
    configured = (
        State("configured", "yes", "commits", f"{config[0]} changed; what is set where the "
              "product runs is not known")
        if config else State("configured", "unknown", "none", "no configuration file changed")
    )  # fmt: skip
    if not said:
        disabled = State("disabled_by_default", "unknown", "none", "no message says so")
    else:
        text = f'{said[0][0].sha[:10]} says "{said[0][1]}"'
        if answers.switched in ("on", "off"):
            text += f"; the developer says it is switched {answers.switched} for the readers"
        disabled = State("disabled_by_default", "yes", "commits", text)
    return implemented, configured, disabled, *_live(answers.availability)


def _live(answer: Availability | None) -> tuple[State, State]:
    if answer is None or answer is Availability.UNKNOWN:
        asked = "the developer does not know" if answer else "commits cannot show this"
        return (State("deployed", "unknown", "none", asked),
                State("production_verified", "unknown", "none", asked))  # fmt: skip
    says = "stated by the developer"
    if answer is Availability.NOT_DEPLOYED:
        return (State("deployed", "no", "developer", says),
                State("production_verified", "no", "developer", says))  # fmt: skip
    checked = (
        State("production_verified", "yes", "developer", says)
        if answer is Availability.VERIFIED
        else State("production_verified", "unknown", "none", "the developer only said deployed")
    )
    return State("deployed", "yes", "developer", says), checked

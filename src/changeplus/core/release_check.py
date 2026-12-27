"""Checks between release wording and its evidence.

They catch missing or invented references, and words that the cited commits do not contain:
numbers, dates, benefits and promises. They cannot prove that a sentence is true or means the
same as its commit, which is why a person approves every release.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from changeplus.core.release_model import (
    VISIBLE,
    Audience,
    Entry,
    Evidence,
    Section,
    Tone,
    Wording,
)

CONCISE_LIMIT = 160


@dataclass(frozen=True, slots=True)
class Problem:
    """``strict`` problems cannot be confirmed away by the developer."""

    code: str
    message: str
    strict: bool = True


# -- structure ----------------------------------------------------------------


def check_entries(
    evidence: Evidence, entries: Sequence[Entry], sections: Mapping[str, Section], *,
    open_allowed: bool, left_out: Collection[str] = (),
) -> list[Problem]:  # fmt: skip
    """Every commit that needs a sentence is in exactly one entry of its own section.

    ``sections`` holds the developer's decisions and what follows from the items.
    ``open_allowed`` lets an entry about an unclassified commit suggest any section. ``left_out``
    are commits that the developer agreed not to describe.
    """
    known = {c.sha: sections.get(c.sha, c.section) for c in evidence.changes}
    used = Counter(sha for entry in entries for sha in entry.commits)
    problems = []
    for sha in used:
        if sha not in known:
            problems.append(Problem("not_in_range", f"{sha[:10]} is not a commit of this release"))
        elif used[sha] > 1:
            problems.append(Problem("used_twice", f"{sha[:10]} is in more than one entry"))
    for entry in entries:
        if entry.section not in VISIBLE:
            problems.append(Problem(
                "wrong_section", f"{entry.section} is not a section of the notes; internal "
                "changes are added by ChangePlus",
            ))  # fmt: skip
            continue
        for sha in entry.commits:
            actual = known.get(sha, entry.section)
            if actual is not entry.section and not (
                open_allowed and actual is Section.UNCLASSIFIED
            ):
                problems.append(Problem(
                    "wrong_section", f"{sha[:10]} belongs to {actual}, not {entry.section}"
                ))  # fmt: skip
    needed = {*VISIBLE, *([Section.UNCLASSIFIED] if open_allowed else [])}
    problems += [
        Problem("commit_omitted", f"{sha[:10]} ({section}) is missing from the entries")
        for sha, section in known.items()
        if section in needed and sha not in used and sha not in left_out
    ]
    return problems


# -- wording --------------------------------------------------------------------

_SHA = re.compile(r"\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b")
_PREFIX = re.compile(r"^\s*[a-z]+(\([^)]*\))?!?: ")
_CODE = re.compile(
    r"`|\b\w+\(\)|\b[a-z0-9]+_[a-z0-9_]+\b|\b[a-z]{2,}[A-Z]\w*"
    r"|\b[\w-]+\.(py|js|ts|tsx|jsx|java|go|rs|rb|php|cs|cpp|sql|json|ya?ml|toml|html|css|sh|md)\b"
    r"|(?<!\w)/?(\w[\w.-]*/){2,}\w+"
)
_LINK = re.compile(r"://|\bwww\.", re.I)
_JARGON = re.compile(
    r"\b(git|commits?|merged?|rebased?|pull requests?|repositor(y|ies)|refactor\w*|APIs?|SDK"
    r"|endpoints?|back-?end|front-?end|databases?|cach(e|ed|es|ing)|null|exceptions?|JSON|SQL"
    r"|regex|modules?|schemas?|migrations?|middleware|deploy\w*|runtime|stack traces?|threads?"
    r"|async\w*|compil\w+|dependenc(y|ies)|librar(y|ies)|unit tests?|CI|config\w*|parameters?"
    r"|variables?|codebase|source code|HTTP\w*|localhost)\b",
    re.I,
)

_CLAIMS = {
    "speed": r"fast\w*|quick\w*|speed\w*|performan\w*|instant\w*|slow\w*",
    "ease": r"eas(y|ier|ily|iest)|simpl(er|est|y|if\w*)|smooth\w*|seamless\w*|effortless\w*"
            r"|convenien\w*",
    "quality": r"better|best|reliab\w*|stab(le|ility)|robust\w*|enhanc\w*",
    "safety": r"secur\w*|saf(e|er|ety|ely)|protect\w*",
    "savings": r"sav(e|es|ed|ing|ings)|revenue|costs?|profit\w*|productiv\w*|efficien\w*|sales",
    "amount": r"increas\w*|reduc\w*|decreas\w*|boost\w*|doubl\w*|twice|tripl\w*|half|halv\w*",
    "everyone": r"everyone|everybody|(all|every|most|many) (\w+ )?(users?|customers?|clients?"
                r"|teams?|shoppers?|partners?)|always|never|guarantee\w*|completely|fully"
                r"|any ?where",
    "no action or issues": r"no (further )?(action|changes? (is|are) (needed|required))"
                           r"|nothing to do|(do|does) not need to|no (known )?(issues|problems"
                           r"|breaking)",
    "availability": r"released|now available|now live|launch\w*|rolled out|shipped",
    "dates": r"january|february|march \d|april|june|july|august|september|october|november"
             r"|december|(mon|tues|wednes|thurs|fri|satur|sun)day|deadline|soon|tomorrow|today"
             r"|next (week|month|year|quarter)|(week|month|year)s?",
    "praise": r"exciting|amazing|huge|major|significant\w*|dramatic\w*|powerful|great\w*|popular"
              r"|love\w*|enjoy\w*|satisf\w*|happ(y|ier)|requested|demand|benefit\w*",
}  # fmt: skip
_LIVE = re.compile(
    r"\b(now (available|live|enabled|active)|(is|are|went|goes|go|been) (now )?(live|deployed"
    r"|rolled out)|rolled out|deployed|in production|shipped|switched on|turned on)\b", re.I
)  # fmt: skip
"""A commit message cannot show this, even if it says so: it was written before the release."""

_CLAIM_PATTERNS = {kind: re.compile(rf"\b({p})\b", re.I) for kind, p in _CLAIMS.items()}
_ORDERED_NUMBERS = (
    "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
    "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen", "twenty",
)  # fmt: skip
_WORD_NUMBERS = {
    word: str(n)
    for n, word in enumerate(_ORDERED_NUMBERS, start=2)
}  # fmt: skip
_WORD_NUMBERS |= {"dozen": "12", "hundred": "100", "hundreds": "100", "thousand": "1000",
                  "thousands": "1000", "million": "1000000", "millions": "1000000"}  # fmt: skip
_NUMBER = re.compile(r"\d+(?:[.,:]\d+)*%?")


def _numbers(text: str) -> set[str]:
    words = (_WORD_NUMBERS.get(w) for w in re.findall(r"[a-z]+", text.casefold()))
    return {*_NUMBER.findall(text), *(w for w in words if w)}


def check_text(
    text: str, support: Iterable[str], *, audience: Audience, tone: Tone,
    paths: Iterable[str] = (), numbers: Iterable[str] = (), live: bool = False,
) -> list[Problem]:  # fmt: skip
    """Compare one sentence with the text it may rely on. ``numbers`` are allowed as well.
    ``live`` is whether the developer said that the release is deployed."""
    problems = []
    if not text.strip() or not text.isprintable():
        problems.append(Problem("bad_text", "the text must be one line of ordinary characters"))
    source = "\n".join(support)
    if _LINK.search(text) and not audience.reads_code:
        problems.append(Problem("link", "it contains a link", strict=False))
    if not audience.reads_code:
        names = {n for p in paths for n in (p, PurePosixPath(p).name) if "." in n or "/" in n}
        if _SHA.search(text):
            problems.append(Problem("technical_text", "remove the commit number"))
        if _PREFIX.match(text):
            problems.append(Problem("technical_text", "remove the prefix before the colon"))
        if _CODE.search(text) or any(name in text for name in names):
            problems.append(Problem("technical_text", "remove the file, folder or code name"))
        jargon = _JARGON.search(text)
        if jargon:
            problems.append(Problem("technical_word", f'"{jargon[0]}" is a technical word',
                                    strict=False))  # fmt: skip
    if tone is Tone.CONCISE and len(text) > CONCISE_LIMIT:
        problems.append(Problem("too_long", f"concise text has at most {CONCISE_LIMIT} characters",
                                strict=False))  # fmt: skip
    invented = _numbers(text) - _numbers(source) - set(numbers)
    if invented:
        problems.append(Problem("unsupported_number", "the commit messages do not contain "
                                f"{', '.join(sorted(invented))}", strict=False))  # fmt: skip
    said = None if live else _LIVE.search(text)
    if said:
        problems.append(Problem("unverified_status", f'"{said[0]}" is about where the release '
                                "runs, which commits cannot show", strict=False))  # fmt: skip
    for kind, pattern in _CLAIM_PATTERNS.items():
        claim = pattern.search(text)
        if claim and not pattern.search(source):
            problems.append(Problem("unsupported_claim", f'"{claim[0]}" ({kind}) is not in the '
                                    "commit messages", strict=False))  # fmt: skip
    return problems


def check_wording(
    evidence: Evidence, wording: Wording, sections: Mapping[str, Section], *, live: bool = False
) -> list[Problem]:
    """Everything an agent's wording must satisfy before it is stored, all of it strictly."""
    problems = check_entries(evidence, wording.entries, sections, open_allowed=True)
    messages = {c.sha: c.message for c in evidence.changes}
    paths = [p for c in evidence.changes for p in c.files]
    counts = Counter(e.section for e in wording.entries)
    numbers = {str(n) for n in (*counts.values(), sum(counts.values()))}
    label = [evidence.label] if evidence.label else []
    every = [*messages.values(), *label]

    def check(where: str, text: str, support: Iterable[str], counts_allowed: bool) -> None:
        for problem in check_text(
            text, support, audience=evidence.audience, tone=evidence.tone, paths=paths,
            numbers=numbers if counts_allowed else (), live=live,
        ):  # fmt: skip
            problems.append(Problem(problem.code, f"{where}: {problem.message}"))

    for number, entry in enumerate(wording.entries, start=1):
        check(f"entry {number}", entry.text, [messages.get(s, "") for s in entry.commits], False)
    for name in ("title", "summary", "impact"):
        text = getattr(wording, name)
        if text is not None:
            check(name, text, every, True)
    return problems

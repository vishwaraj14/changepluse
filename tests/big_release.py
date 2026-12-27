"""A made-up release of 150 commits, with the feature each commit really belongs to.

``topic`` is written by hand here. ``None`` means that the commit belongs to no other one. Messages
and files are varied on purpose: some features have a scope, some are only named, and some commits
share a word or a file without being related.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from tests.security.conftest import Lab

START = 1_796_083_200  # 2026-12-01T00:00:00Z
STEP = 4 * 3600  # six commits a day, so 150 commits are 25 days


@dataclass(frozen=True)
class Step:
    message: str
    files: tuple[str, ...]
    topic: str | None = None


_PARTS = ("add the first page", "show open entries", "send a reminder by email", "let owners edit",
          "print a summary", "remember the last filter", "show totals per month",
          "explain empty results")  # fmt: skip
_SCOPED = ("invoices", "calendar", "tickets", "gallery", "payroll", "surveys", "chat", "voucher")
_NAMED = ("warehouse", "subscription", "timesheet", "newsletter")
_UNRELATED = (
    "a dark color theme", "keyboard help on every screen", "a printable receipt",
    "French translations", "an undo button", "larger product photos", "sorting by price",
    "a map of the stores", "gift wrapping", "a welcome tour", "saved addresses",
    "a height filter", "barcode scanning", "a holiday banner", "delivery in the evening",
    "phone number checks", "a list of recent visits", "offline reading", "a currency choice",
    "colored labels",
)  # fmt: skip


def steps() -> list[Step]:
    found: list[Step] = []
    for name in _SCOPED:
        found += [Step(f"feat({name}): {part}", (f"src/{name}/{n % 3}.txt",), name)
                  for n, part in enumerate(_PARTS)]  # fmt: skip
        # In the same area, but nothing shows that it is about the new feature.
        found.append(Step(f"fix({name}): keep the {name} title in one line",
                          (f"src/{name}/title.txt",), f"{name} fix"))  # fmt: skip
    for name in _NAMED:
        found += [Step(f"{'feat: ' if n % 2 else ''}{part.capitalize()} for the {name}",
                       (f"src/{name}/{n % 2}.txt",), name)
                  for n, part in enumerate(_PARTS[:6])]  # fmt: skip
    found += [Step(f"feat: offer {text}", (f"src/misc/{n}.txt", "CHANGELOG.md"))
              for n, text in enumerate(_UNRELATED)]  # fmt: skip
    found += [Step(f"chore: tidy up number {n}", (f"tools/{n}.txt",)) for n in range(14)]
    found += [Step(f"docs: describe step {n}", (f"docs/{n}.md",)) for n in range(8)]
    found += [Step(f"feat(ui): move box {n}", (f"src/box{n}.txt",)) for n in range(6)]
    found += [Step(m, (f"x/{m}.txt",)) for m in ("wip", "SS1", "A", "more", "stuff")]
    found.append(Step("feat!: ask for a login\n\nBREAKING CHANGE: sign in first", ("src/in.txt",)))
    # Taken in turn from both ends, so that related commits are far from each other.
    order = [found[i // 2] if i % 2 else found[-1 - i // 2] for i in range(len(found))]
    order.append(Step("feat: try live video\n\nIt is disabled by default.", ("src/video.txt",)))
    return order


def build(lab: Lab, name: str = "big", *, made: list[Step] | None = None) -> tuple[Path, str]:
    """The repository, and the commit before the release."""
    repo = lab.repo(name)
    base = lab.shas(repo)[0]
    data = []
    for n, step in enumerate(made if made is not None else steps()):
        message = step.message.encode()
        when = f"{START + n * STEP} +0000"
        data.append(b"commit refs/heads/main\nauthor Ann <ann@example.invalid> %b\n"
                    b"committer Ann <ann@example.invalid> %b\ndata %d\n%b\n"
                    % (when.encode(), when.encode(), len(message), message))  # fmt: skip
        if n == 0:
            data.append(b"from %b\n" % base.encode())
        for path in step.files:
            text = f"{n}\n".encode()
            data.append(b"M 100644 inline %b\ndata %d\n%b\n" % (path.encode(), len(text), text))
    lab.plain(repo, "fast-import", "--quiet", stdin=b"".join(data))
    lab.plain(repo, "reset", "-q", "--hard")
    return repo, base

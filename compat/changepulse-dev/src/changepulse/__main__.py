"""``changepulse`` and ``python -m changepulse``: a hint for people, then ``changeplus``."""

from __future__ import annotations

import sys

from changeplus.cli.main import main as changeplus

_HINT = (
    "ChangePulse is now called ChangePlus. This command still works. To switch, run:\n"
    "  uv tool uninstall changepulse-dev && uv tool install changeplus-dev\n"
)


def main() -> None:
    # Not for programs: an AI assistant or a script that starts this has nobody to read it.
    if sys.stderr.isatty():
        sys.stderr.write(_HINT)
    changeplus()


if __name__ == "__main__":
    main()

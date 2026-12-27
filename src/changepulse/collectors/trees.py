"""Which source files existed at a commit."""

from __future__ import annotations

import re

from changepulse.analysis.languages import is_private, language_of
from changepulse.collectors.git import GitRepository
from changepulse.models import GitParseError

_ENTRY = re.compile(rb"([0-7]{6}) (blob|commit|tree) ([0-9a-f]{40})\t(.+)", re.DOTALL)


def source_files(repo: GitRepository, commit: str) -> dict[str, str]:
    """Path and content id of every supported source file. Links and submodules are left out."""
    found = {}
    for item in repo.run("ls-tree", "-r", "-z", "--full-tree", commit).stdout.split(b"\0")[:-1]:
        entry = _ENTRY.fullmatch(item)
        if entry is None:
            raise GitParseError("cannot read git's list of files")
        path = entry[4].decode("utf-8", "backslashreplace")
        if entry[1] in (b"100644", b"100755") and language_of(path) and not is_private(path):
            found[path] = entry[3].decode("ascii")
    return found

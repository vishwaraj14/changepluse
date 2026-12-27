"""What the tools of the MCP server have in common."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from typing import Annotated

from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from changeplus.core.dates import parse_report_date
from changeplus.models import ChangePlusError

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)

Repository = Annotated[
    str | None,
    Field(max_length=4096, description="Repository name. Omit it for the current project."),
]
Author = Annotated[
    str | None,
    Field(max_length=200, description='Only this author: a name or email as in commits, or "me" '
          "for the user, if they set their name in ChangePlus's settings."),
]  # fmt: skip
Day = Annotated[
    str | None, Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="A date, YYYY-MM-DD.")
]


@contextmanager
def errors() -> Iterator[None]:
    try:
        yield
    except ChangePlusError as exc:
        raise ToolError(f"[{exc.code}] {exc}") from None


def day(text: str | None) -> date | None:
    return None if text is None else parse_report_date(text)

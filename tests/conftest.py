"""Shared fixtures.

Every test runs under a socket guard: any attempt to open a network connection fails
the test. ChangePulse must never touch the network.
"""

from __future__ import annotations

import socket
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta

import pytest

from changepulse.models import Commit, GitTimestamp, Person

FIXED_NOW = datetime(2026, 12, 21, 18, 30, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Fail any test that tries to connect anywhere (Unix sockets included)."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("network access attempted during a test")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    yield


@pytest.fixture
def now() -> datetime:
    return FIXED_NOW


def sha_for(n: int) -> str:
    """A valid, deterministic 40-hex SHA for test data."""
    return f"{n:040x}"


CommitFactory = Callable[..., Commit]


@pytest.fixture
def make_commit() -> CommitFactory:
    """Build a valid commit; override any field with keyword arguments."""

    def factory(
        n: int = 1,
        *,
        parents: tuple[str, ...] | None = None,
        author_utc: datetime = FIXED_NOW - timedelta(hours=1),
        author_offset: int = 0,
        committer_utc: datetime | None = None,
        committer_offset: int = 0,
        subject: str = "Subject",
        body: str = "",
    ) -> Commit:
        return Commit(
            sha=sha_for(n),
            parents=parents if parents is not None else ((sha_for(n - 1),) if n > 1 else ()),
            author=Person("Ada", "ada@example.invalid"),
            author_date=GitTimestamp(author_utc, author_offset),
            committer=Person("Ada", "ada@example.invalid"),
            committer_date=GitTimestamp(committer_utc or author_utc, committer_offset),
            subject=subject,
            body=body,
        )

    return factory

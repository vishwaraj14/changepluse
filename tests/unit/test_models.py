from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from changepulse.models import (
    ActivityDateField,
    ChangePulseError,
    Checkpoint,
    Collection,
    Commit,
    ConfigError,
    FileChange,
    FileStatus,
    GitTimestamp,
    InvalidModelError,
    NewRun,
    Person,
    RunKind,
    detached_ref_name,
    validate_sha,
)
from tests.conftest import FIXED_NOW, CommitFactory, sha_for


class TestShaValidation:
    def test_accepts_full_lowercase_sha1(self) -> None:
        assert validate_sha("a" * 40) == "a" * 40

    @pytest.mark.parametrize(
        "value",
        [
            "a" * 39,  # abbreviated
            "a" * 64,  # SHA-256 object name
            "A" * 40,  # uppercase
            "g" * 40,  # not hex
            " " + "a" * 39,
            "a" * 40 + "\n",
            "--output=x".ljust(40, "a"),  # option-like
            None,
            123,
        ],
    )
    def test_refuses_anything_else(self, value: object) -> None:
        with pytest.raises(InvalidModelError):
            validate_sha(value)

    def test_detached_ref_name(self) -> None:
        assert detached_ref_name(sha_for(7)) == f"HEAD@{sha_for(7)}"


class TestGitTimestamp:
    def test_requires_utc(self) -> None:
        ist = timezone(timedelta(hours=5, minutes=30))
        with pytest.raises(InvalidModelError):
            GitTimestamp(datetime(2026, 1, 1, tzinfo=ist), 330)
        with pytest.raises(InvalidModelError):
            GitTimestamp(datetime(2026, 1, 1), 0)  # naive

    def test_keeps_offsets_python_cannot_represent(self) -> None:
        ts = GitTimestamp(datetime(2026, 1, 1, tzinfo=UTC), 99 * 60 + 59)
        assert ts.offset_minutes == 5999

    def test_refuses_bool_offset(self) -> None:
        with pytest.raises(InvalidModelError):
            GitTimestamp(datetime(2026, 1, 1, tzinfo=UTC), True)


class TestCommit:
    def test_root_merge_and_octopus(self, make_commit: CommitFactory) -> None:
        root = make_commit(1)
        assert root.is_root and not root.is_merge
        merge = make_commit(3, parents=(sha_for(1), sha_for(2)))
        assert merge.is_merge
        octopus = make_commit(10, parents=tuple(sha_for(i) for i in range(1, 9)))
        assert octopus.is_merge and len(octopus.parents) == 8

    def test_hundred_parents_are_allowed(self, make_commit: CommitFactory) -> None:
        commit = make_commit(500, parents=tuple(sha_for(i) for i in range(1, 101)))
        assert len(commit.parents) == 100

    def test_refuses_duplicate_or_self_parent(self, make_commit: CommitFactory) -> None:
        with pytest.raises(InvalidModelError):
            make_commit(3, parents=(sha_for(1), sha_for(1)))
        with pytest.raises(InvalidModelError):
            make_commit(3, parents=(sha_for(3),))

    def test_refuses_list_parents(self) -> None:
        ts = GitTimestamp(FIXED_NOW, 0)
        with pytest.raises(InvalidModelError):
            Commit(
                sha=sha_for(2),
                parents=[sha_for(1)],  # type: ignore[arg-type]
                author=Person("", ""),
                author_date=ts,
                committer=Person("", ""),
                committer_date=ts,
                subject="",
                body="",
            )

    def test_empty_author_and_message_are_valid(self) -> None:
        ts = GitTimestamp(FIXED_NOW, 0)
        commit = Commit(sha_for(1), (), Person("", ""), ts, Person("", ""), ts, "", "")
        assert commit.subject == "" and commit.author.name == ""

    def test_activity_date_selects_field(self, make_commit: CommitFactory) -> None:
        author = FIXED_NOW - timedelta(days=3)
        commit = make_commit(1, author_utc=author, committer_utc=FIXED_NOW)
        assert commit.activity_date(ActivityDateField.AUTHOR).utc == author
        assert commit.activity_date(ActivityDateField.COMMITTER).utc == FIXED_NOW

    def test_is_frozen(self, make_commit: CommitFactory) -> None:
        commit = make_commit(1)
        with pytest.raises(AttributeError):
            commit.subject = "changed"  # type: ignore[misc]


class TestFileChange:
    def test_binary_has_no_counts(self) -> None:
        change = FileChange(sha_for(1), 0, b"logo.png", FileStatus.ADDED, None, None)
        assert change.is_binary

    def test_counts_must_be_paired_and_non_negative(self) -> None:
        with pytest.raises(InvalidModelError):
            FileChange(sha_for(1), 0, b"a", FileStatus.MODIFIED, 1, None)
        with pytest.raises(InvalidModelError):
            FileChange(sha_for(1), 0, b"a", FileStatus.MODIFIED, -1, 0)

    def test_old_path_only_for_rename_and_copy(self) -> None:
        FileChange(sha_for(1), 0, b"new", FileStatus.RENAMED, 0, 0, old_path_bytes=b"old")
        with pytest.raises(InvalidModelError):
            FileChange(sha_for(1), 0, b"new", FileStatus.RENAMED, 0, 0)
        with pytest.raises(InvalidModelError):
            FileChange(sha_for(1), 0, b"a", FileStatus.MODIFIED, 0, 0, old_path_bytes=b"b")

    @pytest.mark.parametrize(
        ("raw", "shown"),
        [
            (b"plain.txt", "plain.txt"),
            (b"tab\there", "tab\there"),
            (b"new\nline", "new\nline"),
            (b"\xff\xfeinvalid", "\\xff\\xfeinvalid"),
            ("日本語/ファイル".encode(), "日本語/ファイル"),
        ],
    )
    def test_path_display_is_lossless(self, raw: bytes, shown: str) -> None:
        change = FileChange(sha_for(1), 0, raw, FileStatus.ADDED, 1, 0)
        assert change.path_display == shown
        assert change.path_bytes == raw

    def test_empty_path_refused(self) -> None:
        with pytest.raises(InvalidModelError):
            FileChange(sha_for(1), 0, b"", FileStatus.ADDED, 0, 0)


class TestCollection:
    def test_valid_collection(self, make_commit: CommitFactory) -> None:
        commits = (make_commit(1), make_commit(2))
        changes = (FileChange(sha_for(2), 0, b"a", FileStatus.MODIFIED, 1, 1),)
        collection = Collection("/repo", "refs/heads/main", None, sha_for(2), commits, changes, FIXED_NOW)
        assert not collection.is_empty

    def test_refuses_duplicate_commits(self, make_commit: CommitFactory) -> None:
        with pytest.raises(InvalidModelError):
            Collection("/r", "main", None, None, (make_commit(1), make_commit(1)), (), FIXED_NOW)

    def test_refuses_file_change_for_unknown_commit(self, make_commit: CommitFactory) -> None:
        change = FileChange(sha_for(9), 0, b"a", FileStatus.ADDED, 1, 0)
        with pytest.raises(InvalidModelError):
            Collection("/r", "main", None, None, (make_commit(1),), (change,), FIXED_NOW)

    def test_refuses_duplicate_entry_position(self, make_commit: CommitFactory) -> None:
        a = FileChange(sha_for(1), 0, b"a", FileStatus.ADDED, 1, 0)
        b = FileChange(sha_for(1), 0, b"b", FileStatus.ADDED, 1, 0)
        with pytest.raises(InvalidModelError):
            Collection("/r", "main", None, None, (make_commit(1),), (a, b), FIXED_NOW)

    def test_empty_collection(self) -> None:
        assert Collection("/r", "main", None, None, (), (), FIXED_NOW).is_empty


class TestCheckpointAndRun:
    def test_checkpoint_validation(self) -> None:
        Checkpoint(1, "refs/heads/main", sha_for(1), "run-1", FIXED_NOW)
        with pytest.raises(InvalidModelError):
            Checkpoint(1, "", sha_for(1), "run-1", FIXED_NOW)
        with pytest.raises(InvalidModelError):
            Checkpoint(1, "main", "abc", "run-1", FIXED_NOW)

    def test_new_run_validation(self) -> None:
        NewRun("r1", RunKind.DAILY, FIXED_NOW, to_sha=sha_for(1))
        with pytest.raises(InvalidModelError):
            NewRun("", RunKind.DAILY, FIXED_NOW)
        with pytest.raises(InvalidModelError):
            NewRun("r1", RunKind.DAILY, FIXED_NOW, from_sha="HEAD")


class TestErrors:
    def test_structured_form(self) -> None:
        err = ConfigError("bad key", hint="remove it")
        assert err.to_dict() == {"code": "config_invalid", "message": "bad key", "hint": "remove it"}
        assert "hint: remove it" in str(err)
        assert isinstance(err, ChangePulseError)

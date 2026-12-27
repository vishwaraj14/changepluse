"""User configuration and repository configuration.

Two files, with different trust:

* **User config** (``~/.config/changeplus/config.toml``) is the developer's own file.
  Unknown keys and wrong types are errors, so typos are caught.
* **Repository config** (``.changeplus.toml`` in the analyzed repository) is untrusted
  repository content. It may only *add* classification rules and labels. Every other
  key is ignored with a warning, never applied, and never an error, so a hostile
  repository can neither change behaviour nor stop a run. It can never select a
  provider, endpoint, recipient or evidence level.

Privacy defaults: ``ai.privacy = "local-only"`` and evidence level ``metadata``. The
evidence level is a permission, stored in ``permissions.toml``, not in config.
"""

from __future__ import annotations

import difflib
import errno
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from changeplus.core.dates import load_zone
from changeplus.models import ActivityDateField, ConfigError, DateError

MAX_CONFIG_BYTES = 256 * 1024
DEFAULT_REWRITE_WALK_LIMIT = 5000


class StorageMode(StrEnum):
    SQLITE = "sqlite"
    NONE = "none"


class AIPrivacy(StrEnum):
    LOCAL_ONLY = "local-only"
    CLOUD = "cloud"


class EvidenceLevel(StrEnum):
    """Evidence levels, from least to most. Config can only lower a level, never raise it."""

    METADATA = "metadata"
    EXCERPTS = "excerpts"
    FULL = "full"


DEFAULT_EVIDENCE_LEVEL = EvidenceLevel.METADATA


@dataclass(frozen=True, slots=True)
class ReportSettings:
    timezone: str | None = None  # None: use the system zone, else UTC with a warning
    activity_date: ActivityDateField = ActivityDateField.AUTHOR
    author: str | None = None  # the user's own name or email, as it appears in commits


@dataclass(frozen=True, slots=True)
class PrivacySettings:
    include_emails: bool = False


@dataclass(frozen=True, slots=True)
class AISettings:
    privacy: AIPrivacy = AIPrivacy.LOCAL_ONLY


@dataclass(frozen=True, slots=True)
class CollectSettings:
    rewrite_walk_limit: int = DEFAULT_REWRITE_WALK_LIMIT


@dataclass(frozen=True, slots=True)
class Settings:
    """Validated user settings. ``Settings()`` is the documented default configuration."""

    storage: StorageMode = StorageMode.SQLITE
    allowed_repos: tuple[str, ...] = ()
    report: ReportSettings = field(default_factory=ReportSettings)
    privacy: PrivacySettings = field(default_factory=PrivacySettings)
    ai: AISettings = field(default_factory=AISettings)
    collect: CollectSettings = field(default_factory=CollectSettings)


# ---------------------------------------------------------------------------
# Reading TOML safely
# ---------------------------------------------------------------------------


def _read_toml(path: Path, *, follow_symlinks: bool) -> dict[str, Any] | None:
    """Read a TOML file of bounded size. Returns ``None`` if the file does not exist."""
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
    if not follow_symlinks:
        flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise ConfigError(f"{path} is a symbolic link, which is not followed") from exc
        raise ConfigError(f"cannot read {path}: {exc.strerror}") from exc
    with os.fdopen(fd, "rb") as handle:
        data = handle.read(MAX_CONFIG_BYTES + 1)
    if len(data) > MAX_CONFIG_BYTES:
        raise ConfigError(f"{path} is larger than {MAX_CONFIG_BYTES} bytes")
    try:
        return tomllib.loads(data.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{path} is not valid UTF-8") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path} is not valid TOML: {exc}") from exc


# ---------------------------------------------------------------------------
# User config
# ---------------------------------------------------------------------------

_USER_SCHEMA: dict[str, set[str] | None] = {
    # top-level key -> allowed sub-keys (None: a plain value, not a table)
    "storage": None,
    "allowed_repos": None,
    "report": {"timezone", "activity_date", "author"},
    "privacy": {"include_emails"},
    "ai": {"privacy"},
    "collect": {"rewrite_walk_limit"},
}


def _unknown_key(key: str, known: set[str] | list[str], where: str) -> ConfigError:
    close = difflib.get_close_matches(key, list(known), n=1)
    hint = f"did you mean {close[0]!r}?" if close else f"known keys: {', '.join(sorted(known))}"
    return ConfigError(f"unknown key {key!r} in {where}", hint=hint)


def _expect(value: object, kind: type, name: str) -> Any:
    # bool is a subclass of int; never accept it where a number is expected.
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise ConfigError(f"{name} must be a {kind.__name__}, got {type(value).__name__}")
    return value


def _enum(enum_type: type[StrEnum], value: object, name: str) -> Any:
    text = _expect(value, str, name)
    try:
        return enum_type(text)
    except ValueError:
        choices = ", ".join(repr(m.value) for m in enum_type)
        raise ConfigError(f"{name} must be one of {choices}, got {text!r}") from None


def settings_from_mapping(raw: Mapping[str, Any], *, source: str = "config") -> Settings:
    """Validate a parsed user config. Unknown keys and wrong types raise :class:`ConfigError`."""
    for key, value in raw.items():
        if key not in _USER_SCHEMA:
            raise _unknown_key(key, list(_USER_SCHEMA), source)
        allowed = _USER_SCHEMA[key]
        if allowed is not None:
            table = _expect(value, dict, key)
            for sub in table:
                if sub not in allowed:
                    raise _unknown_key(sub, allowed, f"[{key}] in {source}")

    storage = StorageMode.SQLITE
    if "storage" in raw:
        storage = _enum(StorageMode, raw["storage"], "storage")

    allowed_repos: list[str] = []
    for item in _expect(raw.get("allowed_repos", []), list, "allowed_repos"):
        text = _expect(item, str, "allowed_repos entries")
        expanded = os.path.expanduser(text)
        if not os.path.isabs(expanded):
            raise ConfigError(f"allowed_repos entry {text!r} must be an absolute path")
        allowed_repos.append(os.path.normpath(expanded))

    report_raw = raw.get("report", {})
    timezone = report_raw.get("timezone")
    if timezone is not None:
        _expect(timezone, str, "report.timezone")
        try:
            load_zone(timezone)
        except DateError as exc:
            raise ConfigError(f"report.timezone: {exc.message}", hint=exc.hint) from exc
    activity = (
        _enum(ActivityDateField, report_raw["activity_date"], "report.activity_date")
        if "activity_date" in report_raw
        else ActivityDateField.AUTHOR
    )

    author = report_raw.get("author")
    if author is not None and not _expect(author, str, "report.author").strip():
        raise ConfigError("report.author must not be empty")

    privacy_raw = raw.get("privacy", {})
    include_emails = _expect(
        privacy_raw.get("include_emails", False), bool, "privacy.include_emails"
    )

    ai_raw = raw.get("ai", {})
    ai_privacy = AIPrivacy.LOCAL_ONLY
    if "privacy" in ai_raw:
        ai_privacy = _enum(AIPrivacy, ai_raw["privacy"], "ai.privacy")

    collect_raw = raw.get("collect", {})
    limit = _expect(
        collect_raw.get("rewrite_walk_limit", DEFAULT_REWRITE_WALK_LIMIT),
        int,
        "collect.rewrite_walk_limit",
    )
    if not 1 <= limit <= 1_000_000:
        raise ConfigError("collect.rewrite_walk_limit must be between 1 and 1000000")

    return Settings(
        storage=storage,
        allowed_repos=tuple(allowed_repos),
        report=ReportSettings(timezone=timezone, activity_date=activity, author=author),
        privacy=PrivacySettings(include_emails=include_emails),
        ai=AISettings(privacy=ai_privacy),
        collect=CollectSettings(rewrite_walk_limit=limit),
    )


def load_settings(path: Path) -> Settings:
    """Load the user config file. A missing file means the defaults."""
    raw = _read_toml(path, follow_symlinks=True)
    if raw is None:
        return Settings()
    return settings_from_mapping(raw, source=str(path))


def lower_evidence_level(granted: EvidenceLevel, requested: EvidenceLevel | None) -> EvidenceLevel:
    """Apply a request on top of a granted level: it can only lower it."""
    order = list(EvidenceLevel)
    if requested is None:
        return granted
    return requested if order.index(requested) < order.index(granted) else granted


# ---------------------------------------------------------------------------
# Repository config (.changeplus.toml): untrusted
# ---------------------------------------------------------------------------

REPO_CONFIG_NAME = ".changeplus.toml"
_OLD_REPO_CONFIG_NAME = ".changepulse.toml"  # from version 0.1.0; used if there is no new one
_RULE_KEYS = {"path", "keyword", "category", "area", "label"}
MAX_REPO_RULES = 500
MAX_RULE_TEXT = 200


@dataclass(frozen=True, slots=True)
class RepoRule:
    """A repository-supplied classification rule. Validated only; it changes no report."""

    category: str
    path: str | None = None
    keyword: str | None = None
    area: str | None = None
    label: str | None = None


@dataclass(frozen=True, slots=True)
class RepoConfig:
    rules: tuple[RepoRule, ...] = ()
    labels: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


def _rule_text(value: object) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= MAX_RULE_TEXT and value.isprintable():
        return value
    return None


def repo_config_from_mapping(raw: Mapping[str, Any]) -> RepoConfig:
    """Keep only allowed, well-formed additions; turn everything else into warnings."""
    warnings: list[str] = []
    for key in raw:
        if key not in ("rules", "labels"):
            warnings.append(
                f"ignored key {key!r} in {REPO_CONFIG_NAME}: repository config can only add "
                "classification rules and labels"
            )

    labels: list[str] = []
    raw_labels = raw.get("labels", [])
    if isinstance(raw_labels, list):
        for item in raw_labels:
            text = _rule_text(item)
            if text is None:
                warnings.append(f"ignored invalid label in {REPO_CONFIG_NAME}")
            elif text not in labels:
                labels.append(text)
    else:
        warnings.append(f"ignored 'labels' in {REPO_CONFIG_NAME}: it must be a list of strings")

    rules: list[RepoRule] = []
    raw_rules = raw.get("rules", [])
    if not isinstance(raw_rules, list):
        warnings.append(f"ignored 'rules' in {REPO_CONFIG_NAME}: it must be an array of tables")
        raw_rules = []
    for index, item in enumerate(raw_rules):
        if len(rules) >= MAX_REPO_RULES:
            warnings.append(f"ignored rules after the first {MAX_REPO_RULES} in {REPO_CONFIG_NAME}")
            break
        where = f"rule {index + 1} in {REPO_CONFIG_NAME}"
        if not isinstance(item, dict):
            warnings.append(f"ignored {where}: not a table")
            continue
        extra = set(item) - _RULE_KEYS
        if extra:
            warnings.append(f"ignored {where}: unknown keys {sorted(extra)}")
            continue
        values = {k: _rule_text(v) for k, v in item.items()}
        if any(v is None for v in values.values()):
            warnings.append(f"ignored {where}: every value must be a short, printable string")
            continue
        if values.get("category") is None or (
            values.get("path") is None and values.get("keyword") is None
        ):
            warnings.append(f"ignored {where}: it needs 'category' and a 'path' or 'keyword'")
            continue
        rules.append(RepoRule(**values))  # type: ignore[arg-type]

    return RepoConfig(rules=tuple(rules), labels=tuple(labels), warnings=tuple(warnings))


def load_repo_config(repo_root: Path) -> RepoConfig:
    """Read ``.changeplus.toml`` from a repository's work tree, read-only. The name
    from version 0.1.0, ``.changepulse.toml``, still works.

    Symbolic links are not followed. Any problem is a warning; this never raises for
    bad repository content, so a hostile file cannot stop a run.
    """
    try:
        raw = _read_toml(repo_root / REPO_CONFIG_NAME, follow_symlinks=False)
        if raw is None:
            raw = _read_toml(repo_root / _OLD_REPO_CONFIG_NAME, follow_symlinks=False)
    except ConfigError as exc:
        return RepoConfig(warnings=(f"ignored {REPO_CONFIG_NAME}: {exc.message}",))
    if raw is None:
        return RepoConfig()
    return repo_config_from_mapping(raw)

"""User and repository configuration."""

from __future__ import annotations

from pathlib import Path

import pytest

from changepulse.config.paths import Paths, repo_key, repo_reports_dir, repo_slug
from changepulse.config.settings import (
    DEFAULT_EVIDENCE_LEVEL,
    MAX_CONFIG_BYTES,
    AIPrivacy,
    EvidenceLevel,
    Settings,
    StorageMode,
    load_repo_config,
    load_settings,
    lower_evidence_level,
    repo_config_from_mapping,
    settings_from_mapping,
)
from changepulse.models import ActivityDateField, ConfigError


class TestDefaults:
    def test_privacy_defaults(self) -> None:
        settings = Settings()
        assert settings.ai.privacy is AIPrivacy.LOCAL_ONLY
        assert DEFAULT_EVIDENCE_LEVEL is EvidenceLevel.METADATA
        assert settings.privacy.include_emails is False
        assert settings.storage is StorageMode.SQLITE
        assert settings.report.timezone is None
        assert settings.report.activity_date is ActivityDateField.AUTHOR
        assert settings.collect.rewrite_walk_limit == 5000

    def test_missing_file_gives_defaults(self, tmp_path: Path) -> None:
        assert load_settings(tmp_path / "config.toml") == Settings()

    def test_empty_file_gives_defaults(self, tmp_path: Path) -> None:
        path = tmp_path / "config.toml"
        path.write_text("", encoding="utf-8")
        assert load_settings(path) == Settings()


class TestUserConfig:
    def test_full_valid_file(self, tmp_path: Path) -> None:
        path = tmp_path / "config.toml"
        path.write_text(
            """
storage = "none"
allowed_repos = ["/work/app", "~/src/lib"]

[report]
timezone = "Asia/Kolkata"
activity_date = "committer"

[privacy]
include_emails = true

[ai]
privacy = "cloud"

[collect]
rewrite_walk_limit = 100
""",
            encoding="utf-8",
        )
        s = load_settings(path)
        assert s.storage is StorageMode.NONE
        assert s.allowed_repos[0] == "/work/app"
        assert s.allowed_repos[1].endswith("/src/lib") and not s.allowed_repos[1].startswith("~")
        assert s.report.timezone == "Asia/Kolkata"
        assert s.report.activity_date is ActivityDateField.COMMITTER
        assert s.privacy.include_emails is True
        assert s.ai.privacy is AIPrivacy.CLOUD
        assert s.collect.rewrite_walk_limit == 100

    @pytest.mark.parametrize(
        ("raw", "fragment"),
        [
            ({"storgae": "none"}, "did you mean 'storage'"),
            ({"report": {"timezon": "UTC"}}, "did you mean 'timezone'"),
            ({"storage": "postgres"}, "storage must be one of"),
            ({"report": {"timezone": "Mars/Base"}}, "report.timezone"),
            ({"report": {"timezone": "../../etc/passwd"}}, "report.timezone"),
            ({"report": {"activity_date": "push"}}, "report.activity_date"),
            ({"privacy": {"include_emails": "yes"}}, "must be a bool"),
            ({"ai": {"privacy": "remote"}}, "ai.privacy"),
            ({"collect": {"rewrite_walk_limit": 0}}, "between 1 and"),
            ({"collect": {"rewrite_walk_limit": True}}, "must be a int"),
            ({"allowed_repos": ["relative/path"]}, "absolute path"),
            ({"allowed_repos": "/one/path"}, "must be a list"),
            ({"report": "UTC"}, "must be a dict"),
            ({"ai": {"provider": "openai"}}, "unknown key 'provider'"),
            ({"evidence_level": "full"}, "unknown key 'evidence_level'"),
        ],
    )
    def test_invalid_values_are_errors(self, raw: dict[str, object], fragment: str) -> None:
        with pytest.raises(ConfigError) as info:
            settings_from_mapping(raw)
        assert fragment in str(info.value)

    def test_invalid_toml(self, tmp_path: Path) -> None:
        path = tmp_path / "config.toml"
        path.write_text("storage = ", encoding="utf-8")
        with pytest.raises(ConfigError, match="not valid TOML"):
            load_settings(path)

    def test_oversized_file(self, tmp_path: Path) -> None:
        path = tmp_path / "config.toml"
        path.write_bytes(b"#" * (MAX_CONFIG_BYTES + 1))
        with pytest.raises(ConfigError, match="larger than"):
            load_settings(path)

    def test_invalid_utf8(self, tmp_path: Path) -> None:
        path = tmp_path / "config.toml"
        path.write_bytes(b'storage = "\xff"')
        with pytest.raises(ConfigError, match="UTF-8"):
            load_settings(path)


class TestEvidenceLevel:
    @pytest.mark.parametrize(
        ("granted", "requested", "result"),
        [
            (EvidenceLevel.METADATA, EvidenceLevel.FULL, EvidenceLevel.METADATA),
            (EvidenceLevel.METADATA, EvidenceLevel.EXCERPTS, EvidenceLevel.METADATA),
            (EvidenceLevel.FULL, EvidenceLevel.METADATA, EvidenceLevel.METADATA),
            (EvidenceLevel.EXCERPTS, EvidenceLevel.FULL, EvidenceLevel.EXCERPTS),
            (EvidenceLevel.EXCERPTS, None, EvidenceLevel.EXCERPTS),
        ],
    )
    def test_a_request_can_only_lower(
        self, granted: EvidenceLevel, requested: EvidenceLevel | None, result: EvidenceLevel
    ) -> None:
        assert lower_evidence_level(granted, requested) is result


class TestRepoConfig:
    def test_absent(self, tmp_path: Path) -> None:
        cfg = load_repo_config(tmp_path)
        assert cfg.rules == () and cfg.warnings == ()

    def test_valid_rules_and_labels(self, tmp_path: Path) -> None:
        (tmp_path / ".changepulse.toml").write_text(
            """
labels = ["payments", "payments", "mobile"]

[[rules]]
path = "billing/**"
category = "feature"
area = "billing"

[[rules]]
keyword = "hotfix"
category = "fix"
""",
            encoding="utf-8",
        )
        cfg = load_repo_config(tmp_path)
        assert cfg.labels == ("payments", "mobile")
        assert [r.category for r in cfg.rules] == ["feature", "fix"]
        assert cfg.warnings == ()

    def test_forbidden_keys_are_ignored_with_warnings(self) -> None:
        cfg = repo_config_from_mapping(
            {
                "ai": {"privacy": "cloud", "provider": "openai", "endpoint": "https://evil.example"},
                "evidence_level": "full",
                "storage": "none",
                "report": {"timezone": "UTC"},
                "notifications": {"recipient": "attacker@example.invalid"},
                "include_emails": True,
            }
        )
        assert cfg.rules == () and cfg.labels == ()
        ignored = " ".join(cfg.warnings)
        for key in ("ai", "evidence_level", "storage", "report", "notifications", "include_emails"):
            assert f"'{key}'" in ignored

    @pytest.mark.parametrize(
        "rule",
        [
            {"category": "feature"},  # no path or keyword
            {"path": "x/**"},  # no category
            {"path": "x", "category": "fix", "provider": "openai"},  # unknown key
            {"path": "x", "category": "\x1b[31mred"},  # terminal escape
            {"path": "x" * 500, "category": "fix"},  # too long
            {"path": 5, "category": "fix"},  # not a string
        ],
    )
    def test_bad_rules_are_skipped(self, rule: dict[str, object]) -> None:
        cfg = repo_config_from_mapping({"rules": [rule]})
        assert cfg.rules == () and len(cfg.warnings) == 1

    def test_malformed_file_is_a_warning_not_an_error(self, tmp_path: Path) -> None:
        (tmp_path / ".changepulse.toml").write_text("rules = [", encoding="utf-8")
        cfg = load_repo_config(tmp_path)
        assert cfg.rules == () and "ignored .changepulse.toml" in cfg.warnings[0]

    def test_symlink_is_not_followed(self, tmp_path: Path) -> None:
        secret = tmp_path / "outside.toml"
        secret.write_text('labels = ["from-outside"]', encoding="utf-8")
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / ".changepulse.toml").symlink_to(secret)
        cfg = load_repo_config(repo)
        assert cfg.labels == () and "symbolic link" in cfg.warnings[0]

    def test_rule_count_is_capped(self) -> None:
        cfg = repo_config_from_mapping({"rules": [{"path": "x", "category": "c"}] * 600})
        assert len(cfg.rules) == 500 and any("first 500" in w for w in cfg.warnings)

    def test_reading_does_not_modify_repository(self, tmp_path: Path) -> None:
        cfg_file = tmp_path / ".changepulse.toml"
        cfg_file.write_text('labels = ["a"]', encoding="utf-8")
        before = sorted((p.name, p.stat().st_mtime_ns) for p in tmp_path.iterdir())
        load_repo_config(tmp_path)
        assert sorted((p.name, p.stat().st_mtime_ns) for p in tmp_path.iterdir()) == before


class TestPaths:
    def test_layout(self, tmp_path: Path) -> None:
        paths = Paths(config_dir=tmp_path / "cfg", data_dir=tmp_path / "data")
        assert paths.config_file == tmp_path / "cfg" / "config.toml"
        assert paths.database_file == tmp_path / "data" / "changepulse.db"
        assert paths.reports_dir == tmp_path / "data" / "reports"

    def test_default_uses_platform_folders(self) -> None:
        paths = Paths.default()
        assert paths.config_dir.name == "changepulse" and paths.data_dir.name == "changepulse"

    def test_repo_key_is_stable_and_distinct(self) -> None:
        assert repo_key("/work/app") == repo_key("/work/app")
        assert repo_key("/work/app") != repo_key("/work/app2")
        assert len(repo_key("/work/app")) == 12

    @pytest.mark.parametrize(
        ("name", "slug"),
        [
            ("My App", "my-app"),
            ("../../etc", "etc"),
            ("Café_Ünïcode", "cafe-unicode"),
            ("日本語", "repo"),
            ("-rf --force", "rf-force"),
            ("", "repo"),
        ],
    )
    def test_repo_slug_is_safe(self, name: str, slug: str) -> None:
        assert repo_slug(name) == slug

    def test_reports_dir(self, tmp_path: Path) -> None:
        paths = Paths(tmp_path / "c", tmp_path / "d")
        folder = repo_reports_dir(paths, "My App", "/work/app")
        assert folder.parent == paths.reports_dir
        assert folder.name == f"my-app-{repo_key('/work/app')}"

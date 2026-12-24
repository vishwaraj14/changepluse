-- ChangePulse schema version 1.
-- Timestamps are UTC text in the fixed form YYYY-MM-DDTHH:MM:SS.ffffffZ, so they sort.
-- Applied inside one transaction by storage/db.py, which also sets PRAGMA user_version.

CREATE TABLE repositories (
    id              INTEGER PRIMARY KEY,
    root_path       TEXT    NOT NULL UNIQUE,
    display_name    TEXT    NOT NULL,
    object_format   TEXT    NOT NULL CHECK (object_format IN ('sha1', 'sha256')),
    created_at      TEXT    NOT NULL
);

CREATE TABLE runs (
    id                TEXT    PRIMARY KEY,
    repo_id           INTEGER NOT NULL REFERENCES repositories(id),
    kind              TEXT    NOT NULL CHECK (kind IN ('daily', 'release', 'adhoc')),
    mode              TEXT    CHECK (mode IN ('discovery', 'activity')),
    report_date       TEXT,
    timezone          TEXT,
    from_sha          TEXT,
    to_sha            TEXT,
    status            TEXT    NOT NULL
                      CHECK (status IN ('running', 'complete', 'failed', 'files_missing')),
    schema_version    TEXT    NOT NULL,
    evidence_level    TEXT    NOT NULL,
    input_sha256      TEXT,
    provider          TEXT,
    model             TEXT,
    output_dir        TEXT,
    regenerated_from  TEXT    REFERENCES runs(id),
    supersedes        TEXT    REFERENCES runs(id),
    started_at        TEXT    NOT NULL,
    finished_at       TEXT,
    error             TEXT
);
CREATE INDEX runs_by_repo ON runs (repo_id, started_at);
CREATE INDEX runs_by_status ON runs (status);

CREATE TABLE commits (
    repo_id           INTEGER NOT NULL REFERENCES repositories(id),
    sha               TEXT    NOT NULL CHECK (length(sha) = 40),
    parents           TEXT    NOT NULL,  -- JSON array of SHAs, in Git's order
    author_name       TEXT    NOT NULL,
    author_email      TEXT    NOT NULL,
    author_date       TEXT    NOT NULL,
    author_offset     INTEGER NOT NULL,  -- minutes; may exceed +/-24h
    committer_name    TEXT    NOT NULL,
    committer_email   TEXT    NOT NULL,
    committer_date    TEXT    NOT NULL,
    committer_offset  INTEGER NOT NULL,
    subject           TEXT    NOT NULL,
    body              TEXT    NOT NULL,
    encoding          TEXT,
    message_lossy     INTEGER NOT NULL CHECK (message_lossy IN (0, 1)),
    patch_id          TEXT,
    first_seen_at     TEXT    NOT NULL,  -- the only date ChangePulse records itself
    first_seen_run_id TEXT    REFERENCES runs(id),
    clock_skew        TEXT    NOT NULL DEFAULT '[]',  -- JSON array of flags
    PRIMARY KEY (repo_id, sha)
);

CREATE TABLE file_changes (
    repo_id         INTEGER NOT NULL,
    sha             TEXT    NOT NULL,
    seq             INTEGER NOT NULL CHECK (seq >= 0),  -- position in Git's output
    path_bytes      BLOB    NOT NULL,
    path_display    TEXT    NOT NULL,
    old_path_bytes  BLOB,
    status          TEXT    NOT NULL,
    insertions      INTEGER,
    deletions       INTEGER,
    is_binary       INTEGER NOT NULL CHECK (is_binary IN (0, 1)),
    stats_reliable  INTEGER NOT NULL CHECK (stats_reliable IN (0, 1)),
    PRIMARY KEY (repo_id, sha, seq),
    FOREIGN KEY (repo_id, sha) REFERENCES commits (repo_id, sha)
);

CREATE TABLE ref_commits (
    repo_id                   INTEGER NOT NULL,
    ref_name                  TEXT    NOT NULL,
    sha                       TEXT    NOT NULL,
    first_seen_run_id         TEXT    REFERENCES runs(id),
    reported_run_id           TEXT    REFERENCES runs(id),
    unreachable_since_run_id  TEXT    REFERENCES runs(id),
    PRIMARY KEY (repo_id, ref_name, sha),
    FOREIGN KEY (repo_id, sha) REFERENCES commits (repo_id, sha)
);

CREATE TABLE checkpoints (
    repo_id     INTEGER NOT NULL REFERENCES repositories(id),
    ref_name    TEXT    NOT NULL,
    last_sha    TEXT    NOT NULL CHECK (length(last_sha) = 40),
    run_id      TEXT    NOT NULL REFERENCES runs(id),
    updated_at  TEXT    NOT NULL,
    PRIMARY KEY (repo_id, ref_name)
);

CREATE TABLE audit (
    id       INTEGER PRIMARY KEY,
    at       TEXT    NOT NULL,
    actor    TEXT    NOT NULL,
    action   TEXT    NOT NULL,
    target   TEXT    NOT NULL,
    details  TEXT    NOT NULL DEFAULT '{}'
);

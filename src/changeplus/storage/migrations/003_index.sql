-- ChangePlus schema version 3: the repository index (`changeplus index`).
-- Everything here is made from git and can be made again. It is kept apart from the tables above,
-- which hold what was reported and cannot be made again. Neither refers to the other.
-- The text search table, index_text, is made by storage/index.py where SQLite has FTS5.

-- One object store. Linked worktrees of a repository share it.
CREATE TABLE index_repositories (
    id          INTEGER PRIMARY KEY,
    common_dir  TEXT    NOT NULL UNIQUE,
    format      INTEGER NOT NULL,  -- of the analysis; another number means: make it again
    created_at  TEXT    NOT NULL
);

-- One branch, or HEAD@<sha> for a worktree without a branch.
-- Its commits are the first ones in branch order. The index is complete if there are `total`.
CREATE TABLE index_refs (
    id            INTEGER PRIMARY KEY,
    repo_id       INTEGER NOT NULL REFERENCES index_repositories(id) ON DELETE CASCADE,
    name          TEXT    NOT NULL,
    tip           TEXT    NOT NULL CHECK (length(tip) = 40),
    total         INTEGER NOT NULL,
    refreshed_at  TEXT    NOT NULL,
    UNIQUE (repo_id, name)
);

CREATE TABLE index_worktrees (
    root_path  TEXT    PRIMARY KEY,
    repo_id    INTEGER NOT NULL REFERENCES index_repositories(id) ON DELETE CASCADE,
    ref_id     INTEGER REFERENCES index_refs(id) ON DELETE SET NULL
);

CREATE TABLE index_commits (
    id                INTEGER PRIMARY KEY,
    repo_id           INTEGER NOT NULL REFERENCES index_repositories(id) ON DELETE CASCADE,
    sha               TEXT    NOT NULL CHECK (length(sha) = 40),
    parents           TEXT    NOT NULL,  -- JSON array of SHAs, in Git's order
    author_name       TEXT    NOT NULL,
    author_email      TEXT    NOT NULL,
    author_date       TEXT    NOT NULL,
    author_offset     INTEGER NOT NULL,
    committer_name    TEXT    NOT NULL,
    committer_email   TEXT    NOT NULL,
    committer_date    TEXT    NOT NULL,
    committer_offset  INTEGER NOT NULL,
    subject           TEXT    NOT NULL,
    body              TEXT    NOT NULL,  -- the whole message, without what looks like a secret
    incomplete        TEXT    NOT NULL,  -- JSON array of reasons
    code_state        TEXT    NOT NULL CHECK (code_state IN ('read', 'not_allowed', 'no_parser')),
    tests_searched    INTEGER NOT NULL CHECK (tests_searched IN (0, 1)),
    tests_unread      INTEGER NOT NULL,
    UNIQUE (repo_id, sha)
);

CREATE TABLE index_files (
    commit_id       INTEGER NOT NULL REFERENCES index_commits(id) ON DELETE CASCADE,
    seq             INTEGER NOT NULL,  -- position in Git's output
    path_bytes      BLOB    NOT NULL,
    path            TEXT    NOT NULL,
    old_path_bytes  BLOB,
    old_path        TEXT,
    status          TEXT    NOT NULL,
    insertions      INTEGER,
    deletions       INTEGER,
    stats_reliable  INTEGER NOT NULL CHECK (stats_reliable IN (0, 1)),
    level           TEXT    NOT NULL,
    language        TEXT,
    hunks           TEXT    NOT NULL,  -- JSON: [old start, old count, new start, new count]
    limitations     TEXT    NOT NULL,  -- JSON array of reasons
    PRIMARY KEY (commit_id, seq)
) WITHOUT ROWID;

CREATE TABLE index_symbols (
    commit_id            INTEGER NOT NULL,
    file_seq             INTEGER NOT NULL,
    seq                  INTEGER NOT NULL,
    name                 TEXT    NOT NULL,
    kind                 TEXT    NOT NULL,
    status               TEXT    NOT NULL CHECK (status IN ('added', 'modified', 'removed')),
    declaration_changed  INTEGER NOT NULL CHECK (declaration_changed IN (0, 1)),
    old_first            INTEGER,
    old_last             INTEGER,
    new_first            INTEGER,
    new_last             INTEGER,
    PRIMARY KEY (commit_id, file_seq, seq),
    FOREIGN KEY (commit_id, file_seq) REFERENCES index_files (commit_id, seq) ON DELETE CASCADE
) WITHOUT ROWID;

CREATE TABLE index_tests (
    commit_id    INTEGER NOT NULL REFERENCES index_commits(id) ON DELETE CASCADE,
    seq          INTEGER NOT NULL,
    path         TEXT    NOT NULL,
    confidence   TEXT    NOT NULL CHECK (confidence IN ('confirmed', 'possible')),
    changed_too  INTEGER NOT NULL CHECK (changed_too IN (0, 1)),
    before       INTEGER NOT NULL CHECK (before IN (0, 1)),  -- found in the version before
    reasons      TEXT    NOT NULL,  -- JSON
    PRIMARY KEY (commit_id, seq)
) WITHOUT ROWID;

CREATE TABLE index_ref_commits (
    ref_id     INTEGER NOT NULL REFERENCES index_refs(id) ON DELETE CASCADE,
    position   INTEGER NOT NULL,  -- from 0, in branch order
    commit_id  INTEGER NOT NULL REFERENCES index_commits(id),
    PRIMARY KEY (ref_id, position)
) WITHOUT ROWID;
CREATE UNIQUE INDEX index_refs_of_commit ON index_ref_commits (commit_id, ref_id);

-- Why two commits of a branch belong together. `linked` is 0 if the pair has too few reasons.
CREATE TABLE index_reasons (
    ref_id   INTEGER NOT NULL REFERENCES index_refs(id) ON DELETE CASCADE,
    second   INTEGER NOT NULL,  -- positions; the second commit is the newer one
    first    INTEGER NOT NULL,
    seq      INTEGER NOT NULL,
    code     TEXT    NOT NULL,
    kind     TEXT    NOT NULL,
    strong   INTEGER NOT NULL CHECK (strong IN (0, 1)),
    text     TEXT    NOT NULL,
    details  TEXT    NOT NULL,  -- JSON object
    linked   INTEGER NOT NULL CHECK (linked IN (0, 1)),
    PRIMARY KEY (ref_id, second, first, seq)
) WITHOUT ROWID;

CREATE TABLE index_groups (
    id      INTEGER PRIMARY KEY,
    ref_id  INTEGER NOT NULL REFERENCES index_refs(id) ON DELETE CASCADE,
    label   TEXT    NOT NULL  -- what the commits have in common
);
CREATE INDEX index_groups_by_ref ON index_groups (ref_id);

CREATE TABLE index_group_commits (
    group_id  INTEGER NOT NULL REFERENCES index_groups(id) ON DELETE CASCADE,
    ref_id    INTEGER NOT NULL,
    position  INTEGER NOT NULL,
    PRIMARY KEY (group_id, position),
    UNIQUE (ref_id, position)
) WITHOUT ROWID;

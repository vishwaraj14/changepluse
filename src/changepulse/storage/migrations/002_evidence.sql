-- ChangePulse schema version 2: what could not be read, and the warnings of each run.

ALTER TABLE commits ADD COLUMN incomplete TEXT NOT NULL DEFAULT '[]';  -- JSON array of reasons

CREATE TABLE run_warnings (
    run_id   TEXT    NOT NULL REFERENCES runs(id),
    seq      INTEGER NOT NULL CHECK (seq >= 0),
    code     TEXT    NOT NULL,
    message  TEXT    NOT NULL,
    details  TEXT    NOT NULL,  -- JSON object
    PRIMARY KEY (run_id, seq)
);

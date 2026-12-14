-- SQLite schema for this service's own database.
-- The reporting export is never written to; everything the service changes lives here.
-- Timestamps are ISO 8601 in UTC so they sort and compare as text.
-- Money and discounts are stored as decimal strings so no precision is lost.

CREATE TABLE IF NOT EXISTS quotes (
    draft_id           TEXT PRIMARY KEY,
    rfq_id             TEXT NOT NULL,
    customer_id        TEXT NOT NULL,
    received_at        TEXT NOT NULL,              -- the draft's created_at, in UTC
    line_fingerprint   TEXT NOT NULL,              -- for duplicate detection (rule 11)
    status             TEXT NOT NULL,              -- pending_approval, needs_specialist_review,
                                                   -- duplicate, approved, rejected
    duplicate_of       TEXT REFERENCES quotes (draft_id),
    list_total         TEXT,
    net_total          TEXT,
    effective_discount TEXT,
    result             TEXT NOT NULL,              -- the full routing result as JSON
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS quotes_rfq_received ON quotes (rfq_id, received_at);
CREATE INDEX IF NOT EXISTS quotes_status ON quotes (status);

-- One row per sign-off a quote needs, in order (rule 1: the specialist always signs last).
CREATE TABLE IF NOT EXISTS approval_requests (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_id       TEXT NOT NULL REFERENCES quotes (draft_id),
    sequence       INTEGER NOT NULL,
    kind           TEXT NOT NULL,                  -- specialist_review, approval, final_approval
    approver_id    TEXT,                           -- NULL when no approver could be resolved
    approver_role  TEXT,
    delegated_from TEXT,                           -- original approver when a backup is used (rule 7)
    status         TEXT NOT NULL DEFAULT 'pending',
    decided_by     TEXT,
    decided_at     TEXT,
    comment        TEXT,
    created_at     TEXT NOT NULL,
    UNIQUE (draft_id, sequence)
);

-- Rule 12: who did what, when, with before and after values. Append-only.
CREATE TABLE IF NOT EXISTS audit_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    occurred_at  TEXT NOT NULL,
    actor        TEXT NOT NULL,                    -- an approver id, or 'system'
    action       TEXT NOT NULL,
    entity_type  TEXT NOT NULL,
    entity_id    TEXT NOT NULL,
    field        TEXT,
    before_value TEXT,
    after_value  TEXT,
    details      TEXT                              -- JSON
);

CREATE INDEX IF NOT EXISTS audit_log_entity ON audit_log (entity_type, entity_id);

CREATE TRIGGER IF NOT EXISTS audit_log_no_update BEFORE UPDATE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;

CREATE TRIGGER IF NOT EXISTS audit_log_no_delete BEFORE DELETE ON audit_log
BEGIN
    SELECT RAISE(ABORT, 'audit_log is append-only');
END;

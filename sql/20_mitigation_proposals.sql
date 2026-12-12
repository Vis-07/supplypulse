ALTER TABLE serving.mitigation_actions
    ADD COLUMN IF NOT EXISTS proposal_version INTEGER NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS serving.mitigation_proposals (
    alert_id BIGINT NOT NULL REFERENCES serving.mitigation_actions(alert_id) ON DELETE CASCADE,
    revision INTEGER NOT NULL CHECK (revision > 0),
    submitted_by TEXT NOT NULL,
    submitted_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    option_snapshot JSONB NOT NULL,
    rationale TEXT NOT NULL,
    decision TEXT CHECK (decision IN ('approved','rejected')),
    decided_by TEXT,
    decided_at TIMESTAMPTZ,
    decision_note TEXT,
    PRIMARY KEY (alert_id,revision),
    CHECK (submitted_by IS DISTINCT FROM decided_by),
    CHECK ((decision IS NULL) = (decided_at IS NULL)),
    CHECK ((decision IS NULL) = (decided_by IS NULL))
);
CREATE INDEX IF NOT EXISTS proposal_planner_idx ON serving.mitigation_proposals(submitted_by, submitted_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS proposal_pending_idx ON serving.mitigation_proposals(alert_id) WHERE decision IS NULL;

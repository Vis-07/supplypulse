ALTER TABLE serving.alerts ADD COLUMN IF NOT EXISTS planning_context JSONB;
ALTER TABLE serving.alerts ADD COLUMN IF NOT EXISTS review_outcome TEXT
    CHECK (review_outcome IN ('confirmed_risk', 'duplicate', 'no_action_needed', 'data_issue'));

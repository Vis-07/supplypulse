CREATE TABLE IF NOT EXISTS serving.scoring_runs (
    run_id TEXT PRIMARY KEY,
    scored_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    model_versions JSONB NOT NULL,
    input_fingerprints JSONB NOT NULL,
    code_sha256 TEXT NOT NULL
);
ALTER TABLE serving.risk_scores_supplier ADD COLUMN IF NOT EXISTS scoring_run_id TEXT REFERENCES serving.scoring_runs(run_id);
ALTER TABLE serving.risk_scores_stockpoint ADD COLUMN IF NOT EXISTS scoring_run_id TEXT REFERENCES serving.scoring_runs(run_id);
ALTER TABLE serving.risk_scores_component ADD COLUMN IF NOT EXISTS scoring_run_id TEXT REFERENCES serving.scoring_runs(run_id);
ALTER TABLE serving.risk_scores_shipment ADD COLUMN IF NOT EXISTS scoring_run_id TEXT REFERENCES serving.scoring_runs(run_id);

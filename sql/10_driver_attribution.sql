ALTER TABLE serving.alert_evidence
    ADD COLUMN IF NOT EXISTS raw_shap DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS explanation_scale TEXT;

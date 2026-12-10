-- Tables used by the feature, model, alert and API layers. Idempotent.

CREATE TABLE IF NOT EXISTS dwh.supplier_dependencies (   -- tier-2 supplier feeds a tier-1 supplier
    upstream_supplier_id TEXT NOT NULL REFERENCES dwh.dim_supplier(supplier_id),
    downstream_supplier_id TEXT NOT NULL REFERENCES dwh.dim_supplier(supplier_id),
    share FLOAT,
    PRIMARY KEY (upstream_supplier_id, downstream_supplier_id)
);

CREATE TABLE IF NOT EXISTS serving.risk_scores_stockpoint (   -- component at one warehouse, daily
    component_id TEXT NOT NULL,
    warehouse_id TEXT NOT NULL,
    as_of_date DATE NOT NULL,
    p_stockout_14d FLOAT,
    rule_score FLOAT,
    anomaly_score FLOAT,
    score FLOAT NOT NULL,
    level TEXT NOT NULL,
    cover_days FLOAT,
    tti_days FLOAT,
    primary_supplier_id TEXT,
    model_version TEXT,
    PRIMARY KEY (component_id, warehouse_id, as_of_date)
);
CREATE INDEX IF NOT EXISTS ix_rs_stockpoint_asof ON serving.risk_scores_stockpoint (as_of_date);
CREATE INDEX IF NOT EXISTS ix_rs_stockpoint_comp ON serving.risk_scores_stockpoint (component_id, as_of_date);

ALTER TABLE serving.alerts ADD COLUMN IF NOT EXISTS warehouse_id TEXT;
ALTER TABLE serving.alerts ADD COLUMN IF NOT EXISTS driver_supplier_id TEXT;
ALTER TABLE serving.alerts ADD COLUMN IF NOT EXISTS confirmed_signals TEXT;
ALTER TABLE serving.alerts ADD COLUMN IF NOT EXISTS as_of_date DATE;

CREATE TABLE IF NOT EXISTS serving.llm_summaries (
    summary_id SERIAL PRIMARY KEY,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    as_of_date DATE,
    engine TEXT,
    summary_text TEXT NOT NULL,
    facts JSONB
);

CREATE TABLE IF NOT EXISTS serving.validation_results (
    name TEXT PRIMARY KEY,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    metrics JSONB NOT NULL
);

CREATE SCHEMA IF NOT EXISTS features;

ALTER TABLE serving.risk_scores_supplier ADD COLUMN IF NOT EXISTS port_sub FLOAT;
ALTER TABLE serving.risk_scores_supplier ADD COLUMN IF NOT EXISTS rule_score FLOAT;
-- Legacy feature tables are retained; removal requires a separately reviewed migration.


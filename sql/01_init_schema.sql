-- SupplyPulse Core Relational Schema Initialization Script

CREATE SCHEMA IF NOT EXISTS raw;
CREATE SCHEMA IF NOT EXISTS staging;
CREATE SCHEMA IF NOT EXISTS dwh;
CREATE SCHEMA IF NOT EXISTS features;
CREATE SCHEMA IF NOT EXISTS serving;

-- ---------- RAW INGESTION LAYER ----------
CREATE TABLE IF NOT EXISTS raw.watermarks (
    source_name TEXT PRIMARY KEY,
    last_watermark_date DATE,
    last_success_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    rows_ingested BIGINT DEFAULT 0,
    status TEXT DEFAULT 'ok'
);

CREATE TABLE IF NOT EXISTS raw.weather_ingestion (
    ingest_id SERIAL PRIMARY KEY,
    batch_id TEXT NOT NULL,
    source_file TEXT NOT NULL,
    loaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    location_id TEXT,
    raw_payload JSONB
);

CREATE TABLE IF NOT EXISTS raw.indicators_ingestion (
    ingest_id SERIAL PRIMARY KEY,
    batch_id TEXT NOT NULL,
    source_file TEXT NOT NULL,
    loaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    indicator_code TEXT,
    raw_payload JSONB
);

-- ---------- STAGING LAYER ----------
CREATE TABLE IF NOT EXISTS staging.stg_weather_daily (
    batch_id TEXT NOT NULL,
    source_file TEXT NOT NULL,
    loaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    record_date DATE NOT NULL,
    available_date DATE NOT NULL,
    location_id TEXT NOT NULL,
    precip_mm FLOAT,
    wind_kmh FLOAT,
    temp_c FLOAT,
    severe_weather_flag BOOLEAN DEFAULT FALSE,
    source TEXT,
    PRIMARY KEY (batch_id, record_date, location_id)
);

CREATE TABLE IF NOT EXISTS staging.stg_indicators (
    batch_id TEXT NOT NULL,
    source_file TEXT NOT NULL,
    loaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    country_iso3 CHAR(3) NOT NULL,
    indicator_code TEXT NOT NULL,
    record_date DATE NOT NULL,
    available_date DATE NOT NULL,
    value FLOAT,
    source TEXT,
    PRIMARY KEY (batch_id, country_iso3, indicator_code, record_date)
);

CREATE TABLE IF NOT EXISTS staging.stg_commodity_prices (
    batch_id TEXT NOT NULL,
    source_file TEXT NOT NULL,
    loaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    commodity_id TEXT NOT NULL,
    commodity_name TEXT NOT NULL,
    category TEXT NOT NULL,
    record_date DATE NOT NULL,
    available_date DATE NOT NULL,
    price_usd FLOAT NOT NULL,
    price_change_30d_pct FLOAT,
    volatility_30d FLOAT,
    source TEXT,
    PRIMARY KEY (batch_id, commodity_id, record_date)
);

CREATE TABLE IF NOT EXISTS staging.stg_port_activity (
    batch_id TEXT NOT NULL,
    source_file TEXT NOT NULL,
    loaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    record_date DATE NOT NULL,
    available_date DATE NOT NULL,
    port_or_chokepoint_id TEXT NOT NULL,
    transit_calls FLOAT,
    pct_vs_baseline FLOAT,
    source TEXT,
    PRIMARY KEY (batch_id, record_date, port_or_chokepoint_id)
);

-- ---------- DWH: DIMENSIONS ----------
CREATE TABLE IF NOT EXISTS dwh.dim_supplier (
    supplier_id TEXT PRIMARY KEY,
    supplier_name TEXT NOT NULL,
    country_iso3 CHAR(3) NOT NULL,
    region TEXT,
    lat DOUBLE PRECISION,
    lon DOUBLE PRECISION,
    tier SMALLINT DEFAULT 1,
    category TEXT,
    payment_terms_days INT,
    financial_health_score FLOAT CHECK (financial_health_score BETWEEN 0 AND 100),
    backup_supplier_id TEXT REFERENCES dwh.dim_supplier(supplier_id),
    source TEXT,
    batch_id TEXT,
    ingested_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS dwh.dim_component (
    component_id TEXT PRIMARY KEY,
    component_name TEXT NOT NULL,
    category TEXT,
    criticality CHAR(1) CHECK (criticality IN ('A','B','C')),
    unit_cost NUMERIC(12,2)
);

CREATE TABLE IF NOT EXISTS dwh.dim_warehouse (
    warehouse_id TEXT PRIMARY KEY,
    warehouse_name TEXT NOT NULL,
    country_iso3 CHAR(3),
    lat DOUBLE PRECISION,
    lon DOUBLE PRECISION
);

CREATE TABLE IF NOT EXISTS dwh.dim_carrier (
    carrier_id TEXT PRIMARY KEY,
    carrier_name TEXT NOT NULL,
    mode TEXT CHECK (mode IN ('sea','air','road','rail')),
    on_time_rate_baseline FLOAT
);

-- Seed universal fallback carrier for unassigned or missing carrier records
INSERT INTO dwh.dim_carrier (carrier_id, carrier_name, mode, on_time_rate_baseline)
VALUES ('CARRIER_GEN', 'Generic Default Carrier', 'sea', 0.85)
ON CONFLICT (carrier_id) DO NOTHING;

CREATE TABLE IF NOT EXISTS dwh.supplier_components (
    supplier_id TEXT REFERENCES dwh.dim_supplier(supplier_id),
    component_id TEXT REFERENCES dwh.dim_component(component_id),
    is_primary BOOLEAN DEFAULT TRUE,
    share_pct FLOAT,
    contract_lead_time_days INT,
    PRIMARY KEY (supplier_id, component_id)
);

-- ---------- DWH: FACTS ----------
CREATE TABLE IF NOT EXISTS dwh.fact_orders (
    order_id TEXT PRIMARY KEY,
    po_date DATE NOT NULL,
    supplier_id TEXT REFERENCES dwh.dim_supplier(supplier_id),
    component_id TEXT REFERENCES dwh.dim_component(component_id),
    warehouse_id TEXT REFERENCES dwh.dim_warehouse(warehouse_id),
    qty_ordered INT NOT NULL,
    qty_received INT,
    unit_price NUMERIC(12,2),
    promised_date DATE,
    status TEXT,
    source TEXT, batch_id TEXT,
    ingested_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS dwh.fact_shipments (
    shipment_id TEXT PRIMARY KEY,
    order_id TEXT REFERENCES dwh.fact_orders(order_id),
    carrier_id TEXT REFERENCES dwh.dim_carrier(carrier_id),
    mode TEXT,
    origin_port TEXT,
    destination_port TEXT,
    route_chokepoints TEXT[],
    ship_date DATE,
    promised_arrival DATE,
    actual_arrival DATE,
    delay_days FLOAT,
    status TEXT,
    source TEXT, batch_id TEXT,
    ingested_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS dwh.fact_inventory_daily (
    date DATE NOT NULL,
    warehouse_id TEXT REFERENCES dwh.dim_warehouse(warehouse_id),
    component_id TEXT REFERENCES dwh.dim_component(component_id),
    on_hand INT NOT NULL,
    on_order INT DEFAULT 0,
    safety_stock INT NOT NULL,
    reorder_point INT,
    avg_daily_usage FLOAT NOT NULL,
    source TEXT, batch_id TEXT,
    ingested_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (date, warehouse_id, component_id)
);

CREATE TABLE IF NOT EXISTS dwh.fact_demand_daily (
    date DATE NOT NULL,
    warehouse_id TEXT REFERENCES dwh.dim_warehouse(warehouse_id),
    component_id TEXT REFERENCES dwh.dim_component(component_id),
    demand_qty FLOAT NOT NULL,
    promo_flag BOOLEAN DEFAULT FALSE,
    source TEXT, batch_id TEXT,
    ingested_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (date, warehouse_id, component_id)
);

-- Registry tracking all ingested operational ERP files, checksums, and row counts
CREATE TABLE IF NOT EXISTS dwh.erp_ingestion_registry (
    registry_id SERIAL PRIMARY KEY,
    file_name TEXT NOT NULL,
    file_checksum TEXT NOT NULL UNIQUE,
    entity_type TEXT NOT NULL,
    source_system TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    row_count INT NOT NULL,
    valid_count INT NOT NULL,
    rejected_count INT NOT NULL,
    status TEXT NOT NULL,
    error_message TEXT,
    ingested_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_erp_registry_checksum ON dwh.erp_ingestion_registry (file_checksum);

-- External data carries record_date AND available_date (publication lag)
CREATE TABLE IF NOT EXISTS dwh.fact_weather_daily (
    record_date DATE NOT NULL,
    available_date DATE NOT NULL,
    location_id TEXT NOT NULL,
    precip_mm FLOAT, wind_kmh FLOAT, temp_c FLOAT,
    severe_weather_flag BOOLEAN DEFAULT FALSE,
    source TEXT, fetched_at TIMESTAMP,
    PRIMARY KEY (record_date, location_id)
);

CREATE TABLE IF NOT EXISTS dwh.fact_port_activity (
    record_date DATE NOT NULL,
    available_date DATE NOT NULL,
    port_or_chokepoint_id TEXT NOT NULL,
    transit_calls FLOAT,
    pct_vs_baseline FLOAT,
    congestion_delay_days FLOAT,
    source TEXT DEFAULT 'IMF PortWatch', fetched_at TIMESTAMP,
    PRIMARY KEY (record_date, port_or_chokepoint_id)
);

CREATE TABLE IF NOT EXISTS dwh.fact_events (
    event_id TEXT PRIMARY KEY,
    event_date DATE NOT NULL,
    available_date DATE NOT NULL,
    region TEXT NOT NULL,
    event_type TEXT NOT NULL,       -- weather, strike, port_closure, geopolitical, economic, pandemic, cyber
    headline TEXT,
    severity_score FLOAT CHECK (severity_score BETWEEN 0 AND 10),
    nlp_category TEXT,
    source TEXT
);

CREATE TABLE IF NOT EXISTS dwh.fact_indicators (
    country_iso3 CHAR(3) NOT NULL,
    indicator_code TEXT NOT NULL,   -- e.g. LP.LPI.OVRL.XQ, GSCPI, PA.NUS.FCRF, FP.CPI.TOTL.ZG
    record_date DATE NOT NULL,
    available_date DATE NOT NULL,
    value FLOAT,
    source TEXT,
    batch_id TEXT,
    source_file TEXT,
    loaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (country_iso3, indicator_code, record_date)
);

CREATE TABLE IF NOT EXISTS dwh.fact_commodity_prices (
    commodity_id TEXT NOT NULL,
    commodity_name TEXT NOT NULL,
    category TEXT NOT NULL,             -- 'Metals', 'Plastics and Chemicals', 'Electronics'
    record_date DATE NOT NULL,
    available_date DATE NOT NULL,
    price_usd FLOAT NOT NULL,
    price_change_30d_pct FLOAT,
    volatility_30d FLOAT,
    source TEXT DEFAULT 'World Bank Pink Sheet',
    batch_id TEXT,
    source_file TEXT,
    loaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (commodity_id, record_date)
);
CREATE INDEX IF NOT EXISTS ix_commodity_avail ON dwh.fact_commodity_prices (available_date);
CREATE INDEX IF NOT EXISTS ix_commodity_cat ON dwh.fact_commodity_prices (category, record_date);

CREATE TABLE IF NOT EXISTS dwh.dim_supplier_port (
    supplier_id TEXT PRIMARY KEY REFERENCES dwh.dim_supplier(supplier_id),
    nearest_port_id TEXT NOT NULL,
    nearest_port_name TEXT NOT NULL,
    distance_km FLOAT NOT NULL
);

CREATE TABLE IF NOT EXISTS dwh.ground_truth_disruptions (
    disruption_id TEXT PRIMARY KEY,
    disruption_type TEXT NOT NULL,
    entity_type TEXT, entity_id TEXT,
    start_date DATE, end_date DATE,
    severity FLOAT,
    is_false_alarm_style BOOLEAN DEFAULT FALSE
);

-- ---------- FEATURES ----------
CREATE TABLE IF NOT EXISTS features.feat_component_daily (
    component_id TEXT NOT NULL,
    supplier_id TEXT NOT NULL,
    as_of_date DATE NOT NULL,
    otif_30d FLOAT, late_pct_30d FLOAT, fill_rate_30d FLOAT,
    lt_mean_30d FLOAT, lt_std_30d FLOAT, lt_slope_30d FLOAT,
    lt_pct_change_90d FLOAT, lt_cv_30d FLOAT, consecutive_late INT,
    inv_cover_days FLOAT, inv_vs_safety_ratio FLOAT,
    stockout_prob_14d FLOAT, below_safety_flag BOOLEAN,
    demand_growth_30d FLOAT,
    wx_severe_7d INT, event_count_7d INT, port_congestion_idx FLOAT,
    country_risk_idx FLOAT, single_source_flag BOOLEAN,
    PRIMARY KEY (component_id, supplier_id, as_of_date)
);

CREATE TABLE IF NOT EXISTS features.feat_supplier_daily (
    supplier_id TEXT NOT NULL,
    as_of_date DATE NOT NULL,
    otif_30d FLOAT, late_pct_30d FLOAT, lt_slope_30d FLOAT,
    financial_health_score FLOAT, country_risk_idx FLOAT,
    hhi_concentration FLOAT, hist_disruption_count INT,
    PRIMARY KEY (supplier_id, as_of_date)
);

-- ---------- SERVING ----------
CREATE TABLE IF NOT EXISTS serving.risk_scores_supplier (
    supplier_id TEXT NOT NULL,
    as_of_date DATE NOT NULL,
    score FLOAT NOT NULL CHECK (score BETWEEN 0 AND 100),
    level TEXT NOT NULL CHECK (level IN ('low','medium','high','critical')),
    reliability_sub FLOAT, leadtime_sub FLOAT, inventory_sub FLOAT,
    financial_sub FLOAT, weather_sub FLOAT, country_sub FLOAT,
    event_sub FLOAT, dependency_sub FLOAT, port_sub FLOAT,
    rule_score FLOAT,
    ml_disruption_prob FLOAT, anomaly_score FLOAT,
    model_version TEXT,
    PRIMARY KEY (supplier_id, as_of_date)
);

CREATE TABLE IF NOT EXISTS serving.risk_scores_component (
    component_id TEXT NOT NULL,
    as_of_date DATE NOT NULL,
    score FLOAT NOT NULL CHECK (score BETWEEN 0 AND 100),
    level TEXT NOT NULL,
    tti_days FLOAT,                 -- time-to-impact (days until stockout)
    stockout_date DATE,
    ml_disruption_prob FLOAT,
    model_version TEXT,
    PRIMARY KEY (component_id, as_of_date)
);

CREATE TABLE IF NOT EXISTS serving.risk_scores_shipment (
    shipment_id TEXT NOT NULL,
    as_of_date DATE NOT NULL,
    score FLOAT NOT NULL, level TEXT NOT NULL,
    delay_prob FLOAT, model_version TEXT,
    PRIMARY KEY (shipment_id, as_of_date)
);

CREATE TABLE IF NOT EXISTS serving.forecasts (
    component_id TEXT NOT NULL,
    forecast_date DATE NOT NULL,
    generated_on DATE NOT NULL,
    yhat FLOAT, yhat_lower FLOAT, yhat_upper FLOAT,
    model_version TEXT,
    PRIMARY KEY (component_id, forecast_date, generated_on)
);

CREATE TABLE IF NOT EXISTS serving.anomalies (
    entity_type TEXT NOT NULL, entity_id TEXT NOT NULL,
    as_of_date DATE NOT NULL,
    anomaly_score FLOAT NOT NULL,
    is_anomaly BOOLEAN NOT NULL,
    top_feature TEXT,
    PRIMARY KEY (entity_type, entity_id, as_of_date)
);

CREATE TABLE IF NOT EXISTS serving.alerts (
    alert_id SERIAL PRIMARY KEY,
    entity_type TEXT NOT NULL CHECK (entity_type IN ('supplier','component','shipment')),
    entity_id TEXT NOT NULL,
    warehouse_id TEXT,
    driver_supplier_id TEXT,
    as_of_date DATE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    prev_level TEXT, new_level TEXT NOT NULL,
    score FLOAT NOT NULL,
    priority FLOAT,
    expected_loss NUMERIC(14,2),
    tti_days FLOAT,
    status TEXT DEFAULT 'open' CHECK (status IN ('open','acknowledged','resolved')),
    assigned_owner TEXT,
    confirmed_signals TEXT,
    recommended_action TEXT NOT NULL,
    prescriptive_action_options JSONB,
    backup_supplier_id TEXT,
    resolved_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS serving.prescriptive_actions (
    action_id SERIAL PRIMARY KEY,
    alert_id INT REFERENCES serving.alerts(alert_id) ON DELETE CASCADE,
    action_type TEXT NOT NULL,         -- 'air_expedite', 'switch_backup_supplier', 'transfer_buffer_stock', 'accept_risk'
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    estimated_cost NUMERIC(12,2) NOT NULL,
    estimated_saving NUMERIC(12,2) NOT NULL,
    net_roi NUMERIC(12,2) NOT NULL,
    is_recommended BOOLEAN DEFAULT FALSE,
    status TEXT DEFAULT 'pending'      -- 'pending', 'approved', 'rejected', 'executed'
);

CREATE TABLE IF NOT EXISTS serving.alert_evidence (
    evidence_id SERIAL PRIMARY KEY,
    alert_id INT REFERENCES serving.alerts(alert_id) ON DELETE CASCADE,
    event_time TIMESTAMP NOT NULL,
    signal_type TEXT NOT NULL,      -- lead_time, inventory, weather, port, event, financial
    description TEXT NOT NULL,
    value FLOAT, baseline FLOAT, change_pct FLOAT,
    source TEXT, contribution FLOAT, raw_shap DOUBLE PRECISION, explanation_scale TEXT
);

CREATE TABLE IF NOT EXISTS serving.scenario_runs (
    run_id SERIAL PRIMARY KEY,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    created_by TEXT,
    inputs JSONB NOT NULL,
    before_result JSONB, after_result JSONB, montecarlo_result JSONB,
    recommendation TEXT
);

CREATE TABLE IF NOT EXISTS serving.model_registry (
    model_id SERIAL PRIMARY KEY,
    model_name TEXT NOT NULL, version TEXT NOT NULL,
    trained_on_start DATE, trained_on_end DATE,
    metrics JSONB, feature_list TEXT[],
    is_champion BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS serving.pipeline_runs (
    run_id SERIAL PRIMARY KEY,
    dag_id TEXT, started_at TIMESTAMP, ended_at TIMESTAMP,
    status TEXT, rows_loaded JSONB, notes TEXT
);

CREATE TABLE IF NOT EXISTS serving.dq_results (
    check_id SERIAL PRIMARY KEY,
    run_id INT REFERENCES serving.pipeline_runs(run_id),
    table_name TEXT, check_name TEXT,
    passed BOOLEAN, details TEXT,
    checked_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Human-in-the-loop audit trail (append-only)
CREATE TABLE IF NOT EXISTS serving.audit_log (
    audit_id SERIAL PRIMARY KEY,
    event_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    user_name TEXT NOT NULL,
    action TEXT NOT NULL,           -- acknowledge, resolve, approve_mitigation, reject_mitigation, override
    alert_id INT, details JSONB
);

-- ---------- INDEXES (created in Phase 1) ----------
CREATE INDEX IF NOT EXISTS ix_orders_supplier_date     ON dwh.fact_orders (supplier_id, po_date);
CREATE INDEX IF NOT EXISTS ix_orders_component_date    ON dwh.fact_orders (component_id, po_date);
CREATE INDEX IF NOT EXISTS ix_ship_order               ON dwh.fact_shipments (order_id);
CREATE INDEX IF NOT EXISTS ix_ship_arrival             ON dwh.fact_shipments (actual_arrival);
CREATE INDEX IF NOT EXISTS ix_inv_comp_date            ON dwh.fact_inventory_daily (component_id, date);
CREATE INDEX IF NOT EXISTS ix_demand_comp_date         ON dwh.fact_demand_daily (component_id, date);
CREATE INDEX IF NOT EXISTS ix_weather_avail            ON dwh.fact_weather_daily (location_id, available_date);
CREATE INDEX IF NOT EXISTS ix_port_avail               ON dwh.fact_port_activity (port_or_chokepoint_id, available_date);
CREATE INDEX IF NOT EXISTS ix_events_region_avail      ON dwh.fact_events (region, available_date);
CREATE INDEX IF NOT EXISTS ix_feat_comp_asof           ON features.feat_component_daily (as_of_date);
CREATE INDEX IF NOT EXISTS ix_feat_sup_asof            ON features.feat_supplier_daily (as_of_date);

-- Ensure operational tables have source, batch_id, and ingested_at timestamp columns without overwriting historical lineage
ALTER TABLE dwh.dim_supplier ADD COLUMN IF NOT EXISTS source TEXT;
ALTER TABLE dwh.dim_supplier ADD COLUMN IF NOT EXISTS batch_id TEXT;
ALTER TABLE dwh.dim_supplier ADD COLUMN IF NOT EXISTS ingested_at TIMESTAMP WITH TIME ZONE;

ALTER TABLE dwh.fact_orders ADD COLUMN IF NOT EXISTS source TEXT;
ALTER TABLE dwh.fact_orders ADD COLUMN IF NOT EXISTS batch_id TEXT;
ALTER TABLE dwh.fact_orders ADD COLUMN IF NOT EXISTS ingested_at TIMESTAMP WITH TIME ZONE;

ALTER TABLE dwh.fact_shipments ADD COLUMN IF NOT EXISTS source TEXT;
ALTER TABLE dwh.fact_shipments ADD COLUMN IF NOT EXISTS batch_id TEXT;
ALTER TABLE dwh.fact_shipments ADD COLUMN IF NOT EXISTS ingested_at TIMESTAMP WITH TIME ZONE;

ALTER TABLE dwh.fact_inventory_daily ADD COLUMN IF NOT EXISTS source TEXT;
ALTER TABLE dwh.fact_inventory_daily ADD COLUMN IF NOT EXISTS batch_id TEXT;
ALTER TABLE dwh.fact_inventory_daily ADD COLUMN IF NOT EXISTS ingested_at TIMESTAMP WITH TIME ZONE;

ALTER TABLE dwh.fact_demand_daily ADD COLUMN IF NOT EXISTS source TEXT;
ALTER TABLE dwh.fact_demand_daily ADD COLUMN IF NOT EXISTS batch_id TEXT;
ALTER TABLE dwh.fact_demand_daily ADD COLUMN IF NOT EXISTS ingested_at TIMESTAMP WITH TIME ZONE;

-- Backfill timestamps where genuine ingestion timestamps exist in erp_ingestion_registry,
-- strictly filtered by matching entity_type to eliminate ambiguous UPDATE joins when batches share IDs.
UPDATE dwh.fact_orders o
SET ingested_at = sub.max_ingested_at
FROM (
    SELECT batch_id, max(ingested_at) AS max_ingested_at
    FROM dwh.erp_ingestion_registry
    WHERE entity_type = 'orders' AND status = 'SUCCESS'
    GROUP BY batch_id
) sub
WHERE o.batch_id = sub.batch_id AND o.ingested_at IS NULL;

UPDATE dwh.fact_shipments s
SET ingested_at = sub.max_ingested_at
FROM (
    SELECT batch_id, max(ingested_at) AS max_ingested_at
    FROM dwh.erp_ingestion_registry
    WHERE entity_type = 'shipments' AND status = 'SUCCESS'
    GROUP BY batch_id
) sub
WHERE s.batch_id = sub.batch_id AND s.ingested_at IS NULL;

UPDATE dwh.fact_inventory_daily i
SET ingested_at = sub.max_ingested_at
FROM (
    SELECT batch_id, max(ingested_at) AS max_ingested_at
    FROM dwh.erp_ingestion_registry
    WHERE entity_type = 'inventory' AND status = 'SUCCESS'
    GROUP BY batch_id
) sub
WHERE i.batch_id = sub.batch_id AND i.ingested_at IS NULL;

UPDATE dwh.fact_demand_daily d
SET ingested_at = sub.max_ingested_at
FROM (
    SELECT batch_id, max(ingested_at) AS max_ingested_at
    FROM dwh.erp_ingestion_registry
    WHERE entity_type = 'demand' AND status = 'SUCCESS'
    GROUP BY batch_id
) sub
WHERE d.batch_id = sub.batch_id AND d.ingested_at IS NULL;

UPDATE dwh.dim_supplier s
SET ingested_at = sub.max_ingested_at
FROM (
    SELECT batch_id, max(ingested_at) AS max_ingested_at
    FROM dwh.erp_ingestion_registry
    WHERE entity_type = 'suppliers' AND status = 'SUCCESS'
    GROUP BY batch_id
) sub
WHERE s.batch_id = sub.batch_id AND s.ingested_at IS NULL;

-- Set DEFAULT CURRENT_TIMESTAMP for future operational inserts only
ALTER TABLE dwh.dim_supplier ALTER COLUMN ingested_at SET DEFAULT CURRENT_TIMESTAMP;
ALTER TABLE dwh.fact_orders ALTER COLUMN ingested_at SET DEFAULT CURRENT_TIMESTAMP;
ALTER TABLE dwh.fact_shipments ALTER COLUMN ingested_at SET DEFAULT CURRENT_TIMESTAMP;
ALTER TABLE dwh.fact_inventory_daily ALTER COLUMN ingested_at SET DEFAULT CURRENT_TIMESTAMP;
ALTER TABLE dwh.fact_demand_daily ALTER COLUMN ingested_at SET DEFAULT CURRENT_TIMESTAMP;

CREATE INDEX IF NOT EXISTS ix_risk_sup_asof            ON serving.risk_scores_supplier (as_of_date);
CREATE INDEX IF NOT EXISTS ix_risk_comp_asof           ON serving.risk_scores_component (as_of_date);
CREATE INDEX IF NOT EXISTS ix_alerts_entity            ON serving.alerts (entity_type, entity_id, created_at);
CREATE INDEX IF NOT EXISTS ix_alerts_open              ON serving.alerts (created_at) WHERE status = 'open';
CREATE INDEX IF NOT EXISTS ix_evidence_alert           ON serving.alert_evidence (alert_id, event_time);

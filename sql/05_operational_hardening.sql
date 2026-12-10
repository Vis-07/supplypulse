DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM serving.alerts
        GROUP BY entity_type,entity_id,coalesce(warehouse_id,''),as_of_date HAVING count(*)>1) THEN
        RAISE EXCEPTION 'Duplicate alert natural keys: run scripts/migration_preflight.py; retain evidence and obtain a reviewed remediation plan before upgrade';
    END IF;
END $$;
CREATE UNIQUE INDEX IF NOT EXISTS ux_alert_business_key
ON serving.alerts(entity_type, entity_id, (coalesce(warehouse_id, '')), as_of_date);

CREATE TABLE IF NOT EXISTS serving.notification_outbox (
    notification_id BIGSERIAL PRIMARY KEY,
    alert_id BIGINT NOT NULL REFERENCES serving.alerts(alert_id) ON DELETE CASCADE,
    channel TEXT NOT NULL CHECK (channel IN ('email', 'slack')),
    payload JSONB NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'delivered', 'failed')),
    next_retry_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    delivered_at TIMESTAMPTZ,
    last_error TEXT,
    UNIQUE(alert_id, channel)
);
CREATE INDEX IF NOT EXISTS ix_outbox_pending ON serving.notification_outbox(next_retry_at)
WHERE status = 'pending';

CREATE TABLE IF NOT EXISTS serving.ui_sessions (
    session_id TEXT PRIMARY KEY,
    data JSONB NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS serving.prediction_history (
    component_id TEXT NOT NULL,
    warehouse_id TEXT NOT NULL,
    as_of_date DATE NOT NULL,
    model_version TEXT NOT NULL,
    probability DOUBLE PRECISION NOT NULL CHECK (probability BETWEEN 0 AND 1),
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(component_id, warehouse_id, as_of_date, model_version)
);

CREATE TABLE IF NOT EXISTS serving.mitigation_actions (
    action_id BIGSERIAL PRIMARY KEY,
    alert_id BIGINT NOT NULL REFERENCES serving.alerts(alert_id),
    state TEXT NOT NULL DEFAULT 'proposed' CHECK (state IN
        ('proposed', 'approved', 'assigned', 'executing', 'verified_complete', 'rejected', 'cancelled')),
    owner TEXT,
    due_date DATE,
    workflow_reference TEXT,
    observed_result TEXT,
    realized_savings DOUBLE PRECISION,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(alert_id)
);

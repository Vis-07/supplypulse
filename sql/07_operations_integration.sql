ALTER TABLE serving.pipeline_jobs ADD COLUMN IF NOT EXISTS schedule_key TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS ux_pipeline_schedule ON serving.pipeline_jobs(schedule_key);
CREATE TABLE IF NOT EXISTS serving.feed_ingestion_health (
    source TEXT PRIMARY KEY,
    last_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_success_at TIMESTAMPTZ,
    status TEXT NOT NULL,
    received BIGINT NOT NULL DEFAULT 0,
    accepted BIGINT NOT NULL DEFAULT 0,
    rejected BIGINT NOT NULL DEFAULT 0,
    batch_id TEXT,
    event_max_date DATE,
    details TEXT
);
CREATE TABLE IF NOT EXISTS serving.model_score_provenance (
    model_version TEXT PRIMARY KEY,
    metadata JSONB NOT NULL,
    first_scored_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE serving.notification_outbox ADD COLUMN IF NOT EXISTS event_key TEXT NOT NULL DEFAULT 'initial';
ALTER TABLE serving.notification_outbox ADD COLUMN IF NOT EXISTS lease_token TEXT;
ALTER TABLE serving.notification_outbox ADD COLUMN IF NOT EXISTS lease_until TIMESTAMPTZ;
ALTER TABLE serving.notification_outbox DROP CONSTRAINT IF EXISTS notification_outbox_alert_id_channel_key;
CREATE UNIQUE INDEX IF NOT EXISTS ux_notification_event ON serving.notification_outbox(alert_id,channel,event_key);

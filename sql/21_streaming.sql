CREATE TABLE IF NOT EXISTS serving.stream_control (
 id boolean PRIMARY KEY DEFAULT true CHECK (id),
 running boolean NOT NULL DEFAULT false,
 generation bigint NOT NULL DEFAULT 0,
 sent bigint NOT NULL DEFAULT 0,
 generated bigint NOT NULL DEFAULT 0,
 send_errors bigint NOT NULL DEFAULT 0,
 last_sent timestamptz
);
INSERT INTO serving.stream_control(id) VALUES(true) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS serving.stream_workers (
 role text PRIMARY KEY, heartbeat timestamptz NOT NULL, connected boolean NOT NULL,
 lag bigint, state text NOT NULL
);
CREATE TABLE IF NOT EXISTS serving.processed_events (
 event_id uuid PRIMARY KEY, topic text NOT NULL, partition_id int NOT NULL, offset_id bigint NOT NULL,
 event_type text, entity_id text, event_timestamp timestamptz, processed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 processing_status text NOT NULL, error_message text, latency_ms double precision, alerts_generated int DEFAULT 0,
 details jsonb
);
CREATE INDEX IF NOT EXISTS stream_recent ON serving.processed_events(processed_at DESC);
CREATE INDEX IF NOT EXISTS stream_entity ON serving.processed_events(topic,entity_id,event_timestamp DESC);

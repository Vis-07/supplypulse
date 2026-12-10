CREATE TABLE IF NOT EXISTS serving.pipeline_jobs (
    job_id BIGSERIAL PRIMARY KEY,
    steps JSONB NOT NULL,
    requested_by TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','running','success','failed')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at TIMESTAMPTZ,
    ended_at TIMESTAMPTZ,
    result JSONB
);
CREATE TABLE IF NOT EXISTS dwh.login_throttle (
    identity_key TEXT PRIMARY KEY,
    failures INTEGER NOT NULL DEFAULT 0,
    window_start TIMESTAMPTZ NOT NULL DEFAULT now(),
    locked_until TIMESTAMPTZ
);

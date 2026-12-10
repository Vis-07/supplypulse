-- Add snoozed status and snoozed_until timestamp support for serving.alerts
ALTER TABLE serving.alerts ADD COLUMN IF NOT EXISTS snoozed_until TIMESTAMP;

DO $$
BEGIN
    ALTER TABLE serving.alerts DROP CONSTRAINT IF EXISTS alerts_status_check;
    ALTER TABLE serving.alerts
        ADD CONSTRAINT alerts_status_check CHECK (status IN ('open', 'acknowledged', 'snoozed', 'resolved'));
EXCEPTION
    WHEN duplicate_object THEN NULL;
END $$;


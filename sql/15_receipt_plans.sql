-- End-of-day replay uses the timestamp the source made a complete revision
-- available. ingested_at independently records when SupplyPulse received it.
ALTER TABLE dwh.fact_orders ADD COLUMN IF NOT EXISTS source_updated_at timestamptz;
ALTER TABLE dwh.fact_shipments ADD COLUMN IF NOT EXISTS source_updated_at timestamptz;

CREATE TABLE IF NOT EXISTS dwh.order_plan_revision (
    order_id text NOT NULL REFERENCES dwh.fact_orders ON DELETE CASCADE,
    source_updated_at timestamptz NOT NULL,
    qty_ordered integer NOT NULL, promised_date date, qty_received integer, status text,
    batch_id text, ingested_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (order_id, source_updated_at)
);
CREATE TABLE IF NOT EXISTS dwh.shipment_plan_revision (
    shipment_id text NOT NULL REFERENCES dwh.fact_shipments ON DELETE CASCADE,
    source_updated_at timestamptz NOT NULL,
    ship_date date, promised_arrival date, actual_arrival date,
    qty_shipped integer, qty_received integer, status text,
    origin_port text, destination_port text, batch_id text, ingested_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (shipment_id, source_updated_at)
);

-- Unversioned fixtures have original PO terms and separately dated cumulative
-- balances. Never apply the final received quantity on the placement date.
CREATE OR REPLACE VIEW dwh.legacy_order_plan AS
SELECT DISTINCT ON (order_id, source_updated_at) order_id, source_updated_at, qty_ordered,
       promised_date, qty_received, status, batch_id
FROM (
    SELECT o.order_id, o.po_date::timestamp AT TIME ZONE 'UTC' AS source_updated_at, o.qty_ordered,
           o.promised_date, NULL::integer AS qty_received, 'pending'::text AS status, o.batch_id, 0 AS priority
    FROM dwh.fact_orders o WHERE o.source_updated_at IS NULL
    UNION ALL
    SELECT o.order_id, coalesce(o.state_date, o.ingested_at::date)::timestamp AT TIME ZONE 'UTC',
           o.qty_ordered, o.promised_date, o.qty_received, o.status, o.batch_id, 1
    FROM dwh.fact_orders o WHERE o.source_updated_at IS NULL AND coalesce(o.state_date, o.ingested_at::date) IS NOT NULL
    UNION ALL
    -- Earlier synthetic exports put the single delivery's received quantity on the PO.
    -- Its balance became known on the recorded arrival day, not the later export day.
    SELECT o.order_id, s.actual_arrival::timestamp AT TIME ZONE 'UTC',
           o.qty_ordered, o.promised_date, o.qty_received, o.status, o.batch_id, 1
    FROM dwh.fact_orders o JOIN dwh.fact_shipments s USING (order_id)
    WHERE o.source_updated_at IS NULL AND o.source='synthetic_erp' AND s.source='synthetic_erp'
      AND s.source_updated_at IS NULL AND s.actual_arrival IS NOT NULL AND o.qty_received IS NOT NULL
      AND s.qty_received IS NULL AND NOT EXISTS
          (SELECT 1 FROM dwh.fact_shipments other WHERE other.order_id=o.order_id AND other.shipment_id<>s.shipment_id)
    UNION ALL
    SELECT o.order_id, h.state_date::timestamp AT TIME ZONE 'UTC', o.qty_ordered, o.promised_date,
           h.qty_received, h.status, o.batch_id, 2
    FROM dwh.fact_orders o JOIN dwh.order_state_daily h USING (order_id) WHERE o.source_updated_at IS NULL
) history ORDER BY order_id, source_updated_at, priority DESC;

-- Save original terms when a legacy row receives its first versioned update.
CREATE OR REPLACE FUNCTION dwh.preserve_legacy_receipt_plan() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME='fact_orders' THEN
        INSERT INTO dwh.order_plan_revision
            (order_id,source_updated_at,qty_ordered,promised_date,qty_received,status,batch_id)
            SELECT * FROM dwh.legacy_order_plan
             WHERE order_id=OLD.order_id AND source_updated_at < NEW.source_updated_at
            ON CONFLICT DO NOTHING;
    ELSIF OLD.ship_date IS NOT NULL AND OLD.ship_date::timestamp AT TIME ZONE 'UTC' < NEW.source_updated_at THEN
        -- Freeze the generator's legacy PO-level receipt before the revised lot replaces it.
        INSERT INTO dwh.order_plan_revision
            (order_id,source_updated_at,qty_ordered,promised_date,qty_received,status,batch_id)
            SELECT * FROM dwh.legacy_order_plan
             WHERE OLD.source='synthetic_erp' AND order_id=OLD.order_id AND qty_received IS NOT NULL
               AND source_updated_at=OLD.actual_arrival::timestamp AT TIME ZONE 'UTC'
               AND source_updated_at < NEW.source_updated_at
            ON CONFLICT DO NOTHING;
        INSERT INTO dwh.shipment_plan_revision
            (shipment_id,source_updated_at,ship_date,promised_arrival,actual_arrival,qty_shipped,qty_received,
             status,origin_port,destination_port,batch_id)
            VALUES (OLD.shipment_id,OLD.ship_date::timestamp AT TIME ZONE 'UTC',OLD.ship_date,OLD.promised_arrival,
                    OLD.actual_arrival,OLD.qty_shipped,OLD.qty_received,OLD.status,OLD.origin_port,OLD.destination_port,OLD.batch_id)
            ON CONFLICT DO NOTHING;
    END IF;
    RETURN NEW;
END $$;

CREATE OR REPLACE TRIGGER preserve_legacy_plan BEFORE UPDATE ON dwh.fact_orders
FOR EACH ROW WHEN (OLD.source_updated_at IS NULL AND NEW.source_updated_at IS NOT NULL)
EXECUTE FUNCTION dwh.preserve_legacy_receipt_plan();
CREATE OR REPLACE TRIGGER preserve_legacy_plan BEFORE UPDATE ON dwh.fact_shipments
FOR EACH ROW WHEN (OLD.source_updated_at IS NULL AND NEW.source_updated_at IS NOT NULL)
EXECUTE FUNCTION dwh.preserve_legacy_receipt_plan();

ALTER TABLE IF EXISTS features.stockpoint_daily ADD COLUMN IF NOT EXISTS unscheduled_qty double precision;
ALTER TABLE IF EXISTS features.stockpoint_daily ADD COLUMN IF NOT EXISTS unknown_qty_orders bigint;

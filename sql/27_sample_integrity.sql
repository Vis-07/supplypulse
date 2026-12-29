CREATE TABLE IF NOT EXISTS dwh.sample_receipt_inferences (
    shipment_id text PRIMARY KEY, order_id text NOT NULL,
    inferred_qty int NOT NULL CHECK (inferred_qty > 0),
    snapshot_sha256 text NOT NULL, inferred_at timestamptz NOT NULL DEFAULT now()
);

-- Enforce new writes immediately. Validate existing rows after the sample repair.
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='dwh.supplier_components'::regclass
                   AND conname='sourcing_share_fraction') THEN
        ALTER TABLE dwh.supplier_components ADD CONSTRAINT sourcing_share_fraction
            CHECK (share_pct IS NOT NULL AND share_pct > 0 AND share_pct <= 1) NOT VALID;
    END IF;
END $$;

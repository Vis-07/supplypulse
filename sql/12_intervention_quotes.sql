-- One source-confirmed offer to this stockpoint. Costs are incremental INR;
-- available_units is releasable carrier capacity, qualified backup allocation,
-- or donor surplus after its own commitments and reserves.
CREATE TABLE IF NOT EXISTS dwh.intervention_quotes (
    quote_id TEXT PRIMARY KEY,
    component_id TEXT NOT NULL REFERENCES dwh.dim_component(component_id),
    warehouse_id TEXT NOT NULL REFERENCES dwh.dim_warehouse(warehouse_id),
    action_type TEXT NOT NULL CHECK (action_type IN ('air_expedite','switch_backup_supplier','transfer_buffer_stock')),
    source_id TEXT NOT NULL CHECK (btrim(source_id) <> ''),
    order_id TEXT REFERENCES dwh.fact_orders(order_id),
    shipment_id TEXT REFERENCES dwh.fact_shipments(shipment_id),
    quoted_on DATE NOT NULL,
    valid_until DATE NOT NULL CHECK (valid_until >= quoted_on),
    revised_eta DATE NOT NULL CHECK (revised_eta > quoted_on),
    available_units INTEGER NOT NULL CHECK (available_units >= 0),
    fixed_cost NUMERIC(14,2) NOT NULL CHECK (fixed_cost >= 0),
    unit_premium NUMERIC(14,2) NOT NULL CHECK (unit_premium >= 0),
    CHECK (action_type <> 'air_expedite' OR order_id IS NOT NULL),
    CHECK (action_type <> 'transfer_buffer_stock' OR source_id <> warehouse_id)
);
CREATE INDEX IF NOT EXISTS ix_intervention_quotes_lookup
ON dwh.intervention_quotes(component_id, warehouse_id, quoted_on, valid_until);

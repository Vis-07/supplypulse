-- Order snapshots are end-of-day cumulative balances. Each shipment represents
-- one delivery lot, with received quantity effective on actual_arrival.
ALTER TABLE dwh.fact_orders ADD COLUMN IF NOT EXISTS state_date DATE;
ALTER TABLE dwh.fact_shipments ADD COLUMN IF NOT EXISTS qty_shipped INTEGER CHECK (qty_shipped >= 0);
ALTER TABLE dwh.fact_shipments ADD COLUMN IF NOT EXISTS qty_received INTEGER CHECK (qty_received >= 0);

CREATE TABLE IF NOT EXISTS dwh.order_state_daily (
    order_id TEXT NOT NULL REFERENCES dwh.fact_orders(order_id) ON DELETE CASCADE,
    state_date DATE NOT NULL,
    qty_received INTEGER NOT NULL CHECK (qty_received >= 0),
    status TEXT NOT NULL,
    PRIMARY KEY (order_id, state_date)
);

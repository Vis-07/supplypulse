-- Shadow runs freeze the inputs and rule result actually available to the pilot.
ALTER TABLE serving.alerts ADD COLUMN IF NOT EXISTS is_shadow BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE serving.alerts DROP CONSTRAINT IF EXISTS alerts_entity_type_check;
ALTER TABLE serving.alerts ADD CONSTRAINT alerts_entity_type_check
    CHECK (entity_type IN ('component', 'supplier', 'shipment', 'order'));

CREATE TABLE IF NOT EXISTS serving.order_warning_runs (
    warehouse_id TEXT NOT NULL, as_of_date DATE NOT NULL, rule_version TEXT NOT NULL,
    buyer TEXT, inventory_rows INTEGER NOT NULL, recorded_at TIMESTAMPTZ DEFAULT now() NOT NULL,
    PRIMARY KEY (warehouse_id, as_of_date, rule_version)
);
CREATE TABLE IF NOT EXISTS serving.order_warning_observations (
    warehouse_id TEXT NOT NULL, as_of_date DATE NOT NULL, rule_version TEXT NOT NULL,
    order_id TEXT NOT NULL, component_id TEXT NOT NULL, supplier_id TEXT NOT NULL,
    buyer TEXT, warned BOOLEAN NOT NULL, need_by DATE NOT NULL,
    required_units INTEGER NOT NULL CHECK(required_units > 0),
    units_at_risk INTEGER NOT NULL CHECK(units_at_risk >= 0),
    alert_id INTEGER REFERENCES serving.alerts(alert_id), evidence JSONB NOT NULL,
    PRIMARY KEY (warehouse_id,as_of_date,rule_version,order_id),
    FOREIGN KEY (warehouse_id,as_of_date,rule_version)
      REFERENCES serving.order_warning_runs(warehouse_id,as_of_date,rule_version)
);

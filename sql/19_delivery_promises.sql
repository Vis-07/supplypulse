CREATE TABLE IF NOT EXISTS serving.delivery_promises (
    alert_id bigint NOT NULL REFERENCES serving.alerts(alert_id) ON DELETE CASCADE,
    order_id text NOT NULL REFERENCES dwh.fact_orders(order_id),
    promised_units integer NOT NULL CHECK (promised_units > 0),
    due_date date NOT NULL,
    recorded_by text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (alert_id, order_id)
);

-- Extra tables for the external datasets (weather, PortWatch, DataCo, Olist). Idempotent.

CREATE TABLE IF NOT EXISTS dwh.dim_weather_location (
    location_id TEXT PRIMARY KEY,
    label TEXT,
    lat DOUBLE PRECISION NOT NULL,
    lon DOUBLE PRECISION NOT NULL
);

-- nearest weather grid point for each supplier / warehouse (distance kept: far = low confidence)
CREATE TABLE IF NOT EXISTS dwh.dim_location_link (
    entity_type TEXT NOT NULL CHECK (entity_type IN ('supplier','warehouse')),
    entity_id TEXT NOT NULL,
    weather_location_id TEXT NOT NULL REFERENCES dwh.dim_weather_location(location_id),
    distance_km DOUBLE PRECISION,
    PRIMARY KEY (entity_type, entity_id)
);

CREATE TABLE IF NOT EXISTS dwh.dim_port_chokepoint (
    port_or_chokepoint_id TEXT PRIMARY KEY,   -- PortWatch portid, e.g. port1188 / chokepoint1
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('port','chokepoint')),
    country_iso3 CHAR(3),
    synthetic_port_name TEXT                  -- name used in dwh.fact_shipments.origin_port / destination_port
);

-- DataCo: shipment-delay training data (no customer PII is ever loaded)
CREATE TABLE IF NOT EXISTS dwh.train_dataco_shipments (
    order_id BIGINT NOT NULL,
    order_item_id BIGINT NOT NULL,
    order_date TIMESTAMP,
    shipping_date TIMESTAMP,
    days_shipping_real INT,
    days_shipping_scheduled INT,
    delay_days INT,                           -- real - scheduled
    late_delivery_risk SMALLINT,              -- 1 = late
    delivery_status TEXT,
    shipping_mode TEXT,
    market TEXT,
    order_region TEXT,
    order_country TEXT,
    category_name TEXT,
    order_item_quantity INT,
    sales NUMERIC(12,2),
    order_status TEXT,
    latitude DOUBLE PRECISION,
    longitude DOUBLE PRECISION,
    source TEXT DEFAULT 'DataCo Smart Supply Chain',
    PRIMARY KEY (order_id, order_item_id)
);

-- Olist: one row per delivered order
CREATE TABLE IF NOT EXISTS dwh.train_olist_deliveries (
    order_id TEXT PRIMARY KEY,
    purchase_ts TIMESTAMP,
    approved_at TIMESTAMP,
    carrier_date TIMESTAMP,
    delivered_date TIMESTAMP,
    estimated_date TIMESTAMP,
    delay_days DOUBLE PRECISION,              -- delivered - estimated (negative = early)
    is_late BOOLEAN,
    seller_id TEXT,
    seller_state TEXT,
    customer_state TEXT,
    n_items INT,
    price_total NUMERIC(12,2),
    freight_total NUMERIC(12,2),
    weight_g DOUBLE PRECISION,
    distance_km DOUBLE PRECISION,
    source TEXT DEFAULT 'Olist Brazilian E-Commerce'
);

CREATE INDEX IF NOT EXISTS ix_dataco_order_date ON dwh.train_dataco_shipments (order_date);
CREATE INDEX IF NOT EXISTS ix_olist_purchase    ON dwh.train_olist_deliveries (purchase_ts);
CREATE INDEX IF NOT EXISTS ix_link_weather      ON dwh.dim_location_link (weather_location_id);

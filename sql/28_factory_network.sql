-- Demo master data stays separate from historical purchase shares and ERP contracts.
CREATE TABLE IF NOT EXISTS dwh.factory_contracts (
    component_id text REFERENCES dwh.dim_component ON DELETE CASCADE,
    supplier_id text REFERENCES dwh.dim_supplier ON DELETE CASCADE,
    standby boolean NOT NULL,
    daily_units integer NOT NULL CHECK (daily_units > 0),
    lead_days integer NOT NULL CHECK (lead_days >= 2),
    valid_from date NOT NULL, valid_until date NOT NULL CHECK (valid_until >= valid_from),
    qualified boolean NOT NULL DEFAULT true,
    PRIMARY KEY (component_id, supplier_id), UNIQUE (component_id, standby)
);
CREATE TABLE IF NOT EXISTS dwh.factory_routes (
    component_id text PRIMARY KEY REFERENCES dwh.dim_component ON DELETE CASCADE,
    donor text NOT NULL REFERENCES dwh.dim_warehouse,
    destination text NOT NULL REFERENCES dwh.dim_warehouse,
    activated_on date, opening_units integer CHECK (opening_units > 0),
    CHECK (destination <> donor AND (activated_on IS NULL)=(opening_units IS NULL))
);
CREATE TABLE IF NOT EXISTS dwh.factory_allocations (
    alert_id bigint PRIMARY KEY REFERENCES serving.alerts ON DELETE CASCADE,
    quote_id text NOT NULL, kind text NOT NULL CHECK (kind IN ('transfer_buffer_stock','switch_backup_supplier')),
    component_id text NOT NULL REFERENCES dwh.dim_component,
    source_id text NOT NULL, destination text NOT NULL REFERENCES dwh.dim_warehouse,
    units integer NOT NULL CHECK (units > 0), reserved_on date NOT NULL, eta date NOT NULL,
    state text NOT NULL CHECK (state IN ('held','queued','cancelled','expired','blocked','in_transit','ordered','received')),
    dispatched_on date, received_on date, order_id text UNIQUE,
    CHECK (eta > reserved_on AND source_id <> destination)
);
CREATE INDEX IF NOT EXISTS factory_resource ON dwh.factory_allocations
    (reserved_on,kind,component_id,source_id);

CREATE OR REPLACE VIEW dwh.available_interventions AS
SELECT q.quote_id,q.component_id,q.warehouse_id,q.action_type,q.source_id,q.order_id,q.shipment_id,
       q.quoted_on,q.valid_until,q.revised_eta,q.fixed_cost,q.unit_premium,
       greatest(0,q.available_units-coalesce(h.held,0))::int AS available_units
FROM dwh.intervention_quotes q LEFT JOIN (
    SELECT reserved_on,kind,component_id,source_id,sum(units) held FROM dwh.factory_allocations
    WHERE state IN ('held','queued') GROUP BY 1,2,3,4
) h ON left(q.quote_id,5)='SIMQ-' AND (q.quoted_on,q.action_type,q.component_id,q.source_id)
    =(h.reserved_on,h.kind,h.component_id,h.source_id)
WHERE left(q.quote_id,5)<>'SIMQ-' OR q.action_type<>'switch_backup_supplier'
    OR EXISTS (SELECT FROM dwh.factory_contracts k WHERE k.component_id=q.component_id
        AND k.supplier_id=q.source_id AND k.qualified AND k.standby AND k.daily_units>=q.available_units
        AND q.quoted_on>=k.valid_from AND q.revised_eta<=k.valid_until
        AND q.revised_eta=q.quoted_on+k.lead_days);

CREATE OR REPLACE FUNCTION dwh.seed_factory_network() RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM dwh.erp_ingestion_registry WHERE entity_type='demo_snapshot'
        AND source_system='synthetic_demo_restore' AND status='SUCCESS'
        AND file_checksum='e996976c86a5d5174c1b96758df570f8b0095bc5e460d1c6c0d52bc45615854b') THEN RETURN; END IF;
    INSERT INTO dwh.factory_contracts(component_id,supplier_id,standby,daily_units,lead_days,valid_from,valid_until)
    SELECT i.component_id,sc.supplier_id,false,greatest(1,ceil(sum(i.avg_daily_usage)*14)::int),
           greatest(2,sc.contract_lead_time_days),date '2026-10-31',date '2031-10-31'
    FROM dwh.fact_inventory_daily i JOIN dwh.supplier_components sc USING(component_id)
    WHERE i.date='2026-10-31' AND sc.is_primary AND i.component_id LIKE 'CX%'
      AND i.batch_id='portfolio61-v1'
    GROUP BY i.component_id,sc.supplier_id,sc.contract_lead_time_days ON CONFLICT DO NOTHING;

    -- Explicit synthetic standby agreements for higher criticality expansion parts.
    INSERT INTO dwh.factory_contracts(component_id,supplier_id,standby,daily_units,lead_days,valid_from,valid_until)
    SELECT p.component_id,s.supplier_id,true,greatest(1,p.daily_units/2),2+mod(p.lead_days,3),
           p.valid_from,p.valid_until
    FROM dwh.factory_contracts p JOIN dwh.dim_component b USING(component_id)
    CROSS JOIN LATERAL (
       SELECT d.supplier_id FROM dwh.dim_supplier d
       WHERE d.category=b.category AND d.tier=1 AND d.supplier_id<>p.supplier_id
         AND NOT EXISTS(SELECT FROM dwh.supplier_components x
             WHERE x.component_id=p.component_id AND x.supplier_id=d.supplier_id)
       ORDER BY md5(p.component_id||d.supplier_id) LIMIT 1
    ) s WHERE NOT p.standby AND b.criticality IN ('A','B') ON CONFLICT DO NOTHING;

    INSERT INTO dwh.factory_routes(component_id,donor,destination)
    SELECT i.component_id,i.warehouse_id,CASE i.warehouse_id WHEN 'W02' THEN 'W06' WHEN 'W06' THEN 'W02'
        WHEN 'W04' THEN 'W08' ELSE 'W04' END
    FROM dwh.fact_inventory_daily i JOIN dwh.factory_contracts p USING(component_id)
    WHERE NOT p.standby AND i.date='2026-10-31' AND i.warehouse_id IN ('W02','W06','W04','W08','W03')
      AND i.avg_daily_usage>=5
    ORDER BY i.avg_daily_usage DESC,i.component_id LIMIT 12 ON CONFLICT DO NOTHING;
END $$;
SELECT dwh.seed_factory_network();

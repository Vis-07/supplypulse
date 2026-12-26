"""Corrections restricted to the checksum-identified synthetic October portfolio."""
import gzip
import hashlib
import json
from collections import Counter
from pathlib import Path

from supplypulse.data_gen.sample_receipts import SNAPSHOT

ARCHIVE = Path(__file__).resolve().parents[3] / "data/sample/jury_2026-10-31.json.gz"


def receipt_evidence():
    raw = ARCHIVE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SNAPSHOT:
        raise ValueError("Unrecognized sample archive")
    tables = json.loads(gzip.decompress(raw))["tables"]
    orders = {o["order_id"]: o for o in tables["dwh.fact_orders"]}
    lots = tables["dwh.fact_shipments"]
    counts = Counter(s["order_id"] for s in lots)
    rows = []
    for lot in lots:
        if not lot["actual_arrival"]:
            continue
        order = orders[lot["order_id"]]
        if counts[lot["order_id"]] != 1 or not 0 < order["qty_received"] <= order["qty_ordered"]:
            raise ValueError(f"Ambiguous sample receipt {lot['shipment_id']}")
        rows.append({**order, **lot, "inferred": order["qty_received"]})
    return rows


def repair_sample(cur):
    cur.execute("""SELECT 1 FROM dwh.erp_ingestion_registry WHERE entity_type='demo_snapshot'
        AND source_system='synthetic_demo_restore' AND batch_id='2026-10-31'
        AND status='SUCCESS' AND file_checksum=%s LIMIT 1""", (SNAPSHOT,))
    if not cur.fetchone():
        return 0, 0
    cur.execute("""LOCK TABLE dwh.supplier_components, dwh.fact_orders, dwh.fact_shipments
                   IN SHARE ROW EXCLUSIVE MODE""")
    cur.execute("""
        UPDATE dwh.supplier_components sc SET share_pct=1
        WHERE sc.share_pct=100 AND sc.is_primary
          AND NOT EXISTS (SELECT FROM dwh.supplier_components other
                          WHERE other.component_id=sc.component_id AND other.supplier_id<>sc.supplier_id)
          AND EXISTS (SELECT FROM dwh.fact_orders o
            WHERE o.component_id=sc.component_id AND o.supplier_id=sc.supplier_id AND (
              (o.batch_id='industry-valve-v1' AND o.source='synthetic_case'
               AND sc.component_id='C-VALVE' AND sc.supplier_id='S-VALVE')
              OR (o.batch_id='portfolio61-v1' AND o.source='synthetic_erp'
                  AND sc.supplier_id ~ '^S[0-9]{3}$' AND sc.component_id='CX'||substr(sc.supplier_id,2))))
    """)
    shares = cur.rowcount
    # Only the original single lot is eligible. Later lots may have changed the PO balance.
    cur.execute("""
        WITH evidence AS (
            SELECT * FROM json_to_recordset(%s::json) AS e(shipment_id text, order_id text,
                supplier_id text, component_id text, warehouse_id text, qty_ordered int,
                ship_date date, actual_arrival date, inferred int)
        ), fixed AS (
            UPDATE dwh.fact_shipments s SET qty_received=e.inferred
            FROM evidence e JOIN dwh.fact_orders o USING (order_id)
            WHERE s.shipment_id=e.shipment_id AND s.order_id=e.order_id
              AND (o.supplier_id,o.component_id,o.warehouse_id,o.qty_ordered)
                  =(e.supplier_id,e.component_id,e.warehouse_id,e.qty_ordered)
              AND s.source='synthetic_erp' AND s.batch_id='gen_v1' AND s.source_updated_at IS NULL
              AND s.status='delivered' AND s.ship_date=e.ship_date AND s.actual_arrival=e.actual_arrival
              AND s.qty_received IS NULL AND (s.qty_shipped IS NULL OR s.qty_shipped>=e.inferred)
              AND o.qty_received=e.inferred+(
                  SELECT coalesce(sum(t.qty_received),0) FROM dwh.fact_shipments t
                  WHERE t.order_id=s.order_id AND t.shipment_id<>s.shipment_id)
              AND NOT EXISTS (SELECT FROM dwh.fact_shipments t WHERE t.order_id=s.order_id
                  AND t.shipment_id<>s.shipment_id AND t.actual_arrival IS NOT NULL AND t.qty_received IS NULL)
            RETURNING s.shipment_id,s.order_id,s.qty_received
        )
        INSERT INTO dwh.sample_receipt_inferences(shipment_id,order_id,inferred_qty,snapshot_sha256)
        SELECT shipment_id,order_id,qty_received,%s FROM fixed
    """, (json.dumps(receipt_evidence()), SNAPSHOT))
    return shares, cur.rowcount

"""Reconcile a bundled synthetic ERP fixture twice in an isolated migrated database."""
import json
from pathlib import Path

from supplypulse.config import get_settings
from supplypulse.db import get_connection
from supplypulse.ingestion.erp_loader import ERPLoader


def main():
    settings = get_settings()
    if settings.environment == "production" or not any(x in settings.postgres_db for x in ("_audit_", "_demo_")):
        raise SystemExit("Use an isolated database whose name contains _audit_ or _demo_; production is prohibited")
    data = json.loads((Path(__file__).resolve().parents[1] / "data/sample/industry_erp.json").read_text())
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO dwh.dim_component VALUES ('AUDIT_C1','Synthetic part','Test','A',125) ON CONFLICT DO NOTHING")
            cur.execute("INSERT INTO dwh.dim_warehouse VALUES ('AUDIT_W1','Synthetic warehouse','IND',19,73) ON CONFLICT DO NOTHING")
        conn.commit()
        report = []
        for iteration in (1, 2):
            for kind in ("suppliers", "orders", "shipments", "inventory", "demand"):
                _, result = ERPLoader(source_system="synthetic_acceptance_fixture").ingest_records(kind, data[kind], upsert_to_db=True)
                assert result.is_valid and result.failed_db_writes == 0, result.errors
                assert result.valid_count + result.rejected_count + result.duplicate_count == result.total_received
                report.append({"run": iteration, "entity": kind, **result.__dict__})
        checks = {
            "suppliers": ("dim_supplier", "supplier_id", ("supplier_name", "country_iso3")),
            "orders": ("fact_orders", "order_id", ("supplier_id", "component_id", "warehouse_id",
                                                    "promised_date", "qty_ordered", "unit_price")),
            "shipments": ("fact_shipments", "shipment_id", ("order_id", "ship_date", "promised_arrival", "status")),
            "inventory": ("fact_inventory_daily", "component_id", ("date", "warehouse_id", "on_hand", "on_order", "safety_stock")),
            "demand": ("fact_demand_daily", "component_id", ("date", "warehouse_id", "demand_qty")),
        }
        reconciled = {}
        with conn.cursor() as cur:
            for kind, (table, key, fields) in checks.items():
                expected = data[kind][0]
                cur.execute(f"SELECT {', '.join(fields)} FROM dwh.{table} WHERE {key}=%s", (expected[key],))
                rows = cur.fetchall()
                assert len(rows) == 1, f"Expected one {kind} record after replay"
                observed = dict(zip(fields, rows[0]))
                for field, value in observed.items():
                    actual = value.isoformat() if hasattr(value, "isoformat") else value
                    assert actual == expected[field], f"{kind}.{field} differs from ERP fixture"
                reconciled[kind] = observed
        print(json.dumps({"status": "passed", "data_kind": "synthetic", "reconciled": reconciled,
                          "runs": report}, indent=2, default=str))
    finally:
        conn.close()


if __name__ == "__main__":
    main()

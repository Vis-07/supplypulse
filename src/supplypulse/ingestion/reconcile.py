"""Compare independently exported warehouse balances and posted receipts with a dated SupplyPulse plan."""
import argparse
import csv
import json
from datetime import date

from sqlalchemy import text

from supplypulse.db import get_engine
from supplypulse.risk.receipts import outstanding_receipts


def read_export(path, warehouse, as_of, key, fields):
    records = {}
    with open(path, encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {key, "warehouse_id", "as_of_date", *fields}
        if not required.issubset(reader.fieldnames or ()):
            raise ValueError(f"Missing columns in {path}: {sorted(required - set(reader.fieldnames or ()))}")
        for number, row in enumerate(reader, 2):
            ident = row[key].strip()
            if not ident or ident in records or row["warehouse_id"] != warehouse or row["as_of_date"] != str(as_of):
                raise ValueError(f"Duplicate or missing identifier, wrong warehouse or as-of date in {path} row {number}")
            values = {k: row[k].strip() or None for k in fields}
            for k, value in values.items():
                if k.endswith("_qty") and value is not None:
                    if not value.isascii() or not value.isdigit():
                        raise ValueError(f"Expected a nonnegative integer for {k} in {path} row {number}")
                    values[k] = int(value)
            records[ident] = values
    return records


def _compare(expected, observed):
    differences = []
    unknown = []
    for key in sorted(expected.keys() | observed.keys()):
        if key not in expected or key not in observed:
            differences.append({"id": key, "erp": expected.get(key), "supplypulse": observed.get(key)})
            continue
        for field, value in expected[key].items():
            actual = observed[key][field]
            row = {"id": key, "field": field, "erp": value, "supplypulse": actual}
            if value is None or actual is None:
                unknown.append(row)
            elif value != actual:
                differences.append(row)
    return {"erp_rows": len(expected), "supplypulse_rows": len(observed),
            "differences": differences, "unknown": unknown}


def reconcile(connection, warehouse, as_of, receipt_start, expected_orders, expected_receipts):
    """Compare all open lines and the posted receipt ledger in the specified inclusive period."""
    if receipt_start > as_of:
        raise ValueError("The receipt start date must be on or before the balance date")
    params = {"wh": warehouse, "day": as_of, "start": receipt_start}
    if not connection.execute(text("SELECT 1 FROM dwh.dim_warehouse WHERE warehouse_id=:wh"), params).scalar():
        raise ValueError(f"Unknown warehouse {warehouse}")
    plan = outstanding_receipts(connection, as_of, warehouse_id=warehouse)
    terms = dict(connection.execute(text("""
        SELECT DISTINCT ON (o.order_id) o.order_id, r.qty_ordered FROM dwh.fact_orders o JOIN (
            SELECT order_id,source_updated_at,qty_ordered FROM dwh.order_plan_revision
            UNION ALL SELECT order_id,source_updated_at,qty_ordered FROM dwh.legacy_order_plan
        ) r USING(order_id) WHERE warehouse_id=:wh AND po_date<=:day
          AND (r.source_updated_at AT TIME ZONE 'UTC')::date<=:day
        ORDER BY o.order_id,r.source_updated_at DESC
    """), params).all())
    balances = {}
    for oid, lots in plan.groupby("order_id"):
        known = lots.outstanding_qty.notna().all()
        undated = lots.loc[lots.promised_date.isna(), "outstanding_qty"]
        outstanding = int(lots.outstanding_qty.sum()) if known else None
        balances[oid] = {"ordered_qty": terms[oid], "received_qty": terms[oid] - outstanding if known else None,
                         "open_qty": outstanding, "unscheduled_qty": int(undated.sum()) if undated.notna().all() else None}
    receipts = connection.execute(text("""
        WITH scoped AS (SELECT s.* FROM dwh.fact_shipments s JOIN dwh.fact_orders o USING(order_id)
            WHERE o.warehouse_id=:wh AND o.po_date<=:day),
        versions AS (
            SELECT s.order_id,r.shipment_id,r.source_updated_at,r.actual_arrival,r.qty_received,r.status
              FROM scoped s JOIN dwh.shipment_plan_revision r USING(shipment_id)
             WHERE (r.source_updated_at AT TIME ZONE 'UTC')::date<=:day
            UNION ALL
            SELECT order_id,shipment_id,ship_date::timestamp AT TIME ZONE 'UTC',actual_arrival,qty_received,status
              FROM scoped WHERE source_updated_at IS NULL AND ship_date<=:day
        ), latest AS (
            SELECT DISTINCT ON(shipment_id) * FROM versions ORDER BY shipment_id,source_updated_at DESC
        ) SELECT shipment_id,order_id,actual_arrival,qty_received FROM latest
           WHERE actual_arrival BETWEEN :start AND :day AND lower(coalesce(status,'')) NOT IN ('cancelled','canceled')
    """), params)
    posted = {sid: {"order_id": oid, "arrival_date": str(arrival), "received_qty": qty}
              for sid, oid, arrival, qty in receipts}
    orders, lots = _compare(expected_orders, balances), _compare(expected_receipts, posted)
    status = "difference" if orders["differences"] or lots["differences"] else (
        "incomplete" if orders["unknown"] or lots["unknown"] else "matched")
    return {"status": status, "warehouse": warehouse, "as_of_date": str(as_of), "receipt_start": str(receipt_start),
            "orders": orders, "receipts": lots}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--warehouse", required=True)
    parser.add_argument("--as-of", required=True, type=date.fromisoformat)
    parser.add_argument("--receipt-start", required=True, type=date.fromisoformat)
    parser.add_argument("--open-orders", required=True)
    parser.add_argument("--receipt-ledger", required=True)
    args = parser.parse_args()
    orders = read_export(args.open_orders, args.warehouse, args.as_of, "order_id",
                         ("ordered_qty", "received_qty", "open_qty", "unscheduled_qty"))
    receipts = read_export(args.receipt_ledger, args.warehouse, args.as_of, "shipment_id",
                           ("order_id", "arrival_date", "received_qty"))
    with get_engine().connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        result = reconcile(conn, args.warehouse, args.as_of, args.receipt_start, orders, receipts)
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["status"] == "matched" else 1)


if __name__ == "__main__":
    main()

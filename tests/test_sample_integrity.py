import csv
import gzip
import io
import json
import zipfile
from collections import Counter

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from supplypulse.data_gen.sample_integrity import ARCHIVE, receipt_evidence, repair_sample
from supplypulse.db import get_engine
from supplypulse.risk.graph import SupplyGraph


def test_expansion_contains_fractional_shares():
    with zipfile.ZipFile(ARCHIVE.with_name("portfolio61_2026-10-31.zip")) as archive:
        rows = list(csv.DictReader(io.StringIO(archive.read("supplier_components.csv").decode())))
    assert len({row["component_id"] for row in rows}) == len(rows) == 53
    assert all(float(row["share_pct"]) == 1 for row in rows)


def test_original_lot_evidence_reconciles_inventory():
    tables = json.loads(gzip.decompress(ARCHIVE.read_bytes()))["tables"]
    lots = receipt_evidence()
    assert len({row["shipment_id"] for row in lots}) == len(lots) == 182
    assert all(row["actual_arrival"] and row["inferred"] > 0 for row in lots)
    assert any(row["inferred"] < row["qty_ordered"] for row in lots)
    receipts = Counter()
    for row in lots:
        receipts[row["warehouse_id"], row["component_id"], row["actual_arrival"]] += row["inferred"]
    demand = {(r["warehouse_id"], r["component_id"], r["date"]): r["demand_qty"]
              for r in tables["dwh.fact_demand_daily"]}
    previous = {}
    for row in sorted(tables["dwh.fact_inventory_daily"], key=lambda r: r["date"]):
        point = row["warehouse_id"], row["component_id"]
        key = (*point, row["date"])
        if point in previous:
            assert row["on_hand"] == max(0, previous[point] + receipts[key] - demand[key])
        previous[point] = row["on_hand"]


def test_sample_repair_replay_and_fraction_guard(db_ready):
    with get_engine().connect() as conn:
        if not conn.scalar(text("SELECT count(*) FROM dwh.sample_receipt_inferences")):
            pytest.skip("Requires the October sample")
        with conn.connection.cursor() as cur:
            assert repair_sample(cur) == (0, 0)
        assert conn.scalar(text("""
            SELECT count(*) FROM dwh.sample_receipt_inferences i JOIN dwh.fact_shipments s
            USING(shipment_id,order_id) WHERE i.inferred_qty=s.qty_received
        """)) == 182
        if conn.scalar(text("SELECT count(*) FROM dwh.supplier_components WHERE supplier_id='S-VALVE'")):
            graph = SupplyGraph(conn)
            assert graph.blast_radius("S-VALVE")["daily_value_at_risk"] == round(graph.usage["C-VALVE"] * 100)
        with pytest.raises(IntegrityError, match="sourcing_share_fraction"):
            conn.execute(text("UPDATE dwh.supplier_components SET share_pct=100 WHERE component_id='C167'"))

"""Check the optional expansion against the shipped directory without changing a database."""
import gzip
import json
from pathlib import Path

import pandas as pd

from scripts.expand_synthetic_portfolio import CFG, DAY, simulate


def test_portfolio_generation_balances_and_repeats():
    path = Path(__file__).resolve().parents[1] / "data/sample/jury_2026-10-31.json.gz"
    with gzip.open(path, "rt", encoding="utf-8") as stream:
        tables = json.load(stream)["tables"]
    directory = pd.DataFrame(tables["dwh.dim_supplier"])
    linked = {row["supplier_id"] for row in tables["dwh.supplier_components"]}
    missing = directory[~directory.supplier_id.isin(linked)]
    assert len(missing) == 53
    data = simulate(missing)
    replay = simulate(missing.iloc[::-1])
    for name, frame in data.items():
        pd.testing.assert_frame_equal(frame, replay[name])
    orders = data["fact_orders"]
    lots = data["fact_shipments"]
    inventory = data["fact_inventory_daily"]
    demand = data["fact_demand_daily"]
    assert set(orders.supplier_id) == set(missing.supplier_id)
    assert set(inventory.warehouse_id) == {row["warehouse_id"] for row in tables["dwh.dim_warehouse"]}
    assert inventory.groupby("component_id").date.nunique().eq(CFG.n_days).all()
    assert lots.ship_date.le(DAY).all()
    assert lots.actual_arrival.dropna().le(DAY).all()
    assert lots.order_id.is_unique and orders.order_id.is_unique
    assert set(lots.order_id) == set(orders.order_id)
    on_order = orders[orders.qty_received.isna()].groupby("component_id").qty_ordered.sum()
    closing = inventory[inventory.date == DAY].set_index("component_id")
    assert closing.on_order.eq(on_order.reindex(closing.index, fill_value=0)).all()
    received = lots.merge(orders[["order_id", "component_id"]], on="order_id").dropna(subset=["actual_arrival"])
    receipts = received.groupby(["component_id", "actual_arrival"]).qty_received.sum()
    keys = ["component_id", "date"]
    balances = inventory.merge(demand[keys + ["demand_qty"]], on=keys, validate="one_to_one").set_index(keys)
    prior = balances.groupby(level=0).on_hand.shift()
    expected = (prior + receipts.reindex(balances.index, fill_value=0) - balances.demand_qty).clip(lower=0)
    assert balances.on_hand[prior.notna()].eq(expected[prior.notna()]).all()

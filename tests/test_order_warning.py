"""Known-at-issue order warnings, independent receipt outcomes and workload accounting."""
from datetime import date, timedelta
from unittest.mock import MagicMock

import pandas as pd

from supplypulse.risk.order_warning import _save_case, order_predictions
from supplypulse.risk.order_warning_evaluation import evaluate
from supplypulse.risk.outbox import enqueue

DAY = date(2026, 1, 1)


def stock(units=20, usage=10):
    return pd.DataFrame([dict(warehouse_id="W01", component_id="C", on_hand=units, avg_daily_usage=usage,
                              batch_id="stock-v1")])


def supply(oid, units, days):
    return dict(order_id=oid, warehouse_id="W01", component_id="C", supplier_id="S", shipment_id=None,
                outstanding_qty=units, promised_date=DAY + timedelta(days=days) if days is not None else None,
                order_batch_id="po-v1", shipment_batch_id=None)


def test_order_warning_allocates_split_supply_and_demand_once():
    supply_rows = [supply("P1", 10, 3), supply("P1", 10, 4), supply("P2", 30, 9)]
    p1, p2 = order_predictions(DAY, stock(), pd.DataFrame(supply_rows))
    assert p1["warned"] is False and p1["required_units"] == 10
    assert (p2["order_id"], p2["units_at_risk"], p2["need_by"]) == ("P2", 10, date(2026, 1, 6))
    assert p2["evidence"]["milestones"][0]["required"] == 10
    assert p2["evidence"]["inventory_batch"] == "stock-v1"
    assert p2["evidence"]["lots"]["P2"][0]["order_batch"] == "po-v1"
    assert sum(p["evidence"]["milestones"][-1]["required"] for p in (p1, p2)) == 50


def test_overdue_or_undated_supply_cannot_cover_an_earlier_requirement():
    for days in (-1, 0, None):
        row, = order_predictions(DAY, stock(0), pd.DataFrame([supply("P", 5, days)]))
        assert row["warned"] and row["need_by"] == date(2026, 1, 2) and row["units_at_risk"] == 5
    assert not order_predictions(DAY, stock(), pd.DataFrame([supply("P", None, 1)]))
    assert not order_predictions(DAY, stock(1000), pd.DataFrame([supply("P", 20, 3)]))


def test_evaluation_counts_missed_and_unknown_and_unduplicated_workload():
    arrivals = [
        dict(order_id="A", actual_arrival=DAY + timedelta(days=6), qty_received=20),
        dict(order_id="B", actual_arrival=DAY + timedelta(days=1), qty_received=None),
        dict(order_id="C", actual_arrival=DAY + timedelta(days=2), qty_received=20),
    ]
    rows = []
    for i, (oid, eta) in enumerate([("A", 10), ("B", 10), ("C", 10), ("D", 1)]):
        row, = order_predictions(DAY, stock(), pd.DataFrame([supply(oid, 10, eta)]))
        rows.append(dict(**row, episode_start=DAY, as_of_date=DAY, alert_id=i, buyer="buyer"))
    rows.append(dict(rows[0], as_of_date=DAY + timedelta(days=1)))
    runs = [{"buyer": "buyer", "as_of_date": DAY + timedelta(days=j)} for j in range(7)]
    r = evaluate(rows, arrivals, runs, DAY, DAY + timedelta(days=6), DAY + timedelta(days=20))
    assert (r["useful_warnings"], r["unknown_warning_outcomes"], r["other_evaluable_warnings"]) == (1, 1, 1)
    assert r["missed_disruptions"] == 1 and r["median_advance_days"] == 3
    assert r["warnings"] == 3 and r["workload_by_buyer"][0]["warnings_per_buyer_week"] == 3
    empty = evaluate([], [], runs, DAY, DAY + timedelta(days=6), DAY + timedelta(days=20))
    assert empty["recall"] is None and empty["disruption_starts"] == 0


def test_shadow_case_skips_notification_channel_selection():
    enqueue(None, {"is_shadow": True})


def test_useful_warning_requires_a_miss_on_its_issued_quantity_and_deadline():
    row, = order_predictions(DAY, stock(0, 10), pd.DataFrame([supply("A", 30, 10)]))
    prediction = dict(**row, episode_start=DAY, as_of_date=DAY, alert_id=11, buyer="buyer")
    # The first 10 units arrive in time. A later quantity milestone is genuinely missed.
    receipts = [dict(order_id="A", actual_arrival=DAY + timedelta(days=1), qty_received=10)]
    runs = [dict(buyer="buyer", as_of_date=DAY)]
    result = evaluate([prediction], receipts, runs, DAY, DAY, DAY + timedelta(days=14))
    assert result["disruption_starts"] == result["missed_disruptions"] == 1
    assert result["useful_warnings"] == 0 and result["other_evaluable_warnings"] == 1


def test_missing_inventory_values_do_not_predict_or_raise():
    assert order_predictions(DAY, stock(units=pd.NA), pd.DataFrame([supply("A", 15, 2)])) == []


def test_order_case_values_unmet_units_using_the_price_read_at_issue():
    import json

    for unit_cost, exposure in [(7.25, 72.5), (0, 0), (None, None), (-1, None)]:
        inventory = stock(0, 10).assign(unit_cost=unit_cost)
        prediction, = order_predictions(DAY, inventory, pd.DataFrame([supply("A", 30, 10)]))
        conn = MagicMock()
        _save_case(conn, prediction, DAY, "buyer", None)
        args = conn.execute.call_args_list[0].args[1]
        assert args["exposure"] == exposure
        assert json.loads(args["context"])["unit_cost_inr"] == (unit_cost if exposure is not None else None)

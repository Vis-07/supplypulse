from datetime import date, timedelta
from types import SimpleNamespace

import pandas as pd

from supplypulse.risk.interventions import InterventionQuote, Receipt, StockPlan, costed_movement
from supplypulse.streaming import quotes


def test_quote_coverage_and_limits():
    day = date(2026, 12, 15)

    def point(supplier, warehouse, stock, backup=None):
        return SimpleNamespace(
            supplier_id=supplier,
            component_id="P",
            warehouse_id=warehouse,
            backup_supplier_id=backup,
            backup_units=70,
            backup_days=2,
            lat=20,
            lon=72,
            on_hand=stock,
            safety_stock=20,
            avg_daily_usage=10,
            unit_cost=100,
        )

    points = [point("S1", "W1", 20, "S2"), point("S2", "W2", 170)]
    schedule = pd.DataFrame(
        [
            dict(
                component_id="P",
                warehouse_id="W1",
                order_id="PO",
                shipment_id="SH",
                supplier_id="S1",
                promised_date=day + timedelta(days=13),
                outstanding_qty=37,
            )
        ]
    )
    rows = quotes.offers(day, points, schedule)
    assert rows == quotes.offers(day, points, schedule)
    assert len({q["qid"] for q in rows}) == 3
    assert {q["src"] for q in rows} == {"S2", "W2", "SIM-AIR"}
    plan = StockPlan(day, 20, 10, (Receipt("PO", "SH", 37, day + timedelta(days=13)),))
    for q in rows:
        if q["wid"] != "W1":
            continue
        quote = InterventionQuote(q["qid"], q["kind"], q["src"], q["qty"], q["eta"], q["fee"], q["premium"], q["oid"], q["sid"])
        if q["kind"] == "air_expedite":
            # At day nine these 37 units would all be used within the horizon anyway.
            # Expediting them would move the shortage without reducing total missed units.
            earlier = StockPlan(day, 20, 10, (Receipt("PO", "SH", 37, day + timedelta(days=9)),))
            assert costed_movement(earlier, earlier.shortage(), quote) is None
        move = costed_movement(plan, plan.shortage(), quote)
        assert move and move.shortage_after.units < plan.shortage().units
        assert q["qty"] == {"W2": 120, "SIM-AIR": 37, "S2": 70}[q["src"]]
    schedule.loc[0, "promised_date"] = day
    points[1].on_hand = 50
    assert len(quotes.offers(day, points, schedule)) == 1
    points[0].backup_units = 0
    assert not quotes.offers(day, points, schedule)


def test_quotes_are_practice_only(monkeypatch):
    monkeypatch.setattr(quotes, "active", lambda: True)
    monkeypatch.delenv("ERP_PILOT_WAREHOUSE", raising=False)
    for mode in ("real", "simulation", "history"):
        monkeypatch.setenv("OPERATING_MODE", mode)
        assert quotes.enabled() == (mode != "history")
    monkeypatch.setenv("OPERATING_MODE", "real")
    monkeypatch.setenv("ERP_PILOT_WAREHOUSE", "W01")
    assert not quotes.refresh(None, date.today())

"""Unit tests for prescriptive business logic, financial expected loss, and safety stock."""

from dataclasses import asdict
from datetime import date, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import text

from supplypulse.risk.interventions import InterventionQuote, Receipt, StockPlan
from supplypulse.risk.prescriptive import (
    calculate_expected_loss,
    canonical_alert,
    generate_prescriptive_actions,
    recommend_safety_stock,
)


def test_calculate_expected_loss():
    # 50 units/day, on_hand = 200, unit cost INR 40, horizon = 14 days (demand = 700 units, short = 500)
    res = calculate_expected_loss(
        p_stockout=0.60,
        avg_daily_usage=50.0,
        on_hand=200.0,
        unit_cost=40.0,
        criticality="B",
        horizon_days=14,
    )
    assert res["units_short"] == 500.0
    assert res["lost_margin_inr"] > 0
    assert res["expedite_cost_inr"] > 0
    assert res["production_penalty_inr"] > 0
    assert res["total_impact_inr"] == res["lost_margin_inr"] + res["production_penalty_inr"]
    assert res["expected_loss_inr"] == round(0.60 * res["total_impact_inr"], 2)
    assert res["currency"] == "INR"
    # Misleading un-converted _usd aliases must not be emitted
    assert all(not k.endswith("_usd") for k in res)


AS_OF = date(2026, 10, 31)


def day(n):
    return AS_OF + timedelta(days=n)


def compare(plan, quotes=(), p=.5, unit_cost=2000, criticality="C"):
    loss = calculate_expected_loss(p, plan.avg_daily_usage, plan.on_hand, unit_cost, criticality, plan=plan)
    actions = generate_prescriptive_actions(loss["expected_loss_inr"], loss["units_short"], unit_cost, "S2", criticality,
                                           p, plan=plan, quotes=quotes)
    assert len([o for o in actions if o.is_recommended]) == 1
    return loss, {o.action_type: o for o in actions}


def quote(kind="air_expedite", source="carrier", capacity=200, eta=2, premium=5):
    return InterventionQuote("Q1", kind, source, capacity, day(eta), 0, premium,
                             "PO1" if kind == "air_expedite" else None, "SH1" if kind == "air_expedite" else None)


def test_c246_frozen_inputs_have_timing_exposure_and_no_free_expedite():
    # PO009520 is overdue as of 31 October. PO009861 is due after the horizon.
    plan = StockPlan(AS_OF, 10, 4.57, (Receipt("PO009520", "SH009520", 90, day(-3)),
                                        Receipt("PO009861", "SH009861", 94, day(17))))
    loss, options = compare(plan, p=.5736842, unit_cost=2010.86, criticality="A")
    assert loss["horizon_units_short"] == 0
    assert loss["first_shortage_date"] == "2026-11-03"
    assert loss["units_short"] == pytest.approx(53.98)
    assert loss["expected_loss_inr"] > 0
    baseline = options["accept_risk"]
    assert baseline.is_recommended and baseline.title == "No costed intervention available"
    assert "Confirm receipt dates and obtain quotes" in baseline.description
    # An existing v3 snapshot may still carry the earlier generic monitoring label.
    stored = [asdict(o) for o in options.values()]
    stored[-1]["title"] = "Accept Risk & Monitor Daily"
    assert canonical_alert({"prescriptive_action_options": stored})["recommended_action"] == baseline.title
    for action in options.values():
        assert action.p_after == .5736842
        assert action.estimated_saving == 0
        if action.action_type != "accept_risk":
            assert action.feasibility == "unavailable" and action.estimated_cost is None


def test_dated_receipt_can_cover_horizon_but_leave_a_bridge_gap():
    plan = StockPlan(AS_OF, 10, 4.57, (Receipt("PO1", "SH1", 90, day(9)),))
    loss, options = compare(plan, (quote(),))
    assert loss["horizon_units_short"] == 0
    assert loss["units_short"] == pytest.approx(26.56)  # eight demand days before receipt
    air = options["air_expedite"]
    assert (air.order_id, air.shipment_id, air.quantity) == ("PO1", "SH1", 27)
    assert (air.original_eta, air.revised_eta) == ("2026-11-09", "2026-11-02")
    assert air.estimated_cost == 135 and air.estimated_saving == loss["expected_loss_inr"]
    assert air.is_recommended and air.feasibility == "conditional"
    assert options["transfer_buffer_stock"].net_savings is None


@pytest.mark.parametrize("capacity,eta,on_hand", [(0, 2, 10), (90, 4, 10), (90, 2, 100)])
def test_zero_quantity_late_arrival_or_adequate_stock_cannot_earn_savings(capacity, eta, on_hand):
    plan = StockPlan(AS_OF, on_hand, 4.57, (Receipt("PO1", "SH1", 90, day(9)),))
    loss, options = compare(plan, (quote(capacity=capacity, eta=eta),))
    air = options["air_expedite"]
    assert air.quantity == 0 and air.estimated_saving == 0
    assert air.p_after == .5 and air.feasibility == "unavailable" and not air.is_recommended
    assert options["accept_risk"].is_recommended
    if on_hand == 100:
        assert loss["units_short"] == 0 and loss["first_shortage_date"] is None


def test_no_action_beats_every_negative_intervention():
    # Loss INR 1,000, one unit worth INR 1,000 avoided, air quote INR 1,342.
    plan = StockPlan(AS_OF, 0, 1, (Receipt("PO1", "SH1", 14, day(2)),))
    quotes = (quote(eta=1, premium=1342),
              quote("switch_backup_supplier", "S2", eta=1, premium=2000),
              quote("transfer_buffer_stock", "W2", eta=1, premium=1800))
    loss, by_type = compare(plan, quotes, unit_cost=8000)
    assert loss["expected_loss_inr"] == 1000
    assert by_type["air_expedite"].net_savings == -342
    assert all(a.net_savings < 0 for a in by_type.values() if a.action_type != "accept_risk")
    assert by_type["accept_risk"].net_savings == 0
    assert by_type["accept_risk"].is_recommended
    assert "highest estimated net benefit among priced options" in by_type["accept_risk"].description
    assert by_type["accept_risk"].roi_pct is None


def test_break_even_quote_is_distinguished_from_unpriced_options():
    plan = StockPlan(AS_OF, 0, 1, (Receipt("PO1", "SH1", 14, day(2)),))
    _, options = compare(plan, (quote(eta=1, premium=1000),), unit_cost=8000)
    assert options["air_expedite"].net_savings == 0
    assert options["accept_risk"].is_recommended
    assert options["accept_risk"].title == "Monitoring ties for highest estimated net benefit"


@pytest.mark.parametrize("kind,source", [("switch_backup_supplier", "S2"), ("transfer_buffer_stock", "W2")])
def test_only_source_confirmed_available_units_are_valued(kind, source):
    plan = StockPlan(AS_OF, 1, 2, ())
    _, options = compare(plan, (quote(kind, source, capacity=3, eta=1),))
    option = options[kind]
    assert option.quantity == 3
    assert option.estimated_saving == 3 * 2000 * .25 * .5
    assert option.net_savings == option.estimated_saving - 15


def test_raw_probability_is_held_fixed_including_zero():
    plan = StockPlan(AS_OF, 10, 4.57, (Receipt("PO1", "SH1", 90, day(9)),))
    _, zero = compare(plan, (quote(),), p=0)
    _, low = compare(plan, (quote(),), p=.3)
    _, high = compare(plan, (quote(),), p=.9)
    assert zero["air_expedite"].p_after == 0 and zero["air_expedite"].estimated_saving == 0
    assert zero["accept_risk"].is_recommended
    assert low["air_expedite"].p_after == .3 and high["air_expedite"].p_after == .9
    assert high["air_expedite"].estimated_saving == 3 * low["air_expedite"].estimated_saving


def test_aggregate_supply_without_a_dated_plan_cannot_support_an_intervention():
    options = generate_prescriptive_actions(688421.04, 0, 2010.86, "S2", "A", .5736842, 10, 4.57)
    assert all(o.feasibility == "unavailable" for o in options if o.action_type != "accept_risk")
    assert next(o for o in options if o.is_recommended).action_type == "accept_risk"


def test_alert_generator_prices_only_a_live_quote_on_its_receipt(db_ready):
    from supplypulse.db import get_engine
    from supplypulse.risk.generate import _component_economics

    token = uuid4().hex
    ids = {"cid": f"C-{token}", "wid": f"W-{token}", "po": f"PO-{token}", "shipment": f"SH-{token}"}
    stock = SimpleNamespace(component_id=ids["cid"], warehouse_id=ids["wid"], created=AS_OF,
                            on_hand=10, avg_daily_usage=4.57, p_stockout_14d=.5736842)
    # Closing this connection rolls back the isolated fixture, including the offers.
    with get_engine().connect() as connection:
        connection.execute(text("INSERT INTO dwh.dim_component(component_id, component_name) VALUES (:cid,'Test')"), ids)
        connection.execute(text("INSERT INTO dwh.dim_warehouse(warehouse_id, warehouse_name) VALUES (:wid,'Test')"), ids)
        connection.execute(text("""INSERT INTO dwh.fact_orders(order_id, po_date, component_id, warehouse_id,
            qty_ordered, promised_date) VALUES (:po, :asof, :cid, :wid, 90, :original)"""),
            {**ids, "asof": AS_OF, "original": day(9)})
        connection.execute(text("""INSERT INTO dwh.fact_shipments(shipment_id, order_id, ship_date, promised_arrival)
            VALUES (:shipment, :po, :asof, :original)"""), {**ids, "asof": AS_OF, "original": day(9)})
        for suffix, issued, expires, premium in [("valid", AS_OF, day(1), 5),
                                                  ("expired", day(-4), day(-1), 0),
                                                  ("future", day(1), day(2), 0)]:
            connection.execute(text("""INSERT INTO dwh.intervention_quotes(quote_id, component_id, warehouse_id,
                source_id, action_type, order_id, shipment_id, quoted_on, valid_until, revised_eta, available_units,
                fixed_cost, unit_premium)
                VALUES (:qid, :cid, :wid, 'carrier', 'air_expedite', :po, :shipment, :issued, :expires,
                        :revised, 90, 0, :premium)"""), {**ids, "qid": token + suffix, "issued": issued,
                                                         "expires": expires, "revised": day(2), "premium": premium})
        _, loss, options = _component_economics(connection, stock, 2010.86, "A", None)
    best = next(o for o in options if o["is_recommended"])
    assert best["quote_id"] == token + "valid"
    assert (best["quantity"], best["estimated_cost"], best["order_id"], best["shipment_id"]) == (27, 135, ids["po"], ids["shipment"])
    assert best["estimated_saving"] == loss


def test_recommend_safety_stock():
    # Lead time = 16 days, lead time std = 2 days, daily demand = 50, demand std = 10, current ss = 40
    rec = recommend_safety_stock(
        lead_time_days=16.0,
        lead_time_std_days=2.0,
        avg_daily_demand=50.0,
        demand_std=10.0,
        current_safety_stock=40.0,
        criticality="B",
        unit_cost=25.0,
    )
    assert rec["criticality"] == "B"
    assert rec["target_service_level_pct"] == 95.0
    assert rec["recommended_safety_stock"] > 40
    assert rec["safety_stock_adjustment_units"] > 0
    assert rec["currency"] == "INR"
    assert "working_capital_impact_inr" in rec
    assert "working_capital_impact_usd" not in rec
    assert rec["risk_reduction_status"] == "OPTIMAL_PROTECTION"

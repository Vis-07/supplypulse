"""Rollback-only scenarios for a migrated and expanded practice database."""
from collections import Counter
from datetime import datetime, time, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from supplypulse.db import get_engine
from supplypulse.streaming import network, quotes
from supplypulse.streaming.factory import _balances, _dispatch, _record_plans


@pytest.fixture
def network_db(db_ready, monkeypatch):
    with get_engine().connect() as c:
        if not c.scalar(text("SELECT current_database() LIKE 'supplypulse_demo_stream%' "
                             "AND EXISTS(SELECT FROM dwh.factory_contracts WHERE standby)")):
            pytest.skip("Requires a restored practice factory")
        monkeypatch.setattr(quotes, "enabled", lambda: True)
        monkeypatch.setattr(network, "enabled", lambda: True)
        day = c.scalar(text("SELECT max(date) FROM dwh.fact_inventory_daily"))
        quotes.refresh(c, day)
        yield c, day


def offer(c, day, kind):
    return c.execute(text("""SELECT *,available_units AS quantity FROM dwh.available_interventions
        WHERE quoted_on=:day AND action_type=:kind AND available_units>0
        ORDER BY revised_eta,quote_id LIMIT 1"""), dict(day=day, kind=kind)).mappings().one()


def case(c, q, aid):
    c.execute(text("""INSERT INTO serving.alerts(alert_id,entity_id,entity_type,warehouse_id,new_level,
        score,recommended_action) VALUES (:aid,:component_id,'component',:warehouse_id,'high',80,'test')"""),
              dict(q, aid=aid))


def test_shared_capacity_cancel_and_dispatch(network_db):
    c, day = network_db
    q = offer(c, day, "switch_backup_supplier")
    case(c, q, -81)
    case(c, q, -82)
    with c.connection.cursor() as cur:
        network.reserve(cur, -81, q)
        with pytest.raises(HTTPException):
            network.reserve(cur, -82, q)
        network.transition(cur, -81, "cancelled")
        network.reserve(cur, -82, q)
        network.transition(cur, -82, "executing")
    tomorrow = day + timedelta(days=1)
    stamp = datetime.combine(tomorrow, time.min, tzinfo=timezone.utc)
    network.dispatch(c, tomorrow, stamp)
    _record_plans(c, stamp + timedelta(microseconds=1))
    network.dispatch(c, tomorrow, stamp)
    assert c.scalar(text("SELECT count(*) FROM dwh.fact_shipments WHERE order_id='RES--82'")) == 1
    assert c.scalar(text("SELECT qty_ordered FROM dwh.fact_orders WHERE order_id='RES--82'")) == q.quantity
    with c.connection.cursor() as cur, pytest.raises(HTTPException):
        network.transition(cur, -82, "verified_complete")


def test_warehouse_conservation_and_replay(network_db):
    c, day = network_db
    q = offer(c, day, "transfer_buffer_stock")
    case(c, q, -83)
    with c.connection.cursor() as cur:
        network.reserve(cur, -83, q)
        network.transition(cur, -83, "executing")
    tomorrow = day + timedelta(days=1)
    stamp = datetime.combine(tomorrow, time.min, tzinfo=timezone.utc)
    delta = network.dispatch(c, tomorrow, stamp)
    assert delta[q.component_id, q.source_id] == -q.quantity
    if tomorrow < q.revised_eta:
        assert sum(delta.values()) == -q.quantity
        delta.update(network.dispatch(c, q.revised_eta, stamp))
    assert delta[q.component_id, q.warehouse_id] == q.quantity
    assert sum(delta.values()) == 0
    assert not network.dispatch(c, q.revised_eta, stamp)


def test_suspended_contract_and_expiration(network_db):
    c, day = network_db
    q = offer(c, day, "switch_backup_supplier")
    for aid in (-84, -85):
        case(c, q, aid)
        with c.connection.cursor() as cur:
            network.reserve(cur, aid, dict(q, quantity=1))
            if aid == -84:
                network.transition(cur, aid, "executing")
    c.execute(text("UPDATE dwh.factory_contracts SET qualified=false WHERE standby"))
    assert not c.scalar(text("SELECT count(*) FROM dwh.available_interventions WHERE quoted_on=:d "
                             "AND action_type='switch_backup_supplier' AND left(quote_id,5)='SIMQ-'"), dict(d=day))
    tomorrow = day + timedelta(days=1)
    assert not network.dispatch(c, tomorrow, datetime.combine(tomorrow, time.min, tzinfo=timezone.utc))
    assert c.execute(text("SELECT state FROM dwh.factory_allocations WHERE alert_id IN (-84,-85) "
                          "ORDER BY alert_id")).scalars().all() == ["expired", "blocked"]


def test_stockpoint_activation_and_capacity(network_db):
    c, day = network_db
    tomorrow = day + timedelta(days=1)
    stamp = datetime.combine(tomorrow, time.min, tzinfo=timezone.utc)
    c.execute(text("UPDATE dwh.factory_contracts SET daily_units=1 WHERE NOT standby"))
    c.execute(text("""UPDATE dwh.fact_inventory_daily i SET on_hand=safety_stock+ceil(6*avg_daily_usage)
            FROM dwh.factory_routes r WHERE r.component_id=i.component_id AND r.donor=i.warehouse_id
            AND i.date=:day AND r.activated_on IS NULL"""), dict(day=day))
    rows = _balances(c, tomorrow, stamp, 123, Counter())
    assert sum(r["transfer_net"] for r in rows) == 0
    assert all(r["opening"] + r["transfer_net"] - r["consumed"] == r["closing"] for r in rows)
    assert not c.scalar(text("""SELECT count(*) FROM (SELECT o.component_id FROM dwh.fact_orders o
        JOIN dwh.factory_contracts k USING(supplier_id,component_id)
        WHERE o.po_date=:day AND NOT k.standby GROUP BY o.component_id HAVING sum(qty_ordered)>1) excess"""),
        dict(day=tomorrow))
    assert c.scalar(text("""SELECT count(*) FROM dwh.factory_routes WHERE activated_on IS NULL""")) == 0


def test_donor_sale_blocks_queued_transfer(network_db):
    c, day = network_db
    q = offer(c, day, "transfer_buffer_stock")
    case(c, q, -86)
    with c.connection.cursor() as cur:
        network.reserve(cur, -86, q)
        network.transition(cur, -86, "executing")
    c.execute(text("""UPDATE dwh.fact_inventory_daily SET on_hand=safety_stock WHERE date=:quoted_on
                 AND component_id=:component_id AND warehouse_id=:source_id"""), dict(q))
    tomorrow = day + timedelta(days=1)
    assert not network.dispatch(c, tomorrow, datetime.combine(tomorrow, time.min, tzinfo=timezone.utc))
    assert c.scalar(text("SELECT state FROM dwh.factory_allocations WHERE alert_id=-86")) == "blocked"


def test_split_dispatch_conserves_odd_quantity(network_db):
    c, day = network_db
    c.execute(text("""INSERT INTO dwh.fact_orders(order_id,po_date,supplier_id,component_id,warehouse_id,
        qty_ordered,qty_received,unit_price,promised_date,status,source,state_date)
        SELECT 'SIM-ODD-LOT',:d,supplier_id,component_id,warehouse_id,251,0,unit_price,:d+5,
        'open','factory_simulation',:d FROM dwh.fact_orders LIMIT 1"""), dict(d=day))
    stamp = datetime.combine(day, time.min, tzinfo=timezone.utc)
    assert _dispatch(c, day, stamp, "SIM-ODD-LOT") == ["SIM-ODD-LOT"]
    assert not _dispatch(c, day, stamp, "SIM-ODD-LOT")
    assert c.execute(text("""SELECT count(*),sum(qty_shipped),max(promised_arrival)-min(promised_arrival)
        FROM dwh.fact_shipments WHERE order_id='SIM-ODD-LOT'""")).one() == (2, 251, 2)

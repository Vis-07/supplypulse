"""Boundary cases for continuous operation. All provider and broker I/O is local to each test."""

import io
import os
import sys
from contextlib import nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pandas as pd
import pytest
import requests
from sqlalchemy import text

from supplypulse.db import get_engine
from supplypulse.streaming import erp, public, worker


@pytest.mark.parametrize("index,bad", [(0, 91), (1, -1), (2, -81), (2, 301), (3, 61), (4, -1), (5, 0), (6, 61), (0, None)])
def test_reject_before_simulation(monkeypatch, index, bad):
    from supplypulse.dashboard import app

    submit = Mock()
    monkeypatch.setattr(app, "api", submit)
    values = [14, 0, 0, 0, 0, 12, 0]
    values[index] = bad
    message = app.run_interactive_simulation(1, "supplier", "S001", None, None, None, *values)
    assert message.role == "alert" and "must be between" in message.children
    submit.assert_not_called()


def test_port_baseline_invariant_to_lookback(monkeypatch):
    data = [dict(attributes=dict(date=str(d.date()), portid="port1", portcalls=20 + i % 71))
            for i, d in enumerate(pd.date_range("2025-01-01", periods=230))]
    response = Mock()

    def fetch(url, **kw):
        response.json.return_value = {"features": data[-kw["resultRecordCount"]:][::-1]}
        return response

    monkeypatch.setattr(public, "fetch", fetch)
    short = public.ports(["port1"], False, 30)
    long = public.ports(["port1"], False, 90)
    assert len(long) == 90 and short == long[-30:]
    assert public.ports(["invalid"], True, 90) == []


def test_archive_retry_and_isolation(monkeypatch, db_ready):
    today = str(datetime.now(timezone.utc).date())
    rows = [dict(day=today, id="history-test", value=2)]

    class Inline:
        def map(self, fn, names):
            return map(fn, names)

    monkeypatch.setattr(public, "ThreadPoolExecutor", lambda n: nullcontext(Inline()))
    for name in ("weather", "ports", "pressure", "commodities"):
        monkeypatch.setattr(public, name, Mock(return_value=rows))
    with get_engine().connect() as c:
        engine = SimpleNamespace(connect=lambda: nullcontext(c), begin=lambda: nullcontext(c))
        sql = text("SELECT * FROM serving.live_sources ORDER BY name")
        before = c.execute(sql).all()
        notice = text("SELECT count(*) FROM serving.live_changes WHERE transaction_id=txid_current()")
        assert c.scalar(notice) == 0
        for expected in (1, 0):
            result = public.refresh(engine, archive_only=True)
            assert len(result) == 5 and all(r[1:] == ("archived", expected) for r in result)
            assert c.scalar(notice) == 1
        assert public.weather.call_args.args[-1] == 90
        public.pressure.assert_called_with(120)
        pause = Mock()
        monkeypatch.setattr(public, "time", SimpleNamespace(sleep=pause))
        public.ports.side_effect = [public.PortWatchRateLimit(), rows, public.PortWatchRateLimit(), public.PortWatchRateLimit()]
        retry = {n: s for n, s, _ in public.refresh(engine, archive_only=True)}
        assert retry["PortWatch ports"] == "archived"
        assert retry["PortWatch chokepoints"] == "PortWatchRateLimit"
        assert pause.call_count == 2
        public.ports.side_effect = TimeoutError
        public.weather.return_value = [dict(day="2999-01-01")]
        errors = dict((n, s) for n, s, _ in public.refresh(engine, archive_only=True))
        assert errors["Weather"] == "ValueError" and errors["PortWatch ports"] == "TimeoutError"
        assert before == c.execute(sql).all()


def test_monthly_prices_missing_values_and_limit(monkeypatch):
    df = pd.DataFrame({"months": ["2025M01", "2025M02", "2025M03"], "Copper": [10, None, 15],
                       "Aluminum": [1, 2, 3], "Crude oil, Brent": [5, 6, 9]})
    monkeypatch.setattr(public, "fetch", Mock(return_value=SimpleNamespace(text="", content=b"data")))
    monkeypatch.setattr(public.pd, "read_excel", lambda *args, **kw: df)
    rows = public.commodities(1)
    assert len(rows) == 3 and all(r["day"] == "2025-03-31" and r["change"] == 50 for r in rows)


def test_file_worker_ignores_fresh_and_duplicate_files(tmp_path, monkeypatch):
    from supplypulse.api import warehouse_files

    monkeypatch.setenv("LIVE_DROP", str(tmp_path))
    save = Mock(return_value={"status": "saved", "errors": [], "batch_id": "batch"})
    monkeypatch.setattr(warehouse_files, "import_batch", save)
    for name in ("demand_a.csv", "inventory_a.csv", "other_a.csv", "suppliers_new.csv", "ignore.txt"):
        path = tmp_path / name
        path.write_text("item,units\nC1,7\n")
        if "new" not in name:
            os.utime(path, (1, 1))
    engine = MagicMock()
    engine.connect.return_value.__enter__.return_value.scalar.side_effect = [True, False, False]
    erp.files(engine)
    save.assert_called_once()
    assert save.call_args.args[:2] == ("inventory", "save")
    calls = engine.begin.return_value.__enter__.return_value.execute.call_args_list
    assert [call.args[1]["s"] for call in calls] == ["saved", "rejected"]


@pytest.mark.parametrize("case", ["date", "formula", "sheets", "width"])
def test_import_workbook(case):
    from openpyxl import Workbook

    book = Workbook()
    book.active.append([datetime(2026, 11, 2), 1])
    if case == "formula":
        book.active.append(["=A1+1"])
    if case == "sheets":
        book.create_sheet()
    if case == "width":
        book.active.append([1] * 81)
    buf = io.BytesIO()
    book.save(buf)
    if case == "date":
        assert erp.spreadsheet(buf.getvalue()) == "2026-11-02,1\n"
    else:
        with pytest.raises(ValueError):
            erp.spreadsheet(buf.getvalue())


def test_service_renews_expired_session_and_replays_same_reference(monkeypatch):
    monkeypatch.setenv("ERP_API_URL", "http://example.invalid")
    monkeypatch.setenv("API_TOKEN", "fixture")
    session = MagicMock()
    session.headers = {}
    unauthorized = Mock(status_code=401)
    unauthorized.raise_for_status.side_effect = requests.HTTPError
    ok = Mock(status_code=200)
    ok.json.return_value = dict(running=True, date="2026-11-02", items=[dict(component_id="C1", warehouse_id="W01")])
    session.get.side_effect = [unauthorized, ok, ok]
    session.post.return_value.json.return_value = {"access_token": "short-lived", "status": "saved"}
    monkeypatch.setattr(erp.requests, "Session", lambda: session)
    monkeypatch.setattr(erp, "time", SimpleNamespace(sleep=Mock(side_effect=[None, None, StopIteration])))
    with pytest.raises(StopIteration):
        erp.send_sales()
    calls = session.post.call_args_list
    assert len(calls) == 4 and calls[1].args[0].endswith("/auth/login")
    assert calls[2] == calls[3] and calls[3].kwargs["json"]["reference"] == "sales-2026-11-02"


@pytest.mark.parametrize("failure,assigned", [(True, True), (False, True), (False, False)])
def test_broker_offset_handling_and_close(monkeypatch, failure, assigned):
    consumer = Mock()
    consumer.poll.return_value.error.return_value = "lost connection" if failure else None
    consumer.assignment.return_value = [1] if assigned else []
    consumer.committed.return_value = [SimpleNamespace(offset=-1001)]
    consumer.get_watermark_offsets.return_value = (12, 31)
    kafka = Mock()
    kafka.Consumer.return_value = consumer
    monkeypatch.setitem(sys.modules, "confluent_kafka", kafka)
    monkeypatch.setattr(worker, "active_topics", lambda: ["local-test"])
    monkeypatch.setattr(worker, "handle", Mock())
    monkeypatch.setattr(worker, "heartbeat", Mock())
    monkeypatch.setattr(worker, "stop", Mock())
    worker.stop.is_set.side_effect = [False, True]
    if failure:
        with pytest.raises(RuntimeError, match="lost connection"):
            worker.consume(None, {}, None)
        worker.handle.assert_not_called()
    else:
        worker.consume(None, {}, None)
        worker.handle.assert_called_once()
        assert worker.heartbeat.call_args.kwargs["lag"] == (19 if assigned else None)
    assert kafka.Consumer.call_args.args[0]["enable.auto.commit"] is False
    consumer.close.assert_called_once()


@pytest.mark.parametrize("state", ["pending", "new", "monitor_error", "mature"])
def test_monitor_waits_for_sales_and_complete_days(monkeypatch, state):
    from supplypulse.streaming import continuous as ct

    engine = MagicMock()
    c = engine.connect.return_value.__enter__.return_value
    day = datetime(2026, 11, 30).date()
    c.scalar.side_effect = [day, False, None, 12]
    writer = engine.begin.return_value.__enter__.return_value
    writer.scalar.side_effect = [day, "version-a"]
    n = 60 if state == "mature" else 12
    frame = pd.DataFrame({"actual": [0, 1] * (n // 2), "probability": [0.25, 0.75] * (n // 2)})
    sample = pd.DataFrame({k: range(60) for k in ct.MONITORED_FEATURES})
    sample["as_of_date"] = pd.date_range(end=day, periods=60)
    monkeypatch.setattr(ct, "sales_pending", lambda *_: state == "pending")
    monkeypatch.setattr(ct.pd, "read_sql", Mock(side_effect=[frame, sample]))
    report = dict(status="error" if state == "monitor_error" else "ok", drift_status="unavailable", feature_drifts={})
    monkeypatch.setattr(ct, "run_model_monitoring", lambda *a, **kw: report)
    monkeypatch.setattr(ct, "save_validation", Mock())
    if state == "monitor_error":
        with pytest.raises(RuntimeError, match="Monitoring failed"):
            ct.monitor(engine)
        writer.execute.assert_not_called()
        return
    ct.monitor(engine)
    if state == "pending":
        ct.pd.read_sql.assert_not_called()
        ct.save_validation.assert_not_called()
        return
    ct.save_validation.assert_called_once()
    assert report["status"] == ("measured" if state == "mature" else "awaiting_outcomes")
    assert report["calibration"]["n"] == n
    assert report["drift_status"] == "simulation_windows"
    assert writer.execute.call_args.args[1]["candidate"] is None


@pytest.mark.parametrize("kind", ["inventory", "supplier", "demand", "shipment"])
def test_event_refresh_and_idempotency(kind):
    from datetime import timedelta

    from supplypulse.streaming import events, processing

    c = MagicMock()
    day = datetime(2026, 11, 2).date()
    point = dict(component_id="C1", warehouse_id="W01", supplier_id="S1")
    result = c.execute.return_value

    def update(payload):
        return processing.update(c, SimpleNamespace(payload=payload, snapshot=day), dict(payload.model_dump(), day=day))

    if kind == "inventory":
        result.scalar_one.return_value = 5
        result.rowcount = 1
        p = events.Inventory(**point, on_hand=3, safety_stock=5, daily_usage=3, status="below_safety")
        assert update(p)
        with pytest.raises(ValueError, match="Inconsistent"):
            update(p.model_copy(update={"status": "sufficient"}))
        result.scalar_one.return_value = 4
        with pytest.raises(ValueError, match="Safety stock"):
            update(p)
    elif kind == "supplier":
        p = events.Supplier(**point, severity=4, disrupted=True, otif_pct=70, contract_days=10)
        result.scalar.side_effect = [4, 3, 1]
        assert not update(p)
        assert update(p)
        assert c.execute.call_args.args[1]["delta"] == 1
        assert c.execute.call_args.args[1]["added"] == 0
        result.rowcount = 0
        with pytest.raises(ValueError, match="Missing supplier"):
            update(p)
    elif kind == "demand":
        c.scalar.return_value = 7
        assert not update(events.Demand(**point, quantity=7, historical_average=8, change_pct=-12.5))
    else:
        eta = day + timedelta(days=2)
        p = events.Shipment(**point, shipment_id="SH1", status="delayed", delay_days=2, expected_date=eta)
        row = dict(promised_date=day, promised_arrival=eta, status="delayed")
        result.mappings.return_value.one.return_value = row
        assert not update(p)
        with pytest.raises(ValueError, match="Invalid revised"):
            update(p.model_copy(update={"delay_days": 1}))
        row["status"] = "in_transit"
        result.scalar_one.return_value = datetime(2026, 11, 2, 1)
        assert update(p)
        assert "shipment_plan_revision" in str(c.execute.call_args.args[0])


def test_factory_reconciliation_and_reorder(monkeypatch):
    from collections import Counter

    from supplypulse.streaming import factory

    received = Counter({("C1", "W01"): 3})
    plan = pd.DataFrame([dict(component_id="C1", warehouse_id="W01", outstanding_qty=5)])
    monkeypatch.setattr(factory, "outstanding_receipts", lambda *_: plan)
    c = MagicMock()
    point = SimpleNamespace(component_id="C1", warehouse_id="W01", supplier_id="S1", avg_daily_usage=5,
                            contract_lead_time_days=8, on_hand=0, safety_stock=10, reorder_point=30, unit_cost=20)
    # SQLAlchemy mappings expose keys. This isolated point has no factory contract.
    c.execute.return_value.mappings.return_value.all.return_value = [vars(point)]
    c.scalar.return_value = None
    stamp = datetime(2026, 11, 2)
    row, = factory._balances(c, stamp.date(), stamp, 7, received)
    assert row["opening"] + row["received"] == row["closing"] + row["consumed"]
    assert row["shortage"] == row["demand"] - row["consumed"]
    assert row["on_order"] == 5 + row["ordered"] and row["order_id"]
    point.avg_daily_usage = 0
    with pytest.raises(ValueError, match="usage"):
        factory._balances(c, stamp.date(), stamp, 7, received)
    plan["outstanding_qty"] = None
    with pytest.raises(ValueError, match="unsized"):
        factory._balances(c, stamp.date(), stamp, 7, received)

from contextlib import nullcontext
from unittest.mock import MagicMock

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from supplypulse.risk import network_impact as network
from supplypulse.risk.scenarios import Params, ScenarioData, simulate_mc


def fixture():
    sd = ScenarioData.__new__(ScenarioData)
    sd.sup = pd.DataFrame(index=["A", "B", "C", "D"])
    sd.asof = pd.Timestamp("2026-01-01")
    sd.delay14 = pd.Series(dtype=float)
    sd.fc, sd.hist = {}, {}
    sd.inv = pd.DataFrame([dict(component_id="P", warehouse_id="W", on_hand=0.,
                                unit_cost=10., avg_daily_usage=10.)]).set_index(["component_id", "warehouse_id"])
    sd.orders = pd.DataFrame([dict(component_id="P", warehouse_id="W", supplier_id=supplier,
                                   promised_date=pd.Timestamp("2026-01-02"), overdue=0, outstanding_qty=qty)
                              for supplier, qty in [("A", 5), ("B", 80), ("C", 15)]])
    return sd


def test_cycles_overlaps_and_invalid_links():
    links = [("A", "B", .4), ("A", "C", .8), ("C", "B", .75), ("B", "A", 1),
             ("B", "D", .5), ("A", "E", None), ("A", "F", 1.1), ("A", "G", 0)]
    paths, missing = network.dependency_paths("A", links)
    assert missing == [["A", "E"], ["A", "F"]]
    assert set(paths) == {"A", "B", "C", "D"}
    assert paths["B"][1] == ("A", "C", "B")
    assert paths["D"][0] == pytest.approx(.3)
    assert network.dependency_paths("A", reversed(links)) == (paths, missing)


def test_only_exposed_quantity_moves_and_transfers_are_unchanged():
    sd = fixture()
    sd.transfers = {("P", "W"): [(1, 7)]}
    days = []
    simulate_mc(sd, "P", "W", Params(supplier_id="A", delay_days=3),
                downstream_shares={"B": .25}, daily=days)
    assert days[0]["receipts"] == 82
    assert days[3]["receipts"] == 25
    assert sum(d["receipts"] for d in days) == 107


def test_shared_point_reconciles_direct_and_indirect_impact():
    sd = fixture()
    links = [("A", "B", .5), ("B", "A", 1)]
    result = network.network_impact(sd, links, "A", 40)
    assert len(result["stockpoints"]) == 1
    assert result["direct_extra_inr"] == 50
    assert result["downstream_extra_inr"] == 400
    assert result["stockpoints"][0]["suppliers"] == ["A", "B"]
    assert network.network_impact(sd, links, "A", 0)["downstream_extra_inr"] == 0
    assert network.network_impact(sd, [], "D", 14)["stockpoints"] == []
    indirect = network.network_impact(sd, [("D", "B", .5)], "D", 40)
    assert indirect["direct_extra_inr"] == 0 and indirect["downstream_extra_inr"] == 400
    sd.orders.loc[1, "promised_date"] = pd.NaT
    partial = network.network_impact(sd, links, "A", 40)
    assert partial["receipt_coverage"]["omitted_records"] == 1
    assert partial["downstream_extra_inr"] == 0


def test_dashboard_calls_permission_checked_read_only_api(monkeypatch):
    from supplypulse.api import main
    from supplypulse.dashboard import app as dashboard

    conn, engine = MagicMock(), MagicMock()
    engine.connect.return_value.execution_options.return_value = nullcontext(conn)
    monkeypatch.setattr(main, "ENG", engine)
    monkeypatch.setitem(main.app.dependency_overrides, main.get_current_user,
                        lambda: main.UserContext(user="test", role="planner"))
    client = TestClient(main.app)
    url = "/v1/scenarios/network-delay"
    assert client.post(url, json={"supplier_id": "A", "delay_days": 91}).status_code == 422
    assert not engine.connect.called
    monkeypatch.setattr(network, "simulate_network", lambda c, s, d: network.network_impact(fixture(), [("A", "B", .5)], s, d))
    monkeypatch.setattr(dashboard, "api", lambda path, method, json: client.post(path, json=json).json())
    view = str(dashboard.trace_network(1, "A", 40))
    assert "A → B" in view and "₹450.00" in view
    assert str(conn.execute.call_args.args[0]) == "SET TRANSACTION READ ONLY"
    assert client.post(url, json={"supplier_id": "unknown"}).status_code == 422
    monkeypatch.setitem(main.app.dependency_overrides, main.get_current_user,
                        lambda: main.UserContext(user="test", role="viewer"))
    assert client.post(url, json={"supplier_id": "A"}).status_code == 403

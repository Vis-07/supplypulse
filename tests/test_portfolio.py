import itertools
from decimal import Decimal

import numpy as np
import pytest

from supplypulse.risk.portfolio import donor_loss, select_packages


def package(name, warehouse, cost, net, kind="air_expedite", source="S1", qty=6):
    return dict(quote_id=name, component_id="C1", warehouse_id=warehouse, cost_inr=cost,
                net_inr=net, action_type=kind, source_id=source, quantity=qty, capacity=10)


@pytest.mark.parametrize("limit", [0, 4.99, 5, 6, 10, 11, 50])
def test_matches_exhaustive_search(limit):
    packages = [package("A", "W1", 6, 9), package("B", "W1", 5, 8),
                package("C", "W2", 5, 7), package("D", "W3", 2, -1)]
    result = select_packages(packages, limit)
    best = 0
    for n in range(len(packages) + 1):
        for subset in itertools.combinations(packages, n):
            if len({p["warehouse_id"] for p in subset}) == n and sum(p["cost_inr"] for p in subset) <= limit:
                best = max(best, sum(p["net_inr"] for p in subset))
    assert result["modeled_net_inr"] == best
    assert result["spend_inr"] <= limit


def test_shared_supply_and_donor_conflicts():
    standby = "switch_backup_supplier"
    a, b = package("A", "W1", 1, 8, standby), package("B", "W2", 1, 7, standby)
    assert select_packages([a, b], 20)["selected"] == [a]
    assert select_packages([a, dict(b, quantity=4)], 20)["modeled_net_inr"] == 15
    transfer = package("T", "W3", 1, 12, "transfer_buffer_stock", "W1")
    assert select_packages([a, b, transfer], 20)["modeled_net_inr"] == 19
    assert donor_loss(np.array([-10, -2, 4]), 5) == pytest.approx(8 / 3)


def test_currency_and_invalid_quotes():
    free = package("F", "W1", 0, 1)
    assert select_packages([free], 0)["selected"] == [free]
    assert select_packages([dict(free, cost_inr=0.11)], Decimal("0.10"))["selected"] == []
    for budget in (-1, 0.005, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            select_packages([], budget)
    with pytest.raises(ValueError):
        select_packages([free, free], 20)
    with pytest.raises(ValueError):
        select_packages([dict(free, quantity=11)], 20)


def test_planner_route_and_dashboard(monkeypatch):
    from contextlib import nullcontext
    from unittest.mock import MagicMock

    from fastapi.testclient import TestClient

    from supplypulse.api import main
    from supplypulse.dashboard import app as dashboard
    from supplypulse.risk import portfolio

    conn = MagicMock()
    engine = MagicMock()
    engine.connect.return_value.execution_options.return_value = nullcontext(conn)
    monkeypatch.setattr(main, "ENG", engine)
    monkeypatch.setitem(main.app.dependency_overrides, main.get_current_user,
                        lambda: main.UserContext(user="planner-test", role="planner"))
    client = TestClient(main.app)
    path = "/v1/scenarios/portfolio"
    for invalid in [-1, 0.001, 10**13]:
        assert client.post(path, json={"budget_inr": invalid}).status_code == 422
    assert not engine.connect.called

    def example(tx, budget, delay):
        assert tx is conn and budget == 5000 and delay == 14
        assert str(conn.execute.call_args.args[0]) == "SET TRANSACTION READ ONLY"
        result = select_packages([dict(package("Q1", "W1", 125, 200), arrival="2026-12-31")], budget)
        return dict(result, as_of="2026-12-30", delay_days=delay, stockpoints=1,
                    eligible_quotes=1, simulation_quotes=True)

    monkeypatch.setattr(portfolio, "plan", example)
    monkeypatch.setattr(dashboard, "api", lambda url, method, json: client.post(url, json=json).json())
    view = str(dashboard.allocate_budget(1, 5000, 14))
    assert "₹4,875.00" in view and "₹200.00" in view and "Q1" in view
    monkeypatch.setitem(main.app.dependency_overrides, main.get_current_user,
                        lambda: main.UserContext(user="viewer-test", role="viewer"))
    assert client.post(path, json={"budget_inr": 5000}).status_code == 403

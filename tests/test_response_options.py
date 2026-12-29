from datetime import date, timedelta

import numpy as np
import pytest

from supplypulse.risk.response_options import compare_offers

DAY = date(2026, 12, 25)


def quote(kind="transfer_buffer_stock", **overrides):
    return {**dict(action_type=kind, source_id="W2", quote_id="Q", revised_eta=DAY + timedelta(days=2),
                   available_units=10, fixed_cost=2, unit_premium=1, order_id="O", shipment_id="L"), **overrides}


@pytest.mark.parametrize("budget,quantity", [(None, 6), (5, 3), (2, 0), (0, 0)])
def test_budget_and_preexisting_shortage(budget, quantity):
    deficits = np.array([[4] + [10] * 29])
    ranked = compare_offers((deficits, []), [quote()], DAY, 10, budget)
    assert ranked["options"][0]["quantity"] == quantity
    assert ranked["options"][0]["units_avoided"] == quantity
    if budget is not None:
        assert ranked["options"][0]["cost_inr"] <= budget


def test_tie_missing_cost_and_unconfirmed_supply():
    paths = (np.ones((2, 30)), [])
    offer = quote(revised_eta=DAY + timedelta(days=1), fixed_cost=9)
    assert compare_offers(paths, [offer], DAY, 10, None)["recommended"] == "accept_risk"
    assert compare_offers(paths, [offer], DAY, 0, None)["recommended"] is None
    assert compare_offers(paths, [offer], DAY, 10, None, incomplete=True)["recommended"] is None
    assert compare_offers(paths, [], DAY, 10, None)["quote_id"] is None


def test_acceleration_cannot_add_supply_or_bypass_outage():
    lot = ("O", "L", 2, np.array([5]), np.ones(1))
    offer = quote("air_expedite")
    paths = (np.arange(30)[None, :], [lot])
    assert compare_offers(paths, [offer], DAY, 10, None)["quote_id"] is None
    paths = (np.array([[0, 5, 5, 5] + [3] * 26]), [lot])
    assert compare_offers(paths, [offer], DAY, 10, None)["options"][0]["units_avoided"] == 2
    assert compare_offers(paths, [offer], DAY, 10, None, outage_days=2)["quote_id"] is None
    assert compare_offers((paths[0], [lot, lot]), [offer], DAY, 10, None)["quote_id"] is None


@pytest.mark.parametrize("kind", ["air_expedite", "switch_backup_supplier", "transfer_buffer_stock"])
def test_selection_matches_daily_inventory_replay_for_every_quantity(kind):
    rng = np.random.default_rng(44)
    demand = rng.poisson(2, (200, 30))
    eta = rng.integers(1, 36, 200)
    fill = rng.choice([0.5, 1.0], 200)
    days = np.arange(1, 31)
    original = days == eta[:, None]
    supply = original * (fill * 10)[:, None]
    supply[:, 12] += 50
    paths = (np.cumsum(demand - supply, axis=1) - 5, [("O", "L", 10, eta, fill)])

    def replay(qty):
        receipts = supply.copy()
        if kind == "air_expedite":
            moved = np.where(eta > 2, qty * fill, 0)
            receipts -= original * moved[:, None]
        else:
            moved = qty
        receipts[:, 1] += moved
        stock = 5
        lost = 0
        for t in range(30):
            balance = stock + receipts[:, t] - demand[:, t]
            lost += np.maximum(0, -balance).mean()
            stock = np.maximum(0, balance)
        return lost

    baseline = replay(0)
    expected = max(range(11), key=lambda q: (baseline - replay(q)) * 100 - (2 + q if q else 0))
    result = compare_offers(paths, [quote(kind)], DAY, 100, None)["options"][0]
    assert result["quantity"] == expected
    assert result["units_avoided"] == pytest.approx(baseline - replay(expected), abs=0.00051)

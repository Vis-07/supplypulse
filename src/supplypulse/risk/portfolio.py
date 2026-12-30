"""Read-only selection of individually sized quotes under one shared spending limit."""

import argparse
import json
from collections import Counter, defaultdict
from decimal import ROUND_HALF_UP, Decimal

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import csc_matrix
from sqlalchemy import text

from supplypulse.db import get_engine
from supplypulse.risk.response_options import compare_offers, current_offers
from supplypulse.risk.scenarios import Params, ScenarioData, simulate_mc


def paise(amount):
    value = Decimal(str(amount)) * 100
    if not value.is_finite() or abs(value) > 10**14:
        raise ValueError("Invalid INR amount")
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def select_packages(packages, budget):
    """One package per stockpoint, including donors. Never double-book standby units."""
    limit = paise(budget)
    if limit < 0 or Decimal(str(budget)) * 100 != limit:
        raise ValueError("Enter a non-negative shared budget with at most two decimal places")
    if len({p["quote_id"] for p in packages}) != len(packages):
        raise ValueError("Duplicate quote ID")
    candidates = [p for p in packages if paise(p["net_inr"]) > 0]
    spend = [paise(p["cost_inr"]) for p in candidates]
    values = [paise(p["net_inr"]) for p in candidates]
    rows = defaultdict(dict)
    capacity = {}
    for i, p in enumerate(candidates):
        part, dest, source = p["component_id"], p["warehouse_id"], p["source_id"]
        if spend[i] < 0 or not 0 < p["quantity"] <= p["capacity"]:
            raise ValueError("Invalid price or quantity")
        rows["point", part, dest][i] = 1
        if p["action_type"] == "transfer_buffer_stock":
            if source == dest:
                raise ValueError("Transfer requires a different warehouse")
            rows["point", part, source][i] = 1
        elif p["action_type"] == "switch_backup_supplier":
            key = ("standby", part, source)
            rows[key][i] = p["quantity"]
            capacity[key] = min(capacity.get(key, p["capacity"]), p["capacity"])
    chosen = []
    if candidates:
        rows["budget"] = dict(enumerate(spend))
        capacity["budget"] = limit
        ri, ci, data = zip(*((i, j, val) for i, row in enumerate(rows.values()) for j, val in row.items()))
        matrix = csc_matrix((data, (ri, ci)), shape=(len(rows), len(candidates)))
        upper = np.array([capacity.get(k, 1) for k in rows])
        solution = milp(-np.asarray(values, dtype=float), integrality=1, bounds=Bounds(0, 1),
                        constraints=LinearConstraint(matrix, 0, upper),
                        options={"mip_rel_gap": 0, "time_limit": 30})
        if not solution.success:
            raise RuntimeError(f"Portfolio optimization incomplete: {solution.message}")
        take = np.rint(solution.x).astype(int)
        if np.any(matrix @ take > upper) or not np.allclose(take, solution.x, atol=1e-6, rtol=0):
            raise RuntimeError("Solver result violated a portfolio constraint")
        chosen = np.flatnonzero(take)
    used = sum(spend[i] for i in chosen)
    return dict(budget_inr=limit / 100, spend_inr=used / 100, remaining_inr=(limit - used) / 100,
                modeled_net_inr=sum(values[i] for i in chosen) / 100,
                selected=[candidates[i] for i in chosen], positive_packages=len(candidates))


def donor_loss(max_deficit, quantity):
    """Additional lost demand if the donor releases inventory immediately."""
    return float(np.mean(np.maximum(max_deficit + quantity, 0) - np.maximum(max_deficit, 0)))


def plan(conn, budget, delay_days=14):
    select_packages([], budget)
    if not 0 <= delay_days <= 90:
        raise ValueError("Delay must be between 0 and 90 days")
    sd = ScenarioData(conn)
    day = sd.asof.date()
    if sd.inv.empty or not sd.inv.index.is_unique:
        raise ValueError("Missing or duplicate stockpoint inventory")
    if sd.receipt_coverage(list(sd.inv.index))["omitted_records"]:
        raise ValueError("Resolve incomplete receipts before planning")
    deficits, packages = {}, []
    offer_count = 0
    simulated = False
    for (cid, wid), inv in sd.inv.sort_index().iterrows():
        unit = float(inv.unit_cost)
        p = Params(scope="component", component_id=cid, warehouse_id=wid, n_sims=800, delay_days=delay_days)
        paths = []
        simulate_mc(sd, cid, wid, p, capture=paths)
        deficits[cid, wid] = paths[0][0].max(axis=1)
        offers = current_offers(conn, day, cid, wid)
        offer_count += len(offers)
        simulated |= any(r["quote_id"].startswith("SIMQ-") for r in offers)
        comparison = compare_offers(paths[0], offers, day, unit, budget)
        if comparison.get("reason"):
            raise ValueError(comparison["reason"])
        for row in comparison["options"]:
            if row["status"] == "conditional":
                packages.append(dict(row, component_id=cid, warehouse_id=wid))
    exclusions = Counter()
    eligible = []
    for row in packages:
        if row["action_type"] == "transfer_buffer_stock":
            donor = row["component_id"], row["source_id"]
            if donor not in deficits or sd.inv.loc[donor, "on_hand"] < row["quantity"]:
                exclusions["unconfirmed_donor_inventory"] += 1
                continue
            lost = donor_loss(deficits[donor], row["quantity"])
            penalty = paise(lost * float(sd.inv.loc[donor, "unit_cost"]))
            row.update(donor_extra_shortage=round(lost, 3), donor_cost_inr=penalty / 100,
                       net_inr=(paise(row["net_inr"]) - penalty) / 100)
        eligible.append(row)
    result = select_packages(eligible, budget)
    result.update(as_of=str(day), delay_days=delay_days, horizon_days=30, stockpoints=len(deficits),
                  exclusions=dict(exclusions), sizing="one independently sized package per quote",
                  eligible_quotes=offer_count, simulation_quotes=simulated)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget-inr", required=True, type=Decimal)
    parser.add_argument("--delay-days", type=int, default=14)
    args = parser.parse_args()
    with get_engine().connect().execution_options(isolation_level="REPEATABLE READ") as connection:
        connection.execute(text("SET TRANSACTION READ ONLY"))
        print(json.dumps(plan(connection, args.budget_inr, args.delay_days), indent=2, allow_nan=False))

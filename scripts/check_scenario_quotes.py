"""Read-only verification of the 30-day response comparison on a factory snapshot."""

from collections import Counter
from datetime import timedelta

from sqlalchemy import text

from supplypulse.db import get_engine
from supplypulse.risk.response_options import current_offers
from supplypulse.risk.scenarios import Params, ScenarioData, run_scenario
from supplypulse.streaming.reconciliation import reconcile


def verify():
    counts = Counter()
    with get_engine().connect().execution_options(isolation_level="REPEATABLE READ") as conn:
        conn.execute(text("SET TRANSACTION READ ONLY"))
        sd = ScenarioData(conn)
        day = sd.asof.date()
        if sd.inv.empty or not sd.inv.index.is_unique:
            raise ValueError("Expected a nonempty snapshot with unique inventory keys")
        for offset in range(3):
            snapshot = day - timedelta(days=offset)
            print(snapshot, reconcile(conn, snapshot), "stockpoints reconciled")
        quoted = 0
        for cid, wid in sd.inv.index:
            sd.offers = current_offers(conn, day, cid, wid)
            quoted += len(sd.offers)
            params = Params(scope="component", component_id=cid, warehouse_id=wid, delay_days=14, n_sims=800)
            previous = 0
            for budget in (0, 5000, None):
                result = run_scenario(params, sd, compare_offers=True, budget_inr=budget)
                comparison = result["offer_comparison"]
                context = (cid, wid, budget)
                if not comparison["options"]:
                    raise ValueError((context, comparison["reason"]))
                expected = result["comparison"]["disruption"]["expected_units_short_30d"]
                if abs(comparison["expected_units_short"] - expected) > 0.00101:
                    raise ValueError((context, "Disruption shortage mismatch"))
                for row in comparison["options"]:
                    if row["status"] != "conditional":
                        continue
                    if not 0 < row["quantity"] <= row["capacity"] or not 0 <= row["units_avoided"] <= expected + 0.001:
                        raise ValueError((context, "Invalid units", row))
                    if budget is not None and row["cost_inr"] > budget:
                        raise ValueError((context, "Budget exceeded", row))
                best = comparison["options"][0]
                if best["net_inr"] < previous or best["action_type"] != comparison["recommended"]:
                    raise ValueError((context, "Inconsistent recommendation", best))
                previous = best["net_inr"]
                counts[budget, best["action_type"]] += 1
        if not quoted:
            raise ValueError("No eligible offers. Check the factory mode and quote snapshot.")
        print(quoted, "eligible offers,", sum(counts.values()), "comparisons")
        for key, count in counts.items():
            print(key, count)


if __name__ == "__main__":
    verify()

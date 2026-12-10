"""Run the jury opening with installed project dependencies and no database."""
import gzip
import json
from pathlib import Path

import pandas as pd

from supplypulse.risk.scenarios import Params, ScenarioData, simulate_deterministic
from supplypulse.risk.scoring import level_of, stockpoint_rule_score, stockpoint_score


def scenario_fixture():
    inv = pd.DataFrame([{"component_id": "C1", "warehouse_id": "W1", "on_hand": 20.,
                         "avg_daily_usage": 10., "unit_cost": 100.}]).set_index(
                             ["component_id", "warehouse_id"])
    sd = ScenarioData.__new__(ScenarioData)
    sd.inv = inv
    sd.asof = pd.Timestamp("2026-01-01")
    sd.fc, sd.hist = {}, {}
    sd.delay14 = pd.Series(dtype=float)
    sd.orders = pd.DataFrame([{"component_id": "C1", "warehouse_id": "W1", "supplier_id": "S1",
                               "outstanding_qty": 500., "overdue": 0., "promised_date": pd.Timestamp("2026-01-03")}])
    return sd


def main():
    states = pd.DataFrame([
        dict(inv_vs_safety=1.0, cover_after_inbound=14., lead_time_planned=20.,
             max_overdue=0., sm_lt_pct_change=10., sm_late_pct_30d=10.),
        dict(inv_vs_safety=0.4, cover_after_inbound=4., lead_time_planned=28.,
             max_overdue=10., sm_lt_pct_change=50., sm_late_pct_30d=60.),
    ])
    scores = stockpoint_score([0.2, 0.2], stockpoint_rule_score(states))
    print("Worked example with stockout probability fixed at 20%")
    for name, score, band in zip(("Before", "After"), scores, level_of(scores)):
        print(f"{name}: {score:.2f}/100 ({band.title()})")
    print("The score changed. Notification also depends on threshold, persistence and corroborating signals.")

    snapshot = Path(__file__).resolve().parents[1] / "data/sample/jury_2026-10-31.json.gz"
    with gzip.open(snapshot, "rt", encoding="utf-8") as stream:
        tables = json.load(stream)["tables"]
    alert = next(row for row in tables["serving.alerts"] if row["alert_id"] == 1355)
    print(f"\nRecorded synthetic alert {alert['alert_id']} on {alert['as_of_date']}: "
          f"{alert['entity_id']} at {alert['warehouse_id']}, score {alert['score']}/100")
    evidence = [row for row in tables["serving.alert_evidence"] if row["alert_id"] == alert["alert_id"]]
    for row in sorted(evidence, key=lambda item: item["event_time"]):
        print(f"  {row['event_time'][:10]}  {row['description']}")
    print("Open /app/alerts?alert_id=1355 on the signed-in dashboard.")

    print("\nSeparate worked simulation: 20 units on hand, usage 10/day, 500 due on day 2.")
    data = scenario_fixture()
    for name, delay, bridge, arrival in (("Baseline", 0, 0, 0), ("14-day delay", 14, 0, 0),
                                          ("100 units on day 2", 14, 10, 2), ("100 units after horizon", 14, 10, 60)):
        params = Params(supplier_id="S1", delay_days=delay, bridge_days=bridge, bridge_lead_days=arrival)
        result = simulate_deterministic(data, "C1", "W1", params)
        print(f"{name}: {result['units_short']:.0f} units short over {len(result['curve'])} days")


if __name__ == "__main__":
    main()

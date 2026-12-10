"""Evaluate two already frozen supplier policies on an independent labeled database."""
import argparse
import json
from pathlib import Path

import pandas as pd

from supplypulse.db import get_engine
from supplypulse.risk.alerts import AlertParams
from supplypulse.risk.generate import supplier_series
from supplypulse.risk.supplier_warning import HORIZON_DAYS, replay_supplier_policy, warning_metrics


def evaluate_frozen(policies):
    eng = get_engine()
    series = supplier_series(eng)
    if series.empty:
        raise ValueError("The independent database needs daily scores.")
    horizon = pd.Timedelta(days=HORIZON_DAYS)
    start, end = series.as_of_date.min() + horizon, series.as_of_date.max() - horizon
    cutoff = pd.Timestamp(policies["test"]["outcome_cutoff"])
    if start > end or start - horizon <= cutoff:
        raise ValueError("Use a later history with complete lookback and follow-up.")
    events = pd.read_sql("SELECT disruption_id, entity_type, entity_id, start_date, is_false_alarm_style "
                         "FROM dwh.ground_truth_disruptions", eng, parse_dates=["start_date"])
    directory = pd.read_sql("SELECT supplier_id, region, country_iso3, category FROM dwh.dim_supplier", eng)
    result = {"scored_supplier_days": len(series), "suppliers": series.supplier_id.nunique()}
    for key in ("previous_policy", "candidate"):
        params = AlertParams(**{k.removeprefix("supplier_alert_"): v for k, v in policies[key].items()})
        episodes = replay_supplier_policy(series.loc[series.as_of_date <= end], params)
        result[key] = warning_metrics(episodes, events, directory, start, end)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("policies", type=Path)
    args = parser.parse_args()
    print(json.dumps(evaluate_frozen(json.loads(args.policies.read_text(encoding="utf-8"))), indent=2))

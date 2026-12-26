"""Read-only comparison of the two 30-day windows used by continuous monitoring."""

import json
from datetime import timedelta

import numpy as np
import pandas as pd
from sqlalchemy import text

from supplypulse.db import get_engine
from supplypulse.features.build_features import LATE_TOL_DAYS, delivery_metrics, delivery_observations
from supplypulse.models.monitoring import MONITORED_FEATURES, calculate_psi


def summarize(frame, day):
    keys = ["component_id", "warehouse_id"]
    if frame.duplicated(keys + ["date"]).any():
        raise ValueError("Duplicate stockpoint dates")
    dates = pd.date_range(end=day, periods=60)
    if set(frame.date) != set(dates):
        raise ValueError("Expected 60 consecutive dates")
    common = frame.groupby(keys).date.transform("size") == 60
    result = {}
    for name, rows in [("all", frame), ("continuous", frame[common])]:
        earlier = rows[rows.date < dates[30]]
        later = rows[rows.date >= dates[30]]
        metrics = {}
        for k in MONITORED_FEATURES + ["on_hand", "on_order", "safety_stock", "avg_daily_usage", "demand_qty"]:
            a, b = (s[k].to_numpy(float) for s in (earlier, later))
            if not (np.isfinite(a).all() and np.isfinite(b).all()):
                raise ValueError(f"Missing or non-finite {k}")
            metrics[k] = dict(
                psi=calculate_psi(a, b),
                means=[round(float(x.mean()), 5) if x.size else None for x in (a, b)],
                medians=[round(float(np.median(x)), 5) if x.size else None for x in (a, b)],
            )
        result[name] = dict(
            points=len(rows[keys].drop_duplicates()), rows=[len(earlier), len(later)], metrics=metrics,
            below_safety=[int((s.on_hand < s.safety_stock).sum()) for s in (earlier, later)],
            empty=[int((s.on_hand == 0).sum()) for s in (earlier, later)],
        )
    return result


def audit(conn):
    day = conn.scalar(text("SELECT max(date) FROM dwh.fact_inventory_daily"))
    if not day:
        raise ValueError("No inventory history")
    start = day - timedelta(days=59)
    split = day - timedelta(days=29)
    params = dict(start=start, day=day)
    frame = pd.read_sql(text("""
        WITH mix AS (
            SELECT sc.component_id, sd.as_of_date,
                   sum(sc.share_pct * delay_mean_14d) / nullif(sum(sc.share_pct), 0) AS delay,
                   sum(sc.share_pct * late_pct_30d) / nullif(sum(sc.share_pct), 0) AS late,
                   sum(sc.share_pct) AS shares
            FROM dwh.supplier_components sc JOIN features.supplier_daily sd USING(supplier_id)
            WHERE sd.as_of_date BETWEEN :start AND :day
            GROUP BY 1, 2
        )
        SELECT i.date, i.component_id, i.warehouse_id, i.on_hand, i.avg_daily_usage,
               i.safety_stock, i.on_order, d.demand_qty, f.inv_vs_safety, f.cover_days,
               f.sm_delay_mean_14d, f.sm_late_pct_30d, f.sm_wx_severe_7d, m.delay, m.late, m.shares
        FROM dwh.fact_inventory_daily i
        LEFT JOIN dwh.fact_demand_daily d USING(date, warehouse_id, component_id)
        LEFT JOIN features.stockpoint_daily f ON
            (i.date,i.component_id,i.warehouse_id) = (f.as_of_date,f.component_id,f.warehouse_id)
        LEFT JOIN mix m ON (i.date,i.component_id) = (m.as_of_date,m.component_id)
        WHERE i.date BETWEEN :start AND :day
    """), conn, params=params, parse_dates=["date"])
    result = summarize(frame, day)
    result.update(start=start, split=split, through=day)
    expected = dict(inv_vs_safety=frame.on_hand / frame.safety_stock.clip(lower=1),
                    cover_days=frame.on_hand / frame.avg_daily_usage,
                    sm_delay_mean_14d=frame.delay, sm_late_pct_30d=frame.late, shares=1.0)
    result["mismatches"] = {
        k: int((~np.isclose(frame[k], v, atol=1e-5)).sum())
        for k, v in expected.items()
    }
    arrivals = delivery_observations(conn)
    # Rebuild the two receipt-based supplier metrics before checking the weighted mix.
    # Open orders only affect other metrics. Include history for the 45-day carry-forward.
    supplier = pd.read_sql(text("""
        SELECT as_of_date, supplier_id, delay_mean_14d, late_pct_30d
        FROM features.supplier_daily WHERE as_of_date BETWEEN :start AND :day
    """), conn, params=params, parse_dates=["as_of_date"])
    dates = pd.date_range(start - timedelta(days=75), day)
    rebuilt = delivery_metrics(arrivals, supplier.supplier_id.unique(), dates, pd.DataFrame())
    result["supplier_days"] = len(supplier)
    for k in ["delay_mean_14d", "late_pct_30d"]:
        stored = supplier.pivot(index="as_of_date", columns="supplier_id", values=k)
        values = rebuilt[k].reindex(index=stored.index, columns=stored.columns)
        result["mismatches"][k] = int((~np.isclose(stored, values, atol=1e-5)).sum())
    result["receipts"] = []
    for first in [start, split]:
        observed = arrivals[arrivals.actual_arrival.between(pd.Timestamp(first), pd.Timestamp(first + timedelta(days=29)))]
        delays = observed.delay_days.dropna()
        result["receipts"].append(dict(
            total=len(observed), suppliers=int(observed.supplier_id.nunique()),
            missing_delay=len(observed) - len(delays), late=int((delays > LATE_TOL_DAYS).sum()),
            mean_delay=float(delays.mean()) if len(delays) else None,
        ))
    result["issued_predictions"] = [dict(r) for r in conn.execute(text("""
        WITH outcomes AS (
            SELECT component_id, warehouse_id, date AS as_of_date,
                   max((on_hand=0)::int) OVER w AS actual, count(*) OVER w AS n
            FROM dwh.fact_inventory_daily WHERE date BETWEEN :start AND :day
            WINDOW w AS (PARTITION BY component_id,warehouse_id ORDER BY date
                         RANGE BETWEEN interval '1 day' FOLLOWING AND interval '14 days' FOLLOWING)
        ), scored AS (
            SELECT model_version, as_of_date, p_stockout_14d AS p,
                   CASE WHEN n=14 AND as_of_date < :day - 14 THEN actual END AS outcome
            FROM outcomes JOIN serving.risk_scores_stockpoint USING(component_id,warehouse_id,as_of_date)
        )
        SELECT model_version, min(as_of_date) AS first_date, max(as_of_date) AS last_date,
               count(*) AS scores, count(outcome) AS mature, sum(outcome) AS positives,
               count(*) FILTER (WHERE p IS NULL OR p NOT BETWEEN 0 AND 1) AS invalid,
               avg(power(p-outcome,2)) AS brier
        FROM scored GROUP BY model_version ORDER BY first_date
    """), params).mappings()]
    result["mismatches"]["missing_scores"] = len(frame) - sum(r["scores"] for r in result["issued_predictions"])
    result["mismatches"]["invalid_probabilities"] = sum(r["invalid"] for r in result["issued_predictions"])
    return result


if __name__ == "__main__":
    with get_engine().connect().execution_options(isolation_level="REPEATABLE READ") as connection:
        connection.execute(text("SET TRANSACTION READ ONLY"))
        report = audit(connection)
    print(json.dumps(report, default=str, allow_nan=False, indent=2))
    if any(report["mismatches"].values()):
        raise SystemExit(1)

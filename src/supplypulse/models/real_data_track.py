"""Real-Data Track: End-to-end supplier risk scoring on non-synthetic Olist sellers.

Treats Olist marketplace sellers as suppliers and scores them using the SupplyPulse
supplier scorecard (late delivery rate, delay trend, volume, reliability score, risk band).
Provides non-synthetic, empirical validation of the scoring engine.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from supplypulse.ingestion.common import find_file
from supplypulse.risk.scoring import level_of

log = logging.getLogger("supplypulse.real_data_track")
SUMMARY_PATH = Path(__file__).resolve().parents[3] / "docs" / "validation_summary.json"


def packaged_seller_benchmark() -> dict | None:
    """Return the archived aggregate, which contains no individual seller rows."""
    try:
        report = json.loads(SUMMARY_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(report, dict):
        return None
    scorecard = report.get("olist_real_seller_scorecard")
    if not isinstance(scorecard, dict) or scorecard.get("total_sellers_evaluated") is None or not report.get("generated_at"):
        return None
    return {**scorecard, "source": "packaged_summary", "recorded_at": report["generated_at"]}


def seller_rule(late_pct: float, mean_delay: float, slope: float) -> tuple[float, float, float]:
    """Olist reliability, delay trend and combined score on the 0–100 scale."""
    reliability = 100 * np.clip(0.65 * (late_pct / 40.0) + 0.35 * max(0.0, mean_delay / 7.0), 0.0, 1.0)
    trend = 100 * np.clip(0.50 * max(0.0, (mean_delay + 2) / 8.0) + 0.50 * max(0.0, slope / 0.5), 0.0, 1.0)
    return float(reliability), float(trend), float(round(0.55 * reliability + 0.45 * trend, 1))


def score_olist_sellers(min_orders: int = 5, limit: int = 200) -> dict[str, Any]:
    """Score real Olist sellers with the SupplyPulse supplier scorecard."""
    p_ord = find_file("olist", "olist_orders_dataset.csv")
    p_itm = find_file("olist", "olist_order_items_dataset.csv")
    p_sel = find_file("olist", "olist_sellers_dataset.csv")

    orders = pd.read_csv(p_ord)
    items = pd.read_csv(p_itm)
    sellers = pd.read_csv(p_sel)

    # Filter delivered orders
    o = orders[orders["order_status"] == "delivered"].dropna(
        subset=["order_purchase_timestamp", "order_estimated_delivery_date", "order_delivered_customer_date"]
    ).copy()
    for c in ["order_purchase_timestamp", "order_estimated_delivery_date", "order_delivered_customer_date"]:
        o[c] = pd.to_datetime(o[c])

    # Join with items and sellers
    single = items.groupby("order_id").seller_id.transform("nunique").eq(1)
    orders_by_seller = items.loc[single].groupby(["order_id", "seller_id"], as_index=False)[["price", "freight_value"]].sum()
    df = o.merge(orders_by_seller, on="order_id", how="inner", validate="one_to_one")
    df = df.merge(sellers[["seller_id", "seller_state", "seller_city"]], on="seller_id", how="left")

    df["delay_days"] = (df["order_delivered_customer_date"].dt.normalize() - df["order_estimated_delivery_date"].dt.normalize()).dt.days
    df["is_late"] = (df["delay_days"] > 0).astype(float)

    # Sort chronologically per seller
    df = df.sort_values(["seller_id", "order_purchase_timestamp"]).reset_index(drop=True)

    # Aggregate by seller
    seller_stats = []
    for sid, g in df.groupby("seller_id"):
        n = len(g)
        if n < min_orders:
            continue
        late_pct = float(g["is_late"].mean() * 100)
        mean_delay = float(g["delay_days"].mean())
        total_gmv = float(g["price"].sum())
        state = str(g["seller_state"].iloc[0])

        # Delay trend: slope of delay over order sequence
        if n >= 3:
            x = np.arange(n)
            y = g["delay_days"].to_numpy()
            slope = float(np.polyfit(x, y, 1)[0])
        else:
            slope = 0.0

        rel_sub, lt_sub, final_score = seller_rule(late_pct, mean_delay, slope)
        lvl = level_of(final_score)

        seller_stats.append({
            "seller_id": sid,
            "seller_state": state,
            "order_count": n,
            "late_pct": round(late_pct, 1),
            "mean_delay_days": round(mean_delay, 1),
            "delay_trend_slope": round(slope, 3),
            "total_gmv_usd": round(total_gmv, 2),
            "reliability_subscore": round(float(rel_sub), 1),
            "leadtime_subscore": round(float(lt_sub), 1),
            "score": final_score,
            "level": str(lvl),
        })

    res_df = pd.DataFrame(seller_stats)
    if res_df.empty:
        return {"sellers_scored": 0, "distribution": {}}

    res_df = res_df.sort_values("score", ascending=False).reset_index(drop=True)
    level_counts = res_df["level"].value_counts().to_dict()
    total_scored = len(res_df)

    dist = {
        lvl: {
            "count": int(level_counts.get(lvl, 0)),
            "share_pct": round((level_counts.get(lvl, 0) / total_scored) * 100, 1),
            "avg_late_rate": round(float(res_df[res_df["level"] == lvl]["late_pct"].mean()), 1)
            if level_counts.get(lvl, 0) > 0 else 0.0,
        }
        for lvl in ["low", "medium", "high", "critical"]
    }

    return {
        "dataset": "Olist Brazilian E-Commerce Dataset (Real Logistics)",
        "total_sellers_evaluated": total_scored,
        "risk_level_distribution": dist,
        "monotonicity_check": (
            dist["critical"]["avg_late_rate"] > dist["high"]["avg_late_rate"] >
            dist["medium"]["avg_late_rate"] > dist["low"]["avg_late_rate"]
        ),
        "top_high_risk_sellers": res_df.head(min(10, max(0, limit))).to_dict("records"),
        "top_reliable_sellers": res_df.tail(min(10, max(0, limit))).to_dict("records"),
    }


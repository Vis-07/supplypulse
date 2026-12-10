"""Forward evaluation of the public Olist seller rule on single-seller orders."""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, roc_auc_score

from supplypulse.models.real_data_track import seller_rule

HISTORY_START = pd.Timestamp("2017-01-01")
FREEZE = pd.Timestamp("2018-04-01")
PURCHASE_END = pd.Timestamp("2018-07-01")
FOLLOWUP_END = pd.Timestamp("2018-10-01")
MIN_ORDERS = 5
WATCH_SHARE = 0.10
ORDER_FIELDS = ["order_id", "order_purchase_timestamp", "order_estimated_delivery_date", "order_delivered_customer_date"]
ITEM_FIELDS = ["order_id", "seller_id"]


def prepare_orders(orders: pd.DataFrame, items: pd.DataFrame) -> pd.DataFrame:
    # Delivery timestamps are order-level outcomes. Multiple items from the
    # same seller count once. There is no seller-specific outcome on a shared order.
    owners = items[ITEM_FIELDS].drop_duplicates()
    single = owners.loc[~owners.order_id.duplicated(keep=False)].dropna(subset=["seller_id"])
    frame = orders[ORDER_FIELDS].merge(single, on="order_id", how="left", validate="one_to_one")
    frame = frame.rename(columns=dict(order_purchase_timestamp="purchase", order_estimated_delivery_date="promise",
                                      order_delivered_customer_date="arrival"))
    for col in ("purchase", "promise", "arrival"):
        frame[col] = pd.to_datetime(frame[col], format="mixed", errors="raise")
    frame["delay_days"] = (frame.arrival.dt.normalize() - frame.promise.dt.normalize()).dt.days
    return frame


def freeze_sellers(frame: pd.DataFrame) -> pd.DataFrame:
    history = frame.loc[frame.purchase.between(HISTORY_START, FREEZE, inclusive="left") & frame.seller_id.notna()
                        & frame.promise.notna() & frame.arrival.lt(FREEZE) & frame.arrival.ge(frame.purchase)]
    history = history.sort_values(["seller_id", "purchase", "order_id"])
    rows = []
    for seller, group in history.groupby("seller_id"):
        if len(group) < MIN_ORDERS:
            continue
        delay = group.delay_days.to_numpy()
        rate = float(np.mean(delay > 0))
        slope = float(np.polyfit(np.arange(len(delay)), delay, 1)[0])
        _, _, score = seller_rule(100 * rate, float(delay.mean()), slope)
        rows.append((seller, len(group), rate, score))
    scores = pd.DataFrame(rows, columns=["seller_id", "history_orders", "historical_rate", "seller_rule"])
    for method in ("historical_rate", "seller_rule"):
        ranking = scores.sort_values([method, "seller_id"], ascending=[False, True])
        selected = ranking.head(math.ceil(len(ranking) * WATCH_SHARE))
        scores[method + "_flag"] = scores.seller_id.isin(selected.seller_id)
    return scores


def evaluate(orders: pd.DataFrame, items: pd.DataFrame) -> dict:
    frame = prepare_orders(orders, items)
    scores = freeze_sellers(frame)
    future = frame.loc[frame.purchase.between(FREEZE, PURCHASE_END, inclusive="left")]
    single = future.dropna(subset=["seller_id"])
    eligible = single.merge(scores, on="seller_id", validate="many_to_one")
    known = eligible.loc[eligible.promise.notna() & eligible.arrival.lt(FOLLOWUP_END) & eligible.arrival.ge(eligible.purchase)]
    late = known.delay_days.gt(0)
    methods = {}
    for name in ("historical_rate", "seller_rule"):
        flagged = known[name + "_flag"]
        hits = int((flagged & late).sum())
        checked = int(flagged.sum())
        methods[name] = dict(
            flagged_sellers_at_freeze=int(scores[name + "_flag"].sum()),
            flagged_sellers_with_evaluated_orders=int(known.loc[flagged, "seller_id"].nunique()),
            flagged_sellers_with_a_late_order=int(known.loc[flagged & late, "seller_id"].nunique()),
            flagged_orders=checked, late_flagged_orders=hits, missed_late_orders=int(late.sum()) - hits,
            precision=hits / checked if checked else None, recall=hits / int(late.sum()) if late.any() else None,
            roc_auc=float(roc_auc_score(late, known[name])) if late.nunique() == 2 else None,
            average_precision=float(average_precision_score(late, known[name])) if late.any() else None,
        )
    return {
        "dataset": "Olist Brazilian E-Commerce Public Dataset", "rule_version": "olist-reliability-trend-v1",
        "history_start": str(HISTORY_START.date()), "frozen_at": str(FREEZE.date()),
        "future_purchases_end_exclusive": str(PURCHASE_END.date()), "followup_end_exclusive": str(FOLLOWUP_END.date()),
        "minimum_historical_deliveries": MIN_ORDERS, "watch_share_of_eligible_sellers": WATCH_SHARE,
        "scored_sellers": len(scores), "historical_deliveries_of_scored_sellers": int(scores.history_orders.sum()),
        "all_future_orders": len(future), "multi_or_unassigned_future_orders": len(future) - len(single),
        "future_orders_without_eligible_seller": len(single) - len(eligible), "future_orders_of_scored_sellers": len(eligible),
        "unobserved_or_invalid_future_deliveries": len(eligible) - len(known), "evaluated_future_deliveries": len(known),
        "sellers_with_evaluated_orders": int(known.seller_id.nunique()), "late_deliveries": int(late.sum()),
        "observed_late_rate": float(late.mean()) if len(known) else None, "methods": methods,
    }

"""Alert engine for components (and suppliers).

An alert is raised when ALL of these hold:
  * the risk score is at or above ALERT_RAISE_SCORE                    (threshold)
  * that has been true for ALERT_PERSISTENCE_DAYS days in a row         (persistence)
  * at least ALERT_MIN_SIGNALS independent signals agree                (multi-signal confirmation)
  * the entity has not just had an alert closed (ALERT_COOLDOWN_DAYS)   (cooldown)
An open alert closes only after the score stays below ALERT_CLEAR_SCORE for 2 days  (hysteresis).
All numbers come from config / environment, nothing is hard-coded here.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np
import pandas as pd

from supplypulse.config import CRIT_WEIGHT, SIGNAL_THRESHOLDS, get_settings
from supplypulse.db import get_engine

log = logging.getLogger("supplypulse.alerts")


@dataclass(frozen=True)
class AlertParams:
    raise_score: float
    clear_score: float
    persistence_days: int
    cooldown_days: int
    min_signals: int
    clear_days: int = 2
    lookback_days: int = 7      # the 'previous level' is the level this many days before the alert

    @staticmethod
    def from_settings() -> AlertParams:
        import json
        from pathlib import Path
        s = get_settings()
        # If threshold tuning has been executed, promote tuned thresholds
        tuned_file = Path("data/models/tuned_alert_thresholds.json")
        if tuned_file.exists():
            try:
                t = json.loads(tuned_file.read_text(encoding="utf-8"))
                return AlertParams(
                    t.get("alert_raise_score", s.alert_raise_score),
                    t.get("alert_clear_score", s.alert_clear_score),
                    t.get("alert_persistence_days", s.alert_persistence_days),
                    t.get("alert_cooldown_days", s.alert_cooldown_days),
                    t.get("alert_min_signals", s.alert_min_signals),
                )
            except Exception:
                pass
        return AlertParams(s.alert_raise_score, s.alert_clear_score, s.alert_persistence_days,
                           s.alert_cooldown_days, s.alert_min_signals)


# --------------------------------------------------------------------------- #
# Data
# --------------------------------------------------------------------------- #
COMP_COLS = ["component_id", "warehouse_id", "as_of_date", "score", "level", "p_stockout_14d", "rule_score",
             "anomaly_score", "primary_supplier_id", "model_version", "scoring_run_id"]
FEAT_COLS = ["component_id", "warehouse_id", "as_of_date", "inv_vs_safety", "cover_vs_lt", "cover_days",
             "cover_after_inbound", "lead_time_planned", "max_overdue", "open_n", "sm_lt_pct_change",
             "sm_late_pct_30d", "sm_delay_max_14d", "sm_delay_mean_14d", "sm_wx_severe_7d", "wh_wx_severe_7d",
             "sm_event_sev_14d", "sm_route_choke_min_pct", "criticality", "avg_daily_usage", "on_hand",
             "safety_stock", "single_source", "n_sources", "y_stockout_14d", "days_to_stockout"]


def stockpoint_series(eng=None) -> pd.DataFrame:
    """Observed scores and features at the same component, warehouse and date."""
    eng = eng or get_engine()
    r = pd.read_sql(f"SELECT {', '.join(COMP_COLS)} FROM serving.risk_scores_stockpoint", eng,
                    parse_dates=["as_of_date"])
    f = pd.read_sql(f"SELECT {', '.join(FEAT_COLS)} FROM features.stockpoint_daily", eng,
                    parse_dates=["as_of_date"])
    keys = ["component_id", "warehouse_id", "as_of_date"]
    return r.merge(f, on=keys, validate="one_to_one").sort_values(keys).reset_index(drop=True)


def component_series(eng=None) -> pd.DataFrame:
    """Highest-scoring warehouse per component and day for portfolio summaries."""
    d = stockpoint_series(eng)
    idx = d.groupby(["component_id", "as_of_date"]).score.idxmax()
    return d.loc[idx.to_numpy()].sort_values(["component_id", "as_of_date"]).reset_index(drop=True)


def add_signals(d: pd.DataFrame) -> pd.DataFrame:
    T = SIGNAL_THRESHOLDS
    d = d.copy()
    t = T["leadtime"]
    d["sig_leadtime"] = ((d.sm_lt_pct_change >= t["lt_pct_change"]) | (d.sm_late_pct_30d >= t["late_pct"])
                         | (d.sm_delay_max_14d >= t["delay_max"]))
    t = T["inventory"]
    d["sig_inventory"] = (d.inv_vs_safety < t["inv_vs_safety"]) | (d.cover_vs_lt < t["cover_vs_lt"])
    d["sig_overdue"] = d.max_overdue >= T["overdue"]["days"]
    t = T["external"]
    d["sig_external"] = ((d.sm_wx_severe_7d >= t["wx_severe"]) | (d.wh_wx_severe_7d >= t["wx_severe"])
                         | (d.sm_event_sev_14d >= t["event_sev"]) | (d.sm_route_choke_min_pct <= t["choke_pct"]))
    d["sig_ml"] = d.p_stockout_14d >= T["ml"]["p"]
    d["sig_anomaly"] = d.anomaly_score >= T["anomaly"]["score"]
    sig = [c for c in d.columns if c.startswith("sig_")]
    d["n_signals"] = d[sig].sum(axis=1)
    d["signals"] = d[sig].apply(lambda r: ",".join(c[4:] for c in sig if r[c]), axis=1)
    return d


# --------------------------------------------------------------------------- #
# State machine
# --------------------------------------------------------------------------- #
def detect_alerts(d: pd.DataFrame, p: AlertParams, entity: str = "component_id") -> pd.DataFrame:
    """Replay each location independently. A gap breaks pending raise and clear streaks.

    An already open episode stays open across missing observations. It clears only
    on observed evidence, or through the existing planner resolution workflow.
    """
    out = []
    keys = [entity, "warehouse_id"] if entity == "component_id" and "warehouse_id" in d else [entity]
    for _ent, g in d.sort_values([*keys, "as_of_date"]).groupby(keys, sort=False):
        dates = g.as_of_date.to_numpy()
        day_numbers = dates.astype("datetime64[D]").astype("int64")
        distances = np.diff(day_numbers, prepend=day_numbers[0] - 1)
        if (distances < 1).any():
            raise ValueError("Expected one daily alert observation per entity and location")
        score = g.score.to_numpy(float)
        nsig = g.n_signals.to_numpy(int)
        level = g.level.to_numpy()
        state, above, below, last_closed, open_row = "idle", 0, 0, None, None
        segment_start = 0
        for i in range(len(g)):
            if distances[i] > 1:
                above = below = 0
                segment_start = i
            if state == "idle":
                above = above + 1 if (score[i] >= p.raise_score and nsig[i] >= p.min_signals) else 0
                cooling = last_closed is not None and (dates[i] - last_closed) / np.timedelta64(1, "D") < p.cooldown_days
                if above >= p.persistence_days and not cooling:
                    j = max(segment_start, i - p.lookback_days)
                    first = i - above + 1
                    open_row = dict(g.iloc[i].to_dict(), prev_level=level[j], prev_score=score[j],
                                    previous_date=dates[j], streak_observed_from=dates[first],
                                    gap_days_before_streak=int(distances[first] - 1),
                                    new_level=level[i], created=dates[i], resolved=pd.NaT)
                    out.append(open_row)
                    state, below = "open", 0
            else:
                below = below + 1 if score[i] < p.clear_score else 0
                if below >= p.clear_days:
                    open_row["resolved"] = dates[i]
                    state, last_closed, above = "idle", dates[i], 0
    cols = [*d.columns, "prev_level", "prev_score", "previous_date", "streak_observed_from",
            "gap_days_before_streak", "new_level", "created", "resolved"]
    a = pd.DataFrame(out, columns=cols) if out else pd.DataFrame(columns=cols)
    if len(a):
        a["priority"] = a.score * a.criticality.map(CRIT_WEIGHT).fillna(0.7)
    return a


def coalesce_alert_episodes(
    alerts: pd.DataFrame,
    entity: str = "supplier_id",
    merge_gap_days: int = 14,
    issuance_snapshot: bool = False,
) -> pd.DataFrame:
    """Merge consecutive/re-opened alerts for an entity within `merge_gap_days` into single episodes."""
    if alerts is None or alerts.empty or entity not in alerts.columns:
        return alerts
    sev_rank = {"low": 0, "medium": 1, "high": 2, "critical": 3}
    df_sorted = alerts.sort_values([entity, "created"]).reset_index(drop=True)
    merged: list[dict] = []

    for _ent, g in df_sorted.groupby(entity, sort=False):
        cur: dict | None = None
        for row_dict in g.to_dict("records"):
            row_start = pd.Timestamp(row_dict["created"])
            if cur is None:
                cur = dict(row_dict)
                cur["coalesced_count"] = 1
                continue
            prev_end = cur.get("resolved")
            anchor = pd.Timestamp(prev_end) if pd.notna(prev_end) else pd.Timestamp(cur["created"]) + pd.Timedelta(days=7)
            gap = (row_start - anchor).days
            if gap <= merge_gap_days:
                cur["coalesced_count"] = int(cur.get("coalesced_count", 1)) + 1
                # Episode stays open if newest alert hasn't resolved, else extends to latest resolved date
                new_res = row_dict.get("resolved")
                if pd.isna(new_res):
                    cur["resolved"] = pd.NaT
                elif pd.notna(cur.get("resolved")):
                    cur["resolved"] = max(pd.Timestamp(cur["resolved"]), pd.Timestamp(new_res))
                else:
                    cur["resolved"] = pd.Timestamp(new_res)

                if issuance_snapshot:
                    # Newer observations can extend the episode's duration, not the evidence at issuance.
                    continue
                cur["score"] = max(float(cur.get("score") or 0.0), float(row_dict.get("score") or 0.0))
                if "priority" in cur and "priority" in row_dict and cur["priority"] is not None and row_dict["priority"] is not None:
                    cur["priority"] = max(float(cur["priority"]), float(row_dict["priority"]))
                if sev_rank.get(str(row_dict.get("new_level", "")), 0) > sev_rank.get(str(cur.get("new_level", "")), 0):
                    cur["new_level"] = row_dict["new_level"]
                prev_sigs = {s.strip() for s in str(cur.get("signals") or "").split(",") if s.strip()}
                new_sigs = {s.strip() for s in str(row_dict.get("signals") or "").split(",") if s.strip()}
                cur["signals"] = ",".join(sorted(prev_sigs | new_sigs))
            else:
                merged.append(cur)
                cur = dict(row_dict)
                cur["coalesced_count"] = 1
        if cur is not None:
            merged.append(cur)

    return pd.DataFrame(merged, columns=list(df_sorted.columns) + (["coalesced_count"] if "coalesced_count" not in df_sorted.columns else []))


# --------------------------------------------------------------------------- #
# Evaluation against what really happened
# --------------------------------------------------------------------------- #
def stockout_episodes(eng=None) -> pd.DataFrame:
    """Group zero-stock observations into episodes separately at each warehouse."""
    eng = eng or get_engine()
    inv = pd.read_sql("SELECT date, component_id, warehouse_id FROM dwh.fact_inventory_daily WHERE on_hand=0",
                      eng, parse_dates=["date"])
    rows = []
    for (cid, wid), g in inv.groupby(["component_id", "warehouse_id"]):
        days = g.date.sort_values().to_list()
        start = prev = days[0]
        for d in days[1:]:
            if (d - prev).days >= 7:
                rows.append((cid, wid, start, prev))
                start = d
            prev = d
        rows.append((cid, wid, start, prev))
    return pd.DataFrame(rows, columns=["component_id", "warehouse_id", "start", "end"])


def evaluate(alerts: pd.DataFrame, episodes: pd.DataFrame, start, end, n_components: int,
             horizon: int = 21) -> dict:
    """Alert quality in [start, end]:
    useful alert = a stockout of that component begins within `horizon` days AFTER the alert;
    late alert = the component is already out of stock when the alert is raised;
    false alert = neither."""
    a = alerts[(alerts.created >= start) & (alerts.created <= end)].copy() if len(alerts) else alerts
    ep = episodes[episodes.start.between(start, end)]
    keys = ["component_id"]
    if "warehouse_id" in episodes:
        if len(alerts) and "warehouse_id" not in alerts:
            raise ValueError("Stockpoint evaluation requires the warehouse for each alert")
        keys.append("warehouse_id")
    elif len(alerts) and "warehouse_id" in alerts:
        raise ValueError("Stockpoint evaluation requires the warehouse for each stockout")
    all_by_comp = {key: group for key, group in episodes.groupby(keys)}
    useful, late = [], []
    for r in a.itertuples():
        eps = all_by_comp.get(tuple(getattr(r, key) for key in keys))
        nxt = None
        if eps is not None:
            ahead = eps[(eps.start > r.created) & (eps.start <= r.created + pd.Timedelta(days=horizon))]
            nxt = ahead.start.min() if len(ahead) else None
        already = False
        if eps is not None:
            already = bool(((eps.start <= r.created) & (eps.end >= r.created)).any())
        useful.append(nxt is not None)
        late.append((nxt is None) and already)
    n = len(a)
    n_use, n_late = int(sum(useful)), int(sum(late))
    n_false = n - n_use - n_late
    # Recall uses onsets in the reporting window and permits earlier, in-horizon warnings.
    warnings_by_key = {key: g.created for key, g in alerts.groupby(keys)} if len(alerts) else {}
    detected, leads_ep = 0, []
    for e in ep.itertuples():
        dates = warnings_by_key.get(tuple(getattr(e, key) for key in keys))
        if dates is None:
            continue
        first = dates[(dates < e.start) & (dates >= e.start - pd.Timedelta(days=horizon))].min()
        if pd.notna(first):
            detected += 1
            leads_ep.append((e.start - first).days)
    weeks = max((end - start).days / 7.0, 1.0)
    return dict(
        alerts=n, useful=n_use, late=n_late, false=n_false,
        precision=round(n_use / n, 3) if n else None,
        precision_ex_late=round(n_use / (n - n_late), 3) if n - n_late else None,
        episodes=int(len(ep)), episodes_detected_early=detected,
        recall=round(detected / len(ep), 3) if len(ep) else None,
        median_lead_days=float(np.median(leads_ep)) if leads_ep else None,
        mean_lead_days=round(float(np.mean(leads_ep)), 1) if leads_ep else None,
        false_alerts_per_week=round(n_false / weeks, 2),
        false_alerts_per_week_per_100_components=round(100 * n_false / weeks / max(n_components, 1), 2))


def recommend_action(row: pd.Series, backup: str | None) -> str:
    qty = int(np.ceil(float(row.get("avg_daily_usage", 0) or 0) * 14))
    sigs = set(str(row.get("signals", "")).split(","))
    if "overdue" in sigs:
        return (f"Expedite the overdue purchase order(s) from {row.get('primary_supplier_id')} "
                f"(overdue up to {int(row.get('max_overdue', 0))} days) and consider air freight for the shortfall.")
    if "leadtime" in sigs and "inventory" in sigs:
        b = f" Qualify backup supplier {backup} and" if backup else ""
        return f"Supplier lead times are rising while stock is low.{b} place a bridging order of about {qty} units (14 days of demand)."
    if "external" in sigs:
        return "External disruption detected on the supply route: pull forward open orders, check alternative routes or ports."
    if "inventory" in sigs:
        return f"Stock is below plan: raise safety stock and release a replenishment order of about {qty} units."
    return "Monitor closely: review open orders with the supplier and confirm delivery dates."


# --------------------------------------------------------------------------- #
def run_component_alerts(params: AlertParams | None = None, eng=None):
    eng = eng or get_engine()
    p = params or AlertParams.from_settings()
    d = add_signals(stockpoint_series(eng))
    alerts = detect_alerts(d, p)
    return d, alerts, p

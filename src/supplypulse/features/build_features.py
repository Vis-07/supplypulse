"""Feature pipeline.   python -m supplypulse.features.build_features

Reads the warehouse (dwh.*) and writes
    features.supplier_daily     one row per supplier and day
    features.stockpoint_daily   one row per component x warehouse and day (+ labels)

Rules that keep the features honest:
  * a shipment only counts on the day it ARRIVES (we cannot know its delay earlier);
  * external data (weather, ports, events, indicators) is used only from its available_date;
  * stale external data is carried forward for a limited time and its age is a feature.
"""
from __future__ import annotations

import logging
import time

import numpy as np
import pandas as pd
from scipy.stats import norm
from sqlalchemy import text

from supplypulse.data_gen.erp_generator import COUNTRIES
from supplypulse.db import get_connection, get_engine
from supplypulse.ingestion.common import copy_df
from supplypulse.risk.receipts import estimated_eta_days, receipt_plan_history

log = logging.getLogger("supplypulse.features")

LATE_TOL_DAYS = 1.0       # arrivals up to 1 day after the promise still count as on time
SEVERE_DELAY_DAYS = 10.0   # a "severe" delay, used by the supplier label
HORIZON = 14              # days ahead for the labels
FFILL_LIMIT = 30          # carry stale external values forward at most this many days
EVENT_WEIGHT = {"weather": 1.0, "strike": 1.0, "port_closure": 1.0, "supplier_issue": 1.0,
                "economic": 0.5, "geopolitical": 0.4, "pandemic": 0.3, "cyber": 0.3}


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #
def delivery_observations(eng, supplier_id=None):
    return pd.read_sql(text("""
        WITH reports AS (
          -- Use the first reported receipt, including its then-known promise and lot size.
          -- A later ETA revision must not rewrite an earlier observation.
          SELECT DISTINCT ON (shipment_id) shipment_id, promised_arrival, actual_arrival, qty_shipped, qty_received,
                 greatest(actual_arrival, (source_updated_at AT TIME ZONE 'UTC')::date) AS observed_date
          FROM dwh.shipment_plan_revision WHERE actual_arrival IS NOT NULL
          ORDER BY shipment_id, source_updated_at
        )
        SELECT o.order_id, o.supplier_id, o.component_id, o.warehouse_id, o.po_date,
               CASE WHEN s.source_updated_at IS NULL THEN s.promised_arrival ELSE r.promised_arrival END AS promised_date,
               CASE WHEN s.source_updated_at IS NULL THEN s.actual_arrival ELSE r.observed_date END AS actual_arrival,
               CASE WHEN s.source_updated_at IS NULL THEN coalesce(s.delay_days, s.actual_arrival-s.promised_arrival)
                    ELSE r.actual_arrival-r.promised_arrival END AS delay_days,
               CASE WHEN s.source_updated_at IS NULL THEN coalesce(s.qty_shipped,
                  CASE WHEN s.source='synthetic_erp' AND o.source='synthetic_erp' AND NOT EXISTS (
                    SELECT 1 FROM dwh.fact_shipments x WHERE x.order_id=o.order_id AND x.shipment_id<>s.shipment_id)
                       THEN o.qty_ordered END) ELSE r.qty_shipped END AS qty_ordered,
               CASE WHEN s.source_updated_at IS NULL THEN coalesce(s.qty_received,
                  CASE WHEN s.source='synthetic_erp' AND o.source='synthetic_erp' AND NOT EXISTS (
                    SELECT 1 FROM dwh.fact_shipments x WHERE x.order_id=o.order_id AND x.shipment_id<>s.shipment_id)
                       THEN o.qty_received END) ELSE r.qty_received END AS qty_received,
               s.mode, s.route_chokepoints::text AS route_chokepoints,s.origin_port
          FROM dwh.fact_orders o JOIN dwh.fact_shipments s USING (order_id)
          LEFT JOIN reports r USING (shipment_id)
          WHERE (cast(:sid as text) IS NULL OR o.supplier_id=:sid)"""), eng, params={"sid": supplier_id}, parse_dates=["po_date", "promised_date", "actual_arrival"])


def load_inputs(eng) -> dict[str, pd.DataFrame]:
    def q(sql, **kw):
        return pd.read_sql(text(sql), eng, **kw)
    d = {}
    d["ship"] = delivery_observations(eng)
    d["order_terms"] = q("""
        SELECT o.component_id,o.warehouse_id,o.po_date,r.promised_date,
               greatest(o.po_date,(r.source_updated_at AT TIME ZONE 'UTC')::date) AS known_date
        FROM dwh.fact_orders o JOIN (
          SELECT order_id,promised_date,source_updated_at FROM dwh.order_plan_revision
          UNION ALL SELECT order_id,promised_date,source_updated_at FROM dwh.legacy_order_plan
        ) r USING (order_id)""", parse_dates=["po_date","promised_date","known_date"])
    d["inv"] = q("SELECT date, warehouse_id, component_id, on_hand, on_order, safety_stock, "
                 "reorder_point, avg_daily_usage FROM dwh.fact_inventory_daily", parse_dates=["date"])
    d["dem"] = q("SELECT date, warehouse_id, component_id, demand_qty FROM dwh.fact_demand_daily",
                 parse_dates=["date"])
    d["sup"] = q("SELECT supplier_id, country_iso3, region, tier, financial_health_score, backup_supplier_id "
                 "FROM dwh.dim_supplier")
    d["comp"] = q("SELECT component_id, criticality, unit_cost FROM dwh.dim_component")
    d["sc"] = q("SELECT supplier_id, component_id, share_pct, contract_lead_time_days FROM dwh.supplier_components")
    d["wx"] = q("SELECT location_id, available_date, precip_mm, wind_kmh, severe_weather_flag "
                "FROM dwh.fact_weather_daily", parse_dates=["available_date"])
    d["link"] = q("SELECT entity_type, entity_id, weather_location_id FROM dwh.dim_location_link")
    d["port"] = q("SELECT a.port_or_chokepoint_id AS pid, a.available_date, a.pct_vs_baseline "
                  "FROM dwh.fact_port_activity a WHERE a.pct_vs_baseline IS NOT NULL",
                  parse_dates=["available_date"])
    d["pdim"] = q("SELECT port_or_chokepoint_id AS pid, name, kind, synthetic_port_name "
                  "FROM dwh.dim_port_chokepoint")
    d["events"] = q("SELECT region, event_type, nlp_category, severity_score, available_date FROM dwh.fact_events",
                    parse_dates=["available_date"])
    d["ind"] = q("SELECT country_iso3, indicator_code, available_date, value FROM dwh.fact_indicators "
                 "WHERE indicator_code IN ('LP.LPI.OVRL.XQ','GSCPI')", parse_dates=["available_date"])
    return d


def _melt(wide: pd.DataFrame, id_name: str, value_name: str) -> pd.DataFrame:
    w = wide.copy()
    w.index.name = "date"
    w.columns.name = id_name
    return w.reset_index().melt(id_vars="date", value_name=value_name)


def _ffill_limit(w: pd.DataFrame, limit: int = FFILL_LIMIT, fill: float = 0.0) -> pd.DataFrame:
    return w.ffill(limit=limit).fillna(fill)


def _days_since_last_available(dates_avail: pd.Series, D: pd.DatetimeIndex) -> np.ndarray:
    """Compute true point-in-time staleness on each day D using strictly available_date <= D."""
    valid = pd.DatetimeIndex(sorted(pd.to_datetime(dates_avail).dropna().unique()))
    if len(valid) == 0:
        return np.full(len(D), 999.0)
    idx = np.searchsorted(valid.to_numpy(), D.to_numpy(), side="right") - 1
    out = np.full(len(D), 999.0)
    ok = idx >= 0
    out[ok] = (D[ok] - valid[idx[ok]]).days.astype(float)
    return np.clip(out, 0, None)


# --------------------------------------------------------------------------- #
# Supplier-day features
# --------------------------------------------------------------------------- #
def delivery_metrics(ship, sids, D, open_o):
    arr = ship[ship.actual_arrival.notna()].copy()
    plt = (arr.promised_date - arr.po_date).dt.days.clip(lower=1)
    arr["ratio"] = (arr.actual_arrival - arr.po_date).dt.days / plt
    arr["late"] = (arr.delay_days > LATE_TOL_DAYS).astype(float)
    arr["fill"] = (arr.qty_received / arr.qty_ordered).astype(float)
    arr["ok"] = ((arr.late == 0) & (arr.fill >= 0.98)).astype(float)
    arr["sev"] = (arr.delay_days >= SEVERE_DELAY_DAYS).astype(float)
    arr["n"] = 1.0
    arr["ratio2"] = arr.ratio ** 2
    arr["qo"] = arr.qty_ordered.astype(float)
    arr["qr"] = arr.qty_received.astype(float)

    def wide(col, how="sum"):
        g = arr.groupby(["actual_arrival", "supplier_id"])[col].agg(how).unstack("supplier_id")
        return g.reindex(index=D, columns=sids).fillna(0.0)

    W = {c: wide(c) for c in ["n", "delay_days", "late", "ratio", "ratio2", "ok", "qo", "qr"]}
    def roll(c, w):
        return W[c].rolling(w, min_periods=1).sum()
    def safe(a, b):
        return (a / b.where(b > 0)).astype(float)

    f = {}
    n30 = roll("n", 30)
    f["n_arrivals_30d"] = n30
    for w in (14, 30, 90):
        f[f"delay_mean_{w}d"] = safe(roll("delay_days", w), roll("n", w))
    f["late_pct_30d"] = safe(roll("late", 30), n30) * 100
    f["otif_30d"] = safe(roll("ok", 30), n30) * 100
    f["fill_rate_30d"] = safe(roll("qr", 30), roll("qo", 30)) * 100
    r30 = safe(roll("ratio", 30), n30)
    base_n = roll("n", 120) - n30
    base_r = safe(roll("ratio", 120) - roll("ratio", 30), base_n)
    f["lt_ratio_30d"] = r30
    f["lt_pct_change"] = ((r30 / base_r.where(base_n >= 3)) - 1) * 100
    n14, n28 = roll("n", 14), roll("n", 28)
    prior = safe(roll("delay_days", 28) - roll("delay_days", 14), n28 - n14)
    f["lt_slope_30d"] = (f["delay_mean_14d"] - prior) / 14.0
    mean_r = r30
    var_r = safe(roll("ratio2", 30), n30) - mean_r ** 2
    f["lt_cv_30d"] = np.sqrt(var_r.clip(lower=0)) / mean_r

    # consecutive late arrivals as of each day
    a = arr.sort_values(["supplier_id", "actual_arrival", "order_id"])
    runs = []
    for sid, g in a.groupby("supplier_id"):
        c, out = 0, []
        for v in g.late.to_numpy():
            c = c + 1 if v else 0
            out.append(c)
        runs.append(pd.DataFrame({"supplier_id": sid, "date": g.actual_arrival.to_numpy(), "run": out}))
    if runs:
        run = pd.concat(runs).groupby(["date", "supplier_id"]).run.last().unstack("supplier_id")
        f["consecutive_late"] = run.reindex(index=D, columns=sids).ffill(limit=60).fillna(0)
    else:
        f["consecutive_late"] = pd.DataFrame(0.0, index=D, columns=sids)

    # severe-late arrivals are not known until they arrive; open orders that are overdue ARE known
    if open_o.empty:
        for c in ["open_n", "open_overdue_max", "open_overdue_n"]:
            f[c] = pd.DataFrame(0.0, index=D, columns=sids)
    else:
        distinct_orders = open_o.groupby(["date", "supplier_id", "order_id"], as_index=False).overdue.max()
        oo = distinct_orders.groupby(["date", "supplier_id"]).agg(
            open_n=("order_id", "size"), open_overdue_max=("overdue", "max"),
            open_overdue_n=("overdue", lambda s: int((s > 0).sum())))
        for c in ["open_n", "open_overdue_max", "open_overdue_n"]:
            f[c] = oo[c].unstack("supplier_id").reindex(index=D, columns=sids).fillna(0)

    # carry forward quiet periods briefly, then fall back to neutral defaults
    neutral = {"delay_mean_14d": 0, "delay_mean_30d": 0, "delay_mean_90d": 0, "late_pct_30d": 10,
               "otif_30d": 85, "fill_rate_30d": 97, "lt_ratio_30d": 1, "lt_pct_change": 0,
               "lt_slope_30d": 0, "lt_cv_30d": 0.1}
    for k, v in neutral.items():
        f[k] = _ffill_limit(f[k].replace([np.inf, -np.inf], np.nan), 45, v)

    # ---- label: the supplier performs badly over the next HORIZON days ---------
    # bad = at least 2 arrivals and >= 40% of them arrive >= SEVERE_DELAY_DAYS late (unknown if < 2 arrivals)
    def fwd(w):
        return w[::-1].rolling(HORIZON, min_periods=1).sum()[::-1].shift(-1)
    f_sev, f_n = fwd(wide("sev", "sum")), fwd(W["n"])
    y = (f_sev / f_n.where(f_n >= 2) >= 0.4).astype(float).where(f_n >= 2)
    y.iloc[-HORIZON:] = np.nan
    f["y_sup_delay_14d"] = y

    return f


def build_supplier_features(d: dict, D: pd.DatetimeIndex, open_o: pd.DataFrame) -> pd.DataFrame:
    ship, sup = d["ship"], d["sup"]
    sids = sup.supplier_id.tolist()
    f = delivery_metrics(ship, sids, D, open_o)
    # ---- external context (only available_date <= as-of date) -------------
    wx = d["wx"]
    sev = wx.pivot_table(index="available_date", columns="location_id", values="severe_weather_flag",
                         aggfunc="max").reindex(D).fillna(0).astype(float)
    wind = wx.pivot_table(index="available_date", columns="location_id", values="wind_kmh",
                          aggfunc="max").reindex(D).fillna(0)
    prec = wx.pivot_table(index="available_date", columns="location_id", values="precip_mm",
                          aggfunc="sum").reindex(D).fillna(0)
    wx_sev7, wx_wind7, wx_prec7 = sev.rolling(7, min_periods=1).sum(), wind.rolling(7, min_periods=1).max(), \
        prec.rolling(7, min_periods=1).sum()
    link = d["link"]
    s_link = link[link.entity_type == "supplier"].set_index("entity_id").weather_location_id
    for name, src in (("wx_severe_7d", wx_sev7), ("wx_wind_max_7d", wx_wind7), ("wx_precip_7d", wx_prec7)):
        f[name] = pd.DataFrame(
            {s: (src[s_link[s]] if (s in s_link.index and s_link[s] in src.columns) else 0.0) for s in sids},
            index=D,
        )
    wx_stale_arr = _days_since_last_available(wx["available_date"], D)
    f["wx_stale_days"] = pd.DataFrame({s: wx_stale_arr for s in sids}, index=D)

    # ports and chokepoints: percent deviation from baseline (negative = fewer calls = congestion/disruption)
    port = d["port"].pivot_table(index="available_date", columns="pid", values="pct_vs_baseline",
                                 aggfunc="last")
    port = _ffill_limit(port.reindex(D), FFILL_LIMIT, 0.0)
    pdim = d["pdim"]
    name2id = dict(zip(pdim.name, pdim.pid))
    synth2id = {r.synthetic_port_name: r.pid for r in pdim.itertuples() if r.synthetic_port_name}
    origin_pid = {
        s: (synth2id.get(COUNTRIES[c][4]) if c in COUNTRIES else None)
        for s, c in zip(sup.supplier_id, sup.country_iso3)
    }
    f["origin_port_pct"] = pd.DataFrame(
        {s: (port[origin_pid[s]] if origin_pid[s] in port else 0.0) for s in sids}, index=D)

    # Point-in-time chokepoints: a supplier's active sea chokepoints include only routes from POs placed by each date D
    choke_first_seen: dict[str, dict[str, pd.Timestamp]] = {s: {} for s in sids}
    for r in ship[ship["mode"] == "sea"][["supplier_id", "po_date", "route_chokepoints"]].itertuples():
        for nm in str(r.route_chokepoints).strip("{}").replace('"', "").split(","):
            if nm in name2id and r.supplier_id in choke_first_seen:
                pid = name2id[nm]
                cur = choke_first_seen[r.supplier_id].get(pid)
                if cur is None or (pd.notna(r.po_date) and r.po_date < cur):
                    choke_first_seen[r.supplier_id][pid] = r.po_date

    choke_cols = {}
    for s in sids:
        cmap = choke_first_seen[s]
        valid_pids = [pid for pid in cmap if pid in port.columns]
        if not valid_pids:
            choke_cols[s] = 0.0
        else:
            masked = pd.DataFrame({
                pid: port[pid].where(D >= cmap[pid]) for pid in valid_pids
            }, index=D)
            choke_cols[s] = masked.min(axis=1).fillna(0.0)
    f["route_choke_min_pct"] = pd.DataFrame(choke_cols, index=D)
    port_stale_arr = _days_since_last_available(d["port"]["available_date"], D)
    f["port_stale_days"] = pd.DataFrame({s: port_stale_arr for s in sids}, index=D)

    # events by region key (country iso3, region name or Global)
    ev = d["events"].copy()
    # the NLP category decides how much a headline matters for physical supply (weather/strike > cyber)
    ev["w"] = ev.nlp_category.map(EVENT_WEIGHT).fillna(ev.event_type.map(EVENT_WEIGHT)).fillna(1.0)
    ev["severity_score"] = ev.severity_score * ev.w
    evs = ev.pivot_table(index="available_date", columns="region", values="severity_score",
                         aggfunc="sum").reindex(D).fillna(0)
    evn = ev.pivot_table(index="available_date", columns="region", values="severity_score",
                         aggfunc="count").reindex(D).fillna(0)
    evs14, evn14 = evs.rolling(14, min_periods=1).sum(), evn.rolling(14, min_periods=1).sum()
    keys = {r.supplier_id: [r.country_iso3, r.region, "Global"] for r in sup.itertuples()}
    z = pd.Series(0.0, index=D)
    f["event_sev_14d"] = pd.DataFrame(
        {s: sum(evs14[k] if k in evs14 else z for k in keys[s]) for s in sids}, index=D)
    f["event_cnt_14d"] = pd.DataFrame(
        {s: sum(evn14[k] if k in evn14 else z for k in keys[s]) for s in sids}, index=D)

    # country logistics quality (World Bank LPI, latest edition already published)
    lpi = d["ind"][d["ind"].indicator_code == "LP.LPI.OVRL.XQ"].pivot_table(
        index="available_date", columns="country_iso3", values="value", aggfunc="last")
    lpi = lpi.reindex(lpi.index.union(D)).ffill().reindex(D)
    f["country_lpi"] = pd.DataFrame(
        {s: (lpi[c] if c in lpi else pd.Series(np.nan, index=D)) for s, c in zip(sup.supplier_id, sup.country_iso3)},
        index=D).fillna(3.0)
    gs = d["ind"][d["ind"].indicator_code == "GSCPI"].set_index("available_date").value
    gs = gs.reindex(gs.index.union(D)).ffill().reindex(D)
    gs_stale_arr = _days_since_last_available(d["ind"][d["ind"].indicator_code == "GSCPI"]["available_date"], D)
    f["gscpi"] = pd.DataFrame({s: gs for s in sids}, index=D)
    f["gscpi_stale_days"] = pd.DataFrame({s: gs_stale_arr for s in sids}, index=D)

    out = None
    for name, w in f.items():
        m = _melt(w, "supplier_id", name)
        out = m if out is None else out.merge(m, on=["date", "supplier_id"], how="left")

    s = sup.set_index("supplier_id")
    out["financial_health"] = out.supplier_id.map(s.financial_health_score)
    out["tier"] = out.supplier_id.map(s.tier)
    # share of the supplier's components for which it is the only source
    n_src = d["sc"].groupby("component_id").supplier_id.transform("count")
    single = d["sc"].assign(single=(n_src == 1)).groupby("supplier_id").single.mean()
    out["single_source_share"] = out.supplier_id.map(single).fillna(0.0)
    return out.rename(columns={"date": "as_of_date"})


# --------------------------------------------------------------------------- #
# Stockpoint-day features (component x warehouse)
# --------------------------------------------------------------------------- #
SUP_MIX = ["delay_mean_14d", "late_pct_30d", "lt_pct_change", "lt_slope_30d", "fill_rate_30d",
           "wx_severe_7d", "event_sev_14d", "route_choke_min_pct", "origin_port_pct",
           "financial_health", "country_lpi", "consecutive_late", "open_overdue_max"]


def stockpoint_receipt_features(plan: pd.DataFrame, supplier_days: pd.DataFrame) -> pd.DataFrame:
    """Summarize each outstanding lot once. Undated and unsized lots have no simulated ETA."""
    oo = plan.merge(
        supplier_days[["date", "supplier_id", "delay_mean_14d"]], on=["date", "supplier_id"], how="left")
    oo["eta"] = estimated_eta_days(oo.promised_date, oo.date, oo.delay_mean_14d)
    oo["inb14"] = np.where(oo.eta <= HORIZON, oo.outstanding_qty, 0)
    oo["unscheduled_qty"] = oo.outstanding_qty.where(oo.promised_date.isna(), 0)
    oo["unsized_order"] = oo.order_id.where(oo.outstanding_qty.isna())
    return oo.groupby(["component_id", "warehouse_id", "date"]).agg(
        open_qty=("outstanding_qty", "sum"), open_n=("order_id", "nunique"),
        unscheduled_qty=("unscheduled_qty","sum"), unknown_qty_orders=("unsized_order","nunique"),
        max_overdue=("overdue", "max"), inbound_14d=("inb14", "sum")).reset_index()


def update_inventory_features(inv: pd.DataFrame) -> None:
    """Refresh inventory and receipt-dependent inputs for batch and individual scores."""
    inv["cover_days"] = inv.on_hand / inv.avg_daily_usage
    inv["inv_vs_safety"] = inv.on_hand / inv.safety_stock.clip(lower=1)
    inv["below_safety"] = (inv.on_hand < inv.safety_stock).astype(int)

    inv["cover_vs_lt"] = inv.cover_days / inv.lead_time_planned
    for c in ["open_qty", "open_n", "max_overdue", "inbound_14d", "unscheduled_qty", "unknown_qty_orders"]:
        inv[c] = inv[c].fillna(0)
    # Preserve the ERP-reported on_order field for reconciliation. The derived position
    # uses the known outstanding balance of the same lots used by the simulator.
    inv["pos_cover_days"] = (inv.on_hand + inv.open_qty) / inv.avg_daily_usage
    inv["pos_vs_rop"] = (inv.on_hand + inv.open_qty) / inv.reorder_point.clip(lower=1)

    mu, sig = inv.dem_mean_28d.fillna(inv.avg_daily_usage), inv.dem_std_28d.fillna(1.0).clip(lower=0.5)
    z = (inv.on_hand + inv.inbound_14d - mu * HORIZON) / (sig * np.sqrt(HORIZON))
    inv["stockout_prob_14d"] = 1 - norm.cdf(z)
    inv["cover_after_inbound"] = (inv.on_hand + inv.inbound_14d) / inv.avg_daily_usage


def demand_statistics(dem, key):
    """Populate the rolling demand inputs shared by batch and event scoring."""
    dg = dem.groupby(key).demand_qty
    dem["dem_mean_28d"] = dg.transform(lambda s: s.rolling(28, min_periods=7).mean())
    dem["dem_std_28d"] = dg.transform(lambda s: s.rolling(28, min_periods=7).std())
    dem["dem_mean_7d"] = dg.transform(lambda s: s.rolling(7, min_periods=3).mean())
    dem["dem_growth"] = dem.dem_mean_7d / dem.dem_mean_28d.clip(lower=0.1)


def build_stockpoint_features(d: dict, D: pd.DatetimeIndex, sup_feat: pd.DataFrame,
                              open_o: pd.DataFrame) -> pd.DataFrame:
    inv = d["inv"].sort_values(["warehouse_id", "component_id", "date"]).reset_index(drop=True)
    key = ["component_id", "warehouse_id"]
    # longest contractual / historical planned lead time known on each as_of_date (strictly po_date <= date)
    contract_lt = (
        d["sc"].groupby("component_id")["contract_lead_time_days"].max()
        if "contract_lead_time_days" in d["sc"].columns else pd.Series(dtype=float)
    )
    ship_lt = d["order_terms"].dropna(
        subset=["po_date", "promised_date"]
    ).copy()
    ship_lt["lt"] = (ship_lt["promised_date"] - ship_lt["po_date"]).dt.days.clip(lower=1)
    if not ship_lt.empty:
        ship_lt = ship_lt.groupby(["component_id", "warehouse_id", "known_date"], as_index=False)["lt"].max()
        ship_lt = ship_lt.sort_values(["component_id", "warehouse_id", "known_date"]).reset_index(drop=True)
        ship_lt["lead_time_planned"] = ship_lt.groupby(key)["lt"].cummax()
        ship_right = (
            ship_lt[["known_date", "component_id", "warehouse_id", "lead_time_planned"]]
            .rename(columns={"known_date": "date"})
            .sort_values("date")
            .reset_index(drop=True)
        )
        inv_sorted = inv.sort_values("date").reset_index(drop=True)
        inv_merged = pd.merge_asof(inv_sorted, ship_right, on="date", by=key, direction="backward")
        inv = inv_merged.sort_values(["warehouse_id", "component_id", "date"]).reset_index(drop=True)
    else:
        inv["lead_time_planned"] = np.nan

    contract_fallback = inv["component_id"].map(contract_lt).astype(float)
    inv["lead_time_planned"] = inv["lead_time_planned"].fillna(contract_fallback).fillna(14.0).clip(lower=1.0)

    dem = d["dem"].sort_values(["warehouse_id", "component_id", "date"])
    demand_statistics(dem, key)
    inv = inv.merge(dem[["date", "warehouse_id", "component_id", "dem_mean_28d", "dem_std_28d",
                         "dem_growth"]], on=["date", "warehouse_id", "component_id"], how="left")

    # supplier mix (share-weighted) per component x warehouse x day
    sc = d["sc"]
    sf = sup_feat.rename(columns={"as_of_date": "date"})
    sf_cols = ["date", "supplier_id"] + [c for c in SUP_MIX]
    pairs = inv[key].drop_duplicates()
    ps = pairs.merge(sc, on="component_id")
    m = ps.merge(sf[sf_cols], on="supplier_id")
    w = m["share_pct"].to_numpy()
    for c in SUP_MIX:
        m[c] = m[c].to_numpy(float) * w
    agg = m.groupby(key + ["date"])[SUP_MIX + ["share_pct"]].sum().reset_index()
    for c in SUP_MIX:
        agg["sm_" + c] = agg[c] / agg["share_pct"]
    worst = m.assign(delay_raw=m["delay_mean_14d"] / m["share_pct"]).groupby(key + ["date"]).delay_raw.max() \
        .rename("sm_delay_max_14d").reset_index()
    agg = agg.drop(columns=SUP_MIX + ["share_pct"]).merge(worst, on=key + ["date"])
    prim = sc.sort_values("share_pct", ascending=False).drop_duplicates("component_id").set_index("component_id")
    nsrc = sc.groupby("component_id").size()
    inv = inv.merge(agg, on=key + ["date"], how="left")
    inv["primary_supplier_id"] = inv.component_id.map(prim.supplier_id)
    inv["n_sources"] = inv.component_id.map(nsrc).fillna(0).astype(int)
    inv["single_source"] = (inv.n_sources == 1).astype(int)

    ob = stockpoint_receipt_features(open_o, sf)
    inv = inv.merge(ob, on=key + ["date"], how="left")
    update_inventory_features(inv)

    # warehouse weather + component attributes
    wxs = d["wx"].pivot_table(index="available_date", columns="location_id", values="severe_weather_flag",
                              aggfunc="max").reindex(D).fillna(0).astype(float).rolling(7, min_periods=1).sum()
    w_link = d["link"][d["link"].entity_type == "warehouse"].set_index("entity_id").weather_location_id
    w_frames = [
        pd.DataFrame({"date": D, "warehouse_id": wid, "wh_wx_severe_7d": wxs[loc].to_numpy()})
        for wid, loc in w_link.items()
        if loc in wxs.columns
    ]
    wlong = (
        pd.concat(w_frames, ignore_index=True)
        if w_frames
        else pd.DataFrame(columns=["date", "warehouse_id", "wh_wx_severe_7d"])
    )
    inv = inv.merge(wlong, on=["date", "warehouse_id"], how="left")
    inv["wh_wx_severe_7d"] = inv["wh_wx_severe_7d"].astype(float).fillna(0.0)
    comp = d["comp"].set_index("component_id")
    inv["criticality"] = inv.component_id.map(comp.criticality).map({"A": 3, "B": 2, "C": 1})
    inv["log_unit_cost"] = np.log1p(inv.component_id.map(comp.unit_cost))

    # ---- labels (look forward, never used as features) -------------------
    inv["stockout"] = (inv.on_hand == 0).astype(int)
    gg = inv.groupby(key).stockout
    for h in [7, 14, 21, 28]:
        fut_h = gg.transform(lambda s, horiz=h: s[::-1].rolling(horiz, min_periods=1).max()[::-1].shift(-1))
        inv[f"y_stockout_{h}d"] = fut_h
        last_h = inv.date.max() - pd.Timedelta(days=h)
        inv.loc[inv.date > last_h, f"y_stockout_{h}d"] = np.nan

    def days_to_next(s: pd.Series) -> pd.Series:      # days until the next stockout day (cap 60)
        v = s.to_numpy().astype(bool)
        out = np.full(len(v), 60.0)
        nxt = None
        for i in range(len(v) - 1, -1, -1):
            if nxt is not None:
                out[i] = min(60.0, nxt - i)
            if v[i]:
                nxt = i
        return pd.Series(out, index=s.index)

    inv["days_to_stockout"] = gg.transform(days_to_next)
    return inv.rename(columns={"date": "as_of_date"}).drop(columns=["stockout"])


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #
def write_table(df: pd.DataFrame, table: str, keys: list[str]) -> None:
    """Publish a dataframe into PostgreSQL via an atomic staging-table swap (zero reader downtime)."""
    import os
    if os.getenv("ENVIRONMENT") == "production":
        # Feature columns are migration-owned. A transactional data replacement
        # preserves grants/indexes and prevents the runtime role requiring DDL.
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                out = df.copy()
                for column in out.columns:
                    if pd.api.types.is_datetime64_any_dtype(out[column]):
                        out[column] = out[column].dt.date
                cur.execute(f"TRUNCATE {table}")
                copy_df(cur, out, table, list(out.columns))
            conn.commit()
        finally:
            conn.close()
        return
    schema, name = table.split(".")
    stg_name = f"{name}__staging"
    old_name = f"{name}__old"
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cols = []
            for c, t in df.dtypes.items():
                if pd.api.types.is_bool_dtype(t):
                    typ = "BOOLEAN"
                elif pd.api.types.is_integer_dtype(t):
                    typ = "BIGINT"
                elif pd.api.types.is_float_dtype(t):
                    typ = "DOUBLE PRECISION"
                elif pd.api.types.is_datetime64_any_dtype(t):
                    typ = "DATE"
                else:
                    typ = "TEXT"
                cols.append(f'"{c}" {typ}')

            cur.execute(f"DROP TABLE IF EXISTS {schema}.{stg_name} CASCADE")
            cur.execute(f"DROP TABLE IF EXISTS {schema}.{old_name} CASCADE")
            cur.execute(f"CREATE TABLE {schema}.{stg_name} ({', '.join(cols)})")

            out = df.copy()
            for c in out.columns:
                if pd.api.types.is_datetime64_any_dtype(out[c]):
                    out[c] = out[c].dt.date
            copy_df(cur, out, f"{schema}.{stg_name}", list(out.columns))
            cur.execute(f"CREATE INDEX ix_{name}_keys_stg ON {schema}.{stg_name} ({', '.join(keys)})")
            cur.execute(f"CREATE INDEX ix_{name}_asof_stg ON {schema}.{stg_name} (as_of_date)")

            # Atomic swap inside single transaction so concurrent readers always see a complete, indexed table
            cur.execute(f"ALTER TABLE IF EXISTS {schema}.{name} RENAME TO {old_name}")
            cur.execute(f"ALTER TABLE {schema}.{stg_name} RENAME TO {name}")
            cur.execute(f"DROP TABLE IF EXISTS {schema}.{old_name} CASCADE")
            cur.execute(f"ALTER INDEX IF EXISTS {schema}.ix_{name}_keys_stg RENAME TO ix_{name}_keys")
            cur.execute(f"ALTER INDEX IF EXISTS {schema}.ix_{name}_asof_stg RENAME TO ix_{name}_asof")
        conn.commit()
    finally:
        conn.close()


def build(write: bool = True) -> tuple[pd.DataFrame, pd.DataFrame]:
    eng = get_engine()
    t0 = time.time()
    d = load_inputs(eng)
    D = pd.date_range(d["inv"].date.min(), d["inv"].date.max(), freq="D")
    open_o = receipt_plan_history(eng, D.min(), D.max())
    open_o["overdue"] = (open_o.date - open_o.promised_date).dt.days.clip(lower=0)
    log.info("inputs loaded (%d open-order days) %.0fs", len(open_o), time.time() - t0)
    sup_feat = build_supplier_features(d, D, open_o)
    log.info("supplier features: %d rows %.0fs", len(sup_feat), time.time() - t0)
    sp_feat = build_stockpoint_features(d, D, sup_feat, open_o)
    log.info("stockpoint features: %d rows %.0fs", len(sp_feat), time.time() - t0)
    if write:
        write_table(sup_feat, "features.supplier_daily", ["supplier_id", "as_of_date"])
        write_table(sp_feat, "features.stockpoint_daily", ["component_id", "warehouse_id", "as_of_date"])
        log.info("features written to the warehouse %.0fs", time.time() - t0)
    return sup_feat, sp_feat


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    build()

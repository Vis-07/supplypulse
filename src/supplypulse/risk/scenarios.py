"""What-if scenarios and Monte Carlo risk for stock points (component x warehouse).

State = today's inventory, the open purchase orders and the demand forecast. A scenario changes it
(supplier delay or outage, demand change, expediting, a bridging order, extra buffer stock) and the
engine plays the next HORIZON days forward, both deterministically and with random demand / lead times.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

import numpy as np
import pandas as pd
from sqlalchemy import text

from supplypulse.db import get_connection, get_engine
from supplypulse.risk.receipts import estimated_eta_days, outstanding_receipts

log = logging.getLogger("supplypulse.scenarios")
HORIZON = 45

REGION_COUNTRIES = {
    "asia": {"CHN", "THA", "VNM", "MYS", "TWN", "KOR", "JPN", "IND", "SGP", "IDN", "PHL"},
    "india": {"IND"},
    "europe": {"DEU", "FRA", "GBR", "ITA", "NLD", "ESP", "CHE", "POL", "BEL", "SWE", "AUT"},
    "americas": {"USA", "CAN", "MEX", "BRA", "ARG", "CHL", "COL"},
}

INDIA_PORTS = {"Nhava Sheva", "Mundra", "Chennai", "JNPT"}
SCHEDULE_FIELDS = ["promised_date", "outstanding_qty"]


def is_all_regions(region: str | None) -> bool:
    if region is None:
        return True
    return str(region).lower().strip() in ("", "all", "all regions", "global")


def get_region_countries(region: str | None) -> set[str]:
    if is_all_regions(region):
        return set()
    r = str(region).lower().strip()
    return REGION_COUNTRIES.get(r, set())


@dataclass
class Params:
    scope: str = "supplier"             # "supplier", "component", or "region"
    supplier_id: str | None = None
    component_id: str | None = None
    warehouse_id: str | None = None
    region_filter: str | None = None    # e.g. "Asia", "Europe", "Americas"
    criticality_filter: str | None = None # e.g. "A" for high-criticality components
    delay_days: float = 0.0             # extra days on every open order of the supplier
    outage_days: float = 0.0            # no deliveries from the supplier for this many days
    demand_change_pct: float = 0.0      # +20 = demand 20% higher
    expedite_days: float = 0.0          # days saved on the supplier's open orders (air freight)
    buffer_days: float = 0.0            # extra stock in days of demand (raise safety stock)
    bridge_days: float = 0.0            # emergency order of this many days of demand ...
    bridge_lead_days: float = 12.0      # ... arriving after this many days (backup supplier)
    n_sims: int = 1000
    seed: int = 7

    @staticmethod
    def from_dict(d: dict) -> Params:
        if "params" in d and isinstance(d["params"], dict):
            d = {**d["params"], **{k: v for k, v in d.items() if k != "params"}}
        ok = {k: v for k, v in d.items() if k in Params.__dataclass_fields__ and v is not None}
        return Params(**ok)

    def is_baseline(self) -> bool:
        return not any([self.delay_days, self.outage_days, self.demand_change_pct, self.expedite_days,
                        self.buffer_days, self.bridge_days])


class ScenarioData:
    """Everything needed to simulate, loaded once for the latest day."""

    def __init__(self, eng=None):
        self.eng = eng or get_engine()
        def q(sql, **kw):
            return pd.read_sql(text(sql), self.eng, **kw)
        self.asof = pd.Timestamp(q("SELECT max(date) AS d FROM dwh.fact_inventory_daily").d[0])
        self.inv = q("SELECT i.component_id, i.warehouse_id, i.on_hand, i.on_order, i.safety_stock, i.reorder_point, "
                     "i.avg_daily_usage, c.unit_cost, c.criticality FROM dwh.fact_inventory_daily i "
                     "JOIN dwh.dim_component c USING (component_id) WHERE i.date = :d",
                     params={"d": self.asof.date()}).set_index(["component_id", "warehouse_id"])
        self.orders = outstanding_receipts(self.eng, self.asof)
        self.transfers = {}
        inbound = q("""SELECT component_id, destination, units, eta FROM dwh.factory_allocations
                       WHERE kind='transfer_buffer_stock' AND dispatched_on<=:d
                       AND (received_on IS NULL OR received_on>:d)""", params={"d": self.asof.date()})
        for row in inbound.itertuples():
            arrival = max(1, (pd.Timestamp(row.eta) - self.asof).days)
            if arrival <= HORIZON:
                self.transfers.setdefault((row.component_id, row.destination), []).append((arrival, row.units))
        self.orders["overdue"] = (self.asof - self.orders.promised_date).dt.days.clip(lower=0)
        self.sc = q("SELECT supplier_id, component_id, share_pct, contract_lead_time_days FROM dwh.supplier_components")
        self.sup = q("SELECT supplier_id, backup_supplier_id, country_iso3 FROM dwh.dim_supplier").set_index("supplier_id")
        self.wh = q("SELECT warehouse_id, country_iso3 FROM dwh.dim_warehouse").set_index("warehouse_id")
        fc = q("SELECT component_id, forecast_date, yhat FROM serving.forecasts WHERE generated_on = "
               "(SELECT max(generated_on) FROM serving.forecasts WHERE generated_on <= :asof) "
               "AND forecast_date > :asof", params={"asof": self.asof.date()}, parse_dates=["forecast_date"])
        self.fc = {c: g.sort_values("forecast_date").yhat.to_numpy(float) for c, g in fc.groupby("component_id")}
        dm = q("SELECT component_id, warehouse_id, dem_mean_28d FROM features.stockpoint_daily WHERE as_of_date = :d",
               params={"d": self.asof.date()})
        dm["share"] = dm.dem_mean_28d / dm.groupby("component_id").dem_mean_28d.transform("sum")
        self.share = dm.set_index(["component_id", "warehouse_id"]).share
        # The archived synthetic generator delivered exactly one lot per PO.
        # ERP split lots use the shipment-specific observations at arrival.
        hist = q("SELECT o.supplier_id, s.delay_days, COALESCE(s.qty_received::float / nullif(s.qty_shipped,0), "
                 "CASE WHEN o.source='synthetic_erp' AND s.source='synthetic_erp' AND "
                 "NOT EXISTS (SELECT 1 FROM dwh.fact_shipments other WHERE other.order_id=o.order_id AND "
                 "other.shipment_id<>s.shipment_id) THEN o.qty_received::float / o.qty_ordered END) AS fill "
                 "FROM dwh.fact_orders o JOIN dwh.fact_shipments s USING (order_id) "
                 "WHERE s.actual_arrival >= :d AND s.actual_arrival <= :asof AND o.qty_ordered > 0 "
                 "UNION ALL SELECT supplier_id,delay_days,qty_received::float/qty_ordered "
                 "FROM dwh.supplemental_receipts WHERE actual_arrival BETWEEN :d AND :asof",
                 params={"d": (self.asof - pd.Timedelta(days=90)).date(), "asof": self.asof.date()})
        self.hist = {k: (g.delay_days.fillna(0).to_numpy(float), g.fill.fillna(1).to_numpy(float))
                     for k, g in hist.groupby("supplier_id")}
        self.delay14 = q("SELECT supplier_id, delay_mean_14d FROM features.supplier_daily WHERE as_of_date = :d",
                         params={"d": self.asof.date()}).set_index("supplier_id").delay_mean_14d
        self.sf = q("SELECT supplier_id, score, level FROM serving.risk_scores_supplier WHERE as_of_date = :d",
                    params={"d": self.asof.date()}).set_index("supplier_id")

    # -- inputs for one stockpoint --------------------------------------------------------------- #
    def demand_curve(self, cid: str, wid: str, horizon: int = HORIZON) -> np.ndarray:
        usage = float(self.inv.loc[(cid, wid), "avg_daily_usage"])
        f = self.fc.get(cid)
        if f is None or len(f) == 0:
            return np.full(horizon, usage)
        sh = float(self.share.get((cid, wid), np.nan))
        locations = self.inv.loc[cid]
        shares = self.share.reindex(pd.MultiIndex.from_product([[cid], locations.index]))
        if shares.isna().any() or shares.sum() <= 0:
            weights = locations.avg_daily_usage.fillna(0).clip(lower=0)
            sh = weights.loc[wid] / weights.sum() if weights.sum() else 1.0 / len(weights)
        else:
            sh /= shares.sum()
        base = f[:horizon] * sh
        if len(base) < horizon:
            base = np.concatenate([base, np.full(horizon - len(base), base[-1] if len(base) else usage)])
        return base

    def open_orders(self, cid: str, wid: str) -> pd.DataFrame:
        o = self.orders[(self.orders.component_id == cid) & (self.orders.warehouse_id == wid)].dropna(subset=SCHEDULE_FIELDS).copy()
        o["eta"] = estimated_eta_days(o.promised_date, self.asof, o.supplier_id.map(self.delay14))
        return o

    def receipt_coverage(self, stockpoints) -> dict:
        """Count supply inputs once across the stockpoints being simulated."""
        locations = pd.MultiIndex.from_frame(self.orders[["component_id", "warehouse_id"]])
        receipts = self.orders[locations.isin(stockpoints)]
        omitted = receipts[receipts[SCHEDULE_FIELDS].isna().any(axis=1)]
        return {
            "scheduled_records": len(receipts) - len(omitted),
            "omitted_records": len(omitted),
            "known_omitted_units": int(omitted.outstanding_qty.sum()),
            "unknown_quantity_records": int(omitted.outstanding_qty.isna().sum()),
        }


def stockout_prob_level(p: float) -> str:
    """Map stockout probability (0.0 to 1.0) into operational risk category."""
    if p < 0.10:
        return "low"
    if p < 0.25:
        return "medium"
    if p < 0.50:
        return "high"
    return "critical"


def _order_matches_scope(o: pd.DataFrame, p: Params, sd: ScenarioData | None = None) -> np.ndarray:
    """Determine which open orders are affected by the scenario parameters."""
    if p.supplier_id:
        return (o.supplier_id == p.supplier_id).to_numpy()
    if p.region_filter and not is_all_regions(p.region_filter) and sd is not None:
        r_low = str(p.region_filter).lower().strip()
        target_countries = get_region_countries(r_low)
        sup_in_reg = o.supplier_id.isin(set(sd.sup[sd.sup.country_iso3.isin(target_countries)].index))
        if r_low == "india":
            ind_whs = set(sd.wh[sd.wh.country_iso3.isin({"IND"})].index) if hasattr(sd, "wh") and not sd.wh.empty else {"W01"}
            wh_in_ind = o.warehouse_id.isin(ind_whs)
            port_in_ind = (
                o.get("origin_port", pd.Series("", index=o.index)).isin(INDIA_PORTS)
                | o.get("destination_port", pd.Series("", index=o.index)).isin(INDIA_PORTS)
            )
            return (sup_in_reg | wh_in_ind | port_in_ind).to_numpy()
        return sup_in_reg.to_numpy()
    return np.ones(len(o), dtype=bool)


def _shift_etas(o: pd.DataFrame, p: Params, sd: ScenarioData | None = None) -> np.ndarray:
    eta = o.eta.to_numpy(float).copy()
    mine = _order_matches_scope(o, p, sd)
    eta[mine] += p.delay_days - p.expedite_days
    if p.outage_days:
        eta[mine] = np.maximum(eta[mine], p.outage_days + 1)
    return np.maximum(eta, 1)


def simulate_deterministic(sd: ScenarioData, cid: str, wid: str, p: Params) -> dict:
    inv = sd.inv.loc[(cid, wid)]
    usage = float(inv.avg_daily_usage)
    dem = sd.demand_curve(cid, wid) * (1 + p.demand_change_pct / 100.0)
    o = sd.open_orders(cid, wid)
    eta = _shift_etas(o, p, sd)
    arr = np.zeros(HORIZON + 1)
    for arrival, units in getattr(sd, "transfers", {}).get((cid, wid), []):
        arr[arrival] += units
    for e, q in zip(eta, o.outstanding_qty.to_numpy(float)):
        if e <= HORIZON:
            arr[int(np.ceil(e))] += q
    if p.bridge_days and 1 <= int(np.ceil(p.bridge_lead_days)) <= HORIZON:
        arr[int(np.ceil(p.bridge_lead_days))] += p.bridge_days * usage
    oh = float(inv.on_hand) + p.buffer_days * usage
    curve, short, first = [], 0.0, None
    for t in range(1, HORIZON + 1):
        avail = oh + arr[t]
        sold = min(avail, dem[t - 1])
        short += dem[t - 1] - sold
        oh = avail - sold
        curve.append(round(oh, 1))
        if first is None and dem[t - 1] - sold > 0.5:
            first = t
    cover = np.array(curve) / max(usage, 0.01)
    return dict(curve=curve, first_stockout_day=first,
                stockout_date=None if first is None else str(sd.asof.date() + timedelta(days=first)),
                units_short=round(short, 1), min_cover_days=round(float(cover.min()), 1),
                value_at_risk=round(short * float(inv.unit_cost), 0))


def simulate_mc(sd: ScenarioData, cid: str, wid: str, p: Params, *, capture=None, daily=None,
                downstream_shares=None) -> dict:
    rng = np.random.default_rng(p.seed)
    S, H = p.n_sims, HORIZON
    inv = sd.inv.loc[(cid, wid)]
    usage = float(inv.avg_daily_usage)
    mu = np.maximum(sd.demand_curve(cid, wid) * (1 + p.demand_change_pct / 100.0), 0.0)
    dem = rng.poisson(mu[None, :], size=(S, H)).astype(float)
    arr = np.zeros((S, H + 1))
    for arrival, units in getattr(sd, "transfers", {}).get((cid, wid), []):
        arr[:, arrival] += units
    lots = []
    o = sd.open_orders(cid, wid)
    matches = _order_matches_scope(o, p, sd)
    for idx, r in enumerate(o.itertuples()):
        delays, fills = sd.hist.get(r.supplier_id, (np.array([0.0]), np.array([1.0])))
        d = rng.choice(delays, size=S)
        f = np.clip(rng.choice(fills, size=S), 0.0, 1.0)
        mine = bool(matches[idx])
        if r.overdue > 0:      # already late: the wait is open-ended, modelled as exponential
            wait = 1 + rng.exponential(max(3.0, 0.5 * r.overdue + 0.3 * float(sd.delay14.get(r.supplier_id, 0))), S)
            eta = wait
        else:
            eta = (r.promised_date - sd.asof).days + d
        if mine:
            eta = eta + p.delay_days - p.expedite_days
            if p.outage_days:
                eta = np.maximum(eta, p.outage_days + 1)
        elif downstream_shares and p.delay_days and r.supplier_id in downstream_shares:
            # Split a sampled receipt once. The unaffected part keeps its original
            # date and the delayed part uses the same fill and timing draw.
            share = downstream_shares[r.supplier_id]
            original = np.ceil(np.maximum(eta, 1)).astype(int)
            within = original <= H
            np.add.at(arr, (np.arange(S)[within], original[within]),
                      (f * (1 - share) * r.outstanding_qty)[within])
            f = f * share
            eta = eta + p.delay_days
        eta = np.ceil(np.maximum(eta, 1)).astype(int)
        if capture is not None:
            lots.append((getattr(r, "order_id", None), getattr(r, "shipment_id", None), r.outstanding_qty, eta, f))
        ok = eta <= H
        np.add.at(arr, (np.arange(S)[ok], eta[ok]), (f * r.outstanding_qty)[ok])
    if p.bridge_days and 1 <= int(np.ceil(p.bridge_lead_days)) <= H:
        arr[:, int(np.ceil(p.bridge_lead_days))] += p.bridge_days * usage
    oh = np.full(S, float(inv.on_hand) + p.buffer_days * usage)
    if capture is not None:
        capture.append((np.cumsum(dem[:, :30] - arr[:, 1:31], axis=1) - oh[:, None], lots))
    short = np.zeros(S)
    first = np.full(S, np.inf)
    cover30 = np.zeros(S)
    for t in range(1, H + 1):
        avail = oh + arr[:, t]
        sold = np.minimum(avail, dem[:, t - 1])
        gap = dem[:, t - 1] - sold
        short += gap
        first = np.where((gap > 0.5) & np.isinf(first), t, first)
        if daily is not None and t <= 30:
            closing = avail - sold
            low, high = np.percentile(closing, [10, 90])
            daily.append(dict(
                day=t, date=str(sd.asof.date() + timedelta(days=t)),
                opening=float(oh.mean()), receipts=float(arr[:, t].mean()),
                demand=float(dem[:, t - 1].mean()), fulfilled=float(sold.mean()),
                closing=float(closing.mean()), closing_p10=float(low), closing_p90=float(high),
                shortage=float(gap.mean()), cumulative_shortage=float(short.mean()),
                stockout_by_day=float(np.mean(first <= t)),
            ))
        oh = avail - sold
        if t == 30:
            short30 = float(short.mean())
            cover30 = oh / max(usage, 0.01)
    p14, p30 = float(np.mean(first <= 14)), float(np.mean(first <= 30))
    hist_bins = [1, 7, 14, 21, 30, H + 1]
    counts, _ = np.histogram(first[np.isfinite(first)], bins=hist_bins)
    return dict(p_stockout_14d=round(p14, 3), p_stockout_30d=round(p30, 3),
                expected_units_short_30d=round(short30, 3),
                expected_units_short=round(float(short.mean()), 1), p95_units_short=round(float(np.percentile(short, 95)), 1),
                cover_day30_p5=round(float(np.percentile(cover30, 5)), 1), cover_day30_p50=round(float(np.percentile(cover30, 50)), 1),
                cover_day30_p95=round(float(np.percentile(cover30, 95)), 1),
                first_stockout_histogram={f"day {a}-{b - 1}": int(c) for a, b, c in zip(hist_bins[:-1], hist_bins[1:], counts)},
                never_stocks_out=round(float(np.mean(np.isinf(first))), 3), n_sims=S,
                level=stockout_prob_level(p30))


def _stockpoints(sd: ScenarioData, p: Params) -> list[tuple[str, str]]:
    if p.scope == "component":
        inventory = sd.inv
        if p.criticality_filter:
            inventory = inventory[inventory.criticality == p.criticality_filter]
        return [(c, w) for c, w in inventory.index
                if (not p.component_id or c == p.component_id) and (not p.warehouse_id or w == p.warehouse_id)]
    if p.supplier_id:
        supplier_orders = sd.orders[sd.orders.supplier_id == p.supplier_id]
        ordered_points = set(zip(supplier_orders.component_id, supplier_orders.warehouse_id))
        if p.scope == "supplier" and not p.demand_change_pct and not p.buffer_days:
            return [point for point in sd.inv.index if point in ordered_points]
        comps = set(sd.sc[sd.sc.supplier_id == p.supplier_id].component_id)
        return [(c, w) for c, w in sd.inv.index if c in comps or (c, w) in ordered_points]
    if p.scope == "region" or p.region_filter:
        if is_all_regions(p.region_filter):
            active_comps = sd.orders.component_id.unique()
            return [(c, w) for (c, w) in sd.inv.index if c in set(active_comps)]
        r_low = str(p.region_filter).lower().strip()
        if r_low == "india":
            mask = _order_matches_scope(sd.orders, p, sd)
            india_orders = sd.orders[mask]
            matched_pts = set(zip(india_orders.component_id, india_orders.warehouse_id))
            ind_sups = sd.sup[sd.sup.country_iso3.isin({"IND"})].index.unique()
            ind_comps = set(sd.sc[sd.sc.supplier_id.isin(ind_sups)].component_id.unique())
            ind_whs = set(sd.wh[sd.wh.country_iso3.isin({"IND"})].index) if hasattr(sd, "wh") and not sd.wh.empty else {"W01"}
            return [(c, w) for (c, w) in sd.inv.index if (c, w) in matched_pts or c in ind_comps or w in ind_whs]
        target_countries = get_region_countries(r_low)
        if not target_countries:
            return []
        reg_sups = sd.sup[sd.sup.country_iso3.isin(target_countries)].index.unique()
        comps = sd.sc[sd.sc.supplier_id.isin(reg_sups)].component_id.unique()
        return [(c, w) for (c, w) in sd.inv.index if c in set(comps)]
    active_comps = sd.orders.component_id.unique()
    return [(c, w) for (c, w) in sd.inv.index if c in set(active_comps)]


def response_economics(comparison, cost=None):
    """Compare the same disruption with and without the response, over 30 days."""
    def money(value):
        return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    stressed, mitigated = comparison["disruption"], comparison["mitigation"]
    avoided = money(stressed["shortage_value_inr_30d"]) - money(mitigated["shortage_value_inr_30d"])
    units = stressed["expected_units_short_30d"] - mitigated["expected_units_short_30d"]
    spend = None if cost is None else money(cost)
    margin = None if spend is None else avoided - spend
    return dict(
        horizon_days=30, valuation="component_unit_cost",
        expected_units_avoided=round(units, 3), shortage_value_avoided_inr=float(avoided),
        response_cost_inr=None if spend is None else float(spend),
        modeled_margin_inr=None if margin is None else float(margin),
    )


def run_scenario(p: Params, sd: ScenarioData | None = None, save: bool = False, user: str = "api", *,
                 include_comparison: bool = False, response_cost_inr: float | None = None,
                 compare_offers: bool = False, budget_inr: float | None = None) -> dict:
    sd = sd or ScenarioData()
    base = Params(**{**p.__dict__, "delay_days": 0, "outage_days": 0, "demand_change_pct": 0, "expedite_days": 0,
                     "buffer_days": 0, "bridge_days": 0})
    disruption = replace(p, buffer_days=0, expedite_days=0, bridge_days=0)
    comparison = {state: {"max_p_stockout_30d": 0.0, "expected_units_short_30d": 0.0, "shortage_value_inr_30d": 0.0}
                  for state in ("baseline", "disruption", "mitigation")}
    rows, curves = [], {}
    points = _stockpoints(sd, p)
    coverage = sd.receipt_coverage(points)
    if compare_offers and len(points) > 1:
        raise ValueError("Choose a single stockpoint for quote comparison")
    capture = [] if compare_offers else None
    include_comparison = include_comparison or compare_offers
    twin = (include_comparison and p.scope == "component" and p.component_id and p.warehouse_id
            and len(points) == 1)
    daily = {state: [] if twin else None for state in comparison}
    for cid, wid in points:
        b, a = simulate_deterministic(sd, cid, wid, base), simulate_deterministic(sd, cid, wid, p)
        bm = simulate_mc(sd, cid, wid, base, daily=daily["baseline"])
        am = simulate_mc(sd, cid, wid, p, capture=capture if p == disruption else None, daily=daily["mitigation"])
        unit = float(sd.inv.loc[(cid, wid), "unit_cost"])
        if include_comparison:
            if p == disruption:
                stressed = am
                daily["disruption"] = daily["mitigation"]
            elif disruption.is_baseline() and not compare_offers:
                stressed = bm
                daily["disruption"] = daily["baseline"]
            else:
                stressed = simulate_mc(sd, cid, wid, disruption, capture=capture, daily=daily["disruption"])
            for state, outcome in (("baseline", bm), ("disruption", stressed), ("mitigation", am)):
                entry = comparison[state]
                entry["max_p_stockout_30d"] = max(entry["max_p_stockout_30d"], outcome["p_stockout_30d"])
                entry["expected_units_short_30d"] += outcome["expected_units_short_30d"]
                entry["shortage_value_inr_30d"] += outcome["expected_units_short_30d"] * unit
        rows.append(dict(component_id=cid, warehouse_id=wid, criticality=str(sd.inv.loc[(cid, wid), "criticality"]),
                         before_stockout_date=b["stockout_date"], after_stockout_date=a["stockout_date"],
                         before_units_short=b["units_short"], after_units_short=a["units_short"],
                         before_p_stockout_30d=bm["p_stockout_30d"], after_p_stockout_30d=am["p_stockout_30d"],
                         before_level=bm["level"], after_level=am["level"],
                         extra_value_at_risk=round((a["units_short"] - b["units_short"]) * unit, 0),
                         expected_units_short_after=am["expected_units_short"]))
        curves[f"{cid}@{wid}"] = dict(before=b["curve"], after=a["curve"], mc_after=am, mc_before=bm)
    df = pd.DataFrame(rows)
    if df.empty:
        summary = dict(
            stockpoints_affected=0,
            stockpoints_simulated=0,
            stockpoints_made_worse=0,
            newly_high_risk=0,
            extra_units_short=0.0,
            extra_value_at_risk=0.0,
            worst=None,
        )
        return dict(params=p.__dict__, summary=summary, stockpoints=[], receipt_coverage=coverage,
                    recommendation=None, note="nothing in transit for this scope")
    df = df.sort_values(["after_p_stockout_30d", "extra_value_at_risk"], ascending=False)
    worse = df[df.after_p_stockout_30d > df.before_p_stockout_30d + 0.05]
    summary = dict(
        stockpoints_simulated=int(len(df)), stockpoints_made_worse=int(len(worse)),
        newly_high_risk=int(((df.before_p_stockout_30d < 0.25) & (df.after_p_stockout_30d >= 0.25)).sum()),
        extra_units_short=round(float(df.after_units_short.sum() - df.before_units_short.sum()), 0),
        extra_value_at_risk=round(float(df.extra_value_at_risk.sum()), 0),
        worst=None if df.empty else f"{df.iloc[0].component_id} at {df.iloc[0].warehouse_id}: "
                                    f"P(stockout in 30 days) {df.iloc[0].before_p_stockout_30d:.0%} -> {df.iloc[0].after_p_stockout_30d:.0%}")
    backup = sd.sup.backup_supplier_id.get(p.supplier_id) if p.supplier_id else None
    rec = _recommend(p, summary, df, backup)
    res = dict(params={k: v for k, v in p.__dict__.items()}, summary=summary, recommendation=rec, receipt_coverage=coverage,
               stockpoints=df.head(25).to_dict("records"),
               curves={k: curves[k] for k in list(curves)[:3] if k in curves} if len(df) else {},
               top_curves={f"{r.component_id}@{r.warehouse_id}": curves[f"{r.component_id}@{r.warehouse_id}"]
                           for r in df.head(3).itertuples()})
    if include_comparison:
        if compare_offers:
            from supplypulse.risk.response_options import compare_offers as rank_offers
            res["params"].update(compare_offers=True, budget_inr=budget_inr)
            res["offer_comparison"] = rank_offers(capture[0], sd.offers, sd.asof.date(), unit, budget_inr,
                                                  disruption.outage_days, incomplete=coverage["omitted_records"] > 0)
        res["comparison"] = comparison
        if twin:
            res["inventory_twin"] = dict(component_id=p.component_id, warehouse_id=p.warehouse_id,
                                         as_of=str(sd.asof.date()), states=daily,
                                         omitted_receipts=coverage["omitted_records"])
        res["response_economics"] = response_economics(comparison, response_cost_inr)
        if response_cost_inr is not None:
            res["params"] = dict(res["params"], response_cost_inr=response_cost_inr)
        res["as_of_date"] = str(sd.asof.date())
    res.pop("curves", None)
    if save:
        _save(p, res, user)
    return res


# Pre-configured scenario presets library
SCENARIO_PRESETS = {
    "suez_red_sea_closure": {
        "id": "suez_red_sea_closure",
        "name": "Suez / Red Sea Maritime Closure",
        "description": "Rerouting via Cape of Good Hope adds 14 days sea transit delay to shipments from Asian suppliers.",
        "params": {"scope": "region", "region_filter": "Asia", "delay_days": 14.0, "expedite_days": 0.0},
    },
    "shanghai_port_strike": {
        "id": "shanghai_port_strike",
        "name": "Shanghai Port Strike",
        "description": "Complete halt of exports through Shanghai commercial terminals for 21 days.",
        "params": {"scope": "region", "region_filter": "Asia", "outage_days": 21.0, "delay_days": 0.0},
    },
    "2x_demand_surge": {
        "id": "2x_demand_surge",
        "name": "2x Demand Surge on Critical Components",
        "description": "Customer demand surges +100% across all warehouses for high-criticality items.",
        "params": {"scope": "component", "criticality_filter": "A", "demand_change_pct": 100.0},
    },
    "supplier_bankruptcy": {
        "id": "supplier_bankruptcy",
        "name": "Primary Supplier Bankruptcy",
        "description": "Abrupt insolvency and 45-day shutdown of primary supplier; emergency backup bridging activated.",
        "params": {"scope": "supplier", "supplier_id": "S003", "outage_days": 45.0, "bridge_days": 20.0, "bridge_lead_days": 14.0},
    },
    "jnpt_cyclone_monsoon_disruption": {
        "id": "jnpt_cyclone_monsoon_disruption",
        "name": "Nhava Sheva / JNPT Cyclone & Monsoon Congestion",
        "description": "Arabian Sea cyclone disrupts container berthing at Nhava Sheva (JNPT) and Mundra with 10 days outage and 7 days logistics backlog across India suppliers and western India DCs.",
        "params": {"scope": "region", "region_filter": "India", "outage_days": 10.0, "delay_days": 7.0, "expedite_days": 0.0},
    },
}
PRESETS = SCENARIO_PRESETS


def compare_scenarios(scenario_params_list: list[Params | dict], sd: ScenarioData | None = None) -> dict:
    """Compare multiple scenarios side-by-side against baseline."""
    sd = sd or ScenarioData()
    comparisons = []
    for item in scenario_params_list:
        if isinstance(item, Params):
            p = item
        elif isinstance(item, dict):
            raw = item.get("params", item)
            p = Params.from_dict(raw)
        else:
            p = Params()
        res = run_scenario(p, sd, save=False)
        comparisons.append({
            "id": item.get("id") if isinstance(item, dict) else getattr(item, "id", None),
            "name": item.get("name") if isinstance(item, dict) else getattr(item, "name", None),
            "params": p.__dict__,
            "summary": res["summary"],
            "receipt_coverage": res["receipt_coverage"],
            "recommendation": res["recommendation"],
            "top_impacted_stockpoints": res["stockpoints"][:5],
        })
    return {"scenarios": comparisons, "count": len(comparisons)}


def _recommend(p: Params, s: dict, df: pd.DataFrame, backup: str | None) -> str:
    if p.is_baseline():
        return "Baseline: no change applied."
    top = ", ".join(f"{r.component_id}@{r.warehouse_id}" for r in df.head(3).itertuples())
    if s["stockpoints_made_worse"] == 0:
        return "This scenario does not materially raise stockout risk; keep monitoring."
    parts = [f"{s['stockpoints_made_worse']} stock points get riskier (most exposed: {top})."]
    if p.delay_days or p.outage_days:
        parts.append("Pull forward or expedite the supplier's open orders for the most exposed items" +
                     (f", and qualify backup supplier {backup} for a bridging order." if backup else "."))
    if p.demand_change_pct > 0:
        parts.append("Raise safety stock or order earlier for the items with the least cover.")
    return " ".join(parts) + " A human planner must approve any order or supplier change."


def _save(p: Params, res: dict, user: str) -> None:
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO serving.scenario_runs (created_by, inputs, after_result, recommendation) "
                        "VALUES (%s, %s, %s, %s)",
                        (user, json.dumps(res["params"]), json.dumps(res, default=str), res["recommendation"]))
        conn.commit()
    finally:
        conn.close()

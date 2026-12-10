"""Evidence timeline: why did this alert fire?

For an alert (component or supplier, on a date) collect the dated signals that explain it:
lead-time trend, late deliveries, overdue orders, stock vs safety stock, weather, route congestion,
news headlines, and the top model drivers (exact tree-SHAP values). Everything uses only information
that was available on the alert date.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sqlalchemy import text
from xgboost import XGBClassifier

from supplypulse.db import get_engine
from supplypulse.models.common import DESCRIPTIONS, MODEL_DIR

log = logging.getLogger("supplypulse.evidence")

LOOKBACK = 45


class EvidenceBuilder:
    def __init__(self, eng=None, models=None):
        self.eng = eng or get_engine()
        def q(sql, **kw):
            return pd.read_sql(text(sql), self.eng, **kw)
        self.su = q("SELECT supplier_id, as_of_date, delay_mean_14d, delay_mean_90d, late_pct_30d, lt_pct_change, "
                    "consecutive_late, fill_rate_30d, open_overdue_max, wx_severe_7d, event_sev_14d, route_choke_min_pct, "
                    "origin_port_pct FROM features.supplier_daily", parse_dates=["as_of_date"])
        self.su_g = {k: g.set_index("as_of_date").sort_index() for k, g in self.su.groupby("supplier_id")}
        self.sp = q("SELECT * FROM features.stockpoint_daily", parse_dates=["as_of_date"])
        self.sp_g = {k: g.set_index("as_of_date").sort_index() for k, g in self.sp.groupby(["component_id", "warehouse_id"])}
        self.wx = q("SELECT w.location_id, w.record_date, w.available_date, w.wind_kmh, w.precip_mm, "
                    "w.severe_weather_flag, l.label FROM dwh.fact_weather_daily w "
                    "JOIN dwh.dim_weather_location l USING (location_id)", parse_dates=["record_date", "available_date"])
        self.wx_g = {k: g.set_index("record_date") for k, g in self.wx.groupby("location_id")}
        self.link = q("SELECT entity_type, entity_id, weather_location_id, distance_km FROM dwh.dim_location_link")
        self.ev = q("SELECT event_id, event_date, available_date, region, event_type, nlp_category, headline, "
                    "severity_score FROM dwh.fact_events", parse_dates=["event_date", "available_date"])
        self.sup = q("SELECT supplier_id, country_iso3, region, backup_supplier_id FROM dwh.dim_supplier"
                     ).set_index("supplier_id")
        sea_routes = q("""SELECT o.supplier_id, s.route_chokepoints::text AS rc, min(s.ship_date) AS first_dispatch
                          FROM dwh.fact_orders o JOIN dwh.fact_shipments s USING (order_id)
                          WHERE s.mode='sea' AND s.route_chokepoints IS NOT NULL
                          GROUP BY o.supplier_id, s.route_chokepoints""", parse_dates=["first_dispatch"])
        pa = q("SELECT d.name, a.available_date, a.pct_vs_baseline FROM dwh.fact_port_activity a "
               "JOIN dwh.dim_port_chokepoint d USING (port_or_chokepoint_id) "
               "WHERE d.kind='chokepoint' AND a.pct_vs_baseline IS NOT NULL", parse_dates=["available_date"])
        self.choke = {k: g.set_index("available_date").pct_vs_baseline for k, g in pa.groupby("name")}
        self.routes = {}
        for r in sea_routes.itertuples():
            routes = self.routes.setdefault(r.supplier_id, {})
            for chokepoint in filter(None, r.rc.strip("{}").replace('"', "").split(",")):
                routes[chokepoint] = min(routes.get(chokepoint, r.first_dispatch), r.first_dispatch)
        self.models = models
        self._shap: dict = {}

    # -- tree SHAP for a batch of alerts ------------------------------------------------------- #
    def precompute_shap(self, alerts: pd.DataFrame) -> None:
        if self.models is None or alerts.empty or "warehouse_id" not in alerts:
            return
        keys = alerts[["component_id", "warehouse_id", "created"]].rename(columns={"created": "as_of_date"})
        rows = keys.merge(self.sp, on=["component_id", "warehouse_id", "as_of_date"], how="left")
        sh = self.models.shap_stockpoint(rows)
        for i, r in enumerate(rows.itertuples()):
            self._shap[(r.component_id, r.warehouse_id, r.as_of_date)] = (
                sh.iloc[i], rows.iloc[i][self.models.stock_feats])

    # -- helpers ------------------------------------------------------------------------------- #
    def _loc(self, etype: str, eid: str):
        r = self.link[(self.link.entity_type == etype) & (self.link.entity_id == eid)]
        return (r.weather_location_id.iloc[0], float(r.distance_km.iloc[0])) if len(r) else (None, None)

    def supplier_items(self, sid: str, t: pd.Timestamp) -> list[dict]:
        out = []
        g = self.su_g.get(sid)
        if g is None or t not in g.index:
            return out
        w = g.loc[t - pd.Timedelta(days=LOOKBACK):t]
        r = g.loc[t]
        if r.lt_pct_change >= 15 or r.delay_mean_14d >= 3:
            first = w.index[(w.lt_pct_change >= 15) | (w.delay_mean_14d >= 3)].min()
            out.append(dict(
                event_time=t, signal_type="lead_time",
                description=(f"Supplier {sid}: average delay over the last 14 days is {r.delay_mean_14d:.1f} days "
                             f"(90-day average {r.delay_mean_90d:.1f}). Lead-time change is {r.lt_pct_change:+.0f}% "
                             f"vs baseline. This lead-time signal first qualified in the reviewed history on {first.date()}."),
                value=float(r.delay_mean_14d), baseline=float(r.delay_mean_90d), change_pct=float(r.lt_pct_change),
                source="warehouse: shipments", strength=float(np.clip(max(r.lt_pct_change / 60, r.delay_mean_14d / 12), 0, 1))))
        if r.late_pct_30d >= 40:
            first = w.index[w.late_pct_30d >= 40].min()
            out.append(dict(
                event_time=t, signal_type="late_deliveries",
                description=(f"{r.late_pct_30d:.0f}% of the last 30 days' deliveries from {sid} were late "
                             f"({int(r.consecutive_late)} late in a row, fill rate {r.fill_rate_30d:.0f}%). "
                             f"The reviewed history first showed at least 40% late on {first.date()}."),
                value=float(r.late_pct_30d), baseline=10.0, change_pct=float((r.late_pct_30d - 10) / 10 * 100),
                source="warehouse: shipments", strength=float(np.clip(r.late_pct_30d / 100, 0, 1))))
        loc, dist = self._loc("supplier", sid)
        if loc is not None:
            out += self._weather_items(loc, dist, t, f"near supplier {sid}")
        for nm, first_dispatch in sorted(self.routes.get(sid, {}).items()):
            if first_dispatch > t:
                continue
            s = self.choke.get(nm)
            if s is None:
                continue
            known = s[s.index <= t]
            if len(known) and (t - known.index[-1]).days <= 30 and known.iloc[-1] <= -20:
                out.append(dict(
                    event_time=known.index[-1], signal_type="route_congestion",
                    description=f"{nm} traffic is {abs(known.iloc[-1]):.0f}% below its normal level (route used by {sid})",
                    value=float(known.iloc[-1]), baseline=0.0, change_pct=float(known.iloc[-1]),
                    source="IMF PortWatch", strength=float(np.clip(-known.iloc[-1] / 50, 0, 1))))
        keys = {self.sup.loc[sid, "country_iso3"], self.sup.loc[sid, "region"], "Global"}
        e = self.ev[(self.ev.available_date <= t) & (self.ev.available_date >= t - pd.Timedelta(days=21))
                    & self.ev.region.isin(keys)]
        for x in e.itertuples():
            out.append(dict(event_time=x.event_date, signal_type="news",
                            description=f"News ({x.nlp_category or x.event_type}): {x.headline}",
                            value=float(x.severity_score), baseline=None, change_pct=None, source="news feed",
                            strength=float(np.clip(x.severity_score / 10, 0, 1)) * 0.6))
        return out

    def _weather_items(self, loc: str, dist: float | None, t: pd.Timestamp, where: str) -> list[dict]:
        g = self.wx_g.get(loc)
        if g is None:
            return []
        w = g.loc[t - pd.Timedelta(days=15):t - pd.Timedelta(days=1)]
        w = w[w.available_date <= t]
        sev = w[w.severe_weather_flag]
        if len(sev) < 2:
            return []
        far = f" (weather station {dist:.0f} km away)" if dist and dist > 500 else ""
        return [dict(
            event_time=sev.index.max(), signal_type="weather",
            description=(f"Adverse weather {where}: {len(sev)} of the last 14 days (max wind {sev.wind_kmh.max():.0f} km/h, "
                         f"max rain {sev.precip_mm.max():.0f} mm/day){far}"),
            value=float(len(sev)), baseline=0.0, change_pct=None, source="Open-Meteo",
            strength=float(np.clip(len(sev) / 5, 0, 1)) * (0.6 if dist and dist > 1000 else 1.0))]

    # -- component alert ----------------------------------------------------------------------- #
    def component_evidence(self, a: pd.Series, schedule: pd.DataFrame | None = None) -> list[dict]:
        t, cid, wid, sid = pd.Timestamp(a.created), a.component_id, a.warehouse_id, a.primary_supplier_id
        items = self.supplier_items(sid, t)
        gap_days = int(a.get("gap_days_before_streak", 0))
        if gap_days:
            first = pd.Timestamp(a.streak_observed_from)
            gap_start = (first - pd.Timedelta(days=gap_days)).date()
            gap_end = (first - pd.Timedelta(days=1)).date()
            items.append(dict(event_time=first, signal_type="snapshot_gap",
                              description=f"{cid} at {wid} had {gap_days} missing daily score(s), {gap_start} through {gap_end}. "
                                          f"Consecutive qualifying observations resumed on {first.date()}.",
                              value=float(gap_days), baseline=None, change_pct=None,
                              source="SupplyPulse daily stockpoint scores", strength=0.0))
        g = self.sp_g.get((cid, wid))
        if g is not None and t in g.index:
            r, w = g.loc[t], g.loc[t - pd.Timedelta(days=LOOKBACK):t]
            if r.inv_vs_safety < 1.2 or r.cover_vs_lt < 0.5:
                first_below = w.index[w.inv_vs_safety < 1.0].min()
                earlier = (f" The first below-buffer observation in the reviewed history was on {first_below.date()}."
                           if pd.notna(first_below) else "")
                items.append(dict(
                    event_time=t, signal_type="inventory",
                    description=(f"{cid} at {wid} has {int(r.on_hand)} units on hand and a safety stock of "
                                 f"{int(r.safety_stock)} units. Stock covers {r.cover_days:.1f} days against a "
                                 f"planned lead time of {r.lead_time_planned:.0f} days.{earlier}"),
                    value=float(r.on_hand), baseline=float(r.safety_stock),
                    change_pct=float((r.on_hand / max(r.safety_stock, 1) - 1) * 100), source="warehouse: inventory",
                    strength=float(np.clip((1.3 - r.inv_vs_safety) / 1.3, 0, 1))))
        if schedule is None:
            from supplypulse.risk.receipts import outstanding_receipts
            schedule = outstanding_receipts(self.eng, t, component_id=cid, warehouse_id=wid)
        sh = schedule[schedule.promised_date < t]
        if len(sh):
            worst = sh.loc[sh.promised_date.idxmin()]
            od = (t - worst.promised_date).days
            balance = f"{int(worst.outstanding_qty)} outstanding units" if pd.notna(worst.outstanding_qty) else "quantity unknown"
            items.append(dict(
                event_time=t, signal_type="overdue_order",
                description=(f"Open orders with overdue receipts at {wid}: {sh.order_id.nunique()}. "
                             f"The oldest receipt on {worst.order_id} from {worst.supplier_id} has {balance} "
                             f"and is {od} days past its promised date of {worst.promised_date.date()}."),
                value=float(od), baseline=0.0, change_pct=None, source="warehouse: orders",
                strength=float(np.clip(od / 14, 0, 1))))
        loc, dist = self._loc("warehouse", wid)
        if loc is not None:
            items += self._weather_items(loc, dist, t, f"near warehouse {wid}")
        sh_drv = self._shap.get((cid, wid, t))
        if sh_drv is not None:
            contrib, vals = sh_drv
            for f in contrib.abs().nlargest(3).index:
                if abs(contrib[f]) <= 0.05:
                    continue
                direction = "raises" if contrib[f] > 0 else "lowers"
                items.append(dict(
                    event_time=t, signal_type="model_driver",
                    description=f"Model driver: {DESCRIPTIONS.get(f, f)} = {vals[f]:.2f} {direction} the model score (SHAP {contrib[f]:+.2f} log-odds)",
                    value=float(vals[f]), baseline=None, change_pct=None, source="XGBoost (tree SHAP)",
                    raw_shap=float(contrib[f]), explanation_scale="raw_margin_log_odds",
                    strength=float(np.clip(abs(contrib[f]) / 3, 0, 1)) * 0.7))

        # Actionable Counterfactual ("What would lower this risk?") via real feature re-scoring
        if getattr(a, "score", 0.0) >= 50:
            cur_s = float(a.score)
            cf_data = generate_counterfactual_explanation(a, eng=self.eng, schedule=schedule, sp_row=r if (g is not None and t in g.index) else None)
            if cf_data and cf_data.get("scenarios"):
                best_cf = cf_data["scenarios"][0]
                cf_score = best_cf["new_score"]
                cf_lvl = best_cf["new_level"]
                desc = f"{best_cf['description']}. Estimated score {cf_score:.1f} ({cf_lvl}), from {cur_s:.1f}."
                items.append(dict(
                    event_time=t, signal_type="counterfactual",
                    description=desc,
                    value=float(cf_score), baseline=cur_s,
                    change_pct=-round(((cur_s - cf_score) / max(cur_s, 1.0)) * 100, 1),
                    source="Counterfactual Engine (Re-scored)", strength=0.6))

        comparison = pd.Timestamp(a.get("previous_date", t - pd.Timedelta(days=7))).date()
        return self._finish(items, a, f"Risk of {cid} at {wid} moved {a.prev_level} -> {a.new_level} from {comparison} to {t.date()} "
                                      f"(score {a.prev_score:.0f} -> {a.score:.0f}; P(stockout in 14 days) = "
                                      f"{float(a.p_stockout_14d):.0%})")

    def supplier_evidence(self, a: pd.Series) -> list[dict]:
        t = pd.Timestamp(a.created)
        return self._finish(self.supplier_items(a.supplier_id, t),
                            a, f"Risk of supplier {a.supplier_id} moved {a.prev_level} -> {a.new_level} over the last 7 days "
                            f"(score {a.prev_score:.0f} -> {a.score:.0f})")

    @staticmethod
    def _finish(items: list[dict], a: pd.Series, summary: str) -> list[dict]:
        tot = sum(i["strength"] for i in items) or 1.0
        for i in items:
            i["contribution"] = round(i["strength"] / tot, 3)
        items.append(dict(event_time=pd.Timestamp(a.created), signal_type="risk_change", description=summary,
                          value=float(a.score), baseline=None, change_pct=None, source="SupplyPulse risk engine",
                          strength=0.0, contribution=0.0))
        return sorted(items, key=lambda i: (pd.Timestamp(i["event_time"]), i["signal_type"] == "risk_change"))


_MODEL_CACHE: dict = {}


def _get_ml_stockpoint_scorer():
    from supplypulse.models.bundles import active_directory
    try:
        directory = active_directory(MODEL_DIR)
    except Exception:
        return None
    if _MODEL_CACHE.get("directory") != str(directory):
        _MODEL_CACHE.clear()
        _MODEL_CACHE["directory"] = str(directory)
    if "model" not in _MODEL_CACHE:
        try:
            m = XGBClassifier()
            m.load_model(directory / "stockpoint_xgb.json")
            cal = joblib.load(directory / "stockpoint_calibrator.joblib")
            with open(directory / "stockpoint_features.json") as f:
                feats = json.load(f)
            _MODEL_CACHE["model"] = (m, cal, feats)
        except Exception as exc:
            log.warning("Could not load ML stockpoint model for counterfactual: %s", exc)
            _MODEL_CACHE["model"] = None
    return _MODEL_CACHE["model"]


def _predict_p_stockout(df_cf: pd.DataFrame, fallback_p: float) -> float:
    scorer = _get_ml_stockpoint_scorer()
    if scorer is not None:
        try:
            m, cal, feats = scorer
            present = [f for f in feats if f in df_cf and df_cf[f].notna().all()]
            df_cf.attrs["feature_completeness"] = len(present) / max(1, len(feats))
            if len(present) != len(feats):
                df_cf.attrs["method"] = "heuristic"
                return fallback_p
            raw_prob = m.predict_proba(df_cf[feats])[:, 1]
            cal_prob = cal.predict(raw_prob)
            df_cf.attrs["method"] = "calibrated_model"
            return float(np.clip(cal_prob[0], 0.001, 0.999))
        except Exception as exc:
            log.warning("Failed ML counterfactual prediction: %s", exc)
    df_cf.attrs["method"] = "heuristic"
    return fallback_p


def generate_counterfactual_explanation(
    alert_data: dict | pd.Series,
    drivers: list[dict] | None = None,
    eng=None,
    sp_row: pd.Series | None = None,
    schedule: pd.DataFrame | None = None,
) -> dict:
    """Generate dynamic, model-driven counterfactual explanations using the champion XGBoost model.

    Perturbs underlying operational features and re-evaluates both ML probabilities and rule scores
    to identify the most effective intervention.
    """
    from supplypulse.risk.scoring import level_of, stockpoint_rule_score, stockpoint_score

    if isinstance(alert_data, dict):
        cur_score = float(alert_data.get("score", 60.0))
        cur_level = str(alert_data.get("new_level", alert_data.get("level", "medium")))
        cid = alert_data.get("entity_id") or alert_data.get("component_id")
        wid = alert_data.get("warehouse_id")
        t = pd.Timestamp(alert_data.get("as_of_date", alert_data.get("created_at", pd.Timestamp.now())))
        cur_p = float(alert_data.get("p_stockout_14d", 0.35))
    else:
        cur_score = float(getattr(alert_data, "score", 60.0))
        cur_level = str(getattr(alert_data, "new_level", getattr(alert_data, "level", "medium")))
        cid = getattr(alert_data, "component_id", getattr(alert_data, "entity_id", None))
        wid = getattr(alert_data, "warehouse_id", None)
        t = pd.Timestamp(getattr(alert_data, "as_of_date", getattr(alert_data, "created", pd.Timestamp.now())))
        cur_p = float(getattr(alert_data, "p_stockout_14d", 0.35))

    feat = sp_row
    if feat is None and cid and wid:
        try:
            eng = eng or get_engine()
            sp_df = pd.read_sql(
                text("SELECT * FROM features.stockpoint_daily WHERE component_id=:cid AND warehouse_id=:wid AND as_of_date<=:t ORDER BY as_of_date DESC LIMIT 1"),
                eng, params={"cid": cid, "wid": wid, "t": t.date()},
            )
            if not sp_df.empty:
                feat = sp_df.iloc[0]
        except Exception:
            feat = None

    scenarios = []

    if feat is not None:
        usage = max(0.01, float(feat.get("avg_daily_usage", 10.0)))

        # Scenario 1: Expedite open inbound shipment by 5 days (reduces overdue, accelerates delivery)
        from supplypulse.risk.receipts import estimated_eta_days, outstanding_receipts
        if schedule is None and eng is not None:
            schedule = outstanding_receipts(eng, t, component_id=cid, warehouse_id=wid)
        if schedule is not None and not schedule.empty:
            lots = schedule.dropna(subset=["promised_date", "outstanding_qty"]).copy()
            if not lots.empty:
                history = pd.read_sql(text("SELECT supplier_id,delay_mean_14d FROM features.supplier_daily WHERE as_of_date=:day"),
                                      eng, params={"day": t.date()}).set_index("supplier_id")
                eta = estimated_eta_days(lots.promised_date, t, lots.supplier_id.map(history.delay_mean_14d))
                idx = eta.idxmin()
                lot = lots.loc[idx]
                extra = float(lot.outstanding_qty) if 14 < eta[idx] <= 19 else 0.0
                cf1 = feat.copy()
                cf1["inbound_14d"] += extra
                cf1["cover_after_inbound"] += extra / usage
                if extra:
                    from scipy.stats import norm
                    mean = cf1.get("dem_mean_28d")
                    sd = cf1.get("dem_std_28d")
                    mean = float(mean) if pd.notna(mean) else usage
                    sd = max(0.5, float(sd)) if pd.notna(sd) else 1.0
                    cf1["stockout_prob_14d"] = norm.sf((cf1["on_hand"] + cf1["inbound_14d"] - 14 * mean) / (sd * np.sqrt(14)))
                cf1_df = pd.DataFrame([cf1])
                cf1_p = _predict_p_stockout(cf1_df, fallback_p=cur_p)
                cf1_rule = float(stockpoint_rule_score(cf1_df).iloc[0])
                cf1_score = round(float(stockpoint_score([cf1_p], [cf1_rule]).iloc[0]), 1)
                cf1_level = str(level_of(cf1_score))

                scenarios.append({
                    "scenario": "inbound_expedite_5d",
                    "description": f"Move the next receipt on {lot.order_id} up to five days earlier",
                    "intervention": "Inbound shipment expedited by 5 days",
                    "new_score": cf1_score,
                    "new_level": cf1_level,
                    "score_reduction": round(max(0.0, cur_score - cf1_score), 1),
                    "simulated_p_stockout": round(cf1_p, 3),
                    "method": cf1_df.attrs.get("method", "heuristic"),
                    "feature_completeness": cf1_df.attrs.get("feature_completeness", 0.0),
                })

        # Scenario 2: Emergency inter-facility buffer transfer (+25% buffer stock)
        cf2 = feat.copy()
        added_stock = max(1.0, float(cf2.get("safety_stock", 100.0)) * 0.25)
        cf2["on_hand"] = float(cf2.get("on_hand", 0.0)) + added_stock
        cf2["cover_days"] = float(cf2.get("cover_days", 0.0)) + (added_stock / usage)
        cf2["inv_vs_safety"] = float(cf2["on_hand"]) / max(1.0, float(cf2.get("safety_stock", 1.0)))
        cf2["below_safety"] = 1.0 if cf2["inv_vs_safety"] < 1.0 else 0.0
        cf2["cover_after_inbound"] = float(cf2.get("cover_after_inbound", 0.0)) + (added_stock / usage)
        cf2_df = pd.DataFrame([cf2])
        cf2_p = _predict_p_stockout(cf2_df, fallback_p=max(0.03, cur_p * 0.40))
        cf2_rule = float(stockpoint_rule_score(cf2_df).iloc[0])
        cf2_score = round(float(stockpoint_score([cf2_p], [cf2_rule]).iloc[0]), 1)
        cf2_level = str(level_of(cf2_score))

        scenarios.append({
            "scenario": "buffer_stock_plus_25pct",
            "description": "Transfer 25% safety stock buffer from secondary distribution center",
            "intervention": "Inter-facility transfer of 25% buffer stock",
            "new_score": cf2_score,
            "new_level": cf2_level,
            "score_reduction": round(max(0.0, cur_score - cf2_score), 1),
            "simulated_p_stockout": round(cf2_p, 3),
            "method": cf2_df.attrs.get("method", "heuristic"),
            "feature_completeness": cf2_df.attrs.get("feature_completeness", 0.0),
        })

        # Scenario 3: Secondary supplier split allocation (reduces single-source dependency and delay)
        cf3 = feat.copy()
        cf3["sm_late_pct_30d"] = min(float(cf3.get("sm_late_pct_30d", 20.0)), 8.0)
        cf3["sm_delay_mean_14d"] = min(float(cf3.get("sm_delay_mean_14d", 5.0)), 1.5)
        cf3["single_source"] = 0.0
        cf3["n_sources"] = max(2, int(cf3.get("n_sources", 1)))
        cf3_df = pd.DataFrame([cf3])
        cf3_p = _predict_p_stockout(cf3_df, fallback_p=max(0.04, cur_p * 0.50))
        cf3_rule = float(stockpoint_rule_score(cf3_df).iloc[0])
        cf3_score = round(float(stockpoint_score([cf3_p], [cf3_rule]).iloc[0]), 1)
        cf3_level = str(level_of(cf3_score))

        scenarios.append({
            "scenario": "dual_source_split",
            "description": "Split PO allocation with contracted backup supplier to eliminate single-source risk",
            "intervention": "Dual-sourcing PO reallocation",
            "new_score": cf3_score,
            "new_level": cf3_level,
            "score_reduction": round(max(0.0, cur_score - cf3_score), 1),
            "simulated_p_stockout": round(cf3_p, 3),
            "method": cf3_df.attrs.get("method", "heuristic"),
            "feature_completeness": cf3_df.attrs.get("feature_completeness", 0.0),
        })
    for scenario in scenarios:
        scenario.setdefault("method", "heuristic")
        scenario.setdefault("feature_completeness", 0.0)
        scenario["confidence_range"] = None  # No empirical interval has been validated.
        scenario["model_version"] = None
        if scenario["method"] == "calibrated_model":
            from supplypulse.models.provenance import stockpoint_version
            scenario["model_version"] = stockpoint_version(Path(_MODEL_CACHE["directory"]))
        feature_date = feat.get("as_of_date", t) if feat is not None else None
        scenario["data_as_of"] = str(pd.Timestamp(feature_date).date()) if pd.notna(feature_date) else None
        scenario["feasibility"] = "unverified"
        scenario["constraints"] = ["Supplier qualification and capacity", "Confirmed transit and inspection time",
                                   "Donor surplus and transfer cutoff", "Minimum order quantity"]
    rec_text = ("Illustrative estimates only; heuristic results are not model predictions. "
                "No action is ranked as implementable until a planner verifies capacity, timing and cost constraints.")

    return {
        "original_score": cur_score,
        "original_level": cur_level,
        "scenarios": scenarios,
        "recommendation": rec_text,
    }

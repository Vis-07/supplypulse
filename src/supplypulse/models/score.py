"""Apply the trained models and write daily risk scores.   python -m supplypulse.models.score

Writes: serving.risk_scores_stockpoint, risk_scores_supplier, risk_scores_component, risk_scores_shipment, anomalies
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import uuid
from datetime import date
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from xgboost import XGBClassifier

from supplypulse.db import get_connection, get_engine
from supplypulse.ingestion.common import copy_df
from supplypulse.models.common import (
    MODEL_DIR,
    apply_platt_calibration,
    clf_metrics,
    resolve_first_scored_day,
    save_validation,
    split_masks,
)
from supplypulse.models.train import add_shipment_snapshot_features, shipment_frame
from supplypulse.risk import scoring as S

log = logging.getLogger("supplypulse.score")
FIRST_SCORED_DAY = 120      # earlier days lack a 90-120 day history for the baselines


class StockpointModel:
    """Load only the verified inventory predictor for receipt-time scoring."""

    def __init__(self):
        from supplypulse.models.bundles import active_directory, verify
        from supplypulse.models.provenance import stockpoint_version
        directory = active_directory(MODEL_DIR)
        if (directory / "manifest.json").exists():
            verify(directory)
        self.directory = directory
        self.version = stockpoint_version(directory)
        self.stock = self._load_xgb("stockpoint")
        self.stock_cal = joblib.load(directory / "stockpoint_calibrator.joblib")
        self.stock_feats = json.loads((directory / "stockpoint_features.json").read_text())

    def _load_xgb(self, name):
        model = XGBClassifier()
        model.load_model(self.directory / f"{name}_xgb.json")
        return model

    def p_stock(self, df):
        return self.stock_cal.predict(self.stock.predict_proba(df[self.stock_feats])[:, 1])


class Models(StockpointModel):
    """Loads every saved model once."""

    def __init__(self):
        from supplypulse.models.provenance import identity

        super().__init__()
        directory = self.directory
        self.sup_feats = json.load(open(directory / "supplier_features.json"))
        self.sup_model_type = "xgb"
        self.sup_lr_bundle = None
        self.sup = None
        self.sup_cal = None
        sup_lr_path = directory / "supplier_lr.joblib"
        sup_champ_path = directory / "supplier_champion.json"
        if sup_champ_path.exists() and sup_lr_path.exists():
            try:
                if json.load(open(sup_champ_path)).get("champion") == "logistic_regression":
                    self.sup_lr_bundle = joblib.load(sup_lr_path)
                    self.sup_model_type = "lr"
            except Exception:
                self.sup_model_type = "xgb"
        if self.sup_model_type == "xgb":
            self.sup = self._load_xgb("supplier")
            self.sup_cal = joblib.load(directory / "supplier_calibrator.joblib")

        # Shipment delay model: Load Logistic Regression champion if available, else XGBoost
        self.ship_feats = json.load(open(directory / "shipment_features.json"))
        self.ship_model_type = "xgb"
        self.ship_lr_bundle = None
        self.ship_cal = None
        self.ship = None

        lr_path = directory / "shipment_lr.joblib"
        champ_meta_path = directory / "shipment_champion.json"
        use_lr = False
        if champ_meta_path.exists():
            try:
                meta = json.load(open(champ_meta_path))
                if meta.get("champion") == "logistic_regression":
                    use_lr = True
            except Exception:
                pass
        elif lr_path.exists():
            use_lr = True

        if use_lr and lr_path.exists():
            try:
                self.ship_lr_bundle = joblib.load(lr_path)
                self.ship_model_type = "lr"
            except Exception as e:
                log.warning("Failed loading LR shipment bundle (%s); falling back to XGBoost", e)

        if self.ship_model_type == "xgb":
            self.ship = self._load_xgb("shipment")
            self.ship_cal = joblib.load(directory / "shipment_calibrator.joblib")

        a = joblib.load(directory / "anomaly_iforest.joblib")
        self.iforest, self.if_grid, self.if_feats = a["model"], a["grid"], a["features"]

        self.provenance = {
            "stockpoint": identity("stockpoint", "xgb", directory),
            "supplier": identity("supplier", self.sup_model_type, directory),
            "shipment": identity("shipment", self.ship_model_type, directory),
        }
        self.provenance["stockpoint"]["model_version"] = self.version

    def p_sup(self, df):
        if self.sup_model_type == "lr" and self.sup_lr_bundle:
            pipe = self.sup_lr_bundle["pipeline"]
            med = self.sup_lr_bundle.get("median")
            fill_map = med.to_dict() if hasattr(med, "to_dict") else dict(med or {})
            X = df[self.sup_feats].fillna(fill_map).fillna(0)
            raw_p = pipe.predict_proba(X)[:, 1]
            if "platt_coef" in self.sup_lr_bundle and "platt_intercept" in self.sup_lr_bundle:
                return apply_platt_calibration(
                    raw_p,
                    float(self.sup_lr_bundle["platt_coef"]),
                    float(self.sup_lr_bundle["platt_intercept"]),
                )
            return raw_p
        return self.sup_cal.predict(self.sup.predict_proba(df[self.sup_feats])[:, 1])
    def p_ship(self, df):
        if self.ship_model_type == "lr" and self.ship_lr_bundle:
            pipe = self.ship_lr_bundle["pipeline"]
            med = self.ship_lr_bundle.get("median")
            if med is not None:
                fill_map = med.to_dict() if hasattr(med, "to_dict") else dict(med)
                X = df[self.ship_feats].fillna(fill_map).fillna(0)
            else:
                X = df[self.ship_feats].fillna(0)
            raw_p = pipe.predict_proba(X)[:, 1]
            if "platt_coef" in self.ship_lr_bundle and "platt_intercept" in self.ship_lr_bundle:
                return apply_platt_calibration(
                    raw_p,
                    float(self.ship_lr_bundle["platt_coef"]),
                    float(self.ship_lr_bundle["platt_intercept"]),
                )
            return raw_p
        return self.ship_cal.predict(self.ship.predict_proba(df[self.ship_feats])[:, 1])

    def anomaly(self, df: pd.DataFrame) -> np.ndarray:
        raw = -self.iforest.score_samples(df[self.if_feats].fillna(df[self.if_feats].median()))
        return np.searchsorted(self.if_grid, raw) / len(self.if_grid)

    def shap_stockpoint(self, df: pd.DataFrame) -> pd.DataFrame:
        """Per-row feature contributions (log-odds) from XGBoost itself: exact tree SHAP values."""
        import xgboost as xgb
        c = self.stock.get_booster().predict(xgb.DMatrix(df[self.stock_feats]), pred_contribs=True)
        return pd.DataFrame(c[:, :-1], columns=self.stock_feats, index=df.index)


def _replace(cur, table: str, df: pd.DataFrame, cols: list[str]) -> None:
    cur.execute(f"TRUNCATE {table}")
    out = df.copy()
    for c in out.columns:
        if pd.api.types.is_datetime64_any_dtype(out[c]):
            out[c] = out[c].dt.date
    copy_df(cur, out, table, cols)


def score_open_shipments(eng, su, M, last):
    ship = shipment_frame(eng, su)
    tr = ship[ship.actual_arrival.isna()].copy()
    if not tr.empty:
        tr["as_of_date"] = last
        tr = add_shipment_snapshot_features(tr, "as_of_date")
        cur_su = su[su.as_of_date == last].set_index("supplier_id")
        for c in [c for c in M.ship_feats if c in cur_su.columns]:
            tr[c] = tr.supplier_id.map(cur_su[c])
        tr["p_delay"] = M.p_ship(tr)
        tr["overdue_days"] = tr["overdue_days_asof"]
        tr["p_delay_adj"] = np.where(
            tr.overdue_days >= 3,
            np.maximum(tr.p_delay, 0.75 + 0.25 * np.minimum(1, tr.overdue_days / 10)),
            tr.p_delay,
        )
        tr["score"] = 100 * tr.p_delay_adj
        tr["level"] = S.level_of(tr.score)
    else:
        tr = pd.DataFrame(columns=["shipment_id", "score", "level", "p_delay_adj"])

    return tr


def score_all(as_of: date | str | None = None) -> dict:
    as_of = as_of or os.getenv("PIPELINE_AS_OF_DATE")
    eng = get_engine()
    M = Models()
    sp = pd.read_sql("SELECT * FROM features.stockpoint_daily", eng, parse_dates=["as_of_date"])
    su = pd.read_sql("SELECT * FROM features.supplier_daily", eng, parse_dates=["as_of_date"])
    t0 = sp.as_of_date.min()
    first_day = resolve_first_scored_day(int((sp.as_of_date.max() - t0).days))
    sp = sp[(sp.as_of_date - t0).dt.days >= first_day].reset_index(drop=True)
    su = su[(su.as_of_date - t0).dt.days >= first_day].reset_index(drop=True)

    if as_of:
        cutoff = pd.Timestamp(as_of)
        sp = sp[sp.as_of_date <= cutoff].reset_index(drop=True)
        su = su[su.as_of_date <= cutoff].reset_index(drop=True)

    # ---- supplier-level ML + anomaly ----
    su["p_delay"] = M.p_sup(su)
    su["anomaly"] = M.anomaly(su)

    # ---- stockpoint ----
    sp["p_stockout"] = M.p_stock(sp)
    sp["rule_score"] = S.stockpoint_rule_score(sp)
    sp["score"] = S.stockpoint_score(sp.p_stockout, sp.rule_score)
    sp["level"] = S.level_of(sp.score)
    sp["tti_days"] = sp.cover_after_inbound
    an = su[["as_of_date", "supplier_id", "anomaly"]].rename(columns={"supplier_id": "primary_supplier_id"})
    sp = sp.merge(an, on=["as_of_date", "primary_supplier_id"], how="left")
    sp["anomaly_score"] = sp.anomaly.fillna(0.0)

    # ---- supplier inventory exposure: share-weighted stockpoint inventory risk of what they supply ----
    sc = pd.read_sql("SELECT supplier_id, component_id, share_pct FROM dwh.supplier_components", eng)
    s_inv = 100 * S.clip01((1.3 - sp.inv_vs_safety) / 1.3) * sp.criticality / 3.0
    tmp = sp[["as_of_date", "component_id"]].assign(exp=s_inv.to_numpy()).merge(sc, on="component_id")
    tmp["w_exp"] = tmp.exp * tmp.share_pct
    ex = tmp.groupby(["as_of_date", "supplier_id"]).agg(w=("w_exp", "sum"), s=("share_pct", "sum"))
    expo = (ex.w / ex.s).rename("inv_exposure").reset_index()
    su = su.merge(expo, on=["as_of_date", "supplier_id"], how="left")
    sub = S.supplier_subscores(su, su.inv_exposure)
    su["rule_score"] = S.supplier_rule_score(sub)
    su["score"] = S.supplier_score(su.p_delay, su.rule_score)
    su["level"] = S.level_of(su.score)
    for k in sub.columns:
        su[f"{k}_sub"] = sub[k].round(1)

    # ---- component level = worst warehouse of that component ----
    idx = sp.groupby(["component_id", "as_of_date"]).score.idxmax()
    comp = sp.loc[idx.to_numpy()][["component_id", "as_of_date", "score", "level", "p_stockout", "warehouse_id",
                                   "primary_supplier_id"]].copy()
    comp["tti_days"] = sp.groupby(["component_id", "as_of_date"]).tti_days.min().reindex(
        pd.MultiIndex.from_frame(comp[["component_id", "as_of_date"]])).to_numpy()

    # ---- in-transit shipments at the last day ----
    last = su.as_of_date.max()
    tr = score_open_shipments(eng, su, M, last)

    # ---- how good is the combined score? (test period, against real outcomes) ----
    d = sp[sp.y_stockout_14d.notna()]
    m = split_masks(d.as_of_date, t0)["test"]
    te = d[m]
    ew = te.below_safety == 0
    metrics = {}
    if not te.empty:
        metrics["stockpoint_test"] = {
            "rule_only": clf_metrics(te.y_stockout_14d, te.rule_score / 100),
            "ml_only": clf_metrics(te.y_stockout_14d, te.p_stockout),
            "combined_score": clf_metrics(te.y_stockout_14d, te.score / 100),
            "combined_score_early_warning": clf_metrics(te.y_stockout_14d[ew], te.score[ew] / 100) if ew.any() else None,
        }
        metrics["level_share_test"] = te.level.value_counts(normalize=True).round(4).to_dict()
        metrics["stockout_rate_by_level_test"] = te.groupby("level").y_stockout_14d.mean().round(4).to_dict()
    ds = su[su.y_sup_delay_14d.notna()]
    ts = ds[split_masks(ds.as_of_date, t0)["test"]]
    if not ts.empty:
        metrics["supplier_test"] = {
            "rule_only": clf_metrics(ts.y_sup_delay_14d, ts.rule_score / 100),
            "ml_only": clf_metrics(ts.y_sup_delay_14d, ts.p_delay),
            "combined_score": clf_metrics(ts.y_sup_delay_14d, ts.score / 100),
        }
    if metrics:
        save_validation("risk_scores", metrics)

    stock_version = M.provenance["stockpoint"]["model_version"]

    run_id = uuid.uuid4().hex
    input_fingerprints = {name: {"rows": len(frame), "sha256": hashlib.sha256(
        pd.util.hash_pandas_object(frame, index=True).values.tobytes()).hexdigest()}
        for name, frame in (("stockpoints", sp), ("suppliers", su), ("shipments", tr))}
    # ---- write ----
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("INSERT INTO serving.scoring_runs(run_id,model_versions,input_fingerprints,code_sha256) "
                        "VALUES (%s,%s::jsonb,%s::jsonb,%s)",
                        (run_id, json.dumps({k: v["model_version"] for k, v in M.provenance.items()}),
                         json.dumps(input_fingerprints), hashlib.sha256(Path(__file__).read_bytes()).hexdigest()))
            for metadata in M.provenance.values():
                cur.execute("INSERT INTO serving.model_score_provenance(model_version,metadata) VALUES (%s,%s::jsonb) "
                            "ON CONFLICT(model_version) DO NOTHING",
                            (metadata["model_version"], json.dumps(metadata)))
            _replace(cur, "serving.risk_scores_stockpoint",
                     sp.assign(p_stockout_14d=sp.p_stockout, model_version=stock_version)[
                         ["component_id", "warehouse_id", "as_of_date", "p_stockout_14d", "rule_score",
                          "anomaly_score", "score", "level", "cover_days", "tti_days", "primary_supplier_id",
                          "model_version"]],
                     ["component_id", "warehouse_id", "as_of_date", "p_stockout_14d", "rule_score",
                      "anomaly_score", "score", "level", "cover_days", "tti_days", "primary_supplier_id",
                      "model_version"])
            # Preserve only predictions made for the live scoring date, never backfill
            # historical in-sample scores as if they had been issued before outcomes.
            cur.execute("""INSERT INTO serving.prediction_history
                (component_id, warehouse_id, as_of_date, model_version, probability)
                SELECT component_id, warehouse_id, as_of_date, model_version, p_stockout_14d
                FROM serving.risk_scores_stockpoint WHERE as_of_date = CURRENT_DATE
                ON CONFLICT DO NOTHING""")
            su_out = su.assign(ml_disruption_prob=su.p_delay, anomaly_score=su.anomaly, model_version=M.provenance["supplier"]["model_version"])
            su_out = su_out.rename(columns={"inventory_sub": "inventory_sub"})
            cols = ["supplier_id", "as_of_date", "score", "level", "reliability_sub", "leadtime_sub",
                    "inventory_sub", "financial_sub", "weather_sub", "country_sub", "event_sub",
                    "dependency_sub", "port_sub", "rule_score", "ml_disruption_prob", "anomaly_score",
                    "model_version"]
            _replace(cur, "serving.risk_scores_supplier", su_out, cols)
            comp_out = comp.assign(ml_disruption_prob=comp.p_stockout, model_version=stock_version,
                                   stockout_date=None)
            _replace(cur, "serving.risk_scores_component", comp_out,
                     ["component_id", "as_of_date", "score", "level", "tti_days", "stockout_date",
                      "ml_disruption_prob", "model_version"])
            sh = tr.assign(as_of_date=last, delay_prob=tr.p_delay_adj, model_version=M.provenance["shipment"]["model_version"])
            _replace(cur, "serving.risk_scores_shipment", sh,
                     ["shipment_id", "as_of_date", "score", "level", "delay_prob", "model_version"])
            an_out = su[["as_of_date", "supplier_id", "anomaly"]].assign(
                entity_type="supplier", is_anomaly=lambda x: x.anomaly >= 0.98, top_feature=None)
            an_out = an_out.rename(columns={"supplier_id": "entity_id", "anomaly": "anomaly_score"})
            _replace(cur, "serving.anomalies", an_out,
                     ["entity_type", "entity_id", "as_of_date", "anomaly_score", "is_anomaly", "top_feature"])
            for table in ("risk_scores_supplier", "risk_scores_stockpoint", "risk_scores_component", "risk_scores_shipment"):
                cur.execute(f"UPDATE serving.{table} SET scoring_run_id=%s", (run_id,))
        conn.commit()
    finally:
        conn.close()
    metrics["rows"] = dict(stockpoint=len(sp), supplier=len(su), component=len(comp), shipments=len(tr))
    return metrics


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    print(json.dumps(score_all(), indent=1, default=str))

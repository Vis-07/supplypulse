"""Regression tests verifying reviewer audit fixes across calibration, validation, security, alerts, and docs sync."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from supplypulse.models.advanced_validation import rolling_origin_evaluation
from supplypulse.models.common import apply_platt_calibration, clf_metrics, compute_ece_and_reliability
from supplypulse.models.train import fit_lr_bundle
from supplypulse.risk.alerts import coalesce_alert_episodes


def test_ece_and_reliability_curve():
    y = np.array([0, 0, 0, 0, 1, 0, 1, 1, 1, 1], dtype=float)
    p = np.array([0.05, 0.1, 0.15, 0.18, 0.25, 0.4, 0.65, 0.8, 0.9, 0.95], dtype=float)
    res = compute_ece_and_reliability(y, p, n_bins=5)
    assert res["ece"] is not None
    assert 0.0 <= res["ece"] <= 1.0
    assert len(res["bins"]) >= 3

    m = clf_metrics(y, p)
    assert "brier" in m
    assert "ece" in m
    assert m["ece"] == res["ece"]


def test_lr_platt_calibration_improves_brier():
    rng = np.random.default_rng(7)
    n = 1500
    x1 = rng.normal(0, 1, n)
    x2 = rng.normal(0, 1, n)
    logits = -3.0 + 1.2 * x1 - 0.8 * x2
    probs_true = 1.0 / (1.0 + np.exp(-logits))
    y = (rng.uniform(0, 1, n) < probs_true).astype(int)
    df = pd.DataFrame({"x1": x1, "x2": x2, "y": y})
    tr, va, te = df.iloc[:800], df.iloc[800:1150], df.iloc[1150:]

    _, _, coef, intercept, _, te_cal = fit_lr_bundle(tr, va, te, ["x1", "x2"], "y")
    pipe, _, _, _, _, te_raw = fit_lr_bundle(tr, None, te, ["x1", "x2"], "y")
    assert coef > 0
    assert isinstance(intercept, float)
    # Calibrated probabilities must have dramatically lower Brier on imbalanced ~6% data than class_weight="balanced" raw
    brier_raw = clf_metrics(te["y"], te_raw)["brier"]
    brier_cal = clf_metrics(te["y"], te_cal)["brier"]
    assert brier_cal < brier_raw
    assert brier_cal < 0.10


def test_rolling_origin_produces_five_splits():
    rng = np.random.default_rng(11)
    dates = pd.date_range("2025-01-01", periods=540, freq="D")
    records = []
    for d in dates:
        for e in range(4):
            f1 = float(rng.normal())
            prob = 1.0 / (1.0 + np.exp(-(1.2 * f1 - 1.5)))
            records.append({
                "as_of_date": d,
                "component_id": f"C_{e}",
                "f1": f1,
                "y_stockout_14d": int(rng.uniform() < prob),
            })
    df = pd.DataFrame(records)
    ro = rolling_origin_evaluation(df, feature_cols=["f1"], n_splits=5, gap_days=14, test_window_days=30)
    assert ro["status"] == "success"
    assert len(ro["splits"]) == 5


def test_coalesce_supplier_alert_episodes():
    alerts = pd.DataFrame([
        {
            "supplier_id": "S001", "created": pd.Timestamp("2026-06-01"),
            "resolved": pd.Timestamp("2026-06-05"), "score": 62.0,
            "new_level": "high", "priority": 40.0, "signals": "leadtime,ml",
        },
        {
            "supplier_id": "S001", "created": pd.Timestamp("2026-06-12"),
            "resolved": pd.Timestamp("2026-06-18"), "score": 78.0,
            "new_level": "critical", "priority": 55.0, "signals": "leadtime,external",
        },
        {
            "supplier_id": "S001", "created": pd.Timestamp("2026-08-01"),
            "resolved": pd.NaT, "score": 54.0,
            "new_level": "medium", "priority": 30.0, "signals": "reliability",
        },
    ])
    ep = coalesce_alert_episodes(alerts, entity="supplier_id", merge_gap_days=14)
    assert len(ep) == 2
    assert ep.iloc[0]["created"] == pd.Timestamp("2026-06-01")
    assert ep.iloc[0]["resolved"] == pd.Timestamp("2026-06-18")
    assert ep.iloc[0]["score"] == 78.0
    assert ep.iloc[0]["new_level"] == "critical"
    assert "external" in ep.iloc[0]["signals"] and "ml" in ep.iloc[0]["signals"]
    assert int(ep.iloc[0]["coalesced_count"]) == 2
    assert pd.isna(ep.iloc[1]["resolved"])
    issued = coalesce_alert_episodes(alerts, issuance_snapshot=True)
    assert issued.iloc[0][["score", "new_level", "signals"]].tolist() == [62., "high", "leadtime,ml"]
    assert issued.iloc[0].resolved == ep.iloc[0].resolved


def test_login_rate_limiter_lockout_and_no_enumeration(monkeypatch):
    from fastapi import HTTPException

    import supplypulse.api.main as api_main
    from supplypulse.api.main import LoginRequest, login, reset_login_rate_limiter

    reset_login_rate_limiter()
    users = {
        "alice": {"role": "planner", "department": "Ops", "cred_hash": api_main.hash_password("Correct#Pass2026!")},
    }
    monkeypatch.setenv("SUPPLYPULSE_USERS_JSON", json.dumps(users))

    try:
        # Unknown user vs wrong password return identical detail
        with pytest.raises(HTTPException) as unk_exc:
            login(LoginRequest(username="unknown_user_x", password="bad"))
        assert unk_exc.value.status_code == 401
        assert unk_exc.value.detail == "Invalid credentials."

        for attempt in range(4):
            with pytest.raises(HTTPException) as bad_exc:
                login(LoginRequest(username="alice", password=f"wrong_{attempt}"))
            assert bad_exc.value.status_code == 401
            assert bad_exc.value.detail == unk_exc.value.detail

        # 5th failed attempt locks account and raises 429
        with pytest.raises(HTTPException) as lock_exc:
            login(LoginRequest(username="alice", password="wrong_5"))
        assert lock_exc.value.status_code == 429

        # Even valid password rejected during temporary lockout window
        with pytest.raises(HTTPException) as blocked_exc:
            login(LoginRequest(username="alice", password="Correct#Pass2026!"))
        assert blocked_exc.value.status_code == 429
    finally:
        reset_login_rate_limiter()


def test_demo_creds_hidden_unless_allow_demo_auth(monkeypatch):
    from supplypulse.dashboard.public_pages import page_login

    monkeypatch.setenv("ENVIRONMENT", "demo")
    monkeypatch.setenv("ALLOW_DEMO_AUTH", "false")
    rendered_hidden = str(page_login())
    assert "PlannerPass!2026" not in rendered_hidden
    assert "AdminPass!2026" not in rendered_hidden

    monkeypatch.setenv("ALLOW_DEMO_AUTH", "true")
    rendered_shown = str(page_login())
    assert "PlannerPass!2026" in rendered_shown


def test_sync_all_docs_parity(tmp_path):
    from supplypulse.doc_sync import sync_all_docs

    repo_root = Path(__file__).resolve().parents[1]
    shutil.copy(repo_root / "README.md", tmp_path / "README.md")
    (tmp_path / "docs").mkdir()
    shutil.copy(repo_root / "docs" / "DEMO_SCRIPT.md", tmp_path / "docs" / "DEMO_SCRIPT.md")

    fake_summary = {
        "tests_count": 199,
        "stockpoint_model": {
            "n_test": 12345,
            "test_prevalence": 0.111,
            "xgboost_calibrated_roc_auc": 0.955,
            "xgboost_calibrated_pr_auc": 0.711,
            "xgboost_calibrated_ece": 0.0042,
            "cluster_bootstrap_ci": {"roc_auc": {"mean": 0.955, "ci_lower": 0.945, "ci_upper": 0.965}},
            "early_warning_cluster_bootstrap_ci": {"roc_auc": {"mean": 0.941, "ci_lower": 0.931, "ci_upper": 0.951}},
            "early_warning_subset": {"n": 9999, "prevalence": 0.041, "roc_auc": 0.941, "pr_auc": 0.391, "precision_at_top5pct": 0.395},
        },
        "rolling_origin_evaluation": {"n_splits": 5, "mean_roc_auc": 0.951, "std_roc_auc": 0.012},
        "supplier_model": {"champion": "xgboost_calibrated", "champion_roc_auc": 0.785, "early_warning_subset": {"roc_auc": 0.712}},
        "shipment_model": {
            "champion": "logistic_regression", "n_test": 8000, "test_prevalence": 0.62,
            "champion_roc_auc": 0.791, "champion_pr_auc": 0.881,
            "xgboost_calibrated_roc_auc": 0.775, "xgboost_calibrated_pr_auc": 0.865,
            "early_warning_before_promised": {"n": 6500, "champion_roc_auc": 0.722, "champion_pr_auc": 0.761},
            "fixed_dispatch_plus2d": {"n_shipments": 1200, "logistic_regression_roc_auc": 0.715, "logistic_regression_pr_auc": 0.625},
        },
        "olist_order_placement": {"n_test": 14471, "test_prevalence": 0.043, "logistic_regression_roc_auc": 0.651, "logistic_regression_pr_auc": 0.071, "xgboost_roc_auc": 0.622, "xgboost_pr_auc": 0.062, "distance_only_roc_auc": 0.617},
        "olist_carrier_handover": {"logistic_regression_roc_auc": 0.819, "xgboost_roc_auc": 0.808},
        "dataco_late_delivery": {"n_test": 27078, "test_prevalence": 0.55, "xgboost_roc_auc": 0.762, "xgboost_pr_auc": 0.817},
        "olist_real_seller_scorecard": {"total_sellers_evaluated": 1864, "low_avg_late_rate_pct": 6.1, "critical_avg_late_rate_pct": 48.9},
        "forecasting": {"components_tested": 180, "ensemble_wape": 0.184, "ensemble_pi_coverage_80pct": 0.792, "seasonal_naive_wape": 0.186, "prophet_wape": 0.197, "global_gb_wape": 0.174, "engine_note": "Prophet fitted via Stan"},
        "component_alerts_test": {"recall": 0.84, "precision": 0.675, "median_lead_days": 4.0},
        "supplier_alerts": {"steady_state_precision": "22.0%", "actionable_steady_state_precision": "25.0%", "disruption_window_precision": "35.0%", "detection_rate_val_test": "80.0%", "detection_rate_all_periods": "65.0%", "false_alert_rate": "0.02 alerts/supplier/week", "multi_seed_detection_rate": "67.3% ± 12.3%"},
    }
    (tmp_path / "docs" / "software_verification.json").write_text(
        '{"run_date":"2026-11-28","passed":212,"failed":0,"skipped":0}', encoding="utf-8")
    sync_all_docs(fake_summary, repo_root=tmp_path)
    synced_readme = (tmp_path / "README.md").read_text(encoding="utf-8")
    synced_demo = (tmp_path / "docs" / "DEMO_SCRIPT.md").read_text(encoding="utf-8")
    assert "212 passed" in synced_readme
    assert "199 test functions" not in synced_readme
    assert "12,345" in synced_readme
    assert "0.722 Pre-Due In-Transit ROC-AUC" in synced_demo
    assert "0.651 ROC-AUC" in synced_demo


def test_platt_application_bounds():
    p = apply_platt_calibration(np.array([0.0, 0.25, 0.5, 0.75, 1.0]), coef=1.5, intercept=-1.0)
    assert np.all((p > 0.0) & (p < 1.0))
    assert np.all(np.diff(p) > 0)


def test_root_routes_removed_and_snooze_bulk_ack_work(db_ready):
    from fastapi.testclient import TestClient

    from supplypulse.api.main import app
    from supplypulse.auth import create_access_token

    client = TestClient(app)
    assert client.get("/health").status_code == 200
    # Unversioned duplicate endpoints are removed
    assert client.get("/overview").status_code == 404
    assert client.get("/suppliers").status_code == 404

    hdrs = {"Authorization": f"Bearer {create_access_token('audit_tester', 'manager')}"}
    ov = client.get("/v1/overview", headers=hdrs)
    assert ov.status_code == 200
    ov_json = ov.json()
    for field in ("open_alerts", "acknowledged_alerts", "snoozed_alerts", "active_unresolved_alerts"):
        assert field in ov_json
    assert ov_json["active_unresolved_alerts"] == ov_json["open_alerts"] + ov_json["acknowledged_alerts"]

    alerts_res = client.get("/v1/alerts?status=open&limit=2", headers=hdrs)
    assert alerts_res.status_code == 200
    rows = alerts_res.json().get("alerts", [])
    if rows:
        from supplypulse.db import get_connection
        touched = [r["alert_id"] for r in rows]
        try:
            aid = rows[0]["alert_id"]
            # Snooze endpoint works with confirm=True and writes snoozed status
            sn_res = client.post(f"/v1/alerts/{aid}/snooze", json={"confirm": True, "snooze_days": 7, "note": "test snooze"}, headers=hdrs)
            assert sn_res.status_code == 200
            assert sn_res.json()["status"] == "snoozed"
            assert sn_res.json()["snooze_days"] == 7

            # Bulk-acknowledge works cleanly on list input
            if len(rows) > 1:
                aid2 = rows[1]["alert_id"]
                bk_res = client.post("/v1/alerts/bulk-acknowledge", json={"confirm": True, "alert_ids": [aid2], "note": "test bulk ack"}, headers=hdrs)
                assert bk_res.status_code == 200
                assert bk_res.json()["acknowledged_count"] >= 0
        finally:
            conn = get_connection()
            try:
                with conn.cursor() as cur:
                    cur.execute("UPDATE serving.alerts SET status='open', snoozed_until=NULL WHERE alert_id = ANY(%s)", (touched,))
                conn.commit()
            finally:
                conn.close()

"""Synchronize README.md and docs/DEMO_SCRIPT.md benchmark sections from docs/validation_summary.json."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]


def _f3(val: Any) -> str:
    return f"{float(val):.3f}" if val is not None else "n/a"


def _f4(val: Any) -> str:
    return f"{float(val):.4f}" if val is not None else "n/a"


def _pct(val: Any) -> str:
    return f"{float(val):.1%}" if val is not None else "n/a"


def _int_comma(val: Any) -> str:
    return f"{int(val):,}" if val is not None else "n/a"


def _replace_marker_block(text: str, marker_name: str, body: str) -> str:
    begin = f"<!-- BEGIN AUTO_METRICS:{marker_name} -->"
    end = f"<!-- END AUTO_METRICS:{marker_name} -->"
    pattern = re.compile(re.escape(begin) + r".*?" + re.escape(end), flags=re.DOTALL)
    replacement = f"{begin}\n{body.rstrip()}\n{end}"
    if pattern.search(text):
        return pattern.sub(lambda _m: replacement, text)
    return text


def render_readme_ml_block(s: dict[str, Any]) -> str:
    st = s.get("stockpoint_model") or {}
    st_ew = st.get("early_warning_subset") or {}
    st_ew_ci = st.get("early_warning_cluster_bootstrap_ci") or {}
    st_ci = st.get("cluster_bootstrap_ci") or {}
    abl_ms = st.get("ablation_multi_seed") or {}
    d2 = (abl_ms.get("paired_deltas") or {}).get("step_2") or {}

    su = s.get("supplier_model") or {}
    su_ew = su.get("early_warning_subset") or {}

    sh = s.get("shipment_model") or {}
    sh_ew = sh.get("early_warning_before_promised") or {}
    sh_d2 = sh.get("fixed_dispatch_plus2d") or {}

    op = s.get("olist_order_placement") or {}
    ch = s.get("olist_carrier_handover") or {}
    dc = s.get("dataco_late_delivery") or {}
    ol_sc = s.get("olist_real_seller_scorecard") or {}

    fc = s.get("forecasting") or {}
    ca = s.get("component_alerts_test") or {}
    sa = s.get("supplier_alerts") or {}
    ro = s.get("rolling_origin_evaluation") or {}

    st_roc = st.get("xgboost_calibrated_roc_auc")
    st_pr = st.get("xgboost_calibrated_pr_auc")
    st_ece = st.get("xgboost_calibrated_ece")
    st_ci_roc = st_ci.get("roc_auc") or {}
    st_ew_ci_roc = st_ew_ci.get("roc_auc") or {}

    champ_sh = sh.get("champion") or "logistic_regression"
    champ_label = "Logistic Regression (Platt-calibrated)" if champ_sh == "logistic_regression" else "XGBoost (calibrated)"

    abl_note = ""
    if abl_ms.get("stages"):
        st2 = abl_ms["stages"].get("2. + supplier behaviour (no external data)") or {}
        st3 = abl_ms["stages"].get("3. + external data (weather, ports, news, country)") or {}
        abl_note = (
            f"Five-seed ablation confirms local inventory dominates predictive accuracy "
            f"(`{st2.get('all_roc_mean', 0):.4f}` $\\rightarrow$ `{st3.get('all_roc_mean', 0):.4f}` ROC-AUC; "
            f"+external paired ΔROC `{d2.get('all_roc_delta_mean', 0):+.4f} ± {d2.get('all_roc_delta_std', 0):.4f}`, "
            f"early-warning ΔPR `{d2.get('ew_pr_delta_mean', 0):+.4f} ± {d2.get('ew_pr_delta_std', 0):.4f}`), "
            "while external feeds supply route-level evidence."
        )
    else:
        abl_note = "Ablation confirms local inventory dynamics drive baseline AUC while weather, port, and event feeds supply root-cause evidence."

    ro_splits = ro.get("n_splits", 0)
    ro_txt = (
        f"; {ro_splits}-split rolling-origin CV achieves **{_f3(ro.get('mean_roc_auc'))} ± {_f3(ro.get('std_roc_auc'))}** ROC-AUC"
        if ro_splits else ""
    )

    sh_d2_roc = _f3(sh_d2.get("logistic_regression_roc_auc") if champ_sh == "logistic_regression" else sh_d2.get("xgboost_calibrated_roc_auc"))
    sh_d2_pr = _f3(sh_d2.get("logistic_regression_pr_auc") if champ_sh == "logistic_regression" else sh_d2.get("xgboost_calibrated_pr_auc"))

    return (
        f"- **Early-Warning Stockout Classifier (Primary Synthetic Cohort)**: Across test rows NOT yet below safety stock "
        f"(N = {_int_comma(st_ew.get('n'))}, prevalence {_pct(st_ew.get('prevalence'))}), calibrated XGBoost achieves "
        f"**{_f3(st_ew.get('roc_auc'))} ROC-AUC** (cluster bootstrap `{_f3(st_ew_ci_roc.get('mean'))}` 95% CI "
        f"`[{_f3(st_ew_ci_roc.get('ci_lower'))}, {_f3(st_ew_ci_roc.get('ci_upper'))}]`), **{_f3(st_ew.get('pr_auc'))} PR-AUC**, "
        f"and **{_f3(st_ew.get('precision_at_top5pct'))} Precision@Top-5%**, compared against the analytical statistical stockout baseline "
        f"(Full holdout cohort N = {_int_comma(st.get('n_test'))}, prevalence {_pct(st.get('test_prevalence'))}: "
        f"**{_f3(st_roc)} ROC-AUC**, 95% CI `[{_f3(st_ci_roc.get('ci_lower'))}, {_f3(st_ci_roc.get('ci_upper'))}]`, "
        f"**{_f3(st_pr)} PR-AUC**, ECE `{_f4(st_ece)}`{ro_txt}).\n"
        f"- **External Data Contextual Role (5-Seed Ablation)**: {abl_note}\n"
        f"- **Supplier Delay Model (`{su.get('champion', 'xgboost_calibrated')}`)**: Achieves **{_f3(su.get('champion_roc_auc'))} ROC-AUC** "
        f"(early-warning non-degraded supplier subset ROC-AUC **{_f3(su_ew.get('roc_auc'))}**).\n"
        f"- **Zero-Leakage Real-World Logistics Benchmarks (Lead Benchmarks)**:\n"
        f"  - **Olist Order-Placement Benchmark (`olist_order_placement_late_delivery`)**: Inherently weak signal prior to dispatch "
        f"(strictly zero post-placement leakage across expanded prior-count, cross-state, weight, and item-value features; "
        f"test prevalence **{_pct(op.get('test_prevalence'))}**, N = {_int_comma(op.get('n_test'))}). "
        f"Logistic Regression achieves **{_f3(op.get('logistic_regression_roc_auc'))} ROC-AUC / {_f3(op.get('logistic_regression_pr_auc'))} PR-AUC** "
        f"and XGBoost achieves **{_f3(op.get('xgboost_roc_auc'))} ROC-AUC / {_f3(op.get('xgboost_pr_auc'))} PR-AUC** "
        f"(distance-only baseline: **{_f3(op.get('distance_only_roc_auc'))} ROC-AUC**).\n"
        f"  - **Olist Carrier-Handover Benchmark (`olist_carrier_handover_late_delivery`)**: Adding dispatch handover lags lifts performance to "
        f"**{_f3(ch.get('logistic_regression_roc_auc'))} ROC-AUC** (Logistic Regression) and **{_f3(ch.get('xgboost_roc_auc'))} ROC-AUC** (XGBoost).\n"
        f"  - **DataCo Benchmark (`dataco_late_delivery`)**: **{_f3(dc.get('xgboost_roc_auc'))} ROC-AUC** and "
        f"**{_f3(dc.get('xgboost_pr_auc'))} PR-AUC** on {_int_comma(dc.get('n_test'))} test shipments (prevalence {_pct(dc.get('test_prevalence'))}).\n"
        f"  - **In-Transit Shipment Delay Champion ({champ_label})**: Trained on historical in-transit snapshots with right-censoring awareness; "
        f"on the primary **Pre-Due Early-Warning Subset** (N = {_int_comma(sh_ew.get('n'))} snapshots) achieves "
        f"**{_f3(sh_ew.get('champion_roc_auc'))} ROC-AUC / {_f3(sh_ew.get('champion_pr_auc'))} PR-AUC**, and on **Day +2 Fixed Dispatch** "
        f"(N = {_int_comma(sh_d2.get('n_shipments'))} unique shipments) achieves **{sh_d2_roc} ROC-AUC / {sh_d2_pr} PR-AUC** "
        f"(Full snapshot cohort N = {_int_comma(sh.get('n_test'))}, inflated multi-day snapshot prevalence {_pct(sh.get('test_prevalence'))}: "
        f"**{_f3(sh.get('champion_roc_auc'))} ROC-AUC**, **{_f3(sh.get('champion_pr_auc'))} PR-AUC** vs XGBoost calibrated "
        f"**{_f3(sh.get('xgboost_calibrated_roc_auc'))} ROC-AUC / {_f3(sh.get('xgboost_calibrated_pr_auc'))} PR-AUC**).\n"
        f"  - **Empirical Seller Scoring (Descriptive Monotonicity Check)**: Evaluated across {_int_comma(ol_sc.get('total_sellers_evaluated'))} "
        f"active Olist sellers ($\\ge 5$ orders) showing late-rate stratification from **{ol_sc.get('low_avg_late_rate_pct')}%** (Low) to "
        f"**{ol_sc.get('critical_avg_late_rate_pct')}%** (Critical).\n"
        f"- **Alert Engine Quality (High Recall, Low Steady-State Precision, Cost-Tunable)**: Coalesced consecutive supplier disruption episodes tuned on explicit INR operational costs. "
        f"Component stockout alerts achieve **{_pct(ca.get('recall'))} recall** and **{_pct(ca.get('precision'))} precision** "
        f"(median **{ca.get('median_lead_days')}d** advance notice). Supplier disruption episodes achieve **{sa.get('steady_state_precision')} steady-state precision** "
        f"(**{sa.get('actionable_steady_state_precision')} actionable**, **{sa.get('disruption_window_precision')} inside active windows**) "
        f"and **{sa.get('detection_rate_all_periods')} full-horizon event detection** (val+test small-sample slice: {sa.get('detection_rate_val_test')}; "
        f"**{sa.get('false_alert_rate')}**), with 5-seed robustness check at **{sa.get('multi_seed_detection_rate')}**.\n"
        f"- **Demand Forecasting (All Components Evaluated)**: Across all **{_int_comma(fc.get('components_tested'))}** active components, "
        f"serving-routed TSB+ensemble achieves **{_f3(fc.get('ensemble_wape'))} WAPE** (empirical 80% PI coverage **{_pct(fc.get('ensemble_pi_coverage_80pct'))}**), "
        f"tying seasonal naive (**{_f3(fc.get('seasonal_naive_wape'))} WAPE**), while standalone Prophet (**{_f3(fc.get('prophet_wape'))} WAPE**) adds no lift; "
        f"shadow-benchmarked Global HistGB achieves **{_f3(fc.get('global_gb_wape'))} WAPE** ({fc.get('engine_note', 'TSB routing active')}).\n"
    )


def render_demo_header_block(s: dict[str, Any]) -> str:
    st = s.get("stockpoint_model") or {}
    st_ew = st.get("early_warning_subset") or {}
    sh = s.get("shipment_model") or {}
    sh_ew = sh.get("early_warning_before_promised") or {}
    return (
        f"- Historical stockpoint and shipment cohorts recorded **{_f3(st_ew.get('roc_auc'))} Early-Warning ROC-AUC** "
        f"(`{_f3(st.get('xgboost_calibrated_roc_auc'))}` calibrated holdout ROC-AUC across {_int_comma(st.get('n_test'))} stockpoint test rows) "
        f"and **{_f3(sh_ew.get('champion_roc_auc'))} Pre-Due In-Transit ROC-AUC** (`{_f3(sh.get('champion_roc_auc'))}` full snapshot ROC-AUC, `{sh.get('champion')}` champion)."
    )


def render_demo_benchmarks_block(s: dict[str, Any]) -> str:
    op = s.get("olist_order_placement") or {}
    ch = s.get("olist_carrier_handover") or {}
    dc = s.get("dataco_late_delivery") or {}
    ol_sc = s.get("olist_real_seller_scorecard") or {}
    sh = s.get("shipment_model") or {}
    sh_ew = sh.get("early_warning_before_promised") or {}
    return (
        f"Historical public benchmarks and synthetic shipment evaluation\n\n"
        f"   - **Olist Order-Placement Benchmark (Weak Pre-Dispatch Signal)**: **{_f3(op.get('logistic_regression_roc_auc'))} ROC-AUC** "
        f"(Logistic Regression, {_pct(op.get('test_prevalence'))} prevalence on {_int_comma(op.get('n_test'))} test orders); "
        f"post-handover reaches **{_f3(ch.get('logistic_regression_roc_auc'))} ROC-AUC**; {_int_comma(ol_sc.get('total_sellers_evaluated'))} active sellers "
        f"show monotonic late-rate stratification (**{ol_sc.get('low_avg_late_rate_pct')}% to {ol_sc.get('critical_avg_late_rate_pct')}%**).\n"
        f"   - **DataCo Global Benchmark**: **{_f3(dc.get('xgboost_roc_auc'))} ROC-AUC / {_f3(dc.get('xgboost_pr_auc'))} PR-AUC** "
        f"on {_int_comma(dc.get('n_test'))} test shipments.\n"
        f"   - **In-Transit Shipment Delay Champion (`{sh.get('champion')}`)**: **{_f3(sh_ew.get('champion_roc_auc'))} ROC-AUC / {_f3(sh_ew.get('champion_pr_auc'))} PR-AUC** "
        f"on {_int_comma(sh_ew.get('n'))} pre-due early-warning snapshots (**{_f3(sh.get('champion_roc_auc'))} ROC-AUC / {_f3(sh.get('champion_pr_auc'))} PR-AUC** "
        f"across all {_int_comma(sh.get('n_test'))} snapshots)."
    )


def sync_all_docs(summary: dict[str, Any] | None = None, repo_root: Path = REPO_ROOT) -> list[str]:
    """Update README.md and docs/DEMO_SCRIPT.md from summary dict or docs/validation_summary.json."""
    if summary is None:
        summary_path = repo_root / "docs" / "validation_summary.json"
        if not summary_path.exists():
            raise FileNotFoundError(f"Missing single source of truth: {summary_path}")
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        corrected = summary_path.with_name("olist_seller_scorecard.json")
        if corrected.is_file():
            summary["olist_real_seller_scorecard"] = json.loads(corrected.read_text(encoding="utf-8"))

    updated: list[str] = []

    readme_path = repo_root / "README.md"
    if readme_path.exists():
        readme_text = readme_path.read_text(encoding="utf-8")
        new_readme = _replace_marker_block(readme_text, "README_ML", render_readme_ml_block(summary))
        verification_path = repo_root / "docs" / "software_verification.json"
        tests_body = "Run the automated test suite with PostgreSQL enabled."
        if verification_path.is_file():
            verification = json.loads(verification_path.read_text(encoding="utf-8"))
            tests_body += (
                f" The recorded run on {verification['run_date']} had **{verification['passed']} passed**, "
                f"{verification['failed']} failed and {verification['skipped']} skipped. "
                "See [software verification](docs/software_verification.json) for the environment and tested revision."
            )
        new_readme = _replace_marker_block(new_readme, "README_TESTS", tests_body)
        if new_readme != readme_text:
            readme_path.write_text(new_readme, encoding="utf-8")
            updated.append(str(readme_path))

    demo_path = repo_root / "docs" / "DEMO_SCRIPT.md"
    if demo_path.exists():
        demo_text = demo_path.read_text(encoding="utf-8")
        new_demo = _replace_marker_block(demo_text, "DEMO_HEADER", render_demo_header_block(summary))
        new_demo = _replace_marker_block(new_demo, "DEMO_BENCHMARKS", render_demo_benchmarks_block(summary))
        if new_demo != demo_text:
            demo_path.write_text(new_demo, encoding="utf-8")
            updated.append(str(demo_path))

    return updated


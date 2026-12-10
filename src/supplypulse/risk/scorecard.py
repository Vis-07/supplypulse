"""Supplier Scorecard KPIs and Portfolio Concentration Analytics.

Computes:
1. OTIF % (On-Time In-Full)
2. Lead-Time Variability (Coefficient of Variation: CV = std / mean)
3. Single-Source Share (% of components where supplier is sole source)
4. Portfolio Concentration: Herfindahl-Hirschman Index (HHI = sum(s_i^2))
5. Country Exposure: Share of spend per country
6. Spend at Risk: Total purchase order spend tied to High and Critical risk suppliers
"""
from __future__ import annotations

import logging
from typing import Any

import numpy as np
import pandas as pd

from supplypulse.db import get_engine

log = logging.getLogger("supplypulse.scorecard")


def compute_supplier_scorecard(eng=None) -> dict[str, Any]:
    """Calculate executive scorecard KPIs across all suppliers."""
    eng = eng or get_engine()

    try:
        # Load suppliers and components
        su_df = pd.read_sql(
            """
            SELECT s.supplier_id, s.supplier_name, s.country_iso3, s.tier, s.category,
                   s.financial_health_score, r.score, r.level, r.reliability_sub,
                   r.leadtime_sub, r.otif_30d, r.late_pct_30d, r.lt_cv_30d
            FROM dwh.dim_supplier s
            LEFT JOIN (
                SELECT DISTINCT ON (supplier_id)
                    supplier_id, score, level, reliability_sub, leadtime_sub,
                    otif_30d, late_pct_30d, lt_cv_30d
                FROM serving.risk_scores_supplier
                JOIN features.supplier_daily USING (supplier_id, as_of_date)
                ORDER BY supplier_id, as_of_date DESC
            ) r USING (supplier_id)
            """,
            eng,
        )

        orders_df = pd.read_sql(
            """
            SELECT supplier_id,
                   sum(qty_ordered * unit_price) AS total_spend,
                   sum(CASE WHEN po_date >= (SELECT coalesce(max(po_date), CURRENT_DATE) FROM dwh.fact_orders) - INTERVAL '365 days'
                            THEN qty_ordered * unit_price ELSE 0.0 END) AS annual_spend
            FROM dwh.fact_orders GROUP BY supplier_id
            """,
            eng,
        )

        sc_df = pd.read_sql(
            "SELECT supplier_id, component_id, share_pct FROM dwh.supplier_components",
            eng,
        )

    except Exception as exc:
        log.warning("Could not read DB for supplier scorecard (%s); returning empty scorecard", exc)
        return get_empty_scorecard_kpis()

    if su_df.empty:
        return get_empty_scorecard_kpis()

    # Join spend (trailing 12-month annual procurement spend and total historical spend)
    su_df = su_df.merge(orders_df, on="supplier_id", how="left")
    total_spend_all = float(su_df["total_spend"].sum())
    annual_spend_all = float(su_df["annual_spend"].sum())

    # Single-source share calculation
    sole_comps = sc_df.groupby("component_id").filter(lambda g: len(g) == 1)
    sole_by_sup = sole_comps.groupby("supplier_id")["component_id"].count().rename("sole_comp_count")
    total_comps_by_sup = sc_df.groupby("supplier_id")["component_id"].count().rename("total_comps")
    comp_shares = pd.concat([sole_by_sup, total_comps_by_sup], axis=1).fillna(0)
    comp_shares["single_source_share"] = comp_shares["sole_comp_count"] / comp_shares["total_comps"].clip(lower=1)
    su_df = su_df.merge(comp_shares["single_source_share"], on="supplier_id", how="left")

    # Portfolio Spend Shares and HHI
    su_df["spend_share_pct"] = (su_df["total_spend"] / max(total_spend_all, 1.0)) * 100.0
    hhi = float(np.sum(su_df["spend_share_pct"] ** 2))

    # Country Exposure
    country_spend = su_df.dropna(subset=["total_spend"]).groupby("country_iso3")["total_spend"].sum()
    country_exposure = {
        c: round(float((amt / max(total_spend_all, 1.0)) * 100.0), 1)
        for c, amt in country_spend.items()
    }

    # Spend at risk (High and Critical risk suppliers)
    high_crit_mask = su_df["level"].isin(["high", "critical"])
    spend_at_risk = float(su_df.loc[high_crit_mask, "total_spend"].sum())
    spend_at_risk_pct = (spend_at_risk / max(total_spend_all, 1.0)) * 100.0

    # Supplier table records - preserve real 0.0 values, never masking with assumed defaults
    scorecard_records = []
    for r in su_df.itertuples():
        scorecard_records.append({
            "supplier_id": r.supplier_id,
            "supplier_name": r.supplier_name,
            "country_iso3": r.country_iso3,
            "category": r.category,
            "score": round(float(r.score), 1) if pd.notna(r.score) else None,
            "level": str(r.level) if pd.notna(r.level) else "unknown",
            "otif_pct": round(float(r.otif_30d), 1) if pd.notna(r.otif_30d) else None,
            "late_pct": round(float(r.late_pct_30d), 1) if pd.notna(r.late_pct_30d) else None,
            "lead_time_cv": round(float(r.lt_cv_30d), 2) if pd.notna(r.lt_cv_30d) else None,
            "single_source_share": round(float(r.single_source_share * 100), 1) if pd.notna(r.single_source_share) else None,
            "annual_spend_inr": round(float(r.annual_spend), 2) if pd.notna(r.annual_spend) else None,
            "historical_spend_inr": round(float(r.total_spend), 2) if pd.notna(r.total_spend) else None,
            "total_spend_inr": round(float(r.total_spend), 2) if pd.notna(r.total_spend) else None,
            "currency": "INR",
            "spend_share_pct": round(float(r.spend_share_pct), 2) if pd.notna(r.spend_share_pct) else None,
            "financial_health": round(float(r.financial_health_score), 1) if pd.notna(r.financial_health_score) else None,
        })

    avg_otif = su_df["otif_30d"].dropna()
    return {
        "portfolio_kpis": {
            "reporting_currency": "INR",
            "annual_spend_inr": round(annual_spend_all, 2),
            "historical_total_spend_inr": round(total_spend_all, 2),
            "total_spend_inr": round(total_spend_all, 2),
            "spend_at_risk_inr": round(spend_at_risk, 2),
            "spend_at_risk_pct": round(spend_at_risk_pct, 1),
            "portfolio_hhi": round(hhi, 1),
            "hhi_status": "CONCENTRATED (>2500)" if hhi > 2500 else ("MODERATE (1500-2500)" if hhi > 1500 else "DIVERSIFIED (<1500)"),
            "high_risk_supplier_count": int(high_crit_mask.sum()),
            "total_supplier_count": len(su_df),
            "scored_supplier_count": int(su_df.score.notna().sum()),
            "portfolio_avg_otif_pct": round(float(avg_otif.mean()), 1) if not avg_otif.empty else None,
        },
        "country_exposure_pct": country_exposure,
        "scorecard": scorecard_records,
    }


def get_empty_scorecard_kpis() -> dict[str, Any]:
    """Empty scorecard output when database tables are uninitialized or empty."""
    return {
        "portfolio_kpis": {
            "reporting_currency": "INR",
            "total_spend_inr": 0.0,
            "spend_at_risk_inr": 0.0,
            "spend_at_risk_pct": 0.0,
            "portfolio_hhi": 0.0,
            "hhi_status": "NO DATA",
            "high_risk_supplier_count": 0,
            "total_supplier_count": 0,
            "scored_supplier_count": 0,
            "portfolio_avg_otif_pct": None,
        },
        "country_exposure_pct": {},
        "scorecard": [],
    }


get_default_scorecard_kpis = get_empty_scorecard_kpis


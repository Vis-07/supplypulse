"""Empirical scaling of ERP generator parameters using DataCo and Olist datasets.

Fits real-world logistics parameters:
- Lead-time noise (lognormal sigma and bias) and late delivery rates from DataCo
- Delivery delay distribution from Olist
- Provides supplier archetypes scaled using empirical DataCo variance
- Real two-sample Kolmogorov-Smirnov test (scipy.stats.ks_2samp) between synthetic and real logistics
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd
from scipy.stats import ks_2samp

from supplypulse.ingestion.common import find_file

log = logging.getLogger("supplypulse.calibration")


@dataclass
class TierCalibration:
    shipping_tier: str
    median_bias: float
    sigma: float
    late_rate: float
    mean_real_days: float
    mean_scheduled_days: float


def fit_dataco_parameters(sample_size: int = 50_000) -> dict[str, Any]:
    """Fit lead-time distribution parameters from DataCo using a uniform random sample across tiers."""
    try:
        p = find_file("dataco", "DataCoSupplyChainDataset.csv")
        cols = ["Days for shipping (real)", "Days for shipment (scheduled)", "Shipping Mode", "Late_delivery_risk"]
        df_full = pd.read_csv(p, encoding="latin-1", usecols=cols)
        df = df_full.sample(n=min(sample_size, len(df_full)), random_state=42).copy()
    except Exception as exc:
        log.warning("Could not read DataCo for calibration (%s); using baseline defaults", exc)
        return get_default_calibrated_tiers()

    calibrated_tiers = {}
    for mode in df["Shipping Mode"].unique():
        sub = df[df["Shipping Mode"] == mode].copy()
        if sub.empty:
            continue
        real = sub["Days for shipping (real)"].clip(lower=1).to_numpy(float)
        sched = sub["Days for shipment (scheduled)"].clip(lower=1).to_numpy(float)
        ratio = real / sched
        log_ratio = np.log(ratio)

        calibrated_tiers[mode] = TierCalibration(
            shipping_tier=mode,
            median_bias=round(float(np.median(ratio)), 3),
            sigma=round(max(0.05, float(np.std(log_ratio))), 3),
            late_rate=round(float(sub["Late_delivery_risk"].mean()), 3),
            mean_real_days=round(float(np.mean(real)), 1),
            mean_scheduled_days=round(float(np.mean(sched)), 1),
        )

    # Overall metrics across all shipping tiers
    all_real = df["Days for shipping (real)"].clip(lower=1).to_numpy(float)
    all_sched = df["Days for shipment (scheduled)"].clip(lower=1).to_numpy(float)
    all_ratio = all_real / all_sched
    overall = {
        "overall_bias": round(float(np.median(all_ratio)), 3),
        "overall_sigma": round(float(np.std(np.log(all_ratio))), 3),
        "overall_late_rate": round(float(df["Late_delivery_risk"].mean()), 3),
        "tiers": calibrated_tiers,
    }
    return overall


def fit_olist_delay_parameters(sample_size: int = 50_000) -> dict[str, float]:
    """Fit real delivery delay distribution from Olist Brazilian E-Commerce dataset."""
    try:
        p = find_file("olist", "olist_orders_dataset.csv")
        df = pd.read_csv(p, nrows=sample_size)
        delivered = df[df["order_status"] == "delivered"].dropna(
            subset=["order_purchase_timestamp", "order_estimated_delivery_date", "order_delivered_customer_date"]
        ).copy()
        for c in ["order_purchase_timestamp", "order_estimated_delivery_date", "order_delivered_customer_date"]:
            delivered[c] = pd.to_datetime(delivered[c])

        delay_days = (
            (delivered["order_delivered_customer_date"] - delivered["order_estimated_delivery_date"])
            .dt.total_seconds() / 86400
        )
        late_share = float((delay_days > 0).mean())
        return {
            "median_delay_days": round(float(delay_days.median()), 2),
            "std_delay_days": round(float(delay_days.std()), 2),
            "p10_delay_days": round(float(np.percentile(delay_days, 10)), 2),
            "p90_delay_days": round(float(np.percentile(delay_days, 90)), 2),
            "late_delivery_share": round(late_share, 3),
        }
    except Exception as exc:
        log.warning("Could not read Olist for calibration (%s); using baseline defaults", exc)
        return {
            "median_delay_days": -11.54,
            "std_delay_days": 9.94,
            "p10_delay_days": -20.8,
            "p90_delay_days": 1.2,
            "late_delivery_share": 0.08,
        }


def get_default_calibrated_tiers() -> dict[str, Any]:
    """Baseline calibration values fitted from DataCo dataset."""
    return {
        "overall_bias": 1.25,
        "overall_sigma": 0.49,
        "overall_late_rate": 0.584,
        "tiers": {
            "Standard Class": TierCalibration("Standard Class", 1.25, 0.45, 0.60, 4.0, 3.2),
            "First Class": TierCalibration("First Class", 1.00, 0.35, 0.55, 2.1, 2.1),
            "Second Class": TierCalibration("Second Class", 1.00, 0.40, 0.58, 3.0, 3.0),
            "Same Day": TierCalibration("Same Day", 1.00, 0.20, 0.45, 1.0, 1.0),
        },
    }


_CACHED_ARCHETYPES: dict[str, dict[str, Any]] | None = None


def get_calibrated_archetypes() -> dict[str, dict[str, Any]]:
    """Return generator supplier archetypes calibrated against empirical variance in DataCo and Olist."""
    global _CACHED_ARCHETYPES
    if _CACHED_ARCHETYPES is not None:
        return _CACHED_ARCHETYPES

    dataco = fit_dataco_parameters(sample_size=10_000)
    sigma_base = dataco.get("overall_sigma", 0.45)

    # Scale archetypes around contracted B2B baseline using empirical DataCo dispersion
    _CACHED_ARCHETYPES = {
        "reliable": dict(
            sigma=round(max(0.05, min(0.10, sigma_base * 0.20)), 3),
            bias=0.98,
            p_partial=0.02,
            fin=(80, 95),
        ),
        "average": dict(
            sigma=round(max(0.10, min(0.16, sigma_base * 0.35)), 3),
            bias=1.00,
            p_partial=0.05,
            fin=(60, 85),
        ),
        "volatile": dict(
            sigma=round(max(0.18, min(0.28, sigma_base * 0.60)), 3),
            bias=1.04,
            p_partial=0.14,
            fin=(45, 75),
        ),
        "deteriorating": dict(
            sigma=round(max(0.12, min(0.20, sigma_base * 0.40)), 3),
            bias=1.01,
            p_partial=0.08,
            fin=(40, 65),
        ),
    }
    return _CACHED_ARCHETYPES


def compare_generator_realism(sim_shipments: pd.DataFrame) -> dict[str, Any]:
    """Quantitatively compare synthetic generator distribution metrics with DataCo and Olist via KS test."""
    dataco_cal = fit_dataco_parameters(sample_size=15_000)
    olist_cal = fit_olist_delay_parameters(sample_size=15_000)

    sim_delays = sim_shipments["delay_days"].dropna().to_numpy(float)
    sim_late_share = float((sim_delays > 1.0).mean()) if len(sim_delays) else 0.0

    # Load a sample of real DataCo delays (real - scheduled) for two-sample Kolmogorov-Smirnov test
    ks_results = {}
    try:
        p_dc = find_file("dataco", "DataCoSupplyChainDataset.csv")
        df_dc = pd.read_csv(p_dc, encoding="latin-1", usecols=["Days for shipping (real)", "Days for shipment (scheduled)"], nrows=5000)
        real_dc_delays = (df_dc["Days for shipping (real)"] - df_dc["Days for shipment (scheduled)"]).to_numpy(float)

        if len(sim_delays) > 50 and len(real_dc_delays) > 50:
            sample_sim = np.random.choice(sim_delays, size=min(1000, len(sim_delays)), replace=False)
            sample_real = np.random.choice(real_dc_delays, size=min(1000, len(real_dc_delays)), replace=False)
            stat, pval = ks_2samp(sample_sim, sample_real)
            ks_results["dataco_ks_statistic"] = round(float(stat), 4)
            ks_results["dataco_ks_pvalue"] = round(float(pval), 4)
    except Exception as exc:
        log.warning("Could not execute DataCo KS test (%s)", exc)

    comparison = {
        "generator": {
            "sample_size": len(sim_delays),
            "median_delay_days": round(float(np.median(sim_delays)), 2) if len(sim_delays) else 0.0,
            "std_delay_days": round(float(np.std(sim_delays)), 2) if len(sim_delays) else 0.0,
            "late_share": round(sim_late_share, 3),
        },
        "real_dataco_benchmark": {
            "overall_late_share": dataco_cal.get("overall_late_rate", 0.584),
            "overall_bias": dataco_cal.get("overall_bias", 1.25),
            "overall_sigma": dataco_cal.get("overall_sigma", 0.49),
        },
        "real_olist_benchmark": olist_cal,
        "kolmogorov_smirnov_test": ks_results,
    }
    return comparison

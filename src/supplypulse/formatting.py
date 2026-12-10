"""Indian Rupee (INR) and executive presentation formatting utilities.

Implements standard Indian digit grouping (Lakhs, Crores) and plain-English
domain translators for supply chain risk metrics.
"""
from __future__ import annotations

from typing import Any

import pandas as pd


def inr(x: Any, decimals: int = 0) -> str:
    """Format numeric values with Indian digit grouping (e.g. ₹1,23,45,678)."""
    if x is None or pd.isna(x):
        return "₹0"
    try:
        val = float(x)
    except (ValueError, TypeError):
        return f"₹{x}"

    sign = "-" if val < 0 else ""
    val = abs(val)

    whole_str, _, frac_str = f"{val:.{decimals}f}".partition(".")
    if len(whole_str) > 3:
        head = whole_str[:-3]
        tail = whole_str[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole_str = ",".join(parts + [tail])

    return f"{sign}₹{whole_str}" + (f".{frac_str}" if decimals > 0 else "")


def inr_short(x: Any) -> str:
    """Format large currency values for executive KPI cards (e.g. ₹2.18 Cr, ₹15.4 L, ₹1,500).

    Uses Indian denomination conventions:
      - >= 1 Crore (10,000,000): '₹X.XX Cr'
      - >= 1 Lakh (100,000): '₹X.X L'
      - Below 1 Lakh: Full Indian number formatting (e.g. ₹1,500, ₹25,000) without western 'K' suffix.
    """
    if x is None or pd.isna(x):
        return "₹0"
    try:
        val = float(x)
    except (ValueError, TypeError):
        return str(x)

    abs_val = abs(val)
    sign = "-" if val < 0 else ""

    if abs_val >= 1e7:
        return f"{sign}₹{abs_val / 1e7:.2f} Cr"
    if abs_val >= 1e5:
        return f"{sign}₹{abs_val / 1e5:.1f} L"
    return inr(val, decimals=0)


def fmt_date(d: Any) -> str:
    """Format date to human-readable format e.g. 05-Nov-2026."""
    if d is None or pd.isna(d):
        return "N/A"
    try:
        dt = pd.Timestamp(d)
        return dt.strftime("%d-%b-%Y")
    except Exception:
        return str(d)


# Plain-English glossary mapping technical model features to operator-friendly labels
JARGON_MAP = {
    "inv_vs_safety": "Stock vs Safety Level",
    "cover_after_inbound": "Days of Stock Cover",
    "max_overdue": "Overdue PO Delay",
    "lead_time_planned": "Planned Lead Time",
    "sm_lt_pct_change": "Supplier Lead-Time Drift",
    "sm_late_pct_30d": "Supplier Late Delivery Rate",
    "delay_mean_14d": "14-Day Delivery Delay",
    "fill_rate_30d": "30-Day Fill Rate",
    "single_source": "Single Source Dependency",
    "criticality": "Component Criticality",
    "sm_wx_severe_7d": "Severe Weather Alert",
    "sm_route_choke_min_pct": "Route Chokepoint Transit Delta",
    "sm_origin_port_pct": "Origin Port Activity Delta",
    "below_safety": "Below Safety Stock Level",
    "inbound_14d": "Inbound Units in 14 Days",
    "stockout_prob_14d": "14-Day Statistical Stockout Risk",
}


def human_feature_name(feat_key: str) -> str:
    """Convert raw feature key to readable business description."""
    if feat_key in JARGON_MAP:
        return JARGON_MAP[feat_key]
    cleaned = feat_key.replace("sm_", "").replace("wh_", "").replace("_", " ").title()
    return cleaned


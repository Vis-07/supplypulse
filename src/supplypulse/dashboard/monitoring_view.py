"""Dashboard views of measured monitoring results and public maritime replay."""
import json
from math import isfinite
from pathlib import Path

import plotly.graph_objects as go
from dash import html

from supplypulse.dashboard.planning import grid


def seller_holdout_panel():
    path = Path(__file__).resolve().parents[3] / "docs" / "public_seller_validation.json"
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return html.P("Packaged Olist forward evaluation unavailable.")
    rows = []
    for key, label in (("seller_rule", "SupplyPulse seller rule"), ("historical_rate", "Past late-delivery rate")):
        result = report["methods"][key]
        precision = result["precision"]
        rows.append([label, result["flagged_sellers_at_freeze"], result["flagged_orders"], result["late_flagged_orders"],
                     result["missed_late_orders"], f"{precision:.1%}" if precision is not None else None])
    return html.Section([
        html.H3("Later deliveries from Olist sellers"),
        html.P(f'Seller lists frozen on {report["frozen_at"]}. Of {report["evaluated_future_deliveries"]:,} '
               f'April–June 2018 purchases with observed delivery, {report["late_deliveries"]:,} arrived late.'),
        grid(["Rule", "Sellers flagged", "Deliveries from flagged sellers", "Late detected", "Late missed",
              "Late share of flagged deliveries"], rows),
        html.P("Both lists used the same buyer workload at the freeze date. "
               "Delivery dates measure end-to-end service and include carrier performance."),
    ])


def finite(value):
    return isinstance(value, (float, int)) and isfinite(value)


def fig_psi_drift(report):
    pairs = [(name, row.get("psi")) for name, row in (report.get("feature_drifts") or {}).items()
             if finite(row.get("psi"))]
    fig = go.Figure()
    if pairs:
        fig.add_bar(x=[v for _, v in pairs], y=[k.replace("_", " ") for k, _ in pairs], orientation="h",
                    marker_color=["#b3202a" if v >= .25 else "#d18b15" if v >= .1 else "#26735a" for _, v in pairs])
        fig.add_vline(x=.25, line_dash="dot", annotation_text="Review threshold")
    else:
        fig.add_annotation(text="No measured feature drift available", showarrow=False)
    return fig.update_layout(title="Feature drift", xaxis_title="Population stability index")


def monitoring_summary(report):
    cal = report.get("calibration") or {}
    drifts = report.get("feature_drifts") or {}
    unknown = [name for name, row in drifts.items() if not finite(row.get("psi"))]
    values = [row["psi"] for row in drifts.values() if finite(row.get("psi"))]
    if report.get("_error") or report.get("error") or report.get("status") == "error":
        state = "Monitoring failed"
    elif report.get("status") == "unavailable" or report.get("drift_status") == "unavailable" or not values:
        state = "Drift measurement unavailable"
    elif max(values) >= .1:
        state = "Measured drift"
    elif unknown:
        state = "Partial drift measurements"
    else:
        state = "Measured features stable"
    def metric(key):
        return f"{cal[key]:.4f}" if cal.get("status") == "measured" and finite(cal.get(key)) else "Unavailable"
    return html.Section([
        html.H3(state), html.P("Snapshot " + str(report.get("as_of_date") or "unavailable")),
        html.P("Awaiting matured outcomes" if cal.get("status") == "insufficient_matured_outcomes"
               or report.get("status") == "awaiting_outcomes" else "Calibration " + str(cal.get("status", "unavailable"))),
        html.P(f"Brier score {metric('brier')} · ECE {metric('ece')} · Matured outcomes {cal.get('n', 'unavailable')}"),
        html.P("Missing PSI: " + ", ".join(unknown)) if unknown else None,
        html.P(" · ".join(report.get("trigger_reasons") or [])),
    ], className="sp-card")


def fig_backtest_timeline(data=None):
    figure = go.Figure()
    for key, label in (("red_sea_2023_2024", "Bab el-Mandeb"), ("covid_congestion_2020_2021", "Los Angeles–Long Beach")):
        event = (data or {}).get(key) or {}
        points = [row for row in event.get("timeline", []) if finite(row.get("pct_vs_baseline"))]
        if points:
            figure.add_scatter(x=[row["date"] for row in points], y=[row["pct_vs_baseline"] for row in points],
                               name=label, mode="markers")
        for field, description in (("first_signal_date", "Threshold crossing"), ("first_alert_date", "Replay alert")):
            if event.get(field):
                when = str(event[field])
                figure.add_shape(type="line", x0=when, x1=when, y0=0, y1=1, yref="paper", line_dash="dot")
                figure.add_annotation(x=when, y=1 if field=="first_signal_date" else .78, yref="paper",
                                      text=description, showarrow=False)
    if not figure.data:
        figure.add_annotation(text="Recorded traffic measurements unavailable", showarrow=False)
    return figure.update_layout(title="PortWatch historical replay", yaxis_title="Traffic change vs baseline (%)")

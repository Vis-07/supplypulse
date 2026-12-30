"""SupplyPulse Enterprise SaaS Workspace & Dashboard (Plotly Dash).

Run with:  python -m supplypulse.dashboard.app  -> http://localhost:8050

Architecture:
- Public SaaS product website (`/`), shared employee sign-in (`/login`),
  access request onboarding (`/request-access`), and activation (`/activate`).
- Authenticated protected workspace (`/app/...`) backed by a server-signed
  HttpOnly Flask session (`sp_ui_session`) holding ONLY the authenticated
  employee's session token—never a shared manager token or Active Role selector.
- Sidebar navigation and UI action controls are dynamically filtered by the
  explicit permissions returned by FastAPI (`/v1/auth/me` & `/v1/auth/login`),
  and FastAPI independently enforces all permissions server-side.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
from datetime import timedelta
from time import monotonic
from typing import Any
from urllib.parse import parse_qs, urlsplit

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import requests
from dash import ALL, MATCH, Dash, Input, Output, Patch, State, callback_context, dash_table, dcc, html, no_update, set_props
from flask import abort, has_request_context, redirect, request, session
from plotly.utils import PlotlyJSONEncoder

from supplypulse.dashboard import case_updates, inbox, live, planning, proposals, stream, warehouse_work
from supplypulse.dashboard.decision_view import (
    alert_header,
    compare_actions,
    counterfactual_details,
    drivers_figure,
    inventory_twin,
    network_table,
    offer_table,
    order_evidence,
    portfolio_table,
    scenario_economics,
    scenario_receipt_coverage,
    scenario_table,
    twin_day,
)
from supplypulse.dashboard.monitoring_view import fig_backtest_timeline, fig_psi_drift, monitoring_summary, seller_holdout_panel
from supplypulse.dashboard.public_pages import (
    page_activate,
    page_landing,
    page_login,
    page_request_access,
)
from supplypulse.dashboard.sessions import DatabaseSessionInterface
from supplypulse.formatting import JARGON_MAP, fmt_date, inr, inr_short
from supplypulse.ownership import planner_access

API = os.getenv("API_BASE_URL", "http://localhost:8000").rstrip("/")
LEVEL_COLOR = {"low": "#2e9e5b", "medium": "#e0a21a", "high": "#e0602a", "critical": "#b3202a"}
LEVEL_BADGE = {"low": "LOW ✓", "medium": "MEDIUM ◆", "high": "HIGH ▲", "critical": "CRITICAL ⛔"}
FONT = "'Segoe UI', system-ui, sans-serif"


def fmt_level_badge(lv: Any) -> str:
    s = str(lv or "").strip().lower()
    return LEVEL_BADGE.get(s, str(lv or "").upper())


def _translate_signals(sig_val: Any, max_items: int = 3) -> list[str]:
    if not sig_val:
        return []
    parts = sig_val if isinstance(sig_val, list) else str(sig_val).split(",")
    out = []
    for p in parts:
        key = str(p).strip()
        if key:
            out.append(JARGON_MAP.get(key, key.replace("_", " ").title()))
    return out[:max_items]

CHOKEPOINTS = [
    {"name": "Suez Canal", "lat": 30.5852, "lon": 32.2654, "id": "chokepoint1"},
    {"name": "Panama Canal", "lat": 9.0800, "lon": -79.6800, "id": "chokepoint2"},
    {"name": "Bab el-Mandeb Strait", "lat": 12.5833, "lon": 43.3333, "id": "chokepoint4"},
    {"name": "Malacca Strait", "lat": 1.4300, "lon": 102.8900, "id": "chokepoint5"},
    {"name": "Strait of Hormuz", "lat": 26.5667, "lon": 56.2500, "id": "chokepoint6"},
    {"name": "Cape of Good Hope", "lat": -34.3568, "lon": 18.4720, "id": "chokepoint7"},
]

MAJOR_PORTS = [
    {"name": "Shanghai", "lat": 31.2304, "lon": 121.4737, "id": "port1188"},
    {"name": "Singapore", "lat": 1.3521, "lon": 103.8198, "id": "port1201"},
    {"name": "Rotterdam", "lat": 51.9244, "lon": 4.4777, "id": "port1114"},
    {"name": "Los Angeles", "lat": 33.7432, "lon": -118.2673, "id": "port664"},
    {"name": "Hamburg", "lat": 53.5511, "lon": 9.9937, "id": "port446"},
    {"name": "Mumbai", "lat": 18.95, "lon": 72.84, "id": "port776"},
    {"name": "Mundra", "lat": 22.7383, "lon": 69.7042, "id": "port777"},
    {"name": "Chennai", "lat": 13.0827, "lon": 80.2707, "id": "port235"},
    {"name": "Busan", "lat": 35.1796, "lon": 129.0756, "id": "port1065"},
    {"name": "Kaohsiung", "lat": 22.6163, "lon": 120.2812, "id": "port541"},
]


# ----------------------------------------------------------------------------- Session & API Clients
def _get_session_token() -> str | None:
    if not has_request_context():
        return None
    return session.get("api_token")


def _get_session_user() -> dict | None:
    if not has_request_context():
        return None
    tok = session.get("api_token")
    if not tok:
        return None
    prof = session.get("user_profile")
    if prof:
        return prof
    return None


def _refresh_session_user() -> dict | None:
    """Validate current HttpOnly session against FastAPI /v1/auth/me."""
    tok = _get_session_token()
    if not tok:
        return None
    res = api("/v1/auth/me", token_override=tok)
    if failed(res):
        if has_request_context() and str(res.get("_error", "")).startswith("401:"):
            session.clear()
        return None
    if has_request_context():
        session["user_profile"] = res
    return res


def _has_perm(user_prof: dict | None, perm: str) -> bool:
    if not user_prof:
        return False
    return perm in (user_prof.get("permissions") or [])


def api(path: str, method: str = "get", token_override: str | None = None, **kw):
    """Call FastAPI using ONLY the authenticated employee's bearer token (no shared global fallback)."""
    tok = token_override if token_override is not None else _get_session_token()
    headers = dict(kw.pop("headers", {}) or {})
    if os.getenv("MODE_EPOCH"):
        headers["X-Workspace-Epoch"] = os.environ["MODE_EPOCH"]
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    try:
        r = requests.request(method, API + path, headers=headers, timeout=60, **kw)
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text[:160])
            except Exception:
                detail = r.text[:160]
            return {"_error": f"{r.status_code}: {detail}"}
        return r.json()
    except Exception as exc:
        return {"_error": f"API not reachable at {API} ({str(exc)[:80]})"}


def api_public(path: str, method: str = "post", **kw):
    """Call unauthenticated public FastAPI onboarding/auth endpoints."""
    try:
        r = requests.request(method, API + path, timeout=30, **kw)
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text[:160])
            except Exception:
                detail = r.text[:160]
            return {"_error": f"{r.status_code}: {detail}"}
        return r.json()
    except Exception as exc:
        return {"_error": f"API not reachable at {API} ({str(exc)[:80]})"}


def failed(x) -> bool:
    return isinstance(x, dict) and "_error" in x


def err(x):
    return html.Div(
        x.get("_error", "Unknown error"),
        style={"color": "#b3202a", "padding": "12px 16px", "border": "1px solid #fecaca", "borderRadius": 8, "background": "#fef2f2", "fontSize": 13.5},
    )


def _format_lag_text(row_f: dict) -> str:
    lag = row_f.get("days_behind_erp")
    ahead_raw = row_f.get("ahead_days", 0)
    ahead = 0 if (ahead_raw is None or pd.isna(ahead_raw)) else int(ahead_raw)
    status_text = row_f.get("status", "UNKNOWN")
    if lag is None or pd.isna(lag):
        return str(status_text)
    if ahead > 0 and int(lag) == 0:
        return f"0d (Ahead {ahead}d)"
    return f"{int(lag)}d lag"


# ----------------------------------------------------------------------------- UI Primitives
def card(title, value, sub=None, color="#0f172a", icon=None):
    return html.Div([
        html.Div(title, className="sp-stat-label"),
        html.Div(str(value), className="sp-stat-value", style={"color": color}),
        html.Div(sub, className="sp-stat-note") if sub else None,
    ], className="sp-card sp-stat")


def table(df: pd.DataFrame, cols=None, page_size=12, **kw):
    if df is None or df.empty:
        return html.P("No records found.", style={"color": "#64748b", "fontStyle": "italic", "fontSize": 13})
    cols = [c for c in (cols or list(df.columns)) if c in df.columns]
    if continuous_ui():
        # Native table filters belong to this browser tab. Keep them as data changes.
        kw.setdefault("id", "report-" + hashlib.sha256(json.dumps(cols).encode()).hexdigest()[:16])
        kw.update(persistence=True, persistence_type="memory", persisted_props=["filter_query", "sort_by"])
    clean_df = df[cols].copy()
    for lvl_col in ("level", "new_level", "prev_level"):
        if lvl_col in clean_df.columns:
            clean_df[lvl_col] = clean_df[lvl_col].apply(fmt_level_badge)
    for c in clean_df.columns:
        if clean_df[c].apply(lambda x: isinstance(x, (dict, list))).any():
            clean_df[c] = clean_df[c].apply(lambda x: json.dumps(x, default=str) if isinstance(x, (dict, list)) else x)
    return dash_table.DataTable(
        data=clean_df.round(2).to_dict("records"),
        columns=[{"name": c.replace("_", " ").title(), "id": c} for c in cols],
        page_size=page_size,
        sort_action="native",
        filter_action="native",
        style_table={"overflowX": "auto"},
        style_cell={"fontFamily": FONT, "fontSize": 13, "padding": "10px 12px", "textAlign": "left", "maxWidth": 380, "overflow": "hidden", "textOverflow": "ellipsis", "border": "none", "borderBottom": "1px solid #e0e8e5"},
        style_header={"fontWeight": 650, "background": "#f1f5f3", "borderBottom": "1px solid #cad8d2", "color": "#25423d"},
        style_data_conditional=[
            {"if": {"filter_query": f'{{{col}}} contains "{lv.upper()}"', "column_id": col}, "color": c, "fontWeight": 700}
            for col in ("level", "new_level")
            for lv, c in LEVEL_COLOR.items()
        ],
        **kw,
    )


def graph(fig, h=350, **kwargs):
    fig.update_layout(margin=dict(l=40, r=20, t=42, b=40), height=h, font=dict(family=FONT), template="plotly_white")
    return planning.responsive_plot(fig, h, **kwargs)


def row(*c):
    return html.Div(list(c), className="sp-row")


def dd(id_, options, value=None, width=240, clearable=False, **kw):
    return dcc.Dropdown(id=id_, options=options, value=value, clearable=clearable, style={"width": "100%", "maxWidth": width, "display": "inline-block"}, **kw)


# ----------------------------------------------------------------------------- Figures
def fig_suppliers_bar(df):
    if df.empty:
        return go.Figure()
    d = df.sort_values("score").tail(15)
    labels = [f"{str(lv).title()} · {sc:.0f}" for lv, sc in zip(d.level, d.score)]
    return go.Figure(
        go.Bar(
            x=d.score,
            y=d.supplier_id,
            orientation="h",
            marker_color=[LEVEL_COLOR.get(x, "#6b7785") for x in d.level],
            text=labels,
            textposition="inside",
            hovertext=d.supplier_name,
        )
    ).update_layout(title="Highest-scoring suppliers", xaxis_title="Risk score (0–100)")


def fig_global_map(df_sup, ports_res=None):
    """Interactive Global Risk Map showing Suppliers, Ports, and Maritime Chokepoints."""
    fig = go.Figure()
    if ports_res is None:
        ports_res = api("/v1/ports/status")
    ports_map = {}
    if not failed(ports_res) and "items" in ports_res:
        for item in ports_res["items"]:
            if item.get("port_or_chokepoint_id"):
                ports_map[str(item["port_or_chokepoint_id"]).lower()] = item
            if item.get("name"):
                ports_map[str(item["name"]).lower()] = item

    for sites, name, symbol in [(CHOKEPOINTS, "Chokepoints", "diamond"), (MAJOR_PORTS, "Ports", "square")]:
        colors, descriptions = [], []
        for site in sites:
            item = ports_map.get(site["id"].lower()) or ports_map.get(site["name"].lower()) or {}
            value = item.get("pct_vs_baseline")
            color = "#94a3b8"
            lines = [item.get("name") or site["name"]]
            if item.get("record_date"):
                lines.append(f"Observed {str(item['record_date'])[:10]}")
            if item.get("transit_calls") is not None:
                unit = "vessel transits" if name == "Chokepoints" else "port calls"
                lines.append(f"{item['transit_calls']:g} {unit}")
            if value is not None:
                value = float(value)
                color = "#b3202a" if value <= -30 else "#e0602a" if value <= -15 else "#e0a21a" if value < 0 else "#2e9e5b"
                lines.append(f"Activity {value:+.1f}% vs baseline")
            if item:
                lines.append(item.get("source") or "Maritime activity record")
            else:
                lines.append("Map location only · no dated observation for this snapshot"
                             if not failed(ports_res) else "Maritime data request failed")
            colors.append(color)
            descriptions.append("<br>".join(lines))
        fig.add_trace(go.Scattergeo(
            lat=[site["lat"] for site in sites], lon=[site["lon"] for site in sites],
            mode="markers", name=name, marker=dict(size=11, color=colors, symbol=symbol, line=dict(width=1, color="#1f2d3d")),
            hoverinfo="text", hovertext=descriptions, customdata=[v.replace("<br>", " · ") for v in descriptions],
        ))

    if not df_sup.empty and "lat" in df_sup.columns and "lon" in df_sup.columns:
        valid_sup = df_sup.dropna(subset=["lat", "lon"])
        fig.add_trace(go.Scattergeo(
            lat=valid_sup.lat,
            lon=valid_sup.lon,
            mode="markers",
            name="Suppliers",
            marker=dict(
                size=7 + valid_sup.score / 6,
                color=[LEVEL_COLOR.get(x, "#6b7785") for x in valid_sup.level],
                opacity=0.85,
                line=dict(width=0.5, color="#333333"),
            ),
            hoverinfo="text",
            customdata=[f"{r.supplier_name} ({r.supplier_id}) · {r.country_iso3} · Supplier score {r.score:.1f}/100 ({r.level})"
                        for r in valid_sup.itertuples()],
            hovertext=[f"<b>{r.supplier_id} ({r.supplier_name})</b><br>Score: {r.score:.1f} ({r.level.upper()})<br>Country: {r.country_iso3}" for r in valid_sup.itertuples()],
        ))

    fig.update_layout(
        title="Global logistics risk map",
        geo=dict(showland=True, landcolor="#f8fafc", oceancolor="#e2e8f0", showocean=True, projection_type="natural earth", lakecolor="#e2e8f0"),
        legend=dict(orientation="h", y=-0.1),
        margin=dict(l=0, r=0, t=35, b=0),
    )
    return fig


def fig_subscores(s: dict):
    keys = ["reliability_sub", "leadtime_sub", "inventory_sub", "financial_sub", "weather_sub", "country_sub", "event_sub", "port_sub", "dependency_sub"]
    names = [k.replace("_sub", "").title() for k in keys]
    return go.Figure(go.Bar(x=names, y=[s.get(k) or 0 for k in keys], marker_color="#2563eb")).update_layout(
        title=f"{s['supplier_id']}: Risk Breakdown (Overall {s['score']:.0f} - {s['level'].upper()})", yaxis_range=[0, 100], yaxis_title="Subscore",
    )


def fig_history(hist, title="Risk Score History"):
    d = pd.DataFrame(hist)
    if d.empty:
        return go.Figure()
    f = go.Figure(go.Scatter(x=d.as_of_date, y=d.score, mode="lines+markers", line=dict(color="#1e293b", width=2)))
    for y, c in ((25, LEVEL_COLOR["medium"]), (50, LEVEL_COLOR["high"]), (75, LEVEL_COLOR["critical"])):
        f.add_hline(y=y, line_dash="dot", line_color=c, opacity=0.7)
    return f.update_layout(title=title, yaxis_range=[0, 100], yaxis_title="Risk Score")


def fig_leadtime(series):
    d = pd.DataFrame(series)
    if d.empty:
        return go.Figure()
    f = go.Figure()
    f.add_trace(go.Scatter(x=d.as_of_date, y=d.delay_mean_14d, name="14-Day Avg Delay", line=dict(color="#b3202a", width=2)))
    f.add_trace(go.Scatter(x=d.as_of_date, y=d.delay_mean_90d, name="90-Day Baseline Delay", line=dict(color="#64748b", dash="dash")))
    f.add_trace(go.Bar(x=d.as_of_date, y=d.late_pct_30d, yaxis="y2", name="Late deliveries (30 days)", marker_color="rgba(224,162,26,.35)"))
    return f.update_layout(title="Lead-Time Delay Trends vs Baseline", legend=dict(orientation="h", y=-0.2), yaxis_title="Delay (days)",
                           yaxis2=dict(title="Late deliveries (%)", range=[0, 100], overlaying="y", side="right", showgrid=False))


def fig_evidence(ev):
    d = pd.DataFrame(ev.get("events", []))
    if d.empty:
        return go.Figure()
    d["event_time"] = pd.to_datetime(d.event_time)
    colors = {"lead_time": "#b3202a", "late_deliveries": "#e0602a", "overdue_order": "#e0602a", "inventory": "#2563eb", "weather": "#64748b", "route_congestion": "#7c3aed", "news": "#2e9e5b", "risk_change": "#1e293b"}
    f = go.Figure()
    for typ, g in d.groupby("signal_type"):
        f.add_trace(go.Scatter(
            x=g.event_time, y=[typ.replace("_", " ")] * len(g), mode="markers", name=typ, text=g.description,
            hovertemplate="%{x|%d %b %Y}<br>%{text}<extra></extra>",
            marker=dict(size=[10 + 35 * (c or 0) for c in g.contribution], color=colors.get(typ, "#999"), symbol="diamond" if typ == "risk_change" else "circle"),
        ))
    days = d.event_time.dt.normalize().dropna().drop_duplicates().sort_values()
    f.update_xaxes(type="date", tickformat="%d %b %Y", automargin=True)
    if len(days) == 1:
        day = days.iloc[0]
        pad = pd.Timedelta(hours=12)
        f.update_xaxes(range=[day - pad, day + 2 * pad if d.event_time.max() > day else day + pad],
                       tickmode="array", tickvals=[day])
    elif len(days) > 1:
        f.update_xaxes(tickmode="array", tickvals=days.iloc[::max(1, (len(days) + 3) // 4)].tolist())
    f.update_yaxes(automargin=True)
    return f.update_layout(title="Disruption Evidence Timeline", showlegend=False, height=360)


def fig_drivers(ev):
    return drivers_figure(ev)


# ----------------------------------------------------------------------------- Workspace Shell (Topbar + Sidebar)
def build_topbar_badges():
    ops = api("/v1/continuous/operations-status") if continuous_ui() else {}
    p_runs = {} if ops else api("/v1/pipeline/runs?limit=1")
    dq = api("/v1/dq/status")
    runs = p_runs.get("runs") or []
    status = str(runs[0].get("status") or "unknown").lower() if runs else ""
    pipeline = status.replace("_", " ").capitalize() or ("Unavailable" if failed(p_runs) else "No runs recorded")
    tone = {"success": "good", "running": "busy", "failed": "error", "failure": "error"}.get(status, "neutral")
    details = {"Environment": os.getenv("ENVIRONMENT", "demo").title(), "Pipeline": pipeline,
               "ERP snapshot": "Unavailable", "Weather": "Unavailable", "PortWatch ports": "Unavailable",
               "PortWatch chokepoints": "Unavailable"}
    if ops:
        details["Environment"] = {"real": "Real-time · synthetic", "simulation": "Simulation · synthetic",
                                  "history": "Historical · synthetic"}.get(os.getenv("OPERATING_MODE"), "Synthetic factory")
        total, scored = ops.get("total", 0), ops.get("scored", 0)
        details["Pipeline"] = f"{scored}/{total} stockpoints scored" if total else "No current scores"
        tone = "good" if total and total == scored else "error"
        if failed(ops):
            details["Pipeline"] = "Status unavailable"
        if ops.get("last_ist"):
            details["Last scoring run"] = ops["last_ist"] + " IST"
        if ops.get("activity"):
            details["Simulation"] = ops["activity"]
            if ops["activity"] == "Worker offline":
                tone = "error"
        jobs = ops.get("jobs") or {}
        if jobs.get("total"):
            details["Scheduled jobs"] = f"{jobs['failed']} failed · {jobs['running']} running · {jobs['total']} total"
            if jobs["failed"]:
                tone = "error"
    for feed in dq.get("freshness") or []:
        source = str(feed.get("source", ""))
        if source == "ERP inventory" and feed.get("last_date"):
            details["ERP snapshot"] = fmt_date(str(feed["last_date"])[:10])
        if source in ("Weather", "PortWatch ports", "PortWatch chokepoints"):
            details[source] = _format_lag_text(feed)
    for name, message in ops.get("errors", {}).items():
        if name in details:
            details[name] += " · " + message
            tone = "error"
    return html.Details([
        html.Summary([html.Span(className=f"sp-status-dot {tone}"), "Data status", html.I(className="sp-chevron")]),
        html.Dl([html.Div([html.Dt(name), html.Dd(value)]) for name, value in details.items()]),
    ], className="sp-status")


def build_kpi_glossary_section():
    weights = api("/v1/methodology").get("supplier_rule_weights", {})
    weight_text = ", ".join(f"{key.replace('_', ' ')} {value:.1%}" for key, value in weights.items())
    glossary_items = [
        ("Supplier Risk Score (0–100)", "A prioritization index combining supplier rules and model probability. "
         + ("Active rule weights: " + weight_text if weight_text else "Active weights unavailable.")),
        ("Stockout Probability P(Stockout)", "Calibrated probability that on-hand stock reaches zero within 14 or 30 days, Model probability and Monte Carlo scenario probability are separate estimates."),
        ("Financial loss and spend", "Spend at risk measures purchases from high- or critical-risk suppliers. "
         "The alert shows its stored loss method. Current action estimates price intervention costs separately."),
        ("Trailing 12M Procurement Spend", "Rolling 365-day sum of purchase order value measured backwards from the latest purchase-order date in ERP history."),
    ]
    return html.Details([
        html.Summary("Metric definitions and risk methodology"),
        html.Dl([html.Div([html.Dt(k), html.Dd(v)]) for k, v in glossary_items], className="ov-glossary"),
    ])


# ----------------------------------------------------------------------------- Protected Pages
def portfolio_rows(kind):
    """Collect full directory options for the map and scenarios across API pages."""
    result = api(f"/v1/{kind}?limit=500")
    if failed(result):
        return result
    rows = list(result.get(kind, []))
    for offset in range(500, result.get("total", 0), 500):
        part = api(f"/v1/{kind}?limit=500&offset={offset}")
        if failed(part):
            return part
        if part.get("as_of_date") != result.get("as_of_date"):
            return {"_error": "The portfolio changed during loading. Refresh to retry."}
        rows.extend(part.get(kind, []))
    return {**result, kind: rows}


def overview_inputs(warehouse, *, polling=False):
    # A refresh bypasses the short demo cache, including on other API workers.
    o = api(planning.url("/v1/overview", warehouse_id=warehouse, refresh="true"))
    # Preserve the last coherent view on a failed poll. Avoid waiting on six
    # successive connection timeouts if the API is temporarily unreachable.
    if polling and failed(o):
        return o
    alerts = api(planning.url("/v1/alerts", status="open", limit=5, warehouse_id=warehouse,
                              current_as_of=o.get("as_of_date")))
    if polling and failed(alerts):
        return alerts
    sm = api("/v1/summary/latest")
    if str(sm.get("_error", "")).startswith("404:"):
        sm = {}
    if continuous_ui() and not failed(sm) and str(sm.get("as_of_date"))[:10] != str(o.get("as_of_date"))[:10]:
        sm = dict(engine="Automatic portfolio briefing", as_of_date=o.get("as_of_date"),
                  summary="Waiting for the current day's sales and risk calculations to finish.")
    quality = api("/v1/dq/status")
    activity = (api(planning.url("/v1/streaming/business/activity", warehouse_id=warehouse))
                if continuous_ui() and os.getenv("OPERATING_MODE") in ("real", "simulation") else None)
    return dict(o=o, activity=activity, top_alerts=alerts, sm=sm, s=portfolio_rows("suppliers"),
                dq={k: quality.get(k) for k in ("checks", "freshness", "demo_scope", "_error") if k in quality},
                ports=api("/v1/ports/status"))


def overview_version(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


def page_overview(user_prof: dict):
    from supplypulse.dashboard.overview import scope_controls

    warehouse = user_prof.get("selection", {}).get("warehouse_id") or None
    data = overview_inputs(warehouse)
    title, metrics, scope, queue, secondary = overview_sections(user_prof, warehouse, **data)
    return html.Div([
        html.Header([
            html.Div([html.H2("Supply Risk Overview"), html.P(title, id="overview-title"),
                      html.Small("Live updates with a 10-second backup check" if continuous_ui()
                                 else "Updates automatically every 10 seconds", id="overview-status", role="status")]),
            scope_controls(data["o"].get("warehouses", []), warehouse),
        ], className="ov-header"),
        dcc.Interval(id="overview-tick", interval=10_000),
        dcc.Store(id="overview-version", data=overview_version(data)),
        html.Div(metrics, id="overview-metrics", style={"display": "contents"}),
        dcc.Store(id="stockpoint-scope", data=scope),
        html.Div(id="stockpoint-panel"),
        html.Div(queue, id="overview-priority", style={"minWidth": 0}),
        html.Div(secondary, id="overview-secondary", className="ov-secondary"),
    ], className="ov-dashboard")


def overview_sections(user_prof, warehouse, o, top_alerts, sm, s, dq, ports, clicks=0, activity=None):
    from supplypulse.dashboard.overview import metric, priority_queue, queue_snapshot

    session_data = session if has_request_context() and _get_session_token() else None
    if warehouse and warehouse not in {r["warehouse_id"] for r in o.get("warehouses", [])} and not failed(top_alerts):
        # Unknown scope on this read must never overwrite a previously verified queue.
        session_data = None
        if str(o.get("_error", "")).startswith("404:"):
            top_alerts = {"_error": "The selected warehouse is unavailable."}
    snapshot, queue_current = queue_snapshot(top_alerts, warehouse, user_prof.get("user"), session_data)
    findings = []
    for alert in (snapshot or {}).get("alerts", [])[:3]:
        signals = _translate_signals(alert.get("confirmed_signals"), max_items=2)
        finding = ", ".join(signals) if signals else "Review the recorded evidence"
        findings.append(html.Li([
            planning.link(f"{alert.get('entity_name') or alert['entity_id']} · alert #{alert['alert_id']}",
                          "alerts", alert_id=alert["alert_id"]), f" — {finding}."
        ]))

    fixture = o.get("demo_scope") or {}
    failed_feeds = [str(row.get("source") or "Unknown feed") for row in dq.get("freshness") or []
                    if str(row.get("status", "")).upper() in ("FAILED", "ERROR")]
    critical_failures = [c for c in dq.get("checks", [])
                         if not c.get("passed") and not str(c.get("details", "")).startswith("[WARNING]")]
    quality_banner = html.Div(
        "BLOCKED: critical data-quality checks failed. Investigate " +
        ", ".join(str(c.get("check_name", "unknown check")) for c in critical_failures[:5]),
        className="ov-notice ov-failed", role="alert") if critical_failures else None

    can_gen_summary = _has_perm(user_prof, "summary.generate")
    exposure = o.get("demand_value_14d_at_high_risk_stockpoints")
    risk_coverage = (f"{o['stockpoints_scored']} of {o['stockpoints_total']} stockpoints scored"
                     if "stockpoints_scored" in o else "Score coverage unavailable")
    supplier_value = planning.fmt(o.get("high_risk_suppliers"))
    supplier_coverage = "Score coverage unavailable"
    total, scored = o.get("suppliers_total"), o.get("suppliers_scored")
    if total == 0:
        supplier_value = "No suppliers"
        supplier_coverage = "No linked inventory or orders for this selection"
    elif total and scored is not None:
        supplier_coverage = f"{scored} of {total} linked suppliers scored"
        if scored < total:
            measured = o.get("high_risk_suppliers_among_scored")
            supplier_value = f"{measured} flagged" if measured is not None else "Unscored"
            supplier_coverage += f" · {total - scored} awaiting assessment"
    if not warehouse and total is not None and o.get("supplier_directory_total", 0) > total:
        supplier_coverage += f" · {o['supplier_directory_total'] - total} directory entries without links"
    high_count = o.get("high_risk_stockpoints")
    open_count = o.get("stockpoints_with_open_alerts")
    cards = html.Dl([
        metric("Stockpoints with open alerts", o.get("stockpoints_with_open_alerts", "Unavailable"),
               f"Of {high_count} at risk · {high_count - open_count} without an open alert"
               if high_count is not None and open_count is not None else "High or critical parts at the selected warehouses"),
        metric("Stockpoints at risk", html.Button(
            planning.fmt(o["high_risk_stockpoints"]) if o.get("high_risk_stockpoints") is not None else "Unavailable",
            id="stockpoint-count", n_clicks=clicks, disabled=o.get("high_risk_stockpoints") is None,
            title="Show high and critical stockpoints",
            style={"font": "inherit", "color": "inherit", "border": "none", "background": "none",
                   "cursor": "pointer", "padding": 0, "textDecoration": "underline"}),
            f"High or critical · {risk_coverage}"),
        metric("Suppliers needing review", supplier_value, supplier_coverage +
               (f" · Open high/critical supplier alerts: {o['actionable_supplier_alerts']}"
                if not warehouse and "actionable_supplier_alerts" in o else "")),
        metric("Estimated exposure", inr_short(exposure) if exposure is not None else "Unavailable",
               f"14-day demand value at {high_count} at-risk stockpoints · includes stock covered by deliveries"
               if high_count is not None else "14 days of demand at high-risk stockpoints"),
    ], className="ov-metrics")

    summary_box = html.Div([
        html.H4("Portfolio executive briefing"),
        html.Div(briefing_content(sm), id="briefing-content"),
        html.Button("Generate briefing", id="btn-summary", n_clicks=0, className="ov-apply", hidden=not can_gen_summary),
        html.Span(id="summary-msg", role="status"),
    ])
    df_sup = pd.DataFrame(s.get("suppliers", [])) if not failed(s) else pd.DataFrame()
    snapshot_date = fmt_date(o.get("as_of_date")).replace("-", " ")
    mode_label = {"real": "Real-time synthetic factory", "history": "Historical synthetic data",
                  "simulation": "Simulated factory"}.get(os.getenv("OPERATING_MODE")) or (
        "Simulated factory" if fixture.get("factory") else "Frozen synthetic demonstration")
    scope_text = (f"{mode_label} · {snapshot_date} · {fixture['components']} selected components"
                  if fixture else f"{os.getenv('ENVIRONMENT', 'demo').title()} data · snapshot {snapshot_date}")
    metrics = [
        err(o) if failed(o) else None,
        quality_banner,
        html.Div("Source checks failed for " + ", ".join(failed_feeds), className="ov-notice ov-failed", role="alert")
        if failed_feeds else None,
        cards,
    ]
    scope = dict(warehouse_id=warehouse, as_of=str(o["as_of_date"])[:10] if o.get("as_of_date") else None)
    from supplypulse.dashboard.overview import activity_feed
    secondary = [
        *([activity_feed(activity)] if activity is not None else []),
        html.Details([html.Summary("Portfolio supplier scores and logistics map · all warehouses"),
                      html.Div([graph(fig_suppliers_bar(df_sup), 360) if not df_sup.empty else
                                html.P("Supplier scores unavailable for this view."),
                                html.Div([graph(fig_global_map(df_sup, ports), 360, id="overview-logistics-map"),
                                          html.P("Select a marker to see its details.", id="overview-map-selection",
                                                 role="status")])], className="ops-charts ov-detail-body")]),
        html.Details([html.Summary("Briefing and linked evidence"),
                      html.Div([html.H4("Priority findings" if queue_current else "Last successful priority findings"),
                                html.Ul(findings) if findings else html.P("No alert findings available."), summary_box],
                               className="ov-detail-body")]),
        build_kpi_glossary_section(),
    ]
    return scope_text, metrics, scope, priority_queue(snapshot, queue_current, warehouse), secondary


def page_suppliers(user_prof: dict):
    selection = user_prof.get("selection", {})
    selected = selection.get("supplier_id")
    number = planning.page_number(selection)
    s = api(planning.url("/v1/suppliers", page=number, page_size=50))
    if failed(s) and not selected:
        return err(s)
    df = pd.DataFrame(s.get("suppliers", []))
    opts = [{"label": f"{r.supplier_id} - {r.supplier_name} ({r.category})", "value": r.supplier_id} for r in df.itertuples()]
    if selected and all(o["value"] != selected for o in opts):
        opts.append({"value": selected, "label": selected})
    return html.Div([
        planning.title("Suppliers", "Inspect supplier scores, delivery trends and dependent components.", s.get("as_of_date")),
        row(html.Div([html.Label("Supplier", htmlFor="sup-pick"),
                      dd("sup-pick", opts, selected or (opts[0]["value"] if opts else None), 420)])),
        html.Div(id="sup-detail"),
        html.Details([html.Summary("Map suppliers on this page and maritime routes"), graph(fig_global_map(df), 400)]) if not df.empty else None,
        html.H3("Scored supplier directory"),
        err(s) if failed(s) else None,
        table(df, ["supplier_id", "supplier_name", "country_iso3", "tier", "category", "score", "level", "change_7d", "ml_disruption_prob", "anomaly_score"], 50),
        planning.pager("suppliers", number, s.get("total", len(df)), selection, size=50),
    ], className="sp-report")


def page_scorecard(user_prof: dict):
    sc = api("/v1/scorecard")
    if failed(sc):
        return err(sc)
    kpis = sc.get("portfolio_kpis", {})
    exp = sc.get("country_exposure_pct", {})
    records = sc.get("scorecard", [])

    def number(key, spec=".0f", suffix=""):
        value = kpis.get(key)
        return f"{value:{spec}}{suffix}" if value is not None else "Unavailable"

    def money(value):
        return inr_short(value) if value is not None else "Unavailable"

    historical = kpis.get("historical_total_spend_inr", kpis.get("total_spend_inr"))
    cards = row(
        card("Trailing 12M Procurement Spend", money(kpis.get("annual_spend_inr")),
             f"Trailing 365 days from latest PO date (All-time: {money(historical)})"),
        card("Spend at Risk (High/Crit)", money(kpis.get("spend_at_risk_inr")),
             number("spend_at_risk_pct", ".1f", "% of spend"), "#b3202a"),
        card("Concentration (HHI)", number("portfolio_hhi"), kpis.get("hhi_status") or "Unavailable"),
        card("High-Risk Suppliers", f"{number('high_risk_supplier_count')} / {number('scored_supplier_count')}",
             "High or critical among scored suppliers"),
        card("Portfolio OTIF %", number("portfolio_avg_otif_pct", ".1f", "%"), "Target ≥ 90%"),
    )

    fig_exp = px.pie(names=list(exp.keys()), values=list(exp.values()), title="Country Spend Exposure (%)", hole=0.4)
    fig_exp.update_layout(margin=dict(l=20, r=20, t=40, b=20), height=340)

    df_rec = pd.DataFrame(records)
    if "total_spend_inr" in df_rec and df_rec.total_spend_inr.notna().any():
        spend_col = "total_spend_inr"
        df_top = df_rec.dropna(subset=[spend_col]).sort_values(spend_col, ascending=False).head(10)
        fig_spend = px.bar(df_top, x="supplier_id", y=spend_col, color="level", title="Top 10 Suppliers by Historical Spend & Risk", color_discrete_map=LEVEL_COLOR)
        max_val = float(df_top[spend_col].max()) if not df_top.empty else 0
        if max_val > 0:
            ticks = np.linspace(0, max_val, 5)
            fig_spend.update_layout(yaxis=dict(tickmode="array", tickvals=ticks, ticktext=[inr_short(v) for v in ticks], title="Spend (₹)"))
        fig_spend.update_layout(margin=dict(l=40, r=20, t=40, b=20), height=340)
    else:
        fig_spend = go.Figure()

    metrics = ["score", "otif_pct", "late_pct", "lead_time_cv", "single_source_share", "total_spend_inr", "annual_spend_inr"]
    covered = df_rec.reindex(columns=metrics).notna().any(axis=1)
    performance = df_rec.loc[covered].copy()
    columns = ["supplier_id", "supplier_name", "country_iso3", "category", "score", "level", "otif_pct",
               "late_pct", "lead_time_cv", "single_source_share", "annual_spend_inr", "total_spend_inr", "financial_health"]
    directory = df_rec.loc[~covered]
    return html.Div([
        planning.title("Executive Scorecard", "Review purchasing exposure, concentration and supplier performance."),
        cards,
        html.Div([graph(fig_exp, 340), graph(fig_spend, 340)], className="sp-report-charts"),
        html.H3("Supplier performance"),
        html.P(f"{len(performance)} of {len(df_rec)} listed suppliers have performance, purchasing or sourcing records."),
        table(performance, columns, 12),
        html.Details([html.Summary(f"Directory only ({len(directory)} suppliers)"),
                      html.P("These suppliers have no score, purchasing amount or sourcing share available in this dataset."),
                      table(directory, columns[:4], 12)]) if not directory.empty else None,
    ], className="sp-report")


def _group_alerts_by_supplier(df: pd.DataFrame, snapshot=None) -> pd.DataFrame:
    """Summarize volume and the largest individual case without adding overlapping exposures."""
    if df is None or df.empty:
        return pd.DataFrame()
    g_df = df.copy()
    sup_col = g_df["driver_supplier_id"] if "driver_supplier_id" in g_df.columns else pd.Series(None, index=g_df.index)
    fallback = g_df["entity_id"]
    if "entity_type" in g_df:
        fallback = fallback.where(g_df["entity_type"] == "supplier", "Unassigned supplier")
    g_df["supplier_group"] = sup_col.where(sup_col.notna() & (sup_col.astype(str) != ""), fallback)
    g_df["created_dt"] = pd.to_datetime(g_df["created_at"], errors="coerce", utc=True)
    ref_dt = pd.to_datetime(snapshot, errors="coerce", utc=True)

    grouped = []
    for sup_id, grp in g_df.groupby("supplier_group"):
        open_mask = grp["status"] == "open"
        open_dates = grp.loc[open_mask, "created_dt"].dropna()
        oldest = open_dates.min() if not open_dates.empty else grp["created_dt"].min()
        age_days = max(0, (ref_dt.date() - oldest.date()).days) if pd.notna(oldest) and pd.notna(ref_dt) else None
        largest = grp["expected_loss"].max() if "expected_loss" in grp.columns else None
        delayed = grp["delay_loss"].max() if "delay_loss" in grp else None
        grouped.append({
            "largest_7d_delay_inr": inr(delayed) if pd.notna(delayed) else "No delay test",
            "supplier_id": sup_id,
            "total_alerts": int(len(grp)),
            "open_alerts": int(open_mask.sum()),
            "high_or_critical": int(grp.get("display_level", grp["new_level"]).isin(["high", "critical"]).sum()),
            "oldest_alert": str(oldest.date()) if pd.notna(oldest) else "-",
            "max_age_days": age_days,
            "largest_case_inr": inr(largest) if pd.notna(largest) else "Unavailable",
        })
    out = pd.DataFrame(grouped)
    return out.sort_values(["open_alerts", "max_age_days"], ascending=False).reset_index(drop=True)


def page_alerts(user_prof: dict):
    selection = user_prof.get("selection", {})
    selected_alert = str(selection.get("alert_id") or "")
    first_val = int(selected_alert) if selected_alert.isdigit() else None
    opts = [{"label": f"Alert #{first_val}", "value": first_val}] if first_val else []
    open_opts = []

    can_ack = _has_perm(user_prof, "alerts.acknowledge")
    can_res = _has_perm(user_prof, "alerts.resolve")
    can_appr = _has_perm(user_prof, "mitigations.approve")
    can_audit = _has_perm(user_prof, "audit.read")

    action_console = html.Div([
        html.H3("Record a decision"),
        html.P(f"Recorded as {user_prof.get('full_name') or user_prof.get('user')} ({user_prof.get('role', '')})."),
        planning.field("Decision note", dcc.Input(id="op-note", placeholder="Add the reason for your decision", className="sp-input",
                                                   disabled=not (can_ack or can_res or can_appr))),
        html.Div([
            html.Button("Acknowledge", id="btn-ack", n_clicks=0, className="sp-btn sp-btn-primary", hidden=not can_ack),
            html.Button("Snooze 7 days", id="btn-snooze", n_clicks=0, className="sp-btn", hidden=not can_ack),
            html.Button("Resolve", id="btn-res", n_clicks=0, className="sp-btn", hidden=not can_res),
            html.Button("Approve mitigation", id="btn-appr", n_clicks=0, className="sp-btn", hidden=not can_appr, disabled=True),
            html.Button("Reject action", id="btn-rej", n_clicks=0, className="sp-btn", hidden=not can_appr, disabled=True),
        ], className="planner-buttons"),
        html.Details([
            html.Summary("Acknowledge multiple alerts"),
            dcc.Checklist(id="bulk-ack-ids", options=open_opts, value=[],
                          className="planner-bulk-options"),
            html.Button("Acknowledge selected alerts", id="btn-bulk-ack", n_clicks=0, className="sp-btn"),
        ], hidden=not can_ack),
        dcc.ConfirmDialog(id="op-confirm", message=""),
        html.Div(id="op-result", role="status", style={"marginTop": 8, "fontWeight": 600}),
        dcc.Store(id="op-pending"),
    ], className="planner-panel", id="record-decision", hidden=user_prof.get("role") == "planner") if can_ack or can_appr or can_res else (
        # The inbox callback also supplies the bulk checklist options.
        html.Div(dcc.Checklist(id="bulk-ack-ids", options=[], value=[]), hidden=True)
    )

    audit_panel = html.Div([
        html.Details([
            html.Summary("Recent decisions across alerts"),
            html.Div(id="audit-trail-container"),
        ]),
    ], className="planner-panel", hidden=not can_audit)

    return html.Div([
        planning.title("Alerts & Actions", "Choose an alert to review its evidence, compare responses and record a decision."),
        html.Section([dcc.Interval(id="proposal-poll", interval=15000),
                      html.Div(id="proposal-queue", **{"aria-live": "polite"})],
                     className="planner-panel") if can_ack else None,
        html.Details([
            html.Summary("Prioritized alert inbox"),
            html.Div([
                planning.field("Status", dd("alert-filter-status", (["My cases"] if user_prof.get("role") == "planner" else []) + ["ALL","open","acknowledged","snoozed","resolved"], selection.get("status","ALL" if first_val else "open"), 145)),
                planning.field("Severity", dd("alert-filter-level", ["ALL","critical","high","medium","low"], selection.get("level","ALL"), 130)),
                planning.field("Entity type", dd("alert-filter-kind", [{"value": k, "label": label} for k, label in (("ALL", "All live types"), ("component", "Component"), ("supplier", "Supplier"), ("order", "Order · shadow"))], selection.get("entity_type","ALL"), 145)),
                planning.field("Warehouse ID", dcc.Input(id="alert-filter-warehouse", value=selection.get("warehouse_id",""), debounce=True, placeholder="All warehouses")),
                planning.field("Entity ID", dcc.Input(id="alert-filter-entity", value=selection.get("entity_id",""), debounce=True, placeholder="All entities")),
                planning.field("Page", dcc.Input(id="alert-server-page", type="number", min=1, step=1, debounce=True,
                                                 value=planning.page_number(selection))),
            ], className="ops-controls planner-filters"),
            dcc.Loading(html.Div(id="alerts-table-container")),
            html.Div([
                html.Button("Export current page", id="btn-export-alerts", n_clicks=0, className="sp-btn sp-btn-outline"),
                html.Button("Export all matching alerts", id="btn-export-all-alerts", n_clicks=0, className="sp-btn sp-btn-outline"),
                dcc.Download(id="download-alerts-csv"), html.Span(id="alert-export-result", role="status"),
            ], className="planner-buttons"),
            html.Details([html.Summary("Supplier groups on this page"), html.Div(id="alerts-grouped-container")]),
        ], className="planner-panel planner-inbox", open=not bool(first_val)),
        dcc.Store(id="alert-current-page"), dcc.Store(id="alert-deep-link", data=first_val),
        html.Div([planning.field("Selected alert", dd("alert-pick", opts, first_val, 720))], className="planner-selection"),
        html.Div(id="claim-message",role="status"),
        dcc.Store(id="alert-sections"),
        html.Div(dcc.Store(id="decision-case-id"), id="alert-detail"),
        dcc.Store(id="alerts-refresh-trigger", data=0),
        action_console,
        audit_panel,
    ], className="planner-workspace planner-alerts")


def scenario_supplier_options(options, eligible):
    """Refresh availability without changing the planner's selected supplier."""
    active = set(eligible)
    suffix = " · No dated open receipts"
    rows = []
    for option in options:
        label = option["label"].removesuffix(suffix)
        rows.append({**option, "label": label if option["value"] in active else label + suffix})
    return sorted(rows, key=lambda option: option["value"] not in active)


def refresh_scenario_suppliers(signal, options):
    if not signal or not options:
        return no_update
    eligible = api("/v1/scenarios/suppliers").get("supplier_ids")
    if eligible is None:
        return no_update
    updated = scenario_supplier_options(options, eligible)
    return updated if updated != options else no_update


def page_scenario(user_prof: dict):
    if not _has_perm(user_prof, "scenarios.run"):
        return err({"_error": "403 Forbidden: Scenario simulation requires Planner permissions or higher."})

    s = portfolio_rows("suppliers")
    presets = api("/v1/scenarios/presets")
    comps_res = portfolio_rows("components")
    opts = [{"label": planning.named_id(r.get("supplier_name"), r["supplier_id"]), "value": r["supplier_id"]}
            for r in s.get("suppliers", [])]
    comp_opts = [{"label": planning.named_id(c.get("component_name"), c["component_id"]), "value": c["component_id"]}
                 for c in comps_res.get("components", [])]
    wh_opts = [{"label": planning.named_id(w.get("warehouse_name"), w["warehouse_id"]), "value": w["warehouse_id"]}
               for w in api("/v1/overview").get("warehouses", [])]
    selection = user_prof.get("selection", {})
    cid, wid, sid = (selection.get(key) for key in ("component_id", "warehouse_id", "supplier_id"))
    for selected, choices in ((cid, comp_opts), (sid, opts), (wid, wh_opts)):
        if selected and all(item["value"] != selected for item in choices):
            choices.append({"label": selected, "value": selected})
    # Keep explicit links intact. A delay alone can only affect an outstanding receipt.
    network_suppliers = list(opts)
    eligible = api("/v1/scenarios/suppliers").get("supplier_ids")
    if eligible is not None:
        opts = scenario_supplier_options(opts, eligible)
    default_supplier = sid or (opts[0]["value"] if opts else None)
    if not (sid or cid or wid) and eligible == [] and comp_opts:
        cid = comp_opts[0]["value"]
    initial_scope = "component" if cid or (wid and not sid) else "supplier"

    def number(label, control_id, default):
        return planning.field(label, dcc.Input(id=control_id, type="number", value=default))

    catalog = presets.get("presets", {})
    preset_cards = []
    for k, p in catalog.items():
        pp = p["params"]
        preset_supplier = pp.get("supplier_id")
        if preset_supplier and all(o["value"] != preset_supplier for o in opts):
            opts.append({"label": preset_supplier, "value": preset_supplier})
        preset_cards.append(html.Div([
            html.Strong(p.get("name", k)),
            html.P(p.get("description", "")),
            html.Div(f"Delay +{pp.get('delay_days', 0):.0f}d · Outage {pp.get('outage_days', 0):.0f}d · "
                     f"Demand {pp.get('demand_change_pct', 0):+.0f}%"),
            html.Button("Use preset", id={"type": "scenario-preset", "key": k}, n_clicks=0, className="sp-btn"),
        ], className="planner-preset"))

    return html.Div([
        planning.title("Scenario Lab", "Compare the current inbound plan with a disruption and a proposed response over 30 days."),
        html.Div([
            html.H3("Stockpoints to simulate"),
            html.Div([
                planning.field("Scope", dd("sc-scope", [{"label": "Supplier disruption", "value": "supplier"},
                    {"label": "Component / criticality", "value": "component"}, {"label": "Regional shock", "value": "region"}],
                      initial_scope)),
                planning.field("Supplier", dd("sc-sup", opts, default_supplier)),
                planning.field("Region", dd("sc-region", [
                    {"label": "All Regions", "value": "ALL"},
                    {"label": "Asia", "value": "Asia"},
                    {"label": "India (Ports & Western DCs)", "value": "India"},
                    {"label": "Europe", "value": "Europe"},
                    {"label": "Americas", "value": "Americas"},
                ], "ALL")),
                planning.field("Criticality", dd("sc-crit", [{"label": "All items", "value": ""},
                    *[{"label": f"Criticality {level}", "value": level} for level in ("A", "B", "C")]], "")),
                planning.field("Component", dcc.Dropdown(id="sc-comp", options=comp_opts, value=cid, placeholder="All components")),
                planning.field("Warehouse (component scope)", dcc.Dropdown(id="sc-wh", options=wh_opts, value=wid,
                                                                           placeholder="All warehouses")),
            ], className=f"ops-scenario-fields planner-scope scope-{initial_scope}", id="scenario-scope-fields"),
            dcc.Store(id="scenario-preset-params", data={k: p["params"] for k, p in catalog.items()}),
            html.Details([html.Summary("Load a disruption preset"), html.Div(preset_cards, className="planner-presets")])
            if preset_cards else planning.notice("Disruption presets are unavailable. Select a scope and enter assumptions below."),
        ], className="planner-panel"),
        html.Div([
            html.Div([
                html.Section([html.H3("Disruption"), html.Div([
                    number("Delay (days)", "sc-delay", 14), number("Outage (days)", "sc-out", 0),
                    number("Demand change (%)", "sc-dem", 0)], className="ops-scenario-fields")]),
                html.Section([html.H3("Mitigation"), html.Div([
                    number("Expedite (days)", "sc-exp", 0), number("Bridging order (days of demand)", "sc-bridge", 0),
                    number("Bridge lead time (days)", "sc-bl", 12), number("Extra buffer (days)", "sc-buf", 0),
                    planning.field("Total extra cost (INR)", dcc.Input(id="sc-cost", type="number", min=0,
                                                                     step=0.01, placeholder="Optional"))],
                         className="ops-scenario-fields")]),
            ], className="planner-assumptions"),
            planning.field("Quote budget (INR)", dcc.Input(id="sc-budget", type="number", min=0,
                                                          step=0.01, placeholder="Optional")),
            html.P("Choose one component and warehouse to see the inventory twin and compare dated quotes. "
                   "The budget limits quotes only."),
            html.Button("Compare scenarios", id="btn-sim", n_clicks=0, className="sp-btn sp-btn-primary"),
        ], className="planner-panel"),
        dcc.Store(id="scenario-live"),
        dcc.Loading(html.Div(id="sc-result")),
        html.Section([
            html.H3("Supplier network impact"),
            html.P("Trace a supplier delay through downstream orders. This comparison uses only the supplier "
                   "and delay below, including suppliers without direct orders."),
            html.Div([
                planning.field("Starting supplier", dcc.Dropdown(id="network-source", options=network_suppliers,
                                                               value=sid, placeholder="Choose a supplier")),
                planning.field("Delay (days)", dcc.Input(id="network-delay", type="number",
                                                         min=0, max=90, step=1, value=14)),
            ], className="ops-scenario-fields"),
            html.Button("Trace impact", id="btn-network", n_clicks=0, className="sp-btn sp-btn-primary"),
            dcc.Loading(html.Div(id="network-result")),
        ], className="planner-panel"),
        html.Section([
            html.H3("Shared budget across warehouses"),
            html.P("Compare one delay across all components and warehouses over 30 days. "
                   "This calculation uses the two fields below, independently of the scenario above."),
            html.Div([
                planning.field("Shared budget (INR)", dcc.Input(id="portfolio-budget", type="number",
                                                             min=0, step=0.01, placeholder="Required")),
                planning.field("Delay (days)", dcc.Input(id="portfolio-delay", type="number",
                                                         min=0, max=90, step=1, value=14)),
            ], className="ops-scenario-fields"),
            html.Button("Allocate budget", id="btn-portfolio", n_clicks=0, className="sp-btn sp-btn-primary"),
            dcc.Loading(html.Div(id="portfolio-result")),
        ], className="planner-panel"),
    ], className="planner-workspace planner-scenario")


def seller_report(rd):
    if rd.get("refresh_pending") and rd.get("status") == "unavailable":
        return [html.H3("Olist seller risk scores")]
    rd_cards = [html.H3("Olist seller risk scores")]
    if failed(rd) or rd.get("status") == "unavailable":
        rd_cards.append(html.P(rd.get("_error") or rd["detail"]))
    else:
        source = {"raw_olist": "Calculated from local Olist order files",
                  "saved_validation": "Saved database benchmark",
                  "packaged_summary": "Packaged benchmark summary"}.get(rd.get("source"), "Olist benchmark")
        count = rd.get("total_sellers_evaluated", rd.get("sellers_scored"))
        rd_cards.append(html.P(" · ".join(filter(None, [source, rd.get("recorded_at"),
                                                        f"{count:,} sellers evaluated" if count is not None else None]))))
        if rd.get("source") == "packaged_summary":
            for band in ("low", "critical"):
                rate = rd.get(f"{band}_avg_late_rate_pct")
                if rate is not None:
                    rd_cards.append(html.P(f"{band.title()} risk · average late rate {rate:.1f}%"))
            rd_cards.append(html.P("Individual seller scores are unavailable in the packaged summary."))
        elif rd.get("top_high_risk_sellers"):
            rd_cards.append(table(pd.DataFrame(rd["top_high_risk_sellers"]),
                                  ["seller_id", "seller_state", "order_count", "late_pct", "mean_delay_days", "score", "level"], 6))

    return rd_cards


def replay_report(bt):
    if bt.get("refresh_pending") and bt.get("status") == "unavailable":
        return html.H3("PortWatch historical replay")
    if failed(bt):
        return err(bt)
    return [
        graph(fig_backtest_timeline(bt), 340),
        html.Small(f"PortWatch replay from the evaluation saved on {fmt_date(bt['recorded_at'])}.")
        if bt.get("source") == "saved_validation" else None,
        planning.notice(bt["message"]) if bt.get("status") == "unavailable" else None,
    ]


def benchmark_panel(name, data, render):
    pending = bool(data.get("refresh_pending"))
    return html.Div([
        dcc.Store(id=f"{name}-pending", data=pending),
        html.Small("Updating from local files…" if pending else "", id=f"{name}-progress", role="status"),
        html.Div(render(data), id=f"{name}-report"),
    ])


def continuous_ui():
    return os.getenv("CONTINUOUS_ENABLED") == "true" and os.getenv("STREAM_MODE") == "factory"


def page_monitoring(user_prof: dict):
    m = api("/v1/models/monitoring")
    bt = api("/v1/backtest?preview=true")
    rd = api("/v1/real-data-track?preview=true")
    fig_psi = fig_psi_drift(m) if not failed(m) else go.Figure()
    return html.Div([
        planning.title("Model Validation", "Review model drift, past disruptions and benchmark results."),
        live.health(api, training=True) if continuous_ui() else None,
        monitoring_summary(m),
        html.Div([graph(fig_psi, 340), benchmark_panel("portwatch", bt, replay_report)], className="sp-report-charts"),
        html.P("PortWatch thresholds were selected after examining the historical period. Factory impact requires its own dated outcome."),
        seller_holdout_panel(),
        benchmark_panel("olist", rd, seller_report),
    ], className="sp-report")


def feed_health_rows(dq):
    sources = {
        "orders": ["ERP orders"], "shipments": ["ERP shipments"], "inventory": ["ERP inventory"],
        "demand": ["ERP demand"], "weather": ["Weather"], "portwatch": ["PortWatch ports", "PortWatch chokepoints"],
        "indicators": ["World Bank indicators", "NY Fed GSCPI"],
    }
    observations = {r["source"]: r.get("last_date") for r in dq.get("freshness", [])}
    rows = []
    for name, connection in (dq.get("feed_connections") or {}).items():
        entry = dict(feed=name, **connection)
        attempted = bool(entry.get("last_attempt_at") or entry.get("last_success_at"))
        if dq.get("demo_scope") and not attempted and entry.get("reason") == "No successful import recorded":
            entry.update(status="No live import recorded", reason="Saved snapshot")
        entry["last_success_at"] = entry.get("last_success_at") or "No recorded success"
        if entry.get("age_hours") is None:
            entry["age_hours"] = "No recorded success"
        if entry.get("rejected") is None:
            entry["rejected"] = "Count unavailable" if attempted else "No recorded import"
        dates = [str(observations[key])[:10] for key in sources.get(name, []) if observations.get(key)]
        entry["latest_stored_event"] = max(dates) if dates else (
            "Directory has no event date" if name == "suppliers" else "No stored observation")
        if entry.get("event_max_date") in (None, "", "unknown"):
            entry["event_max_date"] = "No dated import" if attempted else "No recorded import"
        entry["import_event_date"] = entry.pop("event_max_date")
        rows.append(entry)
    return rows


def page_health(user_prof: dict, *, refresh_sections=False):
    dq = api("/v1/dq/status")
    m = api("/v1/models")
    val = api("/v1/validation")
    runs = api("/v1/pipeline/runs")
    if failed(dq):
        if refresh_sections:
            set_props("health-summary", {"children": err(dq)})
            set_props("health-reports", {"children": []})
            return no_update
        return err(dq)

    fresh = pd.DataFrame(dq.get("freshness", []))
    excluded = (dq.get("demo_scope") or {}).get("excluded_feeds", [])
    if not fresh.empty and excluded:
        fresh.loc[fresh["status"].eq("MISSING") & fresh["source"].isin(excluded), "status"] = "Excluded from fixture"
    if not fresh.empty and "days_behind_erp" in fresh.columns:
        # Section 2.F.4 fix: Never show negative lag days when a source is ahead of ERP
        fresh["lag_display"] = fresh.apply(_format_lag_text, axis=1)
        for column in ("last_date", "available_date"):
            if column in fresh:
                fresh[column] = fresh[column].map(lambda value: str(value)[:10] if pd.notna(value) else "—")

    checks = pd.DataFrame(dq.get("checks", []))
    passed_count = int(checks["passed"].sum()) if "passed" in checks.columns else 0
    total_checks = len(checks)

    frozen = bool(dq.get("demo_scope"))
    feed_rows = feed_health_rows(dq)
    job_options = [{"label": "Refresh executive briefing", "value": "summary"}]
    if not frozen:
        job_options.append({"label": "Refresh scores, alerts and briefing", "value": "score_alerts"})
    admin_pipe_controls = html.Section([
        html.H3("Pipeline jobs"),
        html.P("The portfolio briefing refreshes automatically after sales, scoring and alert changes."
               if continuous_ui() else
               "Each simulated day recalculates scores. Refresh the briefing separately after pausing the simulator."
               if dq["demo_scope"].get("factory") else
               "The demo uses stored scores. You can regenerate its briefing from these records.") if frozen else None,
        row(planning.field("Operation", dd("pipeline-operation", job_options, "summary" if frozen else "score_alerts")),
            html.Button("Queue refresh", id="btn-trigger-pipeline", n_clicks=0, className="sp-btn sp-btn-primary")),
        html.Div(id="pipeline-trigger-msg", role="status"),
        dcc.Store(id="pipeline-submitted"),
        dcc.Interval(id="pipeline-poll", interval=5000),
        html.Div(id="pipeline-job-list"),
    ], className="sp-card") if _has_perm(user_prof, "pipeline.manage") else None

    summary = [
        planning.title("Data Health", "Check feed dates and pipeline results before using a snapshot."),
        live.health(api) if continuous_ui() else None,
        row(
            card("Data quality checks passed", f"{passed_count} / {total_checks}" if total_checks else "No checks recorded",
                 "Includes checks on the loaded snapshot" if frozen else "Latest recorded result for each check"),
        ),
    ]
    controls = [
        *([modes.panel(api)] if os.getenv("MODE_EPOCH") and user_prof.get("role") == "admin" else []),
        *([stream.panel(_has_perm(user_prof, "pipeline.manage"))] if os.getenv("STREAMING_ENABLED") == "true"
          and os.getenv("OPERATING_MODE", "simulation") == "simulation" else []),
        admin_pipe_controls,
        html.Div([
            html.Button("Download Power BI JSON", id="btn-export-powerbi", n_clicks=0, className="sp-btn sp-btn-outline"),
            dcc.Download(id="download-powerbi-json"),
            html.Div(id="powerbi-feedback", role="status"),
        ]) if _has_perm(user_prof, "powerbi.export") else None,
    ]
    parts = [
        html.H4("Batch import history" if continuous_ui() else "Feed connections"),
        html.P("This table tracks logged imports. See Public feed updates for the live connections and "
               "their latest observations.") if continuous_ui() else None,
        html.P("Latest stored event is the newest business or observation date in the database. "
               "Import dates and rejected rows come from the feed’s import log."),
        table(pd.DataFrame(feed_rows),
              ["feed", "status", "latest_stored_event", "rejected", "import_event_date", "last_success_at",
               "age_hours", "sla_hours", "reason"], 10),
        html.Details([html.Summary("Latest ERP imports"),
                      table(pd.DataFrame(dq.get("latest_erp_batches", [])),
                            ["source_system", "entity_type", "file_name", "ingested_at", "status", "rejected_count"], 10)]),
        html.H4("Data Source Freshness vs ERP Watermark"),
        html.P("Freshness compares the observation date with the ERP snapshot. For public feeds, the availability date shows when all records for the latest observation date could be used."),
        table(fresh, [c for c in ["source", "delivery_mode", "last_date", "available_date", "lag_display", "status"] if c in fresh.columns], page_size=12),
        html.H4("Automated Schema & Lineage Checks"),
        table(checks, ["table_name", "check_name", "passed", "details"], 8),
    ]

    val_rows = []
    if not failed(val) and isinstance(val, dict):
        for name, data in val.items():
            metrics = data.get("metrics", {}) if isinstance(data, dict) else {}
            roc = metrics.get("xgboost_calibrated", {}).get("roc_auc") or metrics.get("logistic_regression", {}).get("roc_auc") or metrics.get("roc_auc")
            pr = metrics.get("xgboost_calibrated", {}).get("pr_auc") or metrics.get("logistic_regression", {}).get("pr_auc") or metrics.get("pr_auc")
            if name == "demand_forecast" and "WAPE" in metrics.get("ensemble", {}):
                metric, value = "Ensemble weighted forecast error", f"{metrics['ensemble']['WAPE']:.1%}"
            elif name == "historical_backtests" and "red_sea_alert_date" in metrics.get("summary", {}):
                metric, value = "Red Sea historical alert date", metrics["summary"]["red_sea_alert_date"]
            elif name == "model_monitoring" and "current_brier" in metrics.get("calibration", {}):
                metric, value = "Current Brier score", metrics["calibration"]["current_brier"]
            elif roc is not None or pr is not None:
                metric = "Classification performance"
                value = ", ".join(f"{label} {v:.4f}" for label, v in (("ROC AUC", roc), ("PR AUC", pr)) if v is not None)
            else:
                metric, value = "Recorded measures", ", ".join(metrics.keys()) or "No metrics recorded"
            val_rows.append({
                "model_name": name,
                "created_at": str(data.get("created_at", ""))[:19],
                "measure": metric, "result": str(value),
            })
    if val_rows:
        parts.append(html.Details([html.Summary("Model validation benchmarks"), table(pd.DataFrame(val_rows), page_size=8)]))
    if dq.get("stockpoint_gaps"):
        parts.append(html.Div([
            html.H4("Missing daily warehouse scores"),
            html.P("The latest 50 gaps are shown. Each gap restarts the consecutive-day count for raising or clearing a warehouse alert. Open alerts stay open across gaps."),
            table(pd.DataFrame(dq["stockpoint_gaps"]), ["component_id", "warehouse_id", "missing_from", "missing_to", "missing_days"], 8),
        ]))
    elif "stockpoint_gaps" in dq:
        parts.extend([html.H4("Daily warehouse scores"), html.P("No gaps detected over the scored period.")])
    if frozen and dq.get("snapshot_models"):
        parts.append(html.Details([html.Summary("Model versions recorded on snapshot scores"),
                                   table(pd.DataFrame(dq["snapshot_models"]), page_size=6)]))
    if not failed(m) and (m.get("models") or not frozen):
        parts.append(html.Details([html.Summary("Production champion models"), table(pd.DataFrame(m["models"]), page_size=6)
                                   if m.get("models") else html.P("No model has been registered as a production champion.")]))
    if not failed(runs):
        parts.append(html.Details([html.Summary("Pipeline execution runs"), table(pd.DataFrame(runs["runs"]), ["run_id", "dag_id", "started_at", "status", "notes"], 6)
                                   if runs.get("runs") else html.P("No pipeline has run in this database yet.")]))

    for label, response, permission in (("Model validation benchmarks", val, "monitoring.read"),
                                        ("Production champion models", m, "monitoring.read"),
                                        ("Pipeline execution runs", runs, "lineage.read")):
        if failed(response) and _has_perm(user_prof, permission):
            parts.extend([html.H4(label), err(response)])
    if refresh_sections:
        # Keep command responses, job polling, downloads and operation selection mounted.
        set_props("health-summary", {"children": summary})
        set_props("health-reports", {"children": parts})
        return no_update
    return html.Div([html.Div(summary, id="health-summary"), *controls,
                     html.Div(parts, id="health-reports")], className="sp-report")


def page_audit(user_prof: dict):
    if not _has_perm(user_prof, "audit.read"):
        return err({"_error": "403 Forbidden: Audit Trail requires Manager or Admin permissions."})
    aud = api("/v1/audit?limit=200")
    if failed(aud):
        return err(aud)
    df = pd.DataFrame(aud.get("audit", []))
    cols = [c for c in ["audit_id", "event_time", "user_name", "action", "alert_id", "details"] if c in df.columns]
    return html.Div([
        planning.title("Audit History", "Review the employee, time and details for recorded workspace actions."),
        html.Div(table(df, cols, 20), className="sp-card"),
    ], className="sp-report")


def page_admin(user_prof: dict):
    if not _has_perm(user_prof, "users.manage"):
        return err({"_error": "403 Forbidden: Administrator permissions required."})

    return html.Div([
        planning.title("Users and Access", "Review access requests and manage employee roles."),
        dcc.Interval(id="admin-directory-tick", interval=15000, disabled=not continuous_ui()),
        html.Small("Live directory updates with a 15-second backup check." if continuous_ui() else "",
                   id="admin-directory-status", role="status"),
        dcc.Store(id="admin-requests-state", data=api("/v1/admin/access-requests")),
        dcc.Store(id="admin-users-state", data=api("/v1/admin/users")),

        html.Div([
            html.H3("Pending access requests"),
            row(
                dd("admin-req-pick", [], width=400, placeholder="Select a pending request"),
                dd("admin-assign-role", [
                    {"label": "Assign: Viewer", "value": "viewer"},
                    {"label": "Assign: Planner", "value": "planner"},
                    {"label": "Assign: Manager", "value": "manager"},
                    {"label": "Assign: Admin", "value": "admin"},
                ], width=190, placeholder="Assigned role"),
                dcc.Input(id="admin-req-note", placeholder="Review note / justification", className="sp-input", style={"width": 240}),
                html.Button("Approve and issue token", id="btn-admin-approve", n_clicks=0, className="sp-btn sp-btn-primary"),
                html.Button("Reject request", id="btn-admin-reject", n_clicks=0, className="sp-btn sp-btn-outline"),
            ),
            html.Div(id="admin-req-result", style={"marginBottom": 12}),
            html.Div(id="admin-requests-table"),
        ], className="sp-card", style={"marginBottom": 20}),

        html.Div([
            html.H3("Employee directory"),
            row(
                dd("admin-user-pick", [], width=400, placeholder="Select an employee", clearable=True),
                dd("admin-user-role", [
                    {"label": "Role: Viewer", "value": "viewer"},
                    {"label": "Role: Planner", "value": "planner"},
                    {"label": "Role: Manager", "value": "manager"},
                    {"label": "Role: Admin", "value": "admin"},
                ], width=170, placeholder="Employee role"),
                dd("admin-user-status", [
                    {"label": "Status: Active", "value": "active"},
                    {"label": "Status: Disabled", "value": "disabled"},
                    {"label": "Status: Pending activation", "value": "pending_activation", "disabled": True},
                ], width=200, placeholder="Employee status"),
                html.Button("Update Employee Access", id="btn-admin-user-update", n_clicks=0, className="sp-btn sp-btn-primary"),
            ),
            html.Div(id="admin-user-result", style={"marginBottom": 12}),
            html.Div(id="admin-users-table"),
        ], className="sp-card"),
    ], className="sp-report")


# ----------------------------------------------------------------------------- Navigation Registry (Permission-Gated)
NAV_PAGES = [
    ("overview", "Overview", "Operations", "dashboard.read", page_overview),
    ("alerts", "Alerts & Actions", "Operations", "alerts.read", page_alerts),
    ("inventory", "Inventory & Demand", "Operations", "inventory.read", lambda user: planning.inventory(user, api)),
    ("shipments", "Shipments", "Operations", "shipments.read", lambda user: planning.shipments(user, api)),
    ("suppliers", "Suppliers", "Operations", "suppliers.read", page_suppliers),
    ("imports","Warehouse imports","Operations","erp.ingest",warehouse_work.import_page),
    ("orders", "Orders", "Operations", "orders.read", lambda user: planning.orders(user, api)),
    ("scenarios", "Scenario Lab", "Planning", "scenarios.run", page_scenario),
    ("scorecard", "Executive Scorecard", "Planning", "scorecard.read", page_scorecard),
    ("health", "Data Health", "Assurance", "lineage.read", page_health),
    ("monitoring", "Model Validation", "Assurance", "monitoring.read", page_monitoring),
    ("audit", "Audit History", "Assurance", "audit.read", page_audit),
    ("admin", "Users and Access", "Administration", "users.manage", page_admin),
]
PAGE_MAP = {k: (title, icon, perm, fn) for k, title, icon, perm, fn in NAV_PAGES}


def build_workspace_shell(user_prof: dict, active_page: str) -> html.Div:
    perms = set(user_prof.get("permissions") or [])
    nav_links = []
    previous_group = None
    for key, title, group, req_perm, _ in NAV_PAGES:
        if req_perm in perms:
            cls = "sp-nav-link active" if key == active_page else "sp-nav-link"
            if previous_group != group:
                nav_links.append(html.Div(group, className="sp-nav-group"))
                previous_group = group
            nav_links.append(dcc.Link([
                html.I(className=f"sp-nav-icon icon-{key}", **{"aria-hidden": "true"}),
                html.Span(title),
            ], href=f"/app/{key}", className=cls))

    full_name = user_prof.get("full_name") or user_prof.get("user") or "Workspace user"
    initials = "".join(part[0] for part in full_name.split()[:2]).upper()
    role = (user_prof.get("role") or "viewer").replace("_", " ").title()
    sidebar = html.Aside([
        dcc.Link([html.Img(src="/assets/brand-mark.svg", alt=""), "SupplyPulse"],
                 href="/app/overview", className="sp-brand"),
        html.Nav(nav_links, className="desktop-nav", **{"aria-label": "Workspace navigation"}),
        html.Details([
            html.Summary([html.I(className="sp-menu-lines"), "Menu"]),
            html.Nav(nav_links, **{"aria-label": "Workspace navigation"}),
        ], className="mobile-nav", key=f"menu-{active_page}"),
        html.Div([html.Span(initials, className="sp-avatar", **{"aria-hidden": "true"}),
                  html.Div([html.Strong(full_name), html.Small(role)])], className="sp-account"),
    ], className="sp-sidebar")

    page_name, section = PAGE_MAP[active_page][:2] if active_page in PAGE_MAP else ("Page not found", "Workspace")
    topbar = html.Header([
        html.Div([html.Span(section), html.I(className="sp-breadcrumb-slash"), html.Strong(page_name)],
                 className="sp-breadcrumb"),
        html.Div([
            case_updates.bell(),
            html.Div(id="top-banner-container", children=build_topbar_badges()),
            html.Button("Sign out", id="btn-logout", n_clicks=0, className="sp-signout",
                        title=f"Sign out of {full_name} ({role})"),
        ], className="sp-top-actions"),
    ], className="sp-topbar")

    if active_page not in PAGE_MAP:
        page_body = html.Div("Page not found.")
    else:
        title, _, req_perm, render_fn = PAGE_MAP[active_page]
        if req_perm not in perms:
            page_body = err({"_error": f"403 Forbidden: Your assigned role ('{user_prof.get('role')}') does not grant permission '{req_perm}'."})
        else:
            page_body = render_fn(user_prof)

    return html.Div([
        dcc.Interval(id="banner-interval", interval=60000, n_intervals=0),
        sidebar,
        html.Div([
            topbar,
            *([html.Div([dcc.Interval(id="mode-clock", interval=5000),
                         html.Strong("Checking operating date...", id="mode-status")],
                        style={"padding": "9px 4%", "background": "#e0f4ed", "color": "#17453d"})]
              if os.getenv("MODE_EPOCH") else []),
            html.Main([
                html.Div([dcc.Interval(id="proposal-notice-poll", interval=15000),
                          html.Div(id="proposal-notice", role="status")], className="ops-links")
                if active_page != "alerts" and "alerts.acknowledge" in perms else None,
                live.display(user_prof, active_page, page_body) if continuous_ui() and "dashboard.read" in perms else page_body,
            ], className="sp-content"),
        ], className="sp-main"),
    ], className="sp-shell")


# ----------------------------------------------------------------------------- App Initialization & Security
app = Dash(__name__, suppress_callback_exceptions=True, title="SupplyPulse | Enterprise Supply Chain Intelligence")
proposals.register(app, api, _get_session_user)
case_updates.register(app,api)
if continuous_ui():
    live.register(app, api, _refresh_session_user, PAGE_MAP)
    app.callback(Output("sc-sup", "options"), Input("live-render", "data"),
                 State("sc-sup", "options"), prevent_initial_call=True)(refresh_scenario_suppliers)

planning.register_callbacks(app, lambda path, **kwargs: api(path, **kwargs))
warehouse_work.register(app, api)
app.clientside_callback(
    """function(iso) {
        if (!iso) return window.dash_clientside.no_update;
        const time = new Date(iso);
        if (Number.isNaN(time.getTime())) return window.dash_clientside.no_update;
        return new Intl.DateTimeFormat(undefined, {dateStyle: "medium", timeStyle: "long"}).format(time);
    }""",
    Output({"type": "decision-time", "row": MATCH}, "children"),
    Input({"type": "decision-time", "row": MATCH}, "dateTime"),
)

_flask_secret = os.getenv("DASH_SESSION_SECRET") or os.getenv("API_TOKEN")
if not _flask_secret:
    if os.getenv("ENVIRONMENT", "demo").lower() == "production":
        raise RuntimeError("SECURITY ERROR: API_TOKEN or DASH_SESSION_SECRET is required in production.")
    _flask_secret = secrets.token_hex(32)

app.server.session_interface = DatabaseSessionInterface()
server = app.server
app.server.secret_key = _flask_secret
app.server.config.update(
    SESSION_COOKIE_NAME="sp_ui_session" + os.getenv("MODE_EPOCH", ""),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=(os.getenv("ENVIRONMENT", "demo").lower() == "production"),
    PERMANENT_SESSION_LIFETIME=timedelta(hours=24),
)

if os.getenv("STREAMING_ENABLED") == "true":
    stream.register(app, api)

if os.getenv("MODE_EPOCH"):
    from supplypulse.dashboard import modes

    modes.register(app, api)

    @app.server.get("/workspace-revision")
    def workspace_revision():
        return {"epoch": os.environ["MODE_EPOCH"]}

    app.index_string = app.index_string.replace("</head>", """
        <script>
        const revision = "CURRENT_EPOCH";
        setInterval(async () => {
            try {
                const reply = await fetch("/workspace-revision", {cache:"no-store"});
                if (reply.ok && (await reply.json()).epoch !== revision) location.replace("/login");
            } catch {}
        }, 2500);
        </script></head>""".replace("CURRENT_EPOCH", os.environ["MODE_EPOCH"]))


@app.callback(
    Output("overview-title", "children"), Output("overview-metrics", "children"),
    Output("stockpoint-scope", "data"), Output("overview-priority", "children"),
    Output("overview-secondary", "children"), Output("overview-version", "data"),
    Output("overview-status", "children"), Output("stockpoint-panel", "children", allow_duplicate=True),
    Input("overview-tick", "n_intervals"), Input("live-render", "data", allow_optional=True),
    State("stockpoint-scope", "data"), State("stockpoint-count", "n_clicks"),
    State("overview-version", "data"), prevent_initial_call=True,
    running=[(Output("overview-tick", "disabled"), True, False)],
)
def update_overview(tick, signal, scope, clicks, previous):
    return refresh_overview(tick, scope, clicks, previous)


def refresh_overview(tick, scope, clicks, previous):
    unchanged = (no_update,) * 6
    profile = _get_session_user()
    if not profile or not _has_perm(profile, "dashboard.read"):
        return (*unchanged, "Session ended. Sign in again to refresh.", no_update)
    warehouse = scope.get("warehouse_id")
    data = overview_inputs(warehouse, polling=True)
    if failed(data):
        if str(data["_error"]).startswith(("401:", "403:")):
            return (*unchanged, "Session ended. Sign in again to refresh.", no_update)
        return (*unchanged, "Refresh failed. Showing previous figures and retrying in 10 seconds.", no_update)
    version = overview_version(data)
    status = "Live updates with a 10-second backup check" if continuous_ui() else "Updates automatically every 10 seconds"
    updates = unchanged
    if previous != version:
        sections = overview_sections(profile, warehouse, **data, clicks=clicks or 0)
        scope = sections[2]
        updates = (*sections, version)
    # A related alert can change status without changing the four totals or the top queue.
    # Send the expanded table in the same response so no old row lingers below new totals.
    detail = warehouse_work.stockpoint_detail(api, scope) if (clicks or 0) % 2 else no_update
    return (*updates, status, detail)


def register_benchmark(name, path, render):
    @app.callback(Output(f"{name}-report", "children"), Output(f"{name}-progress", "children"),
                  Input(f"{name}-pending", "data"))
    def finish_benchmark(pending):
        if not pending:
            return no_update, no_update
        result = api(path)
        if failed(result):
            return no_update, "Could not update from local files. Reopen Model Validation to retry."
        return render(result), ""


register_benchmark("portwatch", "/v1/backtest", replay_report)
register_benchmark("olist", "/v1/real-data-track", seller_report)


@app.callback(Output("overview-map-selection", "children"), Input("overview-logistics-map", "clickData"),
              prevent_initial_call=True)
def selected_map_marker(click_data):
    points = (click_data or {}).get("points") or []
    return points[0].get("customdata", no_update) if points else no_update


@app.server.before_request
def protect_browser_mutations():
    expected = os.getenv("PUBLIC_BASE_URL", "http://localhost:8050").rstrip("/")
    # Use one session origin for local demo pages before Dash sends its first POST.
    if (request.method == "GET" and os.getenv("ENVIRONMENT") == "demo"
            and "text/html" in request.headers.get("Accept", "")):
        target = urlsplit(expected)
        current = urlsplit(request.host_url)
        if (target.scheme == current.scheme == "http" and target.port == current.port
                and {target.hostname, current.hostname} == {"localhost", "127.0.0.1"}):
            return redirect(expected + request.full_path.removesuffix("?"))
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("Origin")
        if (origin and origin != expected) or (not origin and os.getenv("ENVIRONMENT") == "production"):
            abort(403)


app.layout = html.Div([
    dcc.Location(id="url", refresh=False),
    dcc.Store(id="auth-navigation"),
    dcc.Store(id="target-alert-store"),
    html.Div(id="root-router-view"),
])


# ----------------------------------------------------------------------------- Primary Router
def _workspace_key(path):
    if path in ("/app", "/dashboard"):
        return "overview"
    key = path.removeprefix("/app/")
    return key if path.startswith("/app/") and key in PAGE_MAP else None


def _login_destination(pathname, search, fragment):
    path = (pathname or "").rstrip("/")
    if _workspace_key(path) is None:
        return "/app/overview"
    return path + (search or "") + (fragment or "")


@app.callback(
    Output("root-router-view", "children"),
    Output("target-alert-store", "data"),
    Input("url", "pathname"),
    Input("url", "search"),
)
def route_request(pathname, search):
    path = (pathname or "/").rstrip("/") or "/"
    qs = parse_qs((search or "").lstrip("?"))
    alert_id = qs.get("alert_id", [None])[0]
    target_aid = int(alert_id) if alert_id and alert_id.isdigit() else no_update

    # Public routes (always accessible without login)
    if path == "/":
        return page_landing(), no_update
    if path == "/request-access":
        return page_request_access(), no_update
    if path == "/activate":
        return page_activate(search), no_update
    if path == "/login":
        prof = _refresh_session_user()
        if prof:
            return dcc.Location(id="signed-in-redirect", href="/app/overview", refresh=True), no_update
        return page_login(), no_update

    page_key = _workspace_key(path)
    if page_key is None:
        return html.Main([html.H2("Page not found"), dcc.Link("Open SupplyPulse", href="/")], className="sp-content"), no_update

    prof = _refresh_session_user()
    if not prof:
        return page_login(), no_update

    selection = {key: vals[0] for key, vals in qs.items() if vals}
    return build_workspace_shell({**prof, "selection": selection}, page_key), target_aid


# ----------------------------------------------------------------------------- Public Auth Callbacks
app.clientside_callback(
    """function(destination) {
        if (destination) window.location.replace(destination);
        return window.dash_clientside.no_update;
    }""",
    Output("url", "href"), Input("auth-navigation", "data"), prevent_initial_call=True,
)


@app.callback(
    Output("login-feedback", "children"),
    Output("auth-navigation", "data"),
    Input("btn-login-submit", "n_clicks"),
    Input("login-password", "n_submit"),
    State("login-username", "value"),
    State("login-password", "value"),
    State("url", "pathname"),
    State("url", "search"),
    State("url", "hash"),
    prevent_initial_call=True,
)
def handle_login(n, submitted, username, password, pathname, search, fragment):
    if not n and not submitted:
        return no_update, no_update
    if not username or not password:
        return err({"_error": "Enter both your work email/username and personal password."}), no_update

    res = api_public("/v1/auth/login", "post", json={"username": username.strip(), "password": password})
    if failed(res):
        return err(res), no_update

    if res.get("role") == "service":
        return err({"_error": "Service identities are restricted to machine-to-machine API automation."}), no_update

    if has_request_context():
        app.server.session_interface.regenerate(session)
        session.permanent = True
        session["api_token"] = res["access_token"]
        session["user_profile"] = {
            "user": res.get("user"),
            "email": res.get("email"),
            "full_name": res.get("full_name"),
            "role": res.get("role"),
            "department": res.get("department"),
            "permissions": res.get("permissions", []),
            "session_id": res.get("session_id"),
        }
    return html.Div("Opening workspace…", role="status"), _login_destination(pathname, search, fragment)


@app.callback(
    Output("login-forgot-panel", "style"),
    Input("btn-toggle-forgot", "n_clicks"),
    State("login-forgot-panel", "style"),
    prevent_initial_call=True,
)
def toggle_forgot_panel(n, cur_style):
    is_hidden = (cur_style or {}).get("display") == "none"
    return {"display": "block"} if is_hidden else {"display": "none"}


@app.callback(
    Output("fp-feedback", "children"),
    Input("btn-fp-send", "n_clicks"),
    Input("btn-fp-confirm", "n_clicks"),
    State("fp-email", "value"),
    State("fp-token", "value"),
    State("fp-newpw", "value"),
    prevent_initial_call=True,
)
def handle_forgot_password(n1, n2, email, tok, newpw):
    which = callback_context.triggered_id
    if which == "btn-fp-send":
        res = api_public("/v1/auth/forgot-password", "post", json={"work_email": (email or "").strip()})
        if failed(res):
            return err(res)
        msg = res.get("message", "Reset instructions sent.")
        if res.get("dev_reset_token"):
            msg += f" Dev token: {res['dev_reset_token']}"
        return html.Div(msg, style={"background": "#eff6ff", "padding": 10, "borderRadius": 6, "fontSize": 12.5, "color": "#1e40af"})
    if which == "btn-fp-confirm":
        res = api_public("/v1/auth/reset-password", "post", json={"work_email": (email or "").strip(), "reset_token": (tok or "").strip(), "new_password": newpw or ""})
        if failed(res):
            return err(res)
        return html.Div("Password updated! Sign in above.", style={"background": "#ecfdf5", "padding": 10, "borderRadius": 6, "fontSize": 12.5, "color": "#065f46"})
    return no_update


@app.callback(
    Output("auth-navigation", "data", allow_duplicate=True),
    Input("btn-logout", "n_clicks"),
    prevent_initial_call=True,
)
def handle_logout(n):
    if not n:
        return no_update
    tok = _get_session_token()
    if tok:
        api("/v1/auth/logout", "post", token_override=tok)
    if has_request_context():
        session.clear()
    return "/login"


@app.callback(
    Output("request-feedback", "children"),
    Input("btn-request-submit", "n_clicks"),
    State("req-name", "value"),
    State("req-email", "value"),
    State("req-company", "value"),
    State("req-dept", "value"),
    State("req-role", "value"),
    State("req-reason", "value"),
    prevent_initial_call=True,
)
def handle_request_access(n, name, email, company, dept, role, reason):
    if not n:
        return no_update
    res = api_public(
        "/v1/auth/request-access",
        "post",
        json={
            "full_name": name or "",
            "work_email": email or "",
            "company": company or "SupplyPulse Enterprise",
            "department": dept or "",
            "requested_role": role or "planner",
            "reason": reason or "",
        },
    )
    if failed(res):
        return err(res)
    return html.Div([
        html.B(f"Request #{res.get('request_id')} Submitted — Status: Pending Administrator Approval"),
        html.P(f"Requested role '{res.get('requested_role')}' is awaiting verification for {res.get('work_email')}. An Admin will assign your final role and send your activation link.", style={"margin": "6px 0 0 0", "fontSize": 12.5}),
    ], style={"background": "#ecfdf5", "border": "1px solid #10b981", "color": "#065f46", "padding": 12, "borderRadius": 8, "fontSize": 13})


@app.callback(
    Output("activate-feedback", "children"),
    Input("btn-activate-submit", "n_clicks"),
    State("act-email", "value"),
    State("act-token", "value"),
    State("act-password", "value"),
    State("act-confirm", "value"),
    prevent_initial_call=True,
)
def handle_activate_account(n, email, tok, pw, conf):
    if not n:
        return no_update
    if not pw or pw != conf:
        return err({"_error": "Passwords do not match."})
    res = api_public(
        "/v1/auth/activate",
        "post",
        json={"work_email": (email or "").strip(), "activation_token": (tok or "").strip(), "new_password": pw},
    )
    if failed(res):
        return err(res)
    return html.Div([
        html.B(f"Account Activated for {res.get('full_name')} ({res.get('role', '').upper()})!"),
        html.P(dcc.Link("Sign in to your account", href="/login"), className="pub-form-note"),
    ], style={"background": "#ecfdf5", "border": "1px solid #10b981", "color": "#065f46", "padding": 12, "borderRadius": 8})


# ----------------------------------------------------------------------------- Protected Workspace Callbacks
app.clientside_callback(
    "function(scope) { return 'ops-scenario-fields planner-scope scope-' + scope; }",
    Output("scenario-scope-fields", "className"), Input("sc-scope", "value"),
)


@app.callback(Output("top-banner-container", "children"), Input("banner-interval", "n_intervals"))
def update_banner_periodically(n):
    return build_topbar_badges()


def briefing_content(result):
    if failed(result):
        return err(result)
    text = result.get("summary_text") or result.get("summary")
    if not text:
        return html.P("No briefing has been generated yet.")
    return [html.Small(f"{result.get('engine') or 'Engine unavailable'} · {fmt_date(result.get('as_of_date'))}"),
            dcc.Markdown(text)]


@app.callback(Output("briefing-content", "children"), Output("summary-msg", "children"), Input("btn-summary", "n_clicks"),
              running=[(Output("btn-summary", "disabled"), True, False)], prevent_initial_call=True)
def regenerate_summary(n):
    if not n:
        return no_update, no_update
    r = api("/v1/summary/generate", "post")
    if failed(r):
        return no_update, err(r)
    return briefing_content(r), "Briefing pending." if r.get("engine") == "pending" else "Briefing updated."


@app.callback(Output("sup-detail", "children"), Input("sup-pick", "value"))
def supplier_detail(sid):
    if not sid:
        return html.Div()
    s = api(f"/v1/suppliers/{sid}")
    if failed(s):
        return planning.notice(f"Supplier {sid} could not be loaded. {s['_error']}")
    h = api(f"/v1/suppliers/{sid}/history?days=300")
    lt = api(f"/v1/leadtime/{sid}?days=300")
    br = api(f"/v1/graph/blast-radius/{sid}")

    subs = {k.replace("_sub", "").replace("leadtime", "Lead Time").replace("port", "Port").title(): float(v)
            for k, v in s.items() if k.endswith("_sub") and v is not None}
    top_drivers = ", ".join(f"{k} {v:.0f}" for k, v in sorted(subs.items(), key=lambda kv: -kv[1])[:3])

    latest_delivery = (lt.get("series") or [{}])[-1]
    exposure = br.get("daily_value_at_risk")
    sole_sources = br.get("sole_source_components")
    info = [
        card("Risk Score", planning.fmt(s.get("score"), precision=1), (fmt_level_badge(s.get("level")) or "No current score")
             + (f" · Drivers: {top_drivers}" if top_drivers else ""), LEVEL_COLOR.get(s.get("level"), "#6b7785")),
        card("7-Day Trend", f"{s['change_7d']:+.1f} pts" if s.get("change_7d") is not None else "Unavailable"),
        card("Disruption probability", planning.pct(s.get("ml_disruption_prob"))),
        card("On time and in full", planning.fmt(latest_delivery.get("otif_30d"), "%", 1), "30-day delivery history"),
        card("Mean delivery delay", planning.fmt(latest_delivery.get("delay_mean_14d"), " days", 1), "14-day delivery history"),
        card("Daily sourced value", inr_short(exposure) if exposure is not None else "Unavailable", "Usage × unit cost × sourcing share"),
        card("Components supplied", len(s.get("components", [])), f"{sole_sources} sole-source" if sole_sources is not None else "Single-source count unavailable"),
    ]
    return html.Div([
        html.H3(planning.named_id(s.get("supplier_name"), sid)),
        row(*info),
        html.Div([graph(fig_subscores(s)) if s.get("score") is not None else None,
                  graph(fig_history(h["history"], f"{sid}: Score History")) if h.get("history") else None],
                 className="ops-charts"),
        graph(fig_leadtime(lt["series"])) if lt.get("series") else planning.notice("Delivery history unavailable for this supplier."),
        html.Nav([planning.link("Open purchase orders", "orders", supplier_id=sid)], className="ops-links"),
        html.H4("Dependent components"),
        html.Ul([html.Li(f"{r['component_id']} · simulated standby supplier {r['supplier_id']} · "
                         f"{r['daily_units']} units/day shared across warehouses · {r['lead_days']} days lead time")
                 for r in br.get("standby_agreements", [])]) if br.get("standby_agreements") else None,
        html.Nav([planning.link(f"{c['component_name']} ({c['component_id']})", "inventory", component_id=c["component_id"])
                  for c in s.get("components", [])], className="ops-links"),
    ])


app.clientside_callback(
    "function(state) { return state !== 'verified_complete'; }",
    Output("action-savings-field", "hidden"), Input("action-next-state", "value"),
)


@app.callback(Output("action-feedback", "children"), Output("alerts-refresh-trigger", "data", allow_duplicate=True),
              Input("action-submit", "n_clicks"), State("action-alert", "data"), State("action-next-state", "value"),
              State("action-owner", "value"), State("action-due", "value"),
              State("action-reference", "value"), State("action-result", "value"),
              State("action-savings", "value"), State("action-confirm", "value"),
              State("alerts-refresh-trigger", "data"), prevent_initial_call=True)
def record_action(n, aid, state, owner, due, reference, result, savings, confirm, refresh_count):
    if not n or not aid:
        return no_update, no_update
    if not state:
        return "Choose the next action state before recording an update.", no_update
    body = {"state": state, "confirm": "yes" in (confirm or []), "owner": owner or None,
            "due_date": due or None, "workflow_reference": reference or None,
            "observed_result": result or None, "realized_savings": savings if state == "verified_complete" else None}
    response = api(f"/v1/alerts/{aid}/action", "patch", json=body)
    if failed(response):
        return err(response), no_update
    return html.P("Recorded state: " + response["state"]), (refresh_count or 0) + 1


@app.callback(Output("planner-review-result", "children"), Output("alerts-refresh-trigger", "data", allow_duplicate=True),
              Input("planner-review-save", "n_clicks"), State("decision-case-id", "data"),
              State("alert-pick", "value"), State("planner-review-outcome", "value"),
              State("planner-review-note", "value"), State("alerts-refresh-trigger", "data"),
              prevent_initial_call=True)
def save_planner_review(clicks, alert_id, selected_id, outcome, note, refresh):
    if not clicks or not alert_id or not outcome:
        return no_update, no_update
    if selected_id != alert_id:
        return "Wait for the selected case to load.", no_update
    result = api(f"/v1/alerts/{alert_id}/review", "put", json={"outcome": outcome, "note": note or None})
    return (err(result), no_update) if failed(result) else ("Review saved.", (refresh or 0) + 1)


@app.callback(Output("alert-detail", "children"), Output("alert-sections", "data"),
              Input("alert-pick", "value"), Input("alerts-refresh-trigger", "data"), State("alert-sections", "data"))
def refresh_detail(aid, refresh_count, previous):
    view = alert_detail(aid, refresh_count)
    profile = _get_session_user() or {}
    editable = getattr(view, "data-editable", False)
    if profile.get("role") == "planner":
        set_props("record-decision", {"hidden": not editable})
        if not editable or not previous or previous.get("alert") != aid:
            set_props("op-note", {"value": ""})
            set_props("bulk-ack-ids", {"value": []})
            set_props("op-pending", {"data": None})
    if not aid or not continuous_ui() or getattr(view["decision-case-id"], "data", None) != aid:
        return view, None
    # Compare server-rendered defaults only. Drafts stay in the mounted controls
    # and never get copied to a different case, proposal revision or workflow state.
    stamps = [hashlib.sha256(json.dumps(part, cls=PlotlyJSONEncoder).encode()).hexdigest()
              for part in view.children]
    current = dict(alert=aid, sections=stamps, editable=editable)
    if not previous or previous.get("alert") != aid or len(previous.get("sections", [])) != len(stamps):
        return view, current
    patch = Patch()
    for index, part in enumerate(view.children):
        if stamps[index] == previous["sections"][index]:
            continue
        if getattr(part, "id", None) == "commitment-editor" and previous.get("editable") == current["editable"]:
            set_props("promise-results", {"children": part["promise-results"].children})
            continue
        patch["props"]["children"][index] = part
    return patch, current


def decision_history(aid, a):
    records = api(f"/v1/alerts/{aid}/history")
    if failed(records):
        history = err(records)
    else:
        entries = []
        identity = " · ".join(filter(None, (f"Alert #{aid}", a.get("entity_id"), a.get("warehouse_id"))))
        for index, item in enumerate(records["history"]):
            details = item.get("details") or {}
            action = details.get("selected_action") or {}
            raw = item.get("raw_event_time") or item.get("event_time") or "Unavailable"
            iso = item.get("zoned_event_time")
            entries.append(html.Li([
                html.Div(identity, className="decision-case"),
                html.Strong(item["action"].replace("_", " ").capitalize()),
                html.Div([item["user_name"], " · ",
                          html.Time(iso or raw, dateTime=iso, id={"type": "decision-time", "row": index})]),
                html.P(action["title"] + " · " + action["description"]) if action else None,
                html.P(details["outcome"].replace("_", " ").capitalize()) if details.get("outcome") else None,
                html.P(details["note"]) if details.get("note") else None,
                html.Details([html.Summary("Recorded timestamp"),
                              html.Code(f"{raw} · database time zone {item.get('database_timezone') or 'unrecorded'}")]),
            ], className="decision-entry"))
        scope = "Your decisions on this alert" if records["scope"] == "my_decisions" else "Decisions on this alert"
        history = html.Div([html.P(scope), html.Ul(entries) if entries else html.P("No recorded decisions in this view.")])
    return html.Section([html.H3("Decision history"), history], id="decision-history", className="planner-panel")


def alert_detail(aid, refresh_count=None):
    if aid is None:
        return html.Div([dcc.Store(id="decision-case-id"), html.P("Select an alert from the inbox above.")])
    ev = api(f"/v1/alerts/{aid}/evidence?include_current=true")
    if failed(ev):
        return html.Div([dcc.Store(id="decision-case-id"), err(ev)])

    from supplypulse.dashboard.action_panel import action_panel
    a = ev.get("alert", {})
    profile = _get_session_user()
    viewer = (profile or {}).get("role") == "viewer"
    editable = _has_perm(profile, "alerts.acknowledge") and planner_access(
        profile.get("role"), profile.get("user"), a.get("assigned_owner"))
    action_state = {} if viewer else api(f"/v1/alerts/{aid}/action")
    tracking = None if viewer else action_panel(action_state, api(f"/v1/alerts/{aid}/deliveries"),
                                                editable,
                                                {"component_id": a["entity_id"], "warehouse_id": a["warehouse_id"]}
                                                if a.get("entity_type") == "component" and a.get("warehouse_id")
                                                and editable and _has_perm(profile, "inventory.receive") else None)
    can_approve = (a.get("status")!="resolved" and _has_perm(profile, "mitigations.approve") and not action_state.get("proposal_version")
                   and action_state.get("state") in ("proposed", "approved", "rejected"))
    lines = html.Ul([html.Li([html.B(str(e.get("event_time", ""))[:10] + " "), str(e.get("description", "")),
                              html.Small([" · ", html.A("IMF PortWatch · Daily Chokepoints Data", href=e["source"],
                                                       target="_blank", rel="noopener noreferrer")])
                              if e.get("signal_type") == "public_route_context" and
                              str(e.get("source")).startswith("https://services9.arcgis.com/weJ1QsnbMYJlCHdG/")
                              else html.Small(" · " + str(e.get("source") or "Source unknown"))]) for e in ev.get("events", [])
                     if e.get("signal_type") != "risk_change" or e.get("description") != ev.get("summary")])
    return html.Div([
        dcc.Store(id="decision-case-id", data=a["alert_id"]),
        alert_header({**a,"prescriptive_action_options":a.get("issued_options",a.get("prescriptive_action_options",[]))}, ev.get("summary"), _has_perm(profile, "scenarios.run"), show_decisions=editable),
        html.P("Urgent alert at opening. Critical risk and at most one day of stock triggered an early warning.",
               className="ov-notice") if (a.get("planning_context") or {}).get("emergency_cover") else None,
        case_updates.evidence(api,aid),
        *warehouse_work.alert_tools(a, editable, api, (profile or {}).get("role")).children,
        html.Section([html.H3("Compare actions"), html.P("Current stock and dated deliveries determine the shortage. Paid options require a valid quote.") if a.get("estimate_id") else None, compare_actions(a, can_approve)],
                     id="action-comparison", className="planner-panel"),
        proposals.panel(a, action_state, profile),
        html.Section([html.H3("Alert evidence and contributing signals"), html.H4("Dated observations"), html.P("These records explain why the alert opened. Compare actions uses the latest stock and delivery plan."), lines,
                      order_evidence(ev.get("order_observation")),
                      html.Details([html.Summary("Inspect charts and evidence weights"),
                                    html.Div([graph(fig_evidence(ev), 320), graph(fig_drivers(ev), 320)], className="planner-charts")]),
                      counterfactual_details(ev.get("counterfactual")) if a.get("entity_type") == "component" else None],
                     id="alert-evidence", className="planner-panel"),
        html.Section([html.H3("Planner review"),
                      html.Label("Investigation outcome", htmlFor="planner-review-outcome"),
                      dcc.Dropdown(id="planner-review-outcome", value=a.get("review_outcome"),
                                   options=[{"value": key, "label": key.replace("_", " ").capitalize()} for key in
                                            ("confirmed_risk", "duplicate", "no_action_needed", "data_issue")]),
                      planning.field("Review note (optional)", dcc.Input(id="planner-review-note", maxLength=2000,
                                                                         className="sp-input")),
                      html.Button("Save review", id="planner-review-save", n_clicks=0, className="sp-btn"),
                      html.Div(id="planner-review-result", role="status")], className="planner-panel")
        if editable else None,
        None if viewer else decision_history(aid, a), tracking,
    ], **{"data-editable": editable})


app.clientside_callback(
    """function(picked, displayed, ids, values) {
        const ready = picked === displayed && ids.some((id, i) => id.alert === picked && values[i]);
        return [!ready, !ready, !ready, !ready];
    }""",
    Output("btn-appr", "disabled"), Output("btn-rej", "disabled"),
    Output("btn-appr", "hidden"), Output("btn-rej", "hidden"),
    Input("alert-pick", "value"), Input("decision-case-id", "data"),
    Input({"type": "op-selected-action", "alert": ALL}, "id"), Input({"type": "op-selected-action", "alert": ALL}, "value"),
)


@app.callback(
    Output("alerts-table-container", "children"),
    Output("alerts-grouped-container", "children"),
    Output("alert-pick", "options"),
    Output("bulk-ack-ids", "options"),
    Output("audit-trail-container", "children"),
    Output("alert-pick", "value"),
    Output("alert-current-page", "data"),
    Output("alert-server-page", "value"),
    Input("alert-filter-status", "value"), Input("alert-filter-level", "value"),
    Input("alert-filter-warehouse","value"), Input("alert-filter-entity","value"), Input("alert-filter-kind","value"),
    Input("alert-server-page","value"), Input("alerts-refresh-trigger","data"),
    State("alert-pick","value"), State("alert-deep-link","data"),
)
def filter_and_refresh_alerts(status_val, level_val, warehouse, entity, kind, page, refresh_cnt, picked, deep):
    import math
    selected = inbox.filters(status_val, level_val, warehouse, entity, kind)
    trigger = callback_context.triggered_id
    filters_changed = str(trigger or "").startswith("alert-filter-")
    page = 1 if filters_changed else max(1, int(page or 1))
    a = inbox.fetch(api, selected, page)
    if not failed(a) and page > (last_page := max(1, math.ceil(a["total"] / inbox.PAGE_SIZE))):
        page = last_page
        a = inbox.fetch(api, selected, page)
    if failed(a):
        return err(a), err(a), [], [], html.P("Audit unavailable."), None, None, page
    records = a["alerts"]
    df = pd.DataFrame(records)
    opts = [{"label": f"#{r['alert_id']} · {r['entity_id']} · {r.get('display_level', r['new_level'])} · {r['status']}",
             "value": r["alert_id"]} for r in records]
    profile = _get_session_user() or {}
    open_opts = [opt for opt,r in zip(opts,records) if r["status"] == "open" and
                 planner_access(profile.get("role"), profile.get("user"), r.get("assigned_owner"))]
    # A decision can move the selected case outside the current filter or page.
    pinned = picked if trigger == "alerts-refresh-trigger" else deep if not trigger else None
    if pinned and all(o["value"] != pinned for o in opts):
        target = api(f"/v1/alerts/{int(pinned)}")
        label = (f"Linked alert #{pinned} unavailable" if failed(target)
                 else f"#{pinned} · {target['entity_id']} · outside this inbox page")
        opts.append({"label": label, "value": pinned})
    picked = picked if picked in {o["value"] for o in opts} else opts[0]["value"] if opts else None
    summary = f"Page {page} of {max(1,math.ceil(a['total']/inbox.PAGE_SIZE))} · {a['total']} matching alerts · as of {a.get('current_as_of') or a.get('age_reference') or 'unknown'}"
    cells = []
    for r in records:
        original = r.get("planning_context") or {}
        ctx, impact, live = inbox.figures(r)
        age = inbox.evidence_age(original.get("evidence_as_of"), a.get("age_reference"))
        units = ctx.get("units_at_risk")
        delay = inbox.delay_for(r)
        basis = "Current" if live else "Historical"
        label = ("On time" if delay else "Current") if live else "At opening"
        deadline = ctx.get("action_by") or ("No projected shortage" if units == 0 else "Unrecorded")
        hint = "Original deadline" if not live else "Current plan"
        if live and r["entity_type"] == "component":
            if units == 0:
                deadline, hint = "Monitor receipts", "No 14-day shortage"
            if delay.get("next_eta"):
                hint = f"Next due {delay['next_eta']}"
        quantity = f"{units:g}" if units is not None else "Unknown"
        amount = inr(impact) if impact is not None else "Unavailable"
        orders = ctx.get("order_ids") or []
        order_names = ", ".join(orders) or ("None recorded" if ctx else "Unrecorded")
        order_cell = html.Details([html.Summary(f"{len(orders)} orders"), html.Div(order_names)]) if len(orders) > 3 or len(order_names) > 38 else order_names
        cells.append([
            html.Div([planning.link(f"#{r['alert_id']}", "alerts", alert_id=r["alert_id"], **selected, page=page if page > 1 else None),
                      html.Small(basis, className="inbox-basis " + basis.lower())]),
            html.Div([" · ".join(filter(None, [r["entity_id"], r.get("warehouse_id")])),
                      html.Small((r.get("current_level") or "unscored").title() if live else r["new_level"].title())]),
            html.Div([deadline, html.Small(hint)]), order_cell,
            html.Div([html.Strong(quantity), html.Small(label),
                      html.Small(f"{delay['units']:g} if 7 days late", className="delay-value")
                      if delay.get("units") is not None else None]), age,
            html.Div([r.get("assigned_owner") or "Unassigned", html.Small(r["status"])]),
            html.Div([html.Details([html.Summary(amount),
                          html.P(ctx.get("assumptions")),
                          html.P(f"At issue · Act by {original.get('action_by') or '—'} · "
                                 f"Units at risk {original.get('units_at_risk') if original.get('units_at_risk') is not None else '—'} · "
                                 f"Impact {inr(r['expected_loss']) if r.get('expected_loss') is not None else 'Unavailable'}")
                          if live else None]), html.Small(label),
                      html.Small(f"{inr(delay['expected_loss'])} if 7 days late", className="delay-value")
                      if delay.get("expected_loss") is not None else None]),
        ])
    tbl = html.Div([html.P(summary),
        html.P("Historical rows show the original deadline, risk and estimated impact when the alert opened. "
               "Resolved cases keep these figures for reference.")
        if any(not inbox.figures(r)[2] for r in records) else None,
        html.P("On time uses scheduled deliveries. The 7-day delay test keeps the same stockout probability. "
               "Both estimates cover 14 days.")
        if any(inbox.delay_for(r) for r in records) else None,
        html.P("Unassigned means nobody has claimed the case. Planners can select it and use Take ownership.")
        if _has_perm(_get_session_user(), "alerts.acknowledge") and any(
            not r.get("assigned_owner") and r["status"] == "open" for r in records) else None,
        planning.grid(
        ["Alert", "Case", "Act by", "Purchase orders", "Units at risk", "Original evidence age", "Owner / status", "Impact (INR)"], cells)])
    if records:
        df["expected_loss"] = [inbox.figures(row)[1] for row in records]
        df["delay_loss"] = [inbox.delay_for(row).get("expected_loss") for row in records]
    grouped_df = _group_alerts_by_supplier(df, a.get("age_reference"))
    grouped_tbl = table(grouped_df, ["supplier_id","open_alerts","total_alerts","high_or_critical","oldest_alert","max_age_days","largest_case_inr","largest_7d_delay_inr"],20)
    prof = _get_session_user()
    if _has_perm(prof, "audit.read"):
        aud = api("/v1/audit?limit=25")
        aud_df = pd.DataFrame(aud.get("audit", [])) if not failed(aud) else pd.DataFrame()
        aud_cols = [c for c in ["audit_id", "event_time", "user_name", "action", "alert_id", "details"] if c in aud_df.columns]
        aud_table = table(aud_df, aud_cols, 8) if not aud_df.empty else html.P("No audit records yet.")
    else:
        aud_table = html.P("Audit logs restricted to Managers & Admins.")
    loaded = {"rows": records, "filters": selected, "total": a["total"]}
    if records:
        loaded["as_of_date"] = a.get("current_as_of") or a.get("age_reference")
    return tbl, grouped_tbl, opts, open_opts, aud_table, picked, loaded, page


@app.callback(
    Output("op-confirm", "displayed"),
    Output("op-confirm", "message"),
    Output("op-pending", "data"),
    Output("op-result", "children"),
    Input("btn-ack", "n_clicks"),
    Input("btn-snooze", "n_clicks"),
    Input("btn-res", "n_clicks"),
    Input("btn-appr", "n_clicks"),
    Input("btn-rej", "n_clicks"),
    Input("btn-bulk-ack", "n_clicks"),
    State("alert-pick", "value"),
    State("bulk-ack-ids", "value"), State("bulk-ack-ids", "options"),
    State({"type": "op-selected-action", "alert": ALL}, "id"),
    State({"type": "op-selected-action", "alert": ALL}, "value"),
    State("decision-case-id", "data"),
    prevent_initial_call=True,
)
def prompt_action_confirm(a, sn, r, ap, rj, ba, aid, bulk_ids, bulk_options, selected_ids, selected_values, case_id):
    which = callback_context.triggered_id
    if not which or which not in ("btn-ack", "btn-snooze", "btn-res", "btn-appr", "btn-rej", "btn-bulk-ack"):
        return no_update, no_update, no_update, no_update
    prof = _get_session_user()
    if not prof:
        return False, "", None, err({"_error": "Session expired. Please sign in again."})

    if which == "btn-bulk-ack":
        visible_ids = {opt["value"] for opt in bulk_options or []}
        bulk_ids = [aid for aid in bulk_ids or [] if aid in visible_ids]
        if not bulk_ids:
            return False, "", None, err({"_error": "Select at least one open alert to bulk acknowledge."})
        if not _has_perm(prof, "alerts.acknowledge"):
            return False, "", None, err({"_error": f"Permission 'alerts.acknowledge' required (your role: '{prof.get('role')}')."})
        clean_ids = [int(x) for x in bulk_ids]
        return (
            True,
            f"{prof.get('full_name') or prof.get('user')} ({prof.get('role', '').upper()}): Confirm bulk acknowledge of {len(clean_ids)} alert(s)? Logged to audit trail.",
            {"which": which, "bulk_ids": clean_ids},
            "",
        )

    if not aid or case_id != aid:
        return False, "", None, err({"_error": "Select an alert and wait for its evidence before recording a decision."})

    perm_needed = "mitigations.approve" if which in ("btn-appr", "btn-rej") else ("alerts.acknowledge" if which in ("btn-ack", "btn-snooze") else "alerts.resolve")
    if not _has_perm(prof, perm_needed):
        return False, "", None, err({"_error": f"Permission '{perm_needed}' required (your role: '{prof.get('role')}')."})

    label = {"btn-ack": "acknowledge", "btn-snooze": "snooze (7d)", "btn-res": "resolve", "btn-appr": "approve", "btn-rej": "reject"}[which]
    action_type = None
    assumptions = ""
    estimate_id=None
    if which in ("btn-appr", "btn-rej"):
        action_type = next((value for key, value in zip(selected_ids, selected_values) if key["alert"] == aid), None)
        if not action_type:
            return False, "", None, err({"_error": "Select a costed action in the comparison before recording a decision."})
        if "|" in action_type:
            action_type,estimate_id=action_type.split("|",1)
        label += f" {action_type.replace('_', ' ')} for"
        assumptions = (" Continue monitoring stock and receipts." if action_type == "accept_risk" else
                       " Verify the selected quantity, arrival, capacity and cost before execution.")
    return (
        True,
        f"{prof.get('full_name') or prof.get('user')} ({prof.get('role', '').upper()}): Confirm {label} Alert #{aid}?{assumptions} Logged to audit trail.",
        {"which": which, "aid": aid, "action_type": action_type, "estimate_id":estimate_id},
        "",
    )


@app.callback(
    Output("op-result", "children", allow_duplicate=True),
    Output("alerts-refresh-trigger", "data"),
    Input("op-confirm", "submit_n_clicks"),
    State("op-pending", "data"),
    State("op-note", "value"),
    State("alerts-refresh-trigger", "data"),
    prevent_initial_call=True,
)
def execute_human_action(n, pend, note, refresh_cnt):
    if not n or not pend or not isinstance(pend, dict):
        return no_update, no_update
    prof = _get_session_user()
    which = pend.get("which")
    if which == "btn-bulk-ack" and pend.get("bulk_ids"):
        body = {"confirm": True, "user": (prof or {}).get("user"), "note": note, "alert_ids": pend["bulk_ids"]}
        r = api("/v1/alerts/bulk-acknowledge", "post", json=body)
        if not failed(r):
            return html.Div(f"✔ Bulk acknowledged {r.get('acknowledged_count', 0)} alert(s) by {r.get('logged_by', 'operator')}.", style={"background": "#ecfdf5", "border": "1px solid #10b981", "color": "#065f46", "padding": "10px 14px", "borderRadius": 6}), (refresh_cnt or 0) + 1
        return err(r), no_update

    if not pend.get("aid"):
        return no_update, no_update
    body = {"confirm": True, "user": (prof or {}).get("user"), "note": note}
    path_map = {"btn-ack": "acknowledge", "btn-snooze": "snooze", "btn-res": "resolve", "btn-appr": "approve-action", "btn-rej": "approve-action"}
    path = path_map.get(which, "acknowledge")
    if path == "approve-action":
        body["action_type"] = pend.get("action_type")
        if pend.get("estimate_id"):
            body["estimate_id"]=pend["estimate_id"]
        body["decision"] = "approve" if which == "btn-appr" else "reject"
    elif path == "snooze":
        body["snooze_days"] = 7

    r = api(f"/v1/alerts/{pend['aid']}/{path}", "post", json=body)
    if not failed(r):
        return html.Div(f"✔ Alert #{pend['aid']} updated ({r.get('status', path)}) & logged by {r.get('logged_by', 'operator')}.", style={"background": "#ecfdf5", "border": "1px solid #10b981", "color": "#065f46", "padding": "10px 14px", "borderRadius": 6}), (refresh_cnt or 0) + 1
    return err(r), no_update


@app.callback(
    Output("sc-scope", "value"),
    Output("sc-sup", "value"),
    Output("sc-region", "value"),
    Output("sc-crit", "value"),
    Output("sc-comp", "value"),
    Output("sc-delay", "value"),
    Output("sc-out", "value"),
    Output("sc-dem", "value"),
    Output("sc-exp", "value"),
    Output("sc-bridge", "value"),
    Output("sc-bl", "value"),
    Output("sc-buf", "value"),
    Output("sc-wh", "value"),
    Output("sc-cost", "value"),
    Input({"type": "scenario-preset", "key": ALL}, "n_clicks"),
    State("scenario-preset-params", "data"),
    prevent_initial_call=True,
)
def load_scenario_preset(clicks, catalog):
    triggered = callback_context.triggered_id
    if not any(clicks or []) or not isinstance(triggered, dict) or triggered.get("key") not in (catalog or {}):
        return (no_update,) * 14
    p = catalog[triggered["key"]]
    return (p["scope"], p.get("supplier_id", no_update), p.get("region_filter", "ALL"), p.get("criticality_filter", ""),
            p.get("component_id"), p.get("delay_days", 0), p.get("outage_days", 0), p.get("demand_change_pct", 0),
            p.get("expedite_days", 0), p.get("bridge_days", 0), p.get("bridge_lead_days", 12), p.get("buffer_days", 0),
            p.get("warehouse_id"), None)


@app.callback(Output("network-result", "children"), Input("btn-network", "n_clicks"),
              State("network-source", "value"), State("network-delay", "value"),
              running=[(Output("btn-network", "disabled"), True, False)], prevent_initial_call=True)
def trace_network(n, supplier, delay):
    if not n:
        return no_update
    if not supplier:
        return html.P("Choose a starting supplier.", role="alert")
    if delay is None or not 0 <= delay <= 90 or delay != int(delay):
        return html.P("Enter a whole delay from 0 to 90 days.", role="alert")
    result = api("/v1/scenarios/network-delay", "post", json=dict(supplier_id=supplier, delay_days=delay))
    return err(result) if failed(result) else network_table(result)


@app.callback(Output("twin-details", "children"), Input("twin-day", "value"), Input("twin-data", "data"))
def inspect_twin(day, twin):
    return twin_day(twin, day)


@app.callback(
    Output("portfolio-result", "children"),
    Input("btn-portfolio", "n_clicks"),
    State("portfolio-budget", "value"), State("portfolio-delay", "value"),
    running=[(Output("btn-portfolio", "disabled"), True, False)],
    prevent_initial_call=True,
)
def allocate_budget(n, budget, delay):
    if not n:
        return no_update
    if budget is None or not 0 <= budget <= 10**12:
        return html.P("Enter a non-negative shared budget up to ₹1 trillion.", role="alert")
    if delay is None or not 0 <= delay <= 90 or delay != int(delay):
        return html.P("Enter a whole delay from 0 to 90 days.", role="alert")
    result = api("/v1/scenarios/portfolio", "post", json=dict(budget_inr=budget, delay_days=delay))
    return err(result) if failed(result) else portfolio_table(result)


@app.callback(
    Output("sc-result", "children"),
    Input("btn-sim", "n_clicks"), Input("scenario-live", "data"),
    State("sc-scope", "value"),
    State("sc-sup", "value"),
    State("sc-region", "value"),
    State("sc-crit", "value"),
    State("sc-comp", "value"),
    State("sc-delay", "value"),
    State("sc-out", "value"),
    State("sc-dem", "value"),
    State("sc-exp", "value"),
    State("sc-bridge", "value"),
    State("sc-bl", "value"),
    State("sc-buf", "value"),
    State("sc-wh", "value"),
    State("sc-cost", "value"),
    State("sc-budget", "value"),
    running=[(Output("btn-sim", "disabled"), True, False),
             (Output("btn-sim", "children"), "Simulating…", "Compare scenarios")],
    prevent_initial_call=True,
)
def refresh_scenario(n, version, *values):
    return run_interactive_simulation(n, *values) if n else no_update


def run_interactive_simulation(n, scope, sup, region, crit, comp, delay, out, dem, exp, bridge, bl, buf,
                               warehouse=None, cost=None, budget=None):
    started = monotonic()
    for label, value, lower, upper in [
        ("Delay", delay, 0, 90), ("Outage", out, 0, 90), ("Demand change (%)", dem, -80, 300),
        ("Expedite", exp, 0, 60), ("Bridging order", bridge, 0, 60),
        ("Bridge lead time", bl, 1, 60), ("Extra buffer", buf, 0, 60),
    ]:
        if value is None or not lower <= value <= upper:
            return html.P(f"{label} must be between {lower} and {upper}.", role="alert")
    reg_val = region if scope == "region" and region else ("ALL" if scope == "region" else None)
    body = dict(
        scope=scope or "supplier",
        supplier_id=sup if scope == "supplier" else None,
        region_filter=reg_val,
        criticality_filter=crit if scope == "component" and crit else None,
        component_id=comp if scope == "component" and comp else None,
        warehouse_id=(warehouse or "").strip() or None if scope == "component" else None,
        include_comparison=True,
        delay_days=delay or 0,
        outage_days=out or 0,
        demand_change_pct=dem or 0,
        expedite_days=exp or 0,
        bridge_days=bridge or 0,
        bridge_lead_days=bl if bl is not None else 12,
        buffer_days=buf or 0,
        n_sims=800,
    )
    if cost is not None:
        if not 0 <= cost <= 1e15:
            return html.P("Enter a valid non-negative total response cost.", role="alert")
        body["response_cost_inr"] = cost
    if body["component_id"] and body["warehouse_id"]:
        body["compare_offers"] = True
        if budget is not None:
            if not 0 <= budget <= 1e15:
                return html.P("Enter a valid non-negative quote budget.", role="alert")
            body["budget_inr"] = budget
    elif budget is not None:
        return html.P("Choose one component and warehouse or clear the quote budget.", role="alert")
    r = api("/v1/simulate", "post", json=body)
    if failed(r):
        return html.Div([err(r), html.P("Review the scope and inputs, then choose Compare scenarios to retry.")], role="alert")
    count = r["summary"]["stockpoints_simulated"]
    receipt_coverage = scenario_receipt_coverage(r.get("receipt_coverage"))
    if not count:
        message = ("This supplier has no open orders at the selected stockpoints. Choose a supplier with a dated "
                   "open receipt, or use Component / criticality to test a demand change."
                   if scope == "supplier" and not dem and not buf else
                   "No stockpoints with applicable inventory or orders matched this scope.")
        return html.Div([html.P(message), receipt_coverage])
    if not r.get("comparison"):
        return html.P("The simulation returned an incomplete comparison. Choose Compare scenarios to retry.", role="alert")
    return html.Div([
        html.H4("30-day scenario comparison"),
        html.P(f'Data as of {r["as_of_date"]} · {count} stockpoint{"s" if count != 1 else ""} · {r["params"]["n_sims"]:,} iterations per stockpoint · '
               f'Seed {r["params"]["seed"]} · {monotonic() - started:.1f} seconds'),
        scenario_table(r),
        scenario_economics(r),
        inventory_twin(r),
        offer_table(r),
        receipt_coverage,
        html.P("Baseline uses the current inbound plan. Disruption applies the stress inputs. Mitigation also applies the proposed response."),
        html.P("Each estimate is conditional on demand, arrival timing and available supply. Shortage value is expected units short "
               "multiplied by component unit cost. The table excludes response spending."),
    ], className="sp-card")


@app.callback(Output("download-alerts-csv", "data"), Output("alert-export-result","children"),
              Input("btn-export-alerts","n_clicks"), Input("btn-export-all-alerts","n_clicks"),
              State("alert-current-page","data"), prevent_initial_call=True)
def export_alerts_csv(current, all_matching, loaded):
    if not loaded:
        return no_update, "Load a page before exporting."
    try:
        if callback_context.triggered_id == "btn-export-all-alerts":
            rows, stamp = inbox.export_snapshot(api, loaded["filters"])
        else:
            rows, stamp = loaded["rows"], loaded.get("as_of_date")
    except ValueError as exc:
        return no_update, str(exc)
    if not rows:
        return no_update, "No matching rows to export."
    frame = pd.DataFrame(rows)
    frame["displayed_impact_inr"] = [inbox.figures(row)[1] for row in rows]
    frame["displayed_units_at_risk"] = [inbox.figures(row)[0].get("units_at_risk") for row in rows]
    frame["figure_basis"] = ["Current" if inbox.figures(row)[2] else "Historical at opening" for row in rows]
    delays = [inbox.delay_for(row) for row in rows]
    frame["delay_7d_impact_inr"] = [d.get("expected_loss") for d in delays]
    frame["delay_7d_shortage_units"] = [d.get("units") for d in delays]
    stamp = stamp or "undated"
    return dcc.send_data_frame(frame.to_csv, filename=f"supplypulse_alerts_{stamp}.csv", index=False), f"Exported {len(rows)} alerts."


@app.callback(Output("download-powerbi-json", "data"), Output("powerbi-feedback", "children"),
              Input("btn-export-powerbi", "n_clicks"), prevent_initial_call=True)
def export_powerbi_data(n):
    if not n:
        return no_update, no_update
    pbi = api("/v1/powerbi/export")
    if failed(pbi):
        return no_update, err(pbi)
    stamp = pbi.get("as_of_date") or "undated"
    return (dcc.send_string(json.dumps(pbi, indent=2), filename=f"supplypulse_powerbi_{stamp}.json"),
            f"Exported {len(pbi['tables'])} tables.")


@app.callback(Output("pipeline-trigger-msg", "children"), Output("pipeline-submitted", "data"),
              Input("btn-trigger-pipeline", "n_clicks"), State("pipeline-operation", "value"), prevent_initial_call=True)
def trigger_pipeline_cb(n, operation):
    if not n:
        return no_update, no_update
    steps = {"summary": ["summary"], "score_alerts": ["score", "alerts", "summary"]}.get(operation)
    if not steps:
        return "Choose a refresh operation.", no_update
    r = api("/v1/pipeline/trigger", "post", json={"steps": steps})
    if failed(r):
        return err(r), no_update
    return f"Submitted job #{r['job_id']}. Its status updates below.", r["job_id"]


@app.callback(Output("pipeline-job-list", "children"), Input("pipeline-poll", "n_intervals"),
              Input("pipeline-submitted", "data"), Input("live-render", "data", allow_optional=True))
def show_pipeline_jobs(_tick, _submitted, _live=None):
    response = api("/v1/pipeline/jobs")
    if failed(response):
        return err(response)
    rows = []
    for job in response["jobs"]:
        detail = job.get("error") or (f"Failed at {job['failed_step']}" if job.get("failed_step") else "")
        run = job.get("run_id")
        rows.append([f"#{job['job_id']}", ", ".join(job["steps"]), job["requested_by"],
                     job["status"].capitalize(), detail or (f"Run #{run}" if run else "—")])
    return planning.grid(["Job", "Steps", "Requested by", "Status", "Result"], rows) if rows else html.P("No jobs queued yet.")


@app.callback(Output("admin-requests-state", "data", allow_duplicate=True),
              Output("admin-users-state", "data", allow_duplicate=True),
              Output("admin-directory-status", "children"),
              Input("admin-directory-tick", "n_intervals"), Input("live-render", "data", allow_optional=True),
              State("admin-requests-state", "data"), State("admin-users-state", "data"),
              State("admin-user-pick", "value"), prevent_initial_call=True)
def update_directory(tick, signal, previous_requests, previous_users, employee_id):
    return refresh_admin_directory(tick or signal, previous_requests, previous_users, employee_id)


def refresh_admin_directory(tick, previous_requests, previous_users, employee_id):
    if not tick or not _has_perm(_refresh_session_user(), "users.manage"):
        return no_update, no_update, no_update
    requests = api("/v1/admin/access-requests")
    users = api("/v1/admin/users")
    if failed(requests) or failed(users):
        return no_update, no_update, "Directory refresh failed. Retrying in 15 seconds."
    message = "Live directory updates with a 15-second backup check."
    if employee_id is not None and users != previous_users:
        def access(directory):
            return next(((u.get("role"), u.get("status")) for u in directory.get("users", [])
                         if u["user_id"] == employee_id), None)
        if access(previous_users or {}) != access(users):
            message = "The selected employee's access changed. Check the latest role and status before saving."
            role, status = access(users) or (None, None)
            set_props("admin-user-role", {"value": role})
            set_props("admin-user-status", {"value": status})
    return (requests if requests != previous_requests else no_update,
            users if users != previous_users else no_update, message)


@app.callback(Output("admin-req-pick", "options"), Output("admin-req-pick", "value"),
              Output("admin-requests-table", "children"), Input("admin-requests-state", "data"),
              State("admin-req-pick", "value"))
def show_admin_requests(response, selected):
    if failed(response):
        return [], None, err(response)
    requests = response.get("requests", [])
    pending = [{"label": f"#{r['request_id']} — {r['full_name']} ({r['work_email']}) [{r['requested_role']}]",
                "value": r["request_id"]} for r in requests if r["status"] == "pending"]
    if selected in {option["value"] for option in pending}:
        # Preserving the selected ID also preserves the draft note and assigned role.
        selected = no_update
    else:
        selected = pending[0]["value"] if pending else None
    return pending, selected, table(pd.DataFrame(requests), [
        "request_id", "full_name", "work_email", "company", "department", "requested_role", "status", "assigned_role", "created_at"
    ], 8)


@app.callback(Output("admin-assign-role", "value"), Output("admin-req-note", "value"),
              Input("admin-req-pick", "value"), State("admin-requests-state", "data"))
def select_admin_request(request_id, response):
    role = next((r["requested_role"] for r in response.get("requests", []) if r["request_id"] == request_id), None)
    return role, ""


@app.callback(Output("admin-user-pick", "options"), Output("admin-user-pick", "value"),
              Output("admin-users-table", "children"), Input("admin-users-state", "data"),
              State("admin-user-pick", "value"))
def update_employee_options(response, selected):
    options, current, directory = show_admin_users(response, selected)
    return options, no_update if current == selected else current, directory


def show_admin_users(response, selected):
    if failed(response):
        return [], None, err(response)
    users = response.get("users", [])
    options = [{"label": f"#{u['user_id']} — {u['full_name']} ({u['work_email']}) [{u['role'].upper()} / {u['status']}]",
                "value": u["user_id"]} for u in users]
    return options, selected if any(u["user_id"] == selected for u in users) else None, table(pd.DataFrame(users), [
        "user_id", "username", "work_email", "full_name", "department", "role", "status", "last_login_at"
    ], 10)


@app.callback(Output("admin-user-role", "value"), Output("admin-user-status", "value"),
              Input("admin-user-pick", "value"), State("admin-users-state", "data"))
def select_admin_user(user_id, response):
    user = next((u for u in response.get("users", []) if u["user_id"] == user_id), {})
    return user.get("role"), user.get("status")


@app.callback(
    Output("admin-req-result", "children"),
    Output("admin-requests-state", "data"),
    Output("admin-users-state", "data", allow_duplicate=True),
    Input("btn-admin-approve", "n_clicks"),
    Input("btn-admin-reject", "n_clicks"),
    State("admin-req-pick", "value"),
    State("admin-assign-role", "value"),
    State("admin-req-note", "value"),
    prevent_initial_call=True,
)
def handle_admin_request_decision(n_appr, n_rej, req_id, assign_role, note):
    which = callback_context.triggered_id
    if not req_id or not which:
        return no_update, no_update, no_update

    if which == "btn-admin-approve":
        res = api(f"/v1/admin/access-requests/{req_id}/approve", "post", json={"assigned_role": assign_role or "viewer", "review_note": note})
    else:
        res = api(f"/v1/admin/access-requests/{req_id}/reject", "post", json={"review_note": note or "Declined"})

    if failed(res):
        return err(res), no_update, no_update

    if res.get("activation_token"):
        msg_box = html.Div([
            html.B(f"✔ Approved Request #{req_id} for {res.get('work_email')} with role '{res.get('assigned_role')}'"),
            html.P([
                "Activation Token (share securely): ",
                html.Code(res["activation_token"], style={"background": "#f1f5f9", "padding": "2px 6px"}),
                " — ",
                dcc.Link("Open activation link", href=res["activation_path"],
                         style={"color": "#00775e", "fontWeight": 700}),
            ], style={"margin": "6px 0 0 0", "fontSize": 12.5}),
        ], style={"background": "#ecfdf5", "border": "1px solid #10b981", "padding": 12, "borderRadius": 6, "color": "#065f46"})
    else:
        msg_box = html.Div(f"Request #{req_id} rejected.", style={"background": "#fef2f2", "border": "1px solid #fecaca", "padding": 10, "borderRadius": 6, "color": "#991b1b"})

    return msg_box, api("/v1/admin/access-requests"), api("/v1/admin/users")


@app.callback(
    Output("admin-user-result", "children"),
    Output("admin-users-state", "data"),
    Input("btn-admin-user-update", "n_clicks"),
    State("admin-user-pick", "value"),
    State("admin-user-role", "value"),
    State("admin-user-status", "value"),
    prevent_initial_call=True,
)
def handle_admin_user_update(n, uid, role, status_val):
    if not n or not uid:
        return no_update, no_update
    res = api(f"/v1/admin/users/{uid}", "patch", json={"role": role, "status": status_val})
    if failed(res):
        return err(res), no_update
    msg = html.Div(f"✔ Updated {res.get('work_email')} -> role: {res.get('role')}, status: {res.get('status')}", style={"background": "#ecfdf5", "border": "1px solid #10b981", "padding": 10, "borderRadius": 6, "color": "#065f46"})
    return msg, api("/v1/admin/users")


def main():
    app.run(host=os.getenv("DASHBOARD_HOST", "0.0.0.0"), port=int(os.getenv("DASHBOARD_PORT", 8050)), debug=False)


if __name__ == "__main__":
    main()

"""Overview controls and the last successful queue for each authenticated session and warehouse."""

from datetime import datetime, timezone

from dash import dcc, html

from supplypulse.dashboard import planning
from supplypulse.formatting import inr_short


def scope_controls(locations, selected):
    options = [html.Option("All warehouses", value="", selected=not selected)]
    options.extend(
        html.Option(f"{w['warehouse_name']} ({w['warehouse_id']})", value=w["warehouse_id"], selected=w["warehouse_id"] == selected)
        for w in locations
    )
    if selected and not any(w["warehouse_id"] == selected for w in locations):
        options.append(html.Option(selected, value=selected, selected=True))
    control = html.Select(options, id="overview-warehouse", name="warehouse_id", key=selected or "all")
    return html.Form(
        [planning.field("Warehouse", control),
         html.Button("Apply and refresh", type="submit", name="refresh", value="1", className="ov-apply")],
        action="/app/overview", method="get", className="ov-controls",
    )


def metric(label, value, detail):
    return html.Div([
        html.Dt(label), html.Dd(value, className="ov-unavailable" if value == "Unavailable" else None),
        html.Small(detail),
    ], className="ov-metric")


def score_change(original, current):
    if original is None or current is None:
        return "Unavailable"
    # Compare the one-decimal values the planner can see.
    delta = round(round(current, 1) - round(original, 1), 1)
    if not delta:
        return "No change"
    if delta > 0:
        return html.Strong(f"↑ {delta:.1f}", className="ov-critical", title="Risk increased since opening")
    return html.Strong(f"↓ {-delta:.1f}", className="ov-low", title="Risk decreased since opening")


def priority_queue(snapshot, current, warehouse):
    alerts = (snapshot or {}).get("alerts", [])
    day = (snapshot or {}).get("current_as_of")
    rows = []
    for alert in alerts:
        entity = alert["entity_id"]
        component = alert.get("entity_type") == "component"
        point = alert.get("current") or {}
        level = point.get("level")
        amount = point.get("expected_loss")
        score = point.get("score")
        cover = [planning.fmt(point.get("cover"), " days", 1)]
        if not component and point.get("component_id"):
            cover.append(html.Small(f"Lowest · {point['component_id']} · {point['warehouse_id']}"))
        issued = (alert.get("as_of_date") or "")[:10]
        original = (alert.get("new_level") or "unknown").title()
        rows.append(html.Tr([
            html.Th([html.Strong(alert.get("entity_name") or entity),
                     html.Small(f"{entity} · {alert.get('warehouse_id') or 'Portfolio'}")], scope="row"),
            html.Td([planning.fmt(alert.get("score"), precision=1), f" · {original}", html.Small(issued)]),
            html.Td([html.Strong(planning.fmt(score, precision=1)),
                     html.Span(level.title(), className=f"ov-severity ov-{level}") if level else None,
                     html.Meter(value=score, min=0, max=100, title="Risk score out of 100") if score is not None else None],
                    className="ov-score"),
            html.Td(score_change(alert.get("score"), score)),
            html.Td([html.Strong(inr_short(amount) if amount is not None else "Unavailable"),
                     html.Small("Stockout loss" if component else "Supplier exposure")]),
            html.Td(cover, title="Stock on hand divided by average daily usage"),
            html.Td(dcc.Link("Investigate", href=f"/app/alerts?alert_id={alert['alert_id']}", className="ov-link")),
        ]))
    inbox = planning.url("/app/alerts", status="open", warehouse_id=warehouse)
    return html.Section([
        html.Div([html.Div([html.H3("Priority alerts"),
                            html.Small(f"Current figures as of {day}" if day else "Current figures unavailable")]),
                  dcc.Link("Open alert inbox", href=inbox, className="ov-link")], className="ov-queue-head"),
        html.Div([html.Strong("Alert queue unavailable."),
                  html.P(f"Last successful queue loaded {snapshot['loaded_at']} · data as of "
                         f"{snapshot.get('as_of_date') or 'unknown'} · {len(alerts)} displayed.") if snapshot else None,
                  html.A("Retry alert queue", href=planning.url("/app/overview", warehouse_id=warehouse, refresh=1))],
                 className="ov-notice", role="alert") if not current else None,
        html.Div(html.Table([
            html.Thead(html.Tr([html.Th(t, scope="col") for t in
                               ("Entity", "Original score / 100", "Current score / 100", "Change (pts)", "Current estimated impact",
                                "Current stock cover", "Action")])),
            html.Tbody(rows),
        ]), className="ov-table-wrap", tabIndex=0) if rows else
        html.P("No open alerts in this view.", className="ov-empty") if current else None,
    ], className="ov-queue")


def queue_snapshot(response, warehouse, owner, session_data):
    """Cache only displayed fields. Discard another identity's cache on a session change."""
    key = warehouse or ""
    saved = (session_data or {}).get("overview_queues", {})
    snapshots = dict(saved.get("snapshots", {})) if saved.get("owner") == owner else {}
    if response.get("_error") or not isinstance(response.get("alerts"), list):
        return snapshots.get(key), False
    fields = ("alert_id", "entity_id", "entity_type", "entity_name", "warehouse_id", "new_level", "score",
              "current", "confirmed_signals", "recommended_action", "as_of_date")
    snapshot = {
        "as_of_date": response.get("age_reference"),
        "current_as_of": response.get("current_as_of"),
        "loaded_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "alerts": [{k: r.get(k) for k in fields} for r in response["alerts"][:4]],
    }
    if session_data is not None and owner:
        snapshots[key] = snapshot
        session_data["overview_queues"] = {"owner": owner, "snapshots": snapshots}
    return snapshot, True

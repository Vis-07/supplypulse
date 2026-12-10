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


def priority_queue(snapshot, current, warehouse):
    alerts = (snapshot or {}).get("alerts", [])
    rows = []
    for alert in alerts:
        entity = alert["entity_id"]
        component = alert.get("entity_type") == "component"
        level = str(alert.get("new_level") or "unknown").lower()
        amount = alert.get("expected_loss")
        score = alert.get("score")
        cover = planning.fmt(alert.get("tti_days"), " days", 1) if component else "No stock-cover estimate"
        if alert.get("entity_type") == "supplier":
            point = alert.get("supplier_stock_cover")
            if point:
                cover = [planning.fmt(point["days"], " days", 1),
                         html.Small(f"Lowest measured · {point['component_id']} · {point['warehouse_id']}")]
            else:
                cover = "No measurable linked stock on alert date"
        rows.append(html.Tr([
            html.Th([html.Strong(alert.get("entity_name") or entity),
                     html.Small(f"{entity} · {alert.get('warehouse_id') or 'Portfolio'}")], scope="row"),
            html.Td(html.Span(level.title(), className=f"ov-severity ov-{level}")),
            html.Td([planning.fmt(score, precision=1),
                     html.Meter(value=score, min=0, max=100, title="Risk score out of 100") if score is not None else None],
                    className="ov-score"),
            html.Td([html.Strong(inr_short(amount) if amount is not None else "Unavailable"),
                     html.Small("Stockout loss" if component else "Supplier exposure")]),
            html.Td(cover, title=f"Stock on hand divided by daily usage on {alert.get('as_of_date') or 'the alert date'}"),
            html.Td(dcc.Link("Investigate", href=f"/app/alerts?alert_id={alert['alert_id']}", className="ov-link")),
        ]))
    inbox = planning.url("/app/alerts", status="open", warehouse_id=warehouse)
    return html.Section([
        html.Div([html.H3("Priority alerts"),
                  dcc.Link("Open alert inbox", href=inbox, className="ov-link")], className="ov-queue-head"),
        html.Div([html.Strong("Alert queue unavailable."),
                  html.P(f"Last successful queue loaded {snapshot['loaded_at']} · data as of "
                         f"{snapshot.get('as_of_date') or 'unknown'} · {len(alerts)} displayed.") if snapshot else None,
                  html.A("Retry alert queue", href=planning.url("/app/overview", warehouse_id=warehouse, refresh=1))],
                 className="ov-notice", role="alert") if not current else None,
        html.Div(html.Table([
            html.Thead(html.Tr([html.Th(t, scope="col") for t in
                               ("Entity", "Severity", "Score / 100", "Estimated impact", "Stock cover", "Action")])),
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
              "expected_loss", "confirmed_signals", "tti_days", "recommended_action", "supplier_stock_cover", "as_of_date")
    snapshot = {
        "as_of_date": response.get("age_reference"),
        "loaded_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "alerts": [{k: r.get(k) for k in fields} for r in response["alerts"][:4]],
    }
    if session_data is not None and owner:
        snapshots[key] = snapshot
        session_data["overview_queues"] = {"owner": owner, "snapshots": snapshots}
    return snapshot, True

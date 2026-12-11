"""Planner workspaces for stockpoints, demand, shipments and purchase orders."""

import math
from datetime import date
from urllib.parse import quote, urlencode
from uuid import uuid4

import plotly.graph_objects as go
from dash import Input, Output, State, dcc, html, no_update
from dash.exceptions import PreventUpdate

PAGE_SIZE = 20


def url(path, **params):
    query = urlencode({k: v for k, v in params.items() if v is not None and v != ""})
    return path + ("?" + query if query else "")


def fmt(value, unit="", precision=0):
    if value is None:
        return "Unavailable"
    try:
        value = float(value)
        if not math.isfinite(value):
            return "Unavailable"
    except (ValueError, TypeError):
        return "Unavailable"
    return f"{value:,.{precision}f}{unit}"


def pct(value):
    return fmt(float(value) * 100, "%", 1) if value is not None else "Unavailable"


def title(label, description, stamp=None):
    return html.Header(
        [html.H2(label), html.P(description), html.Small(f"Snapshot {str(stamp)[:10]}") if stamp else None],
        className="ops-header",
    )


def field(label, component):
    return html.Div([html.Label(label, htmlFor=component.id), component], className="ops-field")


def notice(message):
    return html.Div(message, className="ops-notice", role="status")


def metrics(*pairs):
    return html.Dl([html.Div([html.Dt(k), html.Dd(v)], className="ops-metric") for k, v in pairs], className="ops-metrics")


def link(text, destination, **params):
    return dcc.Link(text, href=url("/app/" + destination, **params))


def responsive_plot(fig, height, **kwargs):
    """Reserve plot space even when an ancestor disclosure starts closed."""
    fig.update_layout(title_x=0.02, title_xanchor="left", title_font_size=16)
    fig.update_xaxes(automargin=True)
    fig.update_yaxes(automargin=True)
    return html.Div(
        dcc.Graph(figure=fig, responsive=True, config={"displaylogo": False, "topojsonURL": "/assets/"}, **kwargs),
        className="sp-plot-frame", style={"height": height},
    )


def figure(fig, heading, unit):
    fig.update_layout(
        title=heading,
        yaxis_title=unit,
        template="plotly_white",
        height=330,
        margin=dict(l=60, r=22, t=55, b=45),
        legend=dict(orientation="h", y=-0.2),
        hovermode="x unified",
        font=dict(size=14),
    )
    return responsive_plot(fig, 330)


def grid(headers, rows):
    if not rows:
        return notice("No matching records in this snapshot.")
    return html.Div(
        html.Table(
            [
                html.Thead(html.Tr([html.Th(v, scope="col") for v in headers])),
                html.Tbody([html.Tr([html.Td(value if value is not None else "Unavailable", **{"data-label": label})
                                     for label, value in zip(headers, row)]) for row in rows]),
            ]
        ),
        className="ops-table",
        tabIndex=0,
    )


def choices(rows):
    return [{"label": f"{r['component_name']} ({r['component_id']})", "value": r["component_id"]} for r in rows]


def named_id(name, identifier):
    return f"{name} ({identifier})" if name and identifier else name or identifier or "Unavailable"


def inventory(user, api):
    selection = user.get("selection", {})
    cid = selection.get("component_id")
    result = api(url("/v1/inventory/components", selected=cid))
    if "_error" in result:
        return notice("Inventory directory unavailable. Refresh to retry.")
    options = choices(result.get("components", []))
    if not options:
        return notice("No scored components in the current snapshot.")
    if cid and cid not in {o["value"] for o in options}:
        return notice(f"Component {cid} has no score in this snapshot.")
    return html.Div(
        [
            title(
                "Inventory & Demand",
                "Inspect stock cover, expected receipts and demand for a component.",
                result.get("as_of_date"),
            ),
            html.Div(
                [
                    field(
                        "Component (search by name or ID)",
                        dcc.Dropdown(id="stock-component", options=options, value=cid or options[0]["value"], clearable=False),
                    ),
                    field("Warehouse", dcc.Dropdown(id="stock-warehouse", clearable=False)),
                ],
                className="ops-controls",
            ),
            dcc.Store(id="stock-initial-location", data={"component_id": cid or options[0]["value"],
                                                        "warehouse_id": selection.get("warehouse_id")}),
            dcc.Store(id="stock-can-simulate", data="scenarios.run" in (user.get("permissions") or [])),
            dcc.Store(id="stock-can-receive", data="inventory.receive" in (user.get("permissions") or [])),
            dcc.Store(id="delivery-saved"),
            dcc.Store(id="delivery-refresh-finished"),
            dcc.Interval(id="delivery-refresh-tick", interval=3000, disabled=True),
            html.Div(id="delivery-result", role="status"),
            html.Div(id="delivery-refresh-status", role="status"),
            dcc.Store(id="stock-risk"),
            dcc.Tabs(
                id="stock-tab",
                value="inventory",
                children=[dcc.Tab(label="Inventory", value="inventory"), dcc.Tab(label="Demand forecast", value="forecast")],
            ),
            dcc.Loading(html.Div(id="stock-body", className="ops-body")),
        ], className="planner-workspace planner-inventory",
    )


def forecast_panel(api, cid, warehouse=None):
    result = api(f"/v1/components/{quote(cid, safe='')}/forecast")
    if "_error" in result or not result.get("forecast"):
        return notice("No forecast available for this component in the current snapshot.")
    future, past = result["forecast"], result.get("actual", [])
    dates = [r["forecast_date"] for r in future]
    fig = go.Figure()
    fig.add_scatter(x=[r["date"] for r in past], y=[r["demand"] for r in past], mode="lines", name="Demand history",
                    line=dict(color="#16655c"))
    fig.add_scatter(x=dates, y=[r.get("yhat_upper") for r in future], line=dict(width=0), showlegend=False, hoverinfo="skip")
    fig.add_scatter(
        x=dates,
        y=[r.get("yhat_lower") for r in future],
        line=dict(width=0),
        fill="tonexty",
        fillcolor="rgba(37,99,235,.18)",
        name="80% prediction interval",
    )
    fig.add_scatter(x=dates, y=[r["yhat"] for r in future], line=dict(color="#254ab1", dash="dash"), name="Forecast")
    return html.Div(
        [
            html.H3("Component demand across all warehouses"),
            notice(f"Forecast scope · {cid}, all warehouses. The {warehouse} selection applies to inventory.")
            if warehouse else None,
            html.P(
                f"Generated {str(result.get('generated_on') or 'unknown')[:10]} · {dates[0][:10]} to {dates[-1][:10]}."
            ),
            figure(fig, "Daily demand and forecast", "Units / day"),
            html.H4("Historical portfolio forecast evaluation"),
            metrics(
                ("Ensemble WAPE", pct((result.get("model_quality") or {}).get("WAPE"))),
                ("Seasonal naive WAPE", pct((result.get("baseline_quality") or {}).get("WAPE"))),
            ),
        ]
    )


def receipt_schedule(risk, wid):
    """Keep the next dated receipt distinct from outstanding supply without a future ETA."""
    day = str(risk.get("as_of_date") or "")[:10]
    if "planned_receipts" not in risk or not day:
        return html.Div([html.H4("Next planned receipt"), html.P("Receipt schedule unavailable.")],
                        id="stock-receipt-schedule", className="stock-receipts")
    dated = {}
    undated = []
    for receipt in risk["planned_receipts"]:
        if receipt["warehouse_id"] != wid:
            continue
        eta = str(receipt.get("promised_date") or "")[:10]
        quantity = receipt.get("outstanding_qty")
        if eta:
            dated.setdefault(eta, []).append(quantity)
        else:
            undated.append(quantity)

    def units(quantities):
        if any(q is None for q in quantities):
            return "Quantity unconfirmed"
        return fmt(sum(quantities), " units")

    next_day = min((d for d in dated if d > day), default=None)
    overdue = [q for d, quantities in dated.items() if d < day for q in quantities]
    return html.Section([
        html.H4("Next planned receipt"),
        html.Time(date.fromisoformat(next_day).strftime("%d %b %Y").lstrip("0"), dateTime=next_day)
        if next_day else html.Strong("No future ETA recorded"),
        html.Div(units(dated[next_day]), className="stock-receipt-quantity") if next_day else None,
        html.Div([html.Strong("Overdue"), html.Span(units(overdue) + " · revised ETA needed")],
                 className="stock-receipt-status") if overdue else None,
        html.Div([html.Strong("Due on snapshot date"), html.Span(units(dated[day]) + " · receipt pending")],
                 className="stock-receipt-status") if day in dated else None,
        html.Div([html.Strong("No ETA recorded"), html.Span(units(undated))],
                 className="stock-receipt-status") if undated else None,
    ], id="stock-receipt-schedule", className="stock-receipts")


def delivery_form(risk, wid):
    lots = [lot for lot in risk.get("planned_receipts", [])
            if lot["warehouse_id"] == wid and (lot.get("outstanding_qty") or 0) > 0]
    if not lots:
        return notice("No open purchase order with a confirmed quantity to receive at this warehouse.")
    options = []
    for index, lot in enumerate(lots):
        label = " · ".join(filter(None, [lot["order_id"], lot.get("shipment_id"),
                                         fmt(lot["outstanding_qty"], " units open")]))
        options.append({"label": label, "value": index})
    return html.Section([
        html.H3("Record delivery"),
        html.P(f"Add units physically received at {wid} on {risk['as_of_date']}. "
               "Partial deliveries leave the remaining units on order."),
        dcc.Store(id="delivery-context", data=dict(request_id=str(uuid4()), lots=lots,
                  component_id=risk["component_id"], warehouse_id=wid, as_of_date=risk["as_of_date"])),
        html.Div([
            field("Purchase order / shipment", dcc.Dropdown(
                id="delivery-lot", options=options, value=0 if len(lots) == 1 else None,
                placeholder="Select an open order", clearable=False)),
            field("Units received", dcc.Input(id="delivery-units", type="number", min=1, step=1)),
            html.Button("Record delivery", id="delivery-submit", n_clicks=0, className="sp-btn sp-btn-primary"),
        ], className="ops-controls delivery-controls"),
        html.Div(id="delivery-error", role="alert"),
    ])


def stock_panel(api, cid, wid, risk, can_simulate=False, can_receive=False):
    if not risk or risk.get("component_id") != cid:
        return notice("Waiting for the selected component.")
    r = next((r for r in risk.get("stockpoints", []) if r["warehouse_id"] == wid), None)
    if r is None:
        if not wid:
            return notice(f"No scored stockpoint for {cid} in this snapshot.")
        directory = api(url("/v1/inventory/components", warehouse_id=wid))
        parts = directory.get("components", [])
        return html.Div([
            notice(f"No scored stockpoint for {cid} at {wid} in this snapshot."),
            html.H3(f"Components at {wid}") if parts else None,
            html.Ul([html.Li(link(named_id(p["component_name"], p["component_id"]), "inventory",
                                  component_id=p["component_id"], warehouse_id=wid)) for p in parts]),
            notice("Warehouse component list unavailable. Refresh to retry.") if "_error" in directory else None,
        ])
    history = api(f"/v1/components/{quote(cid, safe='')}/inventory")
    rows = [i for i in history.get("inventory", []) if i["warehouse_id"] == wid]
    chart = notice("Inventory history unavailable." if "_error" in history else "No inventory history for this warehouse.")
    if rows:
        fig = go.Figure()
        dates = [i["date"] for i in rows]
        for key, label in (("on_hand", "On-hand inventory"), ("safety_stock", "Safety stock")):
            fig.add_scatter(x=dates, y=[i[key] for i in rows], name=label, mode="lines")
        levels = {i["date"]: i["on_hand"] for i in rows}
        arrivals = [i for i in history.get("arrivals", []) if i["warehouse_id"] == wid and i["arrival_date"] in levels]
        if arrivals:
            fig.add_scatter(
                x=[i["arrival_date"] for i in arrivals],
                y=[levels[i["arrival_date"]] for i in arrivals],
                text=[i["shipment_id"] for i in arrivals],
                mode="markers",
                name="Recorded arrival",
                marker=dict(size=10, symbol="triangle-up"),
            )
        chart = figure(fig, "Stock history and recorded arrivals", "Units")
    scored_days = [i for i in rows if i.get("score") is not None]
    score_history = html.Details([
        html.Summary("Daily warehouse risk scores"),
        grid(["Date", "Score / 100", "Risk level", "On hand", "Safety stock", "Supplier lead-time change"],
             [[str(i["date"])[:10], fmt(i["score"], precision=2), str(i["level"]).title(), fmt(i["on_hand"]),
               fmt(i["safety_stock"]), fmt(i.get("sm_lt_pct_change"), "%", 1)] for i in reversed(scored_days)]),
    ], id="stock-score-history") if scored_days else None
    sel = dict(component_id=cid, warehouse_id=wid)
    return html.Div(
        [
            html.P(f"Served stockpoint score · Operating date {risk.get('as_of_date') or 'unavailable'} · {cid} · {wid}"),
            html.Div([
                html.Div(metrics(
                    ("Stock cover", fmt(r.get("cover_days"), " days", 1)),
                    ("On hand", fmt(r.get("on_hand"), " units")),
                    ("Safety stock", fmt(r.get("safety_stock"), " units")),
                    ("Inbound in stored 14-day score", fmt(r.get("inbound_14d"), " units")),
                    ("Served 14-day stockout probability", pct(r.get("p_stockout_14d"))),
                    ("Risk score", fmt(r.get("score"), " / 100", 1)),
                ), id="stock-metrics"),
                receipt_schedule(risk, wid),
            ], className="stock-summary"),
            delivery_form(risk, wid) if can_receive else None,
            chart,
            score_history,
            html.Details([html.Summary("Model details"),
                          html.P(f"Stockpoint model {r.get('model_version') or 'unavailable'} · Scoring-run timestamp "
                                 f"{r.get('scored_at') or 'unavailable for this snapshot'}")]),
            html.Nav(
                [
                    link("View inbound shipments", "shipments", **sel),
                    link("Open purchase orders", "orders", **sel),
                    link("Inspect alerts", "alerts", entity_type="component", entity_id=cid, warehouse_id=wid),
                    link("Simulate this stockpoint", "scenarios", supplier_id=r.get("primary_supplier_id"), **sel)
                    if can_simulate else None,
                ],
                className="ops-links",
            ),
        ]
    )


def register_callbacks(app, api):
    @app.callback(
        Output("delivery-saved", "data"), Output("delivery-result", "children"), Output("delivery-error", "children"),
        Input("delivery-submit", "n_clicks"), State("delivery-context", "data"),
        State("delivery-lot", "value"), State("delivery-units", "value"),
        State("stock-component", "value"), State("stock-warehouse", "value"),
        running=[(Output("delivery-submit", "disabled"), True, False)], prevent_initial_call=True,
    )
    def receive(clicks, context, index, units, cid, wid):
        if not clicks:
            raise PreventUpdate
        if context["component_id"] != cid or context["warehouse_id"] != wid:
            return no_update, None, notice("Selection changed. Check the order and try again.")
        if index is None:
            return no_update, None, notice("Select a purchase order first.")
        lot = context["lots"][index]
        maximum = int(lot["outstanding_qty"])
        if not isinstance(units, int) or not 1 <= units <= maximum:
            return no_update, None, notice(f"Enter a whole number from 1 to {maximum}.")
        payload = {key: context[key] for key in ("component_id", "warehouse_id", "as_of_date", "request_id")}
        payload.update(order_id=lot["order_id"], shipment_id=lot.get("shipment_id"),
                       outstanding_qty=maximum, units=units)
        result = api("/v1/inventory/deliveries", method="post", json=payload)
        if "_error" in result:
            return no_update, None, notice(result["_error"])
        unit_label = "unit" if units == 1 else "units"
        message = (f"Recorded {units} {unit_label} for {cid} at {wid} on {context['as_of_date']}. "
                   f"{lot['order_id']} has {result['remaining']} units outstanding.")
        return {"id": result["job_id"], "warehouse": wid}, notice(message), None

    @app.callback(
        Output("delivery-refresh-status", "children"), Output("delivery-refresh-tick", "disabled"),
        Output("delivery-refresh-finished", "data"),
        Input("delivery-saved", "data"), Input("delivery-refresh-tick", "n_intervals"),
    )
    def refresh_status(job, _tick):
        if not job:
            return None, True, no_update
        job_id = job["id"]
        result = api(f"/v1/inventory/deliveries/refresh/{job_id}")
        state = result.get("status")
        if state == "success":
            overview = api(url("/v1/overview", warehouse_id=job["warehouse"], refresh="true"))
            exposure = overview.get("demand_value_14d_at_high_risk_stockpoints")
            amount = f"₹{exposure:,.0f}" if exposure is not None else "unavailable"
            return notice("Related supplier, warehouse and shipment scores updated. Alert rules checked. "
                          f"Estimated exposure at {job['warehouse']}: {amount}."), True, job_id
        if state == "failed":
            return notice(f"Delivery saved. Risk refresh {job_id} failed after three attempts."), True, no_update
        if "_error" in result:
            return notice(f"Checking the status of delivery refresh {job_id}…"), False, no_update
        return notice("Delivery saved. Updating related risk scores…"), False, no_update

    @app.callback(
        Output("stock-component", "options"),
        Input("stock-component", "search_value"),
        State("stock-component", "value"),
        prevent_initial_call=True,
    )
    def search(term, selected):
        result = api(url("/v1/inventory/components", search=term, selected=selected))
        return choices(result.get("components", []))

    @app.callback(
        Output("stock-risk", "data"),
        Output("stock-warehouse", "options"),
        Output("stock-warehouse", "value"),
        inputs=dict(cid=Input("stock-component", "value"), saved=Input("delivery-saved", "data"),
                    finished=Input("delivery-refresh-finished", "data"),
                    initial=State("stock-initial-location", "data"), current_warehouse=State("stock-warehouse", "value")),
    )
    def locations(cid, initial, current_warehouse, saved=None, finished=None):
        if not cid:
            return {}, [], None
        risk = api(f"/v1/components/{quote(cid, safe='')}/risk")
        stocked = [r["warehouse_id"] for r in risk.get("stockpoints", [])]
        options = [{"value": r["warehouse_id"], "label": named_id(r.get("warehouse_name"), r["warehouse_id"])}
                   for r in risk.get("warehouses", risk.get("stockpoints", []))]
        requested = initial.get("warehouse_id") if initial and cid == initial.get("component_id") else None
        available = {o["value"] for o in options}
        if requested and requested not in available:
            options.append({"value": requested, "label": f"{requested} (no current score)"})
        preferred = current_warehouse if current_warehouse in stocked else None
        if saved and preferred:
            return risk, options, preferred
        return risk, options, requested or preferred or next(iter(stocked), None)

    @app.callback(
        Output("stock-body", "children"),
        Input("stock-tab", "value"),
        Input("stock-component", "value"),
        Input("stock-warehouse", "value"),
        Input("stock-risk", "data"),
        State("stock-can-simulate", "data"),
        State("stock-can-receive", "data"),
    )
    def stock_view(tab, cid, wid, risk, can_simulate, can_receive):
        if not cid:
            return notice("Choose a component.")
        if tab == "forecast":
            return forecast_panel(api, cid, wid)
        if risk and "_error" in risk:
            return notice("Stock data unavailable. Refresh to retry.")
        return stock_panel(api, cid, wid, risk, can_simulate, can_receive)


def pager(page, number, total, sel, size=PAGE_SIZE):
    pages = max(1, math.ceil(total / size))
    params = {k: v for k, v in sel.items() if k != "page"}
    return html.Nav(
        [
            link("Previous", page, **params, page=number - 1) if number > 1 else None,
            html.Span(f"Page {number} of {pages} · {total:,} matching records"),
            link("Next", page, **params, page=number + 1) if number < pages else None,
        ],
        className="ops-links",
    )


def page_number(sel):
    try:
        return max(1, int(sel.get("page", 1)))
    except ValueError:
        return 1


def shipments(user, api):
    sel = user.get("selection", {})
    page = page_number(sel)
    if sel.get("order_id") and not (sel.get("component_id") or sel.get("warehouse_id")):
        order_id = quote(sel["order_id"], safe="")
        result = api(url(f"/v1/orders/{order_id}/shipments", page=page, page_size=PAGE_SIZE))
        if "_error" in result:
            return notice("Shipment history unavailable. Refresh to retry.")
        order = result.get("order")
        content = [title("Shipment Monitor", f"Shipment history for {sel['order_id']}.", result.get("as_of_date")),
                   cohort(sel, "shipments"), link("Back to orders", "orders")]
        if order:
            content.append(metrics(("Ordered", fmt(order["qty_ordered"], " units")),
                                   ("Received", fmt(order["received"], " units")),
                                   ("Remaining", fmt(order["remaining"], " units"))))
            rows = [[s["shipment_id"], s["ship_date"][:10], (s.get("promised_arrival") or "Unavailable")[:10],
                     s["arrived"][:10] if s.get("arrived") else "Awaiting arrival",
                     "Delivered" if s.get("arrived") else fmt(s["score"], "/100", 1) if s.get("score") is not None
                     else "Awaiting score"] for s in result["shipments"]]
            content.append(grid(["Shipment", "Dispatched", "Promised arrival", "Actual arrival", "Delay risk"], rows)
                           if result["total"] else notice("No dispatch recorded for this order as of the snapshot."))
            if result["total"] > PAGE_SIZE:
                content.append(pager("shipments", page, result["total"], sel))
        else:
            content.append(notice("Order unavailable in this snapshot."))
        return html.Div(content, className="planner-workspace planner-shipments")
    args = {k: sel.get(k) for k in ("component_id", "warehouse_id", "order_id")}
    result = api(url("/v1/shipments/in-transit", limit=PAGE_SIZE, page=page, **args))
    if "_error" in result:
        return notice("Shipment scores unavailable. Refresh to retry.")
    rows = []
    for s in result.get("shipments", []):
        planned = s.get("promised_arrival")
        supplier = named_id(s.get("supplier_name"), s.get("supplier_id"))
        signals = html.Details([
            html.Summary("Inspect inputs"),
            html.P([link(supplier, "suppliers", supplier_id=s["supplier_id"]) if s.get("supplier_id") else supplier,
                    f" · Order {s.get('order_id') or 'unavailable'}"]),
            html.P(" · ".join(filter(None, (s.get("carrier_name"), s.get("mode"), s.get("status")))) or "Status unavailable"),
            html.P(f"Dispatched {str(s.get('ship_date') or 'unavailable')[:10]} · "
                   f"{s.get('origin_port') or '—'} → {s.get('destination_port') or '—'}"),
            html.P(f"Scored {str(s['as_of_date'])[:10]}"),
            html.P(f"PO overdue at scoring: {fmt(s.get('po_overdue_days'), ' days')}. "
                   f"Planned route: {fmt(s.get('route_crossings'), ' chokepoints')}."),
        ])
        rows.append(
            [
                s["shipment_id"],
                link(
                    named_id(s.get("component_name"), s["component_id"]),
                    "inventory",
                    component_id=s["component_id"],
                    warehouse_id=s["warehouse_id"],
                ),
                named_id(s.get("warehouse_name"), s["warehouse_id"]),
                planned[:10] if planned else None,
                pct(s.get("delay_prob")),
                fmt(s.get("score"), "/100", 1),
                signals,
            ]
        )
    return html.Div(
        [
            title(
                "Shipment Monitor",
                "Inspect dispatched orders, their promised arrival and modeled delay risk.",
                result.get("as_of_date"),
            ),
            cohort(sel, "shipments"),
            grid(
                ["Shipment", "Component", "Warehouse", "Promised arrival", "Delay probability", "Risk score", "Details"],
                rows,
            ),
            pager("shipments", page, result["total"], sel),
        ], className="planner-workspace planner-shipments",
    )


def cohort(sel, page):
    items = [f"{k.replace('_id', '').title()} {v}" for k, v in sel.items() if k.endswith("_id") and v]
    return html.Div([html.Span(" · ".join(items)), link("Clear filters", page)], className="ops-links") if items else None


def orders(user, api):
    sel = user.get("selection", {})
    page = page_number(sel)
    args = {k: sel.get(k) for k in ("component_id", "warehouse_id", "supplier_id")}
    result = api(url("/v1/orders/open", page=page, page_size=PAGE_SIZE, **args))
    if "_error" in result:
        return notice("Open orders unavailable. Refresh to retry.")
    rows = []
    for o in result.get("orders", []):
        rows.append(
            [
                link(o["order_id"], "shipments", order_id=o["order_id"]),
                link(o["supplier_id"], "suppliers", supplier_id=o["supplier_id"]),
                link(o["component_id"], "inventory", component_id=o["component_id"], warehouse_id=o["warehouse_id"]),
                o["warehouse_id"],
                o["promised_date"][:10] if o.get("promised_date") else None,
                fmt(o.get("open_units")),
                fmt(o.get("days_overdue"), " days"),
            ]
        )
    analytics = api("/v1/orders/analytics")
    monthly = analytics.get("monthly", [])
    charts = []
    if monthly:
        dates = [r["month"] for r in monthly]
        for key, heading, unit in (
            ("late_pct", "Delivered late by month", "Late deliveries (%)"),
            ("spend", "Received purchase order value", "INR"),
        ):
            charts.append(figure(go.Figure(go.Bar(x=dates, y=[r[key] for r in monthly])), heading, unit))
    else:
        charts.append(
            notice("Monthly order analytics unavailable." if "_error" in analytics else "No deliveries in the reporting period.")
        )
    return html.Div(
        [
            title(
                "Orders",
                "Review open purchases and overdue quantities, then follow the affected component or shipment.",
                result.get("as_of_date"),
            ),
            cohort(sel, "orders"),
            metrics(
                ("Open quantity", fmt(result["open_units"], " units")),
                ("Overdue quantity", fmt(result["overdue_units"], " units")),
            ),
            grid(
                [
                    "PO / shipments",
                    "Supplier / late-rate trend",
                    "Component / inventory",
                    "Warehouse",
                    "Promised",
                    "Open units",
                    "Overdue",
                ],
                rows,
            ),
            pager("orders", page, result["total"], sel),
            html.Details([html.Summary("Portfolio delivery history · all suppliers"),
                          html.Div(charts, className="ops-charts")], className="planner-panel"),
        ], className="planner-workspace planner-orders",
    )

"""A small polling panel inside Data Health."""

from dash import Input, Output, callback_context, dcc, html


def panel(manage):
    return html.Section(
        [
            html.H3("Real-Time Event Monitoring"),
            html.Strong("SIMULATED DATA – NOT LIVE COMPANY DATA"),
            html.P("Synthetic events update the practice database. Times shown in UTC."),
            html.Div(
                [
                    html.Button(label, id=f"stream-{action}", className="sp-btn sp-btn-primary")
                    for action, label in (("start", "Start simulator"), ("stop", "Stop simulator"))
                ],
                style={"display": "flex" if manage else "none", "gap": "12px", "marginBottom": "12px"},
                hidden=not manage,
            ),
            html.Div(id="stream-command", role="status"),
            html.Div(id="stream-activity"),
            dcc.Interval(id="stream-tick", interval=4000),
        ],
        className="sp-card",
    )


def activity(data):
    if not data.get("enabled"):
        return html.P("Monitoring unavailable. Check streaming setup and permissions.")
    items = []
    for row in data["recent"]:
        detail = row["details"] or {}
        when = (row["event_timestamp"] or row["processed_at"])[:19].replace("T", " ")
        change = f"{detail['before']:.1f} → {detail['after']:.1f}" if detail else row["error_message"]
        payload = detail.get("payload", {})
        point = f"{payload.get('component_id', '')} {payload.get('warehouse_id', '')}".strip()
        summary = {
            "inventory.count": f"{payload.get('on_hand')} on hand",
            "demand.update": f"{payload.get('quantity')} requested",
            "shipment.delay": f"ETA {payload.get('expected_date')}",
            "supplier.disruption": f"Severity {payload.get('severity')} / 5",
        }.get(row["event_type"], "Quarantined")
        items.append(
            html.Tr(
                [
                    html.Td(x, style={"padding": "6px 10px"})
                    for x in (
                        when,
                        row["event_type"] or row["topic"],
                        row["entity_id"] or "Invalid",
                        point or "—",
                        summary,
                        change,
                        row["processing_status"],
                        [dcc.Link(f"#{a} ", href=f"/app/alerts?alert_id={a}") for a in detail.get("alerts", [])] or "—",
                    )
                ]
            )
        )
    return [
        html.P(
            f"Kafka {data['broker']} · Producer {data['producer']} · Consumer {data['consumer']} · "
            f"Consumer lag {data['lag'] if data['lag'] is not None else 'unknown'}"
        ),
        html.P(
            f"Simulator sent {data['generated']} · Processed {data['processed']} · Failed {data['failed']} · "
            f"Send errors {data['send_errors']} · Alerts created {data['alerts']}"
        ),
        html.P(
            f"Processed in the last minute {data['processed_last_minute']} · Average processing time "
            + (f"{data['average_ms']} ms" if data["average_ms"] is not None else "pending")
        ),
        html.P("Up to three recent records per topic. Risk is for the displayed component and warehouse."),
        html.Div(
            html.Table(
                [
                    html.Thead(
                        html.Tr(
                            [
                                html.Th(x)
                                for x in (
                                    "Time (UTC)",
                                    "Event",
                                    "Entity",
                                    "Stockpoint",
                                    "Observation",
                                    "Stockpoint risk / 100",
                                    "Result",
                                    "New alerts",
                                )
                            ]
                        )
                    ),
                    html.Tbody(items),
                ],
                style={"width": "100%", "textAlign": "left"},
            ),
            style={"overflowX": "auto"},
        )
        if items
        else html.P("Waiting for the first event."),
        dcc.Link("Open Alerts & Actions", href="/app/alerts"),
    ]


def register(app, api):
    @app.callback(
        Output("stream-command", "children"),
        Input("stream-start", "n_clicks"),
        Input("stream-stop", "n_clicks"),
        prevent_initial_call=True,
    )
    def command(start, stop):
        action = callback_context.triggered_id.split("-")[-1]
        if not (start if action == "start" else stop):
            return ""
        result = api("/v1/streaming/simulator/" + action, method="post")
        return result.get("_error") or f"Simulator {action} requested. Check the worker status below."

    @app.callback(Output("stream-activity", "children"), Input("stream-tick", "n_intervals"))
    def poll(_):
        return activity(api("/v1/streaming/status"))

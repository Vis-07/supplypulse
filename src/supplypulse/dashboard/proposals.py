"""Planner submissions, pending approvals and in-app notifications."""
from dash import Input, Output, State, dcc, html, no_update

from supplypulse.dashboard import planning
from supplypulse.formatting import inr


def queue(result, manager):
    if "_error" in result:
        return planning.notice("Could not refresh proposal notifications. " + result["_error"])
    items = result["proposals"]
    heading = "Pending approvals" if manager else "My proposals and decisions"
    if not items:
        return html.Div([html.H3(heading), html.P("No proposals awaiting review." if manager else
                                                "Submit a proposal under Compare actions in a selected alert.")])
    entries = []
    for item in items:
        aid = item["alert_id"]
        who = item["submitted_by"] if manager else item["decided_by"] or "Awaiting manager"
        when = item["decided_at"] or item["submitted_at"]
        # The selected alert may already have this URL when another user makes a decision.
        entries.append([dcc.Link(f"#{aid} · {item['entity_id']}", href=f"/app/alerts?alert_id={aid}", refresh=True),
                        item["warehouse_id"] or "Portfolio", item["title"], inr(float(item["cost"])),
                        item["revision"], (item["decision"] or "Pending").title(), who,
                        when[:16].replace("T", " "), item["decision_note"] or "—"])
    return html.Div([html.H3(f"{heading} ({len(items)})"),
                     planning.grid(["Alert", "Warehouse", "Proposal", "Cost", "Revision", "Status",
                                    "Planner" if manager else "Reviewer", "Updated (UTC)", "Decision note"], entries)])


def revision_details(row):
    option = row["option_snapshot"]
    terms = [f"{label} {option[key]}" for key, label in (
        ("quantity", "Units"), ("revised_eta", "Arrival"), ("order_id", "Order"),
        ("shipment_id", "Shipment"), ("source_id", "Source"), ("quote_id", "Quote")
    ) if option.get(key) is not None]
    return html.Div([
        html.Strong(f"Revision {row['revision']} · {(row['decision'] or 'Pending approval').title()}"),
        html.P(f"{option['title']} · Cost {inr(option['estimated_cost'])} · Net benefit {inr(option['net_savings'])}"),
        html.P(" · ".join(terms)) if terms else None,
        html.Small("Historical estimate. Verify price and capacity before execution.")
        if option.get("feasibility") == "historical" else None,
        html.P(f"{row['submitted_by']} · {row['submitted_at'][:16].replace('T', ' ')} UTC · {row['rationale']}"),
        html.P(f"{row['decided_by']} · {row['decided_at'][:16].replace('T', ' ')} UTC · "
               f"{row['decision_note'] or 'No decision note'}") if row["decision"] else None,
    ])


def panel(alert, action, profile):
    if not profile or profile.get("role") not in ("manager", "admin", "planner") or "_error" in action:
        return None
    planner = profile["role"] == "planner"
    history = action.get("revisions", [])
    latest = history[0] if history else None
    if not latest and not planner:
        return None
    content = [html.H3("Mitigation proposal")]
    if latest:
        content.append(revision_details(latest))
        if len(history) > 1:
            content.append(html.Details([html.Summary("Earlier revisions"),
                                         *[revision_details(row) for row in history[1:]]]))
    editable = planner and action.get("state") in ("proposed", "rejected") and alert.get("status") != "resolved"
    if latest:
        editable = editable and latest["decision"] == "rejected" and latest["submitted_by"] == profile["user"]
    review = not planner and latest and not latest["decision"]
    if editable:
        choices = [{"label": f"{o['title']} · {inr(o['estimated_cost'])}", "value": o["action_type"]}
                   for o in alert.get("prescriptive_action_options") or [] if o.get("feasibility") != "unavailable"
                   and o.get("estimated_cost") is not None and o.get("net_savings") is not None]
        if not choices:
            return html.Section([*content, planning.notice("No costed action available for submission.")],
                                className="planner-panel")
        label = "Revise and resubmit" if latest else "Submit mitigation proposal"
        heading = "Proposed action"
        note_label = "Reason and implementation plan"
    elif review:
        choices = [{"label": "Reject and request revision", "value": "rejected"}]
        if alert.get("status") != "resolved" and latest["option_snapshot"] in (alert.get("prescriptive_action_options") or []):
            choices.insert(0, {"label": "Approve mitigation", "value": "approved"})
        else:
            content.append(planning.notice("The alert closed or the estimate changed. Return this revision to the planner."))
        label = "Record proposal decision"
        heading = "Manager decision"
        note_label = "Decision note (required for rejection)"
    elif not latest:
        return None
    if editable or review:
        content.append(html.Div([
            dcc.Store(id="proposal-context", data={"aid": alert["alert_id"], "revision": action.get("proposal_version", 0)}),
            planning.field(heading, dcc.Dropdown(id="proposal-choice", options=choices, placeholder="Select an option",
                                                 clearable=False)),
            planning.field(note_label, dcc.Textarea(id="proposal-note", maxLength=2000,
                                                   value=latest["rationale"] if editable and latest else "",
                                                   style={"width": "100%", "minHeight": "72px"})),
            dcc.Checklist(id="proposal-confirm", options=[{"label": "I confirm this submission" if planner else
                          "I confirm this decision", "value": "yes"}], value=[]),
            html.Button(label, id="proposal-send", n_clicks=0, className="sp-btn sp-btn-primary"),
            html.Div(id="proposal-error", role="alert"),
        ], style={"display": "grid", "gap": "10px", "maxWidth": "640px"}))
    return html.Section(content, className="planner-panel")


def register(app, api, session_user):
    @app.callback(Output("proposal-queue", "children"), Input("proposal-poll", "n_intervals"),
                  Input("alerts-refresh-trigger", "data"))
    def refresh_queue(_, refresh):
        profile = session_user() or {}
        if profile.get("role") not in ("manager", "admin", "planner"):
            return None
        return queue(api("/v1/proposals"), profile["role"] != "planner")

    @app.callback(Output("proposal-notice", "children"), Input("proposal-notice-poll", "n_intervals"))
    def notify(_):
        profile = session_user() or {}
        manager = profile.get("role") in ("manager", "admin")
        result = api("/v1/proposals")
        if "_error" in result:
            return planning.link("Check proposal status", "alerts")
        items = result["proposals"]
        if not items:
            return None
        if manager:
            return planning.link(f"Pending approvals ({len(items)})", "alerts")
        recent = items[0]
        return planning.link(f"Proposal #{recent['alert_id']} · {recent['decision'] or 'pending'}",
                             "alerts", alert_id=recent["alert_id"])

    @app.callback(Output("proposal-error", "children"), Output("alerts-refresh-trigger", "data", allow_duplicate=True),
                  Input("proposal-send", "n_clicks"), State("proposal-context", "data"), State("alert-pick", "value"),
                  State("proposal-choice", "value"), State("proposal-note", "value"), State("proposal-confirm", "value"),
                  State("alerts-refresh-trigger", "data"), prevent_initial_call=True)
    def submit(clicks, context, selected, choice, note, confirmed, refresh):
        if not clicks:
            return no_update, no_update
        if context["aid"] != selected:
            return "Wait for the selected alert to load.", no_update
        if not choice or "yes" not in (confirmed or []):
            return "Choose an option and tick the confirmation box.", no_update
        note = (note or "").strip()
        path = f"/v1/alerts/{selected}/proposals"
        if (session_user() or {}).get("role") == "planner":
            if not note:
                return "Add a reason for your proposal.", no_update
            body = dict(action_type=choice, rationale=note, previous_revision=context["revision"])
        else:
            if choice == "rejected" and not note:
                return "Explain what the planner should revise.", no_update
            path += "/decision"
            body = dict(revision=context["revision"], decision=choice, note=note, confirm=True)
        result = api(path, "post", json=body)
        if "_error" in result:
            return result["_error"], no_update
        return "", (refresh or 0) + 1

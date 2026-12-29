"""Planner action tracking, kept separate from dashboard page routing."""
from urllib.parse import urlencode

from dash import dcc, html

from supplypulse.formatting import inr


def action_panel(action, deliveries, can_edit, stockpoint=None):
    next_states = action.get("next_states", []) if can_edit else []
    fields = [("Owner", action.get("owner")), ("Due", action.get("due_date")),
              ("ERP reference", action.get("workflow_reference")), ("Observed result", action.get("observed_result"))]
    if action.get("realized_savings") is not None:
        fields.append(("Realized savings", inr(action["realized_savings"])))
    state = action.get("state") or "unavailable"
    allocation = action.get("allocation")
    if allocation:
        fields.extend([("Synthetic allocation", allocation["state"].replace("_", " ")),
                       ("Movement", f"{allocation['units']} units from {allocation['source_id']} to {allocation['destination']}"),
                       ("Planned arrival", allocation["eta"]), ("Purchase order", allocation.get("order_id")),
                       ("Received", allocation.get("received_on"))])
    receipts = deliveries.get("deliveries") or []
    return html.Details([
        html.Summary("Implementation tracking and alert notifications"),
        html.P(action["_error"], role="alert") if "_error" in action else html.P([
            "Current state: ", html.Strong("Awaiting proposal" if state == "proposed" and not action.get("proposal_version")
                                            else "Awaiting manager review" if state == "proposed" else state.replace("_", " ")),
        ]),
        html.P("A manager must approve an action before implementation can be assigned.") if state == "proposed" else None,
        html.Dl([html.Div([html.Dt(label), html.Dd(value)]) for label, value in fields if value is not None]),
        html.P("Choose Executing before the operating date changes to queue the simulated movement. "
               "The factory checks capacity again at the next day’s dispatch.") if allocation and allocation["state"]=="held" else None,
        html.H4("Alert notification delivery"),
        html.P("These messages track notifications only. Goods received are recorded in Inventory & Demand."),
        html.P("Sending is disabled in this workspace. Pending notifications have not been sent.")
        if any(r.get("sending_disabled") for r in receipts) else None,
        html.P(deliveries["_error"], role="alert") if "_error" in deliveries else
        html.Ul([html.Li(f"{r['channel']}: {r['status']} ({r['attempts']} attempts)")
                 for r in receipts]) if receipts else html.P("No alert notifications recorded."),
        dcc.Link("Check inventory and record a delivery", href="/app/inventory?" + urlencode(stockpoint))
        if stockpoint else None,
        html.Div([
            dcc.Store(id="action-alert", data=action.get("alert_id")),
            html.Label("Next action state", htmlFor="action-next-state"),
            dcc.Dropdown(id="action-next-state", options=[{"label": s.replace('_', ' ').title(), "value": s}
                         for s in next_states], value=next((s for s in next_states if s != "cancelled"), None),
                         placeholder="Choose an action state", clearable=False),
            html.Label("Implementation owner", htmlFor="action-owner"),
            dcc.Input(id="action-owner", value=action.get("owner"), type="text"),
            html.Label("Due date", htmlFor="action-due"),
            dcc.Input(id="action-due", type="text", placeholder="YYYY-MM-DD", value=action.get("due_date")),
            html.Label("ERP or workflow reference", htmlFor="action-reference"),
            dcc.Input(id="action-reference", value=action.get("workflow_reference"), type="text"),
            html.Label("Observed result", htmlFor="action-result"),
            dcc.Textarea(id="action-result", value=action.get("observed_result")),
            html.Div([
                html.Label("Realized savings (INR)", htmlFor="action-savings"),
                dcc.Input(id="action-savings", type="number"),
            ], id="action-savings-field", hidden=next_states[0] != "verified_complete"),
            dcc.Checklist(id="action-confirm", options=[{"label": "I confirm this operational update", "value": "yes"}], value=[]),
            html.Button("Record action update", id="action-submit", n_clicks=0),
            html.Div(id="action-feedback", role="status"),
        ], style={"display": "grid", "gap": "8px", "maxWidth": "560px"}) if next_states else None,
    ], key=str(action.get("alert_id")), className="planner-panel")

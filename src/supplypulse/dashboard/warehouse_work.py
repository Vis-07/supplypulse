"""Interactive planner ownership, receipts, stockpoint detail and CSV imports."""
import base64
import hashlib

from dash import Input, Output, State, ctx, dcc, html, no_update

from supplypulse.dashboard import planning
from supplypulse.ingestion.erp_loader import REQUIRED_COLUMNS


def stockpoint_rows(response):
    if "_error" in response:
        return planning.notice(response["_error"])
    rows = []
    for item in response["items"]:
        aid = item["alert_id"]
        alert = (planning.link(f"#{int(aid)} · {item['status']}", "alerts", alert_id=int(aid))
                 if aid is not None else "No alert recorded")
        rows.append([item["component_name"] or item["component_id"], item["component_id"], item["warehouse_id"],
                     planning.fmt(item["score"], precision=1), item["level"], alert])
    return html.Section([html.H3("High and critical stockpoints"),
                         html.P(f"An alert opens when its raise rule is met. The configured score threshold is {response['threshold']:g} and persistence rules also apply."),
                         planning.grid(["Component", "Component ID", "Warehouse", "Score", "Risk", "Related alert"], rows)],
                        className="planner-panel")


def promise_summary(data):
    if "_error" in data:
        return planning.notice(data["_error"])
    if "promises" not in data:
        return planning.notice("Delivery commitments are unavailable.")
    rows = [[r[k] for k in ("order_id","due_date","promised_units","received_by_due","received","remaining")]
            for r in data["promises"]]
    cov = data["coverage"]
    return html.Div([
        planning.grid(["Purchase order","Due date","Promised units","Received by due date","Received to date","Still due"], rows)
        if rows else html.P("No delivery commitments recorded for this alert."),
        html.Div([html.P(f"Estimated stock as of {cov['as_of']} using the inventory balance dated {cov['inventory_date']}."),
                  planning.metrics(("Units on hand", planning.fmt(cov["on_hand"], precision=1)),
                                   ("Days of cover", planning.fmt(cov["cover_days"], precision=1)),
                                   ("Expected shortage over 14 days", planning.fmt(cov["shortage_14d"], " units", 1)))])
        if cov else (html.P("Stock coverage is unavailable for these observations.") if rows else None)])


def alert_tools(alert, can_edit, api):
    aid = alert["alert_id"]
    unassigned = alert.get("assigned_owner") in (None, "", "planner_unassigned")
    claim = html.Button("Take ownership", id="claim-alert", n_clicks=0, className="sp-btn") if (
        can_edit and unassigned and alert.get("status") != "resolved") else None
    panel = None
    if alert.get("entity_type") == "component":
        panel = html.Details([html.Summary("Supplier delivery commitments"),
            html.P("Record the total units promised on a purchase order and the date they are due. Posted receipts update the balance."),
            html.Div([planning.field("Purchase order ID", dcc.Input(id="promise-order", type="text")),
                      planning.field("Promised units", dcc.Input(id="promise-units",type="number",min=1,step=1)),
                      planning.field("Due date", dcc.Input(id="promise-due",type="text",placeholder="YYYY-MM-DD")),
                      html.Button("Save commitment",id="promise-save",n_clicks=0,className="sp-btn")],
                      className="ops-controls", hidden=not can_edit),
            html.Div(id="promise-message",role="status"),
            html.Button("Refresh receipts",id="promise-refresh",n_clicks=0,className="sp-btn sp-btn-outline"),
            html.Div(promise_summary(api(f"/v1/alerts/{aid}/promises")),id="promise-results")
        ],className="planner-panel")
    return html.Div([claim,panel])


def import_page(user):
    return html.Div([planning.title("Warehouse imports","Preview a CSV file, correct any errors, then save the records."),
        planning.field("Record type",dcc.Dropdown(id="import-kind",options=[
            {"value":k,"label":v} for k,v in [("orders","Purchase orders"),("shipments","Shipments and receipts"),
            ("suppliers","Suppliers"),("inventory","Inventory balances"),("demand","Daily demand")]],value="orders",clearable=False)),
        html.Div(id="import-fields"),
        dcc.Upload(html.Button("Choose CSV file", className="sp-btn sp-btn-outline"),id="import-upload",accept=".csv,text/csv"),
        html.Div(id="import-preview",role="status"),dcc.Store(id="import-verified"),
        html.Button("Save imported records",id="import-save",disabled=True,n_clicks=0,className="sp-btn"),
        html.Div(id="import-result",role="status")],className="planner-panel")


def decoded(contents):
    if len(contents)>2_700_000:
        raise ValueError("Choose a CSV smaller than 2 MB.")
    return base64.b64decode(contents.split(",",1)[1],validate=True).decode("utf-8-sig")


def fingerprint(kind, contents):
    return hashlib.sha256((kind+contents).encode()).hexdigest()


def register(app,api):
    @app.callback(Output("stockpoint-panel","children"),Input("stockpoint-count","n_clicks"),State("stockpoint-scope","data"),prevent_initial_call=True)
    def stockpoints(clicks,scope):
        if not clicks or clicks % 2 == 0:
            return []
        return stockpoint_rows(api(planning.url("/v1/overview/stockpoints",**scope)))

    @app.callback(Output("claim-message","children"),Output("alerts-refresh-trigger","data",allow_duplicate=True),
                  Input("claim-alert","n_clicks"),State("decision-case-id","data"),State("alert-pick","value"),
                  State("alerts-refresh-trigger","data"),prevent_initial_call=True)
    def claim(clicks,aid,selected,refresh):
        if not clicks or not aid or aid!=selected:
            return no_update,no_update
        data=api(f"/v1/alerts/{aid}/claim","post")
        if "_error" in data:
            return data["_error"],no_update
        return f"Alert #{aid} assigned to {data['owner']}.",(refresh or 0)+1

    @app.callback(Output("promise-results","children"),Output("promise-message","children"),
                  Input("promise-refresh","n_clicks"),Input("promise-save","n_clicks"),
                  State("decision-case-id","data"),State("alert-pick","value"),State("promise-order","value"),
                  State("promise-units","value"),State("promise-due","value"),prevent_initial_call=True)
    def commitments(refresh,save,aid,selected,order,units,due):
        if not aid or aid!=selected or not (refresh or save):
            return no_update,no_update
        message=""
        if ctx.triggered_id=="promise-save":
            if not order or not units or not due:
                return no_update,"Enter a purchase order, quantity and due date."
            result=api(f"/v1/alerts/{aid}/promises","post",json=dict(order_id=order.strip(),promised_units=units,due_date=due))
            if "_error" in result:
                return no_update,result["_error"]
            message="Commitment saved."
        return promise_summary(api(f"/v1/alerts/{aid}/promises")),message

    @app.callback(Output("import-fields","children"),Input("import-kind","value"))
    def fields(kind):
        names=list(REQUIRED_COLUMNS[kind])
        if kind=="shipments":
            names.append("ship_date")
        return html.P("Required columns: "+", ".join(names)+(". For a receipt, include actual_arrival and qty_received." if kind=="shipments" else "."))

    @app.callback(Output("import-preview","children"),Output("import-verified","data"),Output("import-save","disabled"),
                  Input("import-kind","value"),Input("import-upload","contents"),State("import-upload","filename"))
    def preview(kind,contents,name):
        if not contents:
            return "Choose a UTF-8 CSV containing up to 5,000 rows.",None,True
        try:
            body=dict(name=name,content=decoded(contents))
        except (ValueError,IndexError):
            return "Choose a valid UTF-8 CSV smaller than 2 MB.",None,True
        result=api(f"/v1/warehouse-files/{kind}/preview","post",json=body)
        if "_error" in result:
            return result["_error"],None,True
        rows=result["preview"]
        valid=result["status"]=="ready"
        errors=[html.Li(str(e)) for e in result["errors"]]
        report=html.Div([html.P(f"{name} · {result['total']} input rows · {result['duplicates']} duplicate rows · {result['rejected']} rejected"),
                         html.Ul(errors) if errors else None,
                         planning.grid(list(rows[0]),[list(r.values()) for r in rows]) if rows else None])
        return report,fingerprint(kind,contents) if valid else None,not valid

    @app.callback(Output("import-result","children"),Input("import-save","n_clicks"),Input("import-kind","value"),
                  Input("import-upload","contents"),State("import-upload","filename"),State("import-verified","data"),prevent_initial_call=True)
    def save(clicks,kind,contents,name,verified):
        if ctx.triggered_id!="import-save" or not clicks:
            return ""
        if not contents or fingerprint(kind,contents)!=verified:
            return "Wait for a valid preview before saving."
        result=api(f"/v1/warehouse-files/{kind}/save","post",json=dict(name=name,content=decoded(contents)))
        if "_error" in result:
            return result["_error"]
        if result["status"]=="invalid":
            return "Save rejected. "+" ".join(map(str,result["errors"]))
        return f"{result['status'].capitalize()} · Added {result['added']} · Updated {result['updated']} · Rejected {result['rejected']}"

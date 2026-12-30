"""Planner-facing evidence, economic comparisons and decision details."""
from urllib.parse import urlencode

import plotly.graph_objects as go
from dash import dcc, html

from supplypulse.dashboard.planning import fmt, grid, pct
from supplypulse.formatting import inr
from supplypulse.risk.prescriptive import METHOD, NO_COSTED_OPTION, TITLES

TWIN_STATES = (("baseline", "Baseline", "#416797", "dot"),
               ("disruption", "Disruption", "#b54822", "dash"),
               ("mitigation", "Mitigation", "#087767", "solid"))


def twin_day(twin, day):
    if not twin or day is None or not 1 <= day <= 30:
        return None
    rows = []
    for state, label, _, _ in TWIN_STATES:
        point = twin["states"][state][int(day) - 1]
        rows.append([label, *[f"{point[key]:,.2f}" for key in
                             ("opening", "receipts", "demand", "fulfilled", "closing", "shortage", "cumulative_shortage")],
                     f"{point['stockout_by_day']:.1%}"])
    return html.Div([
        html.H4(f"Day {point['day']} · {point['date']}"),
        grid(["Plan", "Opening", "Receipts", "Demand", "Filled", "Closing", "Short today",
              "Short to date", "Stockout risk to date"], rows),
    ])


def inventory_twin(result):
    twin = result.get("inventory_twin")
    if not twin:
        return None
    fig = go.Figure()
    states = twin["states"]
    dates = [p["date"] for p in states["baseline"]]
    for key, fill in (("closing_p10", None), ("closing_p90", "tonexty")):
        fig.add_scatter(x=dates, y=[p[key] for p in states["mitigation"]], mode="lines",
                        line=dict(width=0), fill=fill, fillcolor="rgba(8,119,103,0.12)",
                        hoverinfo="skip", showlegend=False)
    for state, label, color, dash in TWIN_STATES:
        fig.add_scatter(x=dates, y=[p["closing"] for p in states[state]], name=label, mode="lines",
                        line=dict(width=2.5, color=color, dash=dash),
                        hovertemplate=label + " · %{y:,.2f} units<extra></extra>")
    fig.update_layout(template="plotly_white", height=300, hovermode="x unified",
                      margin=dict(l=54, r=24, t=42, b=40), legend=dict(orientation="h", y=1.18),
                      yaxis=dict(title="Closing units", rangemode="tozero"), xaxis=dict(nticks=7))
    return html.Section([
        html.H3(f"Inventory twin · {twin['component_id']} at {twin['warehouse_id']}"),
        html.P(f"Snapshot {twin['as_of']}. Lines show mean closing stock. The shaded band covers "
               "the 10th to 90th percentiles for mitigation."),
        html.P(f"{twin['omitted_receipts']} incomplete receipt records excluded. Supply may be understated.",
               role="alert") if twin["omitted_receipts"] else None,
        dcc.Graph(id="twin-chart", figure=fig, config={"displayModeBar": False, "responsive": True}),
        html.Label("Inspect a forecast day", htmlFor="twin-day"),
        dcc.Slider(id="twin-day", min=1, max=30, step=1, value=1,
                   marks={d: str(d) for d in (1, 7, 14, 21, 30)}, updatemode="mouseup"),
        dcc.Store(id="twin-data", data=twin),
        html.Div(twin_day(twin, 1), id="twin-details", **{"aria-live": "polite"}),
        html.P("Daily units are averages across simulations. Extra buffer increases opening stock. "
               "Bridging orders and transfers count as receipts. Unfilled demand is lost each day. "
               "Risk is the share of runs with a shortage above half a unit by the selected day."),
    ], className="planner-panel")


def network_table(result):
    points = result["stockpoints"]
    paths = [[" → ".join(p["path"]), f"{p['share']:.2%}", "Yes" if p["has_receipts"] else "No"]
             for p in result["paths"]]
    rows = [[p["component_id"], p["warehouse_id"], ", ".join(p["suppliers"]),
             *[f"{p[k]:,.2f}" for k in ("baseline_units", "direct_units", "network_units")],
             f"{p['risk_before']:.1%} → {p['risk_after']:.1%}",
             f"₹{p['direct_extra_inr']:,.2f}", f"₹{p['downstream_extra_inr']:,.2f}"] for p in points]
    links, missing = len(result["unknown_links"]), len(result["missing_inventory"])
    omitted = result["receipt_coverage"]["omitted_records"]
    direct, indirect = result["direct_extra_inr"], result["downstream_extra_inr"]
    return html.Div([
        html.H4(f"{result['supplier_id']} · {result['delay_days']} days of delay · {result['as_of']}"),
        html.P(f"Partial coverage · {links} invalid links, {missing} locations without inventory, "
               f"{omitted} incomplete receipt records excluded.", role="alert") if links or missing or omitted else None,
        html.Strong(f"Additional shortage value over 30 days ₹{direct + indirect:,.2f} · "
                    f"Direct ₹{direct:,.2f} · Downstream ₹{indirect:,.2f}") if points else
        html.P("No scheduled receipts matched the reachable suppliers and current inventory."),
        html.P("The starting supplier’s deliveries are delayed in full. For downstream suppliers, the model "
               "delays the fraction implied by the strongest path, multiplying shares along that path. "
               "The remaining units keep their original delivery dates."),
        grid(["Supplier path", "Share delayed", "Scheduled receipts"], paths),
        html.H4("Expected shortage in units") if points else None,
        grid(["Component", "Warehouse", "Suppliers", "Baseline", "Direct delay", "Network delay",
              "Stockout risk", "Direct increase", "Downstream increase"], rows) if points else None,
        html.P("Estimates use component costs and 800 simulations. They exclude production downtime and lost revenue."),
    ])


def portfolio_table(result):
    selected = result["selected"]
    rows = [[p["component_id"], p["warehouse_id"], TITLES[p["action_type"]], p["source_id"],
             p["quantity"], p["arrival"], f"₹{p['cost_inr']:,.2f}", f"₹{p.get('donor_cost_inr', 0):,.2f}",
             f"₹{p['net_inr']:,.2f}", p["quote_id"]] for p in selected]
    empty = ("No eligible quotes for this snapshot." if not result["eligible_quotes"]
             else "No available package improves net value within this budget.")
    return html.Div([
        html.P(f"{result['as_of']} · {result['stockpoints']} stockpoints · {result['delay_days']} days of delay · "
               f"₹{result['budget_inr']:,.2f} shared budget"),
        html.P("Includes synthetic quotes.") if result["simulation_quotes"] else None,
        html.Strong(f"Spend ₹{result['spend_inr']:,.2f} · Remaining ₹{result['remaining_inr']:,.2f} · "
                    f"Modeled net value ₹{result['modeled_net_inr']:,.2f}"),
        grid(["Component", "Warehouse", "Action", "Source", "Units", "Arrival", "Spend",
              "Donor shortage cost", "Net value", "Quote"], rows) if rows else html.P(empty),
        html.P("The plan selects among fixed quantities sized separately for each quote. "
               "A component at a warehouse can participate only once, including as a donor. "
               "Net value deducts spending and expected donor shortage costs. Nothing is reserved or dispatched."),
    ])


def offer_table(result):
    comparison = result.get("offer_comparison")
    if not comparison:
        return None
    if comparison.get("reason"):
        return html.P("Quote comparison unavailable. " + comparison["reason"], role="alert")
    rows = []
    for item in comparison["options"]:
        kind = item["action_type"]
        label = TITLES.get(kind, "Extra buffer")
        source = " / ".join(filter(None, [item.get("quote_id"), item.get("source_id")]))
        rows.append([label, source or "—", item.get("arrival", "—"), item.get("quantity", "—"),
                     item.get("units_avoided", "—"),
                     *[f"₹{item[k]:,.2f}" if k in item else "—" for k in ("cost_inr", "net_inr")],
                     item.get("reason", item["status"])])
    if comparison["quote_id"]:
        message = f"Highest modeled net value · {comparison['quote_id']}"
    elif any(row["status"] == "conditional" for row in comparison["options"]):
        message = "No quoted action improves modeled net value over doing nothing."
    else:
        message = "No eligible quote covers a preventable shortage within these limits."
    synthetic = any((item.get("quote_id") or "").startswith("SIMQ-") for item in comparison["options"])
    budget = comparison["budget_inr"]
    return html.Section([
        html.H3("30-day quote comparison"), html.Strong(message),
        html.P("SIMQ quotes use synthetic prices and capacity.") if synthetic else None,
        html.P(f"Quote budget ₹{budget:,.2f}" if budget is not None else "No quote budget set."),
        html.P("Each quote is evaluated separately against the same disruption before manual mitigation. "
               "Net value uses component cost less extra spending and assumes delivery as quoted. "
               "No inventory or funds are reserved."),
        grid(["Action", "Quote / source", "Arrival", "Units", "Shortage avoided (units)", "Spend", "Net", "Status"], rows),
    ], className="planner-panel")


HISTORICAL_ASSUMPTIONS = {
    "air_expedite": ("Transit reduced by 10–14 days", "Confirm carrier capacity and cutoff"),
    "switch_backup_supplier": ("Backup lead time of 5–7 days", "Confirm qualification, MOQ and capacity"),
    "transfer_buffer_stock": ("Transfer arrives in 2–3 days", "Confirm donor surplus and route"),
    "accept_risk": ("Current inbound schedule", "Monitor stock and delivery dates"),
}


def compare_actions(alert, can_approve):
    options = alert.get("prescriptive_action_options", [])
    suffix = "|"+alert["estimate_id"] if alert.get("estimate_id") else ""
    if not options:
        return html.P(alert.get("options_unavailable_reason") or "No recorded estimates.")
    dated = any(o.get("estimation_method") == METHOD for o in options)
    day = str(alert.get("as_of_date") or alert.get("created_at") or "date unavailable")[:10]
    available = []
    rows = []
    blocked = {}
    current = alert.get("current") or {}
    covered = (current.get("planning_context") or {}).get("units_at_risk") == 0
    delay = current.get("delay_test")
    guidance = []
    catalog = alert.get("synthetic_quotes")
    if catalog:
        guidance.append(html.Details([
            html.Summary(f"Synthetic quotations ({len(catalog)}) · training prices only"),
            html.P("Cost equals the fixed fee plus the premium per unit moved. Only options that reduce "
                   "a projected shortage and arrive in time can be proposed. Standby and transfer capacity is shared "
                   "across warehouses. Approval holds units until the operating date changes. Choose Executing "
                   "before then to queue a simulated dispatch."),
            grid(["Action", "Source", "Order", "Capacity", "Arrival", "Fixed fee", "Per unit", "Valid through"],
                 [[TITLES[q["action_type"]], q["source_id"], q["order_id"] or "New supply",
                   q["available_units"], str(q["revised_eta"]), f"₹{float(q['fixed_cost']):,.2f}",
                   f"₹{float(q['unit_premium']):,.2f}", str(q["valid_until"])] for q in catalog]),
        ]))
    if alert.get("estimate_id") and covered:
        guidance.append(html.P("No extra units needed on the current 14-day plan. "
                               "The projected shortage costs ₹0 if deliveries arrive as planned. "
                               "The risk score also considers uncertainty."))
    if delay:
        guidance.append(html.P(
            f"Next delivery due {delay['next_eta']}. If all planned arrivals slip by 7 days, "
            f"the 14-day shortage would be {delay['units']:g} units"
            + (f" starting {delay['first_day']}." if delay.get("first_day") else ".")
        ))
        if delay.get("expected_loss") is not None:
            guidance.append(html.P(f"Estimated impact if 7 days late · {inr(delay['expected_loss'])}. "
                                   "This comparison holds the stockout probability fixed."))
    columns = ["Action", "Net benefit (INR)", "Cost (INR)", "Quantity and timing", "Feasibility"]
    for option in options:
        action = option["action_type"]
        state = option.get("feasibility", "historical")
        if state == "unavailable" and alert.get("estimate_id"):
            reason = option.get("description") or "Confirm price, quantity and delivery date."
            blocked.setdefault(reason, []).append(option["title"])
            continue
        if state != "unavailable" and option.get("estimated_cost") is not None and option.get("net_savings") is not None:
            available.append(option)
        historical_timing, owner_check = HISTORICAL_ASSUMPTIONS.get(action, ("ETA unrecorded", "Confirm operational inputs"))
        if action == "accept_risk":
            timing = "Current inbound schedule"
            check = "Monitor stock and receipts"
        elif state == "historical":
            timing = f"Historical assumption · {historical_timing}"
            check = owner_check
        else:
            identifiers = " · ".join(str(option[k]) for k in ("source_id", "order_id", "shipment_id", "quote_id") if option.get(k))
            eta = option.get("revised_eta")
            original = option.get("original_eta")
            timing = html.Div([
                html.Div(f"{option['quantity']:g} units") if option.get("quantity") is not None else None,
                html.Div(f"{original} → {eta}" if original and eta else f"Arrival {eta or 'unconfirmed'}"),
                html.Small(identifiers),
            ])
            check = "Unavailable" if state == "unavailable" else owner_check
        title = option["title"]
        badge = None
        if option.get("is_recommended"):
            if dated and action == "accept_risk":
                badge = title
                title = "Monitor stock and verify receipts"
                if covered and alert.get("estimate_id"):
                    badge = "Monitor the delivery plan"
                    check = "Confirm arrival dates and check for delays."
                elif badge == NO_COSTED_OPTION:
                    check = "Confirm receipt dates and obtain quotes if additional supply is needed."
            else:
                badge = "Monitor daily" if action == "accept_risk" else "Best estimated benefit · feasibility pending"
        roi = option.get("roi_pct")
        benefit, cost, saving = [inr(option[k]) if option.get(k) is not None else "Unavailable"
                                 for k in ("net_savings", "estimated_cost", "estimated_saving")]
        probability = f'{option["p_after"]:.1%}' if option.get("p_after") is not None else "Unavailable"
        details = html.Details([
            html.Summary("Estimate details"),
            html.P(f"Avoided loss {saving} · " + (f"ROI {roi:.1f}%" if roi is not None else "No spend" if option.get("estimated_cost") == 0 else "ROI unavailable")),
            html.P(("Served 14d probability (fixed) " if dated else "Modeled 14-day probability ") + probability),
            html.P(option.get("description")),
        ])
        cells = [
            html.Div([html.Strong(title), html.Small(badge, className="ops-benefit-label") if badge else None]),
            html.Strong(benefit), cost, timing, html.Div([check, details]),
        ]
        rows.append(html.Tr([html.Td(c, **{"data-label": name}) for name, c in zip(columns, cells)]))
    return html.Div([
        *guidance,
        html.Div([html.P(f"{', '.join(names)} — {reason}") for reason, names in blocked.items()],
                 className="ops-note") if blocked else None,
        html.P(f"Historical illustration · {day}. These modeled amounts use the archived action assumptions."
               if not dated else "Every option uses the same served 14-day stockout probability. "
               "Moving supply changes the projected shortage quantity and downtime. The quote gives the intervention cost.") if not blocked or len(rows) > 1 else None,
        html.P("Net benefit is avoided expected loss less intervention cost. Confirm quantity, capacity, arrival and cost before execution.") if not blocked or len(rows) > 1 else None,
        html.Div(html.Table([html.Thead(html.Tr([html.Th(c) for c in columns])), html.Tbody(rows)],
                            className="sp-decision-table ops-action-comparison"), style={"overflowX": "auto"}),
        html.Div("Action for approval or rejection", className="planner-select-label") if can_approve else None,
        dcc.Dropdown(id={"type": "op-selected-action", "alert": alert["alert_id"]},
                     options=[{"label": "Monitor stock and verify receipts" if dated and o["action_type"] == "accept_risk"
                               else o["title"], "value": o["action_type"]+suffix} for o in available],
                     value=next((o["action_type"]+suffix for o in available if o["is_recommended"]), None) if can_approve else None,
                     clearable=False, disabled=not can_approve or not available, style={"display": "block" if can_approve else "none"}),
    ])


def drivers_figure(ev):
    drivers = ev.get("drivers", [])
    fig = go.Figure()
    if drivers:
        labels = [r["text"].removeprefix("Model driver: ").split(" =")[0] for r in drivers]
        labels = [label.replace("sm_financial_health", "supplier financial health").replace("_", " ") for label in labels]
        if all(r.get("raw_shap") is not None and r.get("explanation_scale") == "raw_margin_log_odds" for r in drivers):
            fig.add_bar(x=[r["raw_shap"] for r in drivers], y=labels, orientation="h",
                        marker_color="#2563eb", hovertext=[r["text"] for r in drivers])
            return fig.update_layout(title="Model drivers · signed SHAP values",
                                     xaxis_title="Model log-odds<br>(before calibration)",
                                     yaxis={"automargin": True}, margin={"l": 12, "r": 12})
        fig.add_bar(x=[r["evidence_weight"] for r in drivers], y=labels, orientation="h",
                    marker_color="#2563eb", hovertext=[r["text"] for r in drivers])
    return fig.update_layout(title="Relative evidence weight" if drivers else "No stored model drivers",
                             xaxis={"title": "Evidence share", "tickformat": ".0%"},
                             yaxis={"automargin": True}, margin={"l": 12, "r": 12})


def alert_header(alert, summary=None, can_simulate=False, *, show_decisions=True):
    component = alert.get("entity_type") == "component"
    plan = alert.get("planning_context") or {}
    order = alert.get("entity_type") == "order"
    supplier = alert.get("driver_supplier_id") if component or order else alert.get("entity_id")
    context = {"component_id": alert["entity_id"], "warehouse_id": alert.get("warehouse_id")} if component else {}
    if order:
        context = {"component_id": plan.get("component_id"), "warehouse_id": alert.get("warehouse_id")}
    if supplier:
        context["supplier_id"] = supplier
    query = urlencode({k: v for k, v in context.items() if v})
    options = alert.get("prescriptive_action_options", [])
    baseline = next((o for o in options if o["action_type"] == "accept_risk"), {})
    method = "14-day modeled stockout impact" if component else "historical supplier exposure"
    if plan and not component:
        method = "order material impact" if order else "14-day material exposure"
    loss = alert.get("expected_loss")
    dated = baseline.get("estimation_method") == METHOD
    if dated:
        basis = ("Dated receipts and demand determine shortage exposure. The stored 14-day probability "
                 "weights lost margin and incremental downtime. Each intervention carries its own cost.")
    elif baseline.get("estimation_method") == "stockout_margin_and_incremental_downtime_v2":
        basis = ("Baseline loss combines lost margin and incremental line-stop cost. Air freight is charged separately "
                 "on the expedite option. Confirm that the configured line-stop rate excludes lost margin.")
    elif component and baseline:
        basis = ("Historical cost assumptions combine lost margin, an expedite premium and a line-stop penalty. "
                 "Check potential overlap before using this estimate to approve spending.")
    elif plan.get("assumptions"):
        basis = plan["assumptions"]
    elif not component:
        basis = "Supplier exposure is a usage- and unit-cost-based estimate with a ₹50,000 minimum."
    else:
        basis = "Cost assumptions unavailable for this alert."
    units = plan.get("units_at_risk")
    unit_label = f"{units:g}" if units is not None else "unknown"
    original = [
        html.P(summary, className="ops-notice") if summary else None,
        html.P(f'{str(alert.get("as_of_date") or alert.get("created_at", ""))[:10]} · Supplier {supplier or "unavailable"} · '
               f'{alert.get("new_level", "unknown")} risk · {alert.get("status", "unknown")} · {alert.get("assigned_owner") or "Unassigned"}'),
        html.P("Shadow order warning · delivery notifications disabled") if alert.get("is_shadow") else None,
        html.P(plan.get("assumptions")) if component and plan.get("assumptions") else None,
        html.P(f'{alert.get("score", "unavailable")}% of required units lack a timely receipt' if order
               else f'Risk score {fmt(alert.get("score"), precision=1)} / 100'),
        html.Div([
            html.P(f'Act by {plan.get("action_by") or "unknown"} · Units at risk {unit_label}'),
            html.P("Purchase orders · " + (", ".join(plan.get("order_ids") or []) or "None recorded")),
            html.Details([html.Summary("Evidence used for this case"),
                          html.P(f'Observation date {plan.get("evidence_as_of") or "unknown"}'),
                          html.P("Rule version " + plan["rule_version"]) if plan.get("rule_version") else None,
                          html.P("Model version " + plan["model_version"]) if plan.get("model_version") else None,
                          html.P("Source batches · " + (", ".join(plan.get("source_batches") or []) or "Unrecorded"))]),
        ]) if plan else None,
        html.P(f'{"Served" if dated else "Archived"} 14-day stockout probability {baseline["p_after"]:.1%} · Action baseline stored with alert '
               f'#{alert["alert_id"]} for {str(alert.get("as_of_date") or alert.get("created_at") or "date unavailable")[:10]}')
        if baseline.get("p_after") is not None else None,
        html.P(f"{'Estimated loss' if component else 'Estimated material exposure' if plan else 'Estimated exposure'} "
               f"({method})  {inr(loss) if loss is not None else 'unavailable'}"),
        html.Details([html.Summary("Financial assumptions"), html.P(basis)]),
    ]
    current = alert.get("current")
    if current is not None:
        ctx = current.get("planning_context") or {}
        units = ctx.get("units_at_risk")
        deadline = ctx.get("action_by") or ("No projected shortage" if units == 0 else "Unavailable")
        impact = current.get("expected_loss")
        body = [
            html.H4("Current assessment"),
            html.P(f'{alert.get("current_as_of") or "Date unavailable"} · {(current.get("level") or "Unscored").title()} risk · '
                   f'{alert.get("status")} · {alert.get("assigned_owner") or "Unassigned"}'),
            html.P(f'Risk score {fmt(current.get("score"), precision=1)} / 100'),
            html.P(f'14-day stockout probability {pct(current.get("p_stockout_14d"))} · '
                   f'Stock cover {fmt(current.get("cover"), " days", 1)}') if component else None,
            html.P(f"On hand {fmt(current['on_hand'])} units · Safety stock {fmt(current['safety_stock'])} units")
            if component and current.get("safety_stock") is not None and current.get("on_hand") is not None else None,
            html.P("No projected shortage over 14 days · 0 units at risk" if component and units == 0 else
                   f"Act by {deadline} · Units at risk {units:g}" if units is not None else f"Act by {deadline} · Units at risk unavailable"),
            html.P("Purchase orders · " + (", ".join(ctx.get("order_ids") or []) or ("None outstanding" if ctx else "Unavailable"))),
            html.P(f'Current estimated impact {inr(impact) if impact is not None else "Unavailable"}'),
            html.Details([html.Summary("Original alert and evidence at issue"), *original]),
        ]
    else:
        body = [html.H4("Alert at issue"), *original]
    return html.Div([
        html.H3(f'{alert["entity_id"]} · {alert.get("warehouse_id") or "Supplier"} · Alert #{alert["alert_id"]}'),
        *body,
        html.Nav([
            html.A("Compare actions", href="#action-comparison"), html.A("Review evidence", href="#alert-evidence"),
            html.A("Record a decision", href="#record-decision") if show_decisions else None,
            html.A("Decision history", href="#decision-history") if show_decisions else None,
            dcc.Link("Inventory & demand", href="/app/inventory?" + query) if context.get("component_id") else None,
            dcc.Link("Open Scenario Lab", href="/app/scenarios?" + query) if can_simulate else None,
        ], className="planner-case-links", **{"aria-label": "Selected alert"}),
    ], className="planner-panel planner-case")


def counterfactual_details(cf):
    if not cf:
        return html.P("No counterfactual comparison available.")
    scenarios = []
    for s in cf.get("scenarios", []):
        scenarios.append(html.Li([
            html.Strong(s.get("intervention") or s.get("description")),
            html.P(f'Modeled score {s["new_score"]:.1f} / 100 · {s.get("method", "unknown")} · '
                   f'Features present {s.get("feature_completeness", 0):.0%} · Data {s.get("data_as_of") or "unavailable"}'),
            html.P(f'Model {s.get("model_version") or "unavailable"} · Feasibility {s.get("feasibility", "unverified")}'),
            html.P("Check " + ", ".join(s.get("constraints", []))),
        ]))
    return html.Details([html.Summary("What-if scores using the data dates shown below"),
                         html.P("Each test uses the data date shown beside its score. A historical score can differ from current risk. Testing an option does not change any order."),
                         html.Ul(scenarios)])


def order_evidence(observation):
    if not observation:
        return None
    evidence = observation["evidence"]
    needed = str(observation["need_by"])[:10]
    lots = evidence["lots"].get(observation["order_id"], [])
    return html.Div([
        html.H4("Purchase-order evidence at issue"),
        html.P(f'{evidence["on_hand"]:g} units on hand · {evidence["avg_daily_usage"]:g} units used per day'),
        html.P(f'{observation["required_units"]} units needed by {needed}. '
               f'{observation["units_at_risk"]} lacked a timely receipt.'),
        html.Ul([html.Li(
            f'{lot["shipment_id"] or "Undispatched balance"} · '
            f'{lot["outstanding_units"] if lot["outstanding_units"] is not None else "Unknown"} units · '
            f'{lot["promised_date"] or "No ETA"} ({lot["eta_status"]})') for lot in lots]),
    ])


def scenario_receipt_coverage(coverage):
    if coverage is None:
        detail = "Receipt coverage unavailable for this result."
    else:
        included = coverage["scheduled_records"]
        omitted = coverage["omitted_records"]
        if not included and not omitted:
            detail = "No outstanding receipt records at the simulated stockpoints."
        else:
            detail = f"Scheduled records {included:,} · Omitted records {omitted:,} across the simulated stockpoints."
            if omitted:
                detail += (f' Known outstanding units omitted {coverage["known_omitted_units"]:,} · '
                           f'Records with unknown quantity {coverage["unknown_quantity_records"]:,}. '
                           "The simulation excludes receipts missing an arrival date or quantity.")
    return html.P([html.Strong("Receipt coverage. "), detail], id="scenario-receipt-coverage")


def scenario_economics(result):
    e = result.get("response_economics")
    if not e:
        return None
    margin = e["modeled_margin_inr"]
    avoided = e["shortage_value_avoided_inr"]
    if margin is None:
        verdict = "Enter the total extra cost and compare again to estimate the margin."
    elif margin == 0:
        verdict = "The response breaks even at the modeled component values."
    elif margin > 0:
        verdict = f"Modeled reduction exceeds spending by {inr(margin, 2)}."
    else:
        verdict = f"Modeled shortfall after spending is {inr(-margin, 2)}."
    return html.Section([
        html.H4("Response cost over 30 days"),
        html.P("Against the disruption alone, expected shortage value "
               + (f"falls by {inr(avoided, 2)}." if avoided > 0 else
                  f"rises by {inr(-avoided, 2)}." if avoided < 0 else "stays the same.")),
        html.P(f"Extra spending entered for this scope is {inr(e['response_cost_inr'], 2)}.")
        if margin is not None else None,
        html.Strong(verdict),
        html.P("This estimate uses component costs. Actual savings depend on lost sales, downtime and execution costs."),
        html.P("Some inbound records were omitted. Verify receipt dates and quantities before acting.")
        if (result.get("receipt_coverage") or {}).get("omitted_records") else None,
    ], className="planner-panel", id="scenario-economics")


def scenario_table(result):
    rows = result["comparison"]
    columns = ("baseline", "disruption", "mitigation")
    metrics = [
        ("Highest stockpoint P(stockout), 30 days", "max_p_stockout_30d", lambda x: f"{x:.1%}"),
        ("Expected shortage, 30 days (units)", "expected_units_short_30d", lambda x: f"{x:,.1f}"),
        ("Expected shortage value, 30 days (INR)", "shortage_value_inr_30d", inr),
    ]
    return html.Div(html.Table([
        html.Thead(html.Tr([html.Th("Measure"), *[html.Th(c.title()) for c in columns]])),
        html.Tbody([html.Tr([html.Th(label), *[html.Td(fmt(rows[c][key])) for c in columns]]) for label, key, fmt in metrics]),
    ], className="sp-decision-table"), style={"overflowX": "auto"})

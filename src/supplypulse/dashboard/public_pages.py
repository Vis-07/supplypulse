"""Public product and account pages for the SupplyPulse planning workspace."""
from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs

from dash import dcc, html

from supplypulse.config import allow_demo_auth

SUMMARY_PATH = Path(__file__).resolve().parents[3] / "docs" / "validation_summary.json"


def _load_report(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _brand():
    return dcc.Link([
        html.Img(src="/assets/brand-mark.svg", alt="", className="pub-mark"),
        html.Span("SupplyPulse"),
    ], href="/", className="pub-brand")


def _public_navbar():
    return html.Header(html.Div([
        _brand(),
        html.Nav([html.A("Capabilities", href="/#capabilities"), html.A("How it works", href="/#architecture"),
                  html.A("Benchmarks", href="/#evidence")], className="pub-nav", **{"aria-label": "Product"}),
        html.Nav([dcc.Link("Sign in", href="/login", className="pub-signin"),
                  dcc.Link("Request access", href="/request-access", className="pub-button pub-primary")],
                 className="pub-account", **{"aria-label": "Workspace access"}),
    ], className="pub-wrap pub-header-row"), className="pub-header")


def _footer():
    return html.Footer(html.Div([
        _brand(),
        html.Nav([dcc.Link("Sign in", href="/login"), dcc.Link("Request access", href="/request-access"),
                  dcc.Link("Activate account", href="/activate")], **{"aria-label": "Account links"}),
    ], className="pub-wrap pub-footer-row"), className="pub-footer")


def _case_brief():
    return html.Aside([
        html.P("Synthetic case  /  31 Oct 2026", className="pub-brief-date"),
        html.H2("C246 at warehouse W01"),
        html.Dl([
            html.Div([html.Dt("Stock cover"), html.Dd(["2.2 ", html.Small("days")])]),
            html.Div([html.Dt("Overdue receipt"), html.Dd(["90 ", html.Small("units")])]),
        ]),
    ], className="pub-brief", **{"aria-label": "Historical demonstration case"})


def _benchmark_section():
    metrics = _load_report(SUMMARY_PATH)
    software = _load_report(SUMMARY_PATH.with_name("software_verification.json"))
    warning = _load_report(SUMMARY_PATH.with_name("supplier_warning_holdout.json")).get("previous_policy") or {}
    forecasts = metrics.get("forecasting") or {}
    placement = metrics.get("olist_order_placement") or {}
    handover = metrics.get("olist_carrier_handover") or {}

    def decimal(data, key):
        value = data.get(key)
        return f"{value:.3f}" if isinstance(value, (int, float)) else "unavailable"

    measures = [
        ("Supplier disruptions warned in advance",
         f"{warning['warned']} of {warning['disruptions']}" if warning.get("disruptions") else "Unavailable",
         (f"Independent synthetic replay of the serving policy. {warning['useful']} of {warning['episodes']} warnings "
          f"arrived 2–14 days before an affected disruption. Median notice for detected events was "
          f"{warning['median_advance_days']:g} days.") if warning.get("median_advance_days") else
         "Advance notice requires a dated disruption outcome."),
        ("Demand forecast error", decimal(forecasts, "ensemble_wape"),
         f"Holdout WAPE for the ensemble. The seasonal naive baseline scored {decimal(forecasts, 'seasonal_naive_wape')}. Lower is better."),
        ("Olist delivery delays", decimal(placement, "logistic_regression_roc_auc"),
         f"Order-placement ROC-AUC for logistic regression. At carrier handover it reached "
         f"{decimal(handover, 'logistic_regression_roc_auc')}."),
        ("Software checks passed", str(software.get("passed", "Unavailable")),
         f"Verification on {software.get('run_date', 'date unavailable')}. "
         f"{software.get('failed', '—')} failed and {software.get('skipped', '—')} skipped."),
    ]
    return html.Section([html.H2("Evaluation results"),
                         html.P(f"Model evaluation on {metrics.get('generated_at') or 'date unavailable'}. "
                                "The synthetic planning data and public Olist orders were evaluated separately."),
                         html.Div([html.Article([html.H3(label), html.Strong(value), html.P(detail)])
                                   for label, value, detail in measures], className="pub-results")],
                        id="evidence", className="pub-wrap pub-section")


def page_landing() -> html.Div:
    capabilities = [
        ("Shipment monitoring", "Track in-transit orders, expected arrivals and delay signals on each route."),
        ("Supplier risk", "See which suppliers put components at risk and trace their dependencies."),
        ("Inventory and demand", "Compare stock cover, open receipts and forecast demand at each warehouse."),
        ("Alert evidence", "Review dated observations and the signals behind each priority alert."),
        ("Scenario planning", "Simulate a delay, outage or demand change and compare your response."),
        ("Decision history", "Assign owners, review mitigation costs and record approvals and outcomes."),
    ]
    stages = [
        ("Collect", "Combine ERP orders and stock balances with weather, port activity and external indicators."),
        ("Reconcile", "Check incoming batches and keep dated inventory, shipment and supplier records in PostgreSQL."),
        ("Estimate", "Score stockout and delay risk, flag unexpected patterns and forecast component demand."),
        ("Act", "Investigate alerts, compare conditional responses and record the planner’s decision."),
    ]
    return html.Div([
        _public_navbar(),
        html.Main([
            html.Section([
                html.Div([
                    html.P("Supply chain planning", className="pub-kicker"),
                    html.H1(["See where supply", html.Br(), html.Em("is at risk.")]),
                    html.P("Follow a shortage from the first warning to a decision. "
                           "Bring stock, shipments and supplier evidence into one planning workspace.", className="pub-intro"),
                    html.Div([dcc.Link(["Enter workspace", html.Span("↗", **{"aria-hidden": "true"})],
                                        href="/login", className="pub-button pub-light"),
                              html.A("Explore capabilities ↓", href="#capabilities", className="pub-text-link")],
                             className="pub-hero-actions"),
                ], className="pub-hero-copy"),
                _case_brief(),
            ], className="pub-hero pub-wrap"),
            html.Section([
                html.H2("Inside the workspace"),
                html.Div([html.Article([html.H3(title), html.P(detail)]) for title, detail in capabilities],
                         className="pub-capabilities"),
            ], id="capabilities", className="pub-wrap pub-section"),
            html.Section(html.Div([html.H2("From source to decision"),
                                   html.Ol([html.Li([html.H3(title), html.P(detail)]) for title, detail in stages],
                                           className="pub-pipeline")], className="pub-wrap"),
                         id="architecture", className="pub-process pub-section"),
            _benchmark_section(),
        ]),
        _footer(),
    ], className="pub-site")


def _auth_page(title, intro, children):
    return html.Div([
        _public_navbar(),
        html.Main([
            html.Aside([html.Div([html.P("Supply chain planning", className="pub-kicker"),
                                  html.H2(["SupplyPulse", html.Br(), html.Em("workspace")])])], className="pub-auth-image"),
            html.Section([html.H1(title), html.P(intro, className="pub-form-intro"), *children], className="pub-form"),
        ], className="pub-wrap pub-auth-layout"),
        _footer(),
    ], className="pub-site")


def _field(label, field_id, input_type="text", **kwargs):
    return html.Div([html.Label(label, htmlFor=field_id),
                     dcc.Input(id=field_id, type=input_type, className="pub-input", **kwargs)], className="pub-field")


def _submit(label, element_id, secondary=False):
    return html.Button(label, id=element_id, n_clicks=0,
                       className="pub-button pub-secondary" if secondary else "pub-button pub-primary pub-submit")


def _feedback(element_id):
    return html.Div(id=element_id, className="pub-feedback", role="status")


def _demo_accounts():
    if not allow_demo_auth():
        return None
    roles = ["Viewer", "Planner", "Manager", "Admin"]
    return html.Details([
        html.Summary("Demo employee accounts"),
        html.Div(html.Table([
            html.Thead(html.Tr([html.Th("Role"), html.Th("Email"), html.Th("Password")])),
            html.Tbody([html.Tr([html.Td(role), html.Td(f"{role.lower()}@supplypulse.io"), html.Td(f"{role}Pass!2026")])
                        for role in roles]),
        ]), className="pub-accounts-table"),
    ], className="pub-demo")


def page_login() -> html.Div:
    return _auth_page("Sign in to your account", "Use your approved employee account to open the planning workspace.", [
        _field("Work email or username", "login-username", placeholder="you@company.com", autoComplete="username"),
        _field("Password", "login-password", "password", autoComplete="current-password"),
        _submit("Sign in", "btn-login-submit"), _feedback("login-feedback"),
        html.Div([html.Button("Forgot password?", id="btn-toggle-forgot", n_clicks=0, className="pub-link-button"),
                  dcc.Link("Request an account", href="/request-access")], className="pub-form-links"),
        html.Div([
            html.H2("Reset your password"),
            _field("Work email", "fp-email", "email", autoComplete="email"),
            _submit("Send reset token", "btn-fp-send", secondary=True),
            _field("Reset token", "fp-token", autoComplete="one-time-code"),
            _field("New password (at least 8 characters)", "fp-newpw", "password", autoComplete="new-password"),
            _submit("Reset password", "btn-fp-confirm"), _feedback("fp-feedback"),
        ], id="login-forgot-panel", className="pub-recovery", style={"display": "none"}),
        html.Div([html.Span("Have an activation token? "), dcc.Link("Activate your account", href="/activate")],
                 className="pub-form-note"),
        _demo_accounts(),
    ])


def page_request_access() -> html.Div:
    return _auth_page("Request workspace access", "An administrator will review your request and issue an activation link.", [
        _field("Full name", "req-name", autoComplete="name"),
        _field("Work email", "req-email", "email", autoComplete="email"),
        html.Div([_field("Company", "req-company", value="SupplyPulse Enterprise", autoComplete="organization"),
                  _field("Department", "req-dept", placeholder="Procurement")], className="pub-form-pair"),
        html.Div([html.Label("Requested role", htmlFor="req-role"),
                  dcc.Dropdown(id="req-role", options=[
                      {"label": "Viewer · Monitor risks and metrics", "value": "viewer"},
                      {"label": "Planner · Investigate alerts and run scenarios", "value": "planner"},
                      {"label": "Manager · Approve mitigations and review history", "value": "manager"},
                  ], value="planner", clearable=False)], className="pub-field"),
        html.Div([html.Label("Why do you need access?", htmlFor="req-reason"),
                  dcc.Textarea(id="req-reason", className="pub-input", placeholder="Describe your planning responsibilities.")],
                 className="pub-field"),
        _submit("Submit access request", "btn-request-submit"), _feedback("request-feedback"),
        html.Div([dcc.Link("Activate an approved account", href="/activate"), dcc.Link("Sign in", href="/login")],
                 className="pub-form-links"),
    ])


def page_activate(search: str | None = None) -> html.Div:
    query = parse_qs((search or "").lstrip("?"))
    return _auth_page("Activate your account", "Use the one-time token from your administrator to create a personal password.", [
        _field("Work email", "act-email", "email", value=query.get("email", [""])[0], autoComplete="email"),
        _field("Activation token", "act-token", value=query.get("token", [""])[0], autoComplete="one-time-code"),
        _field("Create password (at least 8 characters)", "act-password", "password", autoComplete="new-password"),
        _field("Confirm password", "act-confirm", "password", autoComplete="new-password"),
        _submit("Activate account", "btn-activate-submit"), _feedback("activate-feedback"),
        html.Div(dcc.Link("Back to sign in", href="/login"), className="pub-form-links"),
    ])

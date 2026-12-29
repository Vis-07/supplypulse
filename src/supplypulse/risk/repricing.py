"""Fresh decision estimates for live component cases, independent of archived evidence."""

import hashlib
import json

from sqlalchemy import text

from supplypulse.risk.generate import _component_economics
from supplypulse.risk.prescriptive import canonical_alert


def current_options(c, aid):
    row = c.execute(
        text("""SELECT i.date AS created,i.component_id,i.warehouse_id,i.on_hand,
        i.avg_daily_usage,r.p_stockout_14d,b.unit_cost,b.criticality,a.backup_supplier_id
        FROM serving.alerts a JOIN dwh.fact_inventory_daily i
        ON i.component_id=a.entity_id AND i.warehouse_id=a.warehouse_id
        JOIN dwh.dim_component b ON b.component_id=i.component_id
        JOIN serving.risk_scores_stockpoint r ON r.component_id=i.component_id
        AND r.warehouse_id=i.warehouse_id AND r.as_of_date=i.date
        WHERE a.alert_id=:a AND a.entity_type='component' AND i.date=(SELECT max(date) FROM dwh.fact_inventory_daily)"""),
        dict(a=aid),
    ).first()
    if not row or row.unit_cost is None:
        return []
    _, _, options = _component_economics(c, row, float(row.unit_cost), row.criticality, row.backup_supplier_id)
    return canonical_alert(dict(prescriptive_action_options=options))["prescriptive_action_options"]


def fingerprint(options):
    return hashlib.sha256(json.dumps(options, sort_keys=True, default=str).encode()).hexdigest()


def priced_alert(alert):
    from supplypulse.db import get_engine
    from supplypulse.streaming.erp import active

    if not active() or alert.get("entity_type") != "component":
        return alert
    with get_engine().connect().execution_options(isolation_level="REPEATABLE READ") as c:
        options = current_options(c, alert["alert_id"])
        from supplypulse.streaming.quotes import enabled
        if enabled():
            catalog = c.execute(text("""SELECT quote_id,action_type,source_id,available_units,revised_eta,
                valid_until,fixed_cost,unit_premium,order_id,shipment_id FROM dwh.available_interventions
                WHERE component_id=:cid AND warehouse_id=:wid AND left(quote_id,5)='SIMQ-' AND available_units>0
                AND quoted_on=(SELECT max(date) FROM dwh.fact_inventory_daily)
                ORDER BY action_type, quote_id"""), dict(cid=alert["entity_id"], wid=alert["warehouse_id"]))
            alert = dict(alert, synthetic_quotes=[dict(r) for r in catalog.mappings()])
    return canonical_alert(dict(alert, prescriptive_action_options=options, estimate_id=fingerprint(options)))

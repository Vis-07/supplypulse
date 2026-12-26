"""Human-owned mitigation lifecycle and notification delivery receipts."""
import os
from contextlib import closing
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from supplypulse.api.proposals import rows
from supplypulse.auth import get_permissions_for_role
from supplypulse.db import get_connection
from supplypulse.ownership import lock_cases, planner_access


class PlannerReview(BaseModel):
    outcome: Literal["confirmed_risk", "duplicate", "no_action_needed", "data_issue"]
    note: str | None = Field(None, max_length=2000)


class ActionUpdate(BaseModel):
    state: Literal["assigned", "executing", "verified_complete", "cancelled"]
    owner: str | None = Field(None, min_length=1, max_length=120)
    due_date: date | None = None
    workflow_reference: str | None = Field(None, min_length=1, max_length=200)
    observed_result: str | None = Field(None, min_length=1, max_length=2000)
    realized_savings: float | None = Field(None, allow_inf_nan=False)
    confirm: bool


TRANSITIONS = {"approved": ("assigned", "cancelled"), "assigned": ("executing", "cancelled"),
               "executing": ("verified_complete", "cancelled")}


def build_router(require_permission, get_alert, audit):
    router = APIRouter()

    @router.get("/alerts/{alert_id}/action")
    def action(alert_id: int, user=Depends(require_permission("alerts.read"))):
        case = get_alert(alert_id)
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM serving.mitigation_actions WHERE alert_id=%s", (alert_id,))
                row = cur.fetchone()
                current = dict(zip([d[0] for d in cur.description], row)) if row else {"state": "proposed", "alert_id": alert_id}
                cur.execute("SELECT state,units,source_id,destination,eta,order_id,received_on "
                            "FROM dwh.factory_allocations WHERE alert_id=%s", (alert_id,))
                current["allocation"] = next(iter(rows(cur)), None)
                if current.get("proposal_version") and user.role in ("planner", "manager", "admin"):
                    cur.execute("""SELECT * FROM serving.mitigation_proposals WHERE alert_id=%s
                                   ORDER BY revision DESC""", (alert_id,))
                    current["revisions"] = rows(cur)
                can_edit = ("alerts.acknowledge" in get_permissions_for_role(user.role)
                            and planner_access(user.role, user.user, case.get("assigned_owner")))
                allowed = TRANSITIONS.get(current["state"], ()) if can_edit else ()
                if allowed and current["allocation"]:
                    phase = current["allocation"]["state"]
                    if phase == "received":
                        allowed = ("verified_complete",)
                    elif phase in ("expired", "blocked", "queued"):
                        allowed = ("cancelled",)
                    elif phase in ("in_transit", "ordered"):
                        allowed = ()
                current["next_states"] = [state for state in allowed if state != "verified_complete" or user.role in ("manager", "admin")]
                return current
        finally:
            conn.close()

    @router.put("/alerts/{alert_id}/review")
    def review(alert_id: int, body: PlannerReview, user=Depends(require_permission("alerts.acknowledge"))):
        with closing(get_connection()) as conn, conn, conn.cursor() as cur:
            lock_cases(cur, user, [alert_id])
            cur.execute("SELECT review_outcome FROM serving.alerts WHERE alert_id=%s FOR UPDATE", (alert_id,))
            row = cur.fetchone()
            if row is None:
                raise HTTPException(404, "Alert not found")
            cur.execute("UPDATE serving.alerts SET review_outcome=%s WHERE alert_id=%s", (body.outcome, alert_id))
            audit(cur, user.user, "planner_review", alert_id,
                  {"previous": row[0], "outcome": body.outcome, "note": body.note, "role": user.role})
        return {"alert_id": alert_id, "review_outcome": body.outcome}

    @router.patch("/alerts/{alert_id}/action")
    def update(alert_id: int, body: ActionUpdate, user=Depends(require_permission("alerts.acknowledge"))):
        if not body.confirm:
            raise HTTPException(400, "Explicit confirmation is required")
        if body.state == "verified_complete" and user.role not in ("manager", "admin"):
            raise HTTPException(403, "Manager verification is required")
        if body.realized_savings is not None and body.state != "verified_complete":
            raise HTTPException(422, "Realized savings require a verified outcome")
        get_alert(alert_id)
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_xact_lock(7823462)")
                lock_cases(cur, user, [alert_id])
                cur.execute("SELECT * FROM serving.mitigation_actions WHERE alert_id=%s FOR UPDATE", (alert_id,))
                row = cur.fetchone()
                if not row:
                    raise HTTPException(409, "Manager approval is required before assignment")
                previous = dict(zip([d[0] for d in cur.description], row))
                if body.state not in TRANSITIONS.get(previous["state"], set()):
                    raise HTTPException(409, "Invalid action state transition")
                merged = {**previous, **body.model_dump(exclude_none=True)}
                required = {"assigned": ("owner", "due_date"), "executing": ("workflow_reference",),
                            "verified_complete": ("observed_result",)}.get(body.state, ())
                if any(not merged.get(k) for k in required):
                    raise HTTPException(422, "Missing required action details: " + ", ".join(required))
                from supplypulse.streaming.network import transition
                transition(cur, alert_id, body.state)
                cur.execute("""UPDATE serving.mitigation_actions SET state=%(state)s,owner=%(owner)s,
                    due_date=%(due_date)s,workflow_reference=%(workflow_reference)s,observed_result=%(observed_result)s,
                    realized_savings=%(realized_savings)s,updated_at=now() WHERE alert_id=%(alert_id)s""", merged)
                audit(cur, user.user, "mitigation_" + body.state, alert_id,
                      {"from": previous["state"], **body.model_dump(mode="json"), "role": user.role})
            conn.commit()
            return {"alert_id": alert_id, "state": body.state, "executed_by_system": False}
        finally:
            conn.close()

    @router.get("/alerts/{alert_id}/deliveries")
    def deliveries(alert_id: int, user=Depends(require_permission("alerts.read"))):
        get_alert(alert_id)
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT notification_id,channel,status,attempts,next_retry_at,delivered_at "
                            "FROM serving.notification_outbox WHERE alert_id=%s", (alert_id,))
                items = [dict(zip([d[0] for d in cur.description], row)) for row in cur.fetchall()]
                if os.getenv("ERP_PILOT_WAREHOUSE") or os.getenv("ALERT_DELIVERY_ENABLED", "false").lower() != "true":
                    for item in items:
                        if item["status"] == "pending":
                            item["sending_disabled"] = True
                return {"deliveries": items}
        finally:
            conn.close()

    return router

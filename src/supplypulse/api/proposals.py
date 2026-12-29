"""One immutable offer per revision, with a single manager decision."""
import json
from contextlib import closing
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from supplypulse.db import get_connection
from supplypulse.ownership import lock_cases
from supplypulse.risk.repricing import priced_alert
from supplypulse.streaming.erp import active


class Proposal(BaseModel):
    estimate_id: str | None = None
    action_type: str
    rationale: str = Field(min_length=1, max_length=2000)
    previous_revision: int = Field(ge=0)


class Decision(BaseModel):
    revision: int = Field(gt=0)
    decision: Literal["approved", "rejected"]
    note: str = Field(default="", max_length=2000)
    confirm: bool


def rows(cur):
    columns = [d[0] for d in cur.description]
    return [dict(zip(columns, row)) for row in cur.fetchall()]


def lock_alert(cur, aid):
    if active():
        cur.execute("SELECT pg_advisory_xact_lock(7823462)")
    cur.execute("SELECT status FROM serving.alerts WHERE alert_id=%s FOR UPDATE", (aid,))
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, "Alert not found")
    return row[0]


def build_router(permission, get_alert, audit):
    router = APIRouter()

    @router.get("/proposals")
    def inbox(user=Depends(permission("alerts.acknowledge"))):
        # Derive notifications from committed revisions so retries cannot duplicate them.
        manager = user.role in ("manager", "admin")
        where = "p.decision IS NULL" if manager else "(p.submitted_by=%s OR a.assigned_owner=%s)"
        with closing(get_connection()) as conn, conn.cursor() as cur:
            cur.execute("""SELECT p.alert_id,p.revision,p.submitted_at,p.submitted_by,p.decision,
                        p.decision_note,p.decided_at,p.decided_by,p.option_snapshot->>'title' AS title,
                        p.option_snapshot->>'estimated_cost' AS cost,a.entity_id,a.warehouse_id,a.status
                        FROM serving.mitigation_proposals p JOIN serving.alerts a USING(alert_id)
                        JOIN serving.mitigation_actions m USING(alert_id)
                        WHERE p.revision=m.proposal_version AND """ + where +
                        " ORDER BY coalesce(p.decided_at,p.submitted_at) DESC,p.alert_id",
                        () if manager else (user.user, user.user))
            items=rows(cur)
            if items and active():
                cur.execute("""SELECT alert_id,item FROM serving.case_watch WHERE alert_id=ANY(%s)
                    AND item LIKE 'proposal:%%' AND snapshot='true'::jsonb""",([r["alert_id"] for r in items],))
                stale=set(cur.fetchall())
                for item in items:
                    item["needs_review"]=(item["alert_id"],"proposal:"+str(item["revision"])) in stale
            return {"proposals": items}

    @router.post("/alerts/{aid}/proposals")
    def propose(aid: int, body: Proposal, user=Depends(permission("alerts.acknowledge"))):
        if user.role != "planner":
            raise HTTPException(403, "Only a planner can submit a proposal")
        note = body.rationale.strip()
        if not note:
            raise HTTPException(422, "Explain why you recommend this action")
        with closing(get_connection()) as conn, conn, conn.cursor() as cur:
            if lock_alert(cur, aid) == "resolved":
                raise HTTPException(409, "This alert has been resolved")
            lock_cases(cur, user, [aid])
            case=priced_alert(get_alert(aid))
            if case.get("estimate_id") and body.estimate_id!=case["estimate_id"]:
                raise HTTPException(409,"The current estimate changed. Refresh the case and check cost and benefit.")
            choices = case.get("prescriptive_action_options") or []
            option = next((o for o in choices if o["action_type"] == body.action_type
                           and o.get("estimated_cost") is not None and o.get("net_savings") is not None
                           and o.get("feasibility") != "unavailable"), None)
            if not option:
                raise HTTPException(422, "Select an available costed action")
            cur.execute("""INSERT INTO serving.mitigation_actions(alert_id,state) VALUES (%s,'proposed')
                        ON CONFLICT (alert_id) DO NOTHING""", (aid,))
            cur.execute("""SELECT state,proposal_version FROM serving.mitigation_actions
                        WHERE alert_id=%s FOR UPDATE""", (aid,))
            state, version = cur.fetchone()
            if version != body.previous_revision or state not in ("proposed", "rejected"):
                raise HTTPException(409, "Action changed. Reopen this alert to review its current state.")
            if version:
                cur.execute("""SELECT submitted_by FROM serving.mitigation_proposals
                            WHERE alert_id=%s AND revision=%s AND decision='rejected'""", (aid, version))
                if cur.fetchone() is None:
                    raise HTTPException(409, "Only rejected proposals can be revised")
            revision = version + 1
            cur.execute("""INSERT INTO serving.mitigation_proposals
                        (alert_id,revision,submitted_by,option_snapshot,rationale)
                        VALUES (%s,%s,%s,%s,%s)""", (aid, revision, user.user, json.dumps(option), note))
            cur.execute("""UPDATE serving.mitigation_actions SET state='proposed',proposal_version=%s,
                        updated_at=now() WHERE alert_id=%s""", (revision, aid))
            audit(cur, user.user, "mitigation_submitted", aid,
                  {"revision": revision, "selected_action": option, "note": note, "role": user.role})
        return {"revision": revision, "state": "proposed"}

    @router.post("/alerts/{aid}/proposals/decision")
    def decide(aid: int, body: Decision, user=Depends(permission("mitigations.approve"))):
        if not body.confirm or (body.decision == "rejected" and not body.note.strip()):
            raise HTTPException(422, "Confirm the decision and give a reason for rejection")
        with closing(get_connection()) as conn, conn, conn.cursor() as cur:
            status = lock_alert(cur, aid)
            cur.execute("""SELECT p.submitted_by,p.option_snapshot FROM serving.mitigation_actions m
                        JOIN serving.mitigation_proposals p USING(alert_id)
                        WHERE m.alert_id=%s AND m.state='proposed' AND m.proposal_version=p.revision
                        AND p.revision=%s AND p.decision IS NULL FOR UPDATE""", (aid, body.revision))
            row = cur.fetchone()
            if not row:
                raise HTTPException(409, "This revision is no longer pending. Reopen the alert.")
            planner, option = row
            if planner == user.user:
                raise HTTPException(403, "Another person must review your submission")
            if body.decision == "approved":
                if status == "resolved" or option not in (priced_alert(get_alert(aid)).get("prescriptive_action_options") or []):
                    raise HTTPException(409, "Alert resolved or estimate changed. Reject the outdated proposal.")
                from supplypulse.streaming.network import reserve
                reserve(cur, aid, option)
            cur.execute("""UPDATE serving.mitigation_proposals SET decision=%s,decided_by=%s,
                        decided_at=now(),decision_note=%s WHERE alert_id=%s AND revision=%s""",
                        (body.decision, user.user, body.note.strip(), aid, body.revision))
            cur.execute("UPDATE serving.mitigation_actions SET state=%s,updated_at=now() WHERE alert_id=%s",
                        (body.decision, aid))
            event = "approve_mitigation" if body.decision == "approved" else "reject_mitigation"
            audit(cur, user.user, event, aid, {"revision": body.revision, "selected_action": option,
                                              "note": body.note.strip(), "role": user.role})
        return {"revision": body.revision, "state": body.decision, "executed_by_system": False}

    return router

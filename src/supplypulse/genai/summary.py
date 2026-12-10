"""Plain-English management summary built ONLY from facts in the database.

If ANTHROPIC_API_KEY is set, Claude writes the text from a facts JSON (and is told not to add numbers);
the output is checked: every number it uses must appear in the facts, otherwise the template text is used.
Without a key the deterministic template is used, so the dashboard always has a summary.
"""
from __future__ import annotations

import json
import logging
import os
import re

import pandas as pd
import requests
from sqlalchemy import text

from supplypulse.db import get_connection, get_engine

log = logging.getLogger("supplypulse.genai")
MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")


def collect_facts(eng=None) -> dict:
    eng = eng or get_engine()
    def q(sql, **kw):
        return pd.read_sql(text(sql), eng, **kw)
    asof = q("SELECT max(as_of_date) d FROM serving.risk_scores_supplier").d[0]
    open_al = q("SELECT alert_id, entity_type, entity_id, prev_level, new_level, score, tti_days, recommended_action, "
                "driver_supplier_id, confirmed_signals, warehouse_id FROM serving.alerts WHERE status='open' AND NOT is_shadow "
                "ORDER BY priority DESC")
    top = []
    for a in open_al[open_al.entity_type == "component"].head(5).itertuples():
        ev = q("SELECT description FROM serving.alert_evidence WHERE alert_id=:a AND signal_type NOT IN "
               "('risk_change','model_driver') ORDER BY contribution DESC LIMIT 2", params={"a": int(a.alert_id)})
        top.append(dict(component=a.entity_id, warehouse=a.warehouse_id, change=f"{a.prev_level} to {a.new_level}",
                        score=round(float(a.score)), days_of_cover=None if pd.isna(a.tti_days) else round(float(a.tti_days)),
                        supplier=a.driver_supplier_id, evidence=ev.description.tolist(),
                        action=a.recommended_action))
    sup = q("SELECT s.supplier_id, s.score, s.level, s.score - coalesce(p.score, s.score) AS change_7d FROM serving.risk_scores_supplier s "
            "LEFT JOIN serving.risk_scores_supplier p ON p.supplier_id = s.supplier_id AND p.as_of_date = s.as_of_date - 7 "
            "WHERE s.as_of_date = :d ORDER BY s.score DESC LIMIT 5", params={"d": asof})
    stale = q("SELECT (CAST(:d AS date) - max(record_date)) AS days FROM dwh.fact_port_activity WHERE port_or_chokepoint_id NOT LIKE 'chokepoint%'",
              params={"d": asof}).days[0]
    caveats = (
        [f"Port-call data is {int(stale)} days old; route congestion may be understated."]
        if stale is not None and not pd.isna(stale)
        else ["Port-call telemetry is unavailable; route congestion may be understated."]
    )
    return dict(
        as_of_date=str(pd.Timestamp(asof).date()), open_alerts=int(len(open_al)),
        open_component_alerts=int((open_al.entity_type == "component").sum()),
        open_supplier_alerts=int((open_al.entity_type == "supplier").sum()),
        top_component_alerts=top,
        top_suppliers=[dict(supplier=r.supplier_id, score=round(float(r.score)), level=r.level, change_7d=round(float(r.change_7d), 1))
                       for r in sup.itertuples()],
        data_caveats=caveats)


def template_summary(f: dict) -> str:
    lines = [f"Supply risk summary for {f['as_of_date']}: {f['open_alerts']} alerts are open "
             f"({f['open_component_alerts']} on components, {f['open_supplier_alerts']} on suppliers)."]
    if f["top_component_alerts"]:
        lines.append("Most urgent components:")
        for c in f["top_component_alerts"]:
            cov = f", {c['days_of_cover']} days of stock on hand" if c["days_of_cover"] is not None else ""
            ev = (" " + c["evidence"][0]) if c["evidence"] else ""
            lines.append(f"- {c['component']} at {c['warehouse']} moved {c['change']} (score {c['score']}{cov}); "
                         f"supplier {c['supplier']}.{ev}")
    if f["top_suppliers"]:
        s = f["top_suppliers"][0]
        lines.append(f"Highest-risk supplier: {s['supplier']} (score {s['score']}, {s['level']}, "
                     f"{s['change_7d']:+.1f} points in 7 days).")
    lines += f["data_caveats"]
    lines.append("A manager or administrator approves a recommended action before a planner records its implementation.")
    return "\n".join(lines)


def _numbers(s: str) -> set[str]:
    return set(re.findall(r"\d+(?:\.\d+)?", s))


def claude_summary(f: dict) -> str | None:
    key = os.getenv("ANTHROPIC_API_KEY", "").strip()
    if not key:
        return None
    prompt = ("Write a short management summary (max 170 words, plain English, no markdown tables) for a supply-chain "
              "head. Use ONLY the facts in the JSON. Do not invent or compute any number; if a number is not in the JSON "
              "do not mention it. State that actions need human approval.\n\nFACTS:\n" + json.dumps(f))
    try:
        r = requests.post("https://api.anthropic.com/v1/messages", timeout=40,
                          headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                          json={"model": MODEL, "max_tokens": 500, "messages": [{"role": "user", "content": prompt}]})
        r.raise_for_status()
        out = "".join(b.get("text", "") for b in r.json()["content"]).strip()
    except Exception as exc:
        log.warning("Claude call failed (%s); using template", exc)
        return None
    extra = _numbers(out) - _numbers(json.dumps(f))
    if extra:
        log.warning("Claude summary used numbers not in the facts %s; using template", sorted(extra)[:5])
        return None
    return out


def generate_summary(save: bool = True) -> dict:
    f = collect_facts()
    txt = claude_summary(f)
    engine = "claude" if txt else "template"
    txt = txt or template_summary(f)
    if save:
        conn = get_connection()
        try:
            with conn.cursor() as cur:
                cur.execute("INSERT INTO serving.llm_summaries (as_of_date, engine, summary_text, facts) VALUES (%s,%s,%s,%s)",
                            (f["as_of_date"], engine, txt, json.dumps(f)))
            conn.commit()
        finally:
            conn.close()
    return dict(engine=engine, as_of_date=f["as_of_date"], summary=txt, facts=f)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    print(generate_summary()["summary"])

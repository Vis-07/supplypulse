"""Supplier dependency links (tier-2 -> tier-1) and synthetic news events.

Events are deliberately imperfect: only ~75% of real disruptions get a headline, headlines can lag
the real start by 0-3 days, and many headlines describe things that never hurt this supply chain.
"""
from __future__ import annotations

from datetime import timedelta

import numpy as np
import pandas as pd

from supplypulse.data_gen.erp_generator import COUNTRIES

TEMPLATES = {
    "weather": [
        "Typhoon warning issued for {place} ports, shipping advised to delay departures",
        "Severe storm and flooding disrupt road and rail links near {place}",
        "Cyclone expected to make landfall close to {place}, port operations suspended",
        "Heavy snowfall and gales halt freight movement around {place}",
    ],
    "strike": [
        "Dock workers at {place} begin strike over wages, cargo handling halted",
        "Trucking union announces nationwide strike affecting {place} deliveries",
        "Rail workers walk out near {place}, freight trains cancelled",
        "Labour dispute at {place} terminal escalates into stoppage",
    ],
    "port_closure": [
        "Congestion at {place} port causes vessel queues of several days",
        "{place} terminal closed after equipment failure, ships rerouted",
        "Berth shortage at {place} delays container unloading",
    ],
    "supplier_issue": [
        "Manufacturer in {place} reports capacity constraints and delayed shipments",
        "Plant at {place} cuts output after quality problems with raw material",
        "Supplier in {place} warns of liquidity problems and payment delays",
    ],
    "economic": [
        "Demand surge reported for {place} industrial goods as orders jump",
        "Fuel prices spike across {place} raising freight rates",
        "Currency slump in {place} unsettles import contracts",
    ],
    "geopolitical": [
        "New export restrictions announced affecting trade through {place}",
        "Border checks tighten near {place}, customs clearance slows",
        "Sanctions debate raises concerns for shipping lanes near {place}",
    ],
    "pandemic": [
        "Health authorities in {place} introduce new factory screening rules",
        "Outbreak fears prompt temporary closures of facilities near {place}",
    ],
    "cyber": [
        "Cyber attack disrupts logistics software at a {place} operator",
        "Ransomware incident hits freight forwarder based in {place}",
    ],
}
KIND_TO_TYPE = {
    "weather_event": "weather", "port_strike": "strike", "demand_surge": "economic",
    "supplier_degradation": "supplier_issue", "financial_distress": "supplier_issue",
    "single_source_failure": "supplier_issue", "transient_delay": "supplier_issue",
}


def build_dependencies(suppliers: pd.DataFrame, rng: np.random.Generator) -> pd.DataFrame:
    rows = []
    t2 = suppliers[suppliers.tier == 2]
    for r in suppliers[suppliers.tier == 1].itertuples():
        pool = t2[(t2.category == r.category) & (t2.supplier_id != r.supplier_id)].supplier_id.tolist()
        if not pool:
            continue
        for up in rng.choice(pool, size=min(len(pool), int(rng.integers(1, 3))), replace=False):
            rows.append(dict(upstream_supplier_id=str(up), downstream_supplier_id=r.supplier_id,
                             share=round(float(rng.uniform(0.3, 0.7)), 2)))
    return pd.DataFrame(rows, columns=["upstream_supplier_id", "downstream_supplier_id", "share"])


def build_events(gt: pd.DataFrame, suppliers: pd.DataFrame, rng: np.random.Generator,
                 start, end) -> pd.DataFrame:
    sup_country = dict(zip(suppliers.supplier_id, suppliers.country_iso3))
    rows = []

    def add(day, region, etype, place, sev):
        text = str(rng.choice(TEMPLATES[etype])).format(place=place)
        rows.append(dict(event_date=day, region=region, event_type=etype, headline=text,
                         severity_score=round(float(np.clip(sev, 0.5, 10)), 1)))

    for g in gt.itertuples():
        etype = KIND_TO_TYPE[g.disruption_type]
        if g.disruption_type == "transient_delay" or rng.random() > 0.75:
            continue                                  # no headline for short blips or by chance
        n_news = 2 if (g.end_date - g.start_date).days > 20 else 1
        for _ in range(n_news):
            lag = int(rng.integers(0, 4)) + int(rng.integers(0, max(1, (g.end_date - g.start_date).days // 3)))
            day = min(g.start_date + timedelta(days=lag), end)
            if g.entity_type == "supplier":
                region = sup_country[g.entity_id]
                place = COUNTRIES[region][0]
            elif g.entity_type == "country":
                region, place = g.entity_id, COUNTRIES[g.entity_id][0]
            elif g.entity_type == "region":
                region, place = g.entity_id, g.entity_id
            else:
                region, place = "Global", "global markets"
            add(day, region, etype, place, g.severity * 10 + float(rng.normal(0, 1)))

    # unrelated news: hard negatives (strikes/storms that never touch this supply chain)
    iso = sorted(COUNTRIES)
    span = (end - start).days
    types = list(TEMPLATES)
    for _ in range(60):
        day = start + timedelta(days=int(rng.integers(0, span)))
        c = str(rng.choice(iso))
        add(day, c, str(rng.choice(types)), COUNTRIES[c][0], float(rng.uniform(1, 5)))

    df = pd.DataFrame(rows).sort_values("event_date").reset_index(drop=True)
    df.insert(0, "event_id", [f"EV{i + 1:04d}" for i in range(len(df))])
    df["available_date"] = [d + timedelta(days=1) for d in df["event_date"]]
    df["nlp_category"] = None
    df["source"] = "NewsWire (synthetic)"
    return df

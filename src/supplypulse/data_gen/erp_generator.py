"""Synthetic ERP data generator for SupplyPulse.

Produces suppliers, components, warehouses, carriers, orders, shipments,
daily inventory and daily demand, plus a ground-truth table of injected
disruptions (used later to label risk and to validate alerts).

Run:
    python -m supplypulse.data_gen.erp_generator --small --load      # quick test set
    python -m supplypulse.data_gen.erp_generator --load              # full set
    python -m supplypulse.data_gen.erp_generator --small --csv-dir data/sample
"""
from __future__ import annotations

import argparse
import logging
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger("supplypulse.data_gen")

SOURCE = "synthetic_erp"
BATCH_ID = "gen_v1"


# --------------------------------------------------------------------------- #
# Configuration and reference data
# --------------------------------------------------------------------------- #
@dataclass
class GenConfig:
    seed: int = 42
    n_suppliers: int = 60
    n_components: int = 250
    n_warehouses: int = 8
    months: int = 18
    end_date: date = date(2026, 10, 31)
    use_external: bool = True      # couple lead times to the real weather / PortWatch / GSCPI data if loaded

    @property
    def n_days(self) -> int:
        return self.months * 30

    @property
    def start_date(self) -> date:
        return self.end_date - timedelta(days=self.n_days - 1)


SMALL = dict(n_suppliers=12, n_components=36, n_warehouses=3, months=8)

# iso3: (name, lat, lon, region, main export port)
COUNTRIES = {
    "CHN": ("China", 31.23, 121.47, "Asia", "Shanghai"),
    "IND": ("India", 18.95, 72.95, "Asia", "Nhava Sheva"),
    "VNM": ("Vietnam", 10.78, 106.70, "Asia", "Ho Chi Minh"),
    "THA": ("Thailand", 13.08, 100.88, "Asia", "Laem Chabang"),
    "JPN": ("Japan", 35.44, 139.64, "Asia", "Yokohama"),
    "KOR": ("South Korea", 35.10, 129.04, "Asia", "Busan"),
    "TWN": ("Taiwan", 22.62, 120.30, "Asia", "Kaohsiung"),
    "DEU": ("Germany", 53.55, 9.99, "Europe", "Hamburg"),
    "TUR": ("Turkey", 40.97, 29.07, "Europe", "Ambarli"),
    "USA": ("United States", 33.74, -118.27, "North America", "Los Angeles"),
    "MEX": ("Mexico", 19.05, -104.32, "North America", "Manzanillo"),
    "BRA": ("Brazil", -23.96, -46.33, "South America", "Santos"),
}

# id, name, iso3, lat, lon, port, region
WAREHOUSES = [
    ("W01", "Pune DC", "IND", 18.52, 73.86, "Nhava Sheva", "Asia"),
    ("W02", "Hamburg DC", "DEU", 53.55, 9.99, "Hamburg", "Europe"),
    ("W03", "Los Angeles DC", "USA", 34.05, -118.24, "Los Angeles", "North America"),
    ("W04", "Chicago DC", "USA", 41.88, -87.63, "Savannah", "North America"),
    ("W05", "Singapore DC", "SGP", 1.35, 103.82, "Singapore", "Asia"),
    ("W06", "Rotterdam DC", "NLD", 51.92, 4.48, "Rotterdam", "Europe"),
    ("W07", "Sao Paulo DC", "BRA", -23.55, -46.63, "Santos", "South America"),
    ("W08", "Monterrey DC", "MEX", 25.69, -100.32, "Manzanillo", "North America"),
]

CARRIERS = [
    ("CR01", "BlueWave Shipping", "sea", 0.82),
    ("CR02", "OceanLink Lines", "sea", 0.78),
    ("CR03", "GlobalSea Freight", "sea", 0.85),
    ("CR04", "SkyCargo Express", "air", 0.93),
    ("CR05", "AeroFreight", "air", 0.90),
    ("CR06", "RoadRunner Logistics", "road", 0.88),
    ("CR07", "TransEuro Trucking", "road", 0.84),
    ("CR08", "RailConnect", "rail", 0.87),
]

CATEGORIES = ["Electronics", "Mechanical", "Plastics", "Metals", "Packaging", "Chemicals"]
PREFIXES = ["Apex", "Nova", "Orion", "Vertex", "Zenith", "Atlas", "Pioneer", "Summit",
            "Sterling", "Meridian", "Crest", "Harbor", "Ironwood", "Lumen", "Pacific"]

# archetype -> (lead-time noise sigma, lead-time median bias, P(partial delivery), financial score range)
ARCHETYPES = {
    "reliable": dict(sigma=0.06, bias=0.97, p_partial=0.03, fin=(80, 95)),
    "average": dict(sigma=0.15, bias=1.00, p_partial=0.08, fin=(60, 85)),
    "volatile": dict(sigma=0.30, bias=1.05, p_partial=0.18, fin=(45, 75)),
    "deteriorating": dict(sigma=0.18, bias=1.00, p_partial=0.10, fin=(40, 65)),
}
ARCH_NAMES = list(ARCHETYPES)
ARCH_PROBS = [0.35, 0.35, 0.20, 0.10]

# Columns loaded into each dwh table, in FK-safe order
LOAD_ORDER = [
    "dim_supplier", "supplier_dependencies", "fact_events", "dim_component", "dim_warehouse", "dim_carrier",
    "supplier_components", "fact_orders", "fact_shipments",
    "fact_inventory_daily", "fact_demand_daily", "ground_truth_disruptions",
]
LOAD_COLUMNS = {
    "dim_supplier": ["supplier_id", "supplier_name", "country_iso3", "region", "lat", "lon",
                     "tier", "category", "payment_terms_days", "financial_health_score",
                     "backup_supplier_id"],
    "supplier_dependencies": ["upstream_supplier_id", "downstream_supplier_id", "share"],
    "fact_events": ["event_id", "event_date", "available_date", "region", "event_type", "headline",
                    "severity_score", "nlp_category", "source"],
    "dim_component": ["component_id", "component_name", "category", "criticality", "unit_cost"],
    "dim_warehouse": ["warehouse_id", "warehouse_name", "country_iso3", "lat", "lon"],
    "dim_carrier": ["carrier_id", "carrier_name", "mode", "on_time_rate_baseline"],
    "supplier_components": ["supplier_id", "component_id", "is_primary", "share_pct",
                            "contract_lead_time_days"],
    "fact_orders": ["order_id", "po_date", "supplier_id", "component_id", "warehouse_id",
                    "qty_ordered", "qty_received", "unit_price", "promised_date", "status",
                    "source", "batch_id", "state_date"],
    "fact_shipments": ["shipment_id", "order_id", "carrier_id", "mode", "origin_port",
                       "destination_port", "route_chokepoints", "ship_date",
                       "promised_arrival", "actual_arrival", "delay_days", "status",
                       "source", "batch_id", "qty_shipped", "qty_received"],
    "fact_inventory_daily": ["date", "warehouse_id", "component_id", "on_hand", "on_order",
                             "safety_stock", "reorder_point", "avg_daily_usage"],
    "fact_demand_daily": ["date", "warehouse_id", "component_id", "demand_qty", "promo_flag"],
    "ground_truth_disruptions": ["disruption_id", "disruption_type", "entity_type", "entity_id",
                                 "start_date", "end_date", "severity", "is_false_alarm_style"],
}


# --------------------------------------------------------------------------- #
# Disruption events
# --------------------------------------------------------------------------- #
@dataclass
class Event:
    kind: str
    entity: str
    start: int  # day index (inclusive)
    end: int    # day index (inclusive)


def _fmt_array(items: list[str]) -> str:
    return "{" + ",".join(f'"{i}"' for i in items) + "}"


def route_chokepoints(o_iso: str, o_region: str, d_region: str, d_iso: str,
                      d_port: str, mode: str) -> list[str]:
    """Very small route model: which chokepoints a sea shipment passes."""
    if mode != "sea":
        return []
    if o_region == "Asia" and d_region == "Europe":
        return ["Malacca Strait", "Bab el-Mandeb Strait", "Suez Canal"]
    if o_region == "Europe" and d_region == "Asia":
        return ["Suez Canal", "Bab el-Mandeb Strait", "Malacca Strait"]
    if o_region == "Asia" and d_iso == "IND" and o_iso in {"CHN", "JPN", "KOR", "TWN", "VNM", "THA"}:
        return ["Malacca Strait"]
    if o_region == "Asia" and d_port == "Savannah":
        return ["Panama Canal"]
    return []


def build_events(rng: np.random.Generator, cfg: GenConfig, suppliers: pd.DataFrame,
                 sc: pd.DataFrame, comps: pd.DataFrame) -> list[tuple[Event, float, bool]]:
    """Return (event, severity, is_false_alarm) tuples, >= 12 events, ~25% false alarms."""
    n = cfg.n_days
    out: list[tuple[Event, float, bool]] = []

    def pick(pool: list, k: int = 1) -> list:
        k = min(k, len(pool))
        return list(rng.choice(pool, size=k, replace=False))

    good = suppliers[suppliers.archetype.isin(["reliable", "average"])].supplier_id.tolist()
    if len(good) < 3:
        good = suppliers.supplier_id.tolist()

    # 1. Gradual supplier degradation (first one is still ramping at the end = live demo)
    starts = [n - 100, int(n * 0.62), int(n * 0.35)]
    ends = [n + 30, starts[1] + 110, starts[2] + 110]
    deg = pick(good, 3)
    for sid, s, e in zip(deg, starts, ends):
        out.append((Event("supplier_degradation", str(sid), s, e), 0.8, False))
    used = set(map(str, deg))

    # 2. Weather events
    regions = sorted(suppliers.region.unique())
    for _ in range(2):
        low = int(n * 0.3)
        s = int(rng.integers(low, max(low + 1, n - 25)))
        out.append((Event("weather_event", str(rng.choice(regions)), s, s + 9), 0.6, False))

    # 3. Port strikes / congestion
    countries = sorted(suppliers.country_iso3.unique())
    for length in (14, 21):
        low = int(n * 0.3)
        s = int(rng.integers(low, max(low + 1, n - 30)))
        out.append((Event("port_strike", str(rng.choice(countries)), s, s + length - 1), 0.7, False))

    # 4. Demand surges
    for _ in range(2):
        low = int(n * 0.4)
        s = int(rng.integers(low, max(low + 1, n - 40)))
        out.append((Event("demand_surge", str(rng.choice(CATEGORIES)), s, s + 27), 0.5, False))

    # 5. Supplier financial distress
    weak = suppliers[suppliers.archetype.isin(["volatile", "deteriorating"])].supplier_id.tolist()
    weak = [w for w in weak if w not in used] or [s for s in suppliers.supplier_id if s not in used]
    fd = str(pick(weak)[0])
    used.add(fd)
    out.append((Event("financial_distress", fd, int(n * 0.7), n + 10), 0.75, False))

    # 6. Single-source failure (supplier that is the only source of an A component)
    sole = sc.groupby("component_id").filter(lambda g: len(g) == 1)
    a_comps = set(comps[comps.criticality == "A"].component_id)
    cand = sorted(set(sole[sole.component_id.isin(a_comps)].supplier_id) - used) or \
        sorted(set(sole.supplier_id) - used) or sorted(set(suppliers.supplier_id) - used)
    ss = str(pick(cand)[0])
    used.add(ss)
    s = int(n * 0.55)
    out.append((Event("single_source_failure", ss, s, s + 29), 0.9, False))

    # 7. False-alarm style: short transient delays that resolve by themselves
    rest = [x for x in suppliers.supplier_id if x not in used]
    for sid in pick(rest, 4):
        low = int(n * 0.25)
        s = int(rng.integers(low, max(low + 1, n - 20)))
        out.append((Event("transient_delay", str(sid), s, s + 6), 0.3, True))
    return out


def order_effects(events: list[Event], day: int, sup: dict, mode: str) -> tuple[float, float, float]:
    """(lead-time multiplier, extra days, fill-rate multiplier) in force on a PO day."""
    mult, add, fill = 1.0, 0.0, 1.0
    for e in events:
        if not (e.start <= day <= e.end):
            continue
        k = e.kind
        if k == "supplier_degradation" and e.entity == sup["id"]:
            ramp = min(1.0, (day - e.start) / 56.0)
            mult *= 1 + 0.9 * ramp
            if ramp >= 1.0:
                fill *= 0.9
        elif k == "financial_distress" and e.entity == sup["id"]:
            mult *= 1.3
            fill *= 0.75
        elif k == "single_source_failure" and e.entity == sup["id"]:
            add += 20
        elif k == "transient_delay" and e.entity == sup["id"]:
            mult *= 1.5
        elif k == "weather_event" and e.entity == sup["region"] and mode == "sea":
            add += 6
        elif k == "port_strike" and e.entity == sup["country"]:
            add += 10
    return mult, add, fill


# --------------------------------------------------------------------------- #
# Coupling to real external signals (weather, chokepoint traffic, supply-chain pressure)
# --------------------------------------------------------------------------- #
def load_external_context(cfg: GenConfig, suppliers: pd.DataFrame, dates: pd.DatetimeIndex) -> dict | None:
    """Daily arrays aligned to `dates`, built only from data that was available on each day.

    Returns None when the external tables are empty or the database is not reachable.
    """
    if not cfg.use_external:
        return None
    try:
        from supplypulse.db import get_engine
        from supplypulse.ingestion.common import haversine_km
        eng = get_engine()
        loc = pd.read_sql("SELECT location_id, lat, lon FROM dwh.dim_weather_location", eng)
        if loc.empty:
            return None
        pad = pd.date_range(dates[0] - pd.Timedelta(days=10), dates[-1], freq="D")
        wx = pd.read_sql("SELECT record_date, location_id, severe_weather_flag FROM dwh.fact_weather_daily "
                         "WHERE record_date >= %(a)s", eng, params={"a": pad[0].date()}, parse_dates=["record_date"])
        flag = wx.pivot_table(index="record_date", columns="location_id", values="severe_weather_flag",
                              aggfunc="max").reindex(pad).fillna(0).astype(float)
        # a flagged day D is known from D+1: on PO day t use days t-5 .. t-1
        stress = flag.rolling(5, min_periods=1).sum().shift(1).reindex(dates).fillna(0)
        pa = pd.read_sql(
            "SELECT d.name, a.available_date, a.pct_vs_baseline FROM dwh.fact_port_activity a "
            "JOIN dwh.dim_port_chokepoint d USING (port_or_chokepoint_id) "
            "WHERE d.kind = 'chokepoint' AND a.pct_vs_baseline IS NOT NULL", eng, parse_dates=["available_date"])
        choke = pa.pivot_table(index="available_date", columns="name", values="pct_vs_baseline", aggfunc="last")
        choke = choke.reindex(choke.index.union(dates)).sort_index().ffill(limit=30).reindex(dates).fillna(0.0)
        gs = pd.read_sql("SELECT available_date, value FROM dwh.fact_indicators WHERE indicator_code='GSCPI'",
                         eng, parse_dates=["available_date"]).set_index("available_date").value
        gs = gs.reindex(gs.index.union(dates)).sort_index().ffill().reindex(dates).fillna(0.0)
        sup_loc = {}
        for r in suppliers.itertuples():
            d = haversine_km(r.lat, r.lon, loc.lat.to_numpy(float), loc.lon.to_numpy(float))
            sup_loc[r.supplier_id] = loc.location_id.iloc[int(np.argmin(d))]
        log.info("generator coupled to real external signals (%d weather points, %d chokepoints)",
                 len(loc), choke.shape[1])
        return dict(stress=stress, choke=choke, gscpi=gs.to_numpy(float), sup_loc=sup_loc)
    except Exception as exc:       # database down / tables missing: fall back to an uncoupled simulation
        log.warning("external signals not used (%s)", str(exc).splitlines()[0][:120])
        return None


def external_effect(ext: dict | None, day: int, sid: str, mode: str, chokes: list[str]) -> tuple[float, float]:
    """(lead-time multiplier, extra days) caused by real-world conditions on the PO day."""
    if ext is None:
        return 1.0, 0.0
    mult = 1.0 + 0.03 * max(float(ext["gscpi"][day]), 0.0)
    add = 0.0
    if mode != "air":
        add += min(8.0, 2.0 * float(ext["stress"].iloc[day][ext["sup_loc"][sid]]))
    if mode == "sea" and chokes:
        worst = min(float(ext["choke"].iloc[day][c]) for c in chokes if c in ext["choke"].columns) \
            if any(c in ext["choke"].columns for c in chokes) else 0.0
        add += min(10.0, max(0.0, -worst) / 3.0)
    return mult, add


# --------------------------------------------------------------------------- #
# Master data
# --------------------------------------------------------------------------- #
def build_master_data(rng: np.random.Generator, cfg: GenConfig):
    iso_list = sorted(COUNTRIES)
    cat_cycle = [CATEGORIES[i % len(CATEGORIES)] for i in range(cfg.n_suppliers)]
    rng.shuffle(cat_cycle)

    sup_rows = []
    for i in range(cfg.n_suppliers):
        iso = str(rng.choice(iso_list))
        name, lat, lon, region, _port = COUNTRIES[iso]
        arch = str(rng.choice(ARCH_NAMES, p=ARCH_PROBS))
        lo, hi = ARCHETYPES[arch]["fin"]
        sup_rows.append(dict(
            supplier_id=f"S{i + 1:03d}",
            supplier_name=f"{PREFIXES[i % len(PREFIXES)]} {cat_cycle[i]} {iso}",
            country_iso3=iso, region=region,
            lat=round(lat + float(rng.normal(0, 0.4)), 4),
            lon=round(lon + float(rng.normal(0, 0.4)), 4),
            tier=int(rng.choice([1, 2], p=[0.8, 0.2])),
            category=cat_cycle[i],
            payment_terms_days=int(rng.choice([30, 45, 60, 90])),
            financial_health_score=round(float(rng.uniform(lo, hi)), 1),
            archetype=arch,
            base_lt=int(rng.integers(14, 46)),
        ))
    suppliers = pd.DataFrame(sup_rows)

    # backup supplier = another supplier of the same category
    backups = []
    for _, r in suppliers.iterrows():
        pool = suppliers[(suppliers.category == r.category) & (suppliers.supplier_id != r.supplier_id)]
        backups.append(str(rng.choice(pool.supplier_id)) if len(pool) else None)
    suppliers["backup_supplier_id"] = backups

    comp_rows = []
    for i in range(cfg.n_components):
        cat = CATEGORIES[i % len(CATEGORIES)]
        comp_rows.append(dict(
            component_id=f"C{i + 1:03d}",
            component_name=f"{cat} part {i + 1:03d}",
            category=cat,
            criticality=str(rng.choice(["A", "B", "C"], p=[0.2, 0.3, 0.5])),
            unit_cost=round(float(rng.lognormal(np.log(2000), 0.9)), 2),
        ))
    comps = pd.DataFrame(comp_rows)

    sc_rows = []
    for _, c in comps.iterrows():
        pool = suppliers[suppliers.category == c.category].supplier_id.tolist() or suppliers.supplier_id.tolist()
        k = 1 if rng.random() < 0.35 else int(rng.choice([2, 3], p=[0.75, 0.25]))
        k = max(1, min(k, len(pool)))
        chosen = [str(x) for x in rng.choice(pool, size=k, replace=False)]
        if k == 1:
            shares = [1.0]
        else:
            first = float(rng.uniform(0.6, 0.85))
            rest = (1 - first) / (k - 1)
            shares = [first] + [rest] * (k - 1)
        for j, (sid, sh) in enumerate(zip(chosen, shares)):
            base = int(suppliers.loc[suppliers.supplier_id == sid, "base_lt"].iloc[0])
            sc_rows.append(dict(
                supplier_id=sid, component_id=c.component_id, is_primary=(j == 0),
                share_pct=round(sh, 3),
                contract_lead_time_days=max(7, base + int(rng.integers(-3, 4))),
            ))
    sc = pd.DataFrame(sc_rows)

    wh = pd.DataFrame(
        [dict(warehouse_id=w[0], warehouse_name=w[1], country_iso3=w[2], lat=w[3], lon=w[4],
              port=w[5], region=w[6]) for w in WAREHOUSES[: cfg.n_warehouses]]
    )
    carriers = pd.DataFrame(CARRIERS, columns=["carrier_id", "carrier_name", "mode",
                                                "on_time_rate_baseline"])
    return suppliers, comps, sc, wh, carriers


# --------------------------------------------------------------------------- #
# Simulation
# --------------------------------------------------------------------------- #
def generate(cfg: GenConfig | None = None) -> dict[str, pd.DataFrame]:
    cfg = cfg or GenConfig()
    try:
        from supplypulse.data_gen.calibration import get_calibrated_archetypes
        ARCHETYPES.update(get_calibrated_archetypes())
    except Exception as exc:
        log.warning("Could not calibrate archetypes from real data: %s", exc)
    rng = np.random.default_rng(cfg.seed)
    n_days = cfg.n_days
    dates = pd.date_range(cfg.start_date, periods=n_days, freq="D")

    suppliers, comps, sc, wh, carriers = build_master_data(rng, cfg)
    event_tuples = build_events(rng, cfg, suppliers, sc, comps)
    events = [e for e, _, _ in event_tuples]
    ext = load_external_context(cfg, suppliers, dates)

    orders_df, ships_df, inventory, demand_daily = simulate_operations(
        rng, dates, suppliers, comps, sc, wh, carriers, events, ext)
    return _assemble(cfg, suppliers, comps, sc, wh, carriers, dates, event_tuples,
                     orders_df, ships_df, inventory, demand_daily)


def simulate_operations(rng, dates, suppliers, comps, sc, wh, carriers, events, ext, *, assignments=None):
    """Simulate purchasing, receipts and stock from a supplied sourcing plan."""
    n_days = len(dates)
    dow = dates.dayofweek.to_numpy()
    sup_info = {
        r.supplier_id: dict(id=r.supplier_id, region=r.region, country=r.country_iso3,
                            iso=r.country_iso3, arch=r.archetype)
        for r in suppliers.itertuples()
    }
    wh_info = {r.warehouse_id: r for r in wh.itertuples()}
    sc_by_comp = {cid: g.reset_index(drop=True) for cid, g in sc.groupby("component_id")}
    carriers_by_mode = {m: g.carrier_id.tolist() for m, g in carriers.groupby("mode")}
    pair_mode: dict[tuple[str, str], str] = {}

    def mode_for(sid: str, wid: str) -> str:
        key = (sid, wid)
        if key not in pair_mode:
            same = sup_info[sid]["region"] == wh_info[wid].region
            if same:
                pair_mode[key] = "road" if rng.random() < 0.7 else "rail"
            else:
                pair_mode[key] = "sea" if rng.random() < 0.85 else "air"
        return pair_mode[key]

    def promised_lt(contract_lt: int, sid: str, wid: str) -> int:
        factor = 0.5 if sup_info[sid]["region"] == wh_info[wid].region else 1.0
        return max(5, int(round(contract_lt * factor)))

    surge = [e for e in events if e.kind == "demand_surge"]
    last_day = n_days - 1

    orders: list[dict] = []
    ship_extra: list[dict] = []
    inv_parts: list[pd.DataFrame] = []
    dem_parts: list[pd.DataFrame] = []

    wh_ids = wh.warehouse_id.tolist()
    t = np.arange(n_days)

    for comp in comps.itertuples():
        if assignments is None:
            n_wh = int(rng.integers(1, min(3, len(wh_ids)) + 1))
            destinations = [str(x) for x in rng.choice(wh_ids, size=n_wh, replace=False)]
        else:
            destinations = assignments[comp.component_id]
        for wid in destinations:
            sc_c = sc_by_comp[comp.component_id]
            sc_c.iloc[0]
            # planners size stock for the longest contractual lead time among the sources
            L = max(promised_lt(int(r.contract_lead_time_days), r.supplier_id, wid)
                    for r in sc_c.itertuples())

            # ---- demand -------------------------------------------------- #
            d0 = float(np.clip(rng.lognormal(np.log(9), 0.7), 1.5, 120))
            week_f = np.where(dow < 5, 1.08, 0.78)
            year_f = 1 + 0.18 * np.sin(2 * np.pi * (t + rng.uniform(0, 365)) / 365)
            trend = 1 + rng.uniform(-0.15, 0.25) * t / n_days
            mean = d0 * week_f * year_f * trend
            promo = rng.random(n_days) < 0.03
            mean = np.where(promo, mean * 1.4, mean)
            for e in surge:
                if e.entity == comp.category:
                    mean[e.start: min(e.end, last_day) + 1] *= 1.45
            demand = rng.poisson(np.maximum(mean, 0.0)).astype(int)

            # Planning parameters follow recent usage (like a real ERP): the planner only knows
            # demand up to yesterday. Safety stock = max(5 days, 30% of lead time) of usage.
            usage_hist = pd.Series(demand).rolling(28, min_periods=1).mean().shift(1)
            usage_hist = usage_hist.fillna(d0).clip(lower=0.5).to_numpy()
            safety_days = max(5.0, 0.3 * L)
            safety_arr = np.ceil(usage_hist * safety_days).astype(int)
            rop_arr = np.ceil(usage_hist * L).astype(int) + safety_arr
            qty_arr = np.ceil(usage_hist * max(21.0, 0.8 * L)).astype(int)

            # ---- inventory simulation ------------------------------------ #
            on_hand = int(rop_arr[0] + qty_arr[0] // 2)
            on_order = 0
            arrivals: list[tuple[int, int, int]] = []  # (arrival_day, recv_qty, ordered_qty)
            oh_arr = np.zeros(n_days, dtype=int)
            oo_arr = np.zeros(n_days, dtype=int)

            for day in range(n_days):
                if arrivals:
                    still = []
                    for a in arrivals:
                        if a[0] <= day:
                            on_hand += a[1]
                            on_order -= a[2]
                        else:
                            still.append(a)
                    arrivals = still
                on_hand -= min(on_hand, int(demand[day]))

                if on_hand + on_order <= rop_arr[day]:
                    shares = sc_c.share_pct.to_numpy(dtype=float)
                    row = sc_c.iloc[int(rng.choice(len(sc_c), p=shares / shares.sum()))]
                    sid = row.supplier_id
                    sup = sup_info[sid]
                    mode = mode_for(sid, wid)
                    prom = promised_lt(int(row.contract_lead_time_days), sid, wid)
                    arch = ARCHETYPES[sup["arch"]]
                    mult, add, fill_ev = order_effects(events, day, sup, mode)
                    w = wh_info[wid]
                    chokes = route_chokepoints(sup["iso"], sup["region"], w.region, w.country_iso3,
                                               w.port, mode)
                    e_mult, e_add = external_effect(ext, day, sid, mode, chokes)
                    mult *= e_mult
                    add += e_add
                    if sup["arch"] == "deteriorating" and day > 0.4 * n_days:
                        mult *= 1 + 0.0015 * (day - 0.4 * n_days)
                    noise = float(rng.lognormal(np.log(arch["bias"]), arch["sigma"]))
                    actual = max(3, int(round(prom * noise * mult + add)))
                    qty = int(qty_arr[day])
                    if rng.random() < arch["p_partial"]:
                        fill = float(rng.uniform(0.7, 0.97)) * fill_ev
                    else:
                        fill = 1.0 * fill_ev
                    recv = int(round(qty * min(fill, 1.0)))
                    arr_day = day + actual
                    po_date = dates[day].date()
                    arrived = arr_day <= last_day
                    if arrived:
                        arrivals.append((arr_day, recv, qty))
                    on_order += qty
                    proc = int(rng.integers(1, 4))
                    carrier = str(rng.choice(carriers_by_mode[mode]))
                    price = round(float(comp.unit_cost) * (1 + float(rng.normal(0, 0.03))), 2)
                    promised_date = po_date + timedelta(days=prom)
                    actual_date = po_date + timedelta(days=actual)
                    orders.append(dict(
                        po_date=po_date, supplier_id=sid, component_id=comp.component_id,
                        warehouse_id=wid, qty_ordered=qty,
                        qty_received=recv if arrived else pd.NA,
                        unit_price=price, promised_date=promised_date,
                        # This generator retires the entire order on its single
                        # delivery, even when the accepted lot is short-filled.
                        status=("in_transit" if not arrived else ("closed" if recv < qty else "delivered")),
                        state_date=actual_date if arrived else po_date,
                        source=SOURCE, batch_id=BATCH_ID,
                    ))
                    ship_extra.append(dict(
                        carrier_id=carrier, mode=mode,
                        qty_shipped=qty, qty_received=recv if arrived else pd.NA,
                        origin_port=COUNTRIES[sup["iso"]][4], destination_port=w.port,
                        route_chokepoints=_fmt_array(chokes),
                        ship_date=po_date + timedelta(days=proc),
                        promised_arrival=promised_date,
                        actual_arrival=actual_date if arrived else None,
                        delay_days=float(actual - prom) if arrived else None,
                        status="in_transit" if not arrived else "delivered",
                        source=SOURCE, batch_id=BATCH_ID,
                    ))

                oh_arr[day] = on_hand
                oo_arr[day] = on_order

            usage = pd.Series(demand).rolling(28, min_periods=1).mean().round(2).to_numpy()
            inv_parts.append(pd.DataFrame(dict(
                date=dates.date, warehouse_id=wid, component_id=comp.component_id,
                on_hand=oh_arr, on_order=oo_arr, safety_stock=safety_arr, reorder_point=rop_arr,
                avg_daily_usage=np.maximum(usage, 0.01),
            )))
            dem_parts.append(pd.DataFrame(dict(
                date=dates.date, warehouse_id=wid, component_id=comp.component_id,
                demand_qty=demand.astype(float), promo_flag=promo,
            )))

    # ---- assemble order / shipment tables with stable IDs --------------- #
    orders_df = pd.DataFrame(orders)
    ships_df = pd.DataFrame(ship_extra)
    order_idx = orders_df.sort_values(["po_date", "component_id", "warehouse_id"]).index
    orders_df = orders_df.loc[order_idx].reset_index(drop=True)
    ships_df = ships_df.loc[order_idx].reset_index(drop=True)
    orders_df.insert(0, "order_id", [f"PO{i + 1:06d}" for i in range(len(orders_df))])
    ships_df.insert(0, "shipment_id", [f"SH{i + 1:06d}" for i in range(len(ships_df))])
    ships_df.insert(1, "order_id", orders_df.order_id)
    orders_df["qty_received"] = orders_df["qty_received"].astype("Int64")
    ships_df["qty_received"] = ships_df["qty_received"].astype("Int64")

    return orders_df, ships_df, pd.concat(inv_parts, ignore_index=True), pd.concat(dem_parts, ignore_index=True)


def _assemble(cfg, suppliers, comps, sc, wh, carriers, dates, event_tuples,
              orders_df, ships_df, inventory, demand_daily):
    last_day = len(dates) - 1
    gt_rows = []
    for i, (e, sev, false_alarm) in enumerate(event_tuples, start=1):
        etype = {"weather_event": "region", "port_strike": "country",
                 "demand_surge": "category"}.get(e.kind, "supplier")
        gt_rows.append(dict(
            disruption_id=f"D{i:03d}", disruption_type=e.kind, entity_type=etype,
            entity_id=e.entity,
            start_date=dates[min(e.start, last_day)].date(),
            end_date=dates[min(e.end, last_day)].date(),
            severity=sev, is_false_alarm_style=false_alarm,
        ))

    from supplypulse.data_gen.extras import build_dependencies
    from supplypulse.data_gen.extras import build_events as build_news
    gt_df = pd.DataFrame(gt_rows)
    deps = build_dependencies(suppliers, np.random.default_rng(cfg.seed + 1))
    events_df = build_news(gt_df, suppliers, np.random.default_rng(cfg.seed + 2),
                             cfg.start_date, cfg.end_date)

    suppliers_out = suppliers.copy()
    tables = {
        "supplier_dependencies": deps,
        "fact_events": events_df,
        "dim_supplier": suppliers_out,
        "dim_component": comps,
        "dim_warehouse": wh,
        "dim_carrier": carriers,
        "supplier_components": sc,
        "fact_orders": orders_df,
        "fact_shipments": ships_df,
        "fact_inventory_daily": inventory,
        "fact_demand_daily": demand_daily,
        "ground_truth_disruptions": pd.DataFrame(gt_rows),
    }
    for name, df in tables.items():
        log.info("%-26s %9d rows", name, len(df))
    return tables


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #
def write_csvs(tables: dict[str, pd.DataFrame], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for name in LOAD_ORDER:
        tables[name][LOAD_COLUMNS[name]].to_csv(out_dir / f"{name}.csv", index=False)
    log.info("CSV files written to %s", out_dir)


def load_to_postgres(tables: dict[str, pd.DataFrame]) -> None:
    """Truncate the dwh tables and bulk-load the generated data with COPY."""
    from supplypulse.db import get_connection
    from supplypulse.ingestion.common import copy_df

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("TRUNCATE " + ", ".join(f"dwh.{t}" for t in LOAD_ORDER) +
                        " RESTART IDENTITY CASCADE")
            for name in LOAD_ORDER:
                cols = LOAD_COLUMNS[name]
                copy_df(cur, tables[name], f"dwh.{name}", cols)
                log.info("loaded dwh.%s", name)
            # TRUNCATE also removes the schema's fallback for shipments without a named carrier.
            cur.execute("""INSERT INTO dwh.dim_carrier (carrier_id, carrier_name, mode, on_time_rate_baseline)
                VALUES ('CARRIER_GEN', 'Generic Default Carrier', 'sea', 0.85)
                ON CONFLICT (carrier_id) DO NOTHING""")
            cur.execute("SELECT count(*) FROM dwh.dim_weather_location")
            if cur.fetchone()[0] > 0:
                from supplypulse.ingestion.weather_loader import link_locations
                log.info("linked %d suppliers/warehouses to weather points", link_locations(cur))
        conn.commit()
    finally:
        conn.close()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ap = argparse.ArgumentParser(description="Generate synthetic ERP data")
    ap.add_argument("--small", action="store_true", help="small, fast dataset for testing")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--load", action="store_true", help="load into PostgreSQL (dwh schema)")
    ap.add_argument("--csv-dir", type=Path, help="also write CSV files to this folder")
    args = ap.parse_args()

    cfg = GenConfig(seed=args.seed, **(SMALL if args.small else {}))
    tables = generate(cfg)
    if args.csv_dir:
        write_csvs(tables, args.csv_dir)
    if args.load:
        load_to_postgres(tables)
        print("done: data loaded into PostgreSQL")


if __name__ == "__main__":
    main()

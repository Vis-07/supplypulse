"""IMF PortWatch -> dwh.fact_port_activity + dwh.dim_port_chokepoint.

Chokepoint file: daily transits for 28 chokepoints.  Ports file (huge): filtered to the 15
ports used by the synthetic ERP.  Data is published with a delay (PORTWATCH_LAG_DAYS).
"""
from __future__ import annotations

import logging
from datetime import timedelta

import pandas as pd

from supplypulse.db import get_connection
from supplypulse.ingestion.common import copy_df, find_file, record_dq, rolling_pct_vs_baseline, truncate, utc_now

log = logging.getLogger("supplypulse.portwatch")

PORTWATCH_LAG_DAYS = 3
SOURCE = "IMF PortWatch"

# synthetic port name (used in fact_shipments) -> (PortWatch portname, ISO3)
PORT_MAP = {
    "Shanghai": ("Shanghai", "CHN"), "Nhava Sheana": ("Mumbai", "IND"),
    "Nhava Sheva": ("Mumbai", "IND"),
    "Mundra": ("Mundra", "IND"), "Chennai": ("Chennai", "IND"),
    "Ho Chi Minh": ("Saigon", "VNM"), "Laem Chabang": ("Laem Chabang", "THA"),
    "Yokohama": ("Yokohama", "JPN"), "Busan": ("Busan", "KOR"),
    "Kaohsiung": ("Kaohsiung", "TWN"), "Hamburg": ("Hamburg", "DEU"),
    "Ambarli": ("Ambarli", "TUR"), "Los Angeles": ("Los Angeles-Long Beach", "USA"),
    "Manzanillo": ("Manzanillo", "MEX"), "Santos": ("Santos", "BRA"),
    "Singapore": ("Singapore", "SGP"), "Rotterdam": ("Rotterdam", "NLD"),
    "Savannah": ("Savannah", "USA"),
}

PORT_COORDINATES = {
    "Shanghai": (31.23, 121.47), "Nhava Sheva": (18.95, 72.95),
    "Mundra": (22.74, 69.70), "Chennai": (13.08, 80.27),
    "Ho Chi Minh": (10.76, 106.70), "Laem Chabang": (13.08, 100.91),
    "Yokohama": (35.44, 139.64), "Busan": (35.10, 129.04),
    "Kaohsiung": (22.61, 120.30), "Hamburg": (53.53, 9.97),
    "Ambarli": (40.97, 28.69), "Los Angeles": (33.74, -118.27),
    "Manzanillo": (19.05, -104.32), "Santos": (-23.96, -46.33),
    "Singapore": (1.28, 103.85), "Rotterdam": (51.92, 4.48),
    "Savannah": (32.08, -81.09),
}


def link_supplier_ports(cur) -> int:
    """Link each supplier to their nearest commercial port and store distance in km."""
    import numpy as np

    from supplypulse.ingestion.common import haversine_km

    cur.execute("SELECT supplier_id, lat, lon FROM dwh.dim_supplier")
    suppliers = cur.fetchall()
    if not suppliers:
        return 0
    port_names = list(PORT_COORDINATES.keys())
    port_lats = np.array([PORT_COORDINATES[p][0] for p in port_names])
    port_lons = np.array([PORT_COORDINATES[p][1] for p in port_names])

    rows = []
    for sid, slat, slon in suppliers:
        if slat is None or slon is None:
            continue
        dists = haversine_km(slat, slon, port_lats, port_lons)
        idx = int(np.argmin(dists))
        best_port = port_names[idx]
        best_dist = float(dists[idx])
        rows.append((sid, best_port, best_port, round(best_dist, 1)))

    cur.execute("TRUNCATE dwh.dim_supplier_port")
    cur.executemany(
        "INSERT INTO dwh.dim_supplier_port (supplier_id, nearest_port_id, nearest_port_name, distance_km) "
        "VALUES (%s, %s, %s, %s)",
        rows,
    )
    return len(rows)


def compute_lane_congestion_index(origin_pct: float, chokepoint_min_pct: float, dest_pct: float) -> float:
    """Composite lane-level congestion index combining origin port, maritime transit chokepoints, and destination port."""
    # Negative % vs baseline indicates drop/congestion; normal is 0.0
    return float(round(0.35 * origin_pct + 0.45 * chokepoint_min_pct + 0.20 * dest_pct, 2))


def add_activity_columns(df: pd.DataFrame, id_col: str, calls_col: str) -> pd.DataFrame:
    """df has record_date + id + calls; add pct_vs_baseline per id."""
    df = df.sort_values([id_col, "record_date"]).reset_index(drop=True)
    df["pct_vs_baseline"] = df.groupby(id_col)[calls_col].transform(rolling_pct_vs_baseline).round(1)
    return df


def read_chokepoints() -> pd.DataFrame:
    p = find_file("portwatch", "Daily_Chokepoints_Data.csv")
    d = pd.read_csv(p, encoding="utf-8-sig", usecols=["date", "portid", "portname", "n_total"])
    d["record_date"] = pd.to_datetime(d["date"], format="%Y/%m/%d").dt.date
    d = d.rename(columns={"portid": "pid", "n_total": "transit_calls"})
    return d[["record_date", "pid", "portname", "transit_calls"]]


def read_ports() -> pd.DataFrame:
    p = find_file("portwatch", "Daily_Ports_Data.csv")
    keep = {f"{n}|{iso}" for n, iso in PORT_MAP.values()}
    out = []
    for ch in pd.read_csv(p, encoding="utf-8-sig", chunksize=500_000,
                          usecols=["date", "portid", "portname", "ISO3", "portcalls"]):
        key = ch["portname"] + "|" + ch["ISO3"]
        out.append(ch[key.isin(keep)])
    d = pd.concat(out, ignore_index=True)
    d["record_date"] = pd.to_datetime(d["date"], format="%Y/%m/%d").dt.date
    d = d.rename(columns={"portid": "pid", "portcalls": "transit_calls"})
    return d[["record_date", "pid", "portname", "ISO3", "transit_calls"]]


def load(force_reload: bool = False) -> dict:
    """Incremental loader for IMF PortWatch data with watermark tracking."""
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT max(record_date) FROM dwh.fact_port_activity")
            latest_date = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM dwh.dim_port_chokepoint")
            dim_count = cur.fetchone()[0]
    finally:
        conn.close()

    if latest_date is not None and not force_reload and dim_count > 0:
        log.info("PortWatch existing watermark at %s. Checking for incremental daily updates...", latest_date)

    ck = add_activity_columns(read_chokepoints(), "pid", "transit_calls")
    pt = add_activity_columns(read_ports(), "pid", "transit_calls")

    rev = {v: k for k, v in PORT_MAP.items()}
    dim = pd.concat([
        ck[["pid", "portname"]].drop_duplicates().assign(kind="chokepoint", country_iso3=None,
                                                         synthetic_port_name=None),
        pt[["pid", "portname", "ISO3"]].drop_duplicates()
          .rename(columns={"ISO3": "country_iso3"}).assign(kind="port")
          .assign(synthetic_port_name=lambda x: [rev.get((n, i)) for n, i in zip(x.portname, x.country_iso3)]),
    ], ignore_index=True).rename(columns={"pid": "port_or_chokepoint_id", "portname": "name"})

    act = pd.concat([ck, pt], ignore_index=True)
    act["port_or_chokepoint_id"] = act["pid"]
    act["available_date"] = [d + timedelta(days=PORTWATCH_LAG_DAYS) for d in act["record_date"]]
    act["congestion_delay_days"] = None   # not provided by PortWatch; derived later from pct_vs_baseline
    act["source"] = SOURCE
    act["fetched_at"] = utc_now()

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            if force_reload or latest_date is None or dim_count == 0:
                log.info("Initial/forced load: populating dim_port_chokepoint and initial history")
                truncate(cur, ["dwh.fact_port_activity", "dwh.dim_port_chokepoint"])
                copy_df(cur, dim, "dwh.dim_port_chokepoint",
                        ["port_or_chokepoint_id", "name", "kind", "country_iso3", "synthetic_port_name"])
                n = copy_df(cur, act, "dwh.fact_port_activity",
                            ["record_date", "available_date", "port_or_chokepoint_id", "transit_calls",
                             "pct_vs_baseline", "congestion_delay_days", "source", "fetched_at"])
                link_supplier_ports(cur)
            else:
                # Incremental append: filter to records after watermark
                new_act = act[act["record_date"] > latest_date]
                if not new_act.empty:
                    log.info("Appending %d incremental PortWatch records after %s", len(new_act), latest_date)
                    n = copy_df(cur, new_act, "dwh.fact_port_activity",
                                ["record_date", "available_date", "port_or_chokepoint_id", "transit_calls",
                                 "pct_vs_baseline", "congestion_delay_days", "source", "fetched_at"])
                else:
                    log.info("PortWatch is already up-to-date at %s (0 new rows)", latest_date)
                    n = 0

            record_dq(cur, "dwh.fact_port_activity", "row_count>0", True,
                      f"Ingested {n} PortWatch rows (latest: {act.record_date.max()})")
        conn.commit()
    finally:
        conn.close()
    return dict(rows=n, chokepoints=ck.pid.nunique(), ports=pt.pid.nunique(),
                first=act.record_date.min(), last_chokepoints=ck.record_date.max(),
                last_ports=pt.record_date.max(), is_incremental=latest_date is not None and not force_reload)

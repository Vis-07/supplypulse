"""Open-Meteo hourly files -> dwh.fact_weather_daily (+ dim_weather_location, dim_location_link).

Files have two blocks separated by a blank line: location metadata, then hourly rows.
Daily values are available the next day (WEATHER_LAG_DAYS), which is what temporal joins use.
"""
from __future__ import annotations

import io
import logging
import uuid
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from supplypulse.db import get_connection
from supplypulse.ingestion.common import find_files, haversine_km, record_dq, utc_now

log = logging.getLogger("supplypulse.weather")

WEATHER_LAG_DAYS = 1
SEVERE_WIND_KMH = 40.0     # daily max 10 m wind (adverse weather for freight)
SEVERE_PRECIP_MM = 20.0    # daily rain + snow water equivalent
SOURCE = "Open-Meteo"

# (lat, lon) of each grid point in the downloaded files -> (id, label). Labels are approximate.
KNOWN_LOCATIONS = {
    (31.25, 121.5): ("WX01", "Shanghai"), (22.5, 114.25): ("WX02", "Shenzhen / Hong Kong"),
    (1.5, 103.75): ("WX03", "Singapore"), (19.0, 73.0): ("WX04", "Mumbai"),
    (25.0, 55.25): ("WX05", "Dubai / Jebel Ali"), (29.75, 32.75): ("WX06", "Suez"),
    (52.0, 4.25): ("WX07", "Rotterdam"), (40.5, -3.75): ("WX08", "Madrid"),
    (41.5, 2.25): ("WX09", "Barcelona"), (45.5, 9.25): ("WX10", "Milan"),
    (60.0, 10.75): ("WX11", "Oslo"), (55.75, 37.5): ("WX12", "Moscow"),
    (60.25, 25.0): ("WX13", "Helsinki"), (64.0, -22.0): ("WX14", "Reykjavik"),
    (-34.5, -58.5): ("WX15", "Buenos Aires"), (48.75, 2.25): ("WX16", "Paris"),
    (40.75, -74.0): ("WX17", "New York"), (34.0, -118.25): ("WX18", "Los Angeles"),
    (37.75, -122.25): ("WX19", "San Francisco"), (47.5, -122.25): ("WX20", "Seattle"),
    (30.0, -90.0): ("WX21", "New Orleans"), (25.75, -80.25): ("WX22", "Miami"),
    (19.5, -99.25): ("WX23", "Mexico City"), (52.5, 13.5): ("WX24", "Berlin"),
    (22.75, 69.75): ("WX25", "Mundra Port"), (13.0, 80.25): ("WX26", "Chennai Port"),
}

COL_TEMP = "temperature_2m (°C)"
COL_RAIN = "rain (mm)"
COL_SNOW = "snowfall (cm)"
COL_WIND = "wind_speed_10m (km/h)"


def read_open_meteo(path: Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return (locations, hourly) for one Open-Meteo CSV (single or multi location)."""
    head: list[str] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.strip() == "":
                break
            head.append(line)
    meta = pd.read_csv(io.StringIO("".join(head)))
    hourly = pd.read_csv(path, skiprows=len(head) + 1)
    if "location_id" not in meta.columns:       # single-location export
        meta.insert(0, "location_id", 0)
        hourly.insert(0, "location_id", 0)
    return meta[["location_id", "latitude", "longitude"]], hourly


def assign_ids(meta: pd.DataFrame) -> pd.DataFrame:
    ids, labels = [], []
    for r in meta.itertuples():
        key = (round(float(r.latitude), 2), round(float(r.longitude), 2))
        if key in KNOWN_LOCATIONS:
            i, lab = KNOWN_LOCATIONS[key]
        else:
            i, lab = f"WX_{key[0]:+.2f}_{key[1]:+.2f}", "unlabelled"
        ids.append(i)
        labels.append(lab)
    out = meta.copy()
    out["wx_id"], out["label"] = ids, labels
    return out


def to_daily(hourly: pd.DataFrame, id_map: dict) -> pd.DataFrame:
    h = hourly.copy()
    h["record_date"] = pd.to_datetime(h["time"]).dt.date
    h["wx_id"] = h["location_id"].map(id_map)
    h["precip"] = h[COL_RAIN].fillna(0) + h[COL_SNOW].fillna(0)   # 1 cm snow ~ 1 mm water
    g = h.groupby(["wx_id", "record_date"], as_index=False).agg(
        precip_mm=("precip", "sum"), wind_kmh=(COL_WIND, "max"), temp_c=(COL_TEMP, "mean"))
    g = g.rename(columns={"wx_id": "location_id"})
    g["precip_mm"] = g["precip_mm"].round(2)
    g["wind_kmh"] = g["wind_kmh"].round(1)
    g["temp_c"] = g["temp_c"].round(1)
    g["severe_weather_flag"] = (g["wind_kmh"] >= SEVERE_WIND_KMH) | (g["precip_mm"] >= SEVERE_PRECIP_MM)
    g["available_date"] = [d + timedelta(days=WEATHER_LAG_DAYS) for d in g["record_date"]]
    g["source"] = SOURCE
    g["fetched_at"] = utc_now()
    return g


def load(*, after: date | None = None, through: date | None = None) -> dict:
    frames, locs = [], []
    for path in find_files("weather", "*.csv"):
        meta, hourly = read_open_meteo(path)
        meta = assign_ids(meta)
        id_map = dict(zip(meta["location_id"], meta["wx_id"]))
        locs.append(meta[["wx_id", "label", "latitude", "longitude"]]
                    .rename(columns={"wx_id": "location_id", "latitude": "lat", "longitude": "lon"}))
        frames.append(to_daily(hourly, id_map))
        log.info("%s: %d locations, %d hourly rows", path.name, len(meta), len(hourly))
    daily = pd.concat(frames, ignore_index=True)
    if after:
        daily = daily.loc[daily.record_date > after]
    if through:
        daily = daily.loc[daily.record_date <= through]
    if daily.empty:
        return {"mode": "offline_csv", "rows": 0, "watermark": after,
                "error": "No weather observations in the requested date range."}
    locations = pd.concat(locs, ignore_index=True).drop_duplicates("location_id")

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.executemany("""
                INSERT INTO dwh.dim_weather_location(location_id,label,lat,lon) VALUES (%s,%s,%s,%s)
                ON CONFLICT (location_id) DO NOTHING""",
                locations[["location_id", "label", "lat", "lon"]].itertuples(index=False, name=None))
            # Populate staging layer for complete lineage
            batch_id = f"batch_wx_csv_{uuid.uuid4().hex}"
            stg = daily.copy()
            stg["batch_id"] = batch_id
            stg["source_file"] = "data/raw/weather"
            stg["loaded_at"] = utc_now()
            stg_rows = [
                (r.batch_id, r.source_file, r.loaded_at, r.record_date, r.available_date,
                 r.location_id, r.precip_mm, r.wind_kmh, r.temp_c, r.severe_weather_flag, r.source)
                for r in stg.itertuples()
            ]
            cur.executemany(
                """
                INSERT INTO staging.stg_weather_daily
                (batch_id, source_file, loaded_at, record_date, available_date, location_id, precip_mm, wind_kmh, temp_c, severe_weather_flag, source)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (batch_id, record_date, location_id) DO NOTHING
                """,
                stg_rows,
            )

            cur.execute("""
                INSERT INTO dwh.fact_weather_daily(record_date,available_date,location_id,precip_mm,wind_kmh,
                                                  temp_c,severe_weather_flag,source,fetched_at)
                SELECT record_date,available_date,location_id,precip_mm,wind_kmh,temp_c,severe_weather_flag,source,loaded_at
                FROM staging.stg_weather_daily WHERE batch_id=%s
                ON CONFLICT(record_date,location_id) DO NOTHING""", (batch_id,))
            n = cur.rowcount
            link_locations(cur)
            from supplypulse.ingestion.watermark import set_watermark
            set_watermark("open_meteo_weather", daily.record_date.max(), n, "ok", conn)
            record_dq(cur, "dwh.fact_weather_daily", "row_count>0", True,
                      f"{n} rows, {daily.record_date.min()} -> {daily.record_date.max()}")
        conn.commit()
    finally:
        conn.close()
    return dict(mode="offline_csv", rows=n, locations=len(locations), first=daily.record_date.min(),
                last=daily.record_date.max(), watermark=daily.record_date.max())


def link_locations(cur) -> int:
    """Link each supplier / warehouse to its nearest weather grid point (distance stored)."""
    cur.execute("SELECT location_id, lat, lon FROM dwh.dim_weather_location")
    wx = pd.DataFrame(cur.fetchall(), columns=["id", "lat", "lon"])
    rows = []
    for etype, sql in (("supplier", "SELECT supplier_id, lat, lon FROM dwh.dim_supplier"),
                       ("warehouse", "SELECT warehouse_id, lat, lon FROM dwh.dim_warehouse")):
        cur.execute(sql)
        for eid, lat, lon in cur.fetchall():
            d = haversine_km(lat, lon, wx["lat"].to_numpy(float), wx["lon"].to_numpy(float))
            j = int(np.argmin(d))
            rows.append((etype, eid, wx["id"].iloc[j], round(float(d[j]), 1)))
    cur.execute("TRUNCATE dwh.dim_location_link")
    cur.executemany("INSERT INTO dwh.dim_location_link VALUES (%s,%s,%s,%s)", rows)
    return len(rows)

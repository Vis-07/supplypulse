"""Live Open-Meteo incremental weather ingestion with retries and offline fallback.

Fetches daily weather observations (archive API) and short-term forecasts (forecast API)
for the 24 global supply-chain grid locations. Writes raw -> staging -> dwh with lineage
and watermark tracking.
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import date, datetime, timedelta

import pandas as pd
import requests

from supplypulse.config import get_settings
from supplypulse.db import get_connection
from supplypulse.ingestion import weather_loader
from supplypulse.ingestion.common import record_dq, utc_now
from supplypulse.ingestion.watermark import get_watermark, set_watermark

log = logging.getLogger("supplypulse.weather_api")


def fetch_open_meteo_live(
    lat: float,
    lon: float,
    start_date: date,
    end_date: date,
    max_retries: int = 3,
    timeout: int = 10,
) -> dict | None:
    """Fetch daily weather from Open-Meteo with exponential backoff retries."""
    s = get_settings()
    today = date.today()

    # Choose between archive API (for historical dates) or forecast API
    if start_date < today - timedelta(days=90):
        url = s.open_meteo_archive_url
        query_end = min(end_date, today - timedelta(days=5))
    elif end_date <= today - timedelta(days=5):
        url = s.open_meteo_archive_url
        query_end = end_date
    else:
        url = s.open_meteo_forecast_url
        query_end = end_date

    params = {
        "latitude": round(lat, 4),
        "longitude": round(lon, 4),
        "start_date": start_date.isoformat(),
        "end_date": query_end.isoformat(),
        "daily": ["temperature_2m_mean", "precipitation_sum", "wind_speed_10m_max"],
        "timezone": "UTC",
    }

    for attempt in range(1, max_retries + 1):
        try:
            resp = requests.get(url, params=params, timeout=timeout)
            if resp.status_code == 200:
                return resp.json()
            elif resp.status_code == 429:
                log.warning("Open-Meteo rate limit hit (attempt %d/%d). Backing off.", attempt, max_retries)
                time.sleep(2 ** attempt)
            elif resp.status_code == 400:
                log.warning("Open-Meteo parameter error: %s", resp.text[:120])
                return None
            else:
                log.warning("Open-Meteo returned status %d: %s", resp.status_code, resp.text[:120])
                time.sleep(1)
        except Exception as exc:
            log.warning("Open-Meteo fetch error (attempt %d/%d): %s", attempt, max_retries, exc)
            time.sleep(2 ** attempt)
    return None


def parse_daily_payload(payload: dict, wx_id: str) -> pd.DataFrame:
    """Parse Open-Meteo daily JSON payload into a typed DataFrame."""
    daily = payload.get("daily", {})
    times = daily.get("time", [])
    if not times:
        return pd.DataFrame()
    df = pd.DataFrame({
        "record_date": [datetime.strptime(t, "%Y-%m-%d").date() for t in times],
        "temp_c": daily.get("temperature_2m_mean", [None] * len(times)),
        "precip_mm": daily.get("precipitation_sum", [0.0] * len(times)),
        "wind_kmh": daily.get("wind_speed_10m_max", [0.0] * len(times)),
    })
    df["location_id"] = wx_id
    df["precip_mm"] = df["precip_mm"].fillna(0.0).round(2)
    df["wind_kmh"] = df["wind_kmh"].fillna(0.0).round(1)
    df["temp_c"] = df["temp_c"].round(1)
    df["severe_weather_flag"] = (
        (df["wind_kmh"] >= weather_loader.SEVERE_WIND_KMH) |
        (df["precip_mm"] >= weather_loader.SEVERE_PRECIP_MM)
    )
    df["available_date"] = [d + timedelta(days=weather_loader.WEATHER_LAG_DAYS) for d in df["record_date"]]
    df["source"] = "Open-Meteo Live API"
    df["fetched_at"] = utc_now()
    return df


def load_live_or_fallback(
    locations_df: pd.DataFrame | None = None,
    target_end_date: date | None = None,
) -> dict:
    """Incremental ingestion: fetches new weather via Open-Meteo API, or falls back to CSVs.

    Writes:
      1. raw.weather_ingestion (raw payload & lineage)
      2. staging.stg_weather_daily (typed staging rows)
      3. dwh.fact_weather_daily (upsert into warehouse)
    """
    batch_id = f"batch_wx_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    loaded_at = utc_now()
    target_end = target_end_date or date.today()

    conn = get_connection()
    try:
        # Check watermark
        watermark = get_watermark("open_meteo_weather", conn)
        if watermark and watermark >= target_end:
            return {"mode": "up_to_date", "rows": 0, "watermark": watermark}
        api_success = False
        parsed_frames = []

        # If locations not provided, read from dim_weather_location or KNOWN_LOCATIONS
        coords = []
        if locations_df is not None and not locations_df.empty:
            for r in locations_df.itertuples():
                coords.append((r.location_id, float(r.lat), float(r.lon)))
        else:
            for (lat, lon), (wid, _) in weather_loader.KNOWN_LOCATIONS.items():
                coords.append((wid, lat, lon))

        start_date = (watermark + timedelta(days=1)) if watermark else date(2025, 1, 1)

        # Attempt API ingestion if date range is valid
        if start_date <= target_end:
            log.info("Querying Open-Meteo API from %s to %s for %d locations", start_date, target_end, len(coords))
            raw_inserts = []
            for wid, lat, lon in coords:
                payload = fetch_open_meteo_live(lat, lon, start_date, target_end)
                if payload:
                    raw_inserts.append((batch_id, "api:open-meteo", wid, json.dumps(payload)))
                    df = parse_daily_payload(payload, wid)
                    if not df.empty:
                        parsed_frames.append(df)
            if parsed_frames:
                api_success = True
                with conn.cursor() as cur:
                    # Write to raw
                    cur.executemany(
                        """
                        INSERT INTO raw.weather_ingestion (batch_id, source_file, location_id, raw_payload)
                        VALUES (%s, %s, %s, %s::jsonb)
                        """,
                        raw_inserts,
                    )
                conn.commit()

        # Offline fallback if API yielded no rows
        if not api_success:
            log.info("Using offline weather CSV fallback files.")
            return weather_loader.load(after=watermark, through=target_end)

        all_daily = pd.concat(parsed_frames, ignore_index=True)
        all_daily["batch_id"] = batch_id
        all_daily["source_file"] = "api:open-meteo"
        all_daily["loaded_at"] = loaded_at

        # Write to staging and upsert to dwh
        with conn.cursor() as cur:
            # Ensure dim_weather_location and dim_location_link exist
            loc_rows = [
                (wid, lab, lat, lon)
                for (lat, lon), (wid, lab) in weather_loader.KNOWN_LOCATIONS.items()
            ]
            cur.executemany(
                """
                INSERT INTO dwh.dim_weather_location (location_id, label, lat, lon)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (location_id) DO UPDATE SET
                    label = EXCLUDED.label,
                    lat = EXCLUDED.lat,
                    lon = EXCLUDED.lon
                """,
                loc_rows,
            )
            weather_loader.link_locations(cur)

            # Staging
            stg_rows = [
                (
                    r.batch_id, r.source_file, r.loaded_at, r.record_date, r.available_date,
                    r.location_id, r.precip_mm, r.wind_kmh, r.temp_c, r.severe_weather_flag, r.source
                )
                for r in all_daily.itertuples()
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

            # Upsert into DWH
            dwh_rows = [
                (
                    r.record_date, r.available_date, r.location_id, r.precip_mm,
                    r.wind_kmh, r.temp_c, r.severe_weather_flag, r.source, r.fetched_at
                )
                for r in all_daily.itertuples()
            ]
            cur.executemany(
                """
                INSERT INTO dwh.fact_weather_daily
                (record_date, available_date, location_id, precip_mm, wind_kmh, temp_c, severe_weather_flag, source, fetched_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (record_date, location_id) DO UPDATE SET
                    precip_mm = EXCLUDED.precip_mm,
                    wind_kmh = EXCLUDED.wind_kmh,
                    temp_c = EXCLUDED.temp_c,
                    severe_weather_flag = EXCLUDED.severe_weather_flag,
                    available_date = EXCLUDED.available_date,
                    source = EXCLUDED.source,
                    fetched_at = EXCLUDED.fetched_at
                """,
                dwh_rows,
            )

            max_date = all_daily["record_date"].max()
            set_watermark("open_meteo_weather", max_date, len(all_daily), "ok", conn)
            record_dq(cur, "dwh.fact_weather_daily", "live_api_upsert", True,
                      f"Batch {batch_id}: {len(all_daily)} rows up to {max_date}")
        conn.commit()
        return {
            "mode": "live_api",
            "batch_id": batch_id,
            "rows": len(all_daily),
            "watermark": max_date,
        }
    finally:
        conn.close()


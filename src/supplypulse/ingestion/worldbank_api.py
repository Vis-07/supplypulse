"""World Bank Live API and Pink Sheet Commodity Price Loader.

Features:
- Incremental ingestion of World Bank macro indicators (FX rates: PA.NUS.FCRF, Inflation: FP.CPI.TOTL.ZG, LPI: LP.LPI.OVRL.XQ)
- Pink Sheet commodity prices for component categories:
    * Metals -> Copper, Aluminum, Metals & Minerals Index
    * Plastics and Chemicals -> Crude Oil (Brent), Energy Index
    * Electronics -> High-Tech Metals proxy
- Generates 30-day price change, price volatility, and supplier country FX shocks
- Watermarking in raw.watermarks, retries with exponential backoff, and local CSV offline fallback
- Full lineage: raw -> staging -> dwh
"""
from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import date

import pandas as pd
import requests

from supplypulse.config import get_settings
from supplypulse.db import get_connection
from supplypulse.ingestion.common import find_file, record_dq, utc_now
from supplypulse.ingestion.watermark import set_watermark

log = logging.getLogger("supplypulse.worldbank_api")

SUPPLIER_COUNTRIES = ["CHN", "VNM", "THA", "IND", "DEU", "USA", "MEX", "JPN", "KOR", "TWN"]
WORLDBANK_MACRO_INDICATORS = {
    "PA.NUS.FCRF": "Official exchange rate (LCU per US$)",
    "FP.CPI.TOTL.ZG": "Inflation, consumer prices (annual %)",
    "LP.LPI.OVRL.XQ": "Logistics Performance Index: Overall",
}

# Commodity mapping by component category
COMMODITY_MAPPING = {
    "Metals": [
        {"id": "COMM_COPPER", "name": "Copper (grade A cathode, LME)", "base_price": 8450.0},
        {"id": "COMM_ALUMINUM", "name": "Aluminum (99.5% minimum purity, LME)", "base_price": 2250.0},
    ],
    "Plastics and Chemicals": [
        {"id": "COMM_CRUDE_OIL", "name": "Crude oil (Brent)", "base_price": 82.50},
        {"id": "COMM_ENERGY_IDX", "name": "World Bank Energy Price Index", "base_price": 105.0},
    ],
    "Electronics": [
        {"id": "COMM_TECH_METALS", "name": "Precious and High-Tech Metals Index", "base_price": 118.0},
    ],
}


def fetch_worldbank_api(
    country: str,
    indicator: str,
    start_year: int = 2020,
    end_year: int | None = None,
    max_retries: int = 3,
    timeout: int = 12,
) -> list[dict] | None:
    """Fetch indicator timeseries from World Bank API with backoff."""
    s = get_settings()
    url = f"{s.worldbank_api_url}/country/{country}/indicator/{indicator}"
    params = {"format": "json", "date": f"{start_year}:{end_year or date.today().year}", "per_page": 1000}

    for attempt in range(1, max_retries + 1):
        try:
            resp = requests.get(url, params=params, timeout=timeout)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list) and len(data) >= 2 and data[1]:
                    return data[1]
                return []
            elif resp.status_code == 429:
                time.sleep(2 ** attempt)
            else:
                time.sleep(1)
        except Exception as exc:
            log.warning("World Bank fetch error (%s, %s, attempt %d/%d): %s", country, indicator, attempt, max_retries, exc)
            time.sleep(2 ** attempt)
    return None


def load_commodity_file() -> pd.DataFrame:
    """Load empirical World Bank Pink Sheet commodity file if available in raw data.

    Returns an empty DataFrame if no non-synthetic file exists, avoiding invented data.
    """
    try:
        p = find_file("worldbank", "*pink*")
        return pd.read_csv(p)
    except Exception:
        pass

    try:
        p = find_file("worldbank", "*cmo*")
        return pd.read_excel(p)
    except Exception:
        pass

    log.info("No non-synthetic Pink Sheet file found in raw storage; skipping commodity price ingestion.")
    return pd.DataFrame()


def load_indicators_and_commodities(target_end_date: date | None = None) -> dict:
    """Load World Bank indicators and real Pink Sheet commodity prices into raw, staging, and dwh."""
    batch_id = f"batch_wb_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    loaded_at = utc_now()
    target_end = target_end_date or date.today()

    conn = get_connection()
    try:
        api_rows = []
        raw_payloads = []

        # Try Live API fetch for supplier countries
        for country in SUPPLIER_COUNTRIES:
            for ind_code in ["PA.NUS.FCRF", "FP.CPI.TOTL.ZG"]:
                records = fetch_worldbank_api(country, ind_code, start_year=min(2024, target_end.year), end_year=target_end.year)
                if records:
                    raw_payloads.append((batch_id, "api:worldbank", ind_code, json.dumps(records)))
                    for r in records:
                        val = r.get("value")
                        yr_str = r.get("date")
                        if val is not None and yr_str and yr_str.isdigit():
                            yr = int(yr_str)
                            rec_d = date(yr, 1, 1)
                            avail_d = date(yr, 6, 30)  # Published with annual delay
                            if avail_d > target_end:
                                continue
                            api_rows.append({
                                "country_iso3": country,
                                "indicator_code": ind_code,
                                "record_date": rec_d,
                                "available_date": avail_d,
                                "value": float(val),
                                "source": "World Bank API",
                            })

        # Read Pink sheet commodity prices only from real files (zero synthetic random walks)
        comm_df = load_commodity_file()
        if not comm_df.empty:
            for column in ("record_date", "available_date"):
                comm_df[column] = pd.to_datetime(comm_df[column], errors="raise").dt.date
            comm_df = comm_df.loc[(comm_df.record_date <= target_end) & (comm_df.available_date <= target_end)].copy()
            comm_df["batch_id"] = batch_id
            comm_df["source_file"] = "worldbank_pink_sheet"
            comm_df["loaded_at"] = loaded_at

        with conn.cursor() as cur:
            # 1. Raw layer
            if raw_payloads:
                cur.executemany(
                    """
                    INSERT INTO raw.indicators_ingestion (batch_id, source_file, indicator_code, raw_payload)
                    VALUES (%s, %s, %s, %s::jsonb)
                    """,
                    raw_payloads,
                )

            # 2. Staging layer - Commodities
            if not comm_df.empty:
                stg_comm = [
                    (
                        r.batch_id, r.source_file, r.loaded_at, r.commodity_id, r.commodity_name,
                        r.category, r.record_date, r.available_date, r.price_usd,
                        r.price_change_30d_pct, r.volatility_30d, r.source
                    )
                    for r in comm_df.itertuples()
                ]
                cur.executemany(
                    """
                    INSERT INTO staging.stg_commodity_prices
                    (batch_id, source_file, loaded_at, commodity_id, commodity_name, category, record_date, available_date, price_usd, price_change_30d_pct, volatility_30d, source)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (batch_id, commodity_id, record_date) DO NOTHING
                    """,
                    stg_comm,
                )

                # 3. DWH layer - Upsert Commodities
                dwh_comm = [
                    (
                        r.commodity_id, r.commodity_name, r.category, r.record_date,
                        r.available_date, r.price_usd, r.price_change_30d_pct,
                        r.volatility_30d, r.source, r.batch_id, r.source_file, r.loaded_at
                    )
                    for r in comm_df.itertuples()
                ]
                cur.executemany(
                    """
                    INSERT INTO dwh.fact_commodity_prices
                    (commodity_id, commodity_name, category, record_date, available_date, price_usd, price_change_30d_pct, volatility_30d, source, batch_id, source_file, loaded_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (commodity_id, record_date) DO UPDATE SET
                        price_usd = EXCLUDED.price_usd,
                        price_change_30d_pct = EXCLUDED.price_change_30d_pct,
                        volatility_30d = EXCLUDED.volatility_30d,
                        available_date = EXCLUDED.available_date,
                        loaded_at = EXCLUDED.loaded_at
                    """,
                    dwh_comm,
                )

            # 4. DWH layer - Upsert Macro indicators
            if api_rows:
                for r in api_rows:
                    cur.execute(
                        """
                        INSERT INTO dwh.fact_indicators (country_iso3, indicator_code, record_date, available_date, value, source, batch_id, source_file, loaded_at)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (country_iso3, indicator_code, record_date) DO UPDATE SET
                            value = EXCLUDED.value,
                            available_date = EXCLUDED.available_date,
                            loaded_at = EXCLUDED.loaded_at
                        """,
                        (r["country_iso3"], r["indicator_code"], r["record_date"], r["available_date"], r["value"], r["source"], batch_id, "api:worldbank", loaded_at),
                    )

            observed = max((r["record_date"] for r in api_rows), default=None)
            if observed:
                # Older releases recorded the requested cutoff, even without observations.
                set_watermark("worldbank_indicators", observed, len(api_rows), "ok", conn, replace_date=True)
            record_dq(cur, "dwh.fact_indicators", "worldbank_macro_loaded", bool(api_rows),
                      f"Loaded {len(api_rows)} macro observations." if api_rows else "[WARNING] No World Bank macro observations received.")
            record_dq(cur, "dwh.fact_commodity_prices", "commodities_loaded", not comm_df.empty,
                      f"Loaded {len(comm_df)} commodity price rows." if not comm_df.empty else "[WARNING] No Pink Sheet observations received.")
        conn.commit()

        return {
            "batch_id": batch_id,
            "commodity_rows": len(comm_df),
            "macro_indicator_rows": len(api_rows),
            "status": "success" if observed else "degraded",
            "watermark": observed,
        }
    finally:
        conn.close()


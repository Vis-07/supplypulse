"""World Bank LPI and NY Fed GSCPI -> dwh.fact_indicators (with available_date)."""
from __future__ import annotations

import logging
from datetime import date, timedelta

import pandas as pd

from supplypulse.db import get_connection
from supplypulse.ingestion.common import copy_df, find_file, record_dq

log = logging.getLogger("supplypulse.indicators")

LPI_CODES = ["LP.LPI.OVRL.XQ", "LP.LPI.CUST.XQ", "LP.LPI.INFR.XQ", "LP.LPI.ITRN.XQ",
             "LP.LPI.LOGS.XQ", "LP.LPI.TIME.XQ", "LP.LPI.TRAC.XQ", "LP.LPI.OVRL.RK"]
GSCPI_LAG_DAYS = 7


def lpi_to_long(wide: pd.DataFrame) -> pd.DataFrame:
    """Wide LPI file (one column per survey year) -> long rows.

    record_date = 1 Jan of the survey year; available_date = 31 Dec of that year (conservative:
    the editions are published during the year, so no value is ever used before it was public).
    """
    year_cols = [c for c in wide.columns if str(c).strip().isdigit()]
    w = wide[wide["Indicator Code"].isin(LPI_CODES)]
    long = w.melt(id_vars=["Country Code", "Indicator Code"], value_vars=year_cols,
                  var_name="year", value_name="value").dropna(subset=["value"])
    long["year"] = long["year"].astype(int)
    long["record_date"] = [date(y, 1, 1) for y in long["year"]]
    long["available_date"] = [date(y, 12, 31) for y in long["year"]]
    long = long.rename(columns={"Country Code": "country_iso3", "Indicator Code": "indicator_code"})
    long = long[long["country_iso3"].str.len() == 3]
    long["source"] = "World Bank LPI"
    return long[["country_iso3", "indicator_code", "record_date", "available_date", "value", "source"]]


def parse_gscpi(sheet: pd.DataFrame) -> pd.DataFrame:
    """'GSCPI Monthly Data' sheet -> monthly rows. Dates look like '30-Sep-2026'."""
    d = pd.to_datetime(sheet.iloc[:, 0], format="%d-%b-%Y", errors="coerce")
    v = pd.to_numeric(sheet.iloc[:, 1], errors="coerce")
    ok = d.notna() & v.notna()
    out = pd.DataFrame({"record_date": d[ok].dt.date, "value": v[ok].astype(float)})
    out["available_date"] = [x + timedelta(days=GSCPI_LAG_DAYS) for x in out["record_date"]]
    out["country_iso3"] = "WLD"
    out["indicator_code"] = "GSCPI"
    out["source"] = "NY Fed GSCPI"
    return out[["country_iso3", "indicator_code", "record_date", "available_date", "value", "source"]]


def load() -> dict:
    from supplypulse.ingestion.worldbank_api import load_indicators_and_commodities

    lpi = lpi_to_long(pd.read_csv(find_file("worldbank", "LPICSV.csv")))
    xls = find_file("gscpi", "*.xls*")
    gs = parse_gscpi(pd.read_excel(xls, sheet_name="GSCPI Monthly Data", header=None))
    allrows = pd.concat([lpi, gs], ignore_index=True)

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            # Replacing these two snapshots must preserve live macro series through an upstream outage.
            cur.execute("DELETE FROM dwh.fact_indicators WHERE source IN ('World Bank LPI', 'NY Fed GSCPI') "
                        "OR indicator_code = ANY(%s)", (LPI_CODES + ["GSCPI"],))
            n = copy_df(cur, allrows, "dwh.fact_indicators",
                        ["country_iso3", "indicator_code", "record_date", "available_date", "value", "source"])
            record_dq(cur, "dwh.fact_indicators", "row_count>0", n > 0,
                      f"LPI {len(lpi)} rows, GSCPI {len(gs)} rows (to {gs.record_date.max()})")
        conn.commit()
    finally:
        conn.close()

    # Load World Bank Pink Sheet commodities and live macro indicators
    wb_res = load_indicators_and_commodities()

    return dict(rows=n + wb_res["macro_indicator_rows"] + wb_res["commodity_rows"], lpi=len(lpi),
                gscpi=len(gs), gscpi_last=gs.record_date.max(), lpi_countries=lpi.country_iso3.nunique(),
                commodities=wb_res["commodity_rows"], worldbank=wb_res, status=wb_res["status"])

"""Shared helpers for the external-data loaders."""
from __future__ import annotations

import io
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

log = logging.getLogger("supplypulse.ingestion")

REPO_ROOT = Path(__file__).resolve().parents[3]
RAW_DIR = Path(os.getenv("DATA_RAW_DIR", REPO_ROOT / "data" / "raw"))


def _resolve_base(subdir: str) -> Path:
    direct = RAW_DIR / subdir
    if direct.exists():
        return direct
    if RAW_DIR.exists():
        sub_clean = subdir.lower().replace(" ", "").replace("_", "")
        for p in RAW_DIR.iterdir():
            if p.is_dir() and sub_clean in p.name.lower().replace(" ", "").replace("_", ""):
                return p
    return direct


def find_file(subdir: str, pattern: str) -> Path:
    """Find a file below data/raw/<subdir>, whatever the archive's inner folder is called."""
    base = _resolve_base(subdir)
    hits = sorted(base.rglob(pattern)) if base.exists() else []
    if not hits and RAW_DIR.exists():
        hits = sorted(RAW_DIR.rglob(pattern))
    if not hits:
        raise FileNotFoundError(
            f"No file matching '{pattern}' under {base}. "
            f"Extract the downloaded archive into data/raw/{subdir}/ (see README)."
        )
    return hits[0]


def find_files(subdir: str, pattern: str) -> list[Path]:
    base = _resolve_base(subdir)
    hits = sorted(base.rglob(pattern)) if base.exists() else []
    if not hits and RAW_DIR.exists():
        hits = sorted(RAW_DIR.rglob(pattern))
    if not hits:
        raise FileNotFoundError(f"No files matching '{pattern}' under {base}.")
    return hits


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def haversine_km(lat1, lon1, lat2, lon2):
    """Great-circle distance in km (works on scalars or numpy arrays)."""
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0088 * np.arcsin(np.sqrt(a))


def truncate(cur, tables: list[str]) -> None:
    cur.execute("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY CASCADE")


def copy_df(cur, df: pd.DataFrame, table: str, columns: list[str]) -> int:
    buf = io.StringIO()
    df[columns].to_csv(buf, index=False, header=False)
    buf.seek(0)
    if hasattr(cur, "copy_expert"):
        cur.copy_expert(f"COPY {table} ({', '.join(columns)}) FROM STDIN WITH (FORMAT csv)", buf)
    elif hasattr(cur, "copy"):
        with cur.copy(f"COPY {table} ({', '.join(columns)}) FROM STDIN WITH (FORMAT csv)") as copy:
            copy.write(buf.read())
    return len(df)


def record_dq(cur, table: str, check: str, passed: bool, details: str) -> None:
    cur.execute(
        "INSERT INTO serving.dq_results (table_name, check_name, passed, details) "
        "VALUES (%s, %s, %s, %s)", (table, check, bool(passed), details))


def rolling_pct_vs_baseline(s: pd.Series, short: int = 7, baseline: int = 90) -> pd.Series:
    """% deviation of the trailing `short`-day mean from the mean of the `baseline` days before it."""
    r = s.rolling(short, min_periods=short).mean()
    base = r.shift(short).rolling(baseline, min_periods=30).mean()
    out = (r / base - 1.0) * 100.0
    return out.replace([np.inf, -np.inf], np.nan)

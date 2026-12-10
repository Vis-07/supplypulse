"""Rebuild the jury case's offline Suez Canal observation from the registered CSV export."""
import argparse
import csv
import hashlib
import json
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data/raw/IMF_PortWatch/Daily_Chokepoints_Data.csv"
OUT = ROOT / "data/sample/industry_case_portwatch.json"
MANIFEST = ROOT / "docs/public_input_manifest.json"
OBSERVED = date(2026, 10, 25)


def extract(path):
    registered_files = json.loads(MANIFEST.read_text(encoding="utf-8"))["files"]
    record, = (f for f in registered_files if f["path"] == RAW.relative_to(ROOT / "data/raw").as_posix())
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    digest = checksum.hexdigest()
    if digest != record["sha256"]:
        raise ValueError("The supplied file differs from the registered October 2026 PortWatch export.")
    daily = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if row["portid"] != "chokepoint1":
                continue
            day = date.fromisoformat(row["date"].replace("/", "-"))
            if OBSERVED - timedelta(days=96) <= day <= OBSERVED:
                if day in daily or row["portname"] != "Suez Canal":
                    raise ValueError("Ambiguous Suez Canal record in the registered export.")
                daily[day] = int(row["n_total"])
    recent = sum(daily[OBSERVED - timedelta(days=i)] for i in range(7))
    baseline = sum(daily[OBSERVED - timedelta(days=i)] for i in range(7, 97))
    return {
        "source": "IMF PortWatch", "dataset": "Daily Chokepoints Data",
        "source_url": "https://services9.arcgis.com/weJ1QsnbMYJlCHdG/arcgis/rest/services/Daily_Chokepoints_Data/FeatureServer/0",
        "source_file": RAW.relative_to(ROOT).as_posix(), "source_sha256": digest,
        "source_export_modified_utc": record["local_modified_utc"], "original_publication_at": None,
        "available_date": record["local_modified_utc"][:10],
        "availability_basis": "Replay cutoff is the end of the day of the archived file's local modification time (UTC). Original publication time is unknown.",
        "port_or_chokepoint_id": "chokepoint1", "name": "Suez Canal", "record_date": OBSERVED.isoformat(),
        "transit_calls": daily[OBSERVED], "field": "n_total", "unit": "vessel transits per day",
        "trailing_7d_total": recent, "preceding_90d_total": baseline,
        "pct_vs_baseline": round(100 * ((recent / 7) / (baseline / 90) - 1), 1),
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", type=Path, default=RAW)
    cli.add_argument("--output", type=Path, default=OUT)
    args = cli.parse_args()
    args.output.write_text(json.dumps(extract(args.input), indent=2) + "\n", encoding="utf-8")

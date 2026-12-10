"""Extract the latest complete map observations from the registered PortWatch archives."""
import hashlib
import json
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DAY = date(2026, 10, 31)
FILES = {
    "Daily_Ports_Data.csv": ("portcalls", {f"port{i}" for i in (1188, 1201, 1114, 664, 446, 776, 777, 235, 1065, 541)}),
    "Daily_Chokepoints_Data.csv": ("n_total", {f"chokepoint{i}" for i in (1, 2, 4, 5, 6, 7)}),
}


def extract():
    manifest = json.loads((ROOT / "docs/public_input_manifest.json").read_text())["files"]
    observations = []
    for filename, (field, ids) in FILES.items():
        entry, = (row for row in manifest if row["path"] == "IMF_PortWatch/" + filename)
        path = ROOT / "data/raw" / entry["path"]
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != entry["sha256"]:
                raise ValueError(f"Unexpected checksum for {filename}")
        available = date.fromisoformat(entry["local_modified_utc"][:10])
        if available > DAY:
            raise ValueError(f"{filename} postdates the snapshot")
        chunks = pd.read_csv(path, usecols=["date", "portid", "portname", field], chunksize=150000)
        records = pd.concat([chunk[chunk.portid.isin(ids)] for chunk in chunks])
        records["date"] = pd.to_datetime(records.date).dt.date
        for site in sorted(ids):
            history = records[(records.portid == site) & (records.date <= DAY)].set_index("date").sort_index()
            latest = history.index[-1]
            counts = history.reindex([latest - timedelta(days=i) for i in range(97)])[field]
            if counts.isna().any():
                raise ValueError(f"Incomplete baseline for {site}")
            baseline = counts.iloc[7:].mean()
            observations.append(dict(port_or_chokepoint_id=site, name=history.iloc[-1].portname,
                kind="port" if field == "portcalls" else "chokepoint", source="IMF PortWatch",
                record_date=str(latest), available_date=str(available), transit_calls=int(counts.iloc[0]),
                pct_vs_baseline=round(100*(counts.iloc[:7].mean()/baseline-1), 1) if baseline else None,
                field=field, source_file=entry["path"], source_sha256=entry["sha256"]))
    return observations


if __name__ == "__main__":
    (ROOT / "data/sample/map_portwatch.json").write_text(json.dumps(extract(), indent=2) + "\n", encoding="utf-8")

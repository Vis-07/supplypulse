"""Record provenance for an approved local input; never infer licensing or 'live' status."""
import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path


def describe(path, source, acquired_at, license_note, data_kind):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return {"file": path.name, "sha256": digest.hexdigest(), "bytes": path.stat().st_size,
            "source": source, "acquired_at": acquired_at, "license_or_permission": license_note,
            "data_kind": data_kind, "delivery_mode": "file_snapshot",
            "recorded_at": datetime.now(timezone.utc).isoformat()}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("file", type=Path)
    parser.add_argument("--source", required=True)
    parser.add_argument("--acquired-at", required=True, help="ISO-8601 acquisition timestamp")
    parser.add_argument("--license-note", required=True, help="Actual permission or license reference; do not assume")
    parser.add_argument("--data-kind", choices=["synthetic", "public", "company"], required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    datetime.fromisoformat(args.acquired_at.replace("Z", "+00:00"))
    args.output.write_text(json.dumps(describe(args.file, args.source, args.acquired_at,
                                             args.license_note, args.data_kind), indent=2), encoding="utf-8")

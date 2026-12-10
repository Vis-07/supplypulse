"""Locate or verify the public files used by the project against the release manifest."""
import argparse
import hashlib
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "docs" / "public_input_manifest.json"


def verify_files(raw_dir, manifest, source=None):
    results = []
    for entry in manifest["files"]:
        if source and entry["source"] != source:
            continue
        path = raw_dir / entry["path"]
        if not path.is_file():
            status = "missing"
        elif path.stat().st_size != entry["bytes"]:
            status = "size mismatch"
        else:
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            status = "verified" if digest.hexdigest() == entry["sha256"] else "checksum mismatch"
        results.append((entry["path"], status))
    return results


def main():
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", type=Path, default=Path(os.getenv("DATA_RAW_DIR", ROOT / "data/raw")))
    parser.add_argument("--source", choices=manifest["sources"], help="Check only the selected publisher's files")
    parser.add_argument("--verify", action="store_true", help="Check each file's byte length and SHA-256")
    args = parser.parse_args()
    if args.verify:
        results = verify_files(args.raw_dir, manifest, args.source)
        for name, status in results:
            print(f"[{status}] {name}")
        matches = sum(status == "verified" for _, status in results)
        print(f"{matches} of {len(results)} pinned files verified")
        return int(matches != len(results))
    for key, dataset in manifest["sources"].items():
        if args.source and key != args.source:
            continue
        files = [args.raw_dir / f["path"] for f in manifest["files"] if f["source"] == key]
        print(f"{dataset['publisher']}: {sum(f.is_file() for f in files)} of {len(files)} files present")
        print(f"  {dataset['source']}")
    print("Use --verify to compare the files against the pinned release.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

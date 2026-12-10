"""The release check detects a different source version even when the file size matches."""
import hashlib
import runpy
from pathlib import Path


def test_missing_changed_and_pinned_public_files(tmp_path):
    verify = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/download_raw_data.py"))["verify_files"]
    entry = dict(source="olist", path="orders.csv", bytes=2, sha256=hashlib.sha256(b"ok").hexdigest())
    manifest = {"files": [entry, {**entry, "path": "other.csv", "source": "dataco"}]}
    path = tmp_path / "orders.csv"
    for content, status in [(None, "missing"), (b"x", "size mismatch"), (b"no", "checksum mismatch"), (b"ok", "verified")]:
        if content is not None:
            path.write_bytes(content)
        assert verify(tmp_path, manifest, "olist") == [("orders.csv", status)]

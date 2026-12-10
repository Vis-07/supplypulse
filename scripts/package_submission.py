"""Utility script to package SupplyPulse into a clean submission zip archive.

Excludes:
- data/raw/ (1.1 GB raw external datasets)
- Cache directories (.pytest_cache, .ruff_cache, __pycache__, *.egg-info)
- Temporary and log files (postgres.log, scratch/, .env)
"""
import hashlib
import os
import tempfile
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = REPO_ROOT / "dist"
OUTPUT_ZIP = OUTPUT_DIR / "supplypulse_submission.zip"

EXCLUDE_DIRS = {
    "data/raw",
    "data/erp",
    ".pytest_cache",
    ".ruff_cache",
    "scratch",
    "__pycache__",
    "dist",
    ".venv",
    ".test-deps",
    ".audit-deps",
    ".git",
}
EXCLUDE_EXTS = {".pyc", ".pyo", ".pyd"}
EXCLUDE_FILES = {
    "postgres.log",
    ".env",
    ".DS_Store",
    ".coverage",
}


def should_exclude(rel_path: str) -> bool:
    normalized = rel_path.replace("\\", "/")
    for ex_dir in EXCLUDE_DIRS:
        if normalized == ex_dir or normalized.startswith(ex_dir + "/"):
            return True
    if any(part == "__pycache__" for part in normalized.split("/")):
        return True
    if any(part.endswith(".egg-info") for part in normalized.split("/")):
        return True
    filename = os.path.basename(normalized)
    if filename.startswith(".env") and filename not in (".env.example", ".env.template"):
        return True
    if filename in EXCLUDE_FILES:
        return True
    if any(filename.endswith(ext) for ext in EXCLUDE_EXTS):
        return True
    return False


def package():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    print(f"Creating clean submission archive: {OUTPUT_ZIP} ...")
    count = 0
    total_bytes = 0

    with tempfile.NamedTemporaryFile(dir=OUTPUT_DIR, suffix=".tmp", delete=False) as temp_file:
        pending = Path(temp_file.name)
    try:
        count, total_bytes = write_archive(pending)
        with zipfile.ZipFile(pending) as zf:
            if bad := zf.testzip():
                raise ValueError(f"Invalid ZIP entry {bad}")
        digest = hashlib.sha256(pending.read_bytes()).hexdigest()
        pending.replace(OUTPUT_ZIP)
        OUTPUT_ZIP.with_suffix(".sha256").write_text(f"{digest}  {OUTPUT_ZIP.name}\n", encoding="ascii")
    finally:
        pending.unlink(missing_ok=True)
    zip_size_mb = OUTPUT_ZIP.stat().st_size / (1024 * 1024)
    print(f"Archived {count} files ({total_bytes / (1024*1024):.2f} MB uncompressed).")
    print(f"Submission zip size: {zip_size_mb:.2f} MB")
    print(f"Destination: {OUTPUT_ZIP}")


def write_archive(destination):
    count = total_bytes = 0
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _dirs, files in os.walk(REPO_ROOT):
            _dirs[:] = [d for d in _dirs if not should_exclude(os.path.relpath(os.path.join(root, d), REPO_ROOT))]
            for file in files:
                abs_path = os.path.join(root, file)
                rel_path = os.path.relpath(abs_path, REPO_ROOT)
                if should_exclude(rel_path):
                    continue

                # Store inside top-level supplypulse/ folder in zip
                arcname = os.path.join("supplypulse", rel_path).replace("\\", "/")
                zf.write(abs_path, arcname)
                count += 1
                total_bytes += os.path.getsize(abs_path)

    return count, total_bytes


if __name__ == "__main__":
    package()

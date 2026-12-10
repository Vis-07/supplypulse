"""Record a completed full pytest run with its code, test database and model provenance."""
import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime
from importlib.metadata import version
from pathlib import Path

from supplypulse.config import get_settings
from supplypulse.db import get_connection

ROOT = Path(__file__).resolve().parents[1]
PATTERNS = ["src/**/*.py", "src/supplypulse/dashboard/assets/*", "src/**/*.css", "src/**/*.js", "tests/**/*.py", "sql/**/*.sql",
            "scripts/*.py", "migrations/**/*.py", "dags/**/*.py", "pyproject.toml", "ruff.toml", "alembic.ini",
            "docker-compose*.yml", "docker/Dockerfile.app"]


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_digest():
    files = sorted({p for glob in PATTERNS for p in ROOT.glob(glob)}, key=lambda p: p.relative_to(ROOT).as_posix())
    digest = hashlib.sha256()
    for file in files:
        record = f"{file.relative_to(ROOT).as_posix()}\0{sha256(file)}\n"
        digest.update(record.encode())
    return {"sha256": digest.hexdigest(), "files": len(files), "path_patterns": PATTERNS,
            "method": "SHA-256 over sorted UTF-8 records: POSIX relative path, NUL, lowercase file SHA-256, LF."}


def model_records():
    candidates = []
    for manifest in sorted((ROOT / "data/model_registry/candidates").glob("*/manifest.json")):
        metadata_path = manifest.with_name("training_metadata.json")
        if metadata_path.exists():
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            candidates.append({"model_version": json.loads(manifest.read_text(encoding="utf-8"))["version"],
                               "training_id": metadata.get("training_id"), "data_kind": metadata.get("data_kind"),
                               "training_code_sha256": metadata.get("code_sha256"), "created_at": metadata.get("created_at")})
    summary = ROOT / "docs/validation_summary.json"
    historical = json.loads(summary.read_text(encoding="utf-8"))
    return {"report_date": historical["generated_at"], "summary_path": "docs/validation_summary.json",
            "summary_sha256": sha256(summary), "model_version": historical.get("model_version"),
            "dataset_fingerprint": historical.get("dataset_fingerprint"), "git_commit": historical.get("git_commit"),
            "scope": "Historical synthetic ERP holdouts, public Olist/DataCo benchmarks and PortWatch event studies.",
            "provenance_note": "The historical summary did not record exact training inputs or a bundle version.",
            "separately_dated_candidates": candidates}


def database_record():
    settings = get_settings()
    with get_connection() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT current_database(), current_setting('server_version')")
        name, postgres = cursor.fetchone()
        cursor.execute("""SELECT run_id, scored_at, model_versions, input_fingerprints, code_sha256
                          FROM serving.scoring_runs ORDER BY scored_at DESC, run_id LIMIT 1""")
        record = cursor.fetchone()
    provenance = None
    if record:
        provenance = {"run_id": record[0], "scored_at": record[1].isoformat(), "model_versions": record[2],
                      "scored_frame_fingerprints": record[3], "scoring_code_sha256": record[4],
                      "scope": "Most recent recorded synthetic operational scoring run in this verification database."}
    return {"database": name, "host": settings.postgres_host, "port": settings.postgres_port,
            "postgresql_version": postgres, "scoring_provenance": provenance}


def record(junit, log):
    if os.getenv("SUPPLYPULSE_REQUIRE_DB_TESTS", "").lower() != "true":
        raise ValueError("Use the same required-database environment as the pytest run.")
    suites = ET.parse(junit).findall(".//testsuite")
    if len(suites) != 1:
        raise ValueError("Expected one pytest suite.")
    suite = suites[0]
    counts = {k: int(suite.attrib[k]) for k in ("tests", "failures", "errors", "skipped")}
    if counts["tests"] <= 0 or len(suite.findall("testcase")) != counts["tests"]:
        raise ValueError("JUnit case count is incomplete.")
    completed = re.search(r"(\d+) passed(?:, (\d+) warnings?)? in [\d.]+s", log)
    passed = counts["tests"] - counts["failures"] - counts["errors"] - counts["skipped"]
    if not completed or int(completed[1]) != passed:
        raise ValueError("The pytest log and JUnit result must agree.")
    subprocess.run([sys.executable, "-m", "ruff", "check", "src", "tests"], cwd=ROOT, check=True)
    subprocess.run([sys.executable, "-m", "compileall", "-q", "src", "tests", "scripts", "migrations", "dags"],
                   cwd=ROOT, check=True)
    suite.attrib.pop("hostname", None)
    out = ROOT / "docs/software_verification.junit.xml"
    wrapper = ET.Element("testsuites")
    wrapper.append(suite)
    ET.ElementTree(wrapper).write(out, encoding="utf-8", xml_declaration=True)
    started = datetime.fromisoformat(suite.attrib["timestamp"]).astimezone()
    result = {"run_date": started.date().isoformat(), "started_at": started.isoformat(),
              "duration_seconds": float(suite.attrib["time"]), "collected": counts["tests"], "passed": passed,
              "failed": counts["failures"], "errors": counts["errors"], "skipped": counts["skipped"],
              "warnings": int(completed[2] or 0), "db_tests_required": True,
              "scope": "Full repository pytest suite against the populated local synthetic database.",
              "environment": {"os": platform.platform(), "python": platform.python_version(), "pytest": version("pytest"),
                              "ruff": version("ruff"), **database_record()},
              "source_digest": source_digest(), "junit": {"path": "docs/" + out.name, "sha256": sha256(out)},
              "quality_checks": {"ruff_check_src_tests": "passed", "compile_src_tests_scripts_migrations_dags": "passed"},
              "historical_model_evaluation": model_records()}
    destination = ROOT / "docs/software_verification.json"
    destination.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"{passed} passed. Source SHA-256 {result['source_digest']['sha256']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--junit", type=Path, required=True)
    parser.add_argument("--log", type=Path, required=True)
    args = parser.parse_args()
    raw = args.log.read_bytes()
    encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    record(args.junit, raw.decode(encoding, errors="replace"))

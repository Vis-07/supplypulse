"""Verified model bundle import, explicit promotion and atomic rollback.

Joblib artifacts are executable: only import bundles from a trusted, approved
source. Checksums detect corruption, not a malicious publisher.
"""
import argparse
import hashlib
import json
import math
import os
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

REQUIRED = {"stockpoint_xgb.json", "stockpoint_calibrator.joblib", "stockpoint_features.json",
            "supplier_features.json", "shipment_features.json", "anomaly_iforest.joblib",
            "monitoring_baseline.json", "training_metadata.json", "evaluation.json"}


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def model_root():
    return Path(os.getenv("MODEL_REGISTRY_DIR", "data/model_registry")).resolve()


def active_directory(fallback):
    pointer = model_root() / "champion.json"
    if not pointer.exists():
        if os.getenv("ENVIRONMENT") == "production" and not os.getenv("MODEL_OUTPUT_DIR"):
            raise RuntimeError("No approved champion bundle; import and promote before scoring")
        return Path(fallback)
    version = json.loads(pointer.read_text())["version"]
    if not version.isalnum():
        raise ValueError("Invalid bundle identity")
    return model_root() / "releases" / version


def seal(directory):
    directory = Path(directory)
    files = {p.name: digest(p) for p in sorted(directory.iterdir()) if p.is_file() and p.name != "manifest.json"}
    if not REQUIRED <= files.keys():
        raise ValueError("Incomplete bundle: " + ", ".join(sorted(REQUIRED - files.keys())))
    for task in ("supplier", "shipment"):
        if not ({task + "_lr.joblib", task + "_champion.json"} <= files.keys()
                or {task + "_xgb.json", task + "_calibrator.joblib"} <= files.keys()):
            raise ValueError("Missing model/calibration for " + task)
    version = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
    manifest = {"version": version, "files": files}
    (directory / "manifest.json").write_text(json.dumps(manifest, indent=2))
    verify(directory)
    return manifest


def verify(directory):
    directory = Path(directory)
    manifest = json.loads((directory / "manifest.json").read_text())
    files = manifest["files"]
    if not REQUIRED <= files.keys():
        raise ValueError("Required artifacts missing")
    if hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest() != manifest["version"]:
        raise ValueError("Manifest identity mismatch")
    for name, expected in files.items():
        if Path(name).name != name or (directory / name).is_symlink() or digest(directory / name) != expected:
            raise ValueError("Artifact integrity failed: " + name)
    from supplypulse.models.provenance import stockpoint_version
    baseline = json.loads((directory / "monitoring_baseline.json").read_text())
    if baseline.get("model_version") != stockpoint_version(directory) or not baseline.get("features"):
        raise ValueError("Baseline does not match stockpoint model")
    return manifest


def import_bundle(source):
    source = Path(source)
    manifest = verify(source)
    root = model_root() / "releases"
    root.mkdir(parents=True, exist_ok=True)
    destination = root / manifest["version"]
    if destination.exists():
        verify(destination)
        return manifest["version"]
    temporary = root / ("import-" + uuid.uuid4().hex)
    temporary.mkdir()
    for name in [*manifest["files"], "manifest.json"]:
        shutil.copy2(source / name, temporary / name)
    verify(temporary)
    temporary.rename(destination)
    return manifest["version"]


def approve(version, approval, policy_path):
    if not approval.strip() or not version.isalnum():
        raise ValueError("Approval reference and valid version are required")
    directory = model_root() / "releases" / version
    verify(directory)
    metadata = json.loads((directory / "training_metadata.json").read_text())
    if (os.getenv("ENVIRONMENT") == "production" and metadata.get("data_kind") != "company"
            and os.getenv("ALLOW_SYNTHETIC_STAGING", "false").lower() != "true"):
        raise ValueError("Production promotion requires company data; synthetic staging must be explicitly enabled")
    metrics = json.loads((directory / "evaluation.json").read_text())
    policy = json.loads(Path(policy_path).read_text())
    if not policy.get("acceptance_reference") or not policy.get("metrics"):
        raise ValueError("Sponsor-approved acceptance policy required")
    for name, bounds in policy["metrics"].items():
        if not bounds or not set(bounds) <= {"min", "max"}:
            raise ValueError("A numeric min/max acceptance bound is required: " + name)
        if any(not isinstance(bound, (int, float)) or not math.isfinite(bound) for bound in bounds.values()):
            raise ValueError("Acceptance bounds must be finite numbers")
        value = metrics.get(name)
        if not isinstance(value, (float, int)) or not math.isfinite(value):
            raise ValueError("Missing/nonfinite evaluation: " + name)
        if ("min" in bounds and value < bounds["min"]) or ("max" in bounds and value > bounds["max"]):
            raise ValueError("Candidate fails promotion gate: " + name)
    root = model_root()
    pointer = root / "champion.json"
    lock = root / "promotion.lock"
    handle = lock.open("x")
    try:
        old = json.loads(pointer.read_text()).get("version") if pointer.exists() else None
        record = {"version": version, "previous": old, "approval": approval,
                  "acceptance_reference": policy["acceptance_reference"],
                  "promoted_at": datetime.now(timezone.utc).isoformat()}
        history = root / "promotions"
        history.mkdir(exist_ok=True)
        (history / (uuid.uuid4().hex + ".json")).write_text(json.dumps(record, indent=2))
        temporary = root / (uuid.uuid4().hex + ".tmp")
        temporary.write_text(json.dumps(record))
        os.replace(temporary, pointer)
    finally:
        handle.close()
        lock.unlink()
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["seal", "verify", "import", "promote", "rollback"])
    parser.add_argument("target", help="Bundle directory or version; rollback uses the version explicitly")
    parser.add_argument("--approval", default="")
    parser.add_argument("--policy")
    args = parser.parse_args()
    if args.command in ("promote", "rollback"):
        if not args.policy:
            parser.error("--policy is required")
        result = approve(args.target, args.approval, args.policy)
    else:
        result = {"seal": seal, "verify": verify, "import": import_bundle}[args.command](args.target)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

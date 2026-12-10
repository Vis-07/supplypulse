"""Content-addressed identities for the artifacts actually loaded by the scorer."""
import hashlib
import json

from supplypulse.models.common import MODEL_DIR


def stockpoint_version(directory=None):
    directory = directory or MODEL_DIR
    digest = hashlib.sha256()
    for name in ("stockpoint_xgb.json", "stockpoint_calibrator.joblib", "stockpoint_features.json"):
        digest.update((directory / name).read_bytes())
    return "stockpoint-" + digest.hexdigest()[:20]


def identity(task, model_type, directory):
    files = [task + "_features.json"]
    files += ([task + "_lr.joblib"] if model_type == "lr" else
              [task + "_xgb.json", task + "_calibrator.joblib"])
    # Supplier outputs include the anomaly model and rule configuration as well.
    if task == "supplier":
        files.append("anomaly_iforest.joblib")
        if (directory / "learned_supplier_weights.json").exists():
            files.append("learned_supplier_weights.json")
    hashes = {name: hashlib.sha256((directory / name).read_bytes()).hexdigest() for name in files}
    digest = hashlib.sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest()
    metadata_path = directory / "training_metadata.json"
    metadata = json.loads(metadata_path.read_text()) if metadata_path.exists() else {}
    return {"model_version": task + "-" + model_type + "-" + digest[:20],
            "model_identity": task + "_" + model_type, "artifact_sha256": hashes,
            "feature_schema_version": hashes[task + "_features.json"],
            "calibration_version": hashes.get(task + "_calibrator.joblib", hashes.get(task + "_lr.joblib")),
            "training_id": metadata.get("training_id", "legacy-unrecorded"),
            "bundle_directory": directory.name}

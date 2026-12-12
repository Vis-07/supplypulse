"""Train into a new candidate directory without replacing the live champion."""
import hashlib
import importlib.metadata
import json
import os
import subprocess
import sys
import uuid
from datetime import datetime, timezone

from supplypulse.models.bundles import model_root, seal


def _runtime_version(name: str) -> str:
    """Keep one XGBoost metadata key for the Windows and Linux distributions."""
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        if name != "xgboost":
            raise
        return importlib.metadata.version("xgboost-cpu")


def train_candidate():
    training_id = uuid.uuid4().hex
    output = model_root() / "candidates" / training_id
    output.mkdir(parents=True)
    env = {**os.environ, "MODEL_OUTPUT_DIR": str(output), "MODEL_TRAINING_ID": training_id}
    subprocess.run([sys.executable, "-m", "supplypulse.models.train",
                    "stockpoint", "supplier", "anomaly", "shipment"], env=env, check=True)
    metadata = {"runtime_versions": {name: _runtime_version(name) for name in ("numpy", "pandas", "scikit-learn", "xgboost", "joblib")},
                "training_id": training_id, "created_at": datetime.now(timezone.utc).isoformat(),
                "data_kind": os.getenv("TRAINING_DATA_KIND", "unclassified"),
                "source_reference": os.getenv("TRAINING_SOURCE_REFERENCE", "unrecorded"),
                "code_sha256": hashlib.sha256(__import__("pathlib").Path(__file__).with_name("train.py").read_bytes()).hexdigest()}
    (output / "training_metadata.json").write_text(json.dumps(metadata, indent=2))
    metrics = {}

    def flatten(prefix, value):
        if isinstance(value, dict):
            for key, item in value.items():
                flatten(prefix + "." + key, item)
        elif isinstance(value, (float, int)) and not isinstance(value, bool):
            metrics[prefix] = value

    for path in output.glob("*_validation.json"):
        flatten(path.stem.removesuffix("_validation"), json.loads(path.read_text()))
    (output / "evaluation.json").write_text(json.dumps(metrics, indent=2))
    manifest = seal(output)
    return {"candidate": str(output), "version": manifest["version"], "promoted": False}


if __name__ == "__main__":
    print(json.dumps(train_candidate(), indent=2))

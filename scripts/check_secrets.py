"""Offline secret scan; fail on findings not reviewed in the hashed fixture baseline."""
import json
import subprocess
import sys
from pathlib import Path

TARGETS = ["src", "tests", "scripts", "migrations", "dags", ".github", "docker",
           "docker-compose.production.yml", "pyproject.toml"]


def findings(data):
    return {(name.replace("\\", "/"), row["type"], row["hashed_secret"])
            for name, rows in data["results"].items() for row in rows}


baseline = json.loads(Path(".secrets.baseline").read_text(encoding="utf-8"))
result = subprocess.run([sys.executable, "-m", "detect_secrets", "scan", "--no-verify", "--all-files",
                         "--exclude-files", r"__pycache__|\.pyc$", *TARGETS],
                        capture_output=True, text=True, check=True)
new = findings(json.loads(result.stdout)) - findings(baseline)
for name, kind, _ in sorted(new):
    print(f"Unreviewed potential secret: {name} ({kind})")
if new:
    raise SystemExit("Review findings; never automatically accept a new baseline")
print("Offline source scan passed; only reviewed CI/test fixture findings remain.")

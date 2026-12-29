"""Verify the temporary Pillow source pin that pip-audit cannot resolve as a PyPI release."""

import argparse
import hashlib
import json
import tarfile
import tempfile
from importlib import metadata
from pathlib import Path
from urllib.request import urlopen

import tomllib

# Public identifiers for the signed upstream commit, its archive and the patched C file.
REVISION = "f1d7ae17507a9131ee5f7599dd045a6ef4d40e08"  # pragma: allowlist secret
ARCHIVE = "df52016021bf423b62e56a09d5feb303d3ff429c320df4b2dbe7dff6bff25e05"  # pragma: allowlist secret
MATH_SOURCE = "f0a2b2b6be3127f25d3e03abcbfc6d0fe91832d81a6ca02a19d71e7c19e00d2a"  # pragma: allowlist secret
URL = f"https://codeload.github.com/python-pillow/Pillow/tar.gz/{REVISION}"
PIN = f"pillow @ {URL}#sha256={ARCHIVE}"


def verify_install():
    from PIL import Image, _imagingmath

    dist = metadata.distribution("pillow")
    origin = json.loads(dist.read_text("direct_url.json") or "{}")
    digest = origin.get("archive_info", {}).get("hashes", {}).get("sha256")
    if dist.version != "13.1.0.dev0" or origin.get("url") != URL or digest != ARCHIVE:
        raise SystemExit("Installed Pillow is not the reviewed build")
    if not Image.core or not _imagingmath:
        raise SystemExit("Missing compiled Pillow modules")
    print("Installed Pillow source and compiled modules verified")


def audit():
    lock = Path("requirements-linux-py311.lock").read_text().splitlines()
    project = tomllib.loads(Path("pyproject.toml").read_text())["project"]["dependencies"]
    for entries in (lock, project):
        if [x for x in entries if x.lower().startswith("pillow")] != [PIN]:
            raise SystemExit("Unexpected Pillow requirement")

    with tempfile.TemporaryFile() as archive:
        with urlopen(URL, timeout=90) as response:
            while chunk := response.read(1024 * 1024):
                archive.write(chunk)
        archive.seek(0)
        if hashlib.file_digest(archive, "sha256").hexdigest() != ARCHIVE:
            raise SystemExit("Unverified Pillow archive")
        archive.seek(0)
        with tarfile.open(fileobj=archive, mode="r:gz") as package:
            source = package.extractfile(f"Pillow-{REVISION}/src/_imagingmath.c")
            if not source or hashlib.sha256(source.read()).hexdigest() != MATH_SOURCE:
                raise SystemExit("Missing upstream fix from python-pillow/Pillow#10641")

    # Check the last stable baseline as well as the exact upstream revision.
    with urlopen("https://pypi.org/pypi/pillow/13.0.0/json", timeout=30) as response:
        findings = json.load(response)["vulnerabilities"]
    with urlopen("https://api.osv.dev/v1/query", data=json.dumps({"commit": REVISION}).encode(),
                 timeout=30) as response:
        commit_findings = json.load(response).get("vulns", [])
    active = [v["id"] for v in findings if not v.get("withdrawn")]
    evidence = dict(revision=REVISION, archive_sha256=ARCHIVE, source_sha256=MATH_SOURCE,
                    stable_baseline="13.0.0", baseline_findings=active,
                    upstream_fix="https://github.com/python-pillow/Pillow/pull/10641",
                    commit_findings=[v["id"] for v in commit_findings])
    Path("pillow-source-audit.json").write_text(json.dumps(evidence, indent=2)+"\n")
    if commit_findings or set(active) - {"GHSA-rr9w-vmjp-9cg9"}:
        raise SystemExit("Additional Pillow advisory requires review")
    print("Verified upstream fix for CVE-2026-137940 and checked the pinned revision against OSV")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installed", action="store_true")
    if parser.parse_args().installed:
        verify_install()
    else:
        audit()

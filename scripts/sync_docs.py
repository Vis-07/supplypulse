"""CLI wrapper to sync README.md and docs/DEMO_SCRIPT.md from docs/validation_summary.json."""
from __future__ import annotations

from supplypulse.doc_sync import sync_all_docs

if __name__ == "__main__":
    changed = sync_all_docs()
    print(f"Synchronized {len(changed)} doc file(s): {changed}")


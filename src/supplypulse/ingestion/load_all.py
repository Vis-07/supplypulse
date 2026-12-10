"""Load all external datasets.

    python -m supplypulse.ingestion.load_all                 # everything
    python -m supplypulse.ingestion.load_all weather indicators
"""
from __future__ import annotations

import argparse
import logging
import time

from supplypulse.ingestion import indicators_loader, logistics_loader, portwatch_loader, weather_api

STEPS = {
    "weather": weather_api.load_live_or_fallback,       # Open-Meteo live incremental API with offline CSV fallback
    "portwatch": portwatch_loader.load,
    "indicators": indicators_loader.load,
    "dataco": logistics_loader.load_dataco,
    "olist": logistics_loader.load_olist,
}


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("only", nargs="*", help=f"any of: {', '.join(STEPS)} (default: all)")
    names = ap.parse_args().only or list(STEPS)
    bad = [n for n in names if n not in STEPS]
    if bad:
        raise SystemExit(f"unknown dataset(s): {bad}. Choose from {list(STEPS)}")
    for name in names:
        t0 = time.time()
        print(f"--> {name} ...", flush=True)
        res = STEPS[name]()
        print(f"    done in {time.time() - t0:.0f}s: {res}")


if __name__ == "__main__":
    main()

"""Reproduce the fixed Olist seller holdout from two public CSV files."""
import argparse
import hashlib
import json
from pathlib import Path

import pandas as pd

from supplypulse.ingestion.common import find_file
from supplypulse.models.seller_holdout import ITEM_FIELDS, ORDER_FIELDS, evaluate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    orders = find_file("olist", "olist_orders_dataset.csv")
    items = find_file("olist", "olist_order_items_dataset.csv")
    report = evaluate(pd.read_csv(orders, usecols=ORDER_FIELDS), pd.read_csv(items, usecols=ITEM_FIELDS))
    report["source_sha256"] = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (orders, items)}
    encoded = json.dumps(report, indent=2, allow_nan=False) + "\n"
    if args.output:
        args.output.write_text(encoded, encoding="utf-8")
    else:
        print(encoded, end="")


if __name__ == "__main__":
    main()

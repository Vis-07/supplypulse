"""Run a chronological pilot or evaluate already-frozen PO warnings."""
import argparse
import json
from datetime import date

from supplypulse.risk.order_warning import run_shadow
from supplypulse.risk.order_warning_evaluation import evaluate_database, replay_days


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["record", "evaluate"])
    parser.add_argument("--warehouse", required=True)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--end", type=date.fromisoformat, required=True)
    parser.add_argument("--buyer", help="Named buyer responsible for this pilot warehouse")
    parser.add_argument("--receipts-complete-through", type=date.fromisoformat,
                        help="Last reconciled day of a complete, dated shipment-receipt ledger")
    args = parser.parse_args()
    if args.start > args.end:
        parser.error("start must precede or equal end")
    if args.command == "record":
        for day in replay_days(args.start, args.end):
            print(json.dumps(run_shadow(day, args.warehouse, args.buyer)))
    else:
        if args.receipts_complete_through is None:
            parser.error("evaluate requires --receipts-complete-through")
        print(json.dumps(evaluate_database(args.warehouse, args.start, args.end, args.receipts_complete_through), indent=2))


if __name__ == "__main__":
    main()

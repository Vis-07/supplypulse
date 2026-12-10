from datetime import date, timedelta

import pytest

from supplypulse.api.planner_work import commitment_schedule
from supplypulse.api.warehouse_files import CsvFile, parse_file
from supplypulse.ingestion.erp_loader import ERPLoader
from supplypulse.risk.interventions import Receipt, StockPlan


def test_promise_moves_outstanding_units_once_across_split_shipments():
    today = date(2026, 10, 31)
    due = today + timedelta(days=2)
    later = today + timedelta(days=7)
    plan = StockPlan(today, 16, 10, (
        Receipt("PO", "lot1", 30, later), Receipt("PO", "lot2", 60, later),
        Receipt("other", None, None, None),
    ))
    receipts = commitment_schedule(plan, [{"order_id":"PO","remaining":40,"due_date":due}])
    assert sum(r.quantity for r in receipts if r.eta == due) == 40
    assert sum(r.quantity for r in receipts if r.eta == later) == 50
    assert receipts[-1] == plan.receipts[-1]


@pytest.mark.parametrize("arrival,quantity", [
    ("2026-11-02",""), ("","60"), ("2026-02-30","60"), ("2026-11-02","1.5"),
    ("2026-10-30","60"), ("2026-11-02","-1"),
])
def test_csv_receipt_validation_identifies_the_bad_line(arrival, quantity):
    csv = "shipment_id,order_id,ship_date,actual_arrival,qty_received\nS,PO,2026-11-01," + arrival + "," + quantity
    with pytest.raises(ValueError, match="Line 2"):
        parse_file(CsvFile(name="receipts.csv",content=csv),"shipments",ERPLoader())

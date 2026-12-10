# Purchase-order warning pilot

The shadow rule flagged 17 of 20 orders that subsequently missed a projected quantity requirement at synthetic warehouse W01. It issued 26 cases in 47 days. A single simulated buyer would have received 3.87 new cases per week, with six days of median advance notice across the 17 detected orders. The pilot recorded zero outgoing notifications. [Machine-readable results](order_warning_holdout.json)

| Measure | Result |
| --- | --- |
| Dates scored | 1 September to 17 October 2027, simulated |
| Orders with a quantity requirement in the next 14 days | 52 |
| Daily order observations, including predictions of timely delivery | 377 |
| Useful / issued warnings | 17 / 26 (65.4%) |
| Missed / all orders with a confirmed shortfall | 3 / 20 |
| Orders with unknown outcomes | 0 |
| Received units reconciled through 31 October | 24,876 in 67 receipts, including 8 partial receipts |

## What the warning means

For each component and warehouse, the rule uses that day's on-hand stock and average daily usage to estimate the next 14 days of demand. It allocates uncovered demand once across open lots in scheduled arrival order. A past-due or undated lot needs a new ETA. Missing quantity prevents a numerical prediction for that lot. A buyer sees the PO line, warehouse, first date when the required quantity exceeds the scheduled receipts, number of units at risk, and a proposed action date one day earlier. The percentage displayed is the share of required units without timely supply at that milestone.

Issuance freezes the dated need schedule, known receipt lots and batch identifiers, inventory snapshot, rule version and responsible buyer. Material exposure equals unmet units at the predicted deadline multiplied by the component's INR standard cost read when the case was issued. An unavailable price leaves the estimate blank. The demo uses a fixed standard cost for each component. Later daily predictions keep separate observations. A continuing case keeps its ID and planner decisions. Select **Order · shadow** in the inbox to inspect these cases.

On simulated 8 September, the rule flagged **PO000627** for component C020 at W01. Twenty units lacked a timely arrival for the 15 September requirement. The proposed action date was 14 September. At the recorded unit cost of ₹12,157.36, the case showed ₹243,147.20 of material exposure.

## How the numbers were measured

The later period uses a fixed ETA-and-cover rule and a seeded synthetic history. The historical inventory and open purchase orders determine which order quantities were needed each day. The receipt ledger determines whether those quantities arrived. A useful warning must precede the first confirmed shortfall for that PO and correctly identify an unmet quantity at the deadline it actually predicted. One PO counts once in detection, even when successive daily projections foresee multiple shortfalls. A new warning episode counts once toward workload. Rows with missing receipt quantities or incomplete follow-up can yield an unknown outcome. A period with zero confirmed misses has no recall estimate. The metrics cover orders that had an identifiable quantity requirement at W01.

The synthetic source ledger contains receipt quantities through 31 October, allowing a full 14 days of follow-up after the last prediction. The rehearsal compares each imported receipt with its generated source record, including quantity and arrival date. It repeats all 47 scoring dates, checks all order case and prediction rows for changes, and checks the notification queue. No learned order-warning model was introduced. These measurements establish a baseline for a later challenger using the same dated inputs and deadlines. A sponsor pilot still needs an authorized export, independent receipt reconciliation and buyer review. [Warehouse pilot instructions](WAREHOUSE_ERP_PILOT.md)

## Reproduce the synthetic check

Configure a separate empty PostgreSQL database, install the project dependencies, and make the DataCo calibration input available as described in the reconstruction guide. The verifier checks for existing suppliers and alerts before loading its generated records. It uses seed 9137 with 15 suppliers, 40 components, three warehouses and nine simulated months. External operational feeds are disabled. [Raw data and reconstruction](RAW_DATA.md)

```powershell
python -m alembic upgrade head
python scripts/rehearse_order_warnings.py --output order_warning_replay.json
```

To evaluate a warehouse with reconciled real receipts, run the commands below with its ID, assigned buyer, observed dates and actual reconciled cutoff. The evaluator trusts the supplied ledger-completeness date. Record one daily run in chronological order. Repeating a recorded day preserves the original rows.

```powershell
python scripts/order_warning_pilot.py record --warehouse W01 --buyer buyer01 --start 2027-09-01 --end 2027-10-17
python scripts/order_warning_pilot.py evaluate --warehouse W01 --start 2027-09-01 --end 2027-10-17 --receipts-complete-through 2027-10-31
```

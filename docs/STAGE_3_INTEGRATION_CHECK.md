# Scenario Lab integration check

The local verification on 29 December 2026 used a clean copy of commit `eadb020`, a separate restored synthetic factory, and the running Docker demo. The checks below describe these snapshots. Prices, deliveries and savings in the demo are simulated.

## Coverage

- A new PostgreSQL database completed schema initialization and the small pipeline. Of 535 collected tests, 523 passed and 12 required datasets or a different database fixture. Rerunning the affected test modules with the local raw datasets and restored factory passed all 17 tests in those modules, including the 12 skipped cases.
- After the fixes the focused database suite passed 113 tests, including the two new regression cases. Suites overlap. An additional concurrent check held a transaction updating the event worker heartbeat while a second transaction initialized the scheduler with a one-second lock timeout. The scheduler returned and the first transaction read events successfully.
- A planner signed in through the loopback alias and opened all 11 navigation destinations in Chrome. Scenario Lab compared CX055 at W08 with a ₹125.25 manual cost and quote budgets of ₹5,000 and ₹0.
- The [read-only verification](STAGE_3_SCENARIO_ECONOMICS.md#repeat-the-factory-checks) checked 74 stockpoints at three spending limits. The final browser verification run found 254 eligible quotes and passed 222 comparisons. The live quote catalog changes as events are applied.

## Data boundaries

At inspection, inventory and demand each had 17,549 distinct date, component and warehouse keys. All 1,276 order IDs, 1,302 shipment IDs and 9,705 stockpoint risk score keys were unique within their tables. Key uniqueness does not rule out duplicates under different IDs.

Strict ledger reconciliation passed 57 of 59 posted factory days from 1 November through 29 December. On 15 and 16 December, respectively 192 and 90 applied events lacked recorded before-and-after stock values. A separate read-only replay checked sales imports, receipts, orders, available event evidence, and final balances for all 64 stockpoints on each affected day. All 128 closing balances matched. The missing intermediate values cannot be independently verified. No historical values were filled in, and the strict check still flags those dates.

PortWatch rate-limited the ports and chokepoints requests. The last retained observation dates were 18 and 20 December respectively. The live source status reported errors for both. Check the dashboard's Data Health page for current availability before relying on maritime risk estimates.

## Follow-up on 30 December 2026

The next scheduled maritime refresh succeeded. PortWatch returned 10 ports and 6 chokepoints, with latest observations dated 25 and 27 December respectively. All seven public sources reported ready under their individual freshness rules. The factory quality job reported 74 current stockpoints, zero invalid records and 1,770 forecasts. No failed business events were recorded at inspection.

The updated local scheduler passed the Pillow source and compiled module check, both Python dependency checks and a scheduler heartbeat check. The local upgrade reused the existing Airflow image and compiled the pinned source inside its Debian environment. The standalone Airflow Dockerfile passed Docker's build checks. A fresh Airflow build from the upstream base was not run.

The expanded focused suite passed 137 tests with no skips on a restored factory. The live demo reconciled 74 stockpoints on each of three days and passed 222 single-location budget comparisons. Chrome loaded all 11 planner pages. The shared-budget panel, through the API, matched the command-line calculation for the same ₹50,000 limit, 14-day delay and synthetic snapshot.

| Component | Action | Quantity | Spend | Modeled net value |
|---|---|---:|---:|---:|
| C168 | W07 to W08 transfer | 128 | ₹14,929.40 | ₹121,722.91 |
| CX011 | Backup S041 to W03 | 36 | ₹2,275.68 | ₹6,688.32 |
| CX025 | Backup S055 to W07 | 186 | ₹32,738.16 | ₹230,079.84 |
| **Total** | | | **₹49,943.24** | **₹358,491.07** |

The transfer includes a modeled donor shortage cost of ₹19,480.14. The plan left ₹56.76 unspent. Values are conditional on the simulated demand, arrivals, component costs and quoted capacity. No orders were issued.

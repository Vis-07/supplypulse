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

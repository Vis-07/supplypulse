# SupplyPulse · Stage 1 and 2 verification

25 December 2026, India time. [Machine-readable results](STAGE_1_2_RESULTS.json)

**Decision** — The tested synthetic purchase workflow reconciled from sale through receipt. The normal Real-time installation was stopped and its operating date was nine days behind. Keep Stage 3 on hold until the normal stack has caught up and been rechecked. All writes from the integration tests targeted disposable copies. No test orders, approvals or calendar advances were posted to the four workspace databases.

## Results from the original PostgreSQL databases

| Workspace | Operating date | Daily inventory rows | Scored locations | Active new routes |
|---|---|---:|---:|---:|
| Historical | 31 Oct 2026 | 13,676 | 64/64 | 0 |
| Real-time | 16 Dec 2026 | 16,620 | 64/64 | 0 |
| Simulation | 28 Sep 2027 simulated | 34,924 | 64/64 | 0 |
| Reset seed | 31 Oct 2026 | 13,676 | 64/64 | 0 |

The databases use revision 028. Each has 36 qualified synthetic standby agreements and 182 inferred historical receipts. The valve calculation returned ₹1,000/day in all four. The following checks returned zero in each database.

- Invalid component share totals, repeated processed event IDs, orphan shipments, arrived shipments missing received quantities and discrepancies between order receipts and summed shipment receipts.
- Unmatched demand and inventory keys, invalid or missing latest stockpoint scores and unexplained closing balances. The balance check uses previous stock plus delivered units and net transfers, less demand, floored at zero. Initial stock is taken as given except at newly activated destinations.

## Connected rehearsal

A fresh local PostgreSQL instance used copies of the project data. The API, Dash dashboard, job worker, Kafka broker, consumer, synthetic ERP and integration service ran in Docker using the workspace source. A temporary service token was used. External feed refresh was off.

1. Published each of five consecutive daily events twice. Only five days were posted. The consumer reached zero lag after each pair. All balances and scores passed the stream checker after each ERP batch. The scored counts were 72, 73, 73, 73 and 74.
2. On 1 November, submitted a controlled 150-unit sale for CX056 at W01 via the authenticated API. Repeating it returned duplicate. The resulting offer priced 66 units from S040 at ₹19,907.04 incremental estimated cost.
3. Direct approval returned HTTP 409. The planner claimed alert 1398 and submitted the offer. A manager approved it. A repeated decision returned 409. Assignment and execution queued a single reservation.
4. Order RES-1398 dispatched on 2 November. Shipment SH-RES-1398 arrived on 5 November as quoted. The order and shipment both recorded 66 units. The manager marked the action verified complete. No savings were inferred.
5. The final rehearsal database contained 14,041 inventory rows and ten activated routes. There were zero unexplained balances or mismatched orders. These are test-copy results.
6. A separate Airflow runtime check loaded ten factory DAGs with zero import errors. The quality task reported 64 valid locations before a calendar tick and 67 afterward, with 1,770 forecast rows both times. The Real-time copy advanced to 17 December. This verifies one tick and the quality task, not uninterrupted scheduling.

## API and browser checks

The administrator switched the isolated selector from Real-time to Historical to Simulation. Attempts by a viewer to change modes returned 403. Each of the nine warehouse scopes and the network total matched PostgreSQL for inventory counts, score coverage, below-safety count, high-risk count and 14-day high-risk demand value in each mode.

| Selected copy | Date | Orders with recent receipts | On time and in full | Average order fill |
|---|---|---:|---:|---:|
| Real-time before calendar check | 16 Dec 2026 | 163 | 71.2% | 100.0% |
| Historical | 31 Oct 2026 | 85 | 65.9% | 98.2% |
| Rehearsal Simulation | 5 Nov 2026 | 95 | 66.3% | 98.5% |

Independent calculations agreed to one decimal place. The 30-day cohort includes orders with a receipt in the window. Earlier receipts on those orders count toward cumulative fill. Each order has equal weight. The on-time test requires at least 98% of the order to arrive by each lot’s promised arrival plus one day of tolerance. This measure excludes orders without receipts and should be read alongside overdue orders.

Headless Chrome visited 13 admin, 11 manager, 11 planner and nine viewer pages. Role navigation, live notifications, historical filters, applicable scenario retries and report exports passed. The admin summary job succeeded. A second browser check covered all 36 role–warehouse pairs in the expanded simulation.

## Corrections and remaining limits

- Closed the direct approval path for simulated transfers and standby purchases. Shared capacity requires the planner proposal workflow.
- Corrected Overview delivery metrics to aggregate split receipts once per order. Added regression coverage including later receipts.
- Updated the browser check to compare dynamic counts, and corrected a test fixture that returned a namespace where the SQLAlchemy call returns mappings.
- The first complete run had 501 passes and one fixture failure. The final run passed 505 tests with zero failures, errors or skips and 402 warnings. Ruff passed for src and tests. The standard test environment and separate live integration exercises cover different paths.
- The original services were not brought online for automatic catch-up. Live external feeds, a real ERP, production traffic, full retraining and sustained scheduler operation remain unverified. The tests establish internal consistency of synthetic records. They do not establish actual supplier qualification, forecast performance in a sponsor warehouse or realized savings.

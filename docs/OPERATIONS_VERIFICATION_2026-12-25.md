# SupplyPulse operational verification

The original Real-time workspace passed the checks below on 25 December 2026. The factory generates synthetic business transactions. Public feeds provide external context. This run verifies consistency and connectivity within that setup.

## Results at 14:25:51 IST

| Check | Observed result |
| --- | --- |
| Calendar | Each day from 17 through 25 December posted once. Three calendar runs completed. |
| Inventory | All 633 balances reconciled across the nine days. No capacity overruns. |
| Orders and shipments | Zero mismatches across 1,238 orders. Of 1,255 shipments, none were orphaned or had unsized arrivals. |
| Scoring | All 74 stockpoints scored. The current day had 1,770 forecast rows. |
| Dashboard data | Five API metrics and the operating date matched PostgreSQL for each of nine warehouses and the combined view. |
| Streaming | Three batches applied all nine distinct events, including four dispatches, three receipts and two delays. |
| Scheduling | All 11 observed Airflow runs succeeded across nine workflows. |
| External data | All seven feeds refreshed. All 101 values checked across six structured feeds matched storage. News supplied 12 contextual headlines. Source publication dates vary. |

The API health endpoint and dashboard login returned HTTP 200 on all 12 probes from 14:21:57 to 14:25:38 IST. A separate signed-in browser check opened Overview and Data Health, confirmed live updates and signed out without observed errors. At 14:23 the dashboard showed 21 high-risk stockpoints. By the later reconciliation the API and database both showed 19. The snapshots were taken at different times during live processing.

## Remaining validation

The model scored 0.06181 on the Brier metric over 8,392 completed synthetic outcomes. Monitoring compared two consecutive 30-day windows and flagged shifts in inventory relative to safety stock, days of cover, 14-day mean supplier delay and 30-day supplier late rate. Investigate those shifts before promoting a model. No model was promoted here.

The 221-second observation window does not establish sustained uptime. Real-world predictive accuracy still requires independent operational outcomes.

[Measured results and timestamps](OPERATIONS_VERIFICATION_2026-12-25.summary.json)

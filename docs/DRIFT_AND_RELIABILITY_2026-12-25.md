# SupplyPulse drift investigation and reliability check

On 25 December 2026, the Real-time workspace showed four significant changes in model inputs. All four persisted when the comparison excluded newly opened stockpoints. The records reconcile. The warnings should remain visible while the current model accumulates outcomes.

## What changed

The baseline spans 27 October through 25 November. The comparison spans 26 November through 25 December, including the partial operating day. The first window has 1,920 stockpoint-days and the second has 1,977. The same 64 stockpoints contribute 1,920 observations to each matched window. A stockpoint is one component at one warehouse.

The project's population stability index (PSI) flags values of 0.25 or higher. PSI measures a change in distribution. It does not identify whether the change helped or hurt predictions.

| Model input | Earlier mean | Recent mean | PSI, all | PSI, matched |
| --- | ---: | ---: | ---: | ---: |
| On-hand inventory / safety stock | 2.69 | 1.61 | 1.1099 | 1.0901 |
| Stock cover in days | 17.45 | 10.94 | 0.7780 | 0.7524 |
| Supplier mix, 14-day delay in days | 1.52 | 1.02 | 1.4309 | 1.4185 |
| Supplier mix, 30-day late rate | 29.59% | 26.92% | 0.2888 | 0.2785 |

The means in the table include all stockpoints. Moving both windows back one day to exclude the partial day produced PSI values of 1.0480, 0.7546, 1.4514 and 0.2984 in table order. All four remained above the threshold.

The diagnostic recomputed the two inventory ratios and both supplier mixes across 3,897 stockpoint-days. It also rebuilt both supplier statistics from receipt observations across 3,660 supplier-days. All matched within numerical tolerance. All issued probabilities were in range.

### Inventory coverage

Among the original 64 stockpoints, average on-hand stock fell from 198.9 to 127.7 units. Mean daily demand stayed near 12.7 units and average safety stock changed from 74.2 to 73.3. Mean units on order rose from 210.3 to 245.0. Lower on-hand inventory explains the fall in cover. These observations alone cannot establish why replenishment lagged demand.

Below-safety observations rose from 208 to 359 out of 1,920 matched stockpoint-days. Start a replenishment review with CX055 at W08, CX041 at W05 and CX042 at W06. These had the largest increases in days below safety stock. Check promised and actual arrivals before changing reorder settings.

### Supplier delivery patterns

There were 129 receipt observations in the earlier window and 214 in the recent window. Mean delay fell from 2.12 to 0.90 days. The share over one day late fell from 43/129 (33.3%) to 57/214 (26.6%). These receipt-level measures differ from the rolling, share-weighted model inputs. The receipt population changed as the synthetic factory took over from the historical seed. The results do not establish real supplier performance.

## Model validation

The active version began scoring on 16 December. None of its 697 predictions had a completed 14-day follow-up. The previously reported 0.06181 Brier score aggregates 8,392 mature historical predictions. Within the narrower 60-day audit, the prior model scored 0.05569 on 2,880 mature outcomes. Neither number measures the current version's live performance.

The first active-model predictions cover 17–30 December. Monitoring excludes the partial operating day, so the first results can enter review on 31 December if the daily records remain complete. Review multiple mature cohorts before drawing conclusions. No model, monitoring threshold, replenishment rule or clock setting was changed during this check.

## Reliability and recovery

The active test ran from 14:27:38 to 14:37:38 IST. All 31 probes of each endpoint returned HTTP 200. The slowest API health response took 30 ms and the slowest dashboard login response took 54 ms. The monitor sampled every 20 seconds under the normal synthetic workload. This was a short availability check, with no load or failover test.

All 30 events created in those ten minutes applied once across ten batches. Processing averaged 8.126 seconds and took at most 13.695 seconds. The last three were still in transit at the final probe and subsequently completed. Each of 28 sales had one matching import. Of 49 units requested, two were short. The other two events were a reorder and a dispatch.

At 23:48 IST, a separate check found all 12 project containers running with zero restarts. The intervening hours were not continuously probed. Airflow recorded five failures among 57 runs since startup, including two weather runs and one each for News, quality and calendar. Weather, quality and calendar later succeeded. News reported a connection error and a manual retry returned 12 headlines. All seven feeds were ready, and all ten latest job statuses were clear. The historical failures remain in the run log. Their common cause, if any, is unconfirmed.

The final API comparison matched PostgreSQL for all nine warehouses and the combined view. All 74 stockpoints had scores, all 1,243 orders reconciled and none of 1,266 shipments were orphaned.

The simple daily net calculation flagged two of 633 balances. Both involved lost sales before a later receipt. CX051 at W05 had three units of unmet demand before receiving 22. C246 at W01 sold its six starting units, had two unmet requests and later received a partial shipment of 16. The system records shortages without carrying them forward as backorders. Replaying the daily ledger and then each applied event in timestamp order matched all 633 balances. The measurement file retains both checks.

The drift table reflects the afternoon snapshot. The later snapshot includes more transactions, so its ranking of stockpoints can differ. The 84 targeted regression tests passed with database checks required on an isolated seed restore. Ruff passed for the new diagnostic and tests.

## Reproduction

With the project installed and its PostgreSQL settings pointing to the intended database, run `python scripts/check_live_drift.py`. It reads one consistent snapshot. The report uses the latest inventory date, so values can change as transactions arrive. The saved [measurement file](DRIFT_AND_RELIABILITY_2026-12-25.summary.json) preserves the audit and the subsequent service checks.

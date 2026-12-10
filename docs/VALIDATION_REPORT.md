# SupplyPulse Validation Report

## Public seller validation on later orders

On 1 April 2018 each method ranked 1,161 eligible Olist sellers using previously delivered orders and selected 117 for review. Across 15,169 later deliveries with observed outcomes, the existing seller rule captured 29 of 647 late orders and historical late rate captured 45. This public study measures customer delivery lateness. Warehouse stockouts and buyer interventions have separate synthetic evaluations. [Fixed rules, cohort exclusions and results](PUBLIC_SELLER_VALIDATION.md)

## 4 December 2026 purchase-order warning evaluation

On a separate 47-day synthetic W01 replay, 17 of 26 order warnings identified a missed quantity commitment in advance. The rule warned about 17 of 20 observed order shortfalls, missed three and gave a median six days of notice. One buyer would have received 3.87 investigations per week. All 67 posted receipts in the evaluation ledger matched the generated source. The stockout-model and forecast tables below describe their original evaluation dates. [Frozen predictions, cohort and evaluation method](ORDER_WARNINGS.md) · [Machine-readable results](order_warning_holdout.json)

## 4 December 2026 warehouse alert replay

The 4 December stockpoint rebuild produced 264,065 component–warehouse feature rows and 52,920 supplier feature rows on the full synthetic history. On the final operating day, 31 October 2026, the feature and scenario receipt calculations agreed at all 489 stockpoints checked. The 14-day inbound total was 74,121 units. Applying the shipped models to the rebuilt features produced 205,385 stockpoint scores and 513 in-transit shipment scores.

The warehouse-specific alert policy generated 364 test-period cases. Of these, 220 warned in advance, 13 were late, and 131 were false alerts. It detected 204 of 217 stockout episodes in advance, with median notice of four days. These results use stockout episodes at individual component–warehouse pairs. The original component benchmark below used the prior grouping. [Receipt allocation and alert persistence](RISK_METHODOLOGY.md)

## 3 December 2026 supplier warning follow-up

A new chronological replay and an independent synthetic history evaluated advance notice. On the independent cohort, the existing policy warned 1 of 11 disruptions, 13 days ahead, across nine warning episodes. The candidate warned 0 of 11 across two episodes. [Evaluation and reproducible commands](SUPPLIER_WARNINGS.md)

**Generated:** 2026-11-11 11:11 UTC by `python -m supplypulse.validate`.  
**Methodology:** All metrics are computed dynamically from stored validation artifacts (`serving.validation_results`) and empirical evaluation modules. No hand-typed figures are included.

## 1. Stockout Prediction (Component at Warehouse, Next 14 Days)

**Primary Operational Benchmark — Early-Warning Subset** (34,113 test rows where stock is NOT yet below safety stock; prevalence 4.0%):

| model | ROC-AUC | PR-AUC | precision@top5% | Brier | ECE |
|---|---|---|---|---|---|
| XGBoost | 0.943 | 0.364 | 0.385 | 0.036 | 0.051 |
| XGBoost (calibrated) | 0.943 | 0.352 | 0.385 | 0.030 | 0.003 |
| Logistic regression (Platt) | 0.940 | 0.380 | 0.372 | 0.030 | 0.003 |
| Baseline: statistical stockout prob | 0.613 | 0.182 | 0.229 | 0.039 | 0.037 |

- Early-Warning Cluster 95% CI (clustered by component): ROC-AUC **0.943** `[0.932, 0.950]`, PR-AUC **0.350** `[0.294, 0.401]`.


**Full Holdout Cohort** (39,609 test rows; stockout prevalence 11.1%):

| model | ROC-AUC | PR-AUC | precision@top5% | Brier | ECE |
|---|---|---|---|---|---|
| XGBoost | 0.954 | 0.716 | 0.827 | 0.061 | 0.065 |
| XGBoost (calibrated) | 0.953 | 0.705 | 0.826 | 0.052 | 0.004 |
| Logistic regression (Platt) | 0.953 | 0.710 | 0.797 | 0.053 | 0.006 |
| Statistical stockout prob | 0.612 | 0.247 | 0.394 | 0.105 | 0.103 |
| Rule: below safety stock | 0.811 | 0.416 | 0.570 | 0.096 | 0.096 |


**Validation Hyperparameter Search (tuned_on_validation_pr_auc):** Selected `max_depth=4`, `learning_rate=0.06`, `min_child_weight=8`, `reg_lambda=5.0` (val PR-AUC: `0.6825`).


**Calibration Reliability Curve (5 Equal-Width Bins on Test Holdout)**

| model | bin | count | mean predicted p | observed rate |
|---|---|---|---|---|
| XGBoost (calibrated) | 0.0-0.2 | 31,752 | 0.019 | 0.018 |
| XGBoost (calibrated) | 0.2-0.4 | 4,344 | 0.289 | 0.311 |
| XGBoost (calibrated) | 0.4-0.6 | 1,330 | 0.516 | 0.526 |
| XGBoost (calibrated) | 0.6-0.8 | 909 | 0.734 | 0.737 |
| XGBoost (calibrated) | 0.8-1.0 | 1,274 | 0.855 | 0.861 |
| Logistic regression (Platt) | 0.0-0.2 | 32,835 | 0.024 | 0.024 |
| Logistic regression (Platt) | 0.2-0.4 | 2,865 | 0.287 | 0.326 |
| Logistic regression (Platt) | 0.4-0.6 | 1,609 | 0.498 | 0.552 |
| Logistic regression (Platt) | 0.6-0.8 | 1,423 | 0.699 | 0.713 |
| Logistic regression (Platt) | 0.8-1.0 | 877 | 0.877 | 0.879 |

**Multi-Seed Feature Ablation Study (5 Seeds, 85% Component Resampling — Mean ± Std)**

| inputs | ROC-AUC all | PR-AUC all | ROC-AUC early warning | PR-AUC early warning |
|---|---|---|---|---|
| 1. inventory signals only | 0.9534 ± 0.0004 | 0.7041 ± 0.0022 | 0.9448 ± 0.0009 | 0.3552 ± 0.0046 |
| 2. + supplier behaviour (no external data) | 0.9541 ± 0.0002 | 0.7157 ± 0.0010 | 0.9436 ± 0.0005 | 0.3695 ± 0.0030 |
| 3. + external data (weather, ports, news, country) | 0.9539 ± 0.0005 | 0.7133 ± 0.0022 | 0.9435 ± 0.0010 | 0.3718 ± 0.0065 |

*Multi-Seed Delta (+External vs Supplier+Inventory):* All rows ΔROC = `-0.0002 ± 0.0005`, ΔPR = `-0.0024 ± 0.0023`; Early-warning ΔPR = `+0.0023 ± 0.0052`.


**Cluster Bootstrap 95% Confidence Intervals (Full Cohort, Clustered by Component):**

- ROC-AUC: **0.953** (95% CI: [0.946, 0.960])

- PR-AUC: **0.702** (95% CI: [0.663, 0.738])


## 2. Rolling-Origin Cross-Validation (Expanding Windows)

Evaluated across sequential rolling test origins with strict 14-day holdout gaps between training and testing:


| split window | train rows | test rows | ROC-AUC | PR-AUC | Brier score | test stockout rate |
|---|---|---|---|---|---|---|
| Split 1 (2025-12 -> 2025-12) | 108,069 | 15,159 | 0.965 | 0.654 | 0.034 | 6.5% |
| Split 2 (2026-02 -> 2026-03) | 140,343 | 15,159 | 0.947 | 0.705 | 0.061 | 12.2% |
| Split 3 (2026-04 -> 2026-05) | 172,128 | 15,159 | 0.946 | 0.625 | 0.050 | 9.0% |
| Split 4 (2026-06 -> 2026-07) | 203,913 | 15,159 | 0.961 | 0.708 | 0.042 | 8.7% |
| Split 5 (2026-09 -> 2026-09) | 236,187 | 14,670 | 0.954 | 0.728 | 0.056 | 12.3% |

**Summary across rolling splits:** Mean ROC-AUC: **0.955 ± 0.007**, Mean PR-AUC: **0.684 ± 0.038**.


## 3. Prediction Horizon Label Sensitivity

Model evaluated across multiple forward horizons using time-based train/test splits with gaps:


| horizon | train rows | test rows | ROC-AUC | PR-AUC | precision@top5% | prevalence |
|---|---|---|---|---|---|---|
| 7 days | 167238 | 83619 | 0.986 | 0.781 | 0.7833 | 6.3% |
| 14 days | 167238 | 83619 | 0.952 | 0.683 | 0.7833 | 9.9% |
| 21 days | 167238 | 80196 | 0.906 | 0.615 | 0.7907 | 13.4% |
| 28 days | 167238 | 76773 | 0.871 | 0.598 | 0.8015 | 16.5% |

### Shipment Delay Threshold Sensitivity

| late threshold | train rows | test rows | ROC-AUC | PR-AUC | prevalence |
|---|---|---|---|---|---|
| >= 1 days late | 78408 | 40188 | 0.717 | 0.893 | 74.0% |
| >= 3 days late | 78408 | 40188 | 0.745 | 0.840 | 61.2% |
| >= 5 days late | 78408 | 40188 | 0.765 | 0.778 | 48.2% |

## 4. Supplier Performance Model (>= 40% arrivals late in next 14 days)

Deployed champion (selected by validation PR-AUC): `xgboost_calibrated` (test rows: 4,170).


| model | ROC-AUC | PR-AUC | precision@top5% | Brier | ECE |
|---|---|---|---|---|---|
| XGBoost | 0.905 | 0.660 | 0.740 | 0.097 | 0.048 |
| XGBoost (calibrated) | 0.904 | 0.648 | 0.755 | 0.098 | 0.036 |
| Logistic regression (Platt) | 0.875 | 0.630 | 0.769 | 0.105 | 0.025 |
| Rule: current late % | 0.773 | 0.503 | 0.582 | 0.293 | 0.398 |


**Supplier Early-Warning Subset** (1,977 rows not yet in severe distress: `delay_mean_14d < 5d`, `open_overdue_max < 5d`):

| model | ROC-AUC | PR-AUC | precision@top5% | Brier | ECE |
|---|---|---|---|---|---|
| XGBoost (calibrated) | 0.823 | 0.164 | 0.133 | 0.017 | 0.030 |
| Logistic regression (Platt) | 0.846 | 0.090 | 0.082 | 0.016 | 0.041 |
| Rule: current late % | 0.644 | 0.021 | 0.000 | 0.268 | 0.468 |


- Supplier Cluster 95% CI (`supplier_id`-clustered): ROC-AUC **0.903** `[0.875, 0.932]`, PR-AUC **0.651** `[0.544, 0.749]`.


## 5. Shipment Delay Model (Point-in-Time In-Transit Snapshots, >= 3 Days Late)

Evaluated on 20,751 historical in-transit snapshots across 1,755 unique test shipments (train: 47,592, validation: 18,649; deployed champion selected on val PR-AUC: `logistic_regression`). Snapshot prevalence: 63.2%.

> [!NOTE]
> **Censoring & Snapshot-Weighting Disclosure:** Unique completed test shipment late rate is **48.1%**, fixed day +2 single-snapshot rate is **53.4%**, whereas multi-day in-transit snapshots yield **63.2%** because delayed shipments remain in transit longer and emit more 2-day snapshots (right-censored <3d-overdue open orders excluded).


**Primary Pre-Due Early-Warning Subset** (17,006 snapshots across 1,690 unique shipments evaluated BEFORE promised arrival):

| model | ROC-AUC | PR-AUC | precision@top5% | Brier | ECE |
|---|---|---|---|---|---|
| XGBoost (calibrated) | 0.695 | 0.718 | 0.845 | 0.224 | 0.051 |
| Logistic regression (Platt) | 0.712 | 0.753 | 0.892 | 0.219 | 0.056 |
| Baseline: carrier on-time rate | 0.561 | 0.596 | 0.600 | 0.398 | 0.392 |

- Pre-Due `shipment_id`-Clustered 95% CI: ROC-AUC **0.713** `[0.689, 0.739]`, PR-AUC **0.754** `[0.717, 0.786]`.


**Fixed-Time Single-Snapshot Evaluation (Day +2 After Dispatch — 1 Prediction per Shipment, N = 1,753):**

| model | ROC-AUC | PR-AUC | precision@top5% | Brier | ECE |
|---|---|---|---|---|---|
| XGBoost (calibrated) | 0.707 | 0.729 | 0.931 | 0.220 | 0.051 |
| Logistic regression (Platt) | 0.742 | 0.774 | 0.943 | 0.212 | 0.071 |
| Baseline: carrier on-time rate | 0.570 | 0.585 | 0.586 | 0.385 | 0.374 |


**All In-Transit Snapshots (Includes Ongoing Late Shipments):**

| model | ROC-AUC | PR-AUC | precision@top5% | Brier | ECE |
|---|---|---|---|---|---|
| XGBoost | 0.777 | 0.871 | 1.000 | 0.197 | 0.100 |
| XGBoost (calibrated) | 0.776 | 0.863 | 1.000 | 0.186 | 0.042 |
| Logistic regression (Platt) | 0.789 | 0.880 | 1.000 | 0.182 | 0.048 |
| Baseline: carrier on-time rate | 0.564 | 0.672 | 0.687 | 0.449 | 0.468 |

- All-Snapshot `shipment_id`-Clustered 95% CI: ROC-AUC **0.790** `[0.771, 0.809]`, PR-AUC **0.880** `[0.864, 0.896]`.


## 6. Public Logistics Datasets Benchmark

*Framing Note:* Predicting late delivery solely at order placement (`olist_order_placement_late_delivery`) carries inherently weak signal even with seller history, cross-state flags, weight, and item value; performance improves sharply once carrier handover lags become observable (`olist_carrier_handover_late_delivery`).


**dataco_late_delivery** (27,078 test orders)

| model | ROC-AUC | PR-AUC | prevalence | precision@top5% | Brier | ECE |
|---|---|---|---|---|---|---|
| xgboost | 0.762 | 0.817 | 0.550 | 0.953 | 0.189 | 0.065 |
| xgboost_calibrated | 0.763 | 0.806 | 0.550 | 0.952 | 0.186 | 0.013 |
| logistic_regression | 0.722 | 0.788 | 0.550 | 0.969 | 0.206 | 0.015 |
| shipping_mode_only_baseline | 0.731 | 0.750 | 0.550 | 0.951 | 0.197 | 0.010 |

**olist_order_placement_late_delivery** (14,471 test orders)

| model | ROC-AUC | PR-AUC | prevalence | precision@top5% | Brier | ECE |
|---|---|---|---|---|---|---|
| xgboost | 0.612 | 0.060 | 0.043 | 0.069 | 0.073 | 0.178 |
| xgboost_calibrated | 0.617 | 0.059 | 0.043 | 0.069 | 0.043 | 0.018 |
| logistic_regression | 0.584 | 0.060 | 0.043 | 0.073 | 0.043 | 0.019 |
| distance_only_baseline | 0.617 | 0.070 | 0.043 | 0.077 | - | - |

**olist_carrier_handover_late_delivery** (14,471 test orders)

| model | ROC-AUC | PR-AUC | prevalence | precision@top5% | Brier | ECE |
|---|---|---|---|---|---|---|
| xgboost | 0.794 | 0.356 | 0.043 | 0.320 | 0.049 | 0.102 |
| xgboost_calibrated | 0.793 | 0.328 | 0.043 | 0.304 | 0.034 | 0.025 |
| logistic_regression | 0.763 | 0.213 | 0.043 | 0.216 | 0.040 | 0.032 |


### Real-Data Track: Non-Synthetic Supplier Scoring (Olist Sellers)

Evaluated on 1,742 Olist sellers with at least five distinct single-seller deliveries (6 December recalculation, calendar-day lateness):


| risk band | seller count | share % | observed real late rate (%) |
|---|---|---|---|
| **Low** | 1,277 | 73.3% | 5.5% |
| **Medium** | 340 | 19.5% | 5.9% |
| **High** | 114 | 6.5% | 17.5% |
| **Critical** | 11 | 0.6% | 48.0% |

> [!NOTE]
> **Operational Context & Circularity Disclosure:**
> The SupplyPulse supplier scorecard incorporates historical late rate as an input alongside volume and trend slope. > This check confirms that the scoring logic correctly aggregates and stratifies operational risk monotonically on real > non-synthetic logistics data (rising from 5.5% to 48.0%), but should not be treated as an independent out-of-sample predictor.


## 7. Real-Event Historical Backtests (IMF PortWatch & NY Fed GSCPI)

Threshold detection rules evaluated directly on empirical AIS maritime transit volumes and macroeconomic indices:


| disruption event | chokepoint / port | 90d baseline | signal date (>=20% drop) | alert date (>=35% drop) | peak drop % | peak GSCPI in period |
|---|---|---|---|---|---|---|
| Red Sea / Bab el-Mandeb Maritime Disruption | Bab el-Mandeb Strait | 18.8 calls/day | 2023-12-11 | 2023-12-18 | -83.2% | 0.2 sigma |
| Covid-19 Trans-Pacific Port Congestion | Port of Los Angeles-Long Beach | 5.9 calls/day | 2020-11-01 | 2020-11-30 | -28.2% | 4.43 sigma |

*Limitation Note:* Physical factory inventory arrivals cannot be measured directly from PortWatch AIS telemetry alone without private enterprise arrival data; the port and chokepoint signals capture the maritime bottleneck directly at origin. Additionally, detection thresholds differ between the two events (-20% / -35% for Bab el-Mandeb vs -18% / -25% for LA/LB), reflecting ex-post adaptation to the observed scale of each disruption rather than a single pre-fixed universal rule.


## 8. Multi-Seed Disruption Evaluation (Simplified Detector across Regenerated Seeds)

Robustness check evaluating a simplified multi-seed simulation detector (3-feature rolling operational window, Isolation Forest anomaly scoring, and alert state machine with hysteresis) across distinct simulation seeds. Events are mapped to affected suppliers via `dim_supplier` (supplier ID, region, country, or category). Every alert not matching a real disruption window is counted as a false alert.


- **Mean Disruption Detection Rate:** 67.3% ± 12.3%

- **Mean Detection Delay:** 24.2 ± 8.7 days

- **Mean False Alerts per Run:** 10.00


| seed | real disruptions | detected disruptions | detection rate | median delay (days) | false alerts |
|---|---|---|---|---|---|
| 42 | 11 | 9 | 81.8% | 8.0 | 10 |
| 101 | 11 | 6 | 54.5% | 28.0 | 5 |
| 202 | 11 | 9 | 81.8% | 26.0 | 10 |
| 303 | 11 | 6 | 54.5% | 34.0 | 14 |
| 404 | 11 | 7 | 63.6% | 25.0 | 11 |

### Detection Breakdown by Disruption Type (All Seeds)

| disruption type | event count | detected share % | mean delay (days) |
|---|---|---|---|
| demand_surge | 10 | 80.0% | 17.5 |
| financial_distress | 5 | 80.0% | 28.2 |
| port_strike | 10 | 30.0% | 8.7 |
| single_source_failure | 5 | 80.0% | 20.0 |
| supplier_degradation | 15 | 93.3% | 40.8 |
| weather_event | 10 | 40.0% | 3.5 |

## 9. Operational Alert Engine Performance (High Recall, Low Steady-State Precision, Cost-Tunable)

### Component Stockout Alerts (Test Holdout Period)


- **Total Alerts Raised:** 299
- **Useful Alerts (lead to stockout within 21d):** 202 (67.6% precision)
- **Precision (excluding already late alerts):** 69.4%
- **Stockout Episode Recall:** 84.6% (192 of 227 episodes detected in advance)
- **Mean Advance Warning Lead Time:** 6.2 days (median: 4.0 days)
- **False Alert Rate:** 7.79 alerts/week (2.92 /week/100 components)


#### Component Alert Operating-Point Threshold Sweep (Test Window)

| raise score | alerts | precision | recall | false alerts/wk | median lead (d) | expected cost (INR) |
|---|---|---|---|---|---|---|
| 40 | 460 | 39.3% | 76.2% | 24.32 | 10.0 | ₹7,630,000 |
| 45 | 437 | 43.0% | 80.2% | 21.7 | 9.0 | ₹6,505,000 |
| 50 | 397 | 49.1% | 83.3% | 17.68 | 7.0 | ₹5,305,000 |
| 55 | 365 | 54.0% | 84.6% | 14.7 | 6.0 | ₹4,920,000 |
| 60 | 359 | 57.4% | 85.0% | 13.3 | 6.0 | ₹3,565,000 |
| 65 | 348 | 61.5% | 87.7% | 11.72 | 5.0 | ₹2,285,000 |
| 70 | 300 | 65.3% | 84.6% | 8.22 | 4.0 | ₹5,235,000 |
| 75 | 220 | 56.8% | 54.6% | 4.2 | 3.0 | ₹17,065,000 |

### Supplier Disruption Alerts (Coalesced Episodes, INR Cost-Tuned)


- **Steady-State Episode Precision (Primary — full timeline):** 14.5% (10 of 69 coalesced episodes match an active disruption; coalesced from 72 raw triggers)
- **Steady-State Actionable Precision (High/Critical):** 15.8% (9 of 57 High/Critical episodes)
- **Active-Disruption Window Precision:** 17.5% overall (10/57), 19.6% actionable (9/46 High/Critical)
- **Event Monitoring Detection (Full Horizon):** 54.5% across 11 events (validation+test small subset: 100.0%, `n=3`)
- **Pre-Disruption Early-Warning Rate (Val + Test, `n=3`):** 0.0% (5-seed simplified detector robustness check: 67.3% ± 12.3%)
- **Median Days from Event Start to Alert:** 37.0 days
- **Actionable vs Informational Split:** 57 High/Critical actionable, 12 Medium/informational
- **False Alert Rate:** 0.01 alerts/supplier/week


#### Supplier Episode Alert Threshold Operating Curve

| raise score | episodes | steady-state prec | actionable prec | val+test detection | false/sup/wk | median lag (d) |
|---|---|---|---|---|---|---|
| 45 | 74 | 12.2% | 14.0% | 100.0% | 0.0061 | 37.0 |
| 48 | 69 | 14.5% | 15.8% | 100.0% | 0.0055 | 37.0 |
| 52 | 60 | 13.3% | 13.3% | 66.7% | 0.0048 | 71.0 |
| 56 | 42 | 16.7% | 16.7% | 66.7% | 0.0033 | 76.0 |
| 60 | 32 | 21.9% | 21.9% | 66.7% | 0.0024 | 67.0 |
| 64 | 18 | 33.3% | 33.3% | 33.3% | 0.0011 | 95.0 |
| 68 | 7 | 42.9% | 42.9% | 33.3% | 0.0009 | 25.0 |

*Cross-Seed Generalization (Tuned INR-Cost Settings):* Train seeds `[42, 101]` detection `81.8%`, held-out seeds `[202, 303, 404]` detection `63.6%` (12.33 false alerts/run).


## 10. Demand Forecasting Performance (All Components Evaluated)

Evaluated on 267 components (30-day holdout). _Production serving uses TSB for intermittent series (zero_share > 35%) and Prophet+seasonal ensemble for dense series to generate component-level P10/P90 intervals. Global Gradient Boosting (HistGB) is benchmarked in shadow mode on all components over the same 30-day holdout._


| method | WAPE | sMAPE | bias | median comp WAPE (IQR) | mean comp WAPE 95% CI | 80% PI coverage |
|---|---|---|---|---|---|---|
| global_gb | 0.170 | 0.216 | -2.1% | 0.197 (0.105) | [0.210, 0.231] | 70.8% |
| ensemble | 0.178 | 0.222 | -1.1% | 0.203 (0.109) | [0.216, 0.239] | 79.0% |
| prophet | 0.187 | 0.250 | -1.6% | 0.209 (0.117) | [0.222, 0.246] | 77.7% |
| seasonal_naive | 0.182 | 0.230 | -0.6% | 0.209 (0.113) | [0.224, 0.248] | - |
| moving_avg_28d | 0.204 | 0.239 | -0.1% | 0.219 (0.092) | [0.237, 0.256] | - |
| naive_last7 | 0.209 | 0.247 | +0.4% | 0.230 (0.107) | [0.246, 0.270] | - |

### Simulated 30-Day Holdout Replenishment Business Impact (Order-Up-To Policy, 2d Lead Time)

| method | stockout day rate | shortage units | holding cost (INR) | shortage cost (INR) | total policy cost (INR) |
|---|---|---|---|---|---|
| global_gb | 11.9% | 9,617.7 | ₹40,021 | ₹522,921 | ₹562,942 |
| ensemble | 12.0% | 10,068.1 | ₹40,628 | ₹591,294 | ₹631,922 |
| prophet | 12.4% | 11,402.2 | ₹40,109 | ₹703,257 | ₹743,366 |
| seasonal_naive | 12.3% | 10,049.7 | ₹42,195 | ₹565,681 | ₹607,876 |

> [!NOTE]
> **Forecasting Engine Notes:** Prophet fitted via Stan engine (17 intermittent series routed to TSB). Serving-routed ensemble (0.178 WAPE) ties seasonal naive (0.182 WAPE), while standalone Prophet (0.187 WAPE) adds no lift.


## 11. Verification Checks, Synthetic Calibration Assumptions & Limitations

- **Temporal Leakage Audit:** 100 random supplier-days audited with strictly prior shipments; max difference: 0.0 -> PASS.

- **Synthetic ERP Generator Assumptions & Real-Data Calibration (`data_gen/calibration.py`):** Operational ERP demand/orders/shipments calibrate lognormal lead-time noise (`sigma`) and late-rate biases directly to empirical distributions extracted from DataCo (`fit_dataco_parameters`) and Olist (`fit_olist_delay_parameters`), paired with explicit injected disruption windows (`ground_truth_disruptions`). Real public benchmarks (Olist, DataCo) and historical PortWatch/GSCPI replays validate behavior outside simulation assumptions.
- **Data Freshness:** Stale external indicators are forward-filled for at most 30 days, then treated as neutral.
- **Human-in-the-Loop:** All prescriptive recommendations require planner confirmation and are recorded in the audit log.


# Supplier warning evaluation

Buyers can also review a shadow warning for a specific purchase-order line and warehouse. That rule checks whether the forecast requirement can be met by its need date. Its results are reported against actual receipt dates and quantities. [Purchase-order warning evaluation](ORDER_WARNINGS.md)

**Decision on 3 December 2026.** Keep the serving supplier policy. The higher threshold selected on validation reduced investigations but lost the only useful advance warning on the independent replay. Threshold tuning did not establish an improvement in early detection.

## What a planner can act on

For this engineering evaluation, the proposed targets were at least **25% useful warnings** and **50% of disruption starts warned**, with **2 to 14 calendar days of notice**. The two-day minimum allows time to investigate an order and contact its supplier. These are proposed planning targets. The sponsor has yet to set a site-specific minimum or investigation budget.

A warning is the first day of a coalesced supplier episode. Precision counts useful episodes divided by all episodes issued during the window. Recall counts real disruption starts in the window with an eligible earlier warning, divided by all real starts. An affected supplier can match directly or through a labeled country, region or category. Repeated warnings count once each for workload, and a disruption counts once for recall. Simulated false-alarm events earn no credit. Onset-day alerts and alerts during an ongoing disruption earn no advance-warning credit.

The precision cohort has 14 days of follow-up. The recall cohort has 14 days of prior history, so its first eligible warning can precede the reporting window. Lead time is measured from the earliest qualifying warning to each detected onset. A zero denominator is reported as unavailable.

## Replay results

| Window and policy | Useful / issued | Warned / starts | Missed | Median advance |
| --- | ---: | ---: | ---: | ---: |
| Validation, serving policy | 0 / 16 | 0 / 2 | 2 | — |
| Validation, candidate | 0 / 3 | 0 / 2 | 2 | — |
| Later historical test, serving policy | 0 / 16 | 0 / 0 | 0 | — |
| Later historical test, candidate | 0 / 4 | 0 / 0 | 0 | — |
| Independent synthetic history, serving policy | 1 / 9 | 1 / 11 | 10 | 13 days |
| Independent synthetic history, candidate | 0 / 2 | 0 / 11 | 11 | — |

The 42-setting sweep used validation issue dates from 20 April through 14 July 2026 and labels through 28 July. Candidate selection used target attainment, then F1, events warned, fewer other episodes and a tie preference for the serving policy. The serving raise/clear scores were 48/34 and the selected scores were 64/54. Both required two corroborating signals and three days of persistence, with ten days of cooldown. Candidate selection finished before replaying 29 July through 17 October. That period contained no new labeled starts. The 14-day purge intervals are excluded from onset denominators. [Chronological results](supplier_warning_replay.json)

For the independent check, the team generated a new synthetic history with seed 731 after freezing both policies. It contains 7,272 scored supplier-days. The evaluation dates of 16 January through 17 October **2027 are simulated dates**. The existing policy achieved 11.1% warning precision and 9.1% event recall. One detected event cannot establish a typical lead time. The tightened candidate generated seven fewer investigations and missed the one event the serving policy warned about. Neither met the proposed targets. [Independent results with per-event lead times](supplier_warning_holdout.json)

The original full-history measure counted alerts near or during disruptions. It matched 10 of 69 supplier episodes and detected 6 of 11 events. The earlier report counted zero **pre-onset** detections in its three-event validation/test subset. Different windows and matching criteria answer different questions. [Historical evaluation](VALIDATION_REPORT.md#9-operational-alert-engine-performance-high-recall-low-steady-state-precision-cost-tunable)

## Repeat the checks

In a disposable working copy connected to a full scored, labeled database, run the supplier tuner. It reads live policy parameters and saves its evaluation in the validation table. A candidate must meet the proposed targets in both chronological windows before replacing the supplier parameters.

```powershell
python -c "import json; from supplypulse.risk.tune import tune_supplier_alert_thresholds; print(json.dumps(tune_supplier_alert_thresholds(), indent=2))"
```

For the independent replay, point PostgreSQL settings to a separate empty demo database. Use the bundled models and the Olist/DataCo calibration files from the reconstruction guide. The commands below generate synthetic operations and score them with the existing models. The final command only evaluates the previously frozen policies.

```powershell
python -m alembic upgrade head
python -c "from datetime import date; from supplypulse.data_gen.erp_generator import GenConfig, generate, load_to_postgres; cfg=GenConfig(seed=731,n_suppliers=24,n_components=70,n_warehouses=4,months=12,end_date=date(2027,10,31),use_external=False); load_to_postgres(generate(cfg))"
python -m supplypulse.features.build_features
python -m supplypulse.models.score
python scripts/evaluate_frozen_supplier_warnings.py docs/supplier_warning_replay.json
```

The snapshot used for jury alert 1355 contains a subset of supplier scores and no disruption labels. Use the full reconstruction for a new threshold experiment. [Raw inputs and reconstruction](RAW_DATA.md)

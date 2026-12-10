# Industry requirements and acceptance

SupplyPulse implements Project 5, Supply Chain Disruption Early-Warning Platform, from the supplied industry project description. The objective is to combine asynchronous operational and contextual data, identify emerging supplier and shipment risks, and explain the evidence to a planner. The source document defines project requirements; its descriptions are not proof that a deployment is production-ready.

## Requirement traceability

| Brief requirement | Implementation | Acceptance evidence |
| --- | --- | --- |
| Supplier ingestion | `src/supplypulse/ingestion/erp_loader.py` | `tests/test_erp_loader.py`, `tests/test_erp_integration.py`: contracts, deduplication, upserts |
| Orders and lead-time monitoring | `features/build_features.py`, API order analytics and supplier lead-time routes | `tests/test_ingestion.py`, `tests/test_as_of_pipeline.py`; inspect supplier delivery trends |
| Inventory risk and at least three risk factors | `risk/scoring.py`: inventory, coverage, overdue orders, supplier performance | `tests/test_scoring_formulas.py`, `tests/test_industry_acceptance.py` |
| Demand forecast | `models/forecast.py`: forecast models and intervals | `tests/test_forecasting_models.py`; inspect forecast error and interval coverage in validation outputs |
| Supplier and shipment risk scores | `models/score.py`, `models/train.py` | `tests/test_calibration_and_ks.py`, `tests/test_no_leakage.py`; inspect dated scores and calibration |
| Risk alerts and false-alert controls | `risk/alerts.py`, `risk/tune.py` | `tests/test_alerts.py`; persistence, cooldown, episodes, precision and recall |
| Scenario simulation | `risk/scenarios.py`, `/v1/simulate` | `tests/test_scenarios_api.py`, `tests/test_industry_acceptance.py`: delay, timely mitigation, out-of-horizon arrivals, repeatability |
| Evidence timeline | `risk/evidence.py`, alert evidence API | `tests/test_scenarios_api.py`; trace signals to their source and date |
| Public contextual sources | Weather, PortWatch and indicator ingestion modules | `tests/test_ingestion.py`, `tests/test_dq_two_stage.py`; inspect source freshness and fallback status |
| Scheduled warehouse and feature pipeline | PostgreSQL schemas, `pipeline.py`, `dags/supplypulse_daily.py` | `tests/test_as_of_pipeline.py`; inspect pipeline runs, DQ and date consistency |
| FastAPI and Plotly dashboard | `api/main.py`, `dashboard/app.py` | API/RBAC tests and evaluator walkthrough in `DEMO_SCRIPT.md` |
| Graph, probabilistic scenarios, optional summaries | `risk/graph.py`, Monte Carlo engine, `genai/summary.py` | Graph routes, scenario probability checks, source-grounded summary review |

Paths in the implementation column are relative to `src/supplypulse` unless otherwise stated. Existing implementation is retained; optional enhancements are secondary to correctness of the core workflow.

## Required business demonstration

The assignment uses team-generated ERP records and independently sourced public logistics data. Its acceptance evidence includes the [single-source valve case](INDUSTRY_CASE.md), the [15-file source manifest](public_input_manifest.json), and a [forward Olist seller study](PUBLIC_SELLER_VALIDATION.md). All can be evaluated without company-provided data.

1. Select a single-source component and its supplier. Record the scoring date, inventory, safety stock, lead-time trend, and initial risk level.
2. Show deteriorating supplier lead time alongside falling stock in the valve history. The case uses the shipped model and scoring rules. A separate unit test holds probability constant to isolate the effect of the business rules.
3. Open a generated alert and inspect dated evidence, source attribution, financial assumptions, and recommended action. Alert persistence can delay notification; a score change alone does not prove an alert should immediately fire.
4. Simulate a supplier delay. Compare stockout probability and shortage units with the baseline using the same Monte Carlo seed.
5. Add a timely backup order and demonstrate reduced shortage. An order arriving after the simulation horizon must not reduce shortage inside that horizon.
6. Record a planner acknowledgment and manager decision; verify the audit record. Approval is a human decision, not proof of an ERP purchase or shipment execution.

Run the independent business checks with `python -m pytest tests/test_industry_acceptance.py -q`. Run the full database-backed suite after populating the pipeline; skipped integration tests do not demonstrate end-to-end acceptance.

## Evaluation mapping

| Industry weight | Review material |
| --- | --- |
| Data integration 20% | Source contracts, ingestion, warehouse lineage and freshness |
| Analytics and AI 20% | Temporal holdouts, forecast baseline comparison, calibration and leakage tests |
| Business logic 15% | Scoring formulas, alert thresholds, expected loss and scenario comparisons |
| Architecture 10% | `ARCHITECTURE.md`, Compose services, Airflow dependencies and API boundaries |
| Dashboard 10% | Evaluator walkthrough, filters, evidence drill-down and role-specific actions |
| Validation 10% | `VALIDATION_REPORT.md` and reproducible validation outputs |
| Innovation 5% | Dependency graph, probabilistic scenarios and optional summaries |
| Testing 5% | Unit and integration suite; required database checks in CI |
| Presentation 5% | `DEMO_SCRIPT.md`, this traceability matrix and operations runbook |

## Deployment acceptance boundaries

The assignment's results apply to its documented cohorts. A company considering deployment can measure accuracy on its own orders, obtain actual intervention prices and check the freshness of its configured feeds before using the estimates in purchasing decisions.

Before a production handover, record a successful full pipeline and non-skipped integration run, verify dashboard workflows with representative users, reconcile real ERP records, agree alert costs and thresholds, review forecast and classification performance on unseen company data, exercise backup restoration, and configure deployment security and monitoring. No production deployment or company-data validation is implied by local code changes.

## One-warehouse sponsor pilot

This is an optional deployment exercise for a company that later elects to supply operational records. The assignment uses the independently reproducible datasets and acceptance checks above.

The scheduled one-warehouse importer, receipt reconciliation and shadow order warnings are available for the pilot. A synthetic replay verified duplicate imports, out-of-order shipment updates and preservation of buyer decisions. A sponsor export, independently reconciled receipts and planner participation are still needed to evaluate the company workflow. [ERP configuration and reconciliation commands](WAREHOUSE_ERP_PILOT.md) · [Synthetic order warning evaluation](ORDER_WARNINGS.md)

**Status on 3 December 2026.** The team has no authorized company export, planner time records or vendor quotes. The available rehearsal uses AUDIT_W1 synthetic records.

| Step | Owner and evidence |
| --- | --- |
| Define the cohort | Sponsor chooses the warehouse, component family, time zone, base units and evaluation dates. Agree the warning window, precision and recall targets, maximum weekly investigations and available planner hours before observing outcomes. |
| Reconcile the extract | ERP owner supplies dated supplier, order line, promised receipt, actual receipt quantity and date, inventory, demand and item/warehouse master records. Preserve original and revised promises with their effective dates. Record the source, permission and checksum with `scripts/source_manifest.py`. |
| Check the load | Import into a separate pilot database. For each entity reconcile counts received, accepted, rejected and duplicate. Compare distinct keys, ordered and received units by order line, and on-hand and demand totals by item, warehouse and day against the ERP extract. Replay the same batch and confirm totals stay constant. Investigate every discrepancy before scoring. |
| Observe warnings | Freeze the settings after historical calibration. On later days log every issued alert, affected supplier, investigation start/end and planner decision. Independently log disruptions including those that produced no alert. Preserve 14 days of follow-up after the last warning. |
| Measure workload and timing | Report useful / issued warnings, warned / eligible disruptions, misses, median days of advance notice, investigations per week and total planner minutes per week. Show counts alongside percentages. Mark recall unavailable if no disruption starts. Review missed events and false alerts with the planner. |
| Verify an intervention | Record the order or shipment ID, quantity, confirmed original and revised arrival, vendor quote, expiry and incremental cost. Track actual receipts, shortage and spend separately. Any avoided-loss estimate needs a documented comparison and finance review. |
| Decide whether to expand | Planner and ERP owner sign off on reconciliation, workload and warning performance before expanding scope. Keep sponsor material in the authorized pilot environment. |

To rehearse the import path, run `python scripts/verify_sample_ingestion.py` in an empty, migrated demo database. The bundled fixture contains a supplier, order, shipment, inventory snapshot and demand record for one warehouse. The script ingests all five twice and verifies each natural key, source quantity and promised date against the stored rows.

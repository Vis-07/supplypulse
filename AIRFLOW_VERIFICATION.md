# Airflow execution check, 12 December 2026

The real Airflow scheduler ran in a separate Docker container with the project's Airflow image, LocalExecutor and dedicated PostgreSQL metadata. It created the latest eligible daily, weekly and monthly runs from the unchanged schedules. With catchup disabled the Airflow run IDs identify the beginning of each data interval. Actual start and finish times are in the [task evidence](docs/airflow_execution.json). The disruption exercise has no automatic schedule, so it was triggered through the Airflow CLI.

The application database was a copy of the small synthetic regression database, separate from the planner and Kafka databases. The application source, SQL and public files were mounted read-only. Reports and model output stayed inside the verification container. This checks scheduling and task execution for one cycle. It does not exercise the Airflow web UI, SLA notifications, external email or a live company ERP.

## Scheduled results

* Monthly benchmark ingestion loaded 180,519 DataCo shipment records and 96,470 Olist deliveries. Counts were checked in PostgreSQL.
* Daily processing finished all 15 tasks. Each ERP intake task found no pending file. Weather and PortWatch had no newer records. The indicators job took 415 seconds against a five-minute target. It loaded 8,632 LPI rows, 345 GSCPI rows and 10 World Bank macro observations despite request timeouts. Commodity prices were absent.
* The 23 pre-feature checks and associated contracts had no blocking failures. Warnings included old ERP ingestion history, previously rejected supplier records, missing prices and delayed port data. All 12 post-model checks passed. On 31 October 2026 all 82 current component and warehouse pairs were scored, with 2,520 forecast rows. The monitoring task ran but could not verify feature drift because the copied active model lacked a matching training baseline.
* Weekly training built a candidate and verified 32 artifact checksums. It left the active model in place. The existing task ID mentions tuning. The command trains and evaluates a candidate and does not separately run the threshold tuner.

## Fixes verified

All DAG commands now use the mounted source and the SupplyPulse virtual environment. Weekly training also runs in the project directory. During execution, the first weekly attempt failed looking up distribution metadata for xgboost. The Linux environment supplies xgboost-cpu. The fix uses the alternate distribution name only when the standard package metadata is missing. Airflow's automatic retry succeeded and recorded XGBoost 3.2.0. Three regression tests cover standard, CPU-only and missing installations.

The manual advance task now exits unsuccessfully if the simulator returns an error instead of reporting an advance. This prevents a misleading success on an empty or unreachable database.

## Manual result and regression checks

Both simulation tasks succeeded. Inventory advanced from 31 October to 1 November 2026. A separate full consistency check confirmed that demand, features, supplier and stockpoint scores and forecasts matched the new date. Shipment scores also reached 1 November. All 82 stockpoints had scores. The snapshot retained 265 alerts and 2,588 evidence rows.

All four runs finished successfully with 20 successful task instances including the retried weekly task. The full local suite passed 357 tests with 55 warnings and 67.43% coverage. Ruff passed on the changed Python files.

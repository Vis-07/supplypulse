# SupplyPulse streaming assessment and plan

## Current system

The ERP generator builds synthetic orders, receipts, demand and inventory. The small restored portfolio also ships stored scores. PostgreSQL separates dwh facts, features and serving data. The daily Airflow DAG runs imports, quality gates, feature building, forecasting, scoring, alert generation and reporting. Training and evaluation run separately. FastAPI serves authenticated reads to Dash. Planner deliveries already lock the snapshot, update a stockpoint through api/deliveries._rescore and schedule risk/delivery_refresh for related suppliers, shipments, alerts and recovery. Models loads saved feature orders, calibration and champions. The app Docker image serves API, worker and dashboard. SQL bootstrap and Alembic currently end at 020. Tests include DB-backed planner, replay, API and simulation cases.

## Proposed integration

Use an optional Compose overlay with a dedicated demo database copy, KRaft broker and two long-running Python workers. Sample actual keys from that copy. Use four keyed topics and a quarantine topic. Make the worker the only simulator process and let authorized users change a persisted switch. Keep scheduled forecasting, model training and all DAGs separate.

Add docker-compose.kafka.yml, docker/Dockerfile.kafka, src/supplypulse/streaming modules for contracts, generation, transport, processing, telemetry and routes, a Dash panel, SQL 21 and Alembic 021 for control, heartbeats and an event ledger, tests and setup, architecture and verification notes. Modify risk/delivery_refresh.py to expose a common refresh, api/main.py for authenticated routes and fresh reads, dashboard/app.py for Data Health and README for discovery. Keep the default stack independent of Kafka.

## Risks and verification

An event must never update real ERP data. Restrict to an explicitly enabled isolated synthetic database. Keep wall time separate from the snapshot date. Serialize with delivery updates. Persist idempotency keys in the same transaction as effects. A crash before offset commit can replay messages. Check duplicates, malformed JSON, model and database failures, stale updates, bounded retry, DLT acknowledgement and consumer restart. Test against real Kafka and PostgreSQL, compare scores and alerts via API and browser, measure rates and lag, run existing pytest and lint, verify the ordinary stack separately. Preserve alert persistence rules even when a new warning is desirable for a demonstration.

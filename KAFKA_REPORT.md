# SupplyPulse Kafka implementation report

## What changed and how to check it

|Area|Files|Reason and verification|
|---|---|---|
|Optional infrastructure|New docker-compose.kafka.yml and docker/Dockerfile.kafka|One persistent KRaft broker from apache/kafka:3.9.1 and two services built from the existing API image. Only these workers install confluent-kafka 2.8.2. Check the broker and list topics using [setup](KAFKA_SETUP.md).|
|Messages and workers|New src/supplypulse/streaming/__init__.py, events.py, worker.py, transport.py and control.py|The simulator samples existing synthetic IDs, validates versioned JSON and publishes by entity. A group consumer processes messages and acknowledges successful database transactions or durable quarantine. Inspect worker logs and restart the consumer.|
|Database|New sql/21_streaming.sql and migrations/versions/021_streaming.py|The serving schema gains stream_control for run state, stream_workers for liveness and processed_events for deduplication, timing, payloads and score evidence. An event UUID primary key and recent and per-entity indexes support replay and inspection. No existing table columns changed. Check the ledger queries in [testing](KAFKA_TESTING.md).|
|Business rules|New streaming/processing.py. Modified src/supplypulse/features/build_features.py and src/supplypulse/risk/delivery_refresh.py|Extract shared rolling demand features and supplier, shipment and inventory refresh functions. Changes run inside the event transaction. Saved artifacts, feature ordering, calibration and alert thresholds stay in use. Compare stockpoint scores before and after the test count.|
|Access and operations|New streaming/api.py. Modified src/supplypulse/api/main.py|Authenticated GET /v1/streaming/status and /v1/streaming/metrics require lineage.read. POST /v1/streaming/simulator/start and /v1/streaming/simulator/stop require pipeline.manage. Requests change a database switch. The API bypasses its short local response cache in streaming mode so worker writes appear on the next read.|
|Dashboard|New src/supplypulse/dashboard/stream.py. Modified src/supplypulse/dashboard/app.py|Data Health shows simulated activity, worker health, lag, measurements, recent changes and alert links. Check the [captured planner view](docs/kafka-monitor.png).|
|Verification and teaching|New scripts/check_stream.py, tests/test_streaming.py, docs/kafka-monitor.png, KAFKA_IMPLEMENTATION_PLAN.md, KAFKA_SETUP.md, KAFKA_ARCHITECTURE.md, KAFKA_TESTING.md and this report. Modified README.md.|Use the [viva explanation](KAFKA_ARCHITECTURE.md) and [step-by-step exercise](KAFKA_TESTING.md).|

## Verification on 12 December 2026

* Final local regression run with database checks required passed 357 tests with 55 warnings. Coverage reached 67.43% against the 55% project gate. The separate security and outbox run passed 42 tests with 88.44% coverage against the 85% gate. Ruff passed. These are local results. No GitHub workflow was triggered.
* The initial planner copy failed two baseline checks because it contained recorded deliveries and a compact history. A legacy historical database copy also lacked required migration tables. The final suite used a separately regenerated small pipeline fixture with local indicator data. Public network requests stalled during initial preparation. Batch training for tests used temporary files. Existing shipped model files stayed unchanged.
* Fresh Alembic upgrade, jury restore, valve restore and portfolio expansion verified 61 scored suppliers and 64 scored stockpoints across nine warehouses. The original application ran separately without the Kafka overlay. Chrome loaded Overview and Data Health without the stream panel and the API returned disabled.
* Broker health, four input topics, quarantine, producer pause and resume, consumer restart, risk updates and replay were exercised locally. The first nine events processed without errors. A separate synthetic empty-shelf observation issued one alert after duplicate delivery. A deliberately invalid message was quarantined. See [timings and counts](KAFKA_TESTING.md).
* Chrome verified the planner monitoring page and the linked CX029 · W02 · Alert #1401 heading. The API returned an open case with score 80. Admin controls worked. Planner controls were hidden and a planner POST returned HTTP 403.
* The [Airflow execution check](AIRFLOW_VERIFICATION.md) verified three scheduled runs and the manual simulation on a separate synthetic database. All 20 tasks succeeded after one weekly retry. Database and model failure paths were exercised through test doubles. Broker failover and production load were not tested.

The final fixed-count run sent one shipment event for SH009033 and paused automatically. The closing check showed 11 simulator sends plus five direct valid test events, 16 handled, one deliberately invalid message, one new alert, zero send errors and zero lag.

## Boundaries

The running practice database uses a copy of the existing synthetic records. A real Kafka broker transports simulated changes within one snapshot day. The simulator can change that copy permanently. Pausing generation preserves those changes. No real supplier feed or sponsor pilot is connected. See [architecture](KAFKA_ARCHITECTURE.md) for delivery guarantees and the difference between batch and streaming work.

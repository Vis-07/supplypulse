# Streaming verification

Use the overlay shell from [setup](KAFKA_SETUP.md). Run only against a dedicated practice database. The smoke test posts synthetic changes.

## Reproduce a warning

1. Restore the expanded 61-supplier snapshot. Leave the generator paused. Check that the consumer is listening in Data Health.
2. Run `docker compose exec -T stream-consumer python scripts/check_stream.py`. It publishes shipment, supplier, demand and inventory messages and repeats the inventory message. It checks the four unique ledger entries, zero lag, updated shipment date and score, inventory, stockpoint risk and one same-day alert for CX029 at W02. Repeating the exercise can produce unchanged readings.
3. Open [Data Health](http://localhost:8050/app/health). Click the new alert number. Check the component, warehouse and score in Alerts & Actions. IDs depend on existing records. Check the same pair in Inventory & Demand. Refresh Overview before comparing.
4. A delayed shipment can change risk without generating a new alert. Inspect XSH000591 in the measured example. The same-day warning was triggered by the CX029 stock count, not by that shipment.

## Regression and failure checks

* In a prepared development environment, run `python -m pytest -q tests/test_streaming.py`. Unit tests use simulated broker acknowledgements, invalid JSON, bad schema, timeout, transient database failure, model failure, bounded retries, quarantine failure, duplicate replay and disabled API behavior. Kafka is optional for pytest.
* Use the populated CI fixture specified by .github/workflows/ci.yml and run `python -m pytest -q` with SUPPLYPULSE_REQUIRE_DB_TESTS=true. Use a separate checkout for CI training so the shipped valve predictor stays intact. Run `ruff check src tests scripts/check_stream.py`.
* For recovery, stop the consumer with `docker compose stop stream-consumer`, then start generation in Data Health. Allow two messages and pause. The simulator counter should advance while processed stays fixed. Run `docker compose start stream-consumer`. Wait for the processed count to catch up and lag to reach zero. Review `docker compose logs --tail 30 stream-consumer`.
* To deliberately test malformed input in this local exercise, run the following. This adds a visible failure record. The second command reads the first quarantined message.

```powershell
'{broken' | docker compose exec -T kafka /opt/kafka/bin/kafka-console-producer.sh --bootstrap-server kafka:29092 --topic inventory-events
docker compose exec -T kafka /opt/kafka/bin/kafka-console-consumer.sh --bootstrap-server kafka:29092 --topic supplypulse-dead-letter --from-beginning --max-messages 1 --timeout-ms 10000
```

In a real investigation, inspect the source coordinates and error, correct the input and revalidate it before republishing. Preserve the original event ID for a retry of the same business change. Do not automatically resubmit dead letters.

## Inspect results directly

```powershell
docker compose exec -T postgres psql -U supplypulse -d $env:POSTGRES_DB -c "SELECT topic,processing_status,count(*),round(avg(latency_ms)::numeric,1) AS ms,sum(alerts_generated) AS alerts FROM serving.processed_events GROUP BY 1,2"
docker compose exec -T postgres psql -U supplypulse -d $env:POSTGRES_DB -c "SELECT event_id,entity_id,event_timestamp,details FROM serving.processed_events ORDER BY processed_at DESC LIMIT 5"
docker compose exec -T kafka /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server kafka:29092 --describe --group supplypulse-synthetic-v1
```

Use the authenticated [API documentation](http://localhost:8000/docs) for status and metrics. Verify unauthenticated access is denied, planner requests to control the simulator are forbidden, and an admin can start and stop. The default app should report enabled=false and omit the panel.

## Measured local run

The first managed run delivered 9 events, 3 shipment changes and 2 each for inventory, demand and supplier. No failures. Consumer lag finished at 0. The 8 intervals between first and last generation covered 44.363 seconds, about 0.18 events/s. The 8 completion intervals covered 24.716 seconds, about 0.32 events/s while draining a backlog. Average handler time was 1037.8 ms, excluding queue wait and offset commit. This is a small recovery exercise. It does not measure capacity.

The first run created zero alerts. A separate inventory event 40f5aafc-81a2-488e-9e7e-1badafee5e9c produced alert #1401 exactly once despite being sent twice. An invalid message at inventory-events partition 0 offset 4 reached the dead-letter topic. The dashboard retains this intentional failure. Later direct smoke-test events are included in processed totals separately from managed simulator sends.

![Data Health showing the synthetic event monitor](docs/kafka-monitor.png)

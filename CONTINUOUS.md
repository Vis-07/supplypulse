# SupplyPulse with continuous updates

Use this workspace to demonstrate how a sale, receipt or delay changes a planner's decisions. The factory and its customers are simulated. The optional public data service makes real Internet requests. No company credentials, orders or sales are included.

## Intraday simulation

The interval sets how often the worker checks for work. It can skip a check when no operation qualifies. In real-time mode each component at each warehouse has its own daily allowance for extra sales, equal to 25% of typical daily demand rounded up. The worker spreads that allowance across the day in India using staggered times for individual units. Restarting or changing the polling rate preserves recorded sales. A late start can leave a backlog of eligible demand. Accelerated mode follows its simulated operating date without waiting on the wall clock.

A sale reduces available stock. Replenishment compares stock plus units on order with the higher of the configured reorder point and safety stock plus demand during supplier lead time. The worker checks for an existing order at that stockpoint on the same day. A simulated order can later dispatch. Each shipment has a daily chance of delay that does not increase with polling frequency. An eligible delayed shipment may regain one day without adding any inventory. Only physical receipts add stock. A partial receipt leaves the remaining units outstanding. In real-time mode the worker waits at least 30 minutes before following up on its own partial receipt or delay.

Open Data status to see the worker state. Admins can inspect the event log under Data Health. A daily sales limit stops additional sales for that scope while the worker still checks orders and shipments. The next operating day releases a new allowance. Priority alerts can remain unchanged while other components update.

## Reading live alerts and data status

The inbox opens on open cases. Select ALL to include acknowledged, snoozed and resolved records. An unassigned case is available for a planner to claim. The original alert stays in the history when the plan changes.

A high score can coexist with zero projected shortage. The 14-day plan uses current stock, average daily use and dated receipts. Compare actions also shows what would happen if all arrivals in that window slipped by seven days. This test leaves orders, commitments and scores unchanged. Paid actions need eligible quotes. A missing quote never counts as a free delivery.

In the real-time factory, Data status shows the fraction of stockpoints scored for the latest inventory day and the last recorded scoring time in India. Scheduled job counts reflect the latest result per job. A failed maritime refresh can leave older PortWatch observations visible while inventory scoring continues.

If PortWatch reports **Token required**, configure an authorized ArcGIS access token as `PORTWATCH_TOKEN` in the local, untracked environment used by Docker Compose. Recreate the `factory-scheduler` service with the same mode configuration. After the next maritime job, check the feed dates and job result. Never commit a token. The provider may publish observations after the operating day.

## Set up once

Use Docker Desktop with Linux containers. Prepare the local demo `.env` using [README steps 1 and 2](README.md). Use a new PowerShell window at the repository root. Keep the same Compose project name. Pause any previous simulator, let pending events finish and stop the other SupplyPulse app services before switching databases. The steps below assume the default database username.

Run these two commands **only for a new workspace**. If creation reports that the database exists, stop and confirm which database it is before proceeding. Never restore over existing records.

```powershell
docker compose up -d --wait postgres
docker compose exec -T postgres createdb -U supplypulse supplypulse_demo_streamconnected
```

### Settings for each session

```powershell
$env:POSTGRES_DB='supplypulse_demo_streamconnected'
$env:COMPOSE_FILE='docker-compose.yml;docker-compose.kafka.yml'
$env:COMPOSE_PROFILES='app,kafka,continuous,sales'
$env:STREAM_MODE='factory'
$env:CONTINUOUS_ENABLED='true'
$env:ERP_SALES='true'
$env:PUBLIC_SYNC='true'
$env:STREAM_INTERVAL='40'
$env:STREAM_COUNT='3'
$env:API_TOKEN=[Guid]::NewGuid().ToString('N')
docker compose config --quiet
```

The temporary service token is shared by the API and the synthetic sales client. Never publish it or save a resolved Compose configuration in Git. Use `PUBLIC_SYNC=false` to skip public downloads. Use only synthetic records here. The weather service receives rounded coordinates. The other requests use public location IDs, country codes and general search terms. No stock levels, prices paid or employee details are needed for those requests.

### Build and install

Stop on any failed command. Rebuild both groups after changing code. Run the migration after upgrading. Run the **last three commands only once** on the new database.

For an existing continuous workspace, start PostgreSQL with `docker compose up -d --wait postgres`, rebuild both service groups below and apply the upgrade through `028_factory_network`. Skip the restore and expansion scripts. Then follow **Start or resume**. The upgrade checks sourcing fractions, corrects matching October sample receipts and adds [synthetic network agreements](MODES.md#synthetic-network-assumptions). Keep the packaged snapshot mounted for the online migration.

```powershell
docker compose build api dashboard worker
docker compose build stream-producer stream-consumer
docker compose run --rm --no-deps api python -m alembic upgrade head
docker compose run --rm --no-deps api python scripts/restore_jury_demo.py
docker compose run --rm --no-deps api python scripts/restore_industry_case.py
docker compose run --rm --no-deps api python scripts/expand_synthetic_portfolio.py
```

## Start or resume

On subsequent visits repeat **Settings for each session**, then run the following commands. Use the same database and Kafka volume. Keep Airflow batch rebuilds separate from the running simulation.

```powershell
docker compose up -d --wait api dashboard worker stream-producer stream-consumer integrations synthetic-erp
docker compose ps
```

1. Open [SupplyPulse](http://localhost:8050/login) as administrator. Open **Data Health → Real-Time Event Monitoring**. Wait for the consumer to listen. In a separate browser profile sign in as a planner. Select a warehouse in **Overview**.
2. Click **Start simulator** as administrator. Each factory event advances all nine warehouses by one simulated day. The first day starts from 31 October 2026. The [factory rules](KAFKA_SETUP.md#what-a-day-means) calculate deliveries, daily usage, remaining stock and replenishment orders.
3. A separate synthetic ERP service reads a sales plan over HTTP. It submits an additional one to three units of demand for one stockpoint per warehouse. It retries the same reference if interrupted. The next factory day waits for this batch. Check **Data Health → Automatic file imports and ERP sales** for the matching date. Stock movements in the factory log describe the factory step before the separate sales batch.
4. Compare **Inventory & Demand**, **Orders**, **Shipments**, **Suppliers**, **Alerts & Actions** and **Executive Scorecard**. Run **Scenario Lab** once to see the comparison refresh with the latest data. Critical alert numbers in the top bar open the case. Use **Inspect earlier stock and risk scores** with a date such as `2026-10-31` and optional warehouse ID `W02`. This read-only table leaves the current operating date unchanged.
5. Open a planner proposal and have a manager review it in a separate session. Viewers can observe permitted pages. Only an administrator can start or stop the simulator. A resolved case can leave a high-risk stockpoint until the stock or supply situation changes. Use **Record delivery** for physical receipts.

### What updates during the day

* A recorded delivery, sale or accepted ERP import recalculates the operating day's scores, forecasts and alert rules across the portfolio. A shared database lock keeps these changes in order with the daily factory event. If scoring fails, the transaction rolls back. Earlier dates and the evidence saved when an alert opened remain available.
* The factory still recalculates the portfolio each new day. Both paths use the selected trained models for predictions. Training and promotion have their own schedule. The executive briefing uses local calculations and waits for a pending synthetic sales batch to complete.
* PostgreSQL signals the dashboard after a change commits. Each signed-in tab receives a small refresh signal over Server-Sent Events and requests its permitted data. Look for **Live updates connected**. Backup checks run every six seconds, with separate timers for Overview and the stream monitor. A reverse proxy should allow streaming responses on `/live/events` without buffering.
* Keep typing while the dashboard updates. Open receipt quantities, unchanged alert forms, report filters and unrelated employee edits stay in place. Review the current date, order and outstanding balance before saving a receipt. Changing the stockpoint, closing the order or saving a receipt can reset its editor. A different alert or a changed proposal revision can replace its form. A status change such as resolving a case updates the alert list. Stock, risk and exposure still depend on the physical inventory and other scoring inputs.

See the [same-day and daily verification results](docs/LIVE_UPDATES_2026-12-14.md) for examples and timing.

The example pauses after three events. For indefinite operation set `$env:STREAM_COUNT='0'`, run `docker compose up -d stream-producer` while paused, then click **Start simulator**. If a day is waiting for sales, keep the sales service running until it completes. Stop the simulator and wait for zero lag and no pending sales before manual tests.

## Imports and sales

Use **Warehouse imports** for a manual preview. To import automatically, place a complete UTF-8 CSV or single-sheet XLSX in `data/erp/live` (or the `live` folder under `ERP_DROP_DIR`). Write to a temporary file first, then rename it. The worker scans every 10 seconds and waits until the file is at least three seconds old. Use at most 5,000 rows, 80 workbook columns, plain values and a 2 MB file. Use the current operating date for stock and demand. Use the warehouse templates for required columns.

| Example filename | Meaning |
| --- | --- |
| inventory_count.xlsx | Stock balance at an existing component and warehouse |
| demand_daily.csv | Daily demand total |
| suppliers_update.csv | Supplier master records |
| orders_daily.csv | Purchase orders with existing supplier, component and warehouse IDs |
| shipments_daily.xlsx | Shipment records linked to existing orders |

Example for a paused workspace on 1 November. Replace the date with the one in the top bar.

```csv
date,warehouse_id,component_id,on_hand,safety_stock
2026-11-01,W02,C167,8,29
```

Files are snapshots. An inventory total replaces the previous balance. A shipment row alone does not credit stock. Send reconciled balances with imported shipment data or use **Record delivery** to update the order, shipment and balance together. Avoid recording the same arrival twice. Separate files commit separately. Correct a rejected file and save the changed contents. A renamed identical file will be skipped. The worker keeps a record of processed file hashes. Move processed files outside the folder to reduce scan time.

The [API documentation](http://localhost:8000/docs) shows the request formats. Use a bearer token from `POST /v1/auth/login` for an account with `erp.ingest`. Send an array of flat records to `POST /v1/ingest/erp/inventory` or replace the last path segment with another record type. Read `GET /v1/continuous/status` for the current day. For incremental sales use `POST /v1/continuous/sales` with a unique reference. The prefix `sales-` is reserved for the automatic client.

```json
{"reference":"shop-001","date":"2026-11-01","items":[{"warehouse_id":"W02","component_id":"C167","units":2}]}
```

This adds two units to demand and reduces eight on hand to six. Stock cannot fall below zero. The reply includes unmet demand. Repeating the same reference and payload returns a duplicate response. Changing the quantities under that reference returns a conflict. Failed validation rolls the batch back. Successful imports and sales recalculate the current day's scores, forecasts and alert rules within the transaction. Earlier days stay available.

## Public sources and model checks

**Data Health** distinguishes last attempt, last success, observation date and earliest use. A failed request preserves the last download and reports the error. The worker checks each source every six hours and retries errors after 30 minutes. An observation first downloaded in December cannot affect an October score. The integration worker applies eligible observations on the current simulated day, including while the factory is paused. It also checks for missed signals about every two seconds. The daily transition picks up observations that become eligible on the new date. News provides context only. Older public records can expire if the simulation outruns the real calendar. Data Health also displays the earliest date, latest date and archived observation count by source. The archive requests up to 30 past days of weather and port activity, 24 months of commodity prices and pressure readings, and 10 available LPI readings per country. News is limited to recent headlines. The provider can return fewer observations. The archive records first retrieval and retains distinct revisions. Only the latest observations enter the live feed. Archived data cannot retroactively change a past score.

| Source | Purpose | Maximum observation age in days |
| --- | --- | ---: |
| Open-Meteo | Previous day's weather at mapped locations | 3 |
| IMF PortWatch ports and chokepoints | Vessel activity compared with historical activity | 14 |
| World Bank Logistics Performance Index | Country context | 1,826 |
| New York Fed GSCPI | Monthly supply pressure | 65 |
| World Bank Pink Sheet | Copper, aluminium and Brent oil context | 65 |
| Google News RSS | Links for investigation only | 7 |

Each model uses its own configured inputs. A successful download alone does not imply the score changed. S-VALVE uses an approximate Shanghai city location for the synthetic supplier. Migration 023 fills this location only for the original case with both coordinates missing. Data Health reports how many suppliers and warehouses were in the last weather download. The dated observations can expire as simulated time moves ahead.

**Model Validation** checks completed 14-day outcomes. Where the original training reference is unavailable, the drift check compares the latest 30 days with the previous 30. After 21 factory days the worker tries to train a logistic regression stockout candidate, with a minimum 14-day interval between successful candidates. Training needs at least 500 complete examples and both outcomes. A 14-day gap separates training from the 14-day test period with at least 50 examples. Lower Brier score means less probability error. The comparison uses synthetic historical and simulated records. Automatic selection runs in the continuous practice database for stockout, supplier disruption and shipment delay. The candidate must beat both the packaged and the active models on the same later rows by at least 0.001 in Brier error, with at least ten positive and ten negative outcomes. If it fails this test and the packaged model beats the active one by at least 0.001, the system returns to the packaged model. Otherwise it keeps the active model. These thresholds are engineering defaults for synthetic data. They have not been validated for an employer.

Model Validation shows the decision, effective day, reason and model actually serving the current scores. A change takes effect on the first new operating day after evaluation finishes. The training history stores the coefficients and feature order. Scores retain their model version. The original model files remain intact. Stop all workers before upgrading the stack to avoid different processes applying different selection rules. Rebuild the application and both Kafka images, run the migration and restart all services together.

Supplier and shipment decisions are independent. Every 14 simulated days after day 21 the worker compares a candidate with both alternatives under the same improvement rule. Both training and test samples need at least ten examples of each class, with 500 total training cases and 50 test cases at minimum. Insufficient outcomes keep the current version. The dashboard reports the decision separately from what is serving today.

- The supplier target needs two or more arrivals in the following 14 days. At least 40% must be ten or more days late for a positive label. The worker leaves a 14-day gap before the 14-day test period.
- The shipment target is a delay of at least three days. The worker uses one first-scored observation per completed shipment, excludes changed schedules and allows 30 days for outcomes before comparing a 28-day window. Training journeys must have ended before the test period. Shipments still open at evaluation are excluded. Long journeys can therefore be underrepresented.

### Extend public history

Run this optional import in the configured continuous workspace with internet access. It sends synthetic location coordinates and maritime identifiers to public providers. It runs separately from the normal refresh schedule.

```powershell
docker compose exec -T integrations python scripts/backfill_public.py
```

It requests up to 90 days of weather and PortWatch activity and 120 monthly readings for supply pressure and each commodity. World Bank LPI stays on its existing survey schedule. The news feed only provides recent headlines. The script reports inserted versions per source and exits with an error if any source fails. Rerun after a provider recovers. A successful repeat adds zero rows for unchanged observations. A provider can return fewer days than requested.

In **Data Health → Public observation history**, check the date range and observations for each source. A correction to the same entity and date adds a revision. The first download time is retained. Historical imports leave the live feed, operating date and scores unchanged.

## Check supplier selection

```powershell
docker compose exec -T integrations python scripts/validate_supplier_selection.py
```

This controlled exercise generates 260 days of delivery history for 61 synthetic suppliers using seed 37. It compares the packaged predictor with a trained candidate, applies a future effective date and checks a forced rollback. It discards the database transaction at the end. Use the [verification record](KAFKA_TESTING.md) to interpret the output.

## Repeat the checks

Use a fresh dedicated practice workspace. Set `STREAM_COUNT=0`, run the connected services and start the simulator. Leave the file drop empty and avoid editing inventory during the run. Pause after the desired period. Wait for zero lag, the last sales batch and the briefing. The first argument below is the **first simulated day included**. Change it for an existing workspace.

```powershell
docker compose exec -T integrations python scripts/check_continuous_history.py 2026-11-01
docker compose exec -T integrations python scripts/check_continuous_load.py --target http://api:8000 --clients 24 --rounds 50
```

The first command checks daily balances, scores, sales and the latest briefing. The second signs in with local test accounts and issues concurrent reads. Use it only on an isolated test system.

For a real-time 24-hour test set `STREAM_COUNT=145` and `STREAM_INTERVAL=600` before starting the services. Start the simulator once. Within the first minute, run the observer below and leave Docker and the host awake. Use the date of the first processed event in the last command. The monitor checks HTTP responses, database access, sales, worker heartbeats and consumer lag. Its probes are separate from the signed-in browser checks. Interrupted runs require investigation.

```powershell
docker compose exec -T api python scripts/observe_factory.py --hours 24 | Set-Content -Encoding utf8 scratch/observations.jsonl
docker compose cp scratch/observations.jsonl api:/tmp/observations.jsonl
docker compose exec -T api python scripts/check_factory_uptime.py /tmp/observations.jsonl 2026-11-01
```

For the role test install Playwright for Node and Google Chrome. In an isolated running factory with at least one day processed, set `PUBLIC_BASE_URL` to the local dashboard origin and set the four local fixture passwords in `TEST_ADMIN_PASSWORD`, `TEST_MANAGER_PASSWORD`, `TEST_PLANNER_PASSWORD` and `TEST_VIEWER_PASSWORD`. Run `node scripts/check_continuous_roles.cjs` from the repository root. It exercises sign-in, navigation, model monitoring, the public archive, exports, the administrator briefing job and logout. The job writes a briefing. Keep test passwords out of Git.

For the larger test, use a separate fresh copy named with the prefix `supplypulse_demo_streamscale`. After the three restore steps and before starting the simulator, run `docker compose run --rm --no-deps api python scripts/scale_factory.py`. It inserts 32 synthetic copies of the suppliers, components, orders, shipments, latest inventory and 28 days of demand, keeping the original nine warehouses. The script is for testing database writes, scoring, briefing and dashboard reads. Historical scores, alerts and weather observations are not replicated. Do not use these duplicated records for accuracy claims.

## Troubleshooting and shutdown

```powershell
docker compose logs --tail 50 integrations synthetic-erp stream-producer stream-consumer api
docker compose run --rm --no-deps api python scripts/benchmark_continuous.py
```

The benchmark repeats feature rows to time in-memory risk scoring. It excludes file ingestion, database writes, network traffic and browser load. It does not establish production capacity. If the sales client cannot sign in, recreate it and the API together with the same session settings. If data stops advancing, check the admin switch, event count, broker lag, pending sales, delivery jobs and consumer logs before restarting.

Pause in Data Health, wait for the last batch to finish, then stop these services in the same shell.

```powershell
docker compose stop stream-producer stream-consumer synthetic-erp integrations kafka dashboard api worker
```

Close this PowerShell window to clear the overrides. In a new window use the normal README start command to return to the original database. Keep all volumes. This local configuration uses demo sign-in and single-node Kafka. Keep it on the laptop.

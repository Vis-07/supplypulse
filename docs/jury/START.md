# Start the SupplyPulse jury demo

Extract the clean submission ZIP and open PowerShell in its `supplypulse` directory, alongside `docker-compose.yml`. Use **one** of the two startup paths below. Both restore the 31 October 2026 operating snapshot, then build the valve case for the jury. The base snapshot contains 6,341 synthetic records across 20 tables for five components. The valve becomes the sixth component. [Packaged base snapshot](../../data/sample/jury_2026-10-31.json.gz)

Start with the [single-source valve case](../INDUSTRY_CASE.md). The second restore command below creates its synthetic ERP history, scores it and records its alert and public Suez evidence. Both restores run locally. For the raw-data reconstruction or the independent seller holdout, see the [input guide](../RAW_DATA.md).

## Docker Desktop

Use Docker Compose v2 on a fresh local installation. The default Compose file uses fixed container names and binds the dashboard to port 8050. If that stack is already serving another database, use the local Python path with a separate database and ports. Build the image before going offline.

1. Create local configuration in the freshly extracted folder. These commands stop if a local configuration already exists. For an existing setup, use its configuration and verified database instead.

   ```powershell
   if (Test-Path -LiteralPath .env) { throw "Existing .env found. Use a fresh extracted folder for this first-time setup." }
   (Get-Content -LiteralPath .env.example) -replace '^POSTGRES_DB=.*','POSTGRES_DB=supplypulse_demo_jury' -replace '^POSTGRES_PORT=.*','POSTGRES_PORT=55432' -replace '^ALLOW_DEMO_AUTH=.*','ALLOW_DEMO_AUTH=true' | Set-Content -Encoding ascii -LiteralPath .env
   ```

2. Build and initialize once. Use a fresh Compose project volume. Stop at the first failing command. The restore requires an empty, migrated database with a name beginning `supplypulse_demo_`.

   ```powershell
   docker compose -p supplypulse_jury --profile app build api dashboard
   docker compose -p supplypulse_jury up -d --wait postgres
   docker compose -p supplypulse_jury --profile app run --rm --no-deps api python -m alembic upgrade head
   docker compose -p supplypulse_jury --profile app run --rm --no-deps api python scripts/restore_jury_demo.py
   docker compose -p supplypulse_jury --profile app run --rm --no-deps api python scripts/restore_industry_case.py
   docker compose -p supplypulse_jury --profile app up -d api dashboard
   docker compose -p supplypulse_jury --profile app ps
   ```

   The restore should print `Loaded 6,341 synthetic case and supporting rows.` The host PostgreSQL port is 55432; both application containers connect to `postgres:5432` on their internal network. API startup seeds the local employee directory when it is empty.

3. For later sessions on the same volume, run only `docker compose -p supplypulse_jury --profile app up -d api dashboard`. Keep the volume so the demo records and any rehearsed decisions persist. Sign in at [localhost:8050/login](http://localhost:8050/login).

## What the reviewer is seeing

The operating records are team-generated. The public Suez traffic observation has its own source and date in the valve alert. The news classifier is evaluated against a fixed collection of labeled headlines. The executive briefing can be generated locally from database facts with the template engine. The Power BI JSON download on Data Health contains reporting tables for use in Power BI Desktop. The interactive application uses Plotly Dash.

On a Docker installation, open `http://localhost:8050/login` when `PUBLIC_BASE_URL` is `http://localhost:8050`. For the native setup below, use its configured address on port 8051. Use the same browser origin for sign-in and dashboard actions.

## Local Python with existing PostgreSQL

Use Python 3.11 and a running local PostgreSQL 15 installation. The following example assumes a local database owner named `supplypulse` with permission to create a database. Choose an available PostgreSQL port and unused API/dashboard ports. Use this path for the verified laptop layout with PostgreSQL on 55432, API on 8001 and Dash on 8051.

1. From a fresh extraction, create the virtual environment and install the project while online.

   ```powershell
   py -3.11 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -e .
   ```

2. Create a local `.env` from `.env.example`. Set the values below, including the database owner's actual password in `POSTGRES_PASSWORD`. All three terminals should use the same extracted folder. Keep `.env` local.

   ```dotenv
   ENVIRONMENT=demo
   ALLOW_DEMO_AUTH=true
   POSTGRES_HOST=127.0.0.1
   POSTGRES_PORT=55432
   POSTGRES_USER=supplypulse
   POSTGRES_DB=supplypulse_demo_jury
   API_BASE_URL=http://127.0.0.1:8001
   DASHBOARD_HOST=127.0.0.1
   DASHBOARD_PORT=8051
   PUBLIC_BASE_URL=http://127.0.0.1:8051
   ```

3. Create the new database once using the PostgreSQL client tools and apply the schema. On the previously restored jury instance, use its existing database name and skip creation, migrations already applied, and snapshot restore.

   ```powershell
   createdb -h 127.0.0.1 -p 55432 -U supplypulse -W supplypulse_demo_jury
   .\.venv\Scripts\python.exe -m alembic upgrade head
   .\.venv\Scripts\python.exe scripts/restore_jury_demo.py
   .\.venv\Scripts\python.exe scripts/restore_industry_case.py
   ```

4. In one terminal start the API. In a second terminal in the same directory start Dash. Use the URL below so the login origin matches the configured public URL.

   ```powershell
   .\.venv\Scripts\python.exe -m uvicorn supplypulse.api.main:app --host 127.0.0.1 --port 8001
   ```

   ```powershell
   .\.venv\Scripts\python.exe -m supplypulse.dashboard.app
   ```

   Open [127.0.0.1:8051/login](http://127.0.0.1:8051/login). To process jobs submitted from Data Health, also run the following command in a third terminal with the same database settings. Docker Compose starts this worker with the API.

   ```powershell
   .\.venv\Scripts\python.exe -m supplypulse.jobs
   ```

## Sign in and verify the case

The valve case builder prints an `alert_url` for **C-VALVE** at **W-CASE**. Sign in as a planner and open that path on the dashboard. Follow PO-VALVE-100 through the daily score history, the alert timeline and Scenario Lab. A second run of the valve builder can reopen the same case without resetting its decisions. For an existing restored demo database, apply pending migrations and run just the valve builder. [Presenter walkthrough](../DEMO_SCRIPT.md#opening-demonstration)

### Historical case 1355

Use `planner@supplypulse.io` with the Planner password in the sign-in page's local demo credentials drawer. The setting `ALLOW_DEMO_AUTH=true` exposes that drawer for this demonstration. After login, open `/app/alerts?alert_id=1355` on the same origin. Verify C246 at W01, supplier S044, risk score 68.2/100 and historical modeled exposure of INR 715,520.86. The served inventory probability is 57.4%. The archived action comparison uses its own 55.4% baseline. The input snapshot carries no employee passwords or live sessions. The script, presentation and PDF work as local backup material. [Presenter script](../DEMO_SCRIPT.md) · [PowerPoint](SupplyPulse_Jury.pptx) · [PDF](SupplyPulse_Jury.pdf)

The [pipeline receipt](pipeline_receipt.json) records the separate full synthetic pipeline run on 10 November 2026. It covers 205,380 scored stockpoint rows and 513 shipments. The compact jury database supports investigation and simulation of selected records. Training, raw public-feed downloads and the full pipeline belong to a separate reconstruction. The historical snapshot does not establish current source freshness or deployment acceptance.

## Demonstrate the purchase-order warning

After restoring the jury snapshot, run the following in the same Python environment and database. For Compose, prefix the command with `docker compose -p supplypulse_jury --profile app run --rm --no-deps api`.

```powershell
python scripts/order_warning_pilot.py record --warehouse W01 --start 2026-10-31 --end 2026-10-31 --buyer "Jury buyer"
```

Open **Alerts**, choose **Order · shadow**, and select **PO009861**. On 31 October the rule projected that W01 would need four units of C246 from that order by 3 November. Its planned arrival was too late. The inbox gives 2 November as the action date, allowing one day to arrange supply. The score describes the fraction of the required units that lack a timely receipt.

Select an investigation outcome, enter a review note and save it. Refresh the case and open **Decision history**. Rerunning the command returns `already recorded` and preserves the case and its review. The result uses the compact synthetic fixture. [Later-period evaluation](../ORDER_WARNINGS.md) · [Warehouse pilot procedure](../WAREHOUSE_ERP_PILOT.md)

## Offline presentation assets

Play the [56-second valve walkthrough](Valve_Walkthrough.mp4) for a recording of the actual dashboard screens. It covers daily scores, the alert, public Suez evidence, timely and late backups, the planner's review and the Olist seller comparison. The [historical C246 walkthrough](SupplyPulse_Walkthrough.mp4), [action table](screens/05-actions.png) and [decision-history screenshot](screens/09-decision.png) accompany the archived financial example on slide 14.

The dashboard serves its world map from the bundle. Map geometry comes from the Natural Earth version of [Plotly's published map asset](https://cdn.plot.ly/world_110m.json). [Natural Earth terms](https://www.naturalearthdata.com/about/terms-of-use/)

For an on-site run, open the [timed script and rehearsal record](../DEMO_SCRIPT.md#rehearsal-record). Check the action table and alert evidence from the back of the room, and practice switching to the offline decision entry at your presentation zoom.

The packaged case starts open. The local rehearsal database retains the planner's acknowledgment so the team can show its history. Starting with a new database and the packaged snapshot restores the original case.

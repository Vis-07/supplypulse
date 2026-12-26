# SupplyPulse operating modes

The local, three-database installation opens at http://localhost:8050/login. To launch it from the repository root after provisioning, start Docker Desktop and run `./scripts/start_modes.ps1`. This launcher selects Real-time. Ordinary container restarts preserve the last selection. The older single-workspace Compose and Airflow setups remain separate.

## Changing workspaces

Sign in as an administrator and open Data Health → Operating mode. Select a workspace and choose Switch workspace. This changes the installation for everyone. Save forms and allow running work to finish first. Services reconnect and sign-in is required again. If the browser was already on the site before installation, refresh it once. Accounts, access requests, actions and edits are local to each database. The seeded demo users exist in each. Changes to an account in one demo do not change the other copies.

* Real-time follows Asia/Kolkata. Airflow checks every five minutes and processes missing days one at a time in order. The stock date displayed is the latest committed day. The factory uses synthetic company records. Actual receipts and sales submitted to the application update the same-day calculations. Public feeds follow provider availability and their own polling schedule. The ERP file drop runs only while this workspace is selected. Airflow continues to maintain the real-time database in the background.
* Historical starts on 31 October 2026 and never advances automatically. A manually recorded change stays in this database. The untouched seed remains separate.
* Simulation uses the original factory by default. Change the seconds per day, apply, then start. Processing can take longer than the requested interval. Stop the simulator before switching and wait for pending events and sales to finish. Reset creates a fresh database from the seed with a unique Kafka topic. Open original simulation returns to the preserved original database. Old copies remain on disk, so each reset consumes additional space. Only the current copy and original are selectable in the UI.

Each signed-in page shows its operating date and last recorded change in IST. A simulated operating date may differ from the real time of the last database change.

## New installation only

Use a local Docker PostgreSQL demo instance with the default supplypulse role and the images built per CONTINUOUS.md. Do not run these database creation steps again on an installed system. The original simulation must be paused. Keep an independent pg_dump backup. Do not share these local demo credentials or the database creation role with production services.

1. Follow CONTINUOUS.md for a new or existing expanded `supplypulse_demo_streamconnected` database. Use migrations through 028 or later.
2. Repeat the **new database** instructions in CONTINUOUS.md with the name `supplypulse_demo_streamseed_v1` instead. Run migrations, both restore scripts and portfolio expansion only in this empty seed. Do not start any services against the seed. Disconnect from it before cloning.
3. Run the following commands once, stopping if any creation fails. An existing name is a reason to inspect the installation before continuing.

```powershell
docker exec supplypulse-postgres createdb -U supplypulse -T supplypulse_demo_streamseed_v1 supplypulse_demo_streamhistory
docker exec supplypulse-postgres createdb -U supplypulse -T supplypulse_demo_streamseed_v1 supplypulse_demo_streamlive
docker exec supplypulse-postgres createdb -U supplypulse supplypulse_modes
./scripts/start_modes.ps1
```

The small supplypulse_modes database stores the shared selection, speed and revision. The app uses a read-only source mount. Rebuild images after dependency changes. Do not run a second producer against these databases.

## Intraday operations

In Data Health → Operating mode, admins choose a warehouse or the entire portfolio, then start or pause the Kafka events. Settings are local to each workspace and initially paused on new installations. The accelerated simulation also needs its day clock running. Historical mode has no automatic operations.

A timer checks for eligible work every 30, 60 or 300 seconds. Light, normal and busy request 1, 2 or 4 extra units. Each stockpoint can sell at most one quarter of its usual daily use in extra units, rounded up. This is additional demand on top of the daily factory plan. A timer tick can be idle. A disruption attempts to delay a nearby delivery. For other selected shipments the on-time percentage controls whether a delay is simulated. No delivery is recorded before its due date. Low stock can generate a purchase order when on-hand plus on-order units fall to the safety buffer and there is no order today. A dispatch can then create the shipment. All business records are synthetic.

Kafka carries a durable event ID. The worker checks the operating date, warehouse, latest order and processing state under the same database lock as other changes. Only completed transactions publish results. Admins can retry a failed ID in the same scope and day. An old or already-applied command cannot be applied twice. Pausing cancels queued commands and lets an in-progress transaction finish. The operation log refreshes every eight seconds.

The dedicated Airflow scheduler uses its own metadata database and only docker/mode_dags. It checks quality hourly, weather every three hours, news every six hours, maritime activity daily and economic sources weekly. The daily rollover generates scores and forecasts, followed by daily monitoring, a weekly training eligibility check, a monthly summary and a nightly pg_dump of the real-time workspace. The factory-archives volume retains seven archives. The archive directory check does not replace a recovery drill. If IMF requires authorization, supply an authorized PORTWATCH_TOKEN to the launcher via the environment. Keep credentials out of version control. Failed downloads leave stored observations intact.

## Case follow-up

The Updates bell refreshes every ten seconds. Planners see cases they own, submitted proposals on or recorded commitments for. Managers and administrators can review cases across the portfolio. Viewers can read operational updates but cannot change cases. Marking a page as read changes only the signed-in person's notices. Open a notice to inspect the case and recent evidence.

The live recalculation checks component and supplier cases in open, acknowledged and snoozed states. A score change is reported at one decimal place. The recovery rule requires two consecutive scored days after issue below the configured threshold. Repeated events within a single day do not count as additional days. Late same-day changes that invalidate an automatic recovery reopen the case. A manual close is preserved. A later qualifying episode gets a new alert linked to the former case and retains the previous owner when available. Supplier, component and warehouse identifiers determine the scope. A recovery notice lists relevant recent deliveries as evidence, without claiming that those deliveries were the only cause.

Commitments use cumulative posted receipts for the exact purchase order through the operating day. An arrival on the due date counts as on time. After the deadline an incomplete delivery is overdue, and no delivery means a missed commitment. New receipts can still complete a late promise. An unknown quantity needs confirmation. A promise is a planning assumption and does not add physical stock.

Live estimates use the latest available stock, receipts, probability and valid quotes. An existing submitted revision stays immutable. Managers can reject an outdated revision and request a replacement. The server blocks approval of a closed case or a changed proposal, even if a browser still has old figures. No automatic recovery executes, cancels or marks a previously approved purchase complete.

## Synthetic quotations in Alerts & Actions

In the real-time synthetic factory and accelerated simulation, open a component alert and expand **Compare actions → Synthetic quotations**. The training offers expire at the end of the operating date. The business events service builds them at startup and the alert refresh rebuilds them from dated stock and receipts. The reserved `SIMQ-` prefix separates them from manually entered offers. Historical mode and ERP pilot warehouses do not generate these offers.

| Option | Arrival | Fixed fee | Additional cost per unit | Quantity limit |
| --- | --- | --- | --- | --- |
| Air freight | Next day | ₹2,000 | 18% of unit cost | Outstanding quantity on an identifiable later receipt |
| Backup | 2–4 days | ₹1,200 | 12% of unit cost | Qualified synthetic agreement capacity shared across destinations |
| Warehouse transfer | One day plus one per full 1,500 km | ₹500 plus ₹1 per km | 2.5% of unit cost | Whole units above donor safety stock and three days of usage, less reservations |

The minimum premium is ₹1 per unit. Distances use the great-circle distance between warehouse coordinates, rounded to the nearest kilometre. All prices, qualifications, travel times and capacities are synthetic. No backup offer appears without a matching valid agreement.

The quotation list shows potential supply. A paid proposal requires a shortage, confirmed receipt inputs, timely arrival and a reduction in missed demand. An early shipment can move the shortage to another day without reducing it. In that case the option is excluded. If the plan already covers demand, monitoring remains available.

Manager approval of a simulated standby or transfer option reserves the shared units. Assign the action and choose **Executing** with a workflow reference before the operating date changes. Otherwise the hold expires. A planner can cancel before dispatch. At the next factory tick, the system checks availability again. Blocked actions move no goods. A transfer leaves donor stock once and enters destination stock on its ETA. A standby purchase generates a factory order and shipment that can arrive late. Only received movements can be verified. Air freight remains a planning comparison. No action sends an external order.

## Synthetic network assumptions

The October expansion seeds 53 regular component contracts and 36 standby agreements for criticality A and B parts with same-category tier-one alternatives. Standby qualification is a scenario assumption. Regular sourcing shares, supplier counts and historical purchases stay unchanged. Daily capacity is per supplier and part across warehouses, initially 14 days of baseline usage rounded up for normal production and half that quantity rounded down for standby. Agreements run through 31 October 2031. Renew them before simulating beyond that date. Standard daily orders of at least 250 units split into two shipment lots with promises two days apart.

Twelve regional stocking routes start inactive. Once the source can spare seven days of the new site's usage while keeping safety stock plus three days of existing usage, the factory reallocates those units at the opening of a day. It moves one quarter of the previous site's usage to the new location and divides its reorder and safety levels. This initial redistribution happens within a single daily step. Later planner transfers use distance-based transit. The factory activity table shows net transfers and deferred procurement units.

## Repeatable checks

Run `python -m pytest -q tests/test_workspace_modes.py tests/test_streaming.py tests/test_live_page_updates.py`. With Chrome, Node and Playwright available, run `node scripts/check_workspace_modes.cjs real` on the local demo. Repeat with history and simulation after switching from Data Health. Pause the simulator for consistent counts. This test uses the four standard synthetic accounts and expects the expanded nine-warehouse portfolio. It visits each role’s navigation and checks filtered warehouse results against the API. It does not submit purchases, approve proposals or change dates.

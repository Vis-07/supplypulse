# SupplyPulse data and business logic audit

**First fix** — Correct the supplier dashboard's daily sourced value. The valve example displays a value 100 times too high under the audited calculation. Keep the existing transaction history. No evidence from the checks below warrants wholesale deduplication.

## Evidence and limits

Read-only inspection of three PostgreSQL archives dated 15 December 2026, packaged examples, local public inputs and current application code. Docker's Linux engine was unavailable and no local PostgreSQL listener was visible on configured port 15432. No database was restored, started or changed. The archives were decoded in memory from their compressed COPY blocks with row-width checks. Results describe those snapshots. Later changes, active simulation selection, current dashboard rendering, live integrations, broker replay and production readiness remain unverified.

| Workspace | File in scratch | SHA-256 prefix | Last inventory date | Orders | Shipments | Rows each for inventory and demand |
|---|---|---|---|---:|---:|---:|
| Historical | pre-events-history-20261215185154.dump | 02c8115451b0 | 2026-10-31 | 811 | 811 | 13,676 |
| Real-time | pre-events-live-20261215185152.dump | 15d95ab53132 | 2026-12-15 | 1,137 | 1,144 | 16,556 |
| Original simulation database | pre-events-connected-20261215185155.dump | 6ddfb4a42594 | 2027-09-28 simulated | 3,742 | 3,751 | 34,924 |

The workspaces share synthetic starting history. Count repeated findings once when planning fixes. Keep workspace identifiers when combining exports. The sample portfolio ZIP alone omits the base case and valve.

## Findings in repair order

### 1. High — Inconsistent sourcing units distort money values

Every archive contains 61 sourcing links. Three use 1, two use 0.836, two use 0.164 and 54 use 100. The latter are the 53 expansion components plus C-VALVE. The [ERP importer](../src/supplypulse/ingestion/master_data.py#L44) converts percentages to fractions. The [expansion](../scripts/expand_synthetic_portfolio.py#L42) and [valve fixture](../src/supplypulse/data_gen/industry_case.py#L40) supply 100 directly. The expansion loader copies the packaged CSV into the database.

The [graph](../src/supplypulse/risk/graph.py#L58) multiplies usage by unit cost and the stored share. The [supplier dashboard](../src/supplypulse/dashboard/app.py#L1755) displays that result as Daily sourced value. For the valve, 10 units/day × ₹100 × 100 gives ₹100,000/day. Full sourcing should yield ₹1,000/day. This is a code and data reproduction, not a browser observation. It does not establish a 100-fold error in normalized risk scores.

**Acceptance test** — Store fractions consistently. Correct both seed paths, archive and checksum handling. Migrate only confirmed affected rows with a reversible change. Enforce positive shares up to 1 and check totals per active component within rounding tolerance. Reimport twice and verify the valve stays at ₹1,000 and the 0.836/0.164 pair remains unchanged.

### 2. High — Backup qualification is unproven

57 of 59 components have one mapped supplier. Only C168 and C226 have two. Of 61 links, 60 reference a supplier with a named backup. All 60 backup IDs exist, but none has a sourcing mapping for the same component. The [graph flag](../src/supplypulse/risk/graph.py#L55) checks for a name alone. [Practice quotes](../src/supplypulse/streaming/quotes.py#L50) can also use a simulated reserve. Neither establishes qualification. Only three parts span warehouses, two across three sites and one across two. The other 56 have no second stocked location in the snapshot.

**Acceptance test** — Show named candidates separately from qualified sources. Require matching component, valid agreement, available capacity and feasible arrival before presenting a confirmed option. For transfers, check donor stock after commitments and safety stock. Preserve clear simulation labels.

### 3. High — Shipment detail cannot independently prove all receipts

Each archive contains the same 182 arrived lots without recorded received quantity. Shipped quantity is blank on 198 historical lots and 182 in each later archive. Using only explicit lot quantities leaves 182 PO quantity mismatches and 29 unexplained daily stock movements per archive.

For each warehouse and component after its first observation, compare closing stock with max(0, previous closing stock + receipts on actual arrival date − demand). This follows the [generator's lost-sales rule](../src/supplypulse/data_gen/erp_generator.py#L513). For W01 / C246 on 2026-08-16, stock rose from 30 to 151 despite demand of 7. The missing receipt is 128 units.

The historical archive has one shipment per order. Using that archive's received balance for each missing arrived lot, joined by order ID, plus explicitly recorded later receipts, leaves **zero PO mismatches and zero stock residuals** in all three archives. This is a reconstruction from shared history. It cannot independently certify physical deliveries. In each later archive 16 affected orders have multiple lots. Copying their latest order totals onto the original lots would double-count later receipts.

**Acceptance test** — Preserve the original records. Record any inferred quantities separately with evidence and confidence. Reject ambiguous allocations, check partial deliveries and replay the 29 movements. Reconcile on-order balances, adjustments, opening balances and lost demand separately before sign-off.

### 4. Medium — Traceability and source dates

Each archive has 920 inventory rows and 920 demand rows without a source. Missing batch IDs per table total 920 Historical, 3,800 Real-time and 22,168 Simulation. A blank batch does not prove the event is untraceable. Verify event-to-row links and supply a stable run or source identifier for every new write.

All 15 files in the [public manifest](public_input_manifest.json) matched their recorded SHA-256. This establishes local file identity only. Original release identifiers and download dates are incomplete. Latest PortWatch observation dates were October 25 in Historical and Real-time and December 6 in Simulation, all in 2026. Real-time's last port observation was 51 days behind its operating date. Latest weather observations were December 14 in Real-time and December 12 in Simulation. Historical contained no weather or indicator rows. No checked weather, port or indicator availability date exceeded the corresponding workspace end date. This does not establish availability at every earlier prediction.

**Acceptance test** — Label observation, availability and ingestion dates separately. Show stale or missing inputs explicitly. Keep the simulation clock distinct from real-world feed time.

## Checks that passed

- Each archive has 61 suppliers, 59 components, nine warehouses and 64 component–warehouse pairs. No duplicate supplier or component names by exact match. No repeated primary IDs for suppliers, components, warehouses, orders, shipments, sample receipts or alerts. No shipment IDs shared between the 972 supplemental receipts and operational shipments.
- No duplicate supplier–component links, daily inventory or demand keys, dated stockpoint scores, or component–generation date–forecast date keys. No repeated order combinations using PO date, supplier, component, warehouse, quantity, unit price and promised date. Similar names or differently keyed copies still require identity review.
- All orders checked had valid supplier, warehouse, component and sourcing references, positive quantity and price, received quantity within the ordered amount and promise dates on or after placement. No orphan shipments, dispatches before placement, arrivals before dispatch or inconsistent recorded delays.
- Inventory and demand keys matched with no date gaps within each observed series. No negative on-hand or demand values. All 64 dated demand histories were distinct within each workspace. The historical valve's constant demand is intentional. Distinct series do not prove realistic seasonality.
- All 64 stockpoints had end-date scores and all 59 components had forecasts. No stockpoint score outside 0–100. Forecast targets followed generation dates and stored bounds enclosed the predictions.
- The event ledger contained 45 processed factory days in Real-time and 332 in Simulation, with consecutive offsets and no repeated event IDs or topic–partition–offset tuples. Historical had no events. [Processing code](../src/supplypulse/streaming/processing.py#L127) checks insert conflicts before applying changes. A broker restart, a repeated business event with a new ID and newer intraday operations still need controlled replay tests.
- Public file key checks found no repeats among 99,441 Olist orders by order ID, 112,650 Olist items by order and item ID, or 180,519 DataCo items by order item ID. Multi-item orders are legitimate.

## Forecast evidence

The [factory](../src/supplypulse/streaming/factory.py#L332) aggregates daily demand across warehouses per part and uses a [28-day weekday average](../src/supplypulse/models/forecast.py#L139). Recomputing from the four matching weekdays through the generation date reproduced 79,650 Real-time and 587,640 Simulation predictions within 0.00001 units. The historical start contains 1,620 seasonal fallback and 300 ensemble predictions, excluded from this reconstruction.

For each forecast with observed demand, WAPE equals total absolute error divided by total actual units. The baseline repeats demand from seven days before the target. Lower is better.

| Workspace | Horizon | Matched predictions | Factory WAPE | Baseline WAPE |
|---|---:|---:|---:|---:|
| Real-time | 1 day | 2,596 | 22.86% | 28.06% |
| Real-time | 7 days | 2,242 | 22.71% | 27.53% |
| Simulation | 1 day | 19,529 | 22.11% | 27.01% |
| Simulation | 7 days | 19,175 | 22.08% | 26.94% |

These are retrospective checks on synthetic demand. They support the weekday calculation only. They do not validate supplier, shipment or stockout model training, establish warehouse savings or replace a time-separated real ERP pilot. The [existing public seller study](PUBLIC_SELLER_VALIDATION.md) reports that a simple historical late-rate baseline caught more late deliveries than the seller rule, 45 versus 29 of 647. That result was reviewed here, not rerun.

## Remaining verification

Repeat the checks against current read-only database snapshots and compare the supplier card with its API. Inspect open commitments and capacity, verify source freshness at prediction time, test broker recovery on a disposable copy and rerun model leakage and baseline tests before claiming production readiness. No live UI, full test suite, capacity certification or sponsor validation was performed in this pass.

# Stage 2 verification · SupplyPulse

Applied `028_factory_network` after backing up the four local databases. The [network guide](../MODES.md#synthetic-network-assumptions) explains the synthetic assumptions and planner controls.

| Database | Operating date preserved | Standby offers refreshed | Transfer offers refreshed |
|---|---|---:|---:|
| Historical | 2026-10-31 | — | — |
| Real-time | 2026-12-16 | 36 | 12 |
| Original Simulation | 2027-09-28 | 36 | 2 |
| Reset seed | 2026-10-31 | — | — |

Every database has 53 standard capacity agreements, 36 synthetic standby agreements, 12 pending regional routes and zero posted allocations at installation. No current available quote uses a fabricated reserve ID. The valve remains a single-source example at ₹1,000/day. No historical orders were assigned to new suppliers. The migration preserved the operating date, inventory row count, on-hand and on-order totals, and counts of orders, shipments, alerts and mitigation actions. Only current synthetic quotes were refreshed in the moving workspaces.

## Isolated trial

A copy restored from the Real-time backup advanced nine days from 16 December to 25 December 2026. Test allocations were supplied directly to the reservation service. This did not run a browser approval workflow.

- Scored part–warehouse combinations increased from 64 to 72. Eight of twelve planned routes found sufficient surplus.
- An eight-unit C226 transfer from W02 arrived on 17 December. A 319-unit CX003 standby order from S023 arrived on 19 December, one day later than promised.
- Four regular shipments generated second lots. Across all purchase orders, the number with differing cumulative and shipment-level received quantities was zero.
- All tested stockpoint days satisfied opening + receipts + net transfers − consumption = closing, with no negative closing balance.
- Natural demand in this trial did not exhaust regular capacity. A separate test reduced each covered contract to one unit per day and checked the combined limit across warehouses.

The trial rolled back and its disposable database was removed. Workspace dates were never advanced by this trial.

## Test coverage and limits

The final targeted suite passed 93 tests with three warnings in the standard test configuration. Coverage included factory, network, quotes, business operations, prescription logic, receipt plans, decision contracts, sample integrity, API v1, alert display, planner quantities and streaming. Ruff checks passed for the selected modules. An earlier run with continuous mode forced on had seven failures in tests expecting the standard webhook and analytics paths. The live paths use different handlers. The streaming factory was exercised separately through the nine-day trial and live quote and pricing checks. Full broker, browser and third-party ERP end-to-end verification remains open.

Standby eligibility, prices, lead times and capacity are synthetic assumptions. Capacity applies per supplier and component across destinations. The original six parts outside the expansion do not have the new regular production limits. The three-day donor buffer replaces the previous fourteen-day quote assumption. An activation reallocates opening stock within a single day. Later planner transfers use distance-based transit. Air freight remains comparison-only. No external orders were submitted.

Pre-upgrade archives and SHA256SUMS are in the local ignored folder `scratch/stage2-network-165737/`. All four archives passed pg_restore read-through. Restore to a separate empty database before any full rollback. Rebuild Docker service images for installations that use packaged code instead of the mounted source tree.

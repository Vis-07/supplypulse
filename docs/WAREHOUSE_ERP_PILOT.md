# One-warehouse ERP pilot

The scheduled importer accepts a directory of CSV exports for one warehouse. The bundled regression uses synthetic exports. A sponsor connection, reconciled business quantities, planner workload and sign-off require the sponsor's records.

## Connect the export

### Load your warehouse and parts

Use a migrated SupplyPulse database and the usual PostgreSQL connection settings. Import supplier records first with `python -m supplypulse.ingestion.erp_loader --type suppliers --file suppliers.csv`. Save your warehouse locations, component details and sourcing agreements in a JSON file. For example:

```json
{
  "warehouses": [{"warehouse_id":"WH-PUNE","warehouse_name":"Pune stores","country_iso3":"IND","lat":18.52,"lon":73.86}],
  "components": [{"component_id":"B12","component_name":"Bearing 12","category":"Machinery","criticality":"A","unit_cost":125}],
  "sourcing": [{"supplier_id":"S12","component_id":"B12","is_primary":true,"share_pct":100,"contract_lead_time_days":10}]
}
```

Run `python -m supplypulse.ingestion.master_data master.json`. Use the actual supplier identifier from your supplier file. Unit cost is in INR and sourcing share is a percentage. Records with existing keys are updated. Omitted records remain available. All changes in the file commit together. Continue with the daily CSV exports below.

1. Use one stable warehouse identifier and load its warehouse, component and supplier master records. SupplyPulse treats each `order_id` as one PO line and each `shipment_id` as one identifiable receipt lot. For a multi-line ERP order, provide a stable compound PO-line identifier. For separately posted partial receipts, provide distinct lot identifiers. Export quantities in the component's base unit.
2. Set `ERP_PILOT_WAREHOUSE` to the exact ID and `ORDER_WARNING_BUYER` to the responsible buyer. Set `ERP_EXPORT_DIR` for native Python or `ERP_DROP_DIR` to the host directory mounted read-only by Compose. Production feed monitoring uses `ENVIRONMENT=production` and the required production credentials. Use the ERP ingestion mode for the pilot and keep `ALERT_DELIVERY_ENABLED=false` during the shadow run.
3. Publish completed files atomically to that directory. Each name should identify exactly one entity, for example `orders_2026-04-04.csv` or `shipments_2026-04-04.csv`. Keep independent balance reports in a separate directory. Multiple exports of an entity can coexist. Each order and shipment row needs an ISO 8601 `source_updated_at` from the ERP. Use UTC or a timezone offset and issue a new timestamp for each changed complete snapshot. The source timestamp should reflect when the revision first became available to planners. SupplyPulse separately records the ingestion time.
4. Include these fields in each export. Optional arrival dates and quantities can be blank when unknown.

| Entity in file name | Pilot fields |
| --- | --- |
| suppliers | supplier_id, supplier_name, country_iso3 |
| orders | order_id, supplier_id, component_id, warehouse_id, po_date, qty_ordered, unit_price, source_updated_at. Supply promised_date, cumulative qty_received and status when available. |
| shipments | shipment_id, order_id, ship_date, source_updated_at. Supply qty_shipped, promised_arrival, actual_arrival, qty_received and status as each becomes known. |
| inventory | date, warehouse_id, component_id, on_hand, safety_stock, avg_daily_usage. Supply on_order if available. |
| demand | date, warehouse_id, component_id, demand_qty |

5. Run `python -m supplypulse.pipeline run --steps erp_ingest` or use the existing daily scheduler. The scheduled steps process suppliers, orders, shipments, inventory and demand in dependency order. One successful file hash maps to one batch. Repeating a successful file returns its original batch ID. A file with invalid rows fails pilot validation before writing those rows or their valid siblings. A late source revision can fill historical evidence while the newest shipment state continues to drive the current balance.

Open **Data Health** after each import. The latest ERP batches show successes and rejections. Feed health tracks the last successful import against its freshness window and checks the inventory business date. A directory rescan of previously processed files preserves the last success time.

## Reconcile with the ERP

At the end of the selected UTC day, request two independent reports from the ERP for the same warehouse and cutoff. Retain the reports alongside the run output outside the code repository.

| Report | Header and scope |
| --- | --- |
| Open PO lines | `as_of_date,warehouse_id,order_id,ordered_qty,received_qty,open_qty,unscheduled_qty`. One row per open line, including lines without a shipment. Received quantity is cumulative. Unscheduled quantity is the outstanding amount with no dated arrival. Overdue promised dates remain dated. |
| Posted receipts | `as_of_date,warehouse_id,shipment_id,order_id,arrival_date,received_qty`. One row per posted receipt lot during the inclusive receipt period, including lots for now-closed orders. Use posted quantities after corrections known by the cutoff. |

Run the following from the installed environment with the database connection configured. Supply the independently exported files and the actual dates.

```sh
python -m supplypulse.ingestion.reconcile --warehouse W01 --as-of 2026-04-04 --receipt-start 2026-04-01 --open-orders /reports/balances.csv --receipt-ledger /reports/posted.csv
```

The read-only report lists missing and extra identifiers and differences by field. Blank quantities produce an incomplete result. Exit code zero means all supplied quantities and identifiers match. A header-only report describes an empty population and is compared with the database. Confirm report coverage with the ERP owner before using the receipt cutoff to evaluate detection.

## Review the shadow run

Use a dedicated pilot deployment. Setting `ERP_PILOT_WAREHOUSE` switches its daily alerts step to recording order predictions for that warehouse and pauses its notification worker. The scoring step still produces supplier and stockpoint scores. In the inbox, select the order-warning view, inspect the PO, quantity, action deadline, rule version and batches, and record the planner's review. Keep the original imports and independent reports for that period. Use `python scripts/order_warning_pilot.py evaluate --help` for the later evaluation. Review missed shortages, lead days and weekly workload together with data issues before deciding on planner-facing delivery.

Run `python -m pytest tests/test_warehouse_erp_pilot.py -q` against a populated, migrated test database to repeat the synthetic check. Its independent report contains a 100-unit order with 40 units received and 60 remaining, plus 15 undated units on another order. It covers a later-arriving older shipment file, a deliberately incorrect balance, a missing quantity, a rejected file, and a second shadow run after a planner decision.

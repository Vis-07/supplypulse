# SupplyPulse Enterprise Data Dictionary

This document details the schema, grain, natural keys, reporting currency, and timestamp disciplines across all database tables.

---

## 1. Reporting Currency & Financial Units

- **Standard Reporting Currency:** All monetary values across `dwh.dim_component.unit_cost`, `dwh.fact_orders.unit_price`, `serving.alerts.expected_loss`, `serving.prescriptive_actions.estimated_cost`, and portfolio spend metrics are standardized in **Indian Rupees (₹ - INR)**.
- **Spend & Impact Fields:**
  - `total_spend_inr`: Total annualized procurement spend.
  - `spend_at_risk_inr`: Total spend tied to suppliers in High or Critical risk bands.
  - `expected_loss_inr`: Expected financial loss from stockouts ($P_{\text{stockout}} \times \text{Financial Impact}$).
  - *(Note: Legacy `_usd` field names are preserved as backward-compatible aliases with equivalent numerical values).*

---

## 2. Table Specifications & Data Lineage

| Schema.Table | Grain / Entity | Key Columns | Source & Ingestion Module | Timestamp / Availability Discipline |
|---|---|---|---|---|
| `dwh.dim_supplier` | 1 row per supplier | `supplier_id` (PK), `supplier_name`, `country_iso3`, `tier`, `category`, `financial_health_score` | ERP master data / `erp_loader.py` | Updated via operational upserts |
| `dwh.dim_component` | 1 row per component | `component_id` (PK), `component_name`, `category`, `criticality` (A/B/C), `unit_cost` (₹) | ERP catalog / `erp_loader.py` | Natively defined in INR |
| `dwh.dim_warehouse` | 1 row per facility | `warehouse_id` (PK), `warehouse_name`, `country_iso3`, `lat`, `lon` | ERP distribution network | Master data |
| `dwh.supplier_components` | 1 row per supplier-item link | `supplier_id`, `component_id`, `share_pct`, `contract_lead_time_days` | Procurement contracts | Multi-sourcing allocation table |
| `dwh.supplier_dependencies` | Tier-2 to Tier-1 BOM link | `parent_supplier_id`, `sub_supplier_id`, `share_pct` | Tier-2 supply mapping | Supply graph dependency |
| `dwh.fact_orders` | One order | `order_id`, `po_date`, `promised_date`, `qty_ordered`, `qty_received`, `status`, `state_date` | ERP order extract | Cumulative receipts and status apply from their dated observation |
| `dwh.order_state_daily` | One order state per date | `order_id`, `state_date`, `qty_received`, `status` | Dated ERP observations | Use the latest observation available through the simulation date |
| `dwh.fact_shipments` | One delivery lot | `shipment_id`, `order_id`, `ship_date`, `qty_shipped`, `promised_arrival`, `actual_arrival`, `qty_received` | Logistics ERP / TMS | Count dispatch allocations from dispatch and delivered units from actual arrival. Unsized split lots have no individual quantity estimate |
| `dwh.intervention_quotes` | One dated offer at a component and destination warehouse | `quote_id`, `source_id`, `action_type`, `order_id`, `shipment_id`, `available_units`, `quoted_on`, `valid_until`, `revised_eta`, `fixed_cost`, `unit_premium` | Procurement, carrier or donor capacity quote | The quote must cover the scoring date. Transfer quantities represent releasable donor surplus. Backup units represent qualified available capacity. Costs are incremental INR |
| `dwh.fact_inventory_daily` | 1 row per stockpoint per day | `date`, `warehouse_id`, `component_id` (Composite PK), `on_hand`, `on_order`, `safety_stock`, `reorder_point`, `avg_daily_usage` | Warehouse WMS / `erp_loader.py` | Daily inventory snapshots (never negative) |
| `dwh.fact_demand_daily` | 1 row per item per DC per day | `date`, `warehouse_id`, `component_id`, `demand_qty` | Sales orders / POS consumption | Observed daily component demand |
| `dwh.dim_supplier_port` | 1 row per supplier port link | `supplier_id` (PK), `nearest_port_id`, `nearest_port_name`, `distance_km` | Spatial haversine matching | Resolved to closest international container port |
| `dwh.fact_weather_daily` | 1 row per port/supplier per day | `location_id`, `record_date`, `available_date`, `wind_kmh`, `precip_mm`, `severe_weather_flag` | Open-Meteo API (`weather_api.py`) | Available next day: `available_date = record_date + 1` |
| `dwh.fact_port_activity` | 1 row per port/chokepoint per day | `port_or_chokepoint_id`, `record_date`, `available_date`, `transit_calls`, `pct_vs_baseline` | IMF PortWatch AIS (`portwatch_loader.py`) | 3-day AIS delay: `available_date = record_date + 3` |
| `dwh.fact_indicators` | 1 row per country/index per day | `country_iso3`, `indicator_code`, `record_date`, `available_date`, `value` | World Bank LPI & NY Fed GSCPI | Publication lag: 45 days (GSCPI / LPI) |
| `dwh.ground_truth_disruptions` | 1 row per injected disruption | `disruption_id`, `disruption_type`, `entity_type`, `entity_id`, `start_date`, `end_date`, `is_false_alarm_style` | Simulation generator | Evaluation ground truth (hidden from feature tables) |
| `dwh.train_dataco_shipments` | 1 row per global shipment | `order_date`, `shipping_mode`, `order_region`, `days_shipping_scheduled`, `late_delivery_risk` | DataCo Supply Chain Dataset (Mendeley, CC BY 4.0) | Non-synthetic logistics benchmark |
| `dwh.train_olist_deliveries` | 1 row per e-commerce order | `purchase_ts`, `approved_at`, `carrier_date`, `estimated_date`, `seller_id`, `is_late` | Olist E-Commerce Dataset (Kaggle, CC BY-NC-SA 4.0) | Non-synthetic logistics benchmark |
| `features.supplier_daily` | 1 row per supplier per day | `supplier_id`, `as_of_date`, `delay_mean_14d`, `late_pct_30d`, `otif_30d`, `financial_health_score`, `port_congestion` | Point-in-time feature pipeline (`build_features.py`) | Strictly uses data where `available_date <= as_of_date` |
| `features.stockpoint_daily` | 1 row per stockpoint per day | `component_id`, `warehouse_id`, `as_of_date`, `cover_days`, `inv_vs_safety`, `p_stockout_14d`, `y_stockout_14d` | Point-in-time feature pipeline (`build_features.py`) | Strict 14-day forward label isolation |
| `serving.risk_scores_supplier` | 1 row per supplier per day | `supplier_id`, `as_of_date`, `score` (0-100), `level`, domain subscores, `ml_disruption_prob` | Multi-signal scoring engine | Derived operational supplier scores |
| `serving.risk_scores_stockpoint`| 1 row per stockpoint per day | `component_id`, `warehouse_id`, `as_of_date`, `score`, `level`, `p_stockout_14d`, `expected_loss` (₹) | Stockpoint scoring engine | Derived stockout probability & risk scores |
| `serving.alerts` | 1 row per detected alert | `alert_id`, `entity_type`, `entity_id`, `as_of_date`, `score`, `new_level`, `status`, `expected_loss` (₹) | Alert state machine (`alerts.py`, `generate.py`) | Multi-signal confirmed with cooldown hysteresis |
| `serving.audit_log` | 1 row per operator decision | `audit_id`, `user_name`, `role`, `action`, `alert_id`, `payload`, `created_at` | FastAPI write endpoints (`main.py`) | Recorded operator decision history |

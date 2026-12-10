# SupplyPulse System Architecture & Technical Specifications

SupplyPulse is an enterprise-grade supply chain disruption early-warning, prescriptive mitigation, and resilience intelligence platform.

---

## 1. High-Level Architecture Diagram

The ERP importer stores dated PO and shipment revisions in PostgreSQL. A shared receipt resolver supplies the feature builder, Scenario Lab, and the purchase-order shadow rule. Component alert episodes use separate state for each component and warehouse. The shadow run stores its issue-day inputs, required quantity, due date and buyer in the same transaction as its warning. FastAPI serves live alerts by default and exposes the shadow inbox through the order filter. Dash records the planner's disposition through the audited alert-review endpoint. [Receipt and persistence methods](RISK_METHODOLOGY.md) · [Order warning design](ORDER_WARNINGS.md)

```mermaid
graph TD
    subgraph Ingestion ["1. Operational & External Data Ingestion"]
        ERP_MOD["ERP Connector (erp_loader.py): Incremental CSV / REST API"]
        API_WX[Open-Meteo API: Live Weather & Forecast]
        API_WB[World Bank API: Pink Sheet Commodities & FX]
        CSV_PW[IMF PortWatch: 15 Ports, 28 Chokepoints]
        CSV_FED[NY Fed GSCPI Index]
        CSV_BENCH[Benchmark Init DAG: Olist & DataCo Logistics]
    end

    subgraph Storage ["2. PostgreSQL 15 Data Warehouse & Lineage Layers"]
        RAW[(raw: watermarks, raw_ingest tables)]
        STG[(staging: stg_weather, stg_commodities, stg_ports)]
        DWH[(dwh: star schema facts & dimensions)]
        FEAT[(features: supplier_daily, stockpoint_daily)]
        SRV[(serving: risk scores, alerts, audit log, actions)]
    end

    subgraph Pipeline ["3. 11-Step Scheduled Orchestration Lineage (Airflow / CLI)"]
        STEP1[1. Ingest Supplier ERP Updates]
        STEP2[2. Ingest Orders & Shipments]
        STEP3[3. Ingest Inventory & Demand]
        STEP4[4. Ingest Weather & PortWatch Signals]
        STEP5[5. Data Contracts & Reconciliation]
        STEP6[6. Build Point-in-Time Features]
        STEP7[7. Verify Pipeline Date Consistency]
        STEP8[8. Generate Demand Forecasts]
        STEP9[9. Score Suppliers, Shipments & Inventory]
        STEP10[10. Generate & Validate Alerts]
        STEP11[11. Evidence, Mitigations & Notifications]
    end

    subgraph Serving ["4. Applications & Serving APIs"]
        API[FastAPI v1: REST API with Trusted RBAC & Pagination]
        DASH[Plotly Dash: Interactive Command Center & KPI Glossary]
        AUDIT[Recorded Operator Audit Log]
    end

    ERP_MOD -->|Validate, Dedup & Upsert| DWH
    Ingestion -->|Watermark & Upsert| RAW
    RAW -->|Clean & Deduplicate| STG
    STG -->|Transform & Star Schema| DWH
    DWH --> STEP1 --> STEP2 --> STEP3 --> STEP4 --> STEP5 --> STEP6 --> STEP7 --> STEP8 --> STEP9 --> STEP10 --> STEP11
    STEP6 --> FEAT
    STEP11 --> SRV
    SRV --> API --> DASH
    DASH -->|Operator Confirmations| API --> AUDIT --> SRV
```

---

## 2. Layer-by-Layer Architectural Specifications

### 2.1 Storage & Schema Lineage (raw → staging → dwh)
To maintain complete data lineage and auditable tracking, SupplyPulse implements a three-tier warehouse design:
1. **`raw` Schema**:
   - `raw.watermarks`: Tracks stateful incremental ingestion watermarks (`source_name`, `last_success_timestamp`, `last_record_date`, `records_loaded`).
   - `raw.weather_ingestion` & `raw.indicators_ingestion`: Preserves exact raw payloads with `batch_id`, `loaded_at`, and `source_file`.
2. **`staging` Schema**:
   - `staging.stg_weather_daily`, `staging.stg_commodity_prices`, `staging.stg_port_activity`: Cleaned, validated, and type-cast staging views.
3. **`dwh` Schema**:
   - Fact tables: `dwh.fact_orders`, `dwh.fact_shipments`, `dwh.fact_inventory_daily`, `dwh.fact_demand_daily`, `dwh.fact_weather_daily`, `dwh.fact_port_activity`, `dwh.fact_commodity_prices`, `dwh.fact_indicators`.
   - Dimension tables: `dwh.dim_supplier`, `dwh.dim_component`, `dwh.dim_warehouse`, `dwh.dim_supplier_port` (supplier nearest port mapping and lane congestion).
4. **`features` Schema**:
   - `features.supplier_daily`: Aggregated lead-time variance, 14d delay mean, late %, fill rate, financial health, weather index, port dwell, commodity price shock, and FX exposure.
   - `features.stockpoint_daily`: Days of stock cover, safety stock buffer ratio, supplier delay propagation, open PO backlog, and look-ahead targets (strictly isolated).
5. **`serving` Schema**:
   - `serving.risk_scores_stockpoint`, `serving.risk_scores_supplier`, `serving.risk_scores_shipment`.
   - `serving.alerts` & `serving.alert_evidence`: Multi-signal confirmed alerts with financial expected loss and counterfactuals.
   - `serving.prescriptive_actions`: Concrete mitigation options (air freight, backup supplier, buffer transfer, accept risk) with net ROI.
   - `serving.audit_log`: Cryptographically attributable operator decisions.

---

## 3. Incremental Live API Loaders & Fallback Architecture

SupplyPulse supports scheduled incremental loaders with stateful watermarks:
- **Open-Meteo Weather Loader** (`weather_api.py`):
  - Fetches historical archive and 7-day predictive weather across supplier coordinates.
  - Stateful watermark queries: only fetches dates $> \text{watermark}$.
  - Resilient exponential backoff with retries and offline fallback to pre-bundled CSVs.
- **World Bank Commodity & Economic Indicator Loader** (`worldbank_api.py`):
  - Ingests Pink Sheet commodity prices: Metals (Copper, Aluminum for component Category: Metals) and Crude Oil / Energy (for Category: Plastics & Chemicals).
  - Computes 30-day commodity price change, 90-day price volatility, and national FX shock features per supplier country.
- **IMF PortWatch AIS Ingestion & Nearest Port Resolution** (`portwatch_loader.py`):
  - Geodesic spatial linkage (`dim_supplier_port`): Maps each supplier to their nearest commercial container port.
  - Computes route-level lane congestion indices combining origin port dwell, transit chokepoints (e.g. Suez, Panama, Malacca), and destination port backlogs.

---

## 4. Orchestration Architecture (Airflow & CLI)

SupplyPulse provides dual orchestration support:
1. **Containerized Apache Airflow**:
   - Configured in `docker-compose.yml` with webserver, scheduler, and Postgres metadata backend.
   - DAGs defined in `dags/supplypulse_daily.py`:
     - `supplypulse_daily_pipeline` (05:00 UTC):
       Executes the strict 11-step lineage:
       `ingest_supplier_erp_updates` $\rightarrow$ `ingest_orders_and_shipments` $\rightarrow$ `ingest_inventory_and_demand` $\rightarrow$ `ingest_external_contextual_signals` $\rightarrow$ `run_dq_contracts_and_reconciliation` $\rightarrow$ `build_point_in_time_features` $\rightarrow$ `verify_pipeline_date_consistency` $\rightarrow$ `generate_demand_forecasts` $\rightarrow$ `score_suppliers_shipments_inventory` $\rightarrow$ `generate_and_validate_alerts` $\rightarrow$ `generate_evidence_and_mitigation_notifications`.
     - `supplypulse_weekly_retrain` (Sunday 02:00 UTC):
       `retrain_models_and_forecast` (feature rebuild, model training, demand forecasting, scoring, alert generation, and validation reporting).
     - `supplypulse_benchmark_init` (Monthly, 1st at 00:00 UTC):
       `ingest_dataco_benchmark` and `ingest_olist_benchmark` for public logistics baseline models.
   - Per-task retries (2 retries / 3 attempts total), exponential delay, and execution SLAs (5–20 minutes).
2. **Direct CLI Engine**:
   - `python -m supplypulse.pipeline run --all` (or `--as-of YYYY-MM-DD` for historical replay and `--simulate-next-day` for day-forward simulation, which now advances inventory and shipments, rebuilds features, runs forecasts, generates scores and alerts, and verifies date consistency).

---

## 5. Security & Role-Based Access Control (RBAC)

- **Authentication**: Validated via `X-API-Token` or `Authorization: Bearer <token>` (HMAC-SHA256 session tokens).
- **Production Privilege Escalation Protection**: `TRUSTED_USERS` employee directory maps users to authorized roles (`viewer`, `planner`, `manager`, `admin`). In production, client-requested role escalation beyond the authorized registry is strictly rejected with HTTP 403 Forbidden.
- **Fail-Fast Error Propagation**: Database query errors in helper `q()` raise explicit `HTTPException(500, detail="Database query failed: ...")` instead of returning silent empty DataFrames.
- **Production Hardening**: `config.validate_security()` fails fast if default database passwords or short/missing API tokens are detected outside demo mode.
- **Role Hierarchy**:
  - `viewer` (Level 1): Read-only access to risk scores, heatmaps, and evidence.
  - `planner` (Level 2): Authorized to acknowledge and resolve alerts with audit logging.
  - `manager` (Level 3): Authorized to approve/reject financial prescriptive mitigations, execute what-if simulations, and trigger pipeline runs.
  - `admin` (Level 4): Full administrative and configuration control.
- **Attributable Audit Trail**:
  Every operator interaction records the authenticated user, role, timestamp, action type, and note into `serving.audit_log`.

---

## 6. Multi-Channel Alert Delivery

When high-risk alerts are detected, SupplyPulse dispatches notifications across configured business channels:
1. **SMTP Email Notifications** (`delivery.py`):
   - Formatted HTML alert cards and plaintext summaries with financial impact and recommended action.
   - Integrates with MailHog in Docker (port 8025) for offline demo testing.
2. **Slack & Webhook Cards**:
   - Block Kit formatted JSON payload dispatched to webhook URLs with interactive mitigation buttons.

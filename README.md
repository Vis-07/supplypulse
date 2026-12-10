# SupplyPulse: Enterprise Supply Chain Disruption Early-Warning & Resilience Platform

## Start with your own warehouse

On a migrated PostgreSQL database, import your suppliers, warehouse, parts and sourcing agreements, then load dated purchase orders, receipts, stock counts and demand. The [warehouse setup and import instructions](docs/WAREHOUSE_ERP_PILOT.md#load-your-warehouse-and-parts) include the file formats and commands. Team-generated business records can use this same path.

SupplyPulse was evaluated using team-generated ERP records and independently sourced public logistics data. The industry demonstration follows one valve, purchase order and warehouse from rising lead time and falling inventory through a Medium-to-High score, a dated alert and a backup-delivery comparison. The planner can inspect a public Suez observation on the same alert. [Run the case](docs/INDUSTRY_CASE.md) · [Verify the source files](docs/RAW_DATA.md) · [Review the public seller holdout](docs/PUBLIC_SELLER_VALIDATION.md)

Purchase-order shadow warnings identify the line, warehouse, quantity and date by which a buyer can still act. The inbox records the buyer’s decision alongside the evidence seen when the warning was issued. [Order-warning evaluation](docs/ORDER_WARNINGS.md) · [One-warehouse ERP import and reconciliation](docs/WAREHOUSE_ERP_PILOT.md) · [Supplier health warning results](docs/SUPPLIER_WARNINGS.md)

For the jury submission, open the [startup guide](docs/jury/START.md), [presentation](docs/jury/SupplyPulse_Jury.pptx) and [timed presenter script](docs/DEMO_SCRIPT.md). The [56-second offline walkthrough](docs/jury/Valve_Walkthrough.mp4) shows the valve alert, backup comparison and public seller results. The [archived video](docs/jury/SupplyPulse_Walkthrough.mp4) covers the earlier C246 case.

Start with the [industry requirements and acceptance checklist](docs/INDUSTRY_REQUIREMENTS.md) and [operations runbook](docs/OPERATIONS_RUNBOOK.md). These map the supplied brief to implemented modules, distinguish demo evidence from production acceptance, and provide Windows-friendly setup and verification steps.

The [software verification report](docs/IMPLEMENTATION_VERIFICATION.md) records the current PostgreSQL test run and the workflows checked in Chrome. Model benchmarks were evaluated separately on 11 November 2026 using synthetic ERP holdouts and public logistics datasets. [Model evaluation](docs/VALIDATION_REPORT.md)

---

## 1. Quickstart: One-Command Setup

The entire architecture (PostgreSQL 15, FastAPI, Plotly Dash, Apache Airflow, MailHog Email, and Adminer) runs via Docker Compose or local virtual environment:

```bash
# Clone and enter directory
cd supplypulse

# Start core services (PostgreSQL, Adminer, MailHog, API, Dashboard):
make up

# Start Apache Airflow orchestration (separate compose profile):
make airflow

# Or directly with Docker Compose (note: --profile app starts API and Dashboard):
docker compose --profile app up -d

# Or launch the one-shot pipeline setup and demo stack:
make demo
```

### Key Service Endpoints
| Component | Endpoint | Credentials / Notes |
|---|---|---|
| **Operator Command Center (Dash)** | [http://localhost:8050](http://localhost:8050) | Employee sign-in (`/login`) with server-verified RBAC roles (`viewer`, `planner`, `manager`, `admin`; `ALLOW_DEMO_AUTH=false` by default) |
| **REST API & Swagger Docs (FastAPI v1)** | [http://localhost:8000/docs](http://localhost:8000/docs) | OpenAPI v3 specification with `/v1` routes |
| **Airflow Orchestrator** | [http://localhost:8080](http://localhost:8080) | `admin` / `admin` (Started via `make airflow`; modular DAGs with retries) |
| **MailHog Alert Mailbox** | [http://localhost:8025](http://localhost:8025) | Live SMTP alert dispatch inspection |
| **Database GUI (Adminer)** | [http://localhost:8081](http://localhost:8081) | System: PostgreSQL, Server: `postgres`, DB: `supplypulse` |

---

## 2. Key Capabilities & Production Hardening

### Data Integration (20%)
- **Dedicated Operational ERP Ingestion Engine (`erp_loader.py`)**: Accepts live CSV imports or ERP REST API payloads for suppliers, purchase orders, shipments, daily inventory, and demand. Features strict Pydantic/Pandas schema validation, natural-key deduplication (`supplier_id`, `order_id`, `shipment_id`, `(date, warehouse, component)`), source system tracking, and incremental database upserts.
- **Pipeline Date Consistency Verification**: Automated pre-scoring checkpoint (`verify_pipeline_date_consistency()`) ensuring inventory, features, and risk scoring dates are temporally synchronized before scoring or alerting runs.
- **Incremental Live External APIs**: Ingests Open-Meteo weather (historical archive and 7-day forecast), World Bank Pink Sheet commodity prices (Metals, Crude Oil, Plastics & Chemicals, FX shocks), and IMF PortWatch AIS maritime activity with persistent watermarks.
- **Stateful Watermarking & Fallback**: Stores watermark timestamps in `raw.watermarks`; upserts incrementally; automatically falls back to offline CSVs if network is restricted.
- **Three-Tier Lineage**: `raw` (exact ingested payloads) $\rightarrow$ `staging` (cleaned, type-cast, deduplicated) $\rightarrow$ `dwh` (star schema facts & dimensions).
- **Data Contracts & SLAs**: Automated schema verification, row reconciliation across layers, and realistic 14-day freshness SLAs.
- **Lane Congestion Resolution**: Geodesic mapping of suppliers to nearest commercial container ports with transit chokepoint monitoring (e.g. Suez, Panama, Malacca).

### Analytics & Machine Learning (20%)
<!-- BEGIN AUTO_METRICS:README_ML -->
- **Early-Warning Stockout Classifier (Primary Synthetic Cohort)**: Across test rows NOT yet below safety stock (N = 34,113, prevalence 4.0%), calibrated XGBoost achieves **0.943 ROC-AUC** (cluster bootstrap `0.943` 95% CI `[0.932, 0.950]`), **0.352 PR-AUC**, and **0.385 Precision@Top-5%**, compared against the analytical statistical stockout baseline (Full holdout cohort N = 39,609, prevalence 11.1%: **0.953 ROC-AUC**, 95% CI `[0.946, 0.960]`, **0.705 PR-AUC**, ECE `0.0036`; 5-split rolling-origin CV achieves **0.955 ± 0.007** ROC-AUC).
- **External Data Contextual Role (5-Seed Ablation)**: Five-seed ablation confirms local inventory dominates predictive accuracy (`0.9541` $\rightarrow$ `0.9539` ROC-AUC; +external paired ΔROC `-0.0002 ± 0.0005`, early-warning ΔPR `+0.0023 ± 0.0052`), while external feeds supply route-level evidence.
- **Supplier Delay Model (`xgboost_calibrated`)**: Achieves **0.904 ROC-AUC** (early-warning non-degraded supplier subset ROC-AUC **0.823**).
- **Zero-Leakage Real-World Logistics Benchmarks (Lead Benchmarks)**:
  - **Olist Order-Placement Benchmark (`olist_order_placement_late_delivery`)**: Inherently weak signal prior to dispatch (strictly zero post-placement leakage across expanded prior-count, cross-state, weight, and item-value features; test prevalence **4.3%**, N = 14,471). Logistic Regression achieves **0.584 ROC-AUC / 0.060 PR-AUC** and XGBoost achieves **0.612 ROC-AUC / 0.060 PR-AUC** (distance-only baseline: **0.617 ROC-AUC**).
  - **Olist Carrier-Handover Benchmark (`olist_carrier_handover_late_delivery`)**: Adding dispatch handover lags lifts performance to **0.763 ROC-AUC** (Logistic Regression) and **0.794 ROC-AUC** (XGBoost).
  - **DataCo Benchmark (`dataco_late_delivery`)**: **0.762 ROC-AUC** and **0.817 PR-AUC** on 27,078 test shipments (prevalence 55.0%).
  - **In-Transit Shipment Delay Champion (Logistic Regression (Platt-calibrated))**: Trained on historical in-transit snapshots with right-censoring awareness; on the primary **Pre-Due Early-Warning Subset** (N = 17,006 snapshots) achieves **0.712 ROC-AUC / 0.753 PR-AUC**, and on **Day +2 Fixed Dispatch** (N = 1,753 unique shipments) achieves **0.742 ROC-AUC / 0.774 PR-AUC** (Full snapshot cohort N = 20,751, inflated multi-day snapshot prevalence 63.2%: **0.789 ROC-AUC**, **0.880 PR-AUC** vs XGBoost calibrated **0.776 ROC-AUC / 0.863 PR-AUC**).
  - **Empirical Seller Scoring (Descriptive Monotonicity Check)**: Evaluated across 1,742 active Olist sellers ($\ge 5$ orders) showing late-rate stratification from **5.5%** (Low) to **48.0%** (Critical).
- **Alert Engine Quality (High Recall, Low Steady-State Precision, Cost-Tunable)**: Coalesced consecutive supplier disruption episodes tuned on explicit INR operational costs. Component stockout alerts achieve **84.6% recall** and **67.6% precision** (median **4.0d** advance notice). Supplier disruption episodes achieve **14.5% steady-state precision** (**15.8% actionable**, **17.5% inside active windows**) and **54.5% full-horizon event detection** (val+test small-sample slice: 100.0%; **0.01 alerts/supplier/week**), with 5-seed robustness check at **67.3% ± 12.3%**.
- **Demand Forecasting (All Components Evaluated)**: Across all **267** active components, serving-routed TSB+ensemble achieves **0.178 WAPE** (empirical 80% PI coverage **79.0%**), tying seasonal naive (**0.182 WAPE**), while standalone Prophet (**0.187 WAPE**) adds no lift; shadow-benchmarked Global HistGB achieves **0.170 WAPE** (Prophet fitted via Stan engine (17 intermittent series routed to TSB)).
<!-- END AUTO_METRICS:README_ML -->
- **Calibrated Prediction Intervals & SLSQP Learned Weights**: Calibrated P10/P90 prediction intervals via residual standard error; constrained SLSQP optimization on validation data to learn transparent subscore weights.
- **Multi-Seed Robustness & PSI Monitoring**: Population Stability Index (PSI) drift tracking across core features and calibration drift tracking.
- **Synthetic ERP Generator Disclosure**: Simulated ERP tables (`dwh.fact_orders`, `fact_shipments`, `fact_inventory_daily`) calibrate noise parameters from real DataCo/Olist distributions (`src/supplypulse/data_gen/calibration.py`); see Section 6 and `docs/VALIDATION_REPORT.md` for both synthetic early-warning results and non-synthetic DataCo/Olist/PortWatch benchmarks.

### Business Logic & Prescriptive Intelligence (15%)
- **Standardized Reporting Currency (INR)**: All financial risk scores, portfolio spend, spend at risk, and expected losses are standardized natively in Indian Rupees (`₹ INR`) with assumption-based mitigation savings explicitly disclosed as estimates.
- **Component exposure in INR** applies the 14-day stockout probability to estimated lost margin and incremental line-stop cost. New estimates charge the optional freight premium on the air-expedite action. Historical snapshots use the recorded assumptions shown on the alert. Supplier alerts use a separate exposure heuristic.
- **Conditional intervention comparison** considers a dated air expedite, backup supply or warehouse transfer alongside accepting risk. Each costed intervention needs a quantity, source, arrival date and price. Monitoring has zero incremental benefit. Options with missing operational inputs are marked unavailable.
  $$\text{Net Benefit (₹)} = \text{Expected Loss}_{\text{before}} - \text{Expected Loss}_{\text{after}} - \text{Intervention Cost}$$
  1. *Air Freight Expedite*
  2. *Activate Secondary Backup Supplier* (`backup_supplier_id`)
  3. *Inter-Facility Buffer Stock Transfer*
  4. *Accept Risk & Status Quo*
- **Dynamic Safety Stock Recommendation**: Closed-form multi-variance buffer and reorder point recommendation with working capital impact.
- **Executive Portfolio Scorecard**: Computes OTIF %, lead-time CV, single-source share, country spend exposure, and portfolio concentration (HHI).
- **Historical Real-Event Backtest**: Replays PortWatch AIS data for the **Red Sea Crisis 2023–24** and **Covid Port Congestion 2020–21**.

### Architecture, Security & Governance (10%)
- **11-Step Daily Operational Lineage (`supplypulse_daily.py`)**: Scheduled Airflow DAG enforces explicit dependency lineage:
  1. Ingest supplier ERP updates $\rightarrow$
  2. Ingest orders and shipments $\rightarrow$
  3. Ingest inventory and demand $\rightarrow$
  4. Ingest external weather & PortWatch $\rightarrow$
  5. Run DQ contracts $\rightarrow$
  6. Build point-in-time features $\rightarrow$
  7. Verify pipeline date consistency $\rightarrow$
  8. Generate demand forecasts $\rightarrow$
  9. Score suppliers, shipments, and inventory $\rightarrow$
  10. Generate and validate alerts $\rightarrow$
  11. Generate evidence and mitigation notifications.
- **Dedicated Benchmark DAG (`supplypulse_benchmark_init`)**: Isolates monthly Olist and DataCo benchmark ingestion from daily operational workflows.
- **FastAPI `/v1` REST API & Robust Error Handling**: Full OpenAPI schema, pagination parameters (`limit`, `offset`, `page`, `page_size`), and HTTP 500 error propagation on database query failures.
- **Enterprise RBAC & Identity Verification**: Enforces `viewer`, `planner`, `manager`, and `admin` roles; checks against `TRUSTED_USERS` employee registry to prevent client-side privilege escalation.
- **Dynamic Command Center Dashboard**: Real-time pipeline freshness and model confidence banners querying `/v1/pipeline/runs` and `/v1/models/metrics` (no hardcoded green status or fake 0d lag); includes comprehensive Traceable KPI Glossary.
- **Recorded operator audit trail** logs decisions in `serving.audit_log` with user, role and confirmation. The table is append-only for the provisioned runtime role. The local owner retains database maintenance privileges.
- **Multi-Channel Alert Delivery**: Dispatches email alerts to MailHog/SMTP and interactive webhook cards to Slack.
- **Pipeline Idempotency**: Supports `--as-of YYYY-MM-DD` and `--simulate-next-day` simulation modes (advancing operational state and rebuilding features before scoring).

---

## 3. Local CLI Usage & Development

```bash
# 1. Virtual environment setup
python -m venv .venv
source .venv/bin/activate         # Linux / macOS
# .venv\Scripts\Activate.ps1     # Windows PowerShell

# 2. Install package in development mode
pip install -e ".[dev]"

# 3. Database initialization & pipeline execution
python -m supplypulse.db init
python -m supplypulse.pipeline run --all
```

<!-- BEGIN AUTO_METRICS:README_TESTS -->
Run the automated test suite with PostgreSQL enabled. The recorded run on 2026-12-06 had **321 passed**, 0 failed and 0 skipped. See [software verification](docs/software_verification.json) for the environment and tested revision.
<!-- END AUTO_METRICS:README_TESTS -->
```bash
pytest -v
```

```bash
# 5. Run API and Dashboard services
uvicorn supplypulse.api.main:app --port 8000 --reload
python -m supplypulse.dashboard.app
```

---

## 4. Documentation Directory

- [`docs/VALIDATION_REPORT.md`](docs/VALIDATION_REPORT.md): Comprehensive validation report with cluster bootstrap CIs, rolling-origin splits, real-event backtests, and Olist/DataCo results.
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md): Detailed architectural flowcharts, raw/staging/dwh schemas, and pipeline lineage.
- [`docs/DEMO_SCRIPT.md`](docs/DEMO_SCRIPT.md): 15- and 18-minute presentation outlines with a six-minute operator walkthrough and jury questions.
- [`docs/RISK_METHODOLOGY.md`](docs/RISK_METHODOLOGY.md): Mathematical formulations for learned weights, expected loss, prescriptive ROI, and safety stock.

## Industry readiness audit update

See [audit remediation status](docs/AUDIT_REMEDIATION.md) for implemented safeguards, verification evidence and remaining production acceptance gates. The standalone `docker-compose.production.yml` is a deployment starting point for a single company; it is not a claim of a validated production deployment.

### Second industry audit

The [second-audit remediation report](docs/SECOND_AUDIT_REMEDIATION.md) records the scheduler, model bundle/promotion workflow, ingestion-health checks, runtime roles, notification leases and scoring provenance. See [current verification](docs/IMPLEMENTATION_VERIFICATION.md) for platform results and [the operations runbook](docs/OPERATIONS_RUNBOOK.md) for cold setup. The complete candidate under `data/model_registry/candidates/` is synthetic and is not approved for company deployment.

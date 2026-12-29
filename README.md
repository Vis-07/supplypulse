# SupplyPulse

SupplyPulse helps supply-chain planners spot parts that may run out, understand why a delivery is at risk, and compare ways to keep a warehouse supplied.

Imagine a warehouse with **16 valves left**. It uses **10 a day**, and a delivery of 500 is already late. Can a backup delivery in two days prevent a shortage? You can investigate this case and test the answer in SupplyPulse.

[Run locally](#run-locally) · [Choose a workspace](#choose-a-workspace) · [Architecture](#system-architecture) · [Follow an alert](#follow-an-alert) · [Try the valve case](#try-the-valve-case) · [Watch the walkthrough](docs/jury/Valve_Walkthrough.mp4)

**Where the data comes from.** The factory, suppliers, orders and prices are synthetic. The expanded example covers **61 suppliers, 59 parts and 64 part–warehouse combinations across 9 warehouses**. Optional public feeds provide context such as weather and maritime traffic. The team has not validated the results in a sponsor warehouse.

## Choose a workspace

For a first visit, [run the fixed sample](#run-locally) and try the valve case. This is the shortest setup and works without Kafka or Airflow. To watch stock change during the day, use the [three-workspace installation guide](MODES.md#new-installation-only). The two setups have different startup commands.

| Workspace | How time works | What to try |
| --- | --- | --- |
| Real-time | Follows the calendar in India. Airflow checks every five minutes for missing operating days. | Watch a sale, shipment delay or receipt change the calculations on the same day. |
| Historical | Starts on 31 October 2026. The date stays fixed and manual edits persist. | Repeat the valve example on a fresh copy or compare a decision with its original evidence. |
| Simulation | An admin sets the requested seconds per simulated day and starts the clock. | Observe several days of demand, replenishment and alert recovery. |

After provisioning the three workspaces, run `./scripts/start_modes.ps1` from PowerShell to launch Real-time. An ordinary container restart preserves the last selection. Admins switch workspaces under **Data Health → Operating mode**. Save your work and pause the simulator before switching. Everyone must sign in again. Each workspace keeps its own records and decisions.

## System architecture

```mermaid
flowchart TD
    Factory["Synthetic factory"] --> Kafka["Kafka events"]
    Kafka --> Workers["Python event workers"]
    Inputs["Warehouse imports and ERP client"] --> API["FastAPI"]
    Public["Optional public feeds"] --> Jobs["Scheduled Python jobs"]
    Airflow["Airflow in the connected installation"] --> Jobs
    Jobs --> DB[("PostgreSQL")]
    Workers --> DB
    API <-->|"Read data and save actions"| DB
    DB --> Scoring["Risk rules, ML models and forecasts"]
    Scoring -->|"Scores and alerts"| DB
    API <-->|"Queries and planner actions"| Dash["Plotly Dash dashboard"]
```

**Example of a partial delivery.** A warehouse receives 20 of 50 outstanding units. The system adds 20 to stock and leaves 30 on order. It recalculates the affected stockpoint using the updated quantities. The dashboard can then show a different stock cover, risk score and estimated impact. A revised arrival date alone leaves the stock count unchanged.

The [architecture guide](docs/ARCHITECTURE.md) describes the application layers. The [Kafka guide](KAFKA_ARCHITECTURE.md) explains event processing and recovery.

## Follow an alert

| Role | What the user can do |
| --- | --- |
| Viewer | Inspect scores, alerts, evidence and updates with read-only access. |
| Planner | Claim a case, record supplier commitments, propose a response and track deliveries. |
| Manager | Assign or reassign cases, review proposals and approve or reject them. |
| Admin | Manage users and roles, review proposals and control the connected factory. |

1. **Find the risk.** On Overview, select a warehouse and choose **Investigate**. Compare the original score with the current score. A stockpoint is one part at one warehouse.
2. **Claim the case.** In **Alerts & Actions**, select an unassigned case and choose **Take ownership**. Find it again with **Status → My cases**. Other planners can inspect the case. The assigned planner makes case edits.
3. **Compare actions.** Check stock, expected deliveries and the projected shortage over 14 days. A high-risk part can show ₹0 planned loss when scheduled deliveries cover demand. The seven-day delay example shows what could happen if those deliveries slip.
4. **Propose a response.** In Real-time and Simulation, the synthetic factory generates [practice quotes](MODES.md#synthetic-quotations-in-alerts--actions) for air freight, backup supply and warehouse transfers. Paid options require valid inputs and must arrive in time to reduce the shortage. If the plan already covers demand, monitor receipts. Historical mode and ERP pilot warehouses do not generate practice quotes.
5. **Review and deliver.** A manager or admin reviews the proposal. Approval holds shared standby or transfer capacity for the current operating day. Assign the action and choose **Executing** to queue a simulated dispatch. Check the movement status in **Implementation tracking** before verifying completion. The factory posts simulated arrivals, so avoid entering them again. [Network rules and assumptions](MODES.md#synthetic-network-assumptions)
6. **Check the result.** Reopen the case to compare current figures with the original evidence. Use the **Updates** bell to follow changes. Resolving an alert records a workflow decision. The stockpoint can still count toward exposure while its current score remains high or critical.

![SupplyPulse planner overview showing six open alerts and the pressure control valve as the first priority](docs/overview.png)

## Continuous updates across warehouses

[Start the connected workspace](CONTINUOUS.md) to try a moving operating date, an independent simulated ERP client, CSV and Excel imports, authenticated updates, optional public feeds, automatic dashboard refresh and model checks. The warehouse activity is synthetic. Public observations have their own real publication dates. Use a separate practice database to keep the original case unchanged.

- [Import older public observations](CONTINUOUS.md#extend-public-history) and see how Data Health counts revisions.
- [Test supplier model selection](CONTINUOUS.md#check-supplier-selection) without changing the installed model.
- [Read the verification results](KAFKA_TESTING.md#extended-checks-on-13-december-2026) for all four roles, recovery and model selection.

## Optional Kafka exercise

**[Run the simulated factory](KAFKA_SETUP.md#simulated-factory)** to move beyond the fixed snapshot. A daily factory event advances the operating date across warehouses. Separate [intraday operations](CONTINUOUS.md#intraday-simulation) can change sales, orders, shipments or receipts without advancing the date. Check **Live factory activity** even when the same parts remain at the top of Priority alerts.

**Live factory activity** on Overview shows the last eight completed operations with recorded stock and risk changes for the operating day and warehouse selection. Click a part to inspect inventory. An ETA change can leave the physical count unchanged.

In the running factory, the admin's Light, Normal and Busy settings allow up to one, three and five distinct component–warehouse pairs per check. Kafka delivers each command separately. Operations are processed in sequence. A check can have fewer events when no more orders, shipments or sales are eligible. Demand surges group previously budgeted units. Total extra sales remain capped at 25% of typical daily usage per stockpoint, rounded up.

The continuous factory can issue an early warning at the next score update when a component is critical, has at most one day of stock at positive usage, meets the score threshold and has at least two signals (or the configured minimum if higher). Cooldowns and existing cases still apply. Historical benchmark results use the original alert policy.

Use [the Kafka setup guide](KAFKA_SETUP.md) to run a separate, writable copy of the synthetic portfolio. The standard startup below works without Kafka. In **Data Health → Real-Time Event Monitoring**, an administrator can start or pause the simulator. Planners can watch shipment, inventory, supplier and demand updates, compare scores and open resulting alerts. Kafka carries messages. SupplyPulse runs the saved predictors and alert rules. All example events are simulated.

[Architecture and viva example](KAFKA_ARCHITECTURE.md) · [Reproduce the alert](KAFKA_TESTING.md) · [Implementation report](KAFKA_REPORT.md)

## Run locally

The quickest way to explore SupplyPulse is with the included **31 October 2026** snapshot. The team generated the company records. A historical Suez traffic observation comes from IMF PortWatch. You can run the example without company files, API keys, a local Python installation or model training.

### 1. Get the project

Install [Git](https://git-scm.com/downloads) and start [Docker Desktop](https://www.docker.com/products/docker-desktop/) in Linux container mode. On Linux, Docker Engine with Docker Compose v2 also works. The first build needs internet access. Check that ports `8050`, `8000` and `55432` are free.

Open PowerShell on Windows or a terminal on macOS or Linux. Run each command from the project folder after cloning.

```sh
git clone https://github.com/Vis-07/supplypulse.git
cd supplypulse
docker compose version
```

**Already have SupplyPulse installed?** Keep your existing `.env`, database and Compose project name. [Restart your installation](#stop-and-restart) if you already loaded the data. The steps below assume a fresh installation. The default containers have fixed names, so a second copy can conflict with an existing one.

### 2. Configure the local sample

In the folder containing `docker-compose.yml`, make a copy of `.env.example` called `.env`. Choose the command for your system.

**Windows PowerShell**

```powershell
Copy-Item .env.example .env
```

**macOS or Linux**

```sh
cp .env.example .env
```

Open `.env` in a text editor. Replace the three existing lines with these values and save the file. Keep `ENVIRONMENT=demo`.

```dotenv
POSTGRES_DB=supplypulse_demo_jury
POSTGRES_PORT=55432
ALLOW_DEMO_AUTH=true
```

Use these settings and the public sample login only on your local machine. Keep `.env` private. For deployment, see the [operations runbook](docs/OPERATIONS_RUNBOOK.md).

### 3. Build and load the data once

Run the commands in order. If a command fails, stop there and check [Troubleshooting](#troubleshooting).

```sh
docker compose -p supplypulse_jury --profile app build api dashboard worker
docker compose -p supplypulse_jury up -d --wait postgres
docker compose -p supplypulse_jury --profile app run --rm --no-deps api python -m alembic upgrade head
docker compose -p supplypulse_jury --profile app run --rm --no-deps api python scripts/restore_jury_demo.py
docker compose -p supplypulse_jury --profile app run --rm --no-deps api python scripts/restore_industry_case.py
```

The first three commands build the app, start PostgreSQL and create the database tables. The first restore should print **Loaded 6,341 sample rows and 972 historical receipts.** The second adds the Rotterdam valve case, calculates its risk and prints the alert link.

For an existing October sample, use the same Compose project and database as before. Rebuild the images and run the database upgrade above, then restart the app. Skip both restore commands. Migration 025 adds the original seven suppliers’ delivery history without changing stock or creating purchase orders. See the [integration checks](docs/INTEGRATION_CHECK_2026-12-14.md) for the upgrade and model replay results.

### 4. Start the app and sign in

```sh
docker compose -p supplypulse_jury --profile app up -d --wait api dashboard
docker compose -p supplypulse_jury --profile app ps
```

Open **[SupplyPulse on localhost](http://localhost:8050/login)** on the computer running Docker.

| Planner login | Value |
| --- | --- |
| Email | `planner@supplypulse.io` |
| Password | `PlannerPass!2026` |

On **Overview**, select **All warehouses** and look for the pressure control valve at `W-CASE`. **Stockpoints at risk** counts high or critical part–warehouse pairs. **Stockpoints with open alerts** counts those with an open component alert. The totals can differ because alert rules also consider warning signals, time and case status.

### Optional expanded dataset for all 61 suppliers

The [expanded synthetic data archive](data/sample/portfolio61_2026-10-31.zip) contains the additional parts, sourcing agreements, orders, shipments, inventory and demand. The included `supplier_scores.csv` lists all 61 suppliers and their risk scores on 31 October 2026. The command below loads the operational records and calculates the scores using the packaged models.

After both restores, run the following command in your local sample installation. If you built the image before this script was added, rebuild the API image first with `docker compose -p supplypulse_jury --profile app build api`.

```sh
docker compose -p supplypulse_jury --profile app run --rm --no-deps api python scripts/expand_synthetic_portfolio.py
```

Click **Apply and refresh** on Overview. The expanded snapshot has **61 scored suppliers, 59 parts, 64 stockpoints and 9 warehouses**. The counts above describe the smaller starting dataset. Each of the 53 previously unlinked suppliers supplies one new part. The simulator generates 240 days of demand and inventory, and the last 92 days receive risk scores. The new parts use 30-day seasonal forecasts. The snapshot date stays fixed. Rerunning the command verifies the expansion without duplicating records.

## Try the valve case

1. On **Overview**, find **Pressure control valve** and click **Investigate**.
2. Check the evidence for part `C-VALVE` at warehouse `W-CASE`. The warehouse has 1.6 days of stock left. Purchase order `PO-VALVE-100` was due on 26 October and is still outstanding on 31 October.
3. Click **Open Scenario Lab**. Keep the valve and warehouse selected. Set **Delay (days)** to **14**, **Bridging order (days of demand)** to **10** and **Bridge lead time (days)** to **2**. Leave the other changes at zero.
4. Click **Compare scenarios**. The default simulation runs 800 trials over the next 30 days.

| 30-day result | Current plan | With the delay | With delay and backup supply |
| --- | ---: | ---: | ---: |
| Chance of running out at least once | 85.8% | 100% | 100% |
| Average shortage in valves | 56.3 | 190.7 | 90.7 |

The backup order reduces the expected shortage by **100 valves**. It arrives on day two, after the initial 1.6 days of stock run out. A planner could now try a faster delivery and compare the results. [Read the daily evidence and assumptions](docs/INDUSTRY_CASE.md).

## How to read the dashboard

| Question | Where to look |
| --- | --- |
| What needs attention first? | **Overview** ranks alerts and shows supplier and port locations. **Alerts & Actions** lets planners select **Take ownership** on an unclaimed alert. Use **Status → My cases** to see your assignments. Other planners can inspect the case. Only the assigned planner can submit a proposal or make planner edits. Managers and admins can reassign an active case and review proposals. |
| How long will stock last? | **Inventory & Demand** compares stock on hand, safety stock and expected demand. |
| What is causing the delay? | **Orders**, **Shipments** and **Suppliers** show promised dates, deliveries and supplier performance. |
| What can we do about it? | **Scenario Lab** compares the current plan, a disruption and a response. **Executive Scorecard** summarizes supplier risk and exposure. |
| Can I trust the inputs? | **Data Health** shows source dates, gaps and import checks. **Model Validation** compares predictions with recorded outcomes and simpler methods. |

**When will I see another user's changes?** In the connected workspace, Overview listens for changes and runs a backup check every 10 seconds. It keeps your applied warehouse and refreshes the cards, priority alerts and any expanded stockpoint table together. Use **Apply and refresh** to change warehouse or check immediately. A delivery can cause a second update when the background scoring job finishes.

**Why does Model Validation show a saved date?** The page can show a dated PortWatch replay and Olist summary while it calculates results from local files. The graphs and seller rows update automatically when ready. Each API worker reuses the historical results until the input files change or the worker restarts. Without the raw files, the page identifies the saved results it can show.

**Why are there more risks than alerts?** The 0–100 component score combines stock levels, days of cover, overdue orders, supplier performance and a model estimate. A score of 74.8 indicates high risk. It does not mean a 74.8% chance of running out. The default component alert requires a score of at least 65 and two or more warning signals on each of two consecutive days. A high score can appear before an alert opens.

**Which suppliers need review?** The starting sample has eight linked suppliers, two at high risk. The optional expansion adds operating records for the remaining 53. **All warehouses** counts each supplier once, even when they serve several warehouses. If a linked supplier lacks a score, the card shows how many still need assessment.

**What do the rupee amounts mean?** Overview exposure estimates the value of 14 days of demand at high-risk stockpoints. Scenario Lab estimates the value of units expected to be short over 30 days. Both are planning estimates. Actual losses and savings depend on what happens and what the response costs.

## Stop and restart

Stop the services while keeping the database and your planner decisions.

```sh
docker compose -p supplypulse_jury --profile app stop
```

For later sessions, start Docker and run just this command from the same folder. If you originally used a different Compose project name, substitute it for `supplypulse_jury`.

```sh
docker compose -p supplypulse_jury --profile app up -d --wait api dashboard
```

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Docker cannot connect or rejects `--wait` | Start Docker, wait for the engine to be ready and check `docker compose version`. Use a recent Compose v2 release. |
| A port or container name is in use | Check `docker ps -a` for another installation. Use the existing stack or follow the [separate Python setup](docs/jury/START.md#local-python-with-existing-postgresql). |
| The restore refuses to run | The base restore requires an empty, migrated database whose name starts with `supplypulse_demo_`. Check `.env` and the project name. Preserve any existing data. If the base restore succeeded, continue with the next step. |
| Login fails | Use `http://localhost:8050/login` consistently. Check `ALLOW_DEMO_AUTH=true` and `ENVIRONMENT=demo`, then run the start command again. |
| The page is empty or the valve is missing | Check both restore outputs, select **All warehouses** and click **Apply and refresh**. Check the [API health endpoint](http://localhost:8000/health) and the logs below. |

```sh
docker compose -p supplypulse_jury --profile app logs --tail=60 api dashboard worker postgres
```

## Import your own data

The sample stays on 31 October 2026 when you refresh the page. To evaluate your own warehouse, start with a separate database. Follow the [warehouse import guide](docs/WAREHOUSE_ERP_PILOT.md) to load suppliers and define your warehouses, parts and sourcing agreements. Open **Warehouse imports** to work with CSV files for suppliers, orders, shipments, inventory and demand. Check the imported quantities and scoring coverage before acting on alerts.

Public weather, port and economic data can help explain a disruption. Their availability varies by source and date. The [data guide](docs/RAW_DATA.md) explains how to obtain the public datasets and reproduce the benchmarks. The sample results have yet to be verified in a sponsor warehouse.

## How it works

| Technology | Role |
| --- | --- |
| PostgreSQL 15 | Stores orders, receipts, stock history, scores and planner actions. |
| Python, pandas, scikit-learn and XGBoost | Prepare data, forecast demand and estimate delay and stockout risk. |
| FastAPI and a background worker | Serve dashboard data and process queued jobs. Explore the [local API documentation](http://localhost:8000/docs). |
| Plotly Dash | Displays interactive charts, maps, alerts and scenario comparisons. |
| Apache Kafka | Carries factory events to Python workers. The workers apply the business rules and update the database. |
| Docker Compose and Apache Airflow | Compose runs the local services. Airflow can schedule recurring pipeline runs separately. |

## Further reading

- **Project overview** · [Industry requirements](docs/INDUSTRY_REQUIREMENTS.md) · [Presentation](docs/jury/SupplyPulse_Jury.pdf)
- **Engineering** · [Architecture](docs/ARCHITECTURE.md) · [Data dictionary](docs/DATA_DICTIONARY.md) · [Operations](docs/OPERATIONS_RUNBOOK.md)
- **Scoring** · [Risk methodology](docs/RISK_METHODOLOGY.md) · [Supplier warnings](docs/SUPPLIER_WARNINGS.md) · [Order warnings](docs/ORDER_WARNINGS.md)
- **Evaluation** · [Validation report](docs/VALIDATION_REPORT.md) · [Public seller benchmark](docs/PUBLIC_SELLER_VALIDATION.md) · [Software verification](docs/IMPLEMENTATION_VERIFICATION.md)

### Why the Olist results differ

The [delivery-alert paper analysis](docs/paper/case2027/EVIDENCE.md) and the application benchmark answer different questions. Their AUCs are measured on different orders.

| Evaluation | Test orders | Late rate | Tree ROC-AUC | Comparator ROC-AUC |
|---|---:|---:|---:|---|
| [Application at order placement](src/supplypulse/models/train.py) | 14,471 | 4.3% | 0.612 | 0.617 using negative distance |
| [Paper, checkout alerts](docs/paper/case2027/evaluate.py) | 19,132 | 3.53% | 0.773 | 0.569 using a schedule lookup |

Both use promised duration. The application splits warehouse rows chronologically 70/15/15 and uses elapsed time, seller history, distance and weight among other features. The paper uses completed single-seller orders, calendar days to promise, and purchase-date cutoffs at the 60th and 80th percentiles. It excludes orders with unexpired promises from training and calibration at the next cutoff. The schedule comparator estimates a smoothed historical late rate by promised duration. These results do not establish an improvement on the application test set.

[Analysis code](docs/paper/case2027/) · [Weekly monitoring audit](docs/paper/case2027/refit_monitor.csv) · [Checksums](docs/paper/case2027/SHA256SUMS.txt)

<details>
<summary>Recorded model benchmarks and limitations</summary>

<!-- BEGIN AUTO_METRICS:README_ML -->
- **Early-Warning Stockout Classifier (Primary Synthetic Cohort)**: Across test rows NOT yet below safety stock (N = 34,113, prevalence 4.0%), calibrated XGBoost achieves **0.943 ROC-AUC** (cluster bootstrap `0.943` 95% CI `[0.932, 0.950]`), **0.352 PR-AUC**, and **0.385 Precision@Top-5%**, versus 0.613 ROC-AUC for the statistical baseline on the same subset. On the separate full holdout (39,609 rows, 11.1% prevalence), calibrated XGBoost and calibrated logistic regression both score 0.953 ROC-AUC, and the statistical baseline scores 0.612. See the [validation tables](docs/VALIDATION_REPORT.md).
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

</details>

## Tests and verification

[![SupplyPulse CI](https://github.com/Vis-07/supplypulse/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Vis-07/supplypulse/actions/workflows/ci.yml)

Open the badge to inspect the latest GitHub Actions runs. The [CI workflow](.github/workflows/ci.yml) runs lint checks, prepares PostgreSQL, runs tests with coverage and audits dependencies. The dated report below describes an earlier revision.

### Temporary Pillow source build

The [upstream fix for CVE-2026-137940](https://github.com/python-pillow/Pillow/pull/10641) is pinned by commit and archive hash while a patched stable wheel is unavailable. New installs compile Pillow. The Linux images install the compiler, JPEG and zlib headers. Native builds need the [Pillow build prerequisites](https://pillow.readthedocs.io/en/stable/installation/building-from-source.html). On Windows, use the Linux containers if a native compiler and libraries are unavailable. Rebuild existing environments to pick up the fix.

The release audit still checks the pinned PyPI packages. Because pip-audit skips direct URLs, CI separately verifies the archive and patched source, checks the upstream revision with OSV, reviews advisories against the last stable baseline, and verifies the installed build. Once a fixed stable release is available, replace the direct references in both manifests with the reviewed release, retire the temporary source checks and rerun CI.

For a focused check, activate a Python 3.11 virtual environment in the project root and run these commands.

```sh
python -m pip install -e ".[dev]"
python -m pytest -q tests/test_overview_map.py tests/test_factory_simulation.py tests/test_business_operations.py tests/test_live_page_updates.py tests/test_approval_selection.py tests/test_live_receipt_guidance.py tests/test_synthetic_quotes.py tests/test_workspace_modes.py
```

Use a separate populated PostgreSQL test database for the full suite. Follow the [verification guide](docs/IMPLEMENTATION_VERIFICATION.md) for the test environment.

<details>
<summary>Historical verification report</summary>

<!-- BEGIN AUTO_METRICS:README_TESTS -->
Run the automated test suite with PostgreSQL enabled. The recorded run on 2026-12-06 had **321 passed**, 0 failed and 0 skipped. See [software verification](docs/software_verification.json) for the environment and tested revision.
<!-- END AUTO_METRICS:README_TESTS -->

</details>

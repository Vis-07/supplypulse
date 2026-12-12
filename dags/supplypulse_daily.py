"""Airflow production DAGs for SupplyPulse scheduled workflows.

Granular, production-grade tasks following the complete 11-step end-to-end operational pipeline:
1. Ingest supplier / ERP updates
2. Ingest orders and shipments
3. Ingest inventory and demand
4. Ingest weather and public logistics signals (incremental Open-Meteo, PortWatch, LPI/GSCPI)
5. Run data-quality contracts and checks
6. Build point-in-time features (features.supplier_daily, features.stockpoint_daily)
7. Check pipeline date consistency (features vs inventory vs scores)
8. Generate demand forecasts (Ensemble, Croston, TSB, Prophet)
9. Score suppliers, shipments, and inventory risk
10. Generate and validate alerts with multi-signal evidence and cooldown
11. Generate evidence, prescriptive mitigations, executive summary, and send notifications

Also includes:
- supplypulse_weekly_retrain: Weekly candidate training and validation
- supplypulse_benchmark_init: Dedicated benchmark dataset ingestion for DataCo and Olist
"""
from __future__ import annotations

from datetime import datetime, timedelta

try:
    from airflow import DAG
    from airflow.operators.bash import BashOperator
except ImportError:
    DAG = None

# Use the mounted source, models and isolated ML dependencies for every task.
PY = 'PYTHONPATH=/app/src "${SUPPLYPULSE_PYTHON:-python}"'
CMD = f"cd /app && {PY} -m supplypulse.pipeline run"
INGEST_CMD = f"cd /app && {PY} -m supplypulse.ingestion.load_all"
ERP_CMD = f"cd /app && {PY} -m supplypulse.ingestion.erp_loader"

DEFAULT_ARGS = {
    "owner": "supplypulse",
    "depends_on_past": False,
    "email_on_failure": False,
    "email_on_retry": False,
    "retries": 2,
    "retry_delay": timedelta(minutes=3),
    "retry_exponential_backoff": True,
    "sla": timedelta(minutes=25),
}

if DAG is not None:
    # -------------------------------------------------------------------------
    # 1. Complete Daily Operational Early-Warning Pipeline DAG
    # -------------------------------------------------------------------------
    with DAG(
        dag_id="supplypulse_daily_pipeline",
        default_args=DEFAULT_ARGS,
        description="Daily operational data ingestion, external context, features, forecasts, scoring, and alerts",
        schedule="0 5 * * *",  # 05:00 UTC daily
        start_date=datetime(2026, 1, 1),
        catchup=False,
        tags=["supplypulse", "production", "daily", "end-to-end"],
    ) as daily_dag:

        # Step 1: Ingest supplier / ERP updates
        t_erp_suppliers = BashOperator(
            task_id="1_ingest_supplier_erp_updates",
            bash_command=f"{CMD} --steps erp_suppliers",
            sla=timedelta(minutes=5),
        )

        # Step 2: Ingest orders and shipments (in production: genuine ERP ingestion; no simulator modification)
        t_erp_orders_shipments = BashOperator(
            task_id="2_ingest_orders_and_shipments",
            bash_command=f"{CMD} --steps erp_orders_shipments",
            sla=timedelta(minutes=5),
        )

        # Step 3: Ingest inventory and demand (genuine operational ingestion)
        t_erp_inventory_demand = BashOperator(
            task_id="3_ingest_inventory_and_demand",
            bash_command=f"{CMD} --steps erp_inventory_demand",
            sla=timedelta(minutes=5),
        )

        # Step 4: External contextual signals (Weather, PortWatch, Economic indicators)
        t_weather = BashOperator(
            task_id="4a_ingest_weather_observations",
            bash_command=f"{INGEST_CMD} weather",
            sla=timedelta(minutes=5),
        )

        t_portwatch = BashOperator(
            task_id="4b_ingest_portwatch_maritime",
            bash_command=f"{INGEST_CMD} portwatch",
            sla=timedelta(minutes=8),
        )

        t_indicators = BashOperator(
            task_id="4c_ingest_economic_indicators",
            bash_command=f"{INGEST_CMD} indicators",
            sla=timedelta(minutes=5),
        )

        # Step 5: Pre-feature data quality contracts & sanity checks (Stage A)
        t_dq_checks = BashOperator(
            task_id="5_run_pre_feature_data_quality_contracts",
            bash_command=f"{CMD} --steps dq_pre",
            sla=timedelta(minutes=10),
        )

        # Step 6: Point-in-time feature engineering
        t_features = BashOperator(
            task_id="6_build_point_in_time_features",
            bash_command=f"{CMD} --steps features",
            sla=timedelta(minutes=15),
        )

        # Step 7: Date consistency verification gate (strictly requires PASS before scoring)
        t_date_consistency = BashOperator(
            task_id="7_verify_date_consistency",
            bash_command=f"cd /app && {PY} -c \"from supplypulse.ingestion.erp_loader import verify_pipeline_date_consistency; res=verify_pipeline_date_consistency(stage='features'); print(res); assert res['status'] == 'PASS', res\"",
            sla=timedelta(minutes=3),
        )

        # Step 8: Demand forecasting
        t_forecast = BashOperator(
            task_id="8_generate_demand_forecasts",
            bash_command=f"{CMD} --steps forecast",
            sla=timedelta(minutes=10),
        )

        # Step 9: Multi-signal risk scoring
        t_scoring = BashOperator(
            task_id="9_score_suppliers_shipments_inventory",
            bash_command=f"{CMD} --steps score",
            sla=timedelta(minutes=10),
        )

        # Step 9b: Full-pipeline date consistency verification gate
        t_full_date_consistency = BashOperator(
            task_id="9b_verify_full_pipeline_date_consistency",
            bash_command=f"cd /app && {PY} -c \"from supplypulse.ingestion.erp_loader import verify_pipeline_date_consistency; res=verify_pipeline_date_consistency(stage='full'); print(res); assert res['status'] == 'PASS', res\"",
            sla=timedelta(minutes=3),
        )

        # Step 9c: Post-model data quality checks (Stage B: features, risk scores, forecasts)
        t_post_model_dq = BashOperator(
            task_id="9c_run_post_model_data_quality_checks",
            bash_command=f"{CMD} --steps dq_post",
            sla=timedelta(minutes=5),
        )

        # Step 10: Multi-signal alerts and validation
        t_alerts = BashOperator(
            task_id="10_generate_and_validate_alerts",
            bash_command=f"{CMD} --steps alerts",
            sla=timedelta(minutes=10),
        )

        # Step 11: Mitigation options, executive summary & notifications
        t_summary_notifications = BashOperator(
            task_id="11_generate_evidence_mitigations_summary",
            bash_command=f"{CMD} --steps summary monitor",
            sla=timedelta(minutes=5),
        )

        # Orchestration Graph: Strict end-to-end lineage
        t_erp_suppliers >> t_erp_orders_shipments >> t_erp_inventory_demand
        [t_erp_inventory_demand, t_weather, t_portwatch, t_indicators] >> t_dq_checks
        t_dq_checks >> t_features >> t_date_consistency >> t_forecast >> t_scoring >> t_full_date_consistency >> t_post_model_dq >> t_alerts >> t_summary_notifications

    # -------------------------------------------------------------------------
    # 2. Weekly Candidate Training & Validation DAG
    # -------------------------------------------------------------------------
    with DAG(
        dag_id="supplypulse_weekly_retrain",
        default_args=DEFAULT_ARGS,
        description="Train and evaluate a candidate bundle without promoting it",
        schedule="0 2 * * 0",  # Every Sunday at 02:00 UTC
        start_date=datetime(2026, 1, 1),
        catchup=False,
        tags=["supplypulse", "mlops", "weekly"],
    ) as weekly_dag:

        t_retrain = BashOperator(
            task_id="retrain_models_and_tune_thresholds",
            bash_command=f"cd /app && {PY} -m supplypulse.models.candidate",
            sla=timedelta(minutes=45),
        )

    # -------------------------------------------------------------------------
    # 3. Static Benchmark Initialization DAG (DataCo & Olist)
    # -------------------------------------------------------------------------
    with DAG(
        dag_id="supplypulse_benchmark_init",
        default_args=DEFAULT_ARGS,
        description="One-time or monthly benchmark logistics ingestion for DataCo and Olist evaluation sets",
        schedule="0 0 1 * *",  # 1st of every month at midnight
        start_date=datetime(2026, 1, 1),
        catchup=False,
        tags=["supplypulse", "benchmarks", "monthly"],
    ) as benchmark_dag:

        t_dataco = BashOperator(
            task_id="ingest_dataco_benchmark",
            bash_command=f"{INGEST_CMD} dataco",
            sla=timedelta(minutes=15),
        )

        t_olist = BashOperator(
            task_id="ingest_olist_benchmark",
            bash_command=f"{INGEST_CMD} olist",
            sla=timedelta(minutes=15),
        )

    # -------------------------------------------------------------------------
    # 4. Interactive Demo Disruption Simulation DAG (Strictly for Demo / Testing)
    # -------------------------------------------------------------------------
    with DAG(
        dag_id="supplypulse_demo_disruption_simulation",
        default_args=DEFAULT_ARGS,
        description="DEMO ONLY: Advance operational timeline and simulate disruptive delays and inventory depletion",
        schedule=None,  # Triggered manually on-demand for presentations / stress tests
        start_date=datetime(2026, 1, 1),
        catchup=False,
        tags=["supplypulse", "demo", "simulation"],
    ) as demo_dag:

        t_demo_advance = BashOperator(
            task_id="advance_operational_disruptions",
            bash_command=f"cd /app && {PY} -c \"from supplypulse.pipeline import advance_operational_data; result=advance_operational_data(); print(result); raise SystemExit(0 if result.get('status') == 'operational_data_advanced' else 1)\"",
            sla=timedelta(minutes=5),
        )

        t_demo_refresh = BashOperator(
            task_id="refresh_demo_pipeline",
            bash_command=f"{CMD} --steps features forecast score alerts summary",
            sla=timedelta(minutes=15),
        )

        t_demo_advance >> t_demo_refresh

"""Dedicated real-time calendar. Never run the legacy batch import against this database."""

from datetime import timedelta

import pendulum
from airflow import DAG
from airflow.operators.bash import BashOperator

for job, schedule in {
    "calendar": "*/5 * * * *",
    "quality": "10 * * * *",
    "recovery": "2-57/5 * * * *",
    "weather": "15 */3 * * *",
    "maritime": "20 5 * * *",
    "news": "25 */6 * * *",
    "economic": "35 5 * * 1",
    "daily": "30 0 * * *",
    "training": "30 1 * * 0",
    "review": "30 2 1 * *",
    "backup": "30 3 * * *",
}.items():
    with DAG(
        "factory_" + job,
        schedule=schedule,
        catchup=False,
        max_active_runs=1,
        start_date=pendulum.datetime(2025, 1, 1, tz="Asia/Kolkata"),
        is_paused_upon_creation=False,
        dagrun_timeout=timedelta(minutes=20),
    ) as dag:
        BashOperator(
            task_id=job,
            retries=0 if job == "recovery" else 1,
            execution_timeout=timedelta(minutes=8) if job in {"news", "weather", "economic", "maritime"} else None,
            retry_delay=timedelta(minutes=2),
            bash_command='"$SUPPLYPULSE_PYTHON" -m supplypulse.streaming.scheduled ' + job,
        )
    globals()[dag.dag_id] = dag

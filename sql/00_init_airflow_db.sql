-- Dedicated database for Apache Airflow metadata to maintain isolation from SupplyPulse DWH
SELECT 'CREATE DATABASE airflow'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'airflow')\gexec


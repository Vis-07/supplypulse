.PHONY: up demo down test clean airflow lint help

help:
	@echo "SupplyPulse Management Commands:"
	@echo "  make up       - Start PostgreSQL, Adminer, MailHog, API, and Dashboard"
	@echo "  make demo     - Run full end-to-end pipeline and launch demo services"
	@echo "  make airflow  - Launch Airflow Webserver (8080) and Scheduler"
	@echo "  make test     - Execute full pytest test suite"
	@echo "  make down     - Stop all containers"
	@echo "  make clean    - Remove all containers, networks, and volumes"

up:
	docker compose --profile app up -d

demo:
	docker compose up -d postgres mailhog
	@echo "Waiting for database readiness..."
	docker compose exec -T postgres sh -c 'until pg_isready -U supplypulse -d supplypulse; do sleep 1; done'
	docker compose --profile setup run --rm pipeline
	docker compose --profile app up -d
	@echo "SupplyPulse Demo is running!"
	@echo "  Dashboard: http://localhost:8050"
	@echo "  API Docs:  http://localhost:8000/docs"
	@echo "  MailHog:   http://localhost:8025"
	@echo "  Adminer:   http://localhost:8081"

airflow:
	docker compose --profile airflow up -d
	@echo "Airflow running at http://localhost:8080 (admin / admin)"

test:
	PYTHONPATH=src pytest -v

lint:
	ruff check src tests

down:
	docker compose --profile app --profile airflow down

clean:
	docker compose --profile app --profile airflow down -v --remove-orphans


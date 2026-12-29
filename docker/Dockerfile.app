# One image for the API, the dashboard and the pipeline (same code, different command).
FROM python:3.11-slim@sha256:07d4824036af339fa1b6ef769cc99d9c10a141769538b52b3b597c84f7a7b535
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends build-essential libgomp1 libjpeg-dev zlib1g-dev && rm -rf /var/lib/apt/lists/*
# Install Python dependencies first so code edits never invalidate package layer cache
COPY pyproject.toml requirements-linux-py311.lock ./
RUN pip install -r requirements-linux-py311.lock
RUN mkdir -p src/supplypulse && touch src/supplypulse/__init__.py && pip install --no-deps -e .
COPY src ./src
COPY sql ./sql
COPY migrations ./migrations
COPY scripts ./scripts
COPY docs/validation_summary.json docs/software_verification.json docs/supplier_warning_holdout.json docs/public_seller_validation.json docs/public_input_manifest.json docs/olist_seller_scorecard.json ./docs/
COPY alembic.ini ./
RUN pip install --no-deps --no-build-isolation -e .
RUN useradd --uid 10001 --create-home appuser && mkdir -p /app/data/models /app/docs && chown -R appuser:appuser /app/data /app/docs
USER appuser
EXPOSE 8000 8050
CMD ["uvicorn", "supplypulse.api.main:app", "--host", "0.0.0.0", "--port", "8000"]

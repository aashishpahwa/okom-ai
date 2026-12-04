.PHONY: setup db db-test migrate test lint typecheck api worker web clean

VENV := .venv
PY := $(VENV)/bin/python
PIP := $(VENV)/bin/pip
DB_URL ?= postgresql://postgres:postgres@localhost:5432/outreach
TEST_DB_URL ?= postgresql://postgres:postgres@localhost:5432/outreach_test

setup:
	python3 -m venv $(VENV)
	$(PIP) install -q --upgrade pip
	$(PIP) install -q -e ".[agents,dev]"
	cd web && npm install
	@echo "Setup complete. Copy .env.example to .env before running."

## Start postgres (system cluster or docker) and create the dev database.
db:
	@pg_ctlcluster 16 main start 2>/dev/null || docker compose up -d postgres || true
	@sleep 1
	@psql "$(DB_URL)" -c 'SELECT 1' >/dev/null 2>&1 || \
		psql "postgresql://postgres:postgres@localhost:5432/postgres" -c 'CREATE DATABASE outreach'
	@$(MAKE) migrate DB_URL="$(DB_URL)"

db-test:
	@psql "postgresql://postgres:postgres@localhost:5432/postgres" \
		-c 'DROP DATABASE IF EXISTS outreach_test' -c 'CREATE DATABASE outreach_test'
	@$(MAKE) migrate DB_URL="$(TEST_DB_URL)"

## Apply every migration in order. Idempotent — migrations are written to re-run safely.
migrate:
	@$(PY) scripts/migrate.py "$(DB_URL)"

test: db-test
	TEST_DATABASE_URL="$(TEST_DB_URL)" $(VENV)/bin/pytest -q

lint:
	$(VENV)/bin/ruff check core api worker tests
	$(VENV)/bin/ruff format --check core api worker tests

typecheck:
	$(VENV)/bin/mypy core api worker
	cd web && npm run typecheck

api:
	$(VENV)/bin/uvicorn api.main:app --reload --port 8000

worker:
	$(PY) -m worker

web:
	cd web && npm run dev

clean:
	rm -rf $(VENV) web/node_modules web/dist .pytest_cache .ruff_cache .mypy_cache
	find . -name __pycache__ -type d -prune -exec rm -rf {} +

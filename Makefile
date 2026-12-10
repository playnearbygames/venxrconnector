# venxr: common commands. Run `make setup` once, then `make dev`.

BACKEND := backend
FRONTEND := frontend
PY := $(BACKEND)/.venv/bin

.PHONY: setup dev backend frontend build test lint format migrate db

setup:            ## Install backend (Python 3.11+) and frontend dependencies
	python3.11 -m venv $(BACKEND)/.venv
	$(PY)/pip install -e "$(BACKEND)[dev]" -r $(BACKEND)/tools/meta_tools/requirements.txt -r $(BACKEND)/tools/google_tools/requirements.txt -r $(BACKEND)/tools/connectors/requirements.txt
	cd $(FRONTEND) && npm ci

db:               ## Start the local Postgres container (first run creates it)
	docker start venxr-postgres 2>/dev/null || docker run -d --name venxr-postgres -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=venxr -p 5432:5432 -v venxr-pgdata:/var/lib/postgresql/data postgres:16

backend:          ## API on :8000 (auto-reload)
	cd $(BACKEND) && .venv/bin/uvicorn app.main:app --reload --port 8000 --reload-dir app

frontend:         ## Vite dev server on :5173 (proxies the API to :8000)
	cd $(FRONTEND) && npm run dev

dev:              ## Backend and frontend together
	$(MAKE) -j2 backend frontend

build:            ## Production frontend build (pre-rendered public pages)
	cd $(FRONTEND) && npm run build

migrate:          ## Apply SQL migrations to DATABASE_URL
	cd $(BACKEND) && .venv/bin/python -m app.db.migrate

test:             ## Backend and frontend tests
	cd $(BACKEND) && .venv/bin/pytest -q
	cd $(FRONTEND) && npm test

lint:             ## Ruff + ESLint + type checks
	cd $(BACKEND) && .venv/bin/ruff check app tests && .venv/bin/ruff format --check app tests
	cd $(FRONTEND) && npm run lint && npm run typecheck

format:           ## Auto-format both apps
	cd $(BACKEND) && .venv/bin/ruff format app tests && .venv/bin/ruff check --fix app tests
	cd $(FRONTEND) && npm run format

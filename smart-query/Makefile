# Smart Query — developer entry points (run from smart-query/).
# Works with GNU make on Linux/macOS and with mingw32-make on Windows.

SHELL := /bin/sh
.DEFAULT_GOAL := help

ADMIN_PORT ?= 8001
QUERY_PORT ?= 8002
# Image tag shared by compose and K8s. Keep in step with deploy/k8s/kustomization.yaml.
VERSION ?= 1.0.0

.PHONY: help install lint typecheck test test-serial migrate migrate-down migrate-check \
	dev-admin dev-query compose-up compose-down mq-up mq-down mq-test \
	export-up export-down export-worker openapi gen-api \
	ci ci-deps-backend ci-deps-frontend ci-lock ci-lint ci-frontend ci-test ci-contract \
	stack-up stack-down

help: ## Show available targets
	@echo "make install       install backend (uv) + frontend (npm) dependencies"
	@echo "make lint          ruff (+format check) and eslint/prettier"
	@echo "make typecheck     mypy + vue-tsc --noEmit"
	@echo "make test          pytest -n 4 (primary; needs PostgreSQL + Redis from deploy/)"
	@echo "make test-serial   pytest without xdist (debugging only, not isolation evidence)"
	@echo "make migrate       alembic upgrade head"
	@echo "make migrate-down  alembic downgrade base"
	@echo "make migrate-check alembic check (models == migrations)"
	@echo "make dev-admin     uvicorn app.admin.main:app on $(ADMIN_PORT)"
	@echo "make dev-query     uvicorn app.query.main:app on $(QUERY_PORT)"
	@echo "make compose-up    start PostgreSQL 16 + Redis 7"
	@echo "make compose-down  stop the local stack"
	@echo "make mq-up         also start RocketMQ 5.x namesrv/broker/proxy (gRPC :8081)"
	@echo "make mq-down       stop the full stack including RocketMQ"
	@echo "make mq-test       run live MQ spike tests (needs mq-up + mq extra)"
	@echo "make export-up     also start Temporal (:7233, UI :8088) and MinIO (:9000)"
	@echo "make export-down   stop the full stack including Temporal/MinIO"
	@echo "make export-worker run the Temporal worker for smq-export"
	@echo "make openapi       re-export docs/openapi/{admin,query}.json from the live apps"
	@echo "make gen-api       generate frontend API types from docs/openapi/*.json"
	@echo "make ci            full CI gate (lock + ruff/mypy + frontend + pytest -n 4 + contract drift)"
	@echo "make ci-lint       backend ruff check/format --check + mypy (CI job 1)"
	@echo "make ci-frontend   frontend lint + vue-tsc + vitest + production build (CI job 2)"
	@echo "make ci-test       backend pytest -n 4 (CI job 3; needs PostgreSQL 16 + Redis 7)"
	@echo "make ci-contract   OpenAPI + SSE contract drift tests (CI job 4)"
	@echo "make stack-up      full local stack from deploy/docker-compose.full.yml"

install:
	cd backend && uv sync
	cd frontend && npm install

lint:
	cd backend && uv run ruff check .
	cd backend && uv run ruff format --check .
	cd frontend && npm run lint

typecheck:
	cd backend && uv run mypy app tests alembic/env.py
	cd frontend && npm run typecheck

test:
	cd backend && uv run pytest -n 4

# Debugging only: a green serial run is not evidence of test isolation.
test-serial:
	cd backend && uv run pytest

migrate:
	cd backend && uv run alembic upgrade head

migrate-down:
	cd backend && uv run alembic downgrade base

migrate-check:
	cd backend && uv run alembic check

dev-admin:
	cd backend && uv run uvicorn app.admin.main:app --reload --host 127.0.0.1 --port $(ADMIN_PORT)

dev-query:
	cd backend && uv run uvicorn app.query.main:app --reload --host 127.0.0.1 --port $(QUERY_PORT)

compose-up:
	cd deploy && COMPOSE_PROJECT_NAME=smq docker compose up -d --wait

compose-down:
	cd deploy && COMPOSE_PROJECT_NAME=smq docker compose down

mq-up:
	cd deploy && COMPOSE_PROJECT_NAME=smq docker compose \
		-f docker-compose.yml -f docker-compose.mq.yml up -d --wait

mq-down:
	cd deploy && COMPOSE_PROJECT_NAME=smq docker compose \
		-f docker-compose.yml -f docker-compose.mq.yml down

mq-test:
	cd backend && uv run pytest tests/test_mq_spike.py --run-mq -v

export-up:
	cd deploy && COMPOSE_PROJECT_NAME=smq docker compose \
		-f docker-compose.yml -f docker-compose.export.yml up -d

export-down:
	cd deploy && COMPOSE_PROJECT_NAME=smq docker compose \
		-f docker-compose.yml -f docker-compose.export.yml down

export-worker:
	cd backend && uv run python -m app.export.worker

openapi:
	cd backend && uv run python scripts/dump_openapi.py

gen-api:
	cd frontend && npm run gen:api

# ---------------------------------------------------------------------------
# CI gate. `.github/workflows/ci.yml` runs exactly these targets — one
# implementation, four jobs — so a green local `make ci` and a green pipeline
# mean the same thing. No image build and no deployment happen here.
# ---------------------------------------------------------------------------

# Runtime + dev dependencies from the lock file. `uv.lock` is not committed
# (README §11): generate it once when absent, then always install --locked so
# the resolved set cannot drift from the file under test.
ci-deps-backend:
	cd backend && { test -f uv.lock || uv lock --preview-features extra-build-dependencies; }
	cd backend && uv sync --locked

# npm on the CI runner crashed twice with "Exit handler never called!", which
# npm itself documents as a bug in npm rather than in the project, and `npm -v`
# printed nothing on that runner. Force the npm major that package.json
# `engines` expects, clear the (possibly cache-restored, possibly corrupt) npm
# cache, and then install. A failing `npm ci` falls back to `npm install` once,
# because the crash is in npm's exit path, not necessarily in the install
# result; every later check (lint/typecheck/test/build) still runs. Evidence
# for each attempt goes to docs/ci-first-run.md — do not skip install or any
# check.
ci-deps-frontend:
	cd frontend && node -v
	cd frontend && npm -v
	cd frontend && { npm install -g npm@10.9.4 || echo "npm reinstall reported failure; continuing to npm -v"; }
	cd frontend && npm -v
	cd frontend && npm cache clean --force
	cd frontend && npm cache verify
	cd frontend && npm config get cache
	cd frontend && npm ci --no-audit --no-fund || \
		(echo "npm ci failed; falling back to npm install (see docs/ci-first-run.md)" && \
		 npm install --no-audit --no-fund)

# Fails if uv.lock disagrees with pyproject.toml. Kept separate so it is obvious
# in the log which invariant broke.
ci-lock:
	cd backend && uv lock --check --preview-features extra-build-dependencies

# CI job 1: backend static analysis.
ci-lint:
	cd backend && uv run ruff check .
	cd backend && uv run ruff format --check .
	cd backend && uv run mypy app tests alembic/env.py

# CI job 2: frontend lint, types, unit tests, then a production build. The
# build is the only step that proves vue-tsc + Vite can emit a bundle.
ci-frontend:
	cd frontend && npm run lint
	cd frontend && npm run typecheck
	cd frontend && npm test
	cd frontend && npm run build

# CI job 3: the full backend suite. Requires PostgreSQL 16 and Redis 7; point
# SMQ_TEST_DATABASE_URL / SMQ_TEST_REDIS_URL at them when not on 5433/6380.
ci-test:
	cd backend && uv run pytest -n 4

# CI job 4: contract drift only. These files assert docs/openapi/*.json equals
# the live schemas and that the SSE artifact matches app/core/contracts.py.
# tests/conftest.py has a session-scoped autouse DB reset, so this still needs
# PostgreSQL + Redis even though the assertions themselves are offline.
ci-contract:
	cd backend && uv run pytest tests/test_openapi_artifacts.py tests/test_sse_contract_artifact.py -q

# Local full gate. CI calls the four sub-targets directly; this target is the
# same sequence, for developers. deps run first so a fresh clone without
# uv.lock generates it before ci-lock checks it.
ci: ci-deps-backend ci-lock ci-deps-frontend ci-lint ci-frontend ci-contract ci-test

# Full local stack (infrastructure + all four backend roles + Nginx + LiteLLM).
stack-up:
	cd deploy && COMPOSE_PROJECT_NAME=smq VERSION=$(VERSION) \
		docker compose -f docker-compose.full.yml up -d --build

stack-down:
	cd deploy && COMPOSE_PROJECT_NAME=smq VERSION=$(VERSION) \
		docker compose -f docker-compose.full.yml down

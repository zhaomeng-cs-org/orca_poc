# Smart Query — developer entry points (run from smart-query/).
# Works with GNU make on Linux/macOS and with mingw32-make on Windows.

SHELL := /bin/sh
.DEFAULT_GOAL := help

ADMIN_PORT ?= 8001
QUERY_PORT ?= 8002

.PHONY: help install lint typecheck test test-serial migrate migrate-down migrate-check \
	dev-admin dev-query compose-up compose-down mq-up mq-down mq-test \
	export-up export-down export-worker openapi gen-api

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

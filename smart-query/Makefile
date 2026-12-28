# Smart Query — developer entry points (run from smart-query/).
# Works with GNU make on Linux/macOS and with mingw32-make on Windows.

SHELL := /bin/sh
.DEFAULT_GOAL := help

ADMIN_PORT ?= 8001
QUERY_PORT ?= 8002

.PHONY: help install lint typecheck test migrate migrate-down migrate-check \
	dev-admin dev-query compose-up compose-down

help: ## Show available targets
	@echo "make install       install backend (uv) + frontend (npm) dependencies"
	@echo "make lint          ruff (+format check) and eslint/prettier"
	@echo "make typecheck     mypy + vue-tsc --noEmit"
	@echo "make test          pytest (needs PostgreSQL + Redis from deploy/)"
	@echo "make migrate       alembic upgrade head"
	@echo "make migrate-down  alembic downgrade base"
	@echo "make migrate-check alembic check (models == migrations)"
	@echo "make dev-admin     uvicorn app.admin.main:app on $(ADMIN_PORT)"
	@echo "make dev-query     uvicorn app.query.main:app on $(QUERY_PORT)"
	@echo "make compose-up    start PostgreSQL 16 + Redis 7"
	@echo "make compose-down  stop the local stack"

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

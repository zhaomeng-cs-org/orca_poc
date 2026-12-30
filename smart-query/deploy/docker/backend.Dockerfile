# syntax=docker/dockerfile:1.7
#
# One backend image, four roles. The role is chosen at run time by the command
# (compose `command:` or a Kubernetes `args:`), never by a second image:
#
#   app.admin         uvicorn app.admin.main:app --port 8001
#   app.query         uvicorn app.query.main:app  --port 8002
#   app.export.worker python -m app.export.worker
#   app.outbox.relay  python -m app.outbox.relay
#
# Build context is the `smart-query/` directory (the parent of backend/):
#   docker build -f deploy/docker/backend.Dockerfile -t smq/backend:1.0.0 .
#
# PREREQUISITE: `backend/uv.lock` must exist in the build context. It is not
# committed (README §11: the repository proxy rejects the ~1 MB file), so run
# `cd backend && uv lock` before building. `uv sync --frozen` then guarantees
# the image contains exactly the locked versions.
#
# The interpreter version is pinned to the same 3.12 line as pyproject.toml.

# --------------------------------------------------------------------------
# Stage 1: resolve and install runtime dependencies into /app/.venv
# --------------------------------------------------------------------------
FROM python:3.12-slim AS builder

# uv is installed as a pinned wheel rather than a copied binary so the builder
# does not depend on a second registry path. Keep this version in step with
# developers' local uv; `uv lock --check` is what actually guards the lock.
ARG UV_VERSION=0.9.28
RUN pip install --no-cache-dir "uv==${UV_VERSION}"

# Compile bytecode once at build time instead of on every container start, and
# copy (not hardlink) from the uv cache because it lives on another layer.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app
# pyproject.toml alone is not enough: --frozen requires the lock next to it.
COPY backend/pyproject.toml backend/uv.lock ./
# --no-dev: ruff/mypy/pytest/locust stay out of the runtime image.
# --no-install-project: pyproject sets `package = false`; there is no wheel.
# --frozen: never re-resolve; fail if uv.lock disagrees with pyproject.toml.
RUN uv sync --frozen --no-dev --no-install-project

# --------------------------------------------------------------------------
# Stage 2: runtime image (no compiler, no uv, no dev dependencies)
# --------------------------------------------------------------------------
FROM python:3.12-slim AS runtime

ARG VERSION=1.0.0
LABEL org.opencontainers.image.title="smq-backend" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.description="Smart Query backend (admin/query/export/relay roles)"

# curl is used by HEALTHCHECK and by Kubernetes readiness exec probes; procps
# provides pgrep for the worker/relay liveness probes. No build toolchain is
# installed, so a stray sdist dependency would fail loudly instead of silently
# pulling gcc into production.
RUN apt-get update \
    && apt-get install --no-install-recommends -y ca-certificates curl procps \
    && rm -rf /var/lib/apt/lists/*

# Unprivileged runtime user. A fixed uid/gid keeps volume ownership and
# Kubernetes securityContext runAsUser predictable across rebuilds.
RUN groupadd --gid 10001 smq \
    && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin smq

WORKDIR /app
# Runtime dependencies (already compiled/synced) come from the builder.
COPY --from=builder --chown=root:root /app/.venv /app/.venv
# Application code and migrations. Migrations are included so the same image can
# run `alembic upgrade head` as a Kubernetes Job; they are never run on startup.
COPY --chown=root:root backend/app ./app
COPY --chown=root:root backend/alembic ./alembic
COPY --chown=root:root backend/alembic.ini ./
COPY --chown=root:root deploy/docker/healthcheck.py ./healthcheck.py

ENV PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    # The probe defaults to 8001 (admin). compose/K8s set this per role.
    SMQ_HEALTHCHECK_PORT=8001 \
    SMQ_HEALTHCHECK_MODE=live

USER 10001:10001

# Both HTTP roles expose one of these; workers expose neither but override the
# healthcheck (compose `healthcheck.disable`, K8s exec probe).
EXPOSE 8001 8002

# Liveness-only: the endpoint answers 200 whenever the process is serving.
# Readiness (dependency checks) is evaluated by the orchestrator, not by Docker.
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 \
    CMD ["python", "/app/healthcheck.py", "live"]

# Default role is admin-svc; every other role overrides the command.
CMD ["uvicorn", "app.admin.main:app", "--host", "0.0.0.0", "--port", "8001"]

# syntax=docker/dockerfile:1.7
#
# Static frontend: Node builds the Vue app, Nginx serves the artefacts. The
# production image never runs the Vite dev server.
#
# Build context is the `smart-query/` directory so the build can read both the
# frontend sources and the checked-in OpenAPI artefacts that `npm run build`
# consumes via `gen:api` (it reads ../docs/openapi/*.json relative to frontend/).
#
#   docker build -f deploy/docker/frontend.Dockerfile -t smq/frontend:1.0.0 .

# --------------------------------------------------------------------------
# Stage 1: build the static bundle
# --------------------------------------------------------------------------
FROM node:22-alpine AS build

ARG VERSION=1.0.0
WORKDIR /app

# `npm ci` installs exactly package-lock.json; copy only manifests first so
# source edits do not invalidate the dependency layer.
COPY frontend/package.json frontend/package-lock.json ./frontend/
RUN cd frontend && npm ci --no-audit --no-fund

# `prebuild` -> `gen:api` reads ../docs/openapi/admin.json and query.json, so
# the docs tree must sit next to frontend/ exactly as it does in the repo.
COPY docs/openapi ./docs/openapi
COPY frontend ./frontend

# `npm run build` runs vue-tsc --noEmit first, so a type error fails the image
# build instead of shipping a broken bundle.
RUN cd frontend && npm run build

# --------------------------------------------------------------------------
# Stage 2: Nginx static host
# --------------------------------------------------------------------------
FROM nginx:1.27-alpine AS runtime

ARG VERSION=1.0.0
LABEL org.opencontainers.image.title="smq-frontend" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.description="Smart Query static frontend + reverse proxy"

# Main config plus the site file that carries the SSE and body-size rules.
# The site file is the only thing most deployments need to copy/override.
COPY deploy/nginx/nginx.conf /etc/nginx/nginx.conf
COPY deploy/nginx/conf.d/smq.conf /etc/nginx/conf.d/default.conf
COPY deploy/nginx/conf.d/proxy_common.inc /etc/nginx/conf.d/proxy_common.inc
COPY deploy/nginx/conf.d/proxy_headers.inc /etc/nginx/conf.d/proxy_headers.inc
COPY --from=build /app/frontend/dist /usr/share/nginx/html

# Unprivileged listen port: the container does not need CAP_NET_BIND_SERVICE.
EXPOSE 8080

# `nginx -t` semantics: the container is alive while the master and workers are.
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD wget -q -O /dev/null http://127.0.0.1:8080/healthz || exit 1

CMD ["nginx", "-g", "daemon off;"]

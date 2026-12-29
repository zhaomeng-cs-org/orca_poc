# Smart Query — Kubernetes deployment skeleton

This directory is the **deployment authority** for image names, ports and
environment-variable names. `deploy/docker-compose.full.yml` mirrors it for
local end-to-end runs. The intentional differences are listed in the top-level
README "部署" section.

## What is here

| File | Purpose |
| --- | --- |
| `namespace.yaml` | the `smq` namespace |
| `configmap.yaml` | non-secret `SMQ_*` settings shared by all backend roles |
| `secret.example.yaml` | **placeholders only**; not applied by kustomize |
| `admin.yaml` | admin-svc Deployment + Service (`:8001`) |
| `query.yaml` | query-svc Deployment + Service (`:8002`) |
| `export-worker.yaml` | Temporal export worker (no Service) |
| `outbox-relay.yaml` | `cp_outbox` → RocketMQ relay (no Service) |
| `frontend.yaml` | Nginx static host + Service (`:8080`) |
| `ingress.yaml` | ingress-nginx → frontend Service |
| `migrate-job.yaml` | one-shot `alembic upgrade head`, applied separately |
| `kustomization.yaml` | `kubectl apply -k deploy/k8s` (everything except Secret/Job) |

## Middleware expected to exist

These manifests assume the middleware is reachable under stable service names.
Compose starts all of it locally; in a cluster the platform team supplies it
(or you add its manifests under a separate `deploy/k8s/infra/` tree):

| Component | Service name assumed by ConfigMap | Port |
| --- | --- | --- |
| PostgreSQL 16 (app DB + separate `temporal` DB) | `smq-postgres.smq.svc` | 5432 |
| Redis 7 | `smq-redis.smq.svc` | 6379 |
| Temporal frontend | `smq-temporal.smq.svc` | 7233 |
| RocketMQ 5.x gRPC proxy | `smq-rocketmq-proxy.smq.svc` | 8081 |
| RocketMQ namesrv (backlog probe, optional) | `smq-rocketmq-namesrv.smq.svc` | 9876 |
| MinIO / S3 | `smq-minio.smq.svc` | 9000 |
| LiteLLM gateway | `smq-litellm.smq.svc` | 4000 |

## Deploy order

```bash
# 1. Build and push the two images with the SAME tag.
cd smart-query/backend && uv lock          # uv.lock is not committed
cd ../..
VERSION=1.0.0 docker build -f deploy/docker/backend.Dockerfile  -t smq/backend:1.0.0  .
VERSION=1.0.0 docker build -f deploy/docker/frontend.Dockerfile -t smq/frontend:1.0.0 .
docker push smq/backend:1.0.0 && docker push smq/frontend:1.0.0

# 2. Namespace + config; create the Secret from your secret store.
kubectl apply -f deploy/k8s/namespace.yaml
kubectl apply -f deploy/k8s/configmap.yaml
kubectl -n smq create secret generic smq-backend-secret \
  --from-literal=SMQ_DATABASE_URL='postgresql+asyncpg://...' \
  --from-literal=SMQ_REDIS_URL='redis://...' \
  --from-literal=SMQ_JWT_SECRET="$(openssl rand -hex 32)" \
  --from-literal=SMQ_BOOTSTRAP_ADMIN_PASSWORD='...' \
  --from-literal=SMQ_STORAGE_SECRET='{"username":"...","password":"..."}' \
  --from-literal=SMQ_LITELLM_API_KEY='...'

# 3. Migrate, then roll out the workloads.
kubectl apply -f deploy/k8s/migrate-job.yaml
kubectl -n smq wait --for=condition=complete job/smq-migrate --timeout=10m
kubectl apply -k deploy/k8s
```

## Probes

- **Liveness** — process only: `tcpSocket` on the app port for admin/query, an
  exec `pgrep` for the two workers, `GET /healthz` (static 200) for Nginx.
- **Readiness** — dependency state: `healthcheck.py readiness` parses
  `/healthz` and fails unless `checks.database` and `checks.redis` are both
  `ok`. A pod with a dead dependency leaves the Service instead of serving 500s.

## Secrets

No real credential is in this directory. `secret.example.yaml` uses
`change-me` placeholders and is excluded from `kustomization.yaml`. Use
External Secrets, SOPS, or the platform's secret manager; never commit the
rendered Secret.

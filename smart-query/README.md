# 智能问数 Smart Query · M0

M0 只交付**可运行、可迁移、可鉴权**的工程骨架：两个独立 FastAPI 服务、三版 Alembic 基线迁移、JWT + RBAC 全链路、权限指纹缓存、pytest 端到端用例，以及可构建的 Vue 3 + TS 前端空壳。业务能力（数据源 / 语义层 / 指标 / Agent / 发布 / SQL 执行）从 M1 开始，本里程碑不实现。

## 1. 服务拓扑

| 服务 | 入口 | 路由前缀 | 默认端口 | 职责 |
| --- | --- | --- | --- | --- |
| `admin-svc` | `app.admin.main:app` | `/api/v1/admin/**` | 8001 | 控制面：登录、RBAC、后续的数据源/语义层/指标/发布管理 |
| `query-svc` | `app.query.main:app` | `/api/v1/query/**` | 8002 | 数据面：后续的会话、Agent、SSE、SQL 执行；只按 `release_id` 读快照 |

两者是**两个独立 ASGI app、两个独立 uvicorn 进程**，共享 `app/core`、`app/models`、同一个 PostgreSQL 与 Redis。生产拓扑中 Nginx 作为统一入口反代两个上游（M1+ 部署时加入；M0 本地开发直连 8001/8002）。各自只注册自己的路由前缀（测试中有断言）。每个服务都暴露：

- `GET /healthz`：进程存活 + DB 探活（DB 不可用时返回 `status=degraded`，仍 200）+ Redis 探活；
- `GET <prefix>/docs`、`<prefix>/openapi.json`：OpenAPI 文档。

## 2. 目录结构

```
smart-query/
├── Makefile                 # lint / typecheck / test / migrate / dev-admin / dev-query
├── .env.example             # 后端 SMQ_* 与前端 VITE_* 配置样例
├── README.md
├── deploy/docker-compose.yml# PostgreSQL 16 + Redis 7（带 healthcheck）
├── backend/
│   ├── pyproject.toml       # uv 管理；ruff / mypy(strict) / pytest 配置
│   ├── alembic.ini
│   ├── alembic/
│   │   ├── env.py           # 异步 Alembic，SMQ_DATABASE_URL 注入
│   │   └── versions/        # 0001 RBAC、0002 语义层、0003 会话审计配额
│   ├── app/
│   │   ├── core/            # config / db / redis / security / rbac / errors / logging / bootstrap / app_factory
│   │   ├── models/          # base(mixins) / rbac / semantic / query
│   │   ├── schemas/         # Pydantic 契约
│   │   ├── services/        # auth 用例
│   │   ├── admin/           # admin-svc：main.py + api/v1/{auth,rbac}.py
│   │   └── query/           # query-svc：main.py + api/v1/ping.py
│   └── tests/               # pytest-asyncio + httpx AsyncClient
└── frontend/                # Vue 3 + TS + Vite + Pinia + Vue Router（空壳）
    └── src/{api,router,stores,views,assets}
```

M1+ 的预留位：`app/services`（数据源/语义层/指标）、`app/query`（Agent/SSE）、`app/core` 中 Redis 锁/限流接入点；依赖清单里以注释形式固定了 LiteLLM / AgentScope / Temporal / RocketMQ / sqlglot（M0 不安装）。

## 3. 快速开始

前置：Python 3.12、[uv](https://docs.astral.sh/uv/)、Node.js 20+、Docker Compose v2（Podman 用户配置 `docker` 别名或使用 `podman compose` 亦可，compose 文件不含 Docker 专有特性）。

```bash
cd smart-query
cp .env.example .env                 # 修改 SMQ_JWT_SECRET 与初始管理员密码
make compose-up                      # PostgreSQL 16 (5433) + Redis 7 (6380)
make install                         # uv sync + npm install
make migrate                         # alembic upgrade head
make dev-admin                       # http://127.0.0.1:8001/api/v1/admin/docs
make dev-query                       # http://127.0.0.1:8002/api/v1/query/docs
cd frontend && npm run dev           # http://127.0.0.1:5173（/api/v1/* 已代理到 8001/8002）
```

> 宿主端口使用 **5433 / 6380**（而非 5432 / 6379），compose、`.env.example` 与测试代码保持一致，便于与机器上其它 PostgreSQL/Redis 共存。

启动 `admin-svc` 时执行幂等 seed：默认租户、25 个权限点、`super_admin` 角色、超级管理员用户（邮箱/密码来自 `SMQ_BOOTSTRAP_ADMIN_*`）。`query-svc` 不 seed、不写 RBAC。

登录示例：

```bash
curl -s http://127.0.0.1:8001/api/v1/admin/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@smq.io","password":"ChangeMe123!"}'
# -> {"access_token":"...","token_type":"bearer","expires_in":3600,"perm_fp":"...","user":{...}}

curl -s http://127.0.0.1:8001/api/v1/admin/rbac/permissions \
  -H "Authorization: Bearer <token>"
```

## 4. 配置（`SMQ_` 前缀）

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `SMQ_DATABASE_URL` | `postgresql+asyncpg://smq:smq@localhost:5433/smq` | 自动补 `+asyncpg` |
| `SMQ_REDIS_URL` | `redis://localhost:6380/0` | 权限指纹缓存 |
| `SMQ_RBAC_FINGERPRINT_MODE` | `degrade` | Redis 故障时的策略：`degrade` 回源 DB；`strict` 返回 503 |
| `SMQ_REDIS_PERM_TTL_SECONDS` | `300` | 指纹快照 TTL |
| `SMQ_JWT_SECRET` / `SMQ_ACCESS_TOKEN_TTL_MINUTES` | 开发值 / `60` | HS256 密钥与有效期，生产必须覆盖 |
| `SMQ_BOOTSTRAP_*` | `default` / `admin@smq.io` / `ChangeMe123!` | seed 租户与超管 |
| `SMQ_ADMIN_PORT` / `SMQ_QUERY_PORT` | `8001` / `8002` | 供 Makefile / 部署引用 |
| `SMQ_CORS_ORIGINS` | 空 | 逗号分隔，前端联调时设为 `http://localhost:5173` |

后端从 `.env` 读取（在 `backend/` 下运行时也会尝试 `../.env`）。前端使用 `VITE_ADMIN_API_BASE` / `VITE_QUERY_API_BASE`，默认走相对路径由 Vite 代理。

## 5. 数据库与迁移

两个 schema：

- `cp_*`：控制面（RBAC / 语义层 / 指标 / 发布 / 配额策略）；
- `dp_*`：数据面（会话 / 轮次 / SQL / 反馈 / 审计 / 配额用量）。

三版迁移，均支持 `upgrade` / `downgrade` 重放（空库 `upgrade head → downgrade base → upgrade head` 已验证）：

| 版本 | 表 |
| --- | --- |
| `0001_rbac_and_tenancy` | `cp_tenant, cp_user, cp_role, cp_permission, cp_role_permission, cp_user_role` |
| `0002_semantic_layer_and_releases` | `cp_datasource, cp_semantic_model, cp_semantic_table, cp_semantic_column, cp_metric, cp_metric_lineage, cp_synonym, cp_agent_config, cp_prompt_template, cp_eval_set, cp_eval_case, cp_release, cp_release_target` |
| `0003_sessions_audit_quotas` | `cp_quota_policy, dp_query_session, dp_query_turn, dp_query_sql, dp_query_feedback, dp_audit_query_log, dp_quota_usage` |

约定：

- 除 `cp_tenant` 外**所有表都带 `tenant_id`**（FK → `cp_tenant.id`，ON DELETE CASCADE，带索引）。
- 主键统一 UUID（应用侧 `uuid4`），`created_at` / `updated_at` 均有 `server_default now()`；关联表 `cp_user_role` / `cp_role_permission` 单独建表（`cp_user_role` 为任务要求的用户-角色关联表名）。
- 命名约定统一（`pk_/fk_/uq_/ix_`），保证 autogenerate 无噪声；`alembic check` 输出 `No new upgrade operations detected.`
- `cp_release` 是**不可变快照**：`release_id`（UUID, unique）是对外唯一句柄，`content` JSONB 冻结发布内容，重新发布产生新行；`cp_release_target` 通过 `release_id` 关联，数据面只按 `release_id` 读取。
- `release_id`、`sql_hash`、`dp_quota_usage(tenant_id, policy_id, period_start)` 等均建了唯一索引。

常用命令：

```bash
make migrate          # alembic upgrade head
make migrate-down     # alembic downgrade base
make migrate-check    # alembic check（模型与迁移零差异）
```

## 6. 鉴权与 RBAC

**Token**：HS256，claims 为 `sub / tenant_id / jti / perm_fp / iss / iat / exp`。`perm_fp` 是登录时权限集合的 SHA-256 指纹。

**接口**

- `POST /api/v1/admin/auth/login`：邮箱 + 密码（argon2），可选 `tenant_code`；错误统一 `401 SMQ-AUTH-001`，避免用户枚举。
- `GET /api/v1/admin/auth/me`
- `GET /api/v1/admin/auth/me/permissions`：返回权限列表与 `perm_fp`。
- `GET /api/v1/admin/rbac/permissions`：受保护示例，要求 `cp:permission:read`。
- `GET /api/v1/query/whoami`：数据面受保护示例，要求 `dp:query:read`（证明 RBAC 在两个服务上一致生效）。

**权限点**：`资源域:资源:动作`，如 `cp:datasource:read`、`cp:release:publish`、`dp:query:execute`，目录在 `app/core/permissions.py`，启动时同步入库。业务接口一律使用：

```python
principal: Annotated[Principal, Depends(require_permission("cp:datasource:read"))]
```

`is_superuser=true` 的用户直接放行；其余按权限集合判定，失败返回 `403 SMQ-RBAC-001`。

**权限指纹缓存**：`smq:permfp:{user_id}` 存 `PrincipalSnapshot` JSON（权限集合 + 指纹 + 状态，TTL 300s）。

1. 登录：计算快照 → 写 Redis（Redis 故障仅告警，不阻断登录）→ 签发带 `perm_fp` 的 token。
2. 请求：优先读 Redis；未命中回源 DB 并回填；token 的 `perm_fp` 与当前快照不一致 → `401 SMQ-AUTH-006`，要求重新登录。
3. RBAC / 用户状态变更：调用 `app.core.rbac.invalidate_permissions(cache, user_id)`（M1 的角色管理接口必须调用），下一次请求回源，旧 token 立即失效。
4. **Redis 不可用**：`SMQ_RBAC_FINGERPRINT_MODE=degrade`（默认）时每条受保护请求直接回源 PostgreSQL，鉴权仍然正确但 QPS 下降；`strict` 时返回 `503 SMQ-RBAC-002`（fail-closed）。`/healthz` 的 `checks.redis` 会显示 `unavailable`。

> 设计取舍：指纹绑定在 token 上，权限变更后需要重新登录换取新 token；换来的是 RBAC 变更即时生效、无需维护 token 黑名单。若架构侧希望"变更后自动续期"，需要调整契约（见 §9）。

## 7. 测试

```bash
make test
```

- `pytest` + `pytest-asyncio` + `httpx.AsyncClient` + `asgi-lifespan`，真实走 ASGI 与 PostgreSQL/Redis。
- 会话开始时 DROP/CREATE 独立测试库 `smq_test`，执行 `alembic upgrade head`，并 flush Redis DB 15 —— 可重复运行。
- 覆盖：登录成功 / 密码错误 / 未知租户、缺 token 401、坏 token 401、无权限 403、授权 200、`/me` 与 `/me/permissions`、RBAC 变更后旧 token 失效、禁用用户、健康检查、请求 ID 回显、错误信封、两个服务路由前缀隔离、query-svc 的 RBAC 校验。
- 依赖 compose 中的 PostgreSQL（5433）与 Redis（6380）；默认使用测试库 `smq_test` 与 Redis DB 15，可用 `SMQ_TEST_DATABASE_URL` / `SMQ_TEST_REDIS_URL` 覆盖（会话开始会 DROP/CREATE 测试库，切勿指向真实库）。

## 8. 依赖版本

- 后端由 `uv sync` 解析并生成本地 `backend/uv.lock`；该文件**未入库**（仓库所在网络的推送体积上限约 100KB，`uv.lock` 超出），如需严格锁定请在可推送的环境执行 `git add -f backend/uv.lock` 后提交。`pyproject.toml` 已给出上下界约束。
- 前端 `frontend/package-lock.json` 已入库，`npm ci` 可复现安装。

## 9. lint / 类型检查

```bash
make lint        # ruff check + ruff format --check + eslint + prettier
make typecheck   # mypy(strict, app/tests/alembic env) + vue-tsc --noEmit
```

## 10. 契约待确认 / 已知限制

- M0 新增的 M0-only 契约（`TokenResponse`、`PermissionsResponse` 字段名、`/auth/me/permissions` 路径、错误信封 `{"error":{"code","message","details"}}`）为**初版**，待架构侧确认后再固化；M0 未定义任何 SSE 事件名。
- 权限点命名采用 `cp:/dp:` 前缀，M1 若调整资源粒度需同步 `DEFAULT_PERMISSIONS` 与迁移 seed。
- 用户禁用 / 角色变更目前没有管理接口（M1），失效依赖调用 `invalidate_permissions()`；在 TTL 内若未显式失效，权限变更最多延迟 `SMQ_REDIS_PERM_TTL_SECONDS`。
- Redis 仅用于权限指纹缓存；分布式锁/限流（Redis 定位）在 M1/M2 接入，M0 不预置业务逻辑。
- 前端仅空壳：登录页 + 概览页 + 404，无业务页面；接口基址通过 Vite 代理。
- M0 未接入 LiteLLM / AgentScope / Temporal / RocketMQ；业务代码中禁止任何厂商 SDK。

## 11. 里程碑

- **M0（本次）**：骨架、双服务、三版迁移、JWT + RBAC、权限指纹、测试、compose、前端空壳。
- **M1**：数据源 / 语义层 / 指标管理、发布快照生成。
- **M2**：Agent + SSE + 发布生效、Temporal / RocketMQ 编排。
- **M3**：SQL 安全与执行、配额与审计闭环。

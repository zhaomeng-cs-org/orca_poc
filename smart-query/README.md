# 智能问数 Smart Query · M0

M0 只交付**可运行、可迁移、可鉴权**的工程骨架：两个独立 FastAPI 服务、四版 Alembic 迁移（含一次权限码归一化数据迁移）、JWT + RBAC 全链路、权限指纹缓存、refresh token 轮换与吊销、pytest 端到端用例，以及可构建的 Vue 3 + TS 前端空壳。业务能力（数据源 / 语义层 / 指标 / Agent / 发布 / SQL 执行）从 M1 开始，本里程碑不实现。

> 本轮修订落实了架构侧确认的 5 项契约变更：统一响应/错误信封、扁平权限接口、`resource:action` 权限码、租户仅在登录时解析、access 30min / refresh 8h 与 refresh 轮换吊销。契约细节见 §6。

## 1. 服务拓扑

| 服务 | 入口 | 路由前缀 | 默认端口 | 职责 |
| --- | --- | --- | --- | --- |
| `admin-svc` | `app.admin.main:app` | `/api/v1/admin/**` | 8001 | 控制面：登录 / 刷新、RBAC、后续的数据源/语义层/指标/发布管理 |
| `query-svc` | `app.query.main:app` | `/api/v1/query/**` | 8002 | 数据面：后续的会话、Agent、SSE、SQL 执行；只按 `release_id` 读快照 |

两者是**两个独立 ASGI app、两个独立 uvicorn 进程**，共享 `app/core`、`app/models`、同一个 PostgreSQL 与 Redis。生产拓扑中 Nginx 作为统一入口反代两个上游（M1+ 部署时加入；M0 本地开发直连 8001/8002）。各自只注册自己的路由前缀（测试中有断言）。每个服务都暴露：

- `GET /healthz`：进程存活 + DB 探活（DB 不可用时返回 `status=degraded`，仍 200）+ Redis 探活；
- `GET <prefix>/docs`、`<prefix>/openapi.json`：OpenAPI 文档（含错误信封与响应示例）。

错误响应在两个服务上**结构完全一致**，`SMQ-COMMON-*` / `SMQ-AUTH-*` / `SMQ-RBAC-*` 错误码语义也一致。

## 2. 目录结构

```
smart-query/
├── Makefile                 # lint / typecheck / test / migrate / dev-admin / dev-query
├── .env.example             # 后端 SMQ_* 与前端 VITE_* 配置样例
├── README.md
├── deploy/docker-compose.yml# PostgreSQL 16 + Redis 7（带 healthcheck）
├── backend/
│   ├── pyproject.toml       # uv 管理；依赖精确固定；ruff / mypy(strict) / pytest 配置
│   ├── alembic.ini
│   ├── alembic/
│   │   ├── env.py           # 异步 Alembic，SMQ_DATABASE_URL 注入
│   │   └── versions/        # 0001 RBAC、0002 语义层、0003 会话审计配额、0004 权限码归一化
│   ├── app/
│   │   ├── core/            # config / db / redis / security / rbac / errors / contracts / logging / bootstrap / app_factory
│   │   ├── models/          # base(mixins) / rbac / semantic / query
│   │   ├── schemas/         # auth / common(error envelope) 等 Pydantic 契约
│   │   ├── services/        # auth 用例（登录、刷新轮换、吊销）
│   │   ├── admin/           # admin-svc：main.py + api/v1/{auth,rbac}.py
│   │   └── query/           # query-svc：main.py + api/v1/ping.py
│   └── tests/               # pytest-asyncio + httpx AsyncClient（31 条用例）
└── frontend/                # Vue 3 + TS + Vite + Pinia + Vue Router（空壳）
    └── src/
        ├── api/             # client.ts（统一信封解析）、auth.ts（契约类型）
        ├── stores/          # auth.ts、permission.ts（Set<string> + has(code)）
        ├── router/ views/ assets/
```

M1+ 的预留位：`app/services`（数据源/语义层/指标）、`app/query`（Agent/SSE）、`app/core` 中 Redis 锁/限流接入点；依赖清单里以注释形式固定了 LiteLLM / AgentScope / Temporal / RocketMQ / sqlglot（M0 不安装）。

## 3. 快速开始

前置：Python 3.12、[uv](https://docs.astral.sh/uv/)、Node.js 20+、Docker Compose v2 或 podman-compose 1.x。

> **验证环境**：本轮全部验证在 **Podman** 上完成（`postgres:16-alpine` + `redis:7`，宿主端口 5433/6380），机器上无 Docker CLI。`deploy/docker-compose.yml` 只使用 podman-compose 同样支持的字段（不写顶层 `name:`，项目名由 Makefile 的 `COMPOSE_PROJECT_NAME=smq` 提供），Podman 用户可执行 `COMPOSE_PROJECT_NAME=smq podman compose -f deploy/docker-compose.yml up -d`；Makefile 的 `compose-*` 目标仍调用 `docker compose`，可在 Podman 机器上把 `docker` 配成 `podman` 别名。

```bash
cd smart-query
cp .env.example .env                 # 修改 SMQ_JWT_SECRET 与初始管理员密码
make compose-up                      # PostgreSQL 16 (5433) + Redis 7 (6380)
make install                         # uv sync + npm install
make migrate                         # alembic upgrade head（含 0004 权限码归一化）
make dev-admin                       # http://127.0.0.1:8001/api/v1/admin/docs
make dev-query                       # http://127.0.0.1:8002/api/v1/query/docs
cd frontend && npm run dev           # http://127.0.0.1:5173（/api/v1/* 已代理到 8001/8002）
```

> 宿主端口使用 **5433 / 6380**（而非 5432 / 6379），compose、`.env.example` 与测试代码保持一致，便于与机器上其它 PostgreSQL/Redis 共存。

启动 `admin-svc` 时执行幂等 seed：默认租户、**26 个权限点**（`resource:action`）、`super_admin` 角色、超级管理员用户（邮箱/密码来自 `SMQ_BOOTSTRAP_ADMIN_*`）。seed 对已存在的权限行做 upsert（同步名称/描述/资源/动作），因此重复启动安全。`query-svc` 不 seed、不写 RBAC。

```bash
# 登录：tenant_code 可省略（默认 default），只在登录时解析一次并写入 token
curl -s http://127.0.0.1:8001/api/v1/admin/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"admin@smq.io","password":"ChangeMe123!"}'
# -> {"access_token":"...","refresh_token":"...","token_type":"bearer","expires_in":1800,
#     "user":{"id":"...","username":"admin@smq.io","display_name":"Super Admin"},
#     "tenant":{"id":"...","code":"default"}}

# 刷新：单次使用，旧的 refresh token 立即失效（轮换）
curl -s http://127.0.0.1:8001/api/v1/admin/auth/refresh \
  -H 'Content-Type: application/json' \
  -d '{"refresh_token":"<refresh_token>"}'

curl -s http://127.0.0.1:8001/api/v1/admin/auth/me/permissions \
  -H "Authorization: Bearer <access_token>"
```

## 4. 配置（`SMQ_` 前缀）

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `SMQ_DATABASE_URL` | `postgresql+asyncpg://smq:smq@localhost:5433/smq` | 自动补 `+asyncpg` |
| `SMQ_REDIS_URL` | `redis://localhost:6380/0` | 权限指纹缓存 + refresh 吊销表 |
| `SMQ_RBAC_FINGERPRINT_MODE` | `degrade` | Redis 故障时的策略：`degrade` 回源 DB；`strict` 返回 503 |
| `SMQ_REDIS_PERM_TTL_SECONDS` | `300` | 指纹快照 TTL |
| `SMQ_JWT_SECRET` | 开发值 | HS256 密钥，生产必须覆盖（≥32 字符） |
| `SMQ_ACCESS_TOKEN_TTL_MINUTES` | `30` | access token 有效期（`expires_in=1800`） |
| `SMQ_REFRESH_TOKEN_TTL_HOURS` | `8` | refresh token 有效期 |
| `SMQ_BOOTSTRAP_*` | `default` / `admin@smq.io` / `ChangeMe123!` | seed 租户与超管 |
| `SMQ_ADMIN_PORT` / `SMQ_QUERY_PORT` | `8001` / `8002` | 供 Makefile / 部署引用 |
| `SMQ_CORS_ORIGINS` | 空 | 逗号分隔，前端联调时设为 `http://localhost:5173` |

后端从 `.env` 读取（在 `backend/` 下运行时也会尝试 `../.env`）。前端使用 `VITE_ADMIN_API_BASE` / `VITE_QUERY_API_BASE`，默认走相对路径由 Vite 代理。

## 5. 数据库与迁移

两个 schema：

- `cp_*`：控制面（RBAC / 语义层 / 指标 / 发布 / 配额策略）；
- `dp_*`：数据面（会话 / 轮次 / SQL / 反馈 / 审计 / 配额用量）。

四版迁移，均支持 `upgrade` / `downgrade` 重放（空库 `upgrade head → downgrade base → upgrade head` 已验证）：

| 版本 | 内容 |
| --- | --- |
| `0001_rbac_and_tenancy` | `cp_tenant, cp_user, cp_role, cp_permission, cp_role_permission, cp_user_role` |
| `0002_semantic_layer_and_releases` | `cp_datasource, cp_semantic_model, cp_semantic_table, cp_semantic_column, cp_metric, cp_metric_lineage, cp_synonym, cp_agent_config, cp_prompt_template, cp_eval_set, cp_eval_case, cp_release` |
| `0003_sessions_audit_quotas` | `cp_quota_policy, dp_query_session, dp_query_turn, dp_query_sql, dp_query_feedback, dp_audit_query_log, dp_quota_usage` |
| `0004_permission_code_normalization` | **数据迁移**：权限码去 `cp:/dp:` 前缀、按新目录重命名并补齐 26 个权限点（不改表结构） |

`0004` 的行为（已在带旧数据的库上验证）：

- 19 个有对应关系的旧码**原地重命名**（role-link 保留）；若同租户已存在目标码，则把旧码的 role-link 合并到目标行后删除旧行（`ON CONFLICT DO NOTHING` 去重），不会产生重复授权；
- `cp:permission:read` 折叠进 `role:read`（不单独建行）：旧 role-link 合并到 `role:read` 并按 `(role_id, permission_id)` 去重，因此持有旧查看权限的用户升级后**直接**拥有 `role:read`，无需 M1 人工重授；`dp:query:execute → query:run`、`dp:query:read → session:read:self` 同理保留授权；
- 仅 5 个真正孤立的旧码（`cp:tenant:read/write`、`cp:eval:read/write`、`dp:feedback:write`）及其 role-link 被删除；
- 为每个租户补齐 26 个新权限点；seed 也会对已存在行 upsert，迁移与启动 seed 幂等对齐；
- **downgrade 限制**：可恢复旧码名称与目录行，但被删除旧码的 role-link 无法恢复（行已删除）。降级后需要重新授权这些点。

约定：

- 除 `cp_tenant` 外**所有表都带 `tenant_id`**（FK → `cp_tenant.id`，ON DELETE CASCADE，带索引）。
- 主键统一 UUID（应用侧 `uuid4`），`created_at` / `updated_at` 均有 `server_default now()`；关联表 `cp_user_role` / `cp_role_permission` 单独建表。
- 命名约定统一（`pk_/fk_/uq_/ix_`），保证 autogenerate 无噪声；`alembic check` 输出 `No new upgrade operations detected.`
- `cp_release` 是**不可变快照**：`release_id`（UUID, unique）是对外唯一句柄，`content` JSONB 冻结发布内容，重新发布产生新行；数据面只按 `release_id` 读取。M0 不建发布 target 表，target/激活结构由 M1 的 `cp_release_activation` 承担。
- `release_id`、`sql_hash`、`dp_quota_usage(tenant_id, policy_id, period_start)` 等均建了唯一索引。

常用命令：

```bash
make migrate          # alembic upgrade head
make migrate-down     # alembic downgrade base
make migrate-check    # alembic check（模型与迁移零差异）
```

## 6. 鉴权与 RBAC（契约）

### 6.1 Token

| | 有效期 | 关键 claims |
| --- | --- | --- |
| access | 30 分钟（`expires_in=1800` 秒） | `sub, tenant_id, jti, token_type="access", perm_fp, iss, iat, exp` |
| refresh | 8 小时 | `sub, tenant_id, jti, token_type="refresh", iss, iat, exp` |

`perm_fp` 是签发瞬间权限集合的 SHA-256 指纹。`decode_token()` 强制校验 `token_type`，access 与 refresh 不可互换使用（互换返回 `401 SMQ-AUTH-008` / `SMQ-AUTH-003`）。

### 6.2 接口与响应契约

- `POST /api/v1/admin/auth/login`：`{email, password, tenant_code?}`。`tenant_code` 缺省 `default`，**仅在登录时解析一次**并写入 token；不存在跨租户 header 切换（`X-Tenant-Id` / `X-Tenant-Code` 等请求头被忽略，测试覆盖）。错误统一 `401 SMQ-AUTH-001`，避免用户枚举。
- `POST /api/v1/admin/auth/refresh`：`{refresh_token}` → 新的 `TokenResponse`。
- `GET /api/v1/admin/auth/me`：`{id, username, display_name, tenant{id,code}, roles, is_superuser}`。
- `GET /api/v1/admin/auth/me/permissions`：`{permissions: string[], roles: string[], perm_fingerprint: string|null}`。**permissions 是扁平列表**；roles 仅用于展示，不承载授权语义；**不提供菜单接口**（菜单权限由前端按 `has(code)` 组合）。
- `GET /api/v1/admin/rbac/permissions`：受保护示例，要求 `role:read`。
- `GET /api/v1/query/whoami`：数据面受保护示例，要求 `session:read:self`（证明 RBAC 在两个服务上一致生效）。

`TokenResponse` 字段固定为 `access_token, refresh_token, token_type="bearer", expires_in, user{id, username, display_name}, tenant{id, code}`，OpenAPI 中带示例。M0 的 `username` 等于登录邮箱（M1 引入独立 username 列后再区分，字段名不变）。

### 6.3 统一错误信封

两个服务的所有非 2xx 响应都返回：

```json
{
  "error": {
    "code": "SMQ-AUTH-006",
    "message": "Permissions changed, refresh the access token",
    "trace_id": "4f8c1b7a9d2e4f0a8c6b5d3e2f1a0b9c",
    "details": { "reason": "perm_changed" }
  }
}
```

- `trace_id`：优先取 `X-Request-ID`，否则生成；响应头同时回显 `X-Request-ID`。
- `422` 不返回原始 Pydantic 错误：`details.field_errors = [{field: "body.email", message: "...", type: "..."}]`。
- `403` 的 `details.required_permission` 给出缺失的权限码；`401 SMQ-AUTH-006` 的 `details.reason="perm_changed"`。

错误码：`SMQ-COMMON-404/405/422/500/503`、`SMQ-AUTH-001..008`、`SMQ-RBAC-001/002`。前端 `src/api/client.ts` 解析同一信封并暴露 `code / traceId / details / fieldErrors`。

### 6.4 权限码

格式固定为 `resource:action`（**无 `cp:` / `dp:` 前缀**），动作仅限 `read | write | publish | rollback | test | approve | run | export | self | all`。完整目录（26 个，单一事实源 `app/core/permissions.py`，迁移 `0004` 保留冻结副本）：

| resource | actions |
| --- | --- |
| `semantic` | `read` `write` `publish` |
| `metric` | `read` `write` `approve` |
| `datasource` | `read` `write` `test` |
| `agent` | `read` `write` `publish` |
| `release` | `read` `publish` `rollback` |
| `query` | `run` `export` |
| `session` | `read:self` `read:all` |
| `audit` | `read` |
| `quota` | `read` `write` |
| `user` | `read` `write` |
| `role` | `read` `write` |

业务接口一律使用：

```python
principal: Annotated[Principal, Depends(require_permission("datasource:read"))]
```

`is_superuser=true` 的用户直接放行；其余按扁平权限集合判定，失败返回 `403 SMQ-RBAC-001`。

### 6.5 权限指纹缓存

`smq:permfp:{user_id}` 存 `PrincipalSnapshot` JSON（权限集合 + 角色码 + 指纹 + 状态，TTL 300s）。

1. 登录 / 刷新：重算快照 → 写 Redis（Redis 故障仅告警，不阻断签发）→ 签发带当前 `perm_fp` 的 access token。
2. 请求：优先读 Redis；未命中回源 DB 并回填；token 的 `perm_fp` 与当前快照不一致 → `401 SMQ-AUTH-006`（`details.reason="perm_changed"`）。
3. RBAC / 用户状态变更：调用 `app.core.rbac.invalidate_permissions(cache, user_id)`（M1 的角色管理接口必须调用），下一次请求回源，旧 access token 立即失效。
4. **Redis 不可用**：`SMQ_RBAC_FINGERPRINT_MODE=degrade`（默认）时每条受保护请求直接回源 PostgreSQL，鉴权仍然正确但 QPS 下降；`strict` 时返回 `503 SMQ-RBAC-002`（fail-closed）。`/healthz` 的 `checks.redis` 会显示 `unavailable`。

> access token 很短（30 分钟）且权限变更会使其立即失效；客户端应走**静默刷新**换新 token，而不是跳登录（见 §6.7）。

### 6.6 refresh 轮换与吊销

- **单次使用**：每次 refresh 成功即吊销本次使用的 `jti`（`SET smq:refresh:revoked:{jti}`，TTL=剩余寿命），并签发全新 access+refresh；旧 refresh 重放返回 `401 SMQ-AUTH-007`。
- **权限重算**：refresh 总是重新计算权限快照，新 access 携带当前 `perm_fp`；因此 RBAC 变更后刷新一次即可恢复访问，不会陷入 401 循环。
- **批量吊销**：密码修改 / 用户禁用等场景调用 `RefreshTokenStore.revoke_all_for_user(user_id)`，写入 `smq:refresh:cutoff:{user_id}`（TTL=refresh 全寿命），所有 `iat <= cutoff` 的 refresh 失效。M0 尚无改密/禁用接口，`revoke_all_sessions()` 供 M1 调用。
- **fail-closed**：刷新时无法访问 Redis（无法确认吊销状态）返回 `503 SMQ-COMMON-503`（`details.reason="redis_unreachable"`），不允许绕过吊销。
- 被禁用用户刷新返回 `401 SMQ-AUTH-005`。

### 6.7 前端权限与静默刷新

`src/stores/permission.ts` 以 `Set<string>` 保存扁平权限码，提供 `has(code)` / `hasAny()` / `hasAll()`；`src/stores/auth.ts` 持久化 access+refresh token，并提供 `refreshSession()` 与 `has()` 委托。拦截器约定（README 为准，M0 UI 尚无业务页面）：

```ts
try {
  return await apiRequest(service, path, { token: auth.token })
} catch (e) {
  if (
    e instanceof ApiError &&
    e.status === 401 &&
    ['SMQ-AUTH-003', 'SMQ-AUTH-004', 'SMQ-AUTH-006'].includes(e.code)
  ) {
    if (await auth.refreshSession()) {
      return await apiRequest(service, path, { token: auth.token })
    }
    await router.push('/login') // 仅刷新失败时才要求重新登录
  }
  throw e
}
```

`refreshSession()` 成功后同时更新两个 token、用户/租户信息与权限 store；失败则清空会话。M0 将 token 存于 `localStorage`（XSS 风险），生产建议改为 httpOnly Cookie 或内存态（待架构确认）。

### 6.8 SSE（M2 预留常量）

M0 不实现 SSE，但固定命名常量（`app/core/contracts.py`）避免 M2 各写一套：事件名 `message / token / error / done`；错误事件 data 复用同一错误信封：

```
event: error
data: {"error":{"code":"SMQ-AUTH-006","message":"...","trace_id":"...","details":{"reason":"perm_changed"}}}
```

## 7. 测试

```bash
make test
```

- `pytest` + `pytest-asyncio` + `httpx.AsyncClient` + `asgi-lifespan`，真实走 ASGI 与 PostgreSQL/Redis；共 **32 条**。
- 会话开始时 DROP/CREATE 独立测试库 `smq_test`，执行 `alembic upgrade head`，并 flush Redis DB 15 —— 可重复运行。`tests/test_migration_0004.py` 另建临时库，在 0003 上灌入旧权限/角色/用户数据后升级到 head，断言旧授权直接映射为新码、无重复 link、孤立码被删。
- 验证环境：Podman（`postgres:16-alpine`、`redis:7`），与 compose 文件、`.env.example` 的端口/账号一致。
- 覆盖（共 32 条）：
  - 登录成功（字段集合/1800 秒/用户与租户）、密码错误、未知租户、显式/默认 tenant_code；
  - 缺 token / 坏 token / 无权限 403、授权 200（并断言权限目录恰为 26 个新码、无 `cp:/dp:` 残留）；
  - `/me` 与扁平 `/me/permissions`（permissions/roles/perm_fingerprint）；请求头无法切换租户；
  - 422 `details.field_errors` 结构、404 错误信封与 `trace_id`、`X-Request-ID` 回显；
  - RBAC 变更后旧 access token `401 SMQ-AUTH-006`（`reason=perm_changed`）、禁用用户；
  - refresh 成功返回新对、旧 refresh 重放 `SMQ-AUTH-007`、access/refresh 不可互换（`SMQ-AUTH-008`）、非法 refresh、RBAC 变更后刷新获得新权限、批量吊销、禁用用户刷新；
  - 两个服务路由前缀隔离、query-svc 的 RBAC 校验、健康检查；
  - 0004 带旧数据迁移：旧用户升级后直接拥有 `role:read` / `query:run` / `session:read:self`、无重复 link、孤立码及 link 被删。
- 依赖 compose 中的 PostgreSQL（5433）与 Redis（6380）；默认使用测试库 `smq_test` 与 Redis DB 15，可用 `SMQ_TEST_DATABASE_URL` / `SMQ_TEST_REDIS_URL` 覆盖（会话开始会 DROP/CREATE 测试库，切勿指向真实库）。

## 8. 依赖版本

- 后端直接依赖已在 `pyproject.toml` 中**精确固定**（`==`）到本轮验证通过的版本（fastapi 0.169.1、sqlalchemy 2.0.59、alembic 1.20.1、pydantic 2.14.4、redis 6.4.0、pyjwt 2.15.1 等）。
- `backend/uv.lock` **不入库**：仓库所在网络的 git 代理限制单次上传约 100KB，`uv.lock`（约 364KB）推送被拒（`OversizedFiles`）。本地/CI 需要时用 `uv lock` 自行生成。
- **CI 方案（M1 落地流水线时启用）**：CI 中先执行 `uv lock` 生成锁文件，缓存 key 使用 `pyproject.toml` 的哈希；安装阶段使用 `uv sync --locked`，随后运行 `uv lock --check` 校验锁文件与 `pyproject.toml` 一致。锁文件只在 CI/本地生成，不提交到仓库，避免与 `pyproject.toml` 双写漂移。
- 前端 `frontend/package-lock.json` 已入库，`npm ci` 可复现安装。

## 9. lint / 类型检查

```bash
make lint        # ruff check + ruff format --check + eslint + prettier
make typecheck   # mypy(strict, app/tests/alembic env) + vue-tsc --noEmit
```

## 10. 契约确认点 / 已知限制

- **已按确认实现**：错误信封、`TokenResponse` / `PermissionsResponse` 字段、扁平权限接口（无菜单接口）、`resource:action` 权限码、登录时解析租户且无 header 切换、30min/8h TTL、refresh 轮换与吊销。
- `username` 在 M0 等于邮箱（契约字段名已固定，M1 引入独立列）。
- 权限码映射：`dp:query:execute → query:run`、`dp:query:read → session:read:self`、`cp:permission:read → role:read`；旧 role-link 会合并并去重，升级后无需人工重授。仅 5 个孤立旧码（`cp:tenant:read/write`、`cp:eval:read/write`、`dp:feedback:write`）被删除。
- 迁移 `0004` 降级无法恢复被删除旧码的 role-link（见 §5）。
- refresh 轮换未实现“重放检测后吊销整个 token family”；当前仅单 jti 吊销 + 用户级批量吊销，如需更强防护在 M1 扩展。
- Redis 仅用于权限指纹缓存与 refresh 吊销表；分布式锁/限流（Redis 定位）在 M1/M2 接入，M0 不预置业务逻辑。
- 前端仅空壳：登录页 + 概览页 + 404；静默刷新逻辑已在 store 中实现，统一请求拦截器随 M1 业务页面落地。
- 用户禁用 / 角色变更目前没有管理接口（M1），失效依赖调用 `invalidate_permissions()`；access token 30 分钟内仍可能命中缓存，显式失效后立即生效。
- M0 未接入 LiteLLM / AgentScope / Temporal / RocketMQ；业务代码中禁止任何厂商 SDK。

## 11. 里程碑

- **M0（本次）**：骨架、双服务、四版迁移、JWT + RBAC + 权限指纹、refresh 轮换吊销、测试、compose、前端空壳。
- **M1**：数据源 / 语义层 / 指标管理、发布快照生成、角色/用户管理（接入 `invalidate_permissions` + `revoke_all_sessions`）。
- **M2**：Agent + SSE + 发布生效、Temporal / RocketMQ 编排。
- **M3**：SQL 安全与执行、配额与审计闭环。

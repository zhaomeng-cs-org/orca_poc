# 智能问数 Smart Query · M1/M2

M0 交付**可运行、可迁移、可鉴权**的工程骨架；M1 在此基础上补充数据源注册/只读探活、语义层（模型/表/列/指标/同义词）以及发布快照/激活/回滚、配额策略、审计查询与 Agent/提示词版本管理：两个独立 FastAPI 服务、十版 Alembic 迁移（含权限码归一化、数据源结构化、语义层字段整改与发布/配额整改等数据迁移）、JWT + RBAC 全链路、权限指纹缓存、refresh token 轮换与吊销、pytest 端到端用例，以及可构建的 Vue 3 + TS 前端空壳。M2 已加入 SQL 安全层、会话/SSE 链路、AgentScope + LiteLLM 编排，以及结果格式化、规则优先的图表、Demo 脚本与 Locust 压测基线；正式配额计量、导出/评测留待后续里程碑。

> 本轮修订落实了架构侧确认的 5 项契约变更：统一响应/错误信封、扁平权限接口、`resource:action` 权限码、租户仅在登录时解析、access 30min / refresh 8h 与 refresh 轮换吊销。契约细节见 §6。

## 1. 服务拓扑

| 服务 | 入口 | 路由前缀 | 默认端口 | 职责 |
| --- | --- | --- | --- | --- |
| `admin-svc` | `app.admin.main:app` | `/api/v1/admin/**` | 8001 | 控制面：登录 / 刷新、RBAC、后续的数据源/语义层/指标/发布管理 |
| `query-svc` | `app.query.main:app` | `/api/v1/query/**` | 8002 | 数据面：后续的会话、Agent、SSE、SQL 执行；只按 `release_id` 读快照 |

两者是**两个独立 ASGI app、两个独立 uvicorn 进程**，共享 `app/core`、`app/models`、同一个 PostgreSQL 与 Redis。生产拓扑中 Nginx 作为统一入口反代两个上游（M1+ 部署时加入；M0 本地开发直连 8001/8002）。各自只注册自己的路由前缀（测试中有断言）。每个服务都暴露：

- `GET /healthz`：进程存活 + DB 探活（DB 不可用时返回 `status=degraded`，仍 200）+ Redis 探活；`database_pool` 暴露本服务连接池的 `size/max_overflow/capacity/checked_out/overflow/waiting/utilization/pool_timeout_seconds`，用于在池耗尽前发现排队；`capabilities` 声明当前轮次生成器（`agentscope`/`mock`）、实际走模型的角色（现在只有 `sql`）、确定性角色、图表 LLM 建议开关与工具调用上限；
- `GET <prefix>/docs`、`<prefix>/openapi.json`：OpenAPI 文档（含错误信封与响应示例）。

错误响应在两个服务上**结构完全一致**，`SMQ-COMMON-*` / `SMQ-AUTH-*` / `SMQ-RBAC-*` 错误码语义也一致。

## 2. 目录结构

```
smart-query/
├── Makefile                 # lint / typecheck / test / migrate / dev-admin / dev-query
├── .env.example             # 后端 SMQ_* 与前端 VITE_* 配置样例
├── README.md
├── docs/perf-m2.md          # M2 压测一页报告（环境、参数、P95/P99、瓶颈）
├── docs/m2-report.md        # 确定性 intent / format 通过率与阈值判断
├── docs/m3-acceptance.md    # M3 五项验收（勾选式，含证据与已知缺口）
├── docs/pre-launch-checklist.md  # 运维上线前检查单（环境/人工操作/未验证风险）
├── docs/m3-delivery-report.md    # 第七块交付回报（镜像/端口/差异表/未做项）
├── docs/ci-first-run.md     # 本地 make ci 结果与 CI 首次运行记录
├── docs/adr/                # 架构决策记录（ADR-0001 起）
├── docs/openapi/            # 入库的契约产物：admin.json / query.json / sse.json
├── scripts/demo_query.py    # 登录 → 建会话 → 一轮 SSE 的端到端 Demo
├── deploy/
│   ├── docker-compose.yml   # 轻量开发栈：PostgreSQL 16 + Redis 7（带 healthcheck）
│   ├── docker-compose.mq.yml      # + RocketMQ 5.x namesrv/broker/proxy
│   ├── docker-compose.export.yml  # + Temporal + MinIO
│   ├── docker-compose.full.yml    # 全栈：以上全部 + 四个后端角色 + Nginx + LiteLLM
│   ├── docker/              # backend.Dockerfile / frontend.Dockerfile / healthcheck.py
│   ├── nginx/               # nginx.conf + conf.d/{smq.conf,proxy_common.inc}
│   └── k8s/                 # Deployment/Service/ConfigMap/Secret 示例/Ingress/kustomization
├── backend/
│   ├── pyproject.toml       # uv 管理；依赖精确固定；ruff / mypy(strict) / pytest 配置
│   ├── perf/                # Locust 场景（ImportScenario / QueryScenario）与结果 CSV
│   ├── alembic.ini
│   ├── alembic/
│   │   ├── env.py           # 异步 Alembic，SMQ_DATABASE_URL 注入
│   │   └── versions/        # 0001–0009（RBAC、语义层、会话审计、权限码归一化、username、数据源、语义层整改、发布/配额/审计/Agent 版本、Agent 单 active 版本）+ 202612291100/202612291200（轮次澄清与查询索引、按角色 usage）+ 202612291300（Tier A cp_outbox）
│   ├── app/
│   │   ├── core/            # config / db / redis / security / rbac / errors / contracts / logging / bootstrap / app_factory
│   │   ├── models/          # base(mixins) / rbac / semantic / query
│   │   ├── schemas/         # auth / common / datasources / semantic / query 等 Pydantic 契约
│   │   ├── services/        # auth、datasources、semantic（CRUD/validate/graph）、semantic_import（YAML/CSV）、query（会话/轮次/配额预检）
│   │   ├── datasources/     # DatasourceAdapter：base / secret / pg / doris / registry
│   │   ├── sqlguard/        # 统一 IR、PG/Doris 解析回写、行过滤/脱敏与唯一执行入口
│   │   ├── admin/           # admin-svc：main.py + api/v1/{auth,rbac,datasources,semantic}.py
│   │   └── query/           # query-svc：sessions + orchestrator/AgentScope + semantic_tools + formatting + charting + sse + mock
│   ├── scripts/             # dump_openapi.py（导出 docs/openapi/*.json）
│   └── tests/               # pytest-asyncio + httpx AsyncClient + 增量 SSE ASGI transport + fixtures/（YAML/CSV 样例）
└── frontend/                # Vue 3 + TS + Vite + Pinia + Vue Router
    ├── scripts/             # gen-contracts.mjs（sse.json / permissions.py → 生成常量）
    └── src/
        ├── api/             # client.ts、auth.ts、query.ts、sse.ts；generated/ 由 npm run gen:api 生成（不入库）
        ├── stores/          # auth.ts、permission.ts（Set<string> + has(code)）
        ├── composables/     # useTurnStream.ts（SSE 状态机）
        ├── components/      # 表格、SQL、错误面板、自绘 SVG bar/line/pie
        ├── router/ views/ assets/
```

M2 已完成 SQL 安全层、数据面会话/SSE 骨架、AgentScope + LiteLLM 编排、结果格式化/图表与压测基线；Temporal / RocketMQ 编排、导出/评测与配额计量在后续块接入。LiteLLM / AgentScope 已固定安装，Locust 为 dev 依赖，Temporal / RocketMQ 仍以注释形式预留。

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

> 前端契约类型（`src/api/generated/`，不入库）会在启动时自动补齐：无论 `npm run dev` 还是直接 `npx vite`（IDE 运行按钮也一样），`vite.config.ts` 的 `ensureGeneratedContracts` 插件发现 `sse.ts`/`permissions.ts`/`admin.ts`/`query.ts` 缺任何一个都会先执行 `npm run gen:api`，四个文件齐全时不会重复生成。直接跑 `npx vite build` 也会自动补齐；CI 的 job 4（`make ci-contract-frontend`）就是这条检查。遇到 `Failed to resolve import "@/api/generated/*"`，先看本节：确认 `frontend/node_modules` 完整（`npm ci`）后重试。

> 宿主端口使用 **5433 / 6380**（而非 5432 / 6379），compose、`.env.example` 与测试代码保持一致，便于与机器上其它 PostgreSQL/Redis 共存。

> 需要**完整拓扑**（Temporal + RocketMQ + MinIO + Nginx 前端 + LiteLLM）时，用
> `make stack-up` 起 `deploy/docker-compose.full.yml`，然后访问 `http://localhost:8080`。
> 镜像、端口、环境变量与 K8s 清单的对应关系见 §17 部署。

启动 `admin-svc` 时执行幂等 seed：默认租户、**26 个权限点**（`resource:action`）、`super_admin` 角色、超级管理员用户（邮箱/密码来自 `SMQ_BOOTSTRAP_ADMIN_*`）。seed 对已存在的权限行做 upsert（同步名称/描述/资源/动作），因此重复启动安全。`query-svc` 不 seed、不写 RBAC。

```bash
# 登录：tenant_code 可省略（默认 default），只在登录时解析一次并写入 token
curl -s http://127.0.0.1:8001/api/v1/admin/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin@smq.io","password":"ChangeMe123!"}'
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
| `SMQ_ADMIN_DB_POOL_SIZE` / `SMQ_ADMIN_DB_MAX_OVERFLOW` | `10` / `5` | admin-svc 进程内连接池；推算见 §8.12 |
| `SMQ_QUERY_DB_POOL_SIZE` / `SMQ_QUERY_DB_MAX_OVERFLOW` | `25` / `10` | query-svc 进程内连接池；推算见 §8.12 |
| `SMQ_DB_POOL_TIMEOUT_SECONDS` | `5` | 等不到空闲连接即 `503 SMQ-SYS-001`（可重试），不返回 500 |
| `SMQ_IMPORT_MAX_CONCURRENCY` | `4` | 导入全局并发上限（Redis 信号量）；超限 `429 SMQ-SYS-002` |
| `SMQ_IMPORT_LOCK_TTL_SECONDS` | `300` | 每 model 导入锁与信号量槽的租约，防进程崩溃永久占用 |
| `SMQ_REDIS_URL` | `redis://localhost:6380/0` | 权限指纹缓存 + refresh 吊销表 + 导入闸门 |
| `SMQ_RBAC_FINGERPRINT_MODE` | `degrade` | Redis 故障时的策略：`degrade` 回源 DB；`strict` 返回 503 |
| `SMQ_REDIS_PERM_TTL_SECONDS` | `300` | 指纹快照 TTL |
| `SMQ_JWT_SECRET` | 开发值 | HS256 密钥，生产必须覆盖（≥32 字符） |
| `SMQ_ACCESS_TOKEN_TTL_MINUTES` | `30` | access token 有效期（`expires_in=1800`） |
| `SMQ_REFRESH_TOKEN_TTL_HOURS` | `8` | refresh token 有效期 |
| `SMQ_BOOTSTRAP_*` | `default` / `admin@smq.io` / `ChangeMe123!` | seed 租户与超管 |
| `SMQ_ADMIN_PORT` / `SMQ_QUERY_PORT` | `8001` / `8002` | 供 Makefile / 部署引用 |
| `SMQ_CORS_ORIGINS` | 空 | 逗号分隔，前端联调时设为 `http://localhost:5173` |
| `SMQ_DATASOURCE_POOL_MIN_SIZE` / `MAX_SIZE` | `0` / `5` | 数据源连接池（惰性创建） |
| `SMQ_DATASOURCE_CONNECT_TIMEOUT_SECONDS` | `5` | 建立连接超时 |
| `SMQ_DATASOURCE_COMMAND_TIMEOUT_SECONDS` | `10` | 单条命令超时 |
| `SMQ_DATASOURCE_STATEMENT_TIMEOUT_MS` | `5000` | PG `statement_timeout` |
| `SMQ_DATASOURCE_PROBE_TIMEOUT_SECONDS` | `5` | 探活整体超时 |
| `SMQ_DATASOURCE_ROW_LIMIT_DEFAULT` / `MAX` | `200` / `5000` | `run_select` 行数默认/上限 |
| `SMQ_TURN_GENERATOR` | `agentscope` | 轮次生成器：`agentscope` 真实编排；`mock` 测试/联调脚本 |
| `SMQ_TURN_MOCK_SCRIPT` | `normal` | mock 脚本：`normal` / `error` / `clarify` / `timeout` |
| `SMQ_TURN_LLM_MAX_CALLS` | `3` | 整轮 LLM 调用上限（含 SQL 重试） |
| `SMQ_TURN_LLM_TIMEOUT_SECONDS` | `25` | 整轮编排时长上限 |
| `SMQ_TURN_CHART_LLM_SUGGESTION` | `true` | 规则为 `table` 时是否允许 `format` 角色提供图表建议（始终复验；测试置 `false`） |
| `SMQ_TURN_MAX_TOOL_CALLS` | `20` | 单轮工具调用硬上限，由 toolkit 包装层强制执行；超限以既有 `SMQ-DP-004` 终态返回 |
| `SMQ_LITELLM_API_BASE` | 空 | LiteLLM 网关地址 |
| `SMQ_LITELLM_API_KEY` | 空 | LiteLLM 网关密钥（SecretStr） |
| `SMQ_MQ_EVENT_TOPIC` | `smq-events` | Tier A outbox relay 投递主题 |
| `SMQ_MQ_CONSUMER_TOPIC` | 空 | query-svc 拉取消费的主题；主链路需与 `SMQ_MQ_EVENT_TOPIC` 一致 |
| `SMQ_MQ_BUSINESS_EVENTS_ENABLED` | `false` | Tier B（`query.completed/failed/slow`）直发开关 |

事件主链路（生产者位置、消费注册点、30s 轮询常量、`/healthz.release_sync` 样例、
测试名与真实 broker 手工验证状态）见 `docs/mq-mainlink.md`。

后端从 `.env` 读取（在 `backend/` 下运行时也会尝试 `../.env`）。前端使用 `VITE_ADMIN_API_BASE` / `VITE_QUERY_API_BASE`，默认走相对路径由 Vite 代理。

## 5. 数据库与迁移

两个 schema：

- `cp_*`：控制面（RBAC / 语义层 / 指标 / 发布 / 配额策略）；
- `dp_*`：数据面（会话 / 轮次 / SQL / 反馈 / 审计 / 配额用量）。

十一版迁移，均支持 `upgrade` / `downgrade` 重放（空库 `upgrade head → downgrade base → upgrade head` 已验证）：

| 版本 | 内容 |
| --- | --- |
| `0001_rbac_and_tenancy` | `cp_tenant, cp_user, cp_role, cp_permission, cp_role_permission, cp_user_role` |
| `0002_semantic_layer_and_releases` | `cp_datasource, cp_semantic_model, cp_semantic_table, cp_semantic_column, cp_metric, cp_metric_lineage, cp_synonym, cp_agent_config, cp_prompt_template, cp_eval_set, cp_eval_case, cp_release` |
| `0003_sessions_audit_quotas` | `cp_quota_policy, dp_query_session, dp_query_turn, dp_query_sql, dp_query_feedback, dp_audit_query_log, dp_quota_usage` |
| `0004_permission_code_normalization` | **数据迁移**：权限码去 `cp:/dp:` 前缀、按新目录重命名并补齐 26 个权限点（不改表结构） |
| `0005_user_username` | 新增 `cp_user.username`（NOT NULL），回填 `username = email`，建 `(tenant_id, username)` 唯一约束；保留 `(tenant_id, email)` 唯一约束 |
| `0006_datasource_registration` | 将 `cp_datasource` 从 `type/config` JSON 迁移为结构化列（`code/dialect/host/port/database_name/schema_name/username/readonly_probe_json/last_tested_at/description/verification_status`），`secret_ref` 收紧为 NOT NULL，加 `(tenant_id, code)` 唯一与 `dialect/status/verification_status` CHECK，删除旧列 |
| `0007_semantic_layer_m1` | 语义层字段整改：model 补 `dialect/schema_name`；table/column/metric 重命名并补齐 grain、可见性、语义类型、PII、owner、calibre、format 等；新增 `cp_metric_dimension`；同义词唯一键改为 `(target_type, target_id, term)`；旧 `config/physical_*/is_dimension/is_measure/format/unit` 迁移后删除，不留并存 |
| `0008_release_quota_audit_agent` | `cp_release` 整改为快照/哈希/整数版本（`snapshot/snapshot_hash/published_at/published_by` + semantic/agent/prompt 版本）；新增 `cp_release_activation` 与单当前部分唯一索引；`cp_quota_policy` 改为 subject 策略（`subject_type/subject_key/period` + rows/runtime/LLM 上限），tenant/user 的实体 id 另存 nullable `scope_id` uuid，role 保持字符串码；`dp_audit_query_log` 加 `status`；`cp_agent_config` 加按 name 单调版本。降级时先删约束、再归并/清理数据、最后重建旧约束（见下方迁移 downgrade 顺序） |
| `0009_agent_active_unique` | `cp_agent_config` 增加 `(tenant_id, name) WHERE status='active'` 部分唯一索引，作为并发发布只留一个 active 版本的最后防线（并发控制由 advisory lock 承担） |
| `202612291100_query_turn_clarification` | `dp_query_turn` 加 `clarification`，加 `(tenant_id, created_at)` 索引；`down_revision=0009` |
| `202612291200_query_turn_usage` | `dp_query_turn` 加 `usage` JSONB（按角色 token/耗时汇总）；文件名前缀与 revision id 同为日期串，`down_revision=202612291100` |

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
- **迁移编号过渡期规则**：已合并的 M0/M1 迁移沿用 `000N` 顺序号（历史不改），M1 合并后新增迁移统一用 `YYYYMMDDHHMM` 日期号并按 `down_revision` 串链；当前链 `0008 → 0009 → 202612291100 → 202612291200` 正是该过渡规则的体现，混用顺序号与日期号属预期，不是编号失误。
- `cp_release` 是**不可变快照**：`release_id`（UUID, unique）是对外唯一句柄，`snapshot` JSONB 冻结发布内容，`snapshot_hash` 是规范化 JSON 的 SHA-256；发布后行不再变更，重新发布产生新的租户内单调版本。`cp_release_activation` 记录 target 级生效关系，`(tenant_id,target_type,target_key) WHERE is_current` 部分唯一索引保证每 target 仅一个当前版本；回滚只写 activation，不改 release 状态。
- `release_id`、`sql_hash`、`dp_quota_usage(tenant_id, policy_id, period_start)` 等均建了唯一索引。

常用命令：

```bash
make migrate          # alembic upgrade head
make migrate-down     # alembic downgrade base
make migrate-check    # alembic check（模型与迁移零差异）
```

#### 迁移 downgrade 操作顺序（项目规约）

凡 downgrade 需要重建唯一索引/约束、或把数据收窄到旧 schema 能表达的形态，一律按下面顺序写，禁止用 `ELSE NULL` 之类的方式绕过 NOT NULL：

1. **先 drop** 与新数据形态冲突的索引/约束（唯一、CHECK、外键）；
2. **再改数据**：归并重复行、映射枚举值；旧 schema 无法表达的数据应**拒绝降级并提示操作者先导出/删除**，不得静默丢弃（必须在 docstring 明确信息保留边界）；
3. **最后重建** 旧索引/约束。

例：`0008` 降级先删 version 唯一键，按 `(tenant_id,name)` 只保留最新 version、把该 version 暂存到 legacy `config` 后再删 `version` 列并重建唯一（再次升级时恢复版本号，不重编号）；配额降级在存在 `subject_type='role'` 行时**直接报错拒绝**（操作者需先导出/删除这些行），tenant/user 的 `scope_id` 保留，最后重建 `(tenant_id,name)` 唯一。`0007` 则在建立 metric status CHECK 之前先把 legacy `status` 归一化到草案枚举（`active→approved`、`archived→deprecated`、其余→`draft`）。

#### 迁移文件命名与合并（项目规约）

- **新迁移文件名前缀与 revision id 统一用 `YYYYMMDDHHMM`**（UTC 时间，如 `202601020304_add_xxx.py` 且 `revision = "202601020304"`），不再沿用 `0001`…`0009` 之类的序号；已存在的历史迁移保持原名，不改写。
- **`down_revision` 指向实际前驱**的 revision id（即当前 head），不再依赖序号大小推断顺序；多分支合并时 `down_revision` 用元组列出被合并的多个 head。
- **合并 alembic 冲突前先跑 `alembic heads` 确认只有一个 head**；若出现多个 head，先补一个 merge 迁移并再次用 `alembic heads`（及 `alembic check`）确认收敛为单 head，再提交。

## 6. 鉴权与 RBAC（契约）

### 6.1 Token

| | 有效期 | 关键 claims |
| --- | --- | --- |
| access | 30 分钟（`expires_in=1800` 秒） | `sub, tenant_id, jti, token_type="access", perm_fp, iss, iat, exp` |
| refresh | 8 小时 | `sub, tenant_id, jti, token_type="refresh", iss, iat, exp` |

`perm_fp` 是签发瞬间权限集合的 SHA-256 指纹。`decode_token()` 强制校验 `token_type`，access 与 refresh 不可互换使用（互换返回 `401 SMQ-AUTH-008` / `SMQ-AUTH-003`）。

### 6.2 接口与响应契约

- `POST /api/v1/admin/auth/login`：`{username, password, tenant_code?}`（`username` 即登录邮箱；M0 的 `email` 请求字段已更名为 `username`）。`tenant_code` 缺省 `default`，**仅在登录时解析一次**并写入 token；不存在跨租户 header 切换（`X-Tenant-Id` / `X-Tenant-Code` 等请求头被忽略，测试覆盖）。错误统一 `401 SMQ-AUTH-001`，避免用户枚举。
- `POST /api/v1/admin/auth/refresh`：`{refresh_token}` → 新的 `TokenResponse`。
- `GET /api/v1/admin/auth/me`：`{id, username, display_name, tenant{id,code}, roles, is_superuser}`。
- `GET /api/v1/admin/auth/me/permissions`：`{permissions: string[], roles: string[], perm_fingerprint: string|null}`。**permissions 是扁平列表**；roles 仅用于展示，不承载授权语义；**不提供菜单接口**（菜单权限由前端按 `has(code)` 组合）。
- `GET /api/v1/admin/rbac/permissions`：受保护示例，要求 `role:read`。
- `GET /api/v1/query/whoami`：数据面受保护示例，要求 `session:read:self`（证明 RBAC 在两个服务上一致生效）。

`TokenResponse` 字段固定为 `access_token, refresh_token, token_type="bearer", expires_in, user{id, username, display_name}, tenant{id, code}`，OpenAPI 中带示例。`username` 是**唯一登录标识**（`0005` 新增，`username = email` 回填），可等于 email，后续由管理面单独维护；`email` 保留为必填、租户内唯一列，供通知使用。登录只有 `/auth/login` 一条路径，参数名固定为 `username` 且接受邮箱形态，**不提供 `email` 登录参数**（传 `email` 会因缺少 `username` 返回 422，测试覆盖）。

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

#### 错误码目录（稳定契约）

`code` 的语义与 HTTP 状态固定如下；新增错误码必须同步本表，已有码不得随意改语义。`出现位置` 中的“两服务”表示 admin-svc 与 query-svc 共用同一实现。

| code | 含义 | HTTP | 出现位置 |
| --- | --- | --- | --- |
| `SMQ-COMMON-500` | 未预期内部错误 | 500 | 两服务 |
| `SMQ-COMMON-422` | 请求参数校验失败（`details.field_errors`） | 422 | 两服务 |
| `SMQ-COMMON-404` | 路由或通用资源不存在 | 404 | 两服务 |
| `SMQ-COMMON-405` | 方法不允许 | 405 | 两服务 |
| `SMQ-COMMON-503` | 依赖不可用 | 503 | 两服务 |
| `SMQ-COMMON-413` | 上传/请求体超过大小上限（JSON 读前按 Content-Length 拒绝、流式按累计字节中断；multipart 在表单解析后按 UploadFile 大小/流式上限拒绝，见 §12 传输层限制） | 413 | admin-svc |
| `SMQ-COMMON-415` | 不支持的请求 Content-Type；或 multipart 分片 Content-Type 与文件名后缀冲突（`details.errors[].code=content_type_mismatch`） | 415 | admin-svc |
| `SMQ-SYS-001` | 数据库连接池等待超时（`details.reason=db_pool_timeout`，可重试） | 503 | 两服务 |
| `SMQ-SYS-002` | 导入并发超过 `SMQ_IMPORT_MAX_CONCURRENCY`（`details.reason=import_concurrency_limit`，可重试） | 429 | admin-svc |
| `SMQ-AUTH-001` | 用户名/密码错误或租户不可用（合并，避免枚举） | 401 | 两服务 |
| `SMQ-AUTH-002` | 缺少 access token | 401 | 两服务 |
| `SMQ-AUTH-003` | access token 非法 | 401 | 两服务 |
| `SMQ-AUTH-004` | access token 过期 | 401 | 两服务 |
| `SMQ-AUTH-005` | 用户被禁用 | 401 | 两服务 |
| `SMQ-AUTH-006` | 权限指纹变化，需要刷新 token | 401 | 两服务 |
| `SMQ-AUTH-007` | refresh token 已吊销/重放 | 401 | 两服务 |
| `SMQ-AUTH-008` | refresh token 非法或类型不符 | 401 | 两服务 |
| `SMQ-RBAC-001` | 缺少权限（`details.required_permission`） | 403 | 两服务 |
| `SMQ-RBAC-002` | 严格模式下权限缓存不可用 | 503 | 两服务 |
| `SMQ-CP-001` | 数据源不存在 | 404 | admin-svc |
| `SMQ-DS-001` | 数据源连接失败 | 502 | admin-svc |
| `SMQ-DS-002` | 数据源认证失败 | 502 | admin-svc |
| `SMQ-DS-003` | 数据源操作超时 | 502 | admin-svc |
| `SMQ-DS-004` | `secret_ref` 无法解析 | 400 | admin-svc |
| `SMQ-DS-005` | 只读探针未通过 | 502 | admin-svc |
| `SMQ-DS-006` | 数据源代码重复或仍被引用 | 409 | admin-svc |
| `SMQ-SEM-001` | 语义模型/表/列/指标/同义词不存在 | 404 | admin-svc |
| `SMQ-SEM-002` | 语义层唯一约束冲突；同一 model 已有导入在进行时也返回此码（`details.reason=import_in_progress` + `model_id`） | 409 | admin-svc |
| `SMQ-SEM-003` | YAML/CSV 导入被整单拒绝 | 422 | admin-svc |
| `SMQ-SEM-004` | validate 接口发现语义错误 | 422 | admin-svc |
| `SMQ-REL-001` | 发布不存在 | 404 | admin-svc |
| `SMQ-REL-002` | 发布状态不允许该操作（非 draft/published） | 409 | admin-svc |
| `SMQ-REL-003` | 发布门禁失败，`details.errors[]` 含全部 gate 1–5 | 422 | admin-svc |
| `SMQ-REL-004` | 同一 target 当前 activation 并发冲突，`details.conflict_on{target_type,target_key,release_id,current_release_id}` + `details.suggested_action` | 409 | admin-svc |
| `SMQ-REL-005` | target 没有当前生效发布 | 404 | admin-svc |
| `SMQ-REL-006` | 已发布 release 不可修改/删除 | 409 | admin-svc |
| `SMQ-QTA-001` | 配额策略或 subject 不存在 | 404 | admin-svc |
| `SMQ-QTA-002` | 同 subject + period 配额重复 | 409 | admin-svc |
| `SMQ-AGT-001` | Agent/提示词版本不存在 | 404 | admin-svc |
| `SMQ-AGT-002` | Agent/提示词版本唯一冲突 | 409 | admin-svc |
| `SMQ-AGT-003` | 已发布 Agent/提示词版本不可修改/删除 | 409 | admin-svc |
| `SMQ-DP-003` | SQL 未通过安全校验（`details.rule/location/snippet`） | 400 | query-svc |
| `SMQ-DP-004` | 模型调用预算/时长超限（`details.reason=llm_call_budget_exceeded\|timeout`） | SSE 终态 | query-svc |
| `SMQ-DP-005` | SQL 执行失败 / 数据源不可用（`details.reason` 区分） | SSE 终态 | query-svc |
| `SMQ-DP-006` | SQL 引用发布快照之外的表/列或禁用函数 | 403 / SSE 终态 | query-svc |
| `SMQ-DP-007` | 配额超限（预检，不创建轮次） | 429 | query-svc |
| `SMQ-DP-008` | 轮次超时（外层 SSE 总预算或生成器超时） | SSE 终态 | query-svc |

> **契约 v1.1（M2）**：在 M0/M1 契约上**仅追加** `SMQ-DP-004/005/007/008` 与 SSE 事件语义，未改名、未改变既有 `SMQ-DP-*` 的语义或 HTTP 状态。`SMQ-DP-006` 在 SQL 校验入口仍为 HTTP 403，在已开始的 SSE 轮次中以同码 `error` 终态返回。
>
> **M2 容量补充**：另追加 `SMQ-SYS-001`（连接池等待超时，503，可重试）与 `SMQ-SYS-002`（导入并发超限，429，可重试）；均为新码，不影响既有码。SSE 契约不变；池超时若发生在已开始的轮次内，以同码 `SMQ-SYS-001` `error` 终态返回。

前端 `src/api/client.ts` 解析同一信封并暴露 `code / traceId / details / fieldErrors`。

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

### 6.8 SSE

M0/M1 固定了命名常量（`app/core/contracts.py`），M2 在此基础上落地完整事件序（`accepted / intent / semantic_hits / sql_draft / sql_checked / rows_preview / chart_spec / done|error|clarify`，外加无 `seq` 的 `ping` 心跳），详见 §8.9。M3 第四块把同一份契约落成 `docs/openapi/sse.json`（有序事件名、终态集合、`ping` 无 data、`seq` 从 0 单调 + `turn_id`、断连语义、各事件必填字段），`tests/test_sse_contract_artifact.py` 断言它与 `contracts.py`、payload 构造器一致；前端事件名由该 JSON 生成，不在页面里散落字符串。所有 `error` 事件的 `data` 复用统一错误信封：

```
event: error
data: {"error":{"code":"SMQ-AUTH-006","message":"...","trace_id":"...","details":{"reason":"perm_changed"}}}
```

## 7. 数据源注册与只读探活（M1）

管理端（admin-svc）提供数据源注册 CRUD 与连通性/只读探活，权限点为 `datasource:read|write|test`。

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/v1/admin/datasources` | `datasource:read` | `limit`(1–200, 默认 50) / `offset` / `dialect` / `status` 过滤，响应 `{items,total,limit,offset}` |
| `POST` | `/api/v1/admin/datasources` | `datasource:write` | 注册；`code` 租户内唯一，重复返回 `409 SMQ-DS-006` |
| `GET` | `/api/v1/admin/datasources/{id}` | `datasource:read` | 不存在返回 `404 SMQ-CP-001` |
| `PATCH` | `/api/v1/admin/datasources/{id}` | `datasource:write` | 局部更新，校验规则与创建一致 |
| `DELETE` | `/api/v1/admin/datasources/{id}` | `datasource:write` | `204`；被引用时返回 `409 SMQ-DS-006` |
| `POST` | `/api/v1/admin/datasources/{id}/test` | `datasource:test` | 探活并回写 `status/last_tested_at/readonly_probe_json` |
| `POST` | `/api/v1/admin/datasources/test` | `datasource:test` | 未保存配置的连通性/只读探活（不落库） |
| `POST` | `/api/v1/admin/datasources/{id}/verify` | `datasource:write` | 运行五项 smoke 并置 `verified/unverified`（写审计、幂等） |

字段：`id, tenant_id, code, name, dialect(pg|doris), host, port, database_name, schema_name?, username, secret_ref, readonly_probe_json, status(unknown|ok|failed), verification_status(unverified|verified), verified_at?, last_tested_at, description` + 时间戳。`secret_ref` 在 API 与 DB 均必填（NOT NULL，无占位值）；`dialect` / `status` / `verification_status` 均有 CHECK 约束；`code` 需匹配 `^[a-z][a-z0-9_-]{1,63}$`。

`verification_status` 只读：新建/探活默认 `unverified`，请求体不接受该字段（多传 422）。只有 `POST /datasources/{id}/verify`（`datasource:write`，见 ADR-0010）在五项 smoke 全过时才置 `verified` 并写 `verified_at`；任一 fail/skipped 均保持 `unverified` 并记录失败项。mock/单元测试没有任何路径能提升它（Doris 在 docker.io/apache/doris:all-in-one-4.1.5 容器 QA 签字前 `row_limit_truncation` 为 skipped，不置 verified）。数据源列表与两个服务的 `/healthz`（`checks.datasources`）都会暴露 `verified/unverified` 计数。

### 7.1 凭据红线

接口**只接收、只存储 `secret_ref`**（K8s Secret 名或外部引用），请求体与 `DatasourceRead` 中都没有密码字段（Pydantic `extra="forbid"`，多传即 422）。运行时由 `app/datasources/secret.py` 解析：

- `env:MY_SECRET`：环境变量值为 JSON `{"username","password"}` 或 `"user:password"`；
- `k8s-file:/path/to/secret`：挂载文件，可为 JSON 文件，或目录下的 `username` / `password` 两个文件。

解析失败统一 `400 SMQ-DS-004`，`details` 仅含 `reason` 与来源类型，**不回显 secret_ref 或其中内容**。适配器连接错误只保留 SQLSTATE / MySQL 错误号等分类信息。测试用例显式断言响应体、`caplog` 日志中都不出现密码。

### 7.2 适配器与只读保证

`app/datasources/` 暴露统一 `DatasourceAdapter`：`connect() / ping() / probe_readonly() / run_select(sql, params, row_limit) / close()`，连接池惰性创建，超时与池大小由 `SMQ_DATASOURCE_*` 配置。

- **PostgreSQL**（asyncpg）：连接参数带 `default_transaction_read_only=on` 与 `statement_timeout`；`ping` 执行 `SELECT 1`；所有查询运行在 `conn.transaction(readonly=True)` 中。
- **Doris**（aiomysql）：只读保障来自账号授权（`SHOW GRANTS`），不依赖事务只读——4.1.5 的 `START TRANSACTION READ ONLY` 是 1105 语法错误、`SET SESSION TRANSACTION READ ONLY` 被接受但不阻止写（ADR-0011）。`connect()` 建池后强制 `acquire` 并执行 `SELECT 1`（真实建连，错误凭据/不可达在建连阶段即映射 `SMQ-DS-002/001`），并设会话 `query_timeout`；`database_name` 作为默认库。绑定参数在适配器边界把 guard 的 `?` 转成 aiomysql `%s` 并翻倍字面 `%`（ADR-0011）。
- **只读探针**（`probe_readonly()`）：两层确定性检查——1) 授权面：`SHOW GRANTS` 解析权限集，必须是纯只读（`Select_priv`/`Usage_priv`），出现任何写/管理权限即 fail 并记录命中权限名；2) 负向写探测：执行固定合法 `CREATE TABLE <db>.smq_probe_ro_<rand>(x TINYINT)`，只读账号必被拒（1105 + “Access denied/privilege”），意外成功则立即 `DROP TABLE` 并以 `account_is_writable` fail。PG 走 `conn.transaction(readonly=True)` + `CREATE TEMP TABLE`。任何一项不满足返回 `502 SMQ-DS-005`。
- **行数上限**：`run_select` 默认 200 行、最大 5000 行（`SMQ_DATASOURCE_ROW_LIMIT_*`），多取一行判断截断并置 `truncated=true`，供 M2 SQL 执行复用。

错误映射：连接失败 `SMQ-DS-001`、认证失败 `SMQ-DS-002`、超时 `SMQ-DS-003`（均为 502），secret 解析失败 `SMQ-DS-004`（400），探针不满足只读 `SMQ-DS-005`（502），唯一键/引用冲突 `SMQ-DS-006`（409），不存在 `SMQ-CP-001`（404）。不会出现裸 500，也不会把驱动原始异常文本回给客户端。

### 7.3 验证边界

- PostgreSQL 适配器、CRUD、探活、行数上限、凭据不泄漏均已对 **Podman `postgres:16-alpine` 真实实例**验证。
- **Doris 已做真实实例验证**（ADR-0011）：在本机 Podman `docker.io/apache/doris:all-in-one-4.1.5` 容器（smq-doris-415，库 `smq_qa`、表 `orders` 6000 行）上实测通过：只读探针（`SHOW GRANTS` + `CREATE TABLE` 写探针）、建连、`SELECT 1`、`numbers()` 行数截断、日期函数（`DATE_FORMAT/DATE_TRUNC/YEAR/MONTH/DAY/DATE_ADD/DATE_SUB/DATEDIFF/CURRENT_DATE`）、`LIKE '%x%'` 与取模的参数绑定。单元测试仍以 aiomysql mock 覆盖适配器边界（探活 SQL、错误码映射 1045/1044→认证、2002/2003/2013/2055→连接、`?`→`%s` 与 `%`→`%%`）。
- **Doris 启用口径 = 验证通过即启用**（ADR-0010/0011）：`POST /datasources/{id}/verify` 对真实 4.1.5 运行五项 smoke（建连；`SELECT 1`；只读探测 `read_only_auth`/`write_rejected`；行数上限与 `truncated`；错误码映射，不得裸 500），全部 `pass` 才置 `verified` 进入问数平面；`row_limit_truncation` 已可在真实实例通过，不再为 `skipped`。

## 8. 语义层与指标（M1）

管理端提供语义模型、表、列、指标、同义词的 CRUD，以及 YAML/CSV 导入、发布门禁校验和血缘图。权限点：`semantic:read|write|publish`、`metric:read|write|approve`；`status` 进入 `active/archived` 需要 `semantic:publish`（模型）或 `metric:approve`（指标）。`tenant_id` 一律取 Principal，不接受请求体指定。

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET/POST` | `/api/v1/admin/semantic-models` | `semantic:read` / `write` | `limit/offset/name` 分页过滤 |
| `GET/PATCH/DELETE` | `/api/v1/admin/semantic-models/{id}` | `semantic:read` / `write` | 删除级联 table/column/metric |
| `GET/POST` | `/api/v1/admin/semantic-models/{id}/tables` | `semantic:read` / `write` | 表列表/创建 |
| `GET/PATCH/DELETE` | `/api/v1/admin/tables/{table_id}` | `semantic:read` / `write` | 表详情/更新/删除 |
| `GET/POST` | `/api/v1/admin/tables/{table_id}/columns` | `semantic:read` / `write` | 列列表/创建 |
| `GET/PATCH/DELETE` | `/api/v1/admin/columns/{column_id}` | `semantic:read` / `write` | 列详情/更新/删除 |
| `GET/POST` | `/api/v1/admin/semantic-models/{id}/metrics` | `metric:read` / `write` | `limit/offset/code` 过滤 |
| `GET/PATCH/DELETE` | `/api/v1/admin/metrics/{metric_id}` | `metric:read` / `write` | 指标详情/更新/删除 |
| `GET/POST` | `/api/v1/admin/{tables|columns|metrics}/{target_id}/synonyms` | 对应 read / write | 同义词子资源 |
| `PATCH/DELETE` | `.../synonyms/{synonym_id}` | 对应 write | 修改/删除同义词 |
| `POST` | `/api/v1/admin/semantic-models/{id}/import` | `semantic:write` | YAML 或 CSV，支持 `dry_run` |
| `POST` | `/api/v1/admin/semantic-models/{id}/validate` | `semantic:read` | 返回 `{errors,warnings}`，不写库 |
| `GET` | `/api/v1/admin/semantic-models/{id}/graph` | `semantic:read` | 指标→表→列血缘 |

模型内唯一约束：model `(tenant_id, name)`、table `(model_id, table_name)`、column `(table_id, column_name)`、metric `(model_id, code)`、synonym `(target_type, target_id, term)`；冲突映射 `409 SMQ-SEM-002`。指标维度存于 `cp_metric_dimension`（`(metric_id, column_id)` 唯一，随 metric/column 级联）。指标 `format` 是结构化 JSON `{unit, decimals}`；`owner_id` 指向租户内用户。

### 8.1 导入契约

同一个导入 URL 按 Content-Type 分派，两种传输解析后走完全相同的 `parse_import` / diff / apply 路径，结果一致：

- **前端 `multipart/form-data`**：`file` 为上传文件（只接受 `.yaml`/`.yml`/`.csv`，UTF-8，容忍 BOM），`dry_run` 为表单布尔值（缺省 `true`）。单文件只含 `tables.csv` 时按列头识别类型，未提供的 CSV 部分按空表处理；也可用 `tables`/`columns`/`metrics` 三个文件字段一次上传三份 CSV。multipart 在 `request.form()` 解析后按 `UploadFile.size`/流式累计上限返回 `413 SMQ-COMMON-413`（无法在解析前预判，见 §12）；不支持的 Content-Type 返回 `415 SMQ-COMMON-415`。
  - **扩展名优先、其次分片 Content-Type、最后内容嗅探**：先要求扩展名 ∈ `{.yaml,.yml,.csv}`；若分片自带具体 Content-Type 但与扩展名族冲突（例如 `.yaml` + `text/csv`）返回 `415 SMQ-COMMON-415` 且 `details.errors[].code=content_type_mismatch`，绝不静默按扩展名解析。映射：yaml 族 `application/yaml`、`text/yaml`、`application/x-yaml`、`text/x-yaml`、`application/vnd.yaml`；csv 族 `text/csv`、`application/csv`、`text/plain`、`application/vnd.ms-excel`；`application/octet-stream` 或缺失表示不声明格式，退回按扩展名。三方一致后才解析。
- **CI `application/json`**（文件原文不做改写）：请求体同样受 5 MiB 限制，先看 `Content-Length` 超限直接 `413` 不读 body，缺失/伪造时按流式累计字节中断，绝不整读进内存后再判断。

```json
{"format": "yaml", "content": "<YAML 文本>", "dry_run": true}
{"format": "csv", "tables": "<tables.csv>", "columns": "<columns.csv>", "metrics": "<metrics.csv>", "dry_run": true}
```

- **YAML**：`model{name,description,dialect,schema_name}` + `datasource_code` + `tables[].columns[]` + `metrics[]`；指标支持 `owner`（username/email）、`format{unit,decimals}`、`dimensions[{column,is_default}]`、`calibre_note`、`synonyms`。模型按 URL id 定位并更新字段；`datasource_code` 必须属于当前租户。
- **CSV**：`tables.csv` 列头 `table_name,business_name,comment,grain,pk_columns,is_visible,tenant_filter_column`；`columns.csv` 列头 `table_name,column_name,data_type,business_name,description,semantic_type,is_filterable,pii_level,mask_rule,enum_values,synonyms`；`metrics.csv` 列头 `code,name,expression_sql,aggregation,time_column,format_unit,format_decimals,owner,calibre_note,status,synonyms,dimensions`。UTF-8（容忍 BOM），列表字段用 `|` 分隔（出现逗号即拒绝）；维度写 `table.column:default` 表示默认维度。CSV 不含 model 段，模型由 URL 决定。
- 自然键：表 `table_name`、列 `(table_name, column_name)`、指标 `code`。**只 upsert，不删除**。解析失败整单拒绝（`422 SMQ-SEM-003`，不部分写入）；`dry_run` 返回 `{dry_run,applied,created[],updated[],unchanged[],errors[],warnings[]}`，`updated` 带字段级 `before/after`；二次导入幂等。
- **并发闸门**（JSON 与 multipart 都在解析后、写事务前生效）：同一 model 同一时刻只允许一个导入，第二个立即 `409 SMQ-SEM-002`（`details.reason=import_in_progress`，带 `model_id`）；全租户/实例共享的导入并发上限 `SMQ_IMPORT_MAX_CONCURRENCY`（默认 4），超出返回 `429 SMQ-SYS-002`（`max_concurrency`，可重试）。锁与信号量槽都有 `SMQ_IMPORT_LOCK_TTL_SECONDS` 租约，进程崩溃后自动释放。选择 429 而不是 409：全局超限是瞬时容量问题，语义是“稍后重试”，而 409 留给同一 model 的确定性冲突。

### 8.2 validate 门禁

`validate_model()` 是发布门禁的唯一实现（第三块发布复用，不重复实现）。当前覆盖：表达式 `table.column` 必须属于本 model 且表可见；`pii_level >= L1` 必须有 `mask_rule`；指标必须有 `owner` 与 `calibre_note`；model dialect 必须与 datasource dialect 一致；此外校验主键列、时间列、维度归属和不可见表。返回结构 `{errors:[{code,path,message,severity}], warnings:[...]}`。

### 8.3 迁移与兼容

`0007` 不重建既有表、不删除既有数据：`cp_semantic_table/column/metric` 的 0002 列通过 `RENAME COLUMN` 映射到 M1 字段，并回填 `semantic_type`（由 `is_dimension/is_measure` 推导）与 model `dialect`（取 datasource）。有信息量的旧列先迁移再删除，不保留并存：model `config.schema_name` 与表级唯一 `physical_schema` 汇入 model `schema_name`，metric 旧 `unit`/`format` 写入 `format_config`（`format` 保留在 `legacy_format`）。`config`、`physical_*`、`is_dimension/is_measure`、旧 `format/unit` 列随后全部 `DROP COLUMN`；新增 `cp_metric_dimension`。降级回到 0006 时恢复 0002 列名与已删除列的结构（默认值），但**不恢复这些列中被清理的旧值**。清理前后用现有 YAML/CSV 样例做导入回放，断言导入结果与落库行完全一致。

### 8.4 发布快照、门禁、激活与回滚（M1 第三块）

权限点：`release:read|publish|rollback`。`tenant_id` 一律取 Principal。

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET/POST` | `/api/v1/admin/releases` | `release:read` / `publish` | 列表（`status/limit/offset`）/ 创建 draft；创建时生成快照与 hash |
| `GET/PATCH/DELETE` | `/api/v1/admin/releases/{id}` | `release:read` / `publish` | 详情 / 改描述（仅 draft） / 删除（仅 draft） |
| `POST` | `/api/v1/admin/releases/{id}/publish` | `release:publish` | 跑门禁后发布并激活 target（默认 tenant） |
| `POST` | `/api/v1/admin/releases/{id}/rollback` | `release:rollback` | 按 target 回滚到更早的 published 版本 |
| `GET` | `/api/v1/admin/releases/active?target_type=&target_key=` | `release:read` | 当前生效 activation |

- **快照形状固定**：`{prompts{},datasources[],tables[],columns[],metrics[],synonyms[],access_policy{row_filters[],column_masks[]}}`。`prompts` 是该租户每个 `code` 的当前 active 提示词（含 `content/variables/version`），供编排按 `code` 读取；`tables[]` 额外带 `datasource_id` 以解析执行数据源。创建请求可带可选 `model_ids[]` 限定纳入的语义模型（测试隔离用），不改变形状；不传则纳入租户全部模型。快照不包含 `secret_ref`/密码。
- **hash**：`json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False)` 后 SHA-256；同一快照的对象键顺序变化不影响 hash（测试覆盖）。
- **版本**：draft 创建时在 `pg_advisory_xact_lock(hashtextextended(tenant,0))` 下取 `max(version)+1`，并有 `(tenant_id, version)` 唯一约束兜底；并发创建不冲突（测试覆盖）。`semantic_version` 取纳入模型的最大 version，`agent_version`/`prompt_version` 取当前 `active` 版本（无则 0）。
- **发布门禁（一次返回全部错误）**：复用 `validate_model()`，不重复实现。`errors[]` 每项为 `{resource_type,identifier,rule,message}`，`rule` 为 `gate_1..gate_5`；失败统一 `422 SMQ-REL-003`。
  1. `gate_1`：`metric.expression_sql` 引用的 table/column 必须存在且 `is_visible`（时间列/维度/主键引用也归入此类）。
  2. `gate_2`：快照内 datasource 只读探针必须通过；未验证的 Doris 允许跳过并以 mock 结果继续，返回 `warnings[]` 标明 `verification_status`。
  3. `gate_3`：`pii_level >= L1` 的列必须有 `mask_rule`。
  4. `gate_4`：指标必须有 `owner_id` 与 `calibre_note`。
  5. `gate_5`：activation target 合法（user 必须是本租户用户、group 必须是本租户角色、tenant key 必须是当前租户），并由部分唯一索引保证每 target 仅一个 current；并发插入/切换在 flush 阶段命中该唯一索引时映射 `409 SMQ-REL-004`（publish 与 rollback 两条路径都捕获，不再冒泡 500）。409 的 `details` 带 `conflict_on`（撞的 `target_type`/`target_key`、本次 `release_id`、被冲突的 `current_release_id`，冲突分支会按 target 反查真实 current，未能反查时为 `null`）与可执行的 `suggested_action`（重读当前 activation，必要时归档/取代后重试），客户端无需再查库即可定位冲突。
- **逐项门禁摘要**：成功响应与失败 details 都带 `gates[]`，固定 5 项 `{gate,name,status,error_count,warning_count}`（`status` 为 `pass|fail`），只报失败项会让调用方分不清“没检查”和“通过了”；`errors[]` 保持不变。
- **激活**：发布时旧 current 置 `is_current=false` 并回填 `superseded_by`，再插入新行；`(tenant_id,target_type,target_key) WHERE is_current` 部分唯一索引兜底。
- **回滚**：只写新的 activation 指向该 target 历史中更早的 published 版本，release 行/状态/版本均不变；没有更早历史时该 target 进入 `skipped[]`（`no_earlier_published_release`），整个调用仍 200。成功后旧 activation 置 false 并回填 `superseded_by`。
- **不可变**：published 后 PATCH/DELETE 返回 `409 SMQ-REL-006`；publish 只接受 draft（否则 `SMQ-REL-002`）。

### 8.5 配额策略（M1 第三块）

权限点：`quota:read|write`。`cp_quota_policy` 使用方案原生列：`subject_type(tenant|user|role)`、`subject_key`、`period(day|month)`、`max_queries`、`max_rows`、`max_runtime_ms`、`max_llm_tokens`、`is_active`，唯一键 `(tenant_id,subject_type,subject_key,period)`；tenant/user 的 uuid 另存 nullable `scope_id`（role 为 NULL，两种标识体系不混列），CHECK 约束二者一致；legacy 的 `name/scope_*/max_tokens/max_cost/enabled/config` 在 0008 中被移除（未部署）。`0008` 降级时若仍存在 `subject_type='role'` 行会**报错拒绝**（legacy uuid 列无法表达角色码），需先导出/删除角色配额再降级。

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET/POST` | `/api/v1/admin/quota-policies` | `quota:read` / `write` | `subject_type` 过滤、分页 |
| `GET/PATCH/DELETE` | `/api/v1/admin/quota-policies/{id}` | `quota:read` / `write` | 详情/更新/删除 |
| `GET` | `/api/v1/admin/quota-policies/effective?user_id=&role_keys=&period=` | `quota:read` | 解析生效值及来源 |

优先级：**user 覆盖 > role 覆盖 > tenant 默认**；多个 role 对同一字段取最严格（最小值）。`source` 逐字段返回 `user:<id>` / `role:<code>` / `tenant:<id>` / `none`。`user_id` 未显式传 `role_keys` 时自动读取该用户角色。subject 必须属于当前租户（tenant 可传 id 或 code，落库统一为 id 字符串）；重复 subject+period 返回 `409 SMQ-QTA-002`。本块不做计量。

### 8.6 审计查询（M1 第三块）

权限点：`audit:read`。`GET /api/v1/admin/audit/queries` 只读查询 `dp_audit_query_log`，支持 `user_id/status/started_at/ended_at/limit/offset`；按 `occurred_at DESC, id` 稳定分页。0008 为日志增加 `status`（默认 `success`）并建 `(tenant_id,occurred_at)` 索引。管理 API **不写审计**。

### 8.7 Agent / 提示词版本（M1 第三块）

权限点：`agent:read|write|publish`。

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET/POST` | `/api/v1/admin/agents` | `agent:read` / `write` | 列表（`name/status`）/ 创建新版本（同名自动 `max+1`，draft） |
| `GET/PATCH/DELETE` | `/api/v1/admin/agents/{id}` | `agent:read` / `write` | draft 可改/删；published 拒绝 |
| `POST` | `/api/v1/admin/agents/{id}/publish` | `agent:publish` | draft→active，旧 active→archived |
| `GET/POST` | `/api/v1/admin/prompt-templates` | `agent:read` / `write` | 列表（`code/status`）/ 创建新版本（同 code 自动 `max+1`） |
| `GET/PATCH/DELETE` | `/api/v1/admin/prompt-templates/{id}` | `agent:read` / `write` | draft 可改/删 |
| `POST` | `/api/v1/admin/prompt-templates/{id}/publish` | `agent:publish` | draft→active，旧 active→archived |

版本分配在 `pg_advisory_xact_lock` + `max(version)+1` 下完成，`(tenant_id,name,version)` / `(tenant_id,code,version)` 唯一兜底。active/archived 版本不可修改/删除（`409 SMQ-AGT-003`）。`status` 统一为 `draft|active|archived`；release 的 `agent_version`/`prompt_version` 取当前 active 的最大 version。

**publish 的事务语义**：同名发布在 `pg_advisory_xact_lock(hashtextextended("agent-publish:<tenant>:<name>"))` 下串行执行，同一事务内先归档旧 active 再写新 active；`(tenant_id,name) WHERE is_active` 部分唯一索引（0009）只是最后防线，不承担并发控制。并发发布同名两个 draft 只会留下一个 active（测试覆盖）。

### 8.8 SQL 安全层（M2 第一块）

`app/sqlguard` 把 PG 与 Doris 的 SQL 解析到**同一份内部 IR**，安全校验与策略改写只作用于 IR，方言解析器/序列化器仅出现在两端；不存在两套方言校验规则。入口：

```python
guard_sql(sql: str, dialect: Literal["pg", "doris"], snapshot, principal)
# -> GuardResult(sql, params, applied_policies[], warnings[], limit)
# 或抛出统一错误信封：SMQ-DP-003（400）/ SMQ-DP-006（403）
```

- 解析器：PG 用 `pglast`（`parse_sql_json` 转 IR，回写经 `RawStream`），Doris 用 `sqlglot(dialect="doris")`。回写后的 SQL 可用本方解析器再次解析（round-trip 测试）。
- IR 顶层为 `Query`：`columns / from_ / joins / where / group_by / having / order_by / limit / offset / ctes / unions / distinct`；表达式节点覆盖列、字面量、参数、函数、布尔/比较、IN/BETWEEN/IS NULL/LIKE、CASE、CAST、EXTRACT 与子查询。
- 快照：`Snapshot.from_dict()` 直接消费 M1 release 的 `{prompts,datasources,tables,columns,metrics,synonyms,access_policy{row_filters,column_masks}}`；`prompts` 由编排层读取，SQL 层忽略。SQL 层只读快照，不访问数据库。`principal` 只要求 `tenant_id`。列的 `is_visible=false` 视为不在授权范围，引用即 `SMQ-DP-006`。

**Layer 1（静态校验）**

1. 只接受单条 SELECT；CTE 必须是 SELECT，写 CTE（INSERT/UPDATE/DELETE）拒绝；DDL/DML/多语句在解析阶段拒绝。注释不参与语义，`--`、`/* */`、Doris `#` 均不能隐藏表名或关键字。
2. 表白名单 = 快照中 `is_visible=true` 的表；带 `schema.table` / `db.table` 一律拒绝，不做跨库访问。
3. 列白名单来自快照；`SELECT *` 展开为可见列并记 warning；多表展开重名时生成唯一别名（如 `c_id`），保证输出列名唯一。
4. 函数白名单：聚合与常用标量函数放行；UDF、`pg_read_file` / `pg_ls_dir` / `lo_import` / `dblink` / `sleep` / `load_file` / `sys_exec` / `hdfs` / `broker` / `export` 等文件、系统、网络函数拒绝。
5. 子查询、`EXISTS`、FROM 子查询与 `UNION [ALL]` 的每个分支都按同一套表白名单/列白名单校验，任一分枝越权即整条拒绝。
6. `LIMIT`：缺省补 `200`；`>5000` 改写为 `5000` 并记 warning（不拒绝）；`LIMIT 0` / 负数拒绝。

**Layer 2（策略改写）**

- 行过滤：快照 `access_policy.row_filters` 以 `表.tenant_filter_column = 绑定参数` 注入 WHERE，与用户 WHERE 用 `AND` 合并，**参数绑定**（PG `$n` / Doris `?`），不在 SQL 文本中拼值；OR 条件整体被括号包住，不能绕过租户过滤。CTE、FROM 子查询、表达式子查询与 UNION 分支中出现的基础表都会注入。
- 列脱敏：`pii_level` / `mask_rule` 命中的列改写为 `CASE WHEN col IS NULL THEN NULL ELSE '***' END`，保留 NULL 语义且不执行快照中的任意 SQL；直接列输出保持原列名，并记录 warning。
- 改写后**再次执行 Layer 1 校验**，通过后才回写方言 SQL。`applied_policies[]` 逐项返回 `{type: row_filter|column_mask|limit, detail}`；同一 `table.column` 脱敏策略只报告一次。
- 错误 `details` 含 `rule`、`location` 与截断后的原始 SQL `snippet`；错误响应、日志均不回显任何凭据。

**唯一执行入口（M2 验收追加）**

- 所有执行 SQL 的数据面入口（问数主链路、导出、评测、即席数据源 SQL 及后续路由）统一调用 `app.sqlguard.execute.execute_guarded_sql(sql, dialect, snapshot, principal, executor)`：先 `guard_sql` 校验/改写，**只有通过后才调用一次**适配器 `run_select`。返回 `SqlExecution`（安全 SQL、绑定参数、`applied_policies`、warnings、强制 `limit`、列/行/`truncated`）。
- 强制 LIMIT（默认 200 / 上限 5000）与 SELECT 白名单只由安全层产生；`run_select` 是适配器受控底层，只接受安全层已改写的 SQL、参数和 LIMIT，**不暴露给任何路由或业务服务直接调用**。`tests/test_sqlguard.py::test_no_sql_execution_bypasses_the_guard` 扫描 `app/` 断言：`.run_select(` 的唯一调用点是 `sqlguard/execute.py`，定义只存在于两个适配器、抽象基类与执行协议；并断言入口源码中 `guard_sql(` 位于 `run_select(` 之前。被拒绝的 SQL 不会触达适配器（测试断言执行器零调用）。
- 数据源连接探活（`probe_readonly`）只执行固定内建语句（`SELECT 1`、故意写入以证明只读、`ROLLBACK`），不接受调用方 SQL，也不走 `run_select`；它不是可注入 SQL 的执行入口，路由只触发固定探针。

### 8.9 会话与 SSE 链路骨架（M2 第二块）

**REST 会话接口（query-svc）**

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `POST` | `/api/v1/query/sessions` | `query:run` | 创建会话，绑定当前租户生效 release，返回 `{session_id, release_id}`（201） |
| `GET` | `/api/v1/query/sessions/{sid}` | `session:read:self` 或 `session:read:all` | 会话详情（状态、turn_count、release_id）；他人会话 404 |
| `GET` | `/api/v1/query/sessions/{sid}/turns` | 同上 | 轮次历史，`limit`(1–500)/`offset` 分页，`items/total/limit/offset` |
| `POST` | `/api/v1/query/sessions/{sid}/turns` | `query:run` | `{question, clarification?}`，返回 `text/event-stream` |

- 租户/用户来自 Principal，不接受请求体或 header 覆盖；他人会话对 `session:read:self` 用户表现为 404（不泄露存在性），`session:read:all` 可读他人会话与历史。
- 会话/轮次只写数据面表 `dp_query_session` / `dp_query_turn`，不改 `cp_*`；`202612291100` 增加 `dp_query_turn.clarification` 与 `(tenant_id, created_at)` 索引（配额扫描 + 历史排序）。
- 多轮上下文只取当前会话最近 **3 个已完成轮次**，加上本轮命中的语义层快照；完整历史只用于展示。
- 配额只做**预检**：按天/月调用 M1 的生效配额解析，统计当前用户自周期起点以来的非取消轮次；超限直接 `429 SMQ-DP-007`，不创建轮次、不写计量（`dp_quota_usage` 计量在 M3）。

**SSE 事件契约（外部契约，改名/改序需版本化）**

- 每个数据帧固定 `event: <name>\ndata: <json>\n\n`；`data` 必含 `seq`（从 0 开始、单调递增，仅供客户端去重/补洞）与 `turn_id`。
- 顺序固定，可选段可跳过但不可重排：
  1. `accepted` `{turn_id, release_id}`
  2. `intent` `{intent, entities[], confidence, ambiguity[]}`
  3. `semantic_hits` `{tables[{id,name}], metrics[{code,name}], columns[]}`
  4. `sql_draft` `{sql, dialect}`
  5. `sql_checked` `{sql_rewritten, applied_policies[{type: row_filter|column_mask|limit, detail}], warnings[]}`
  6. `rows_preview` `{columns[{name,type}], rows[][], row_count, truncated}`
  7. `chart_spec` `{chart_type, x, y, series[], reason}`
  8. 终态**恰好一个**：`done {latency_ms, usage}` / `error {code,message,details,recoverable,suggested_action}` / `clarify {question,options[],field}`
- `ping` 每 `SMQ_SSE_HEARTBEAT_SECONDS`（默认 15s）发送 `event: ping\n\n`，无 `data`、不占 `seq`；终态后立即关闭，不再发送任何帧。
- `clarify` 是终态但**不是错误**：该轮状态记为 `clarify`，问题写入 `answer`；下一轮带 `clarification` 可继续。
- 客户端断连：每帧检查 `request.is_disconnected()`，断连即取消生成器任务（`aclose` + `finally`）、不发送 `done`、不消耗配额；轮次落为 `cancelled`。该持久化用 shielded task，避免与 Starlette 的取消竞争导致轮次停在 `pending`。
- 生成器违反协议（首帧不是 `accepted`、顺序回退、终态后继续产出）会记录 `sse_protocol_violation` / `sse_generator_yielded_after_terminal` 并抛 `SseProtocolError`；`SMQ_SSE_TERMINAL_AUDIT_SECONDS` 是终态后检测窗口。响应头已发出时客户端只能看到已刷出的帧，错误由服务端日志/测试断言保证。

**生成器与配置**

- `TurnGenerator` 协议为 `run(ctx) -> AsyncIterator[TurnEvent]`，事件是 Pydantic 模型；本块用 AgentScope/LiteLLM 实现同一协议，**不改 SSE/事件契约**。
- `MockTurnGenerator` 保留供测试/联调：`SMQ_TURN_GENERATOR=mock`、`SMQ_TURN_MOCK_SCRIPT=normal|error|clarify|timeout`，打通正常、错误、澄清、超时四条路径；`timeout` 触发的终态错误码为 `SMQ-DP-008`。
- `SMQ_SSE_TURN_TIMEOUT_SECONDS`（默认 300）控制单轮总预算；超时同样以 `error SMQ-DP-008` 结束并清理生成器。
- 测试用 `tests/sse_client.py` 的增量 ASGI transport 真实读取流并模拟 `http.disconnect`（stock `httpx.ASGITransport` 会缓冲整个响应，无法测断连）。

### 8.10 AgentScope + LiteLLM 编排（M2 第三块）

**DAG 与角色**

`parse_intent → retrieve_semantics → plan → generate_sql → lint_sql → execute → format`。AgentScope 负责运行 Agent/模型循环，LiteLLM 是唯一网关；业务代码不导入任何厂商 SDK，也不在 `app/` 写具体模型 id。

- 模型只按角色引用：`intent`（小）、`plan`（中）、`sql`（强）、`format`（小）；LiteLLM 的 `model_name` 即角色别名，示例映射见 `deploy/litellm-config.yaml`。
- 本 DAG 中 `parse_intent` / `retrieve_semantics` / `plan` / `format` 是确定性的（基于发布快照与工具），只有 `sql` 角色发起模型调用；四个角色模板都由快照提供，后续可切换到对应角色而不改外部契约。
- 提示词只从快照 `prompts.<code>` 读取（本链路要求 `sql`）；缺失即 `accepted → error`（`details.reason=prompt_template_missing`），不启动任何模型调用。模板用 `string.Template` 渲染 `$question/$plan/$semantic_context/$intent/$history/$clarification`。
- 固定五个只读工具，全部只看当前快照且过滤 `is_visible`：`list_tables`、`get_table_schema`、`search_metrics(keyword)`、`sample_values(column, limit≤20)`、`explain_metric(code)`。工具由编排层确定性调用；暴露给模型的 toolkit 每个函数都先经过共享计数器，单轮超过 `SMQ_TURN_MAX_TOOL_CALLS` 立即抛错并以 `SMQ-DP-004`（`reason=tool_call_budget_exceeded`）终止，不依赖模型自律。
- 生成 SQL 必须走 `execute_guarded_sql`（M2 第一块唯一入口），没有第二条执行路径。模型返回 `{"sql": "...", "dialect": "..."}` 或裸 SQL；方言最终以快照数据源为准。
- 自纠：校验/执行失败把 `{code,message,details}` 回喂模型，最多 2 次重试（共 3 次生成）；仍失败按校验类 `SMQ-DP-003` / 越权类 `SMQ-DP-006` / 执行类 `SMQ-DP-005` 终止。
- 预算：整轮模型调用 ≤3、总时长 ≤25s；超限/超时统一 `SMQ-DP-004` 终态（`details.reason=llm_call_budget_exceeded|timeout`），终态后不再产出事件。
- 结果映射到既有事件序：`accepted → intent → semantic_hits → sql_draft → sql_checked → rows_preview → chart_spec → done`；`clarify` 在 intent 后直接终态。`seq/turn_id` 仍由 SSE 传输层分配。
- 每轮 `done.usage` 含按角色 `calls/input_tokens/output_tokens/time_seconds` 及总计，经 `finish_turn` 写入 `dp_query_turn.usage`，并同步 `prompt_tokens` / `completion_tokens` / `trace.usage`。
- 执行数据源由快照表上的 `datasource_id` 选择；未找到时结构化 `SMQ-DP-005`（`reason=release_datasource_missing|datasource_not_found`），凭据只存在于适配器内部，不写日志/快照。

> **启用真实 LLM**：真实模型轮次要求 `SMQ_TURN_GENERATOR=agentscope`，并让业务侧直连一个 LiteLLM 代理（SDK 经 `litellm.acompletion` 调用），因此必须同时配置 `SMQ_LITELLM_API_BASE`（指向已部署代理，如 compose/k8s 中的 `litellm` / `smq-litellm.smq.svc:4000`）与 `SMQ_LITELLM_API_KEY`；角色 → 模型映射见 `deploy/litellm-config.yaml`。示例栈在 `deploy/docker-compose.full.yml`（`litellm` 服务）与 `deploy/k8s/configmap.yaml` 已设置好 `SMQ_LITELLM_API_BASE/API_KEY`。若 `SMQ_TURN_GENERATOR=agentscope` 但 `SMQ_LITELLM_API_BASE` 为空，服务启动时会打 `llm_generator_misconfigured` 告警且真实模型调用会失败——本地联调请用 `SMQ_TURN_GENERATOR=mock`（见 §8.13/§9），不影响其他模式。

### 8.11 结果格式化、图表规则与 Demo（M2 第四块）

**`rows_preview` 格式化（`app/query/formatting.py`）**

- 预览最多 **200 行**；超出时只返回前 200 行并置 `truncated=true`。`row_count` 是**执行器实际返回的行数**（已受 SQL `LIMIT` 约束），不是数据库总行数；需要真实总数必须另发 COUNT 查询，本块不做。
- 列顺序与列名来自执行结果（生成 SQL 时为 join 重名列写唯一别名），`columns[].type` 由首行非空值推断，取值 `boolean|integer|number|timestamp|date|string|unknown`。
- `decimal` / `numeric` 一律转**字符串**并保留原始标度（如 `"123.4500"`），绝不经过 float。
- `datetime` / `time` 输出 ISO 8601；无时区值按 UTC 补 `+00:00`，带时区值保留原偏移；`date` 输出 `YYYY-MM-DD`。
- 数据库 NULL 保持 JSON `null`，不转空字符串。
- 单元格按 `columns` 顺序展平为数组（`rows[][]`），不发送列名重复的对象。

**`chart_spec` 规则（`app/query/charting.py`）**

按顺序匹配，命中即停：

| 条件 | `chart_type` |
| --- | --- |
| 维度（非数值列）≥ 2 | `table` |
| 恰好 1 个时间维度 + 1 个度量 | `line` |
| 1 个维度 + 1 个度量 + 问题含 `占比/比例/百分比/份额/构成` + 去重类别 1–8 | `pie` |
| 1 个非时间维度 + 1 个度量 | `bar` |
| 其他 | `table` |

- 输出固定 `{chart_type, x, y, series[], reason}`；`series[]` 为 `{name, data[]}`，数据取自本次预览行。
- 仅当规则结果为 `table` 时，才可调用 `format` 角色请求图表建议（`SMQ_TURN_CHART_LLM_SUGGESTION`，默认 `true`，需快照存在 `format` 提示词）；不额外占用 SQL 重试次数，但计入整轮 3 次/25s 预算。
- 建议必须经过结果列复验：列必须存在、`y` 必须是度量、`line.x` 必须是时间、`bar/pie.x` 必须是维度、`pie` 类别 ≤8、`series` 必须是度量。不合法建议丢弃并回退 `table`，`reason` 追加 `LLM suggestion rejected: ...`，同时记录 `chart_suggestion_rejected` 警告日志；规则已给出 `bar/line/pie` 时不接受建议覆盖。
- 确定性通过率（30 条 golden）：intent 30/30 = **100%**（阈值 <85% 切模型），format 30/30 = **100%**（阈值 <90% 切模型），两项均保持确定性、不切换。口径与判断见 [`docs/m2-report.md`](docs/m2-report.md)。

**越权审计**

- 每次 `SMQ-DP-006` 都记录 WARN `turn_sql_forbidden`（原始 SQL、rule、被拒标识，如 `orders.internal_note`）并写入 `dp_audit_query_log`：`action=query.sql_forbidden`、`status=denied`，detail 含 `sql/rule/identifiers/attempt`。审计写失败只记 `turn_sql_forbidden_audit_failed`，不改变终态。

**Demo 脚本（`scripts/demo_query.py`）**

```bash
# 需先启动 admin-svc(8001) 与 query-svc(8002)，query 可用 SMQ_TURN_GENERATOR=mock 离线运行
uv run --directory backend python ../scripts/demo_query.py \
  --question '最近7天订单量'
# 可选：--admin-base/--query-base/--username/--password/--tenant-code/--clarification
```

脚本只用标准库：登录 → 建会话 → 发起一轮问题 → 逐帧打印 SSE；仅在收到 `done` 终态时退出码 0，任何 HTTP 错误、`error`/`clarify` 终态或流提前结束均非 0。默认账号为 bootstrap 管理员 `admin@smq.io / ChangeMe123!`（可用同名环境变量覆盖）。

**压测方法与结果**

- 场景：`backend/perf/locustfile.py` 提供 `ImportScenario`（100 并发、约 1 MiB YAML、multipart `dry_run=true`）与 `QueryScenario`（并发完整 SSE turn，`SMQ_TURN_GENERATOR=mock`）。
- 运行方式、环境、P95/P99、分步耗时与结论见 [`docs/perf-m2.md`](docs/perf-m2.md)；原始 Locust CSV 在 `backend/perf/results/`。
- 单机单容器数字仅用于定位相对瓶颈，不代表生产容量；压测未修改任何产品代码。

### 8.12 容量与连接池（M2 架构补充）

两个服务各自建一个 SQLAlchemy 连接池（`AsyncAdaptedQueuePool`），池大小不是拍出来的，按“单实例并发量 × 每次请求真正占用连接的时间比例”反推。连接只在执行 SQL 的事务期间被占用；LLM 等待、SSE 心跳期间不占连接（`create_turn` 在返回流式响应前 `rollback()`，后续只在落库时短暂取连接）。

**query-svc：100 并发 turn**

- 目标并发 `N=100`；mock 生成器整轮时延 `L≈250 ms`（`docs/perf-m2.md` 基线）。
- 单轮占用 DB 的时间 `H` 由三段组成：轮次开始前读取会话/历史/发布快照 `≈15 ms`，SQL 执行前后的元数据与审计（执行本身走数据源连接池）`≈25 ms`，终态/取消落库 `≈10 ms`，合计 `H≈50 ms`。
- Little 定律：`C = N × H / L = 100 × 0.05 / 0.25 = 20`。取 25（+25% 余量）作为 `SMQ_QUERY_DB_POOL_SIZE`，再加 10 overflow 吸收突发，上限 35。
- 真实 LLM 轮次 `L` 是秒级，`H/L` 更小，因此 mock 是连接压力的最坏情况；100 并发是当前压测目标，不是生产上限。

**admin-svc：导入 + 管理请求**

- 导入闸门把并发导入限制为 4，每个导入整段事务占 1 条连接 → 4。
- 其余管理请求目标 `N=50`，平均时延 `L≈1 s`、占连接 `H≈0.1 s` → `50 × 0.1 / 1 = 5`。
- 合计 9，取 `SMQ_ADMIN_DB_POOL_SIZE=10`，overflow 5，上限 15。闸门落地前 100 并发导入需要 90+5 条连接，这正是压测中 `QueuePool` 超时的根因。
- 登录是特例：Argon2 校验已移到线程池（`asyncio.to_thread`），不再串行阻塞事件循环。10+5 下 100 并发登录探针 100% 成功、P95 3.4 s（修复前默认 5+5 为 46% `SMQ-SYS-001`/超时失败，见 `docs/perf-m2.md`）。

**等待与失败**

- `SMQ_DB_POOL_TIMEOUT_SECONDS=5`：正常 DB 操作 p99 远低于 100 ms，5 s 足够吸收瞬时排队；等不到连接即 `503 SMQ-SYS-001`（`retryable=true`），而不是继续挂住或返回 500。已开始的 SSE 轮次以同码 `error` 终态结束。
- `/healthz.database_pool` 每 15 s 抓取一次即可：`waiting > 0` 持续出现或 `utilization > 0.8` 应扩容池或减少单实例并发。`checked_out` 是当前借出数，`overflow` 是超出 `pool_size` 的部分，`size` 是实际池大小。
- 两个服务合计最多 `(10+5)+(25+10)=50` 条连接；PostgreSQL `max_connections` 100 仍留出维护余量。多副本时按副本数线性放大，需同步调大数据库上限或接 PgBouncer。
- 调整并发目标时重新套公式：`pool_size ≈ 1.25 × N × H / L`，overflow 取 `pool_size` 的 30%～40%。

### 8.13 CSV 导出与 Temporal 工作流（M3 第二块）

**接口（query-svc）**

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `POST` | `/api/v1/query/exports` | `query:export` | `{turn_id, format=csv, page_size}`；20 s 内完成则直接 `succeeded`，否则 202 + `workflow_id` |
| `GET` | `/api/v1/query/exports/{task_id}` | `query:export` | `{status, pages_done, pages_total, bytes, re_guarded, policy_diff?, download_url?, error_code?, error_message?}`；他人任务 404 |

- 请求体**只收 `turn_id`**（`format`/`page_size` 可选）。携带 `sql_text`/`sql_ir_hash` 等旧字段直接 422（`details.field_errors`），没有兼容分支。服务端从该 turn 的 `dp_query_sql` 行取 draft/rewritten SQL 与 `release_id`，用**当前**快照与权限重新走 IR 安全层；turn 不存在或不属于当前用户 → 404，turn 未成功、SQL 行非 `ok` → 422（`reason=turn_not_exportable`），绝不回退到任何客户端输入。
- 任务写入 `dp_export_task`（迁移 `202612291500` 起列名为 `guarded_sql`：turn 记录中的改写 SQL；另有 `source_sql`：turn 的 draft，供每个活动重新过安全层），状态 `pending → running → succeeded|failed`；创建时同事务写审计 `query.export.requested`，完成/失败在同一状态事务写 `query.export.completed` / `query.export.failed`（审计不走 MQ）。
- **再守卫可见性（迁移 `202612291600`，ADR-0008）**：任务创建时用当前快照重新守卫 turn 的 draft，与 turn 的 `rewritten_sql` 归一化比较；不同则 `dp_export_task.re_guarded=true`，`policy_diff` 记录 before/after、`applied_policies` 与 token diff，**导出照常执行**。响应与轮询都返回这两个字段。

**唯一执行入口与同步上限**

- 导出同样只调用 `app.sqlguard.execute.execute_guarded_sql`：行过滤/脱敏在包装 CTE 内部生效，外层由安全层强制 `LIMIT`（页大小被 `MAX_LIMIT=5000` 夹紧，满足"每页 ≤50k"），并带 `OFFSET`。`tests/test_sqlguard.py::test_no_sql_execution_bypasses_the_guard` 的 AST 白名单覆盖 `app/export/**`。
- 同步路径硬上限是**模块常量** `app/export/service.py::SYNC_EXECUTION_HARD_TIMEOUT_SECONDS = 20`，不在 `Settings`/环境变量中，不能被运维调大；注释要求它必须小于 Nginx `proxy_read_timeout`（60 s）。超时、或遇到可重试的瞬时失败，一律把整单交给 Temporal（202），**没有灰区**；权限/校验类不可重试失败直接返回错误并标记 `failed`。
- Temporal 不可用（连接/启动工作流失败）→ 任务标 `failed`，HTTP **503**，错误码 `SMQ-SYS-001`（`DependencyUnavailableError`；该系统容量码现有默认语义是 DB 池超时，此处 message/details 明确写 `temporal_unavailable`，不新增错误码），不是 500。

**工作流与活动**

- Workflow：`ExportQueryWorkflow`（`app/export/workflow.py`）；活动：`plan_pages` → `fetch_page` → `write_csv_chunk` → `finalize`，另加 `mark_failed`。工作流只做控制流，不访问网络/DB/对象存储/时钟；`workflow.unsafe.imports_passed_through()` 隔离活动实现。
- `plan_pages`：起始权限复核 → 载入 turn 记录绑定的 release 快照 → 用当前快照重新改写 `source_sql` 并比对 `sql_ir_hash` → `COUNT(*)`（包装 CTE，外层 `LIMIT 1`）→ 超过 `SMQ_EXPORT_MAX_ROWS`（默认 100 万）拒绝 → 写 `pages_total`。
- **两处权限复核**：任务开始（`plan_pages`）和**每一页**（`fetch_page`）都调用 `load_principal_snapshot`（直接读 RBAC 表，不走 Redis 缓存），要求账号 active 且仍有 `query:export`；撤销 → `ApplicationError(non_retryable=True, type="SMQ-AUTH-006")`，工作流立即 `mark_failed`，已写分片**保留**（便于排查），不生成最终文件。
- 分页：`WITH __smq_export_page AS (<sql>) SELECT * FROM __smq_export_page`，由安全层加 `LIMIT page_size OFFSET (n-1)*page_size`；行值统一格式化为字符串（Decimal 定点、时间为 ISO、NULL 空串），页载荷 >1.5 MB 时以 `SMQ-COMMON-422`（`reason=export_page_too_large`）失败，提示减小 `page_size`（Temporal 默认 2 MB 载荷限制）。
- 幂等：分片对象键 `.../{export_id}.csv.parts/turn-{turn_id}/page-00001.csv`（逻辑键 `turn_id + page_no`，export id 隔离不同任务），重试覆盖同一对象；`pages_done` 只前进，`bytes` 用 `head` 差值累计；`finalize` 先 `head` 最终对象，存在则直接复用（整单重跑安全，**不支持断点续传**）。
- CSV：分片写入不含 BOM，`finalize` 组合 `UTF-8 BOM + header + 各分片`；空结果产出仅 BOM 的合法 CSV。对象键 `{tenant_id}/yyyy-mm/{export_id}.csv`；上传后删除分片（删除失败只告警）。
- 可重试分类：DB 连接/超时、对象存储错误 → 可重试（Temporal 最多 4 次，指数退避）；权限撤销、SQL 校验/越权、hash 变化、页过大、release 丢失 → 不可重试。
- 下载：`ObjectStorage`（`put/get/put_file/head/presign/delete`），默认 S3/MinIO（boto3，path-style + s3v4）；凭据来自 `secret_ref`（复用数据源 `env:`/`k8s-file:` 解析器，JSON 的 `username/password` 即 access/secret key），**不落库、不进日志、不回显**。`download_url` 每次轮询重新签名，TTL 15 分钟（`SMQ_STORAGE_PRESIGN_TTL_SECONDS=900`）。

**本地 Temporal / MinIO**

```bash
make export-up        # PostgreSQL + Redis + Temporal(auto-setup/UI) + MinIO
cd backend && uv sync # temporalio==1.38.0、boto3==1.45.9 已固定
cp ../.env.example ../.env   # 填 SMQ_STORAGE_SECRET_REF / SMQ_STORAGE_SECRET
make export-worker    # 轮询 smq-export；namespace smart-query
make export-down
```

- Temporal 与业务共用 PostgreSQL 实例，但数据库独立：`deploy/postgres/init-temporal.sql` 建 `temporal` / `temporal_visibility`；该脚本只在**全新** `smq_pgdata` 卷执行，已有卷需手工 `createdb`（见 compose 注释）。命名空间 `smart-query` 由一次性 `temporal-init` 创建，任务队列 `smq-export`，UI 在 `:8088`。
- **验证记录（如实）**：`temporalio/auto-setup:1.25.2` 与 `temporalio/ui:2.31.2` 镜像可拉取并实际运行（本环境用 podman `--network host` 启动，指向本地 5433 的 `temporal` 库）；`temporalio/admin-tools:1.25.2` 标签不存在，compose 已改用 `latest` 并需在正式环境改回可复核的固定 tag。启动 `app.export.worker` 后，对一条真实 `dp_export_task`（快照指向本地 PostgreSQL 的 `demo_orders`，5 行、`page_size=2`）执行 `ExportQueryWorkflow`，结果为 `succeeded`、3 页、48 字节，对象内容为 BOM + header + 5 行，presigned URL 可生成——即 **Temporal 工作流/活动/真实数据源链路已实测通过**。
- **MinIO 未能启动（发布阻塞项）**：本环境拉取 `minio/minio` 与 `minio/mc`（Docker Hub 及 Quay）均返回 `requested access to the resource is denied`（官方镜像需登录/已限制匿名拉取）。上述实测改用 **moto S3 兼容服务**（`python -m moto.server -p 9000`，仅验证用、不加入依赖）完成 put/head/get/presign 的真实 S3 API 路径；`deploy/docker-compose.export.yml` 中的 MinIO 服务与 `minio-init` 建桶逻辑**未在本环境验证**。放行前必须：可匿名/已授权拉取 MinIO 镜像 → `make export-up` → 用真实 MinIO 重跑同一导出并检查 `:9001` 控制台与 presigned 下载。
- 已知限制：分页依赖 turn SQL 自身的 `ORDER BY`（跨页无一致性快照，导出期间数据变化可能出现重复/缺失）；`page_size` 上限 5000（安全层硬上限）而非规格的 50k；Temporal 2 MB 载荷限制；空结果无表头。每页的执行审计见 §8.13.2。

### 8.13.1 问数 SQL 留痕（`dp_query_sql`，迁移 `202612291500`）

- 每个 turn 一行（`turn_id` 唯一）。执行前先插入 `status=running` 的行（含 draft/改写 SQL、release、datasource、耗时/尝试号），因此进程在查询中途崩溃也能看到“当时打算执行什么”；终态（`ok` / `blocked` / `failed` / `clarify`）与 turn 终态在**同一事务**里写定（`finish_turn`），保证有终态的 turn 一定有审计行。
- 字段：`draft_sql`（模型产出原文）、`rewritten_sql`（安全层输出、真正执行的那条）、`release_id`、`datasource_id`、`duration_ms`、`row_count`、`status`、`error_code`、`error_message`、`details`（clarify 的意图/候选口径/澄清问题，或 blocked 的具体 `rule` 名/命中项）、`perm_fp` 与 `role_snapshot`（**当时**的权限快照，事后审计不得用今天的权限表回推）。
- 安全层拒绝：`status=blocked`，保存原始 draft，`details.rule` 写具体规则（如 `column_not_allowed`），**零执行**；执行失败：`status=failed` + `error_code`；clarify：SQL 列为空，`details` 记录为何不确定。
- **陈旧引用净化**：发布快照引用的 datasource/release 可能在 turn 结束前被删除。写 `dp_query_sql` 前统一调用 `drop_unknown_refs` 校验属主，不存在则置 NULL 并把原 id 写进 `details.stale_refs`；否则外键会让终态事务整体回滚、turn 永远停在 running/pending。done 但生成器没留记录时兜底写一行（`status=ok`，`details.reason=missing_generator_record`）。所有写入点由 `tests/test_query_sql_write_guard.py` 做 AST 结构断言（防回退启发式，能力边界见 §9），新增未净化路径直接红。
- 索引：`turn_id` 唯一 + `(tenant_id, created_at)`。保留策略未定，**M3 不做清理作业**（只在模型/迁移注释与表 COMMENT 中说明，不加定时任务）。
- `dp_query_sql` 只存 SQL 文本，凭据仍只在 `secret_ref`；写库前后都不记录解析后的凭据或连接串。

### 8.13.2 导出逐页审计（`dp_export_sql`，迁移 `202612291600`）

- append-only：每次页执行（成功或失败）追加一行，重试再追加；`executed_sql` 是实际传给 adapter 的语句（含 `__smq_export_page` 包装器与 `LIMIT/OFFSET`），成功页记 `row_count`/`duration_ms`，失败页记 `error_code`/`error_message`（执行前失败时 `executed_sql=NULL`）。行上冗余 `re_guarded`/`policy_diff`，不依赖任务行是否仍存在。
- `plan_pages` 的 `COUNT(*)` 也是一次真实查询：写一行 `page_no=0`、`details.audit_kind=count`、`executed_sql=实际 COUNT 语句`、`row_count=计数结果`（失败也留痕）；其余行 `audit_kind=page`。
- 写入点：`app/export/activities.py::_record_page_audit`，由 `plan_pages`（count 成功/失败）与 `fetch_page`（成功、执行失败、页过大、权限/身份复核失败）调用。写前校验 `export_id`（FK RESTRICT）与 `turn_id`（FK SET NULL）是否存在，缺失写 NULL 并记 `details.stale_refs`。
- **审计边界（有意为之，不要改）**：`dp_export_sql` 只存 SQL 文本与占位参数（PG `$n` / Doris `?`），**不存绑定值**。参数化的价值正是“能证明查了什么结构、不复制数据”：行过滤绑定的租户/用户标识或业务值不会进入审计库。需要查具体值时走业务数据库自己的审计/日志，不要给 `dp_export_sql` 增加参数值列。
- `policy_diff` 只在详情接口 `GET /query/exports/{task_id}` 返回；创建/列表响应只给 `re_guarded`。`before_sql`/`after_sql` 各截断到 4 KiB，任一被截断时 `truncated=true`。
- 保留期未定：与 `dp_query_sql` 一致，**M3 不运行清理任务**；表注释与 ADR-0008 写明。

### 8.14 前端问答页与契约产物（M3 第四块）

- **OpenAPI 入库**：`make openapi`（`backend/scripts/dump_openapi.py`）从 `app.openapi()` 导出 `docs/openapi/admin.json` 与 `query.json`，序列化固定为排序键 + 2 空格缩进，可重复执行。`tests/test_openapi_artifacts.py` 断言仓库 JSON 与当前 app 逐字节一致 —— 改路由/字段/错误信封却忘记导出时红。前端类型 **不入库**：`npm run gen:api` 用 openapi-typescript 生成到 `frontend/src/api/generated/`（已 gitignore），`typecheck`/`lint`/`build`/`test` 前自动执行；直接运行 `vite`/`npx vite build` 时由 `vite.config.ts` 的 `ensureGeneratedContracts` 插件补齐（见 §3 快速开始）。
- **SSE 契约**：`docs/openapi/sse.json` 是事件名/顺序/终态/心跳/必填字段的唯一可读来源；`npm run gen:api` 同时生成 `SSE_EVENTS`、`SSE_EVENT_ORDER`、`SSE_TERMINAL_EVENTS`、`SSE_REQUIRED_FIELDS` 与 26 个权限码常量。
- **`/query` 页面**：`fetch` + `ReadableStream` 手写解析（不用 EventSource，因为要 POST + `Authorization`）。逐帧校验 `seq` 从 0 递增且 `turn_id` 与首帧一致；乱序/重复/缺字段就地显示协议错误并把该轮标红、立即关流。`ping` 只刷新活跃时间，超过 3 个心跳周期（45 s）提示“可能已断线”。`done|error|clarify` 后立即停止读取；`clarify` 将选项回填下一轮输入；`sql_checked` 展示改写 SQL 与 `applied_policies`；`rows_preview` 最多渲染 200 行，NULL 灰色占位、Decimal 保持字符串；`chart_spec` 用自绘 SVG（bar/line/pie），其余回退表格。取消/卸载调用 `AbortController.abort()`，不自动重放断连轮次。
- **RBAC**：路由守卫要求 `query:run`，历史按钮要求 `session:read:self`；权限码来自后端 `app/core/permissions.py` 的 26 个码（生成 + 单测断言，无硬编码新码）。页面挂载重新拉取 `/auth/me/permissions`，`perm_fingerprint` 变化时提示并刷新。
- **本地跑通（fake LLM）**：

```bash
cd smart-query
make compose-up && make migrate
# 终端 1：控制面；终端 2：数据面，用 mock 生成器，无需模型网关
make dev-admin
SMQ_TURN_GENERATOR=mock make dev-query
# 终端 3：
cd frontend && npm run dev    # 打开 http://127.0.0.1:5173/login，用 bootstrap 管理员登录后进入“问数”
```

登录后 `/query` 会自动建会话并可用 `POST /api/v1/query/sessions/{id}/turns` 的完整事件流；也可用 `scripts/demo_query.py --question '最近7天订单量'` 逐帧核对 SSE 输出。截图未入库，按上述步骤可复现同一页面。


### 8.15 管理面页面：数据源、语义层、发布与门禁（M3 第五块）

| 路由 | 页面 | 路由守卫 | 按钮级权限 |
| --- | --- | --- | --- |
| `/admin/datasources` | 数据源列表/新建/编辑/删除、只读探测 | `datasource:read` | `datasource:write`（增改删）、`datasource:test`（探测） |
| `/admin/semantic` | 语义模型列表/新建/编辑 | `semantic:read` | `semantic:write` |
| `/admin/semantic/:modelId` | 表列表、指标列表/新建/编辑、YAML/CSV 导入、validate、关系图 | `semantic:read` | 指标写 `metric:write`；导入 `semantic:write` |
| `/admin/releases` | 发布草稿列表、创建快照、发布并激活、回滚、当前激活查询 | `release:read` | `release:publish`、`release:rollback` |

- **权限来源**：全部权限码来自 `src/api/generated/permissions.ts`（由后端 26 个码生成），`src/constants/permissions.ts` 只做命名常量；导航由 `ADMIN_NAV` 按权限过滤，路由守卫与按钮使用同一 `has(code)`，不会先渲染再 403。
- **统一错误渲染**：`ApiErrorAlert` 展示 `code / message / trace_id / field_errors`；断网、超时、429、503 显示“重试”，`trace_id` 即使响应缺失也保留占位。`apiRequest` 默认 20 s 超时，网络/超时归一为 `SMQ-CLIENT-NETWORK`（status 0）。
- **数据源 secret 红线**：表单只收 `secret_ref`（env:/k8s-file:），列表与编辑页只显示“已配置”+ ref，编辑留空表示保持原引用；接口返回体本身无密码字段。探测结果完整展示 `ok / latency_ms / server_version / probe{select_ok,write_rejected,tx_readonly}`。
- **导入传输与错误分级**：multipart（单个 `file` 分片 + `dry_run`）与 JSON（`ImportRequest`：`format/content` 或 `tables/columns/metrics`）打到同一 URL。413 提示大小上限与 `max_bytes/size`，415 提示支持的 Content-Type，422 同时渲染 `details.field_errors` 与 `details.errors[]`（路径按 `tables.csv[n].field` 定位到“第 n+1 行 · 字段”）。
- **门禁全量展示**：`GateReport` 固定渲染 gate_1…gate_5 五类汇总，并按 rule 分组列出全部 `resource_type / identifier / rule / message` 与 warnings，不只显示第一条；`SMQ-REL-003`（422）与 `SMQ-REL-004`（409）分别处理。409 冲突展示 `conflict_on{target_type,target_key,attempted,current_release_id}` 与“重新加载后再试”；后端字段名为 `release_id`（前端将其显示为 attempted）。
- **发布快照展示**：版本号、`semantic_version/agent_version/prompt_version`、`snapshot_hash`（canonical hash，悬停看全文）。
- **已知契约缺口（未改后端）**：`ImportRequest` 是路由内手工解析，未出现在 `docs/openapi/admin.json`，因此前端 `ImportJsonBody` 是对该私有请求体的最小镜像；`conflict_on` 使用 `release_id` 而非文档口径的 `attempted`。生成类型缺失的 `SemanticModelRead.display_name` 等字段以实际生成契约为准（模型显示 `name`，表显示 `grain`）。


### 8.16 管理面（二）：历史问答、审计、配额与 Agent 版本（M3 第六块）

| 方法 | 路径 | 权限 | 说明 |
| --- | --- | --- | --- |
| `GET` | `/api/v1/admin/query-history` | `session:read:self` 或 `audit:read` | 历史问答列表；键集分页，`limit ≤ 100`（默认 20） |
| `GET` | `/api/v1/admin/query-history/{turn_id}` | 同上 | 轮次详情（SQL 对照、策略、权限快照、错误码/trace） |

- **两个独立检查**：`session:read:self` 只允许本人会话，`audit:read` 允许本租户全部。没有 `audit:read` 时服务端把 `user_id` 硬性限定为调用者，传 `user_id` 参数不会扩大范围；他人 turn 详情返回 **404**（不泄露存在性）。前端隐藏过滤条件只是 UX，不是安全边界。
- **键集分页**：`WHERE (created_at, id) < (:cursor_created_at, :cursor_id) ORDER BY created_at DESC, id DESC LIMIT n+1`；`next_cursor` 是 `(created_at, id)` 的 base64 不透明串，同一 `created_at` 下仍不跳行、不重复。非法游标返回 `422 SMQ-COMMON-422`。
- **租户强制来自 Principal**：不接受 `tenant` 入参。
- **只读红线**：两个接口（以及管理面前端）没有删除/修改入口；历史清理只能走整租户合规后台作业，不属于交互界面。
- **权限快照语义**：详情返回 `role_snapshot` + `perm_fp`，并显式带 `role_snapshot_scope = "at_turn"`；页面固定标注“当时的权限（turn-time RBAC，不是当前权限）”。
- **SQL 展示前置条件（写死）**：`dp_query_sql` 的 SQL 必须是参数化/受控改写的语句。行过滤由安全层绑定参数（PG `$n` / Doris `?`），但模型仍可能输出 `WHERE city = 'beijing'` 这类内联字符串。详情接口因此在出口处做**纵深过滤**：逐个字符串字面量替换为 `?`，无法 token 化的语句整条不返回（fail closed），并返回 `sql_redacted=true`。任何未来把“用户值拼进 SQL 文本”的改动都会在历史页暴露——这里就是数据泄露点，必须保持参数化。
- **命中指标/表**：新轮次把 `metrics`/`tables` 写入 `dp_query_sql.details`；历史遗留行没有时，表名从 draft SQL 的 IR 解析回退，指标为空。
- **页面**：`/admin/query-history`（列表 + 详情抽屉 + 导出；`status != ok` 的轮次禁用导出并说明原因，导出只传 `turn_id`）、`/admin/audit`（复用既有审计 API，只读）、`/admin/quota`（策略列表 + 生效值来源）、`/admin/agents`（Agent/提示词版本，`agent:publish` 才显示激活按钮，错误复用 `ApiErrorAlert`）。导出按钮另外需要 `query:export`。
- **无新迁移**：本块复用 `dp_query_turn` / `dp_query_sql`，数据库保持单 head。

## 9. 测试

```bash
make test          # uv run pytest -n 4 —— CI 与本地主跑法
make test-serial   # uv run pytest —— 仅排查用
```

- **CI 与本地的主跑法都是 `pytest -n 4`（`make test`）**。串行（`make test-serial`）
  只用于定位单个失败，**串行绿不能作为测试隔离性的证据**：顺序依赖、共享状态、
  未隔离的 fixture 只有在并行/打乱顺序时才会暴露。
- `pytest` + `pytest-asyncio` + `httpx.AsyncClient` + `asgi-lifespan`，真实走 ASGI 与 PostgreSQL/Redis；当前全量 `-n 4` 为 **453 passed, 9 skipped**（含导出 17 条、导出逐页审计/再守卫 7 条、管理面 query-history 6 条、SQL 留痕 13 条、写入点结构守卫 5 条、`/healthz.outbox` 4 条、OpenAPI 漂移 4 条、SSE 契约 13 条、迁移回放 6 条）。9 个 skip 为 6 条真实 MQ spike（未加 `--run-mq`）+ 3 条 LiteLLM live smoke；**未安装可选 `mq` extra 时**（`make ci` 的 `uv sync --locked` 就是这种情况）整个 `test_mq_spike` 模块只记 1 个 skip，表现为 **453 passed, 4 skipped**，`passed` 数不变。
- `pytest -n 4`（pytest-xdist）：每个 worker 使用独立测试库 `smq_test_gwN` 与 Redis 逻辑 DB（xdist 下固定为 1..N），互不 DROP/flush 干扰。
- 会话开始时 DROP/CREATE 独立测试库 `smq_test`，执行 `alembic upgrade head`，并 flush Redis DB 15 —— 可重复运行。`tests/test_migration_0004.py` 另建临时库，在 0003 上灌入旧权限/角色/用户数据后升级到 head，断言旧授权直接映射为新码、无重复 link、孤立码被删。
- **并行 worktree 必须换独立测试库**：默认测试库 `smq_test`（以及 xdist 的 `smq_test_gwN`）是**整机共享**的；两个 worktree 同时跑 pytest 时，会话开始的 `DROP DATABASE ... WITH (FORCE)` 会互相打断（表现为迁移版本错乱、表突然消失）。并行工作区请各自指定独立库名，例如
  `SMQ_TEST_DATABASE_URL=postgresql+asyncpg://smq:smq@localhost:5433/smq_test_m3 make test`。
  同理 Redis 逻辑 DB 在 xdist 下固定占用 1..N，多个 worktree 同时跑会互相 `flushdb`，需要各自的 Redis 实例或端口。
- 验证环境：Podman（`postgres:16-alpine`、`redis:7`），与 compose 文件、`.env.example` 的端口/账号一致。
- 覆盖（共 299 条）：
  - 登录成功（字段集合/1800 秒/用户与租户）、密码错误、未知租户、显式/默认 tenant_code；
  - 缺 token / 坏 token / 无权限 403、授权 200（并断言权限目录恰为 26 个新码、无 `cp:/dp:` 残留）；
  - `/me` 与扁平 `/me/permissions`（permissions/roles/perm_fingerprint）；请求头无法切换租户；
  - 422 `details.field_errors` 结构、404 错误信封与 `trace_id`、`X-Request-ID` 回显；
  - RBAC 变更后旧 access token `401 SMQ-AUTH-006`（`reason=perm_changed`）、禁用用户；
  - refresh 成功返回新对、旧 refresh 重放 `SMQ-AUTH-007`、access/refresh 不可互换（`SMQ-AUTH-008`）、非法 refresh、RBAC 变更后刷新获得新权限、批量吊销、禁用用户刷新；
  - 两个服务路由前缀隔离、query-svc 的 RBAC 校验、健康检查；
  - 0004 带旧数据迁移：旧用户升级后直接拥有 `role:read` / `query:run` / `session:read:self`、无重复 link、孤立码及 link 被删；
  - 0005 带旧数据迁移：升级后 `username = email` 且非空/租户内唯一，降级删除列；
  - 0006 带旧数据迁移：`type/config` 回填为结构化列（code/dialect/host/port/database/schema/username）、`secret_ref` NOT NULL 与 `verification_status=unverified`，降级恢复 `type/config`；
  - 数据源 CRUD/权限：未登录 401、缺 `datasource:read|write|test` 403、生命周期、过滤分页、重复 code 409、字段校验 422；
  - 真实 PostgreSQL 探活：`select_ok/write_rejected/tx_readonly` 全真、探针后无残留对象、行数上限与 `truncated`、错误密码/端口不可达映射、响应与 `caplog` 无密码；
  - secret 解析（env JSON / `user:password` / k8s 文件与目录 / 缺失/不可读）与错误信息不泄露引用；
  - Doris 适配器边界：只读会话/事务 SQL、写入探针、回滚、错误号映射、截断（mock，无真实 Doris）；
  - 0007 带旧数据迁移：表/列/指标重命名与 dialect/semantic_type 回填、legacy metric `status` 归一化（active→approved、archived→deprecated）、旧 config/physical_*/format 迁移后删列、`cp_metric_dimension` 建表、同义词新唯一键，降级恢复 0002 列结构（不恢复已清理值）；YAML/CSV 样例在清理前后导入回放结果一致；
  - 语义 CRUD/RBAC：401/403、模型/表/列/指标/同义词生命周期、唯一冲突 409、publish/approve 权限门禁；
  - 导入：YAML/CSV JSON 与 multipart 结果一致、BOM、单文件与三件套、扩展名/Content-Type 拒绝、分片 Content-Type 与扩展名冲突 415、JSON 与 multipart 均 5 MiB 413（JSON 读前按 Content-Length 拒绝）、dry_run 差异、真实应用、二次导入幂等、坏 YAML/缺列头/逗号列表整单拒绝且零写入；
  - validate：表达式引用缺失/不可见表、PII 缺 mask、指标缺 owner/calibre、dialect 不一致；graph：metric_dimension + 表达式引用聚合到表/列。
  - 发布：五类 gate 同一次调用全部返回（`details.errors[].rule` 含 gate_1–gate_5、每项含 resource_type/identifier/message，且不泄露凭据）、成功与失败响应均带 5 项 `gates[]` pass/fail 摘要、全通过发布、未验证 Doris 仅 warning、快照形状与 canonical SHA-256 复算一致、published 后 PATCH/DELETE 409、并发 draft 版本不冲突、同一 target 并发 publish/rollback 20/10 轮无 500 且失败侧为 409 `SMQ-REL-004`（断言 `details.conflict_on` 的 target/release 指针对得上、`suggested_action` 非空）；
  - 激活：发布切换旧 activation（`is_current=false` + `superseded_by`）、active 查询、按 target 回滚到更早 published、无更早历史时 skipped、回滚不新增 release 版本、部分唯一索引冲突；配额：tenant/role/user 优先级与来源、跨 role 最严格合并、更新/删除回退、重复 409；审计：用户/状态/时间窗过滤、稳定分页、只读不新增行；Agent/提示词：同名连续版本、发布归档旧 active、并发发布同名两 draft 只留一个 active、published 不可改删、release 引用 active 版本；
  - 0008 带旧数据迁移：release content/checksum/created_by 重命名并保留快照、quota 旧列映射到 subject/caps（tenant/user 存 `scope_id` uuid）、agent 补 version、audit 补 status、activation 部分唯一索引；同 agent 多版本降级 0007 保留最新版本且再次升级后版本号不重置；存在 role 配额时降级报错拒绝（不静默删行），清理后降级成功并再次升级，`alembic check` 通过。
  - SQL 安全层（114 条，PG/Doris 双方言参数化）：43 类恶意 SQL（DDL/DML/多语句/注释分隔/写 CTE/跨 schema/隐藏/未知表/未知列/FROM/JOIN/子查询/EXISTS/标量子查询/UNION/注释藏表名/UDF/文件与系统函数/非法 EXTRACT 片段/FOR UPDATE）逐条断言错误码与 `rule/location/snippet`；LIMIT 缺省/上限/非法；行过滤绑定参数与 OR 优先级；PII 脱敏（含函数包裹、CTE、UNION）；`SELECT *` 展开与重名别名；PG/Doris IR 等价；回写 round-trip；快照可见性边界；唯一执行入口（校验先于 `run_select`、拒绝时零执行、LIMIT/参数透传）与源码扫描断言无第二条执行路径。
  - 会话与 SSE（12 条）：正常脚本完整事件序 / `seq` 0..n / 全帧带 `turn_id` / 恰好一个终态且最后；`clarify` 终态非错误、下一轮带 `clarification` 继续并落库；`error` 字段与终态后无后续帧；心跳 `ping` 插入数据帧之间且不改变 `seq`（通过 settings 缩短间隔）；真实增量 ASGI 流中断连 → 生成器 `finally` 执行、无 `done`、轮次 `cancelled`；终态后继续产出 → 日志 + `SseProtocolError`（传输层直测）；超时脚本返回 `SMQ-DP-008`；权限（无 `query:run` 403、他人会话 404、`session:read:all` 可读、无读权限 403、缺失会话 404）；配额超限 429 `SMQ-DP-007` 且不创建轮次；轮次状态与 `turn_count` 持久化。
  - `202612291100` 迁移：`0009` 上无 `clarification`/索引，升级后存在；降级删除后再次升级，`alembic check` 通过。
  - AgentScope 编排（53 条，含 3 条默认跳过的 live smoke）：30 条中文 golden question 以假模型替换 SQL 文本，真实走快照/工具/提示词/IR 校验/`execute_guarded_sql`，按 AST 断言表、聚合、时间过滤与维度，并断言事件序；6 条未登记指标/字段走 `clarify` 且零模型调用；自纠 1→2 次成功、3 次非法 SQL `SMQ-DP-003` 且零执行、执行错误重试后成功/耗尽 `SMQ-DP-005`、调用预算 `SMQ-DP-004`、慢模型超时 `SMQ-DP-004`；提示词缺失零调用、模板来自快照而非内联；工具过滤隐藏表/列/指标、模型请求隐藏列在执行层 `SMQ-DP-006`；`usage` 按角色写入 `dp_query_turn`；源码扫描无厂商 SDK 导入/具体模型 id。`@pytest.mark.llm` 3 条真实网关 smoke 默认跳过（`SMQ_RUN_LLM_TESTS=1` + `SMQ_LITELLM_API_BASE/API_KEY`）。
  - `202612291200` 迁移：空库/`202612291100` 上 `usage` 列升级、降级删除、再次升级，`alembic check` 通过。
  - `202612291300` 迁移：空库升级建 `cp_outbox`（JSONB/状态/唯一 event_id/索引）、降级删除、再次升级，`alembic check` 通过。
  - `202612291400` 迁移：空库升级建 `dp_export_task`（状态/格式 CHECK、外键、租户+创建时间索引）、`downgrade base` 后再次升级，`alembic check` 通过。
  - CSV 导出（17 条）：3 页导出 BOM/表头/5 行、同页重试不重复计数、整单重跑复用最终对象；每页 `LIMIT/OFFSET` 由安全层产生；起始无 `query:export` 直接失败且零分片；第 3 页前撤销权限 → 1–2 页分片保留、第 3 页不写、`failed` 且错误信息无凭据；`monkeypatch` 在第 3 页翻转权限判定（断言每页各一次 RBAC 查询）；20 s 上限是模块常量且 `Settings` 无对应字段、超时转工作流而非抛错；presign TTL/重复签名；同步完成 202 + 进度接口每次重签且他人任务 404/无权限 403、Temporal 不可用 503 `SMQ-SYS-001`；新契约：只传 `turn_id` 成功、携带 `sql_text`/`sql_ir_hash` → 422 `field_errors`、他人 turn 404、`blocked` turn 422 且零执行、执行 SQL 来自 turn 记录（任务行 `guarded_sql`/`source_sql` 与 turn 行一致）、导出前撤销权限 → 失败且零执行。
  - SQL 留痕（13 条）：成功 turn 落 `status=ok` 且 `rewritten_sql` 等于 `sql_checked`、`row_count`/`duration_ms`/release/perm_fp/role 快照齐全；执行器执行瞬间库内已是 `running` 行（证明先落库再执行）；恶意 SQL → `blocked` + `details.rule` 且适配器零调用；执行失败 → `failed` + `SMQ-DP-005`；clarify → `clarify` 且 SQL 列为空、`details` 含意图/澄清问题/字段；`DROP TABLE` 原文入库但零执行；blocked/ok/failed 终态在数据源与 release 已被删除时不再触发外键回滚，引用置 NULL 并在 `details.stale_refs` 留证；ok/failed 路径 `finish` 合并而非重建 details，`prepare` 阶段记下的 stale 注解会保留；`upsert_sql_record` 更新时同样合并 details（旧键不丢、同键新值覆盖，见 §16.1）；done 但无生成器记录时兜底写 `status=ok` + `missing_generator_record`。
  - SQL 写入点结构守卫（5 条）：AST 扫描 `app/`，所有 `upsert_sql_record` 调用点必须先调用 `drop_unknown_refs`（含 import 别名解析），且 `dp_query_sql` 只能由该 helper 构造/更新；另扫描 `text()` 里出现 `dp_query_sql` 的 INSERT/UPDATE/DELETE 原生写入并直接判红。**能力边界（防回退启发式，不是结构保证）**：它只证明“同一函数内更早行号存在净化调用”，无法识别 `if False` 死分支、对另一个 record 净化、`getattr`/局部函数别名间接调用、非 `text()` 包裹的原生 SQL（如 `conn.execute("INSERT ...")`）、`QuerySql.__table__`/`bulk_insert_mappings` 等写法；当前生产代码没有这些用法，新增终态写入路径仍需人工评审。
  - `202612291500` 迁移：空库 `upgrade head` 单一 head、`dp_query_sql` 新列/唯一 `turn_id`、`dp_export_task` 改为 `guarded_sql|source_sql`、降级回 `202612291400` 恢复旧列名后再次升级，`alembic check` 通过。
  - `202612291600` 迁移：`dp_export_sql` 列/外键/COMMENT 与 `dp_export_task.re_guarded|policy_diff`；降级回 `202612291500` 删表删列、再升级，`alembic check` 通过，单 head。
  - `/healthz.outbox`（4 条）：3 条 2 分钟前 + 2 条新 pending → `pending_total/+5`、`pending_stuck_over_2m/+3`；超过 100 条旧 pending → `degraded=true` 但 HTTP 200 且其它字段正常；admin/query 两个服务都有该片段；查询失败只把 outbox 片段变成 `{error}`，不影响 `checks.database`。
  - M3 outbox/审计：发布在同一事务写 activation + `cp_outbox` + `dp_audit_query_log`；agent publish 写入 `event_type=cp.agent.activated` 的 `cp_outbox` 行，relay（假 sender，无 broker）能取到同一 event id/type/payload 并置 `sent`；语义 CRUD 写 `cp.semantic.changed`；relay 仅在 sender 成功后标 `sent`、失败保持 pending/attempts 增长、达上限标 failed、已 sent 不重发；Tier B 3 次重试后丢弃并计数；审计与 outbox 随业务事务回滚；backlog 解析 mqadmin offset 差值；`/healthz` 设置与 engine 池不一致时 `mismatch=true` 且仍 200。
  - M3 看门狗/canary：连续 receive 错误与 canary 静默分别打 `receive_error`/`silent` 标签并各自重建；canary 超时触发静默重建且重建后不连环重建；canary 到达或发送端失联均不误判；消费者在 dedupe 与业务 handler 之前丢弃 canary（不占去重键、不 ack 失败重投）；心跳按 topic 各发一条、单 topic 发送失败不影响其余 topic。
  - 结果格式化与图表（13 条）：250 行结果截断为 200 行且 `row_count=250`/`truncated=true`、执行器截断标记、Decimal 保留标度字符串（`"123.4500"`/`"100"`）、naive 时间补 UTC、带偏移时间保留偏移、NULL 保持 `null`；单维度+单度量 `bar`、时间维度 `line`、双维度 `table`、占比且 ≤8 类 `pie`、>8 类不用 `pie`；LLM 建议在 `table` 规则下被采纳、非法建议回退 `table` 且 `reason` 含拒绝原因、非 `table` 规则忽略建议。
  - 容量与闸门（3 条）：池设为 1 并占满后请求 `503 SMQ-SYS-001`（`retryable`）；同一 model 两个并发导入一个成功、一个 `409 SMQ-SEM-002`（带 `model_id`）；占满唯一全局槽后另一 model 导入 `429 SMQ-SYS-002`。`/healthz.database_pool` 断言大小/借出/等待/利用率字段与 `capacity = size + max_overflow`。
  - 契约产物（4 条）：`docs/openapi/{admin,query}.json` 与当前 app 逐字节一致、导出可重复；`docs/openapi/sse.json` 的事件顺序/终态/心跳/envelope 与 `app/core/contracts.py` 一致，各事件必填字段覆盖 payload 构造器的必需键，且 schema 注册表与常量同名同序。
  - 前端（`npm test`，45 条）：权限码生成物与后端 26 个码完全一致且 UI 不引用未知码；SSE 生成常量与 `sse.json` 一致、事件名不在源码内联；SSE 解析跨分片/CRLF/尾帧；bar/line/pie 的 0 行、单点、极值（1 vs 1e6，含负数）、40+ 字符标签截断边界；管理面四个新页面的路由守卫/按钮权限/降级渲染 smoke。
- 依赖 compose 中的 PostgreSQL（5433）与 Redis（6380）；默认使用测试库 `smq_test` 与 Redis DB 15，可用 `SMQ_TEST_DATABASE_URL` / `SMQ_TEST_REDIS_URL` 覆盖（会话开始会 DROP/CREATE 测试库，切勿指向真实库）。

## 10. 事件总线（RocketMQ 5.x，M3 第一块）

采用 **RocketMQ 5.3.2 + 官方 gRPC Python 客户端**（`rocketmq-python-client` 5.1.2，按 commit 安装，不在 PyPI），实测与选型见 [`docs/mq-spike.md`](docs/mq-spike.md) 与 [ADR-0005](docs/adr/ADR-0005-rocketmq-client.md)。M3 已接入 **Tier A outbox + relay、Tier B 直发、pull 消费者看门狗**；业务事件处理器（`query.completed` 等）在后续块接。

```bash
make mq-up        # PostgreSQL + Redis + namesrv/broker/proxy（gRPC localhost:8081）
cd backend && uv sync --extra mq
python -m app.outbox.relay            # Tier A relay（独立进程；--once 只跑一批）
make mq-test      # pytest tests/test_mq_spike.py --run-mq（默认无 MQ 时 skip）
make mq-down
```

- 主题由 compose 的一次性 `mqinit` 在 proxy 启动前创建；proxy 对未建主题会缓存 40402。
- **Tier A 同事务 outbox**：`cp.release.activated` / `cp.semantic.changed` 在状态变更的同一事务写入 `cp_outbox`（`event_id` 唯一），提交成功即不会丢事件；`app.outbox.relay` 轮询 pending → 发送 → 仅 broker ack 后标 `sent`，失败 `attempts+1` + 指数退避，达上限标 `failed` 并计数告警（不静默删除）。relay 用 `FOR UPDATE SKIP LOCKED`，可多副本；已 `sent` 的行不会重发。数据面另有 30 s `release_version` 轮询作为兜底（后续块接）。
- **Tier B 直发**：`query.completed` / `query.slow` 走 `DirectEventPublisher`，进程内 3 次指数退避后丢弃，WARN + `mq_send_dropped_total{event_type}`。
- **消费用 pull（`SimpleConsumer`）+ 看门狗**：proxy 重启后 push/pull 实例都不能自愈，但 pull 重建便宜且可从 offset 续消费（实测约 2 s 恢复），broker 重启对 pull 透明。停滞按原因分开：`stall_receive_error`（连续 3 次 receive 失败，查网络/代理）与 `stall_silent`（超 3 分钟未收到 canary，或空闲 ≥300 s 且 backlog ≥1，查订阅/路由），指标 `mq_consumer_stalled_total{reason}` / `mq_consumer_rebuild_total{reason}` 与 ERROR 日志分开；连续 3 次重建失败退出容器。**canary 心跳**（`app/mq/canary.py`）每 60 s 往消费 topic 发一条 `event_type=canary`，消费者在 dedupe/业务处理前直接 ack 丢弃（不占去重键、不写审计），是无需 broker admin 的静默停滞主探针。`/healthz.mq_consumer` 暴露 `status=ok|stalled|fatal`、`stall_reason`、canary 快照（disabled 表示未配置消费者），`/healthz.mq_metrics` 暴露 `mq_send_dropped_total`/`mq_outbox_*`/重建计数。设置 `SMQ_MQ_CONSUMER_TOPIC` 启用；`SMQ_MQ_BACKLOG_COMMAND` 为可选补充探针（mqadmin offset 差值，gRPC `QueryOffset`/`GetOffset` 在 5.3.2 proxy 上未实现，见 `docs/mq-spike.md` §5.3）。
- **重试与 DLQ**：消费组显式 `retryMaxTimes=3`（最多 4 次投递，约 20 s/跳），超限进 `%DLQ%<group>` 并告警；DLQ 保留约 7 天（`fileReservedTime=168`），到期前日巡检输出条数/event_type 汇总；重放仅限人工、先 dry-run，统一走 `mqadmin` 只读盘点 + 人工重投（二次确认，绝不自动），M3 不自造 CLI。

### 10.1 审计与事件红线（M3）

- **审计绝不走 MQ**：`dp_audit_query_log`（006 越权、导出、发布/激活等）必须在业务事务内**同步**写库，使用 `app.services.audit.record_audit()` 只 `session.add`，由调用方与业务变更一起提交。禁止把审计包装成 MQ 事件或后台任务：MQ 是 at-least-once，可能丢/延迟/重放，审计要求“业务成功则记录必然存在”。
- 发布/激活在同一事务内写 activation、`cp_outbox` 与审计行；任一步失败则三者一起回滚（`tests/test_outbox.py` 覆盖）。
- 006 拒绝路径没有业务事务可依附，仍用独立会话同步写库并 `commit`；写失败只记日志，不改变查询终态（这是唯一的“审计失败不影响业务”例外）。

## 11. 依赖版本

- 后端直接依赖已在 `pyproject.toml` 中**精确固定**（`==`）到本轮验证通过的版本（fastapi 0.169.1、sqlalchemy 2.0.59、alembic 1.20.1、pydantic 2.14.4、redis 6.4.0、pyjwt 2.15.1、aiomysql 0.3.2、PyYAML 6.0.5、python-multipart 0.0.20、pglast 8.9、sqlglot 30.41.0、agentscope 2.0.13、litellm 1.115.1、temporalio 1.38.0、boto3 1.45.9 等）；压测依赖 `locust==2.43.1` 仅在 `dev` 组，不进入运行时镜像。
- `backend/uv.lock` **不入库**：仓库所在网络的 git 代理限制单次上传约 100KB，`uv.lock`（约 364KB）推送被拒（`OversizedFiles`）。本地/CI 需要时用 `uv lock` 自行生成。
- **CI 已落地**：`make ci` 是唯一实现，`.github/workflows/ci.yml` 的四个 job（ruff+mypy / 前端 lint+typecheck+test+build / `pytest -n 4` / 契约漂移）各自只调用对应的 `make ci-*` 子目标，不再重写命令。CI 先执行 `uv lock` 生成锁文件，再 `uv sync --locked` 安装，最后 `uv lock --check` 校验；锁文件仍不入库（同上一条代理限制）。**CI 已运行并通过**（当前 head `b9e1cd0`：push run 52707957956、PR run 52707964219，四个 job 全绿；历史首次 run 52663947650 只作过程记录），本地 `make ci` 亦通过，记录见 [`docs/ci-first-run.md`](docs/ci-first-run.md)。
- 前端 `frontend/package-lock.json` 已入库，`npm ci` 可复现安装。
- **npm 两套源（必须知道）**：lock 里的 `resolved` 指向内网镜像
  `https://mirrors.tools.huawei.com/npm/`（334 条）。GitHub 托管 runner 解析不到该域名，
  所以 CI 在 runner 工作区把 URL 临时重写为 `https://registry.npmjs.org/`，并用
  `scripts/ci-lock-integrity.mjs` 逐包比对重写前后的 integrity（不一致即失败并列出差异包），
  安装后从 git 还原 lock 并断言干净。因此：
  - **CI 验证的是“公网源安装”；内网源安装在 CI 没有覆盖。**
  - 首次在内网构建机/部署环境安装前，必须人工执行一次
    `cd frontend && npm ci --no-audit --no-fund`（使用 lock 里的内网镜像）。
  - 失败时按顺序回退：① `npm cache clean --force` 后重试 `npm ci`；② 确认镜像域名可达、
    lock 未被改动（`git status --porcelain frontend/package-lock.json` 应为空）；
    ③ 仍失败则**不要**改 lock 绕过，记录 npm debug log
    （`~/.npm/_logs/*-debug-0.log`）并联系运维处理镜像，或临时用可访问的公网源
    `npm install --no-audit --no-fund` 完成构建并在变更记录中写明（产物不可作为发布基准）。
  - 中期收口见 `docs/adr/ADR-0009-...`“中期收口”一节：镜像白名单或 vendor，二者都不做则
    两套源会一直存在。

## 12. lint / 类型检查

```bash
make lint        # ruff check + ruff format --check + eslint + prettier（前端先生成契约常量）
make typecheck   # mypy(strict, app/tests/alembic env) + vue-tsc --noEmit
make openapi     # 重新导出 docs/openapi/{admin,query}.json（契约漂移测试会校验）
make gen-api     # docs/openapi/*.json + permissions.py → 前端类型/常量（generated/ 不入库）
cd frontend && npm test   # Vitest：图表边界态、权限码、SSE 生成物与解析
```

## 13. 契约确认点 / 已知限制

**ADR 规则**：凡偏离外部契约、修改数据模型（新增/修改 Alembic 迁移）或引入新组件/依赖/基础设施，必须先在 `docs/adr/` 新增 ADR（背景/决策/后果/何时重评），再实现；编号从 ADR-0001 连续递增，索引见 [`docs/adr/README.md`](docs/adr/README.md)。已记录四项 M2 决策：确定性 intent/plan/format、工具确定性调用与次数硬限、越权 SQL 使用 `SMQ-DP-006`、语义导入并发闸门。

- **已按确认实现**：错误信封、`TokenResponse` / `PermissionsResponse` 字段、扁平权限接口（无菜单接口）、`resource:action` 权限码、登录时解析租户且无 header 切换、30min/8h TTL、refresh 轮换与吊销。
- `username` 已由 `0005` 落为独立列（当前值等于 email）；登录、token、`/me` 均按 `username` 查询与展示。
- 权限码映射：`dp:query:execute → query:run`、`dp:query:read → session:read:self`、`cp:permission:read → role:read`；旧 role-link 会合并并去重，升级后无需人工重授。仅 5 个孤立旧码（`cp:tenant:read/write`、`cp:eval:read/write`、`dp:feedback:write`）被删除。
- 迁移 `0004` 降级无法恢复被删除旧码的 role-link（见 §5）。
- 迁移 `0008` 降级会丢弃同一 agent 名下除最新版以外的历史版本（legacy 无 `version` 列），但最新版本的版本号会暂存进 legacy `config` 并在再次升级时恢复，不会重置为 1；存在 role 配额行时降级直接报错（见 §5、§8.5）。
- refresh 轮换未实现“重放检测后吊销整个 token family”；当前仅单 jti 吊销 + 用户级批量吊销，如需更强防护在 M1 扩展。
- Redis 用于权限指纹缓存、refresh 吊销表，以及语义导入的每 model 锁与全局并发信号量（`app/services/import_gate.py`）；其余分布式锁/限流暂未接入。
- 前端仅空壳：登录页 + 概览页 + 404；静默刷新逻辑已在 store 中实现，统一请求拦截器随 M1 业务页面落地。
- 语义导入同时接受 JSON 传输（`content` / `tables` / `columns` / `metrics`）与 multipart 文件；两者结果一致，仍受 5 MiB 上限与整单拒绝语义约束。
- **已知限制（multipart 大小）**：multipart 走 `request.form()`，Starlette 会先解析整个 multipart 再交给端点，因此 5 MiB 上限只能在解析后按 `UploadFile.size`/流式累计字节拒绝；解析前无法预判。生产环境必须同时配置反向代理/网关的请求体上限（传输层）作为 DoS 面防线。JSON 路径已做到读前截断（先看 Content-Length，再流式累计中断）。
- 语义层与发布已提供管理面 CRUD/校验/血缘图/快照/激活/回滚；发布门禁复用 `validate_model()`。数据面已按 `release_id` 读取发布快照。
- SQL 安全层与唯一执行入口 `execute_guarded_sql` 已接入问数链路；后续导出/评测/即席数据源 SQL 路由也必须经该入口，不得直接调用适配器 `run_select`。
- 配额本块提供策略 CRUD、生效值解析与数据面**预检**（超限 `429 SMQ-DP-007`），不做实际计量/扣减（`dp_quota_usage` 接入在 M3）。
- 会话/SSE 传输层未改；生成器默认 `agentscope`，`mock` 仅用于测试/联调。编排预算（3 次调用/25s）与 SSE 外层 `SMQ_SSE_TURN_TIMEOUT_SECONDS`（300s）是两层保护。新增终态错误码 `SMQ-DP-008`（轮次超时）与 `SMQ-DP-004/005/006` 均为**追加**，未改名既有 `SMQ-DP-*`。
- 断连时的轮次取消持久化使用 shielded task 完成，因此客户端断开后不再接收任何帧；响应已完成时服务端仍可能记录协议违规日志（终态后的帧无法再送达客户端）。
- `rows_preview.row_count` 是执行器返回的行数而非数据库真实总数（不额外发 COUNT）；前端如展示“总计”需明示该口径。`chart_spec.series[].data` 与预览行一一对应，超 200 行时只覆盖预览范围。
- 图表建议只在规则结果为 `table` 时向 `format` 角色发起；建议复验失败会回退 `table` 并在 `reason` 中留下拒绝原因，不单独发送 `warning` 事件。
- `/healthz.capabilities` 反映**配置**（generator、哪些角色可能走模型、图表建议开关、工具上限），不解析当前快照是否真的有 `format` 提示词；没有 `format` 提示词时不会发起图表建议调用。
- `/healthz.database_pool.waiting` 读取 SQLAlchemy 内部 asyncio 队列（`AsyncAdaptedQueuePool._pool._queue._getters`）；SQLAlchemy 2.0 未公开该计数，升级版本时需回归此字段，缺失时降级为 0。
- 导入锁与信号量槽的租约默认 300 s，必须大于最慢导入；超过租约仍在运行的导入可能被第二个导入并发进入（同一 model 的唯一约束仍兜底），调大 `SMQ_IMPORT_LOCK_TTL_SECONDS` 前先评估单次导入上限。
- `SMQ_TURN_MAX_TOOL_CALLS` 默认 20；当前模型不会自选工具（`LiteLlmChatModel` 不把 tools 传给网关），该上限是未来放开工具调用时的硬保险，不改变现有链路。
- `SMQ-DP-006` 的 WARN 与审计 detail 会保存原始 SQL 和被拒标识，需按日志/审计保留与访问策略保护；审计写失败不影响终态。
- Demo 脚本与 Locust 均为联调/压测工具，不参与运行时启动；压测数字只用于相对瓶颈，见 `docs/perf-m2.md`。
- 审计本块只提供只读查询；管理面不写审计，查询审计写入随数据面 SQL 执行落地。
- Doris 仅 mock 验证，目标版本 4.1.5；M3 部署前必须在 docker.io/apache/doris:all-in-one-4.1.5 容器上完成 §7.3 的五项 smoke，通过前 `verification_status` 保持 `unverified`。
- 用户禁用 / 角色变更目前没有管理接口（M1），失效依赖调用 `invalidate_permissions()`；access token 30 分钟内仍可能命中缓存，显式失效后立即生效。
- LiteLLM / AgentScope 已接入且业务代码禁止任何厂商 SDK；RocketMQ 5.x gRPC 客户端已完成 spike 与最小封装（`app/mq/`）但**未接入**主链路；Temporal 1.38.0 已接入导出工作流（本地实测通过），MinIO 镜像拉取受限见 §8.13。`app/` 中不出现具体模型 id，角色别名到模型组的映射只在 `deploy/litellm-config.yaml`。
- **迁移编号冲突（M1 变基后已解决）**：M1 分支的 `0009_agent_active_unique` 保留 `0009`；原分支的 `0009_query_turn_clarification` 已重编号为 `202612291100_query_turn_clarification`（文件前缀与 revision 同为日期串），`down_revision` 指向 M1 的 `0009`；`202612291200_query_turn_usage` 的 `down_revision` 指向 `202612291100`。合并后迁移链为 `0008 → 0009 → 202612291100 → 202612291200`，`alembic heads` 只有一个 head（`202612291200`）。两个 M2 迁移的顺序按语义先后排列：先补 `clarification` 列与查询索引，再补按角色汇总的 `usage`。

## 14. 里程碑

- **M0**：骨架、双服务、七版迁移、JWT + RBAC + 权限指纹、refresh 轮换吊销、测试、compose、前端空壳。
- **M1**：数据源注册 CRUD + PG/Doris 适配器 + 只读探活（第一块）；语义层 / 指标 CRUD + YAML/CSV 导入 + validate + graph（第二块）；发布快照/门禁/激活/回滚、配额策略与生效值、审计查询、Agent/提示词版本（第三块，本次）；角色/用户管理留待后续。
- **M2**：SQL 安全层（统一 IR、PG/Doris 解析回写、校验与行过滤/脱敏）、数据面会话/SSE 骨架（事件序、终态、心跳、断连取消、配额预检）、AgentScope + LiteLLM 问数编排（固定五工具、自纠、预算、按角色 usage），以及结果格式化（200 行预览、Decimal/时间/NULL 精度）、规则优先图表与可选 LLM 建议、Demo 脚本和 Locust 压测基线（`docs/perf-m2.md`）；Temporal / RocketMQ 编排与正式配额计量在后续块。
- **M3**：SQL 执行、配额计量与审计闭环，全部七块已交付：
  - **第一块（事件总线）**：`/healthz` 池指标以 engine 为准（不一致标 `mismatch`）、`cp_outbox` 同事务 Tier A 事件与独立 relay、Tier B 直发、pull 消费者看门狗与 `/healthz.mq_consumer`、canary 心跳、审计同事务红线。
  - **第二块（SQL 执行与导出骨架）**：唯一执行入口 `execute_guarded_sql`（SELECT 白名单/强制 LIMIT/只读事务/语句超时）、`/healthz.outbox` 积压指标与 `degraded`、Temporal `ExportQueryWorkflow`（两处权限复核、分页幂等、CSV+BOM、S3 预签名）、`dp_export_task` 与 20 s 同步硬上限。
  - **第三块（业务事件与配额）**：`query.completed/failed/slow` 业务事件、按角色 usage 汇总与配额计量预检落地。
  - **第四块（前端问答页与契约）**：问答页、SSE 状态机、契约产物（OpenAPI + SSE）与生成类型。
  - **第五块（管理面一）**：数据源、语义层、发布与门禁页面。
  - **第六块（管理面二）**：只读历史问答、审计、配额与 Agent 版本页面。
  - **第七块（交付骨架）**：一镜像四角色的多阶段镜像、Nginx（SSE/5 MiB/路由）、全栈 compose 与 K8s 清单（liveness/readiness、资源、`envFrom`、占位 Secret）、最小 CI（`make ci` + 四 job）、验收清单 [`docs/m3-acceptance.md`](docs/m3-acceptance.md) 与上线前检查单 [`docs/pre-launch-checklist.md`](docs/pre-launch-checklist.md)。仍有两个 release blocker（真实 MinIO 镜像拉取受限、Doris 4.1.5 容器 smoke 待执行），状态以验收清单为准。

## 15. M3 验收与发布阻塞项

M3 验收共五项（`dp_query_sql` 四态与导出 `turn_id`、真实 RocketMQ、真实 MinIO 预签名、
Doris 五项 smoke、Temporal/MinIO/Nginx 真实拓扑），逐项验证方式、证据文件与“已知缺口”见
[`docs/m3-acceptance.md`](docs/m3-acceptance.md)。其中两项仍是 release blocker：
**MinIO 对象存储**与 **Doris 4.1.5 容器 smoke**。状态以现场记录为准，不接受“应该可以”：

| 验收项 | 当前状态 | 证据 / 下一步 |
| --- | --- | --- |
| **`dp_query_sql` 四态 + 导出 `turn_id`** | **已验证（2026-12-29）** | 真实 PG16/Redis、隔离库、只测不改；`35 passed`（三个证据文件），全量 `453 passed / 9 skipped`。见 [`docs/m3-acceptance.md`](docs/m3-acceptance.md) 第 1 项。 |
| **真实 RocketMQ 主链路** | **已验证（2026-12-29，可放行）** | 生产 activation→`cp_outbox` 同事务、relay→真实 broker、消费→Redis 去重与 `release_sync`、同 `event_id` 幂等、broker 停机 30–60s 时 30s 轮询兜底（实测 17.4s）、canary 恢复（51.8s）、`outbox.pending_stuck_over_2m` 2 分钟后 0→3、Tier B 断链不阻塞 SSE。逐条命令、输出与耗时见 [`docs/verification-m3-brokers.md`](docs/verification-m3-brokers.md)；`/healthz` 完整快照见 [`docs/verification-m3-brokers/healthz-query-svc.json`](docs/verification-m3-brokers/healthz-query-svc.json)。现场发现并修复了 Python 3.12 下后台线程竞争首次 import 的 `_DeadlockError`（统一启动预热 `app/core/preload.py` + [ADR-0007](docs/adr/ADR-0007-background-thread-import-preload.md) + 回归测试）。未单独验证项（agent activate、Doris）在文档 §10 列明。 |
| **MinIO 真实实例导出 + 预签名 15 分钟** | **仍未验证（阻塞）** | 本环境无法拉取 `minio/minio` / `minio/mc`（Docker Hub 与 Quay 均 `access denied`）；自动化用 `FakeStorage`，交付中曾用 moto 手工跑通，但无仓库内证据。放行前必须：可拉取镜像 → 起 MinIO → 导出并手动打开预签名链接、验证 15 分钟后 403，详见 [`docs/m3-acceptance.md`](docs/m3-acceptance.md) 第 3 项与 §8.13。 |
| **Doris 五项真实 smoke** | **仍未验证（阻塞）** | 现有仅 aiomysql mock。待 QA 在 docker.io/apache/doris:all-in-one-4.1.5 容器上逐项执行，见 [`docs/m3-acceptance.md`](docs/m3-acceptance.md) 第 4 项。 |
| **Temporal/MinIO/Nginx 真实拓扑导出** | **未验证** | 仅 ASGI + FakeStorage；真实拓扑依赖 MinIO 镜像，见 [`docs/m3-acceptance.md`](docs/m3-acceptance.md) 第 5 项。 |

可复用的连续主链路验证脚本：[`scripts/verify-mq-mainlink.sh`](scripts/verify-mq-mainlink.sh)（不要求 CI 运行）。


## 16. 代码规约

### 16.1 审计与详情类 JSON 一律合并写入（项目规约）

**审计与详情类 JSON 字段一律合并写入，禁止整体重建。** 适用于 `details` / `detail` / `trace` / 事件 payload 等会被多次写入的 JSON 列：更新已有行时不得写 `details=details or {}`、`row.details = new_dict` 这类整体替换，必须用 `{**old, **new}` 或按字段合并，同键以较新的值为准。原因：`prepare` 阶段写入的 `stale_refs`、`attempt` 等注解会被终态写入静默覆盖；今天丢的是注解，明天丢的可能是审计证据。`dp_query_sql` 已按此实现：`upsert_sql_record` 在更新时合并 `details`，`SqlTurnRecorder.finish` 以 `prepare` 的 details 为基底合并。

### 16.2 终态写入与引用净化（项目规约）

- 写 `dp_query_sql` 前必须调用 `drop_unknown_refs`；只允许 `upsert_sql_record` 作为唯一底层写入 helper，禁止用原生 SQL 或 `QuerySql.__table__` 直写。
- `tests/test_query_sql_write_guard.py` 是**防回退启发式，不是结构保证**：它检查“同一函数内、更早行号存在净化调用”，模块级 `import ... as` 别名会被解析；`if False` 死分支、对另一个 record 净化、`getattr`/局部函数等运行时间接别名、非 `text()` 包裹的原生 SQL（如 `conn.execute("INSERT ...")`）、`QuerySql.__table__` / bulk 写入**均不在覆盖范围**。**新增终态写入路径必须人工确认。**

### 16.3 导出审计（项目规约）

- 导出**永远**把 `dp_query_sql.draft_sql` 交给当前安全层重新守卫（当前发布快照 + 当前 RBAC），不直接回放 `rewritten_sql`；守卫结果与轮次审计语句不同时只记 `re_guarded=true` + `policy_diff`，**不得因此拒绝导出**。
- `dp_export_sql` 是 append-only：每执行一页（成功或失败）追加一行，重试再追加，禁止 UPDATE/DELETE 审计行；`executed_sql` 必须是实际传给 adapter 的语句（含分页包装器与 `LIMIT/OFFSET`），不是轮次记录里的 SQL。
- 写 `dp_export_sql` 前先校验 `export_id` / `turn_id` 是否存在，不存在写 NULL 并记入 `details.stale_refs`；不要把清理/级联删除变成外键报错。M3 不运行该表的清理任务（保留策略未定）。
- **审计只存 SQL 文本与占位参数，不存绑定值**（有意为之，不要改设计）：这样能证明“查了什么结构”而不复制租户/用户标识或业务数据；要查具体值请走业务库自己的审计。`COUNT(*)` 也按真实查询记一行（`page_no=0`、`audit_kind=count`）。

## 17. 部署

本节是 M3 交付骨架的说明。**compose 是本地开发权威，K8s 是部署权威**；两套使用同一组
镜像名、端口和环境变量名，差异只允许出现在注释性/编排性内容（见 §17.6）。验收状态见
[`docs/m3-acceptance.md`](docs/m3-acceptance.md)，上线操作见
[`docs/pre-launch-checklist.md`](docs/pre-launch-checklist.md)。

### 17.1 一个后端镜像，四种角色

`deploy/docker/backend.Dockerfile` 多阶段构建（builder `uv sync --frozen --no-dev` →
runtime 仅拷贝 `.venv` 与代码），**非 root（uid 10001）**，只带运行期依赖。
角色不在镜像里区分，由启动命令决定：

| 角色 | 命令 | 进程 |
| --- | --- | --- |
| admin-svc | `uvicorn app.admin.main:app --host 0.0.0.0 --port 8001` | 控制面 HTTP |
| query-svc | `uvicorn app.query.main:app --host 0.0.0.0 --port 8002` | 数据面 HTTP + SSE + consumer |
| export-worker | `python -m app.export.worker` | Temporal worker |
| outbox-relay | `python -m app.outbox.relay` | `cp_outbox` → RocketMQ |

前端 `deploy/docker/frontend.Dockerfile`：Node 22 构建（`npm ci && npm run build`，含
`vue-tsc` 与契约生成）→ `nginx:1.27-alpine` 静态托管，**不再跑 Vite dev server**。
镜像内已带 `deploy/nginx/{nginx.conf,conf.d/*}`。

镜像名与标签统一：`smq/backend:${VERSION}`、`smq/frontend:${VERSION}`。
compose 与 K8s 使用同一个 `VERSION`；仓库示例为 `1.0.0`。

构建（上下文是 `smart-query/` 根目录）：

```bash
cd backend && uv lock            # uv.lock 不入库，构建前必须存在
cd ..
VERSION=1.0.0 docker build -f deploy/docker/backend.Dockerfile  -t smq/backend:1.0.0  .
VERSION=1.0.0 docker build -f deploy/docker/frontend.Dockerfile -t smq/frontend:1.0.0 .
```

> 后端镜像的 `HEALTHCHECK` 调用 `/app/healthcheck.py`（打 `/healthz`）；worker/relay 没有
> HTTP 端口，compose 用 `pgrep` 覆盖，K8s 用 exec 探针。

### 17.2 端口

| 组件 | 容器内 | compose 宿主 | K8s |
| --- | --- | --- | --- |
| admin-svc | 8001 | 8001 | Service 8001（ClusterIP） |
| query-svc | 8002 | 8002 | Service 8002（ClusterIP） |
| frontend/Nginx | 8080 | 8080 | Service 8080 + Ingress |
| PostgreSQL 16 | 5432 | 5433 | 由平台提供（`smq-postgres.smq.svc:5432`） |
| Redis 7 | 6379 | 6380 | `smq-redis.smq.svc:6379` |
| Temporal | 7233 / UI 8088 | 7233 / 8088 | `smq-temporal.smq.svc:7233` |
| RocketMQ proxy (gRPC) | 8081 | 8081 | `smq-rocketmq-proxy.smq.svc:8081` |
| RocketMQ namesrv | 9876 | 9876 | `smq-rocketmq-namesrv.smq.svc:9876` |
| MinIO | 9000 / 9001 | 9000 / 9001 | `smq-minio.smq.svc:9000` |
| LiteLLM | 4000 | 4000 | `smq-litellm.smq.svc:4000` |

### 17.3 环境变量清单

全部后端变量 `SMQ_` 前缀，完整样例在 [`.env.example`](.env.example)；K8s 的非敏感部分在
`deploy/k8s/configmap.yaml`，敏感部分在 `deploy/k8s/secret.example.yaml`（仅占位符）。
按组：

| 组 | 变量 |
| --- | --- |
| 运行时 | `SMQ_ENVIRONMENT` `SMQ_DEBUG` `SMQ_LOG_LEVEL` `SMQ_LOG_JSON` |
| 数据库/池 | `SMQ_DATABASE_URL`(Secret) `SMQ_ADMIN_DB_POOL_SIZE` `SMQ_ADMIN_DB_MAX_OVERFLOW` `SMQ_QUERY_DB_POOL_SIZE` `SMQ_QUERY_DB_MAX_OVERFLOW` `SMQ_DB_POOL_TIMEOUT_SECONDS` `SMQ_DB_HEALTH_TIMEOUT_SECONDS` |
| Redis/RBAC | `SMQ_REDIS_URL`(Secret) `SMQ_RBAC_FINGERPRINT_MODE` `SMQ_REDIS_PERM_TTL_SECONDS` `SMQ_REDIS_KEY_PREFIX` |
| 鉴权 | `SMQ_JWT_SECRET`(Secret) `SMQ_ACCESS_TOKEN_TTL_MINUTES` `SMQ_REFRESH_TOKEN_TTL_HOURS` |
| 引导 | `SMQ_BOOTSTRAP_ON_STARTUP` `SMQ_BOOTSTRAP_TENANT_CODE` `SMQ_BOOTSTRAP_ADMIN_EMAIL` `SMQ_BOOTSTRAP_ADMIN_PASSWORD`(Secret) |
| 导入闸门 | `SMQ_IMPORT_MAX_CONCURRENCY` `SMQ_IMPORT_LOCK_TTL_SECONDS` |
| 数据源 | `SMQ_DATASOURCE_*`（pool/超时/行数上限） |
| 问数/SSE | `SMQ_TURN_GENERATOR` `SMQ_TURN_LLM_MAX_CALLS` `SMQ_TURN_LLM_TIMEOUT_SECONDS` `SMQ_TURN_CHART_LLM_SUGGESTION` `SMQ_TURN_MAX_TOOL_CALLS` `SMQ_SSE_HEARTBEAT_SECONDS` `SMQ_SSE_TURN_TIMEOUT_SECONDS` `SMQ_LITELLM_API_BASE` `SMQ_LITELLM_API_KEY`(Secret) |
| 事件总线 | `SMQ_MQ_ENDPOINTS` `SMQ_MQ_NAMESPACE` `SMQ_MQ_EVENT_TOPIC` `SMQ_MQ_CONSUMER_GROUP` `SMQ_MQ_CONSUMER_TOPIC` `SMQ_MQ_BUSINESS_EVENTS_ENABLED` `SMQ_MQ_BACKLOG_NAMESRV` `SMQ_MQ_CANARY_*` |
| Temporal/导出 | `SMQ_TEMPORAL_HOST` `SMQ_TEMPORAL_NAMESPACE` `SMQ_TEMPORAL_TASK_QUEUE` `SMQ_EXPORT_PAGE_SIZE_DEFAULT` `SMQ_EXPORT_PAGE_SIZE_MAX` `SMQ_EXPORT_MAX_ROWS` |
| 对象存储 | `SMQ_STORAGE_ENDPOINT_URL` `SMQ_STORAGE_BUCKET` `SMQ_STORAGE_REGION` `SMQ_STORAGE_SECRET_REF` `SMQ_STORAGE_PRESIGN_TTL_SECONDS`；凭据用 `SMQ_STORAGE_SECRET`(Secret，JSON) |

### 17.4 Compose

- 轻量开发栈：`make compose-up`（PostgreSQL + Redis）、`make mq-up`（+ RocketMQ）、
  `make export-up`（+ Temporal + MinIO）。
- 全栈：`make stack-up` → `deploy/docker-compose.full.yml`，包含 PostgreSQL、Redis、
  Temporal（auto-setup + UI + namespace init + 独立 database）、RocketMQ
  （namesrv/broker/proxy，proxy 暴露 gRPC 8081）、MinIO、admin-svc、query-svc、
  export-worker、outbox-relay、frontend/Nginx、LiteLLM 网关。访问 `http://localhost:8080`。

### 17.5 K8s

`deploy/k8s/` 提供 Deployment/Service/ConfigMap/Secret 示例、Ingress（指向 Nginx）、迁移 Job
与 kustomization。要点：

- **liveness** 只看进程：admin/query 用 `tcpSocket`，worker/relay 用 `pgrep`，Nginx 用 `/healthz`。
- **readiness** 看依赖：`healthcheck.py readiness` 解析 `/healthz` 的
  `checks.database` / `checks.redis`，任一不可用即移出 Service。
- 每个容器都有 `resources.requests/limits`；配置通过 `envFrom` 注入 ConfigMap + Secret。
- **Secret 只用占位符**（`change-me`），`secret.example.yaml` 不在 kustomization 中；
  真实凭据不进 git。

### 17.6 compose ↔ K8s 差异表（权威说明）

**权威**：本地开发以 compose（`docker-compose.full.yml` 与轻量叠加文件）为准；
部署以 `deploy/k8s/` 为准。以下差异都是编排层差异，**镜像名、进程端口、`SMQ_*` 变量名完全一致**。

| 项 | Compose（本地权威） | K8s（部署权威） | 性质 |
| --- | --- | --- | --- |
| 镜像 | `smq/backend:${VERSION}` / `smq/frontend:${VERSION}`，可 `build:` | 同名同标签，由 `kustomization.yaml` 的 `images:` 统一改 tag | 一致 |
| 进程端口 | 8001 / 8002 / 8080 | 相同（Service `targetPort`） | 一致 |
| 环境变量名 | `SMQ_*` | `SMQ_*`（ConfigMap + Secret） | 一致 |
| Nginx upstream | `admin-svc:8001` / `query-svc:8002` | 同名 Service | 一致 |
| 中间件地址 | `postgres` / `redis` / `temporal` / `mqproxy` / `minio` / `litellm` | `smq-*.smq.svc` | 主机名不同，端口一致 |
| 中间件生命周期 | compose 负责启停 | 平台/独立清单提供，本目录只引用 | 编排差异 |
| 配置来源 | `environment:` + `x-backend-env` 锚点 + dev 默认值 | ConfigMap + Secret | 编排差异 |
| 凭据 | dev 默认值（`change-me` 级），仅本地 | Secret 占位符，真实值在密钥管理 | 编排差异 |
| 健康检查 | `healthcheck:`（readiness 脚本 / pgrep） | `livenessProbe` + `readinessProbe` | 语义一致，字段不同 |
| 资源限制 | 未设置（本地不限制） | requests/limits 全量 | 编排差异 |
| 副本数 | 各 1 | admin/query/frontend 2，worker/relay 1 | 编排差异 |
| 外部入口 | 宿主端口 8080 | Ingress + TLS → frontend Service | 编排差异 |
| 迁移 | 手动 `make migrate` | `migrate-job.yaml`（单独 apply） | 编排差异 |
| LiteLLM | compose 启网关并挂 `litellm-config.yaml` | 只配 `SMQ_LITELLM_API_BASE`，网关由平台提供 | 编排差异 |

> 差异只允许是上表“编排差异”列的内容；任何镜像名、端口或 `SMQ_*` 变量名的不同都算缺陷。

### 17.7 Nginx 关键配置（不能动的行）

`deploy/nginx/conf.d/smq.conf` 逐行注释；最容易被误删的三处：

- `proxy_buffering off;` / `proxy_cache off;`：SSE 不能被缓冲或缓存，否则事件成批到达或重放。
- `proxy_read_timeout 60s;`：后端同步执行硬上限 20 s，**本值必须大于 20 s**；调小会让 Nginx
  先于后端掐断连接，客户端收不到终态事件。
- `proxy_next_upstream off;`：SSE 请求绝不重试，否则会起第二个轮次、重复审计与模型调用。
- `client_max_body_size 5m;`：与后端 5 MiB 导入上限对齐，先在最外层挡掉超大请求。

### 17.8 CI

`make ci` 是唯一实现；`.github/workflows/ci.yml` 四个 job 分别调用
`make ci-lint`（ruff + mypy）、`make ci-frontend`（lint + vue-tsc + test + build）、
`make ci-test`（`pytest -n 4`，services 起 PG16 + Redis7）、`make ci-contract`
（OpenAPI + SSE 契约漂移）。不做镜像构建、不做部署。**本地 `make ci` 已通过
（453 passed / 4 skipped，未装 `mq` extra；装 extra 时 9 skipped，passed 数不变），
GitHub Actions 已运行并通过（当前 head `b9e1cd0`：push run 52707957956、PR run 52707964219，
四个 job 全绿；历史首次 run 52663947650 只作过程记录）**；记录见
[`docs/ci-first-run.md`](docs/ci-first-run.md)。

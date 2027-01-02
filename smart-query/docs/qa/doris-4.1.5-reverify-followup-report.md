# Doris 4.1.5 F1 follow-up 补充复验报告（PR #16 / main `fb34eb7`）

- 日期：2027-01-02
- 验证分支/worktree：`z00839442/smq-doris-415-followup-qa`（worktree 路径 `D:/tmp/orca/workspaces/orca_workspace/smq-doris-415-followup-qa`）
- 基线：`origin/main` = `fb34eb70c33b1778d02eef252429b2fb75a4595b`（PR #16 squash 合入提交）。本次按任务要求重试代理 fetch 成功（`3b391bf..fb34eb7 main -> origin/main`），本 worktree HEAD 为 PR #16 原 head `edfdee3d9841c4f41ee0cb2fed2438e9f74031bf`；`git diff --name-status fb34eb7 edfdee3` 仅有 `D smart-query/docs/qa/doris-4.1.5-reverify-report.md`（PR #15 的归档报告，squash 后在 main 上而 PR #16 分支未包含），`git rev-parse fb34eb7:smart-query/backend` 与 `edfdee3:smart-query/backend` 同为 `66ffc86a5872bdeb0e6bd6c7606d072af809831a`，即**生产代码树与 main `fb34eb7` 完全一致**。
- 被验证 PR：#16 `fix(doris): /test success-path 500 regression + F1 follow-ups (R1, L1-L4)`
- 验证范围（针对性补充复验，不全量重跑）：R1 `/test` 成功路径回归（Doris/PG/未保存/负向）、`/verify` 正向与负向回归、L1–L4 抽验、新 worktree 全量 `pytest -n 4`、权限/租户隔离/幂等抽验。
- **结论：已验证（补充）。** 上一轮报告的 §9.1（`/test` 成功路径 500，F1 引入的回归）与 §9.2–§9.5（L1–L4）均已通过真实 Doris 4.1.5 + 真实 PG 16 + 新栈 HTTP API 与单测确认修复；`/verify` 六项全过、负向与 L4 `reasons` 正常；`pytest -n 4` 519 passed / 4 skipped（含 `test_missing_references_are_nulled_and_annotated`）；未发现阻断级问题。仅记录若干非阻断观察（见 §6）。

---

## 1. 环境与真实执行声明

| 项目 | 结果 |
| --- | --- |
| Doris 容器 | 沿用运行中的 `smq-doris-415`（`docker.io/apache/doris:all-in-one-4.1.5`，FE 8030 / MySQL 127.0.0.1:9030 / BE 8040），未删除/未重建；库 `smq_qa`、表 `orders` 6000 行；`SHOW TABLES FROM smq_qa` 复测后仍只有 `orders`（无探针表残留） |
| Doris 账号 | 只读 `smq_ro`；错误凭据文件 `doris_ro_wrong.json`；可写测试账号 `smq_rw`（`SELECT_PRIV, CREATE_PRIV, DROP_PRIV ON smq_qa.*`）；凭据仅存于 `%TEMP%\smq_qa_secret\` |
| 新栈数据库 | 新建隔离库 `smq_fu16`（沿用 `smq-415b-pg` 容器，宿主 5435，`smq` 账号），执行 `alembic upgrade head` 至 head `202701010900`，不复用上一轮 `smq` 库数据 |
| 新栈 Redis | 沿用 `smq-415b-redis`（宿主 6382），使用逻辑库 `/1` 并 `FLUSHDB` 隔离 |
| admin-svc / query-svc | 新 worktree（`edfdee3`）新建 `.venv`（`uv sync --offline`）启动：admin-svc `127.0.0.1:18011`（pid 46584）、query-svc `127.0.0.1:18012`（pid 55784）；两侧 `/healthz` 均 `status: ok`，`database/redis: ok`；旧 3b391bf 进程（18011/18012 上的 20888/52728）已停止，未动其他栈 |
| 真实 LiteLLM | 沿用 `127.0.0.1:4000`（pid 59188，`/health/liveliness` = `"I'm alive!"`，配置 `%TEMP%\smq-litellm.local.yaml`）；后端注入 `SMQ_LITELLM_API_BASE=http://127.0.0.1:4000`、`SMQ_LITELLM_API_KEY`（取自既有本地 demo `.env`，未打印）、`SMQ_TURN_GENERATOR=agentscope`。本次未发起真实 LLM 问数回合（不在必做项内） |
| 新 PG 测试目标（R1 `/test` PG 轴） | 在 `smq-415b-pg`（5435）建隔离库 `smq_pgtest`、表 `pg_orders`（3 行）、只读角色 `smq_pg_ro`（仅 `CONNECT/USAGE/SELECT`，并设置 `default_transaction_read_only=on`；实测 `INSERT` 被拒 `cannot execute INSERT in a read-only transaction`）；凭据写入 `%TEMP%\smq_qa_secret\pg_ro.json`，未落日志/报告/git |
| 凭据保护 | 末次扫描 `%TEMP%\smq_qa_logs_415c\` 全部文件与新库 `dp_audit_query_log.detail`：Doris/PG 四个 secret 密码与 `SMQ_LITELLM_API_KEY`/`SMQ_LITELLM_UPSTREAM_KEY`/`SMQ_JWT_SECRET` 命中 0 次；审计 `detail` 中 `password`/`secret` 关键字命中 0 次。本报告不含任何凭据或密码值 |

> 未修改任何生产代码，未提交、未 push。临时脚本与脱敏证据位于 `%TEMP%\smq_qa_logs_415c\`。

---

## 2. 数据源注册（新栈 admin API，新库）

均为 `POST /api/v1/admin/datasources`（201），创建响应 `verification_status=unverified`、`verified_at=null`、无 `password` 字段：

| 别名 | code | datasource id | 账号/目标 | 备注 |
| --- | --- | --- | --- | --- |
| 主（Doris 只读） | `doris_qa_415` | `530e7780-3a32-41f5-ae24-34c5373628c5` | `smq_ro` @ 127.0.0.1:9030 / `smq_qa` | `query_available=false`（`datasource_unverified`） |
| 错误凭据 | `doris_qa_badcred` | `6742f951-48a9-4cea-b4b0-194cdb8569cd` | `smq_ro` + `doris_ro_wrong.json` | |
| 不可达 | `doris_qa_unreach` | `45224c14-c708-44e1-a7ec-9fe43ef03ca1` | 127.0.0.1:19030 | |
| 可写账号 | `doris_qa_rw` | `6c1fe249-e3c1-4ffc-a960-0de5a64ab7e5` | `smq_rw` @ 9030 / `smq_qa` | |
| PG 只读 | `pg_qa_415ro` | `8a370965-218c-440e-a035-13e57ed12d73` | `smq_pg_ro` @ 127.0.0.1:5435 / `smq_pgtest` | 按现有 `availability.py` 设计，PG 默认 `query_available=true` |
| 非法 db 名（L3） | `doris_qa_invaliddb` | `2e3dfba0-170e-48d6-b64b-519cdb3bfc37` | `database_name` 含反引号/分号 | 仅用于 L3 负向（见 §5.3） |

---

## 3. R1：`/test` 成功路径回归修复

证据文件：`%TEMP%\smq_qa_logs_415c\r1_test.json`、`r1_after_verify.json`；admin/query 日志全量 `status_code: 500` 计数为 **0**。

### 3.1 已保存数据源 `POST /api/v1/admin/datasources/{id}/test`

| 数据源 | HTTP | 响应 `probe` | 状态变化（before → after） |
| --- | --- | --- | --- |
| `doris_qa_415`（只读 Doris 4.1.5） | **200** | `{"select_ok": true, "write_rejected": true, "grants_ok": true}`（**不含 `tx_readonly`**，None 轴已省略） | `verification_status` 保持 `unverified`；`status: unknown → ok`；`last_tested_at` 写入 |
| `pg_qa_415ro`（PG 16.13 只读事务） | **200** | `{"select_ok": true, "write_rejected": true, "tx_readonly": true}`（不含 `grants_ok`） | `verification_status` 保持 `unverified`；`status: unknown → ok`；`last_tested_at` 写入；`query_available` 保持 true |
| `doris_qa_415`（**verify 通过后**再次 `/test`） | **200** | `{"select_ok": true, "write_rejected": true, "grants_ok": true}` | `verification_status` 保持 **`verified`**、`verified_at` 不变、`status=ok`、`query_available=true`；无「状态已提交但响应 500」 |

`server_version`：Doris `5.7.99`（MySQL 兼容号）；PG `PostgreSQL 16.13 on x86_64-pc-linux-musl`。`latency_ms` 分别为 5.85–15.47ms（Doris）/ 16.99–18.48ms（PG）。

> 说明：成功响应中 `grant_reason` 值为 `None`（只读授权面通过时无拒绝原因），被 `ProbeDetails` 的 None 轴省略规则省略；拒绝路径可看到 `grant_reason`（见 §3.3）。符合 PR #16 ADR-0011 的「每种方言只回显它能证明的轴」设计。

### 3.2 未保存临时凭据 `POST /api/v1/admin/datasources/test`

| 目标 | HTTP | `probe` |
| --- | --- | --- |
| Doris `smq_ro`（未保存） | **200** | `{"select_ok": true, "write_rejected": true, "grants_ok": true}` |
| PG `smq_pg_ro`（未保存） | **200** | `{"select_ok": true, "write_rejected": true, "tx_readonly": true}` |
| Doris 错误凭据（未保存） | 502 `SMQ-DS-002` | — |
| Doris 不可达（未保存） | 502 `SMQ-DS-001` | — |
| Doris 可写账号（未保存） | 502 `SMQ-DS-005` | error.details 含 `probe`（`grants_ok=false, grant_reason="create_priv"`）与 `reasons=["account_is_writable","grant_denied:create_priv"]` |

### 3.3 负向 `/test`（已保存与未保存行为一致）

| 用例 | HTTP | 错误码 | `verification_status` / `verified_at`（before → after） | `status`（after） |
| --- | --- | --- | --- | --- |
| 错误凭据 | 502 | `SMQ-DS-002`（`reason=authentication`） | `unverified` / `null` → `unverified` / `null` | `failed` |
| 不可达 19030 | 502 | `SMQ-DS-001`（`reason=network`） | `unverified` / `null` → `unverified` / `null` | `failed` |
| 可写账号 | 502 | `SMQ-DS-005`（`reasons=["account_is_writable","grant_denied:create_priv"]`，`details.probe.grant_reason="create_priv"`） | `unverified` / `null` → `unverified` / `null` | `failed` |

三例均返回 502 + 业务错误码而非 500，且未改变 `verification_status`/`verified_at`；未保存 `/test` 不写库。

---

## 4. `/verify` 不回归

证据文件：`verify_positive.json`、`verify_negative.json`、`idem_security.json`。

### 4.1 正向 verify（`doris_qa_415`，真实 4.1.5 + `smq_ro`）

`POST /api/v1/admin/datasources/530e7780-.../verify` → **HTTP 200**：

- `verification_status: "verified"`、`verified_at: "2027-01-02T09:07:01.540202Z"`、`failed_keys: []`
- 六项 check 全 pass：

| # | key | status | detail |
| --- | --- | --- | --- |
| 1 | `connect` | pass | `{}` |
| 2 | `select_1` | pass | `{}` |
| 3 | `write_rejected` | pass | `{}` |
| 4 | `read_only_auth` | pass | `{}` |
| 5 | `row_limit_truncation` | pass | `{"cap":5000,"returned":5000,"truncated":true}` |
| 6 | `error_code_mapping` | pass | `{"codes":["SMQ-DS-002","SMQ-DS-001","SMQ-DS-003"]}` |

回读 `GET /datasources/{id}`：`verification_status=verified`、`verified_at=2027-01-02T09:07:01.540202Z`、`status=ok`、`query_available=true`、`unavailable_reason=null`。

### 4.2 审计（新库 `dp_audit_query_log`）

- 正向 verify 写入 `action=datasource.verify`、`status=success`、`resource_type=datasource`、`resource_id=530e7780-...`、`detail.verification_status=verified`、`detail.failed_keys=[]`、`detail.checks` 为上述 6 项；`detail::text ILIKE '%password%' OR '%secret%'` 为 false。
- 负向 verify 写入 `status=denied`：`badcred`（`failed_keys=["connect"]`、`error_code=SMQ-DS-002`）、`unreach`（`failed_keys=["connect"]`、`error_code=SMQ-DS-001`）、`rw`（`failed_keys=["probe"]`、`error_code=SMQ-DS-005`、**`detail.checks[probe].detail.reasons=["account_is_writable","grant_denied:create_priv"]`**）。
- 汇总计数（截至全部复验结束）：`datasource.verify success=8`（初始 1 + 顺序 2 + 并发 5）、`denied=4`（badcred、unreach、rw、L3 非法 db）。审计 `detail` 无凭据命中。

### 4.3 负向 verify

| 用例 | HTTP / 返回 | checks | 回读 |
| --- | --- | --- | --- |
| 错误凭据 | 200 / `unverified` | 仅 `connect: fail`，`detail.error_code=SMQ-DS-002`，note `Datasource authentication failed` | `verified_at=null`、`status=failed`、`query_available=false` |
| 不可达 | 200 / `unverified` | 仅 `connect: fail`，`detail.error_code=SMQ-DS-001`，note `Datasource connection failed` | `verified_at=null`、`status=failed`、`query_available=false` |
| 可写账号 | 200 / `unverified` | `connect: pass`；`probe: fail`，`detail={error_code: SMQ-DS-005, reasons: ["account_is_writable","grant_denied:create_priv"]}`（**L4**），note `Read-only probe did not observe the expected guarantees` | `verified_at=null`、`status=ok`、`query_available=false` |

---

## 5. L1–L4 抽验

### 5.1 L1：`execute_guarded_sql` 调用方 params 不再误报 `parameter_conflict`

改点：`smart-query/backend/app/sqlguard/execute.py:140-155`。真实 Doris 4.1.5 + 真实 guard + 真实 `DorisAdapter` 实测（`%TEMP%\smq_qa_logs_415c\l1_live.py` / `l1_live.json`）：

| 场景 | 输入 | 结果 |
| --- | --- | --- |
| 无行过滤 + caller params（`?` 单占位） | `SELECT COUNT(*) AS c FROM orders WHERE city = ?`，`params=("beijing",)` | **成功**，guard 后 ``WHERE (`city` = ?)``，params `["beijing"]`，真实返回 `[{"c": 2000}]`（不再误报 parameter_conflict） |
| 无行过滤 + caller params（LIKE 绑定） | `WHERE city LIKE ?`，`params=("bei%",)` | **成功**，params `["bei%"]`，返回 `[{"c": 2000}]` |
| 无行过滤 + 多个 caller params | `WHERE city = ? OR city = ?`，`params=("beijing","shanghai")` | **成功**，params `["beijing","shanghai"]`，返回 `[{"c": 4000}]` |
| 行过滤 + 绑定参数（无 caller params） | 行过滤 `orders.city` + principal=`beijing` | **成功**，``WHERE (`orders`.`city` = ?)``，params `["beijing"]`，返回 `[{"c": 2000}]` |
| 行过滤 + 字面 `%` LIKE | 行过滤 + `WHERE city LIKE 'bei%'` | **成功**，params `["beijing"]`，返回 `[{"c": 2000}]` |
| 行过滤 + caller params 真冲突 | 行过滤 + `WHERE order_id = ?`，`params=(1,)` | **拒绝** `SMQ-DP-003`，`details={"rule":"parameter_conflict","reason":"row_filters_present"}`，未执行 |

单测：`tests/test_sqlguard.py::test_execute_caller_params_without_row_filter_do_not_false_conflict` 与 `test_execute_caller_params_reject_real_row_filter_conflict`（pg/doris 参数化）全部通过。

### 5.2 L2：文档/配置与启动告警

- **代码位置**：`smart-query/backend/app/core/app_factory.py:244-258`（`if settings.turn_generator == "agentscope" and not settings.litellm_api_base: logger.warning("llm_generator_misconfigured", ...)`）。
- **文档/配置**：
  - `smart-query/README.md:648` 新增「启用真实 LLM」段，要求 `SMQ_TURN_GENERATOR=agentscope` + `SMQ_LITELLM_API_BASE` + `SMQ_LITELLM_API_KEY`，并说明缺配置时打 `llm_generator_misconfigured`；
  - `smart-query/.env.example:88-96` 新增同义说明（记录 `SMQ_LITELLM_API_BASE` / `SMQ_LITELLM_API_KEY`）；
  - `smart-query/deploy/k8s/configmap.yaml:75-80` 新增同义说明，保留 `SMQ_LITELLM_API_BASE: "http://smq-litellm.smq.svc:4000"`；
  - 全仓 `smart-query/README.md`、`.env.example`、`deploy/` 中 `USE_LITELLM_PROXY` 出现次数 = **0**（不再依赖该未记录变量）。
- **启动日志实测**：以 `SMQ_TURN_GENERATOR=agentscope` + `SMQ_LITELLM_API_BASE=""` 在 `127.0.0.1:18013` 启动一个临时 query-svc（已停止），`%TEMP%\smq_qa_logs_415c\query_nolitellm.log` 启动即输出：
  `{"service":"query-svc","detail":"SMQ_TURN_GENERATOR=agentscope requires a LiteLLM proxy endpoint: set SMQ_LITELLM_API_BASE (and SMQ_LITELLM_API_KEY) ...","event":"llm_generator_misconfigured","level":"warning","logger":"app.core.app_factory"}`，随后服务仍可启动（`/healthz` 200），不影响 mock 等其他模式。

### 5.3 L3：`_probe_write` db 标识符校验/引号

- **代码**：`smart-query/backend/app/datasources/doris.py:129`（`_VALID_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_$]+$")`）、`:261-291`（非法 db 抛 `DatasourceProbeError` `details={"dialect":"doris","reason":"invalid_probe_db"}` → `SMQ-DS-005`；`CREATE TABLE \`{db}\`.{table}` / `DROP TABLE \`{db}\`.{table}` 反引号引用；表名随机 `smq_probe_ro_<hex>`）。
- **单测**（均通过）：
  - `tests/test_datasource_doris.py::test_probe_fails_on_invalid_database_name`：`database_name="bad db; DROP TABLE x"` → `DatasourceProbeError` code `SMQ-DS-005`、`details.reason="invalid_probe_db"`，且 `executed` 中无任何 `CREATE TABLE`；
  - `tests/test_datasource_doris.py::test_probe_write_backticks_quotes_db_identifier`：CREATE/DROP 语句均以 ``CREATE TABLE `analytics`.`` / ``DROP TABLE `analytics`.`` 开头。
- **真实数据源配置验证**：通过 admin API 注册 `doris_qa_invaliddb`（`database_name="smq_qa`x; DROP TABLE orders; --"`，创建被 schema 接受，无配置期标识符校验），`/test` 返回 **HTTP 502 `SMQ-DS-002`**（连接阶段 Doris 报库不存在，映射为认证/连接错误，未到达 `_probe_write`，未产生 500），`/verify` 仅 `connect: fail`、`unverified`、`verified_at=null`；容器 `SHOW TABLES FROM smq_qa` 仍只有 `orders`，无任何 DDL 注入/残留。说明：配置期未加 db 名白名单，但连接阶段已 fail-closed；`_probe_write` 的 `SMQ-DS-005 invalid_probe_db` 分支由上述单测直接覆盖。
- **正常 db 探针**：正向 `/test` 与 `/verify`（§3/§4）均成功，之后 `SHOW TABLES FROM smq_qa` 仅 `orders`，无 `smq_probe_ro_*` 残留。

### 5.4 L4：verify 失败 detail 带 `reasons`

- 代码：`smart-query/backend/app/services/datasources.py:385-395`（`exc.details.get("reasons")` 写入 `check.detail["reasons"]`，不改 `error_code`/note）。
- 实测（同 §4.3 可写账号）：`/verify` 返回 `probe` check `detail={"error_code":"SMQ-DS-005","reasons":["account_is_writable","grant_denied:create_priv"]}`；审计 `dp_audit_query_log.detail.checks[probe].detail` 同样含 `reasons`（见 §4.2）。响应与审计均未出现凭据或语句明文。错误凭据/不可达在 `connect` 即失败，无 `probe` check，符合预期。

---

## 6. 回归测试与权限/隔离/幂等

### 6.1 后端测试（新 worktree，基线 `edfdee3`）

- 环境：`SMQ_TEST_DATABASE_URL=postgresql+asyncpg://smq:smq@localhost:5433/smq_test_fu16`（测试经由既有 `smqa-postgres-1` 5433，与 QA 栈 5435 隔离）、`SMQ_TEST_REDIS_URL=redis://localhost:6380/15`（`smqa-redis-1`）。
- `pytest -n 4 -q`：**519 passed, 4 skipped, 8 warnings in 205.01s**（退出码 0；日志 `%TEMP%\smq_qa_logs_415c\pytest_n4.log`）。4 skipped 为默认跳过的 MQ/live smoke 类（未加 `--run-mq`/`SMQ_RUN_LLM_TESTS`）。
- `tests/test_export_sql_audit.py::test_missing_references_are_nulled_and_annotated` 单跑 **1 passed in 5.34s**；`tests/test_export.py::test_query_app_resolves_default_tenant_self_sufficiently` 亦通过（conftest 每 xdist worker 幂等 `seed_defaults` 生效）。
- 针对 R1/L1/L3 + 回归的定向用例（`-k "probe_response_serializes or invalid_database_name or backticks_quotes or caller_params or default_tenant_self_sufficiently"`）：**9 passed, 173 deselected in 5.72s**。

### 6.2 幂等/并发（`doris_qa_415`）

- 顺序 2 次 `/verify`：2/2 HTTP 200、`verified`、`failed_keys=[]`、6 项全 pass、`verified_at` 非空刷新；
- 并发 5 次 `/verify`：5/5 HTTP 200、`verified`、`failed_keys=[]`、`verified_at` 非空；无 5xx/抖动；
- 最终回读：`verified`、`verified_at=2027-01-02T09:12:07.477192Z`、`status=ok`、`query_available=true`；随后 `/test` 仍 200 且 `verification_status` 保持 `verified`。

### 6.3 权限与租户隔离（`rbac_detail.json` / `idem_security.json`）

| 用例 | 请求 | 实际结果 |
| --- | --- | --- |
| 只读用户（仅 `datasource:read`）列出数据源 | `GET /datasources` | 200，`total=6` |
| 只读用户 verify | `POST /{main}/verify` | **403 `SMQ-RBAC-001`**，`details.required_permission=datasource:write` |
| 只读用户 test | `POST /{main}/test` | **403 `SMQ-RBAC-001`**，`details.required_permission=datasource:test` |
| 未认证 verify | 无 Authorization | **401 `SMQ-AUTH-002`**（Missing bearer token） |
| 租户 B 读租户 A 数据源 | `GET /{main}` | **404 `SMQ-CP-001`**，`details.reason=datasource_not_found` |
| 租户 B 对租户 A verify | `POST /{main}/verify` | **404 `SMQ-CP-001`**，`details.reason=datasource_not_found` |
| 租户 B 列出数据源 | `GET /datasources?limit=200` | 200，`total=0` |
| 只读用户携带 `X-Tenant-Id: 00000000-...` | `GET /datasources` | 200，`total=6`（头不影响租户判定） |

---

## 7. 观察（非阻断，未改生产代码）

1. `/test` 成功响应中 `grant_reason` 为 `None` 被省略（`ProbeDetails` None 轴规则），拒绝路径在 error `details.probe.grant_reason` 中返回（如 `create_priv`）；`/verify` 的 `probe` check `detail` 不返回 `probe` 子对象，但含 `reasons`（L4 要求）。与 ADR-0011 语义一致。
2. `/test` 失败响应（如可写账号）的 `error.details.probe` 为 `ReadonlyProbe.as_dict()` 原始字典，含 `"tx_readonly": null`（该字典不经过 `ProbeDetails` 的 None 轴省略，仅错误 detail，不影响成功响应契约）。低影响可观测性小差异。
3. 非法 db 名在数据源创建期无格式校验（`schemas/datasources.py` 仅 `min_length/max_length`）；真实 `/test` 在连接阶段因库不存在返回 `SMQ-DS-002` 而非 `SMQ-DS-005 invalid_probe_db`（后者需 `_probe_write` 实际执行且由单测覆盖）。整体 fail-closed，无注入/残留风险。

---

## 8. 验收签署

| 复验必做项 | 结果 |
| --- | --- |
| R1 已保存 Doris `/test` → 200、`ProbeDetails` 含 `select_ok/write_rejected/grants_ok`、不含 `tx_readonly`、无 500/无「状态已提交但响应 500」 | **通过**（200，`probe={"select_ok":true,"write_rejected":true,"grants_ok":true}`；`grant_reason` 成功时为 None 被省略，拒绝时返回；verify 后 `/test` 仍 200 且保持 `verified`） |
| R1 未保存 Doris `/test` → 200 且详情完整 | **通过**（200，同成功字段） |
| R1 PG `/test` → 200 且含 `tx_readonly` | **通过**（真实 PG 16.13 只读事务，`tx_readonly=true`，无 `grants_ok`） |
| R1 负向 `/test` 返回 SMQ-DS-002/001/005 非 500 且不改 `verification_status` | **通过**（502 + 对应码；`unverified`/`verified_at=null` 不变） |
| verify 不回归：6 项全过 → `verified` + `verified_at` 非空、写 `status=success` 审计且无凭据 | **通过**（6/6 pass，`verified_at=2027-01-02T09:07:01.540202Z`，审计 success 且无凭据） |
| verify 负向：错误凭据/不可达/可写账号保持 `unverified`、`verified_at=null` | **通过**（connect/probe 对应 fail） |
| L1 调用方 params 不再误报冲突；行过滤+绑定正确；真冲突仍拒 SMQ-DP-003 | **通过**（真实 Doris 实测 + 单测） |
| L2 README/.env.example/configmap 记录 `SMQ_LITELLM_API_BASE/KEY`，agentscope 缺配置启动告警 | **通过**（文档三处 + `app_factory.py:244-258` + 实启日志 `llm_generator_misconfigured`） |
| L3 `_probe_write` 非法 db 名拒绝/引号 + 正常探针无残留表 | **通过**（单测 `SMQ-DS-005 invalid_probe_db` + 反引号；真实非法配置连接期 `SMQ-DS-002` fail-closed；`SHOW TABLES` 仅 `orders`） |
| L4 verify 失败 detail 带 `reasons`（API + 审计） | **通过**（`["account_is_writable","grant_denied:create_priv"]`） |
| 回归：新 worktree `pytest -n 4`，含 `test_missing_references_are_nulled_and_annotated` | **通过**（519 passed, 4 skipped；目标用例单跑 1 passed） |
| 权限/租户隔离/幂等抽验 | **通过**（403/401/404；顺序 2 + 并发 5 均 verified） |

**最终签署：已验证（补充）。** 上一轮 §9.1 回归与 §9.2–§9.5 四项 follow-up 均已关闭，无阻断项。仅保留 §7 三条非阻断观察。

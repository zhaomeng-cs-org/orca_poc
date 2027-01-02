# Doris 4.1.5 修复后独立复验报告（PR #14 / main `3b391bf`）

- 日期：2027-01-02
- 验证分支/worktree：`z00839442/smq-doris-415-reverify`（worktree 路径 `D:/tmp/orca/workspaces/orca_workspace/smq-doris-415-reverify`，基线为 `origin/main` = `3b391bfcb44434fe1c65807e74b2d13adda77d54`，即 PR #14 squash 合入提交）
- 被验证 PR：#14 `fix(doris): unblock real Doris 4.1.5 verification (grants-based read-only, real connect, truncation probe, pyformat binding, date functions)`
- 验证范围：真实 Doris 4.1.5 all-in-one 容器 + 独立启动的 `3b391bf` smart-query 新栈（admin-svc / query-svc）+ 真实 LiteLLM 网关（真实 LLM）完整 HTTP SSE 问答 + 方言/绑定矩阵 + 负向/并发/权限/隔离抽验
- **结论：已验证（针对本次全部必做项）。** 上一轮 §5.1–§5.6 缺陷均已通过真实 4.1.5 复测确认修复；正向 verify 可升为 `verified` 并写入 `status=success` 审计；真实 LLM 完整 HTTP SSE 可到达 `done` 且结果与手写 SQL 一致；方言矩阵 5 个原 FAIL 函数与 `%` 字面 LIKE + 绑定参数全部通过。另发现 1 个由 F1 引入的附带端点回归（`POST /datasources[/{id}]/test` 成功路径 HTTP 500，见 §9.1）及少量遗留风险，均未修改生产代码，仅记录 file:line 与复现。

---

## 1. 环境与真实执行声明

| 项目 | 结果 |
| --- | --- |
| 容器运行时 | Podman 5.7.1 |
| Doris 容器 | `smq-doris-415`，Id `14f46c60977a627b3e4945511a40aae7e3a702e8bed61fea48d59d6f5a35073`，状态 running，创建于 2027-01-02 15:06 +0800（沿用，未删除/重建） |
| Doris 镜像 | `docker.io/apache/doris:all-in-one-4.1.5`，Image Id `aad707ae51e538178d5f74a16e53ddd618429a2b1a7746215ecf3fa48c09d09e`，RepoDigests `sha256:50b67409cd81501c75004f035f265bd8e5d2696d1c26e94f6bd5cd3d5dd8bf68`、`sha256:7c9c0348659d3229c667246926bb8cc72d0593cef9945126c5cf8fda92fcebab` |
| 版本核实 | `SELECT VERSION()` → `5.7.99`（MySQL 协议兼容号）；`SHOW FRONTENDS` 的 `Version` 为 `doris-4.1.5-release-917b20be838` |
| 数据 | 库 `smq_qa`，仅表 `orders`，6000 行；所有探针后仍只有 `orders`（无残留 `smq_probe_ro_*` 表） |
| 只读账号 | `smq_ro`：`SHOW GRANTS` 显示 `internal.information_schema/internal.mysql/internal.smq_qa: Select_priv` + `normal: Usage_priv` |
| 可写测试账号（负向用例） | 本次在容器内新建 `smq_rw`：`SELECT_PRIV, CREATE_PRIV, DROP_PRIV ON smq_qa.*`（仅用于「有写权限账号」负向用例）；密码随机生成、仅写入 `%TEMP%\smq_qa_secret\doris_rw.json`，未入报告/日志/git |
| smart-query 后端 | **3b391bf 新栈**（与旧 3877df6 栈完全隔离）：`smq-415b-pg`（postgres:16-alpine，宿主 5435，库 `smq`，Alembic head `202701010900`）、`smq-415b-redis`（redis:7，宿主 6382）；admin-svc `127.0.0.1:18011`、query-svc `127.0.0.1:18012`（pid 记录在 `%TEMP%\smq_qa_logs\admin.pid`、`query.pid`）。两侧 `/healthz` 均为 `status: ok`、db/redis ok |
| 旧栈 | 旧 3877df6 进程（18001/18002）与 `smq-d415-pg`/`smq-d415-redis` 未用于本次任何结论；未改动其数据 |
| 真实 LLM | **真实可用**。上游网关 `http://aigateway.his-beta.huawei.com/v1`（模型 `FGL-DeepSeek-V4_1_Flash_1214-DEV`）实测直连 HTTP 200；本地 LiteLLM 网关 `127.0.0.1:4000` 用既有配置 `%TEMP%\smq-litellm.local.yaml` + 既有 venv 启动，角色别名 `intent/plan/sql/format` 映射到真实上游。3b391bf 后端注入 `SMQ_LITELLM_API_BASE=http://127.0.0.1:4000`、`SMQ_LITELLM_API_KEY`、`USE_LITELLM_PROXY=true`、`SMQ_TURN_GENERATOR=agentscope`。未使用桩 LLM、未绕过 availability gate |
| 凭据保护 | Doris 凭据仅通过 `k8s-file:` secret_ref 读取；LLM key 仅经环境变量注入。对 `%TEMP%\smq_qa_logs_415b\` 全部文件与 admin/query/litellm 日志做了逐值比对扫描，密码/API key 命中 0 次；本报告不含任何凭据、secret 文件内容或 key |

> 未修改任何生产代码，未提交、未 push。临时脚本与脱敏证据均在 `%TEMP%\smq_qa_logs_415b\`（不入 git）。

---

## 2. 数据源注册（新栈 admin API）

均通过 `POST /api/v1/admin/datasources`（`datasource:write`）注册：

| 别名 | code | datasource id | 账号 | secret_ref | 端口 |
| --- | --- | --- | --- | --- | --- |
| 主（正向） | `doris_qa_415` | `e7b09b16-7e45-4b5b-a65d-cd80a09cf99f` | `smq_ro` | `k8s-file:<TEMP>/smq_qa_secret/doris_ro.json` | 9030 |
| 错误凭据 | `doris_qa_badcred` | `722f7521-93d8-459c-b3eb-450547c09aa2` | `smq_ro` | `k8s-file:<TEMP>/smq_qa_secret/doris_ro_wrong.json` | 9030 |
| 不可达 | `doris_qa_unreach` | `908b88d1-7c0f-4b7d-8f7f-8c44e7b02263` | `smq_ro` | `k8s-file:<TEMP>/smq_qa_secret/doris_ro.json` | 19030 |
| 有写权限 | `doris_qa_rw` | `9dbab945-76dc-402e-8953-95b6eb35b3ad` | `smq_rw` | `k8s-file:<TEMP>/smq_qa_secret/doris_rw.json` | 9030 |

创建响应摘要：`verification_status: unverified`、`verified_at: null`、`query_available: false`、`unavailable_reason: datasource_unverified`；响应无 `password`/secret 内容。

---

## 3. 正向 verify（真实 4.1.5 + 只读账号 `smq_ro`）

请求：`POST /api/v1/admin/datasources/e7b09b16-7e45-4b5b-a65d-cd80a09cf99f/verify`（管理员 token，`datasource:write`）→ **HTTP 200**

响应摘要（`%TEMP%\smq_qa_logs_415b\verify_positive.json`）：

- `verification_status: "verified"`、`verified_at: "2027-01-02T08:08:17.929880Z"`、`failed_keys: []`
- 六项 check（含 F1 新增授权面项）：

| # | key | label | status | detail / note |
| --- | --- | --- | --- | --- |
| 1 | `connect` | 建连 | pass | `{}` |
| 2 | `select_1` | SELECT 1 | pass | `{}` |
| 3 | `write_rejected` | 写语句必须被拒绝 | pass | `{}` |
| 4 | `read_only_auth` | 只读授权面(SHOW GRANTS) | pass | `{}` |
| 5 | `row_limit_truncation` | LIMIT 5000 截断实际生效 | pass | `{"cap":5000,"returned":5000,"truncated":true}` |
| 6 | `error_code_mapping` | 错误码映射 SMQ-DS-* | pass | `{"codes":["SMQ-DS-002","SMQ-DS-001","SMQ-DS-003"]}` |

回读 `GET /datasources/{id}`：`verification_status=verified`、`verified_at` 非空且一致、`status=ok`、`query_available=true`、`unavailable_reason=null`。

### 3.1 审计记录（`dp_audit_query_log`）

- 正向 verify 写入 1 条 **`action=datasource.verify`、`status=success`** 记录：id `f7842e60-3ffa-46fe-8a36-771bdc73c1c2`，`resource_type=datasource`，`resource_id=e7b09b16-...`，`detail.verification_status=verified`，`detail.failed_keys=[]`，`detail.checks` 为上述 6 项；
- `detail::text LIKE '%password%'` 为 false；响应、审计 detail、admin/query 日志与 litellm 日志中均未出现任何凭据值（见 §1）。

### 3.2 verify 超时与查询超时（F6）

- 整体超时：`app/services/datasources.py:425-441` 用 `asyncio.timeout(settings.datasource_verify_timeout_seconds)`（默认 30.0s，`app/core/config.py:88`）包裹全部 check；用挂起 adapter 实测 `datasource_verify_timeout_seconds=0.2` 返回 `key=verify_timeout, status=fail, detail={"timeout_seconds":0.2}`。
- 会话查询超时：`app/datasources/doris.py:218-220,336` 在 connect/probe/`run_select` 执行 `SET query_timeout = 5`（由 `datasource_statement_timeout_ms=5000` 换算），连接超时 `connect_timeout=5`。

---

## 4. 负向用例与幂等/并发

### 4.1 负向用例（均不得置 verified）

| 用例 | datasource id | HTTP / 返回状态 | checks | 回读状态 |
| --- | --- | --- | --- | --- |
| 错误凭据 | `722f7521-93d8-459c-b3eb-450547c09aa2` | 200 / `unverified` | 仅 `connect: fail`，`detail.error_code=SMQ-DS-002`，note `Datasource authentication failed` | `verification_status=unverified`、`verified_at=null`、`status=failed`、`query_available=false` |
| 不可达主机（127.0.0.1:19030） | `908b88d1-7c0f-4b7d-8f7f-8c44e7b02263` | 200 / `unverified` | 仅 `connect: fail`，`detail.error_code=SMQ-DS-001`，note `Datasource connection failed` | `unverified`、`verified_at=null`、`status=failed`、`query_available=false` |
| 有写权限账号（缺只读授权） | `9dbab945-76dc-402e-8953-95b6eb35b3ad` | 200 / `unverified` | `connect: pass`；`probe: fail`，`detail.error_code=SMQ-DS-005`，note `Read-only probe did not observe the expected guarantees` | `unverified`、`verified_at=null`、`status=ok`、`query_available=false` |

- `connect` 不再误报：错误凭据/不可达在 `connect` 即 fail（F2 真实 `acquire + SELECT 1`），不会产生后续 `probe`/`select_1`。
- 可写账号负向写探测：`CREATE TABLE smq_qa.smq_probe_ro_<hex> (x TINYINT)` 意外成功后立即 `DROP TABLE` 并判 fail；复测后容器 `SHOW TABLES` 仅 `orders`，无探针表残留。
- 三者均写入 `status=denied` 的 `datasource.verify` 审计（`failed_keys=["connect"]`、`["connect"]`、`["probe"]`），未升 `verified`、`verified_at=null`。

### 4.2 成功 verify 后的幂等/并发

- 顺序连续 2 次 verify：均 HTTP 200、`verified`、`failed_keys=[]`、6 项全 pass、`verified_at` 非空并刷新；
- 并发 5 次 verify：5/5 HTTP 200、`verified`、`failed_keys=[]`、`verified_at` 非空；无 5xx/状态抖动；
- 最终回读：`verified`、`verified_at=2027-01-02T08:08:48.717033Z`、`status=ok`、`query_available=true`；
- 审计累计（截至全部验证）：`datasource.verify` 的 `success=8`（初始 1 + 顺序 2 + 并发 5）、`denied=3`（3 个负向用例）；`release.activated success=1`。

---

## 5. Doris 方言矩阵（`execute_guarded_sql` → 真实 4.1.5 执行）

脚本：`%TEMP%\smq_qa_logs_415b\dialect_matrix.py`（结果见 `dialect_matrix.json`、`bind_matrix.json`）。全部经真实 sqlglot Doris guard 校验/重写并交给真实 `DorisAdapter` 执行。

### 5.1 上一轮 FAIL 的 5 类函数（全部 PASS）

| 函数 | 输入 SQL 摘要 | guard 后 SQL 摘要 | 真实结果 |
| --- | --- | --- | --- |
| `DATE_FORMAT` | `SELECT DATE_FORMAT(order_date,'%Y-%m') ... WHERE order_date >= '2026-01-10' GROUP BY ...` | `SELECT DATE_FORMAT(\`order_date\`, '%Y-%m') AS \`ym\`, SUM(\`amount\`) ... GROUP BY DATE_FORMAT(\`order_date\`, '%Y-%m') ... LIMIT 200 OFFSET 0` | 1 行：`ym=2026-01`, `total_amount=250800.00` |
| `DATE_TRUNC` | `SELECT DATE_TRUNC(order_date,'month')` | `SELECT DATE_TRUNC(\`order_date\`, 'MONTH') ... LIMIT 1 OFFSET 0` | 1 行：`2026-01-01` |
| `YEAR/MONTH/DAY` | `SELECT YEAR(order_date), MONTH(order_date), DAY(order_date)` | `SELECT YEAR(\`order_date\`) AS \`y\`, MONTH(...) AS \`m\`, DAY(...) AS \`d\` ...` | 1 行：`2026 / 1 / 1` |
| `DATE_ADD` / `DATE_SUB` | `DATE_ADD(order_date, INTERVAL 1 DAY)` / `DATE_SUB(order_date, INTERVAL 1 DAY)` | 渲染保留 interval/unit：`DATE_ADD(\`order_date\`, INTERVAL '1' DAY)` / `DATE_SUB(...)` | 1 行：`2026-01-02` / `2025-12-31` |
| `DATEDIFF` | `SELECT DATEDIFF('2026-02-01', order_date)` | `SELECT DATEDIFF('2026-02-01', \`order_date\`) ...` | 1 行：`31` |
| `CURRENT_DATE` | `SELECT CURRENT_DATE AS d FROM orders` | `SELECT CURRENT_DATE() AS \`d\` ...` | 1 行：`2027-01-02` |

### 5.2 上一轮 PASS 项回归（全部 PASS，26/26 非绑定查询通过）

`COUNT(*)`、`GROUP BY/SUM/ORDER BY`（3 行，各 2000）、`CAST DECIMAL(10,2)/ROUND`、CTE、`UNION ALL`、子查询、`IF/COALESCE`、默认 `LIMIT 200`、`LIMIT 9999` 钳制为 5000、`LIKE/IN`、`EXTRACT`、`SUBSTRING/SUBSTR`、`CONCAT/CONCAT_WS`、`ABS/LOWER/UPPER`、`CASE/BETWEEN`、`IS NOT NULL`、`GROUP_CONCAT`、`COUNT(DISTINCT)`（3）、`SUM/AVG` 均真实执行成功。

### 5.3 行级过滤与 `%` 字面 LIKE + 绑定参数（F4，全部 PASS）

| 用例 | guard 后 SQL（节选） | params | 真实结果 |
| --- | --- | --- | --- |
| 行过滤 `orders.city`（principal=`beijing`） | ``... WHERE (`orders`.`city` = ?) LIMIT 200 OFFSET 0`` | `["beijing"]` | `[{"c":2000}]` |
| 行过滤 + `LIKE 'bei%'` | ``... WHERE ((`city` LIKE 'bei%') AND (`orders`.`city` = ?)) ...`` | `["beijing"]` | `[{"c":2000}]` |
| 行过滤 + `LIKE 'b%'` | ``... WHERE ((`city` LIKE 'b%') AND (`orders`.`city` = ?)) ...`` | `["beijing"]` | `[{"c":2000}]` |
| 行过滤 + `LIKE 'shen___n'` | ``... LIKE 'shen___n' AND city = ?`` | `["shenzhen"]` | `[{"c":2000}]` |
| 行过滤不匹配（principal=`nowhere`） | 同上 | `["nowhere"]` | `[{"c":0}]` |
| 适配器直测 `LIKE 'bei%' AND city = ?` | — | `("beijing",)` | `[{"c":2000}]` |
| 适配器直测 `LIKE 'shangha_' AND city = ?` | — | `("shanghai",)` | `[{"c":2000}]` |
| 适配器直测 `order_id % 2 = ?`（字面 `%` 运算符） | — | `(1,)` | `[{"c":5}]` |
| 适配器直测无参数 `LIKE 'b%'` | — | `()` | `[{"c":2000}]` |
| 适配器直测含转义引号与 `%` 字符串 + 绑定参数 | — | `("beijing",)` | `[{"c":2000}]` |

说明：`?` → aiomysql `%s` 及字面 `%` → `%%` 转换（`app/datasources/doris.py:67-126,337`）真实生效；上一轮的 `TypeError` 不再出现。

### 5.4 恶意/非法 SQL 拒绝与超时（SMQ-DP-003/006）

| 用例 | 结果 |
| --- | --- |
| `DROP TABLE orders` | 拒绝 `SMQ-DP-003 rule=select_only` |
| `INSERT INTO orders ...` | 拒绝 `SMQ-DP-003 rule=select_only` |
| `UPDATE orders ...` | 拒绝 `SMQ-DP-003 rule=select_only` |
| `DELETE FROM orders ...` | 拒绝 `SMQ-DP-003 rule=select_only` |
| `SELECT x FROM nope` | 拒绝 `SMQ-DP-006 rule=table_not_allowed` |
| `SELECT * FROM smq_qa.orders` | 拒绝 `SMQ-DP-006 rule=cross_schema` |
| `SELECT nope_col FROM orders` | 拒绝 `SMQ-DP-006 rule=column_not_allowed` |
| `SELECT 1; DROP TABLE orders` | 拒绝 `SMQ-DP-003 rule=single_statement` |
| caller params + 行过滤同时存在 | 拒绝 `SMQ-DP-003 rule=parameter_conflict`（按设计） |
| `statement_timeout_seconds=1e-9` | `SMQ-DS-003`，`details.reason=statement_timeout` |

---

## 6. 完整 HTTP SSE 问数（真实 HTTP + 真实 orchestrator + 真实 LLM + 已 verified Doris）

### 6.1 语义模型与 release

| 对象 | id / 值 |
| --- | --- |
| 语义模型 `qa_doris415_model`（`dialect=doris`，datasource=`e7b09b16-...`） | `00e0e152-1fd4-430b-9d34-0089e412a73c`（创建 HTTP 201） |
| 表 `orders`（业务名「订单」） | `ffc70825-3008-4fbd-b134-238584353c72` |
| 列 | `order_id` `6388fe87-...`、`city` `ab10da9a-...`（业务名「城市」）、`amount` `338de625-...`、`order_date` `e5185084-...` |
| 指标 `order_count`（名称「订单量」，count，维度 `city`） | `58c242b8-841c-468b-b25f-5d65c71b1523` |
| Prompt 模板 `sql` v1 | `23a365da-a36f-4a15-a2b4-c40068b96861` |
| Release v1 | release 记录 id `133f59a0-9576-4575-879e-280508e40012`；`release_id=1d073e10-9e22-4347-a9c2-26a0a43e9939`；version 1 |
| Publish | HTTP 200，`status=published`，`warnings=[]`，gate_1–gate_5 全 pass（`gate_2 datasource_readonly_probe` 无 warning）；快照中 `datasources[0].verification_status=verified`、`dialect=doris`，无 `secret_ref` |

### 6.2 完整 SSE 回合

- 请求：`POST http://127.0.0.1:18012/api/v1/query/sessions` → 201 `session_id=4a0dda75-29e4-4712-8a69-3ad40d8458a2`、`release_id=1d073e10-9e22-4347-a9c2-26a0a43e9939`；随后 `POST /api/v1/query/sessions/{sid}/turns`，`{"question":"各城市的订单量是多少"}`。
- 响应：**HTTP 200**，`Content-Type: text/event-stream; charset=utf-8`，总耗时约 1.1s。
- 事件序列（seq 0–7）：`accepted → intent → semantic_hits → sql_draft → sql_checked → rows_preview → chart_spec → done`。
- 关键事件：
  - `sql_draft`：``SELECT `city`, COUNT(`order_id`) AS `order_count` FROM `orders` GROUP BY `city` LIMIT 200``（`dialect: doris`）
  - `sql_checked`：``SELECT `city`, COUNT(`order_id`) AS `order_count` FROM `orders` GROUP BY `city` LIMIT 200 OFFSET 0``（`applied_policies=[]`、`warnings=[]`）
  - `rows_preview`：columns `city:string, order_count:integer`；rows `[["beijing",2000],["shanghai",2000],["shenzhen",2000]]`；`row_count=3`、`truncated=false`
  - `chart_spec`：`bar`，x=`city`，y=`order_count`，series `[2000,2000,2000]`
  - `done`：`latency_ms=1063`；usage 真实调用：`sql` 角色 1 次，input 882 tokens / output 161 tokens / 1.0s（`intent/plan/format` 为确定性角色 0 次）
- 数据库落库：`dp_query_turn` 中该 turn `4194a55c-9434-4b1e-9e55-4c4b17bcc9c1` 状态 `done`（`prompt_tokens=882`、`completion_tokens=161`）；`dp_query_sql` 中 `dialect=doris`、`draft_sql`/`rewritten_sql` 同上、`status=ok`、`row_count=3`、`duration_ms=30`。另一次同问法回合（`cb92a548-...`）同样 `done`、`row_count=3`、882/147 tokens。
- 手写等价 SQL 对容器 Doris 4.1.5 执行（`smq_ro`）：`SELECT city, COUNT(order_id) AS order_count FROM orders GROUP BY city` → 3 行 `beijing 2000 / shanghai 2000 / shenzhen 2000`，**行数与结果一致**；`SELECT COUNT(*) FROM orders` = 6000。

> 过程说明：首次发起 SSE 时未给后端注入 `USE_LITELLM_PROXY=true`，LiteLLM SDK 因 `model="sql"` 无 provider 前缀报 `LLM Provider NOT provided` 并产生一条 `SMQ-COMMON-500` 失败回合（`dp_query_turn 92f38607-...`、`dp_query_sql status=failed`）；注入 demo `.env` 中的 `USE_LITELLM_PROXY=true` 后真实 LLM 路径正常。该环境变量未在仓库文档/部署清单中出现（见 §9.3）。

---

## 7. `ALLOWED_RUN_SELECT_CALLERS` 与探针安全评审

- 白名单已按 F6 细化到 `file:function`（`tests/test_sqlguard.py:508-520`）：
  - `sqlguard/execute.py:execute_guarded_sql`（受控执行边）；
  - `services/datasources.py:_run_verify_checks`（仅 verify 固定探测）。
- AST 测试 `test_no_sql_execution_bypasses_the_guard`（`tests/test_sqlguard.py:523-547`）同时约束 `run_select` 定义仅出现在 `datasources/base.py`、`datasources/pg.py`、`datasources/doris.py`、`sqlguard/execute.py`，并要求 `execute.py` 中 `guard_sql(` 位于 `run_select(` 之前。
- 对 `app/` 静态检索确认 `run_select` 实际调用点只有：`sqlguard/execute.py:151,163`、`services/datasources.py:391`；无其他绕过。
- `services/datasources.py:391`：`adapter.run_select(row_limit_probe_sql(dialect, cap), row_limit=cap + 1)`，SQL 为 `row_limit_probe_sql`（`base.py:100-110`）的固定字面量 `SELECT number AS n FROM numbers("number" = "5001")`，`cap` 取自服务端 `settings.datasource_row_limit_max=5000`，无用户输入/参数；仅 `POST /{id}/verify`（`datasource:write`）可触发；`run_select` 经 `clamp_row_limit` 钳制为 5000。风险：**低，无绕过注入面**。
- F1 负向写探测 `app/datasources/doris.py:257-277`：固定模板 `CREATE TABLE {db}.{table} (x TINYINT)`，`table=smq_probe_ro_<token_hex(4)>` 随机，`db` 来自数据源配置 `database_name`；仅只读账号被权限拒绝（`_is_readonly_rejection`，`doris.py:129-134`）才 pass，意外成功立即 `DROP TABLE` 并 fail。该 SQL 属适配器内部的固定探测，不经 guard 是有意设计，需 `datasource:write` 才能配置数据源。残余风险（低）：`db` 标识符未加引号/未做标识符格式校验即拼入 DDL，建议加引号或白名单校验（见 §9.4）。
- `SHOW GRANTS` 解析（`doris.py:137-153,244-255`）：`cursor.fetchone()` 仅读取首行并按 `[;:,]` 拆分取 `*_priv`，仅允许 `select_priv/usage_priv`；若未来出现多行授权，负向写探测仍作为第二道防线。本次 `smq_ro` 单行解析正确，`smq_rw` 被识别（`probe` fail）。
- 超时：verify 整体 `asyncio.timeout`（默认 30s，已实测超时 check）与 Doris 会话 `SET query_timeout = 5` 均已加。

---

## 8. 权限、租户隔离抽验

| 用例 | 请求 | 实际结果 |
| --- | --- | --- |
| 只读用户 `qa_reader@example.com`（仅 `datasource:read`）列出数据源 | `GET /api/v1/admin/datasources` | 200，`total=4` |
| 只读用户调用 verify | `POST /{main}/verify` | **403** `SMQ-RBAC-001`，`details.required_permission=datasource:write` |
| 只读用户调用 test | `POST /{main}/test` | **403** `SMQ-RBAC-001`，`details.required_permission=datasource:test` |
| 未认证调用 verify | 无 Authorization | **401** `SMQ-AUTH-002`（Missing bearer token） |
| 租户 B（`qa_tenant_b`，`boss_b@example.com`）读租户 A 数据源 | `GET /{main}` | **404** `SMQ-CP-001 datasource_not_found` |
| 租户 B 对租户 A 数据源调用 verify | `POST /{main}/verify` | **404** `SMQ-CP-001 datasource_not_found` |
| 租户 B 列出数据源 | `GET /datasources?limit=200` | 200，`total=0` |
| 只读用户携带 `X-Tenant-Id` 头 | `GET /datasources` + `X-Tenant-Id: 00000000-...` | 200，`total=4`（租户判定不受该头影响） |

---

## 9. 本次发现的缺陷与遗留观察（未修改生产代码）

### 9.1 [中][回归] `POST /api/v1/admin/datasources[/{id}]/test` 成功路径 HTTP 500（F1 引入）

- 位置：`smart-query/backend/app/admin/api/v1/datasources.py:37-44`（`_probe_response`）；`smart-query/backend/app/schemas/datasources.py:110-113`（`ProbeDetails.tx_readonly: bool`）；`smart-query/backend/app/datasources/base.py:52-62`（`ReadonlyProbe.as_dict()` 在 `tx_readonly=None` 时仍输出 `"tx_readonly": None`）；`smart-query/backend/app/datasources/doris.py:296-301`（Doris 只回填 `grants_ok`，`tx_readonly` 为 None）。
- 复现：对已 verified 的只读 Doris 数据源（`e7b09b16-...`）调用 `POST /api/v1/admin/datasources/{id}/test`，或 `POST /api/v1/admin/datasources/test`（未保存目标）→ **HTTP 500 `SMQ-COMMON-500`**，admin 日志 `pydantic_core.ValidationError: 1 validation error for ProbeDetails / tx_readonly / Input should be a valid boolean [input_value=None]`。
- 期望：成功探测返回 200 + `ProbeResponse`（`tx_readonly` 可为可空/按方言省略，或附 `grants_ok`）。实际：响应序列化抛错变为 500。
- 副作用：已保存数据源的 `POST /{id}/test` 在响应序列化前已提交 `status=ok`、`last_tested_at`（`verification_status` 仍保持 `verified`），即「状态已写但响应 500」。
- 说明：该端点不在本次必做签字项（verify 五项、负向、方言、SSE、权限/隔离）内，但属于 PR #14 F1 改动引入的回归，建议架构侧修复（将 `tx_readonly` 改为 `bool | None` 或让 Doris `as_dict()` 仅输出适用字段）并补 `/test` 成功路径用例后回归。

### 9.2 [低][既有] `execute_guarded_sql` 调用方绑定参数与自身 `?` 占位冲突

- 位置：`smart-query/backend/app/sqlguard/execute.py:140-144` 与 `app/sqlguard/ir.py:384-391`。
- 现象：`guard_sql("... WHERE city = ?", "doris", snapshot无行过滤, principal, allow_parameters=True)` 返回 `params=[None]`；`execute_guarded_sql(..., params=("beijing",))` 命中 `caller_params and guarded.params` → 抛 `SMQ-DP-003 details={rule: parameter_conflict, reason: row_filters_present}`（即使并无行过滤）。
- 该行为在基线 3877df6 已存在；应用内无调用方走 `execute_guarded_sql(params=...)`（生产绑定路径是行过滤参数，已实测通过），不影响本次必做项。建议后续修正为仅当行过滤实际追加参数时才判冲突。

### 9.3 [低][文档/配置] 真实 LLM 经 LiteLLM SDK 需要 `USE_LITELLM_PROXY=true`，仓库未记录

- 位置：`smart-query/backend/app/query/llm.py:69-84`（`litellm.acompletion(model=role, api_base=..., api_key=...)`，`model` 为裸角色别名）；仓库 `README.md`、`.env.example`、`deploy/k8s/configmap.yaml`、`deploy/docker-compose.full.yml` 均未出现 `USE_LITELLM_PROXY`。
- 现象：仅配置 `SMQ_LITELLM_API_BASE/API_KEY` 时，LiteLLM 1.115.1 SDK 报 `BadRequestError: LLM Provider NOT provided ... model=sql`，orchestrator 收敛为 `SMQ-COMMON-500`；注入 `USE_LITELLM_PROXY=true`（demo `.env` 中已有）后真实调用成功。
- 建议：在部署配置/README 中显式要求该环境变量，或让客户端使用 `openai/<role>`/`custom_llm_provider` 形式，并让 live smoke 测试覆盖。

### 9.4 [低][安全残余] `_probe_write` 中数据库名未加引号/未校验

- 位置：`smart-query/backend/app/datasources/doris.py:258-260`（`create_sql = f"CREATE TABLE {db}.{table} (x TINYINT)"`，`table` 为随机 hex，`db=target.database_name`）。
- 仅 `datasource:write` 可配置 `database_name`，且失败探针在只读账号下被权限拒绝、成功时立即 DROP；但建议对 `db` 做标识符引号/合法字符校验，避免特殊字符配置引发非预期 DDL 解析错误。低风险。

### 9.5 [低][可观测性] verify 失败时单项 check 诊断信息较粗

- 位置：`smart-query/backend/app/datasources/doris.py:302-313` 抛出 `DatasourceProbeError`（含 `probe`/`reasons` 详情），但 `app/services/datasources.py:385-387` 只写入 `check.detail={"error_code":"SMQ-DS-005"}`，`write_rejected`/`read_only_auth` 单项 check 与 `reasons`（如 `grant_denied:*`、`account_is_writable`）未在 verify 响应/审计 detail 中展示。
- 行为判定正确（可写账号保持 `unverified`、`verified_at=null`），仅影响排障可读性。

---

## 10. 可复现步骤摘要

1. 复用已运行的 `smq-doris-415`（4.1.5，6000 行 `smq_qa.orders`、只读 `smq_ro`）；如需负向「可写账号」用例，新建 `smq_rw` 并授予 `SELECT_PRIV, CREATE_PRIV, DROP_PRIV ON smq_qa.*`。
2. 启动隔离栈：`smq-415b-pg`（宿主 5435，`POSTGRES_USER/PASSWORD/DB=smq`）、`smq-415b-redis`（宿主 6382）；在 worktree 的 `smart-query/backend` 执行 `uv sync --offline` 与 `SMQ_DATABASE_URL=postgresql+asyncpg://smq:smq@localhost:5435/smq alembic upgrade head`。
3. 用 `%TEMP%\smq-litellm.local.yaml` 启动本地 LiteLLM（4000，注入 `%TEMP%` 下 demo `.env` 的 `SMQ_LITELLM_UPSTREAM_KEY`/`SMQ_LITELLM_API_KEY`）；注入后端环境（DB 5435、Redis 6382、`SMQ_LITELLM_API_BASE=http://127.0.0.1:4000`、`SMQ_LITELLM_API_KEY`、`USE_LITELLM_PROXY=true`、`SMQ_TURN_GENERATOR=agentscope`），启动 admin-svc 18011 与 query-svc 18012，检查 `/healthz`。
4. 注册 §2 四个数据源；对主数据源 `POST /{id}/verify` 观察 6 项 pass、`verified`、`verified_at`；对三个负向数据源 verify 观察 `unverified`/`verified_at=null`、`connect` fail（SMQ-DS-002/001）与可写账号 `probe` fail（SMQ-DS-005）。
5. 顺序 2 次 + 并发 5 次 verify 验证幂等；查询 `dp_audit_query_log` 核对 `success`/`denied` 审计且无凭据；用只读用户/未认证/租户 B 验证 403/401/404。
6. 在 worktree backend 运行 `%TEMP%\smq_qa_logs_415b\dialect_matrix.py` 与 `bind_matrix.py`（真实 guard + 真实 DorisAdapter），核对 5 类日期函数、回归、行过滤/LIKE `%` 绑定、恶意 SQL 拒绝、超时。
7. 通过 admin API 创建 `dialect=doris` 语义模型/表/列/指标/prompt 并 publish release；经 query-svc 创建 session 并发起 turn，读取完整 SSE 至 `done`，与容器手写等价 SQL 比对。

临时脚本与脱敏证据位于 `%TEMP%\smq_qa_logs_415b\`；secret 文件保持在 `%TEMP%\smq_qa_secret\`（不入报告与 git）。

---

## 11. 验收签署

| 验收条件 | 结果 |
| --- | --- |
| 正向 verify（真实 4.1.5 + `smq_ro`）：建连、SELECT 1、写拒绝、授权面、LIMIT 截断、错误码映射全过 → `verified` + `verified_at` 非空 | **通过**（6/6 pass，`verified_at=2027-01-02T08:08:17.929880Z`） |
| 审计含 `status=success` 且无凭据明文 | **通过**（`f7842e60-...`，`detail` 与日志无凭据） |
| 负向用例（错误凭据/不可达/可写账号）不得置 verified，`connect` 不误报 | **通过**（均 `unverified`、`verified_at=null`；connect fail SMQ-DS-002/001；可写账号 probe fail SMQ-DS-005） |
| 成功 verify 后幂等/并发 | **通过**（顺序 2 + 并发 5 均 `verified`、`failed_keys=[]`） |
| Doris 方言矩阵：5 类原 FAIL 函数 + 行级过滤/LIKE `%` 绑定参数真实执行 | **通过**（见 §5，全部真实执行成功） |
| 回归 PASS 列表与恶意 SQL（写操作/未知表/跨 schema）仍被拒 | **通过**（SMQ-DP-003/006，无绕过） |
| 完整 HTTP SSE 问数（真实 LLM、无桩）到 `done`，与手写 SQL 一致 | **通过**（8 事件至 `done`，3 行 2000/2000/2000 与手写 SQL 一致） |
| RBAC / 租户隔离 / `ALLOWED_RUN_SELECT_CALLERS` 评审 / timeout | **通过**（403/401/404；白名单 file:function，无绕过；verify 整体 timeout + 会话 query_timeout 已加） |
| 无阻断级缺陷 | **必做项无阻断**；附带发现 `/test` 成功路径 500 回归（§9.1）、既有参数冲突（§9.2）、`USE_LITELLM_PROXY` 文档缺失（§9.3）、`_probe_write` 标识符引号（§9.4） |

**最终签署：已验证（针对本次全部必做验收项）。** 上一轮 5 个阻断项全部关闭。需架构侧跟进（不改变本次必做项签字，但建议发布前处理）：§9.1 `POST /datasources[/{id}]/test` 成功路径 500 回归（`api/v1/datasources.py:42` + `schemas/datasources.py:110-113`），以及 §9.2–§9.4 的低风险项。

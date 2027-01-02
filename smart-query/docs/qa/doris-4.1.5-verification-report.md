# Doris 4.1.5 独立 QA 验证报告（PR #12 / main `3877df6`）

- 日期：2027-01-02
- 验证分支/worktree：`z00839442/smq-doris-415-qa`（worktree 路径 `D:/tmp/orca/workspaces/orca_workspace/smq-doris-415-qa`，基线为 `origin/main` = `3877df6`）
- 被验证 PR：#12 `feat(doris): datasource verification API and Doris dialect support (D2-D6)`
- 验证范围：真实 Doris 4.1.5 all-in-one 容器 + smart-query 后端（admin-svc / query-svc）+ 独立直接调用与 API 调用交叉核对
- **结论：未验证（NO-GO）**。五冒烟未全部通过，verify API 在真实 4.1.5 上永远无法升为 `verified`；另有 Doris 方言与参数绑定缺陷。未修改任何生产代码，未修复缺陷。

---

## 1. 环境与真实执行声明

| 项目 | 结果 |
| --- | --- |
| 容器运行时 | Podman 5.7.1（WSL VM `podman-machine-default`，实际内存约 47 GiB；`podman machine set --memory` 对 WSL 不支持，未改变内存） |
| Doris 镜像 | `docker.io/apache/doris:all-in-one-4.1.5` |
| 镜像 Id | `aad707ae51e538178d5f74a16e53ddd618429a2b1a7746215ecf3fa48c09d09e` |
| RepoDigests | `docker.io/apache/doris@sha256:50b67409cd81501c75004f035f265bd8e5d2696d1c26e94f6bd5cd3d5dd8bf68`；`docker.io/apache/doris@sha256:7c9c0348...`（第二条为索引清单摘要） |
| 容器名/ID | `smq-doris-415` / `14f46c60977a627b3e4945511a40aae7e3a702e8bed61fea48d59d6f5a35073` |
| 启动方式 | `podman run -d --name smq-doris-415 --privileged --pids-limit=65536 --ulimit nofile=65536:65536 -p 8030:8030 -p 9030:9030 -p 8040:8040 -e http_proxy= -e https_proxy= -e HTTP_PROXY= -e HTTPS_PROXY= -e all_proxy= -e ALL_PROXY= docker.io/apache/doris:all-in-one-4.1.5`（默认 `DORIS_ROLE=all`、`DEPLOY_MODE=local`） |
| 启动踩坑（真实错误） | 1) 不清空代理环境变量时 FE 启动失败：`env 'http_proxy' = 'http://proxysg.huawei.com:8080', need unset it using 'unset http_proxy'`；2) 默认容器 PidsLimit=2048 时 BE 报 `Could not create thread. (error 11) Resource temporarily unavailable` 退出。清空代理并加 `--pids-limit=65536` 后 FE/BE 就绪。 |
| 就绪证据 | FE HTTP 8030 健康检查 200；`SHOW BACKENDS` 中 `online_backend_num:1`、`Alive: true`；FE/BE 日志均出现 ready |
| 容器版本探测 | SQL `SELECT VERSION()` 返回 `5.7.99`（MySQL 协议兼容号）；`SHOW FRONTENDS` / `SHOW BACKENDS` 的 `Version` 字段为 `doris-4.1.5-release-917b20be838`，确认真实 4.1.5 |
| 测试库/表/数据 | 库 `smq_qa`，表 `orders(order_id INT, city VARCHAR(32), amount DECIMAL(10,2), order_date DATE)`，共 6000 行（`beijing`/`shanghai`/`shenzhen` 各 2000 行） |
| 只读账号 | 通过 `GRANT SELECT_PRIV ON smq_qa.* TO 'smq_ro'@'%'` 创建（Doris 4.1.5 不支持 `GRANT SELECT ON ...`，会报语法错误）。凭据随机生成，仅保存在临时 JSON 文件，通过 `k8s-file:` secret_ref 注入；密码未写入本报告、日志或 git。 |
| smart-query 后端 | 真实代码 `3877df6`，`uv sync` 后运行；admin-svc 端口 18001、query-svc 端口 18002；专用 PostgreSQL `smq-d415-pg`（5434，库 `smq_qa`，Alembic head `202701010900`）、Redis `smq-d415-redis`（6381）。两侧 `/healthz` 均返回 `status: ok`、db/redis ok。 |
| LLM 真实性 | 真实 LLM 不可用。仓库支持的 `SMQ_TURN_GENERATOR=agentscope` 路径使用真实 orchestrator，但 LLM 客户端在验证中用桩（固定返回 SQL 文本）。第 6 节 Q&A 证据明确区分：**桩 LLM + 进程内绕过 availability gate**，不计入完整 HTTP SSE 验收。 |

> 未使用 mock 冒充 Doris 实测：所有容器探针、SQL 执行、超时、权限与审计均为真实进程/真实 Doris 4.1.5。仅 Q&A 的 LLM 文本生成是仓库预留的 `LlmClient` 缝替换为桩，且已如实标注。

---

## 2. 数据源注册（secret_ref）

- 通过 admin API `POST /api/v1/admin/datasources` 注册，HTTP **201**。
- datasource id：`dc13f04e-94ab-4e52-8e79-c666f865ba4a`；code：`doris_qa_415`；dialect：`doris`；host/port/db：`127.0.0.1:9030/smq_qa`；user：`smq_ro`；`secret_ref: k8s-file:<TEMP>/smq_qa_secret/doris_ro.json`。
- 响应摘要：无 `password` 字段、无明文秘密；返回 `verification_status: unverified`、`query_available: false`、`unavailable_reason: datasource_unverified`。
- 列表接口与 admin 日志检索均未出现密码/密钥文件内容。
- `POST /api/v1/admin/datasources/{id}/test` 实测返回 HTTP **502**、`code: SMQ-DS-001`（details: `dialect: doris, mysql_code: 1105`），未改变 `verification_status`（仍 `unverified`）。

---

## 3. 五冒烟实测结果（`POST /api/v1/admin/datasources/{id}/verify`）

### 3.1 API 实际返回

`POST /api/v1/admin/datasources/dc13f04e-94ab-4e52-8e79-c666f865ba4a/verify`（带 `datasource:write` 权限）：

- HTTP **200**
- `verification_status: "unverified"`
- `verified_at: null`
- `failed_keys: ["probe"]`
- `checks`（仅 2 项，因 probe 失败提前返回）：
  1. `{"key":"connect","label":"建连","status":"pass"}`
  2. `{"key":"probe","label":"只读探测","status":"fail","detail":{"error_code":"SMQ-DS-001"},"note":"Datasource connection failed"}`

`select_1`、`write_rejected`、`readonly_transaction`、`row_limit_truncation`、`error_code_mapping` 均未产出。

### 3.2 直接调用 `DorisAdapter` 与 API 交叉核对

| 冒烟项 | API 结果 | 真实目标直接调用结果 | 判定 |
| --- | --- | --- | --- |
| a 建连 | `connect: pass` | `create_pool(minsize=0)` 为惰性连接，真正建连发生在 probe；错误凭据/不可达时 `connect` 也误报 pass（见 §5.4） | **FAIL**（连接检查误报，不是真实建连） |
| b `SELECT 1` | 未产出 `select_1`（probe 语法错误提前失败） | `adapter.run_select("SELECT 1", row_limit=5001)` 返回 1 行、`truncated=false`（独立可执行） | **FAIL**（verify 链路未走到） |
| c 写被拒 / 只读事务 | `probe: fail` `SMQ-DS-001` | `START TRANSACTION READ ONLY` 在 4.1.5 报语法错误 1105 → 整体 `SMQ-DS-001`；`CREATE TEMP TABLE` 也报 1105；`SET SESSION TRANSACTION READ ONLY` 被接受但 `@@tx_read_only` 仍为 0，且非 root 用户写入仍成功 | **FAIL** |
| d LIMIT/截断 | 未产出（且即便走到也会恒为 `skipped`，见 §5.3） | `run_select("SELECT order_id FROM orders ORDER BY order_id", row_limit=5000)` 返回 5000 行、`truncated=true`；`row_limit=10` 返回 10 行、`truncated=true`。但 verify 的 `row_limit_truncation` 用 `"SELECT 1"` 最多 1 行，永远触发不了 `row_count > cap or truncated` | **FAIL（API 侧恒 skipped；适配器独立截断能力 PASS）** |
| e 超时/错误映射 | 未产出（probe 失败提前返回）；但直接错误映射测试通过 | 真实超时：`execute_guarded_sql(..., statement_timeout_seconds=1e-9)` → `SMQ-DS-003`（`reason: statement_timeout`）；错误密码 → `SMQ-DS-002`；不可达 → `SMQ-DS-001`；Doris 1105 → `SMQ-DS-001`（带 `mysql_code:1105`）；orchestrator 将执行期异常收敛为最终 `SMQ-DP-005` 而非裸 500 | **PASS（错误映射/超时能力）；API verify 因提前返回未展示该项** |

**五冒烟未全部通过 → 按 ADR-0010 必须保持 `unverified`。实测确实保持 `unverified`、`verified_at=null`。**

---

## 4. 负向用例（不升 verified）

| 用例 | datasource id | verify HTTP / 状态 | 关键返回 | 结论 |
| --- | --- | --- | --- | --- |
| 错误凭据（`doris_qa_badcred`） | `59b7c338-0935-4c6d-9eda-ae42f8af5a25` | 200 / `unverified`，`verified_at=null` | `connect: pass`（误报），`probe: fail SMQ-DS-002` "Datasource authentication failed" | 未升 verified，符合预期；connect 误报为缺陷 |
| 不可达主机（`doris_qa_unreach`） | `1b9fcc11-d97a-469c-ba65-46936a92d1be` | 200 / `unverified`，`verified_at=null` | `connect: pass`（误报），`probe: fail SMQ-DS-001` | 未升 verified，符合预期；connect 误报为缺陷 |

另：`/test` 接口调用失败不会修改 `verification_status`（仍 `unverified`）。

---

## 5. 缺陷清单（未修复，仅报告）

### 5.1 [高] Doris 只读探测 SQL 与 4.1.5 不兼容，导致 verify 永远失败
- `smart-query/backend/app/datasources/doris.py:36`：`START TRANSACTION READ ONLY`，4.1.5 返回语法错误 `1105`（`no viable alternative`），被 `_translate`（`doris.py:53-66`）映射为 `SMQ-DS-001`，probe 直接失败。
- `smart-query/backend/app/datasources/doris.py:37`：`CREATE TEMP TABLE smq_probe_noop (id INT)`，4.1.5 返回语法错误 `1105`（`no viable alternative at input 'CREATE TEMP'`），必须使用 `CREATE TEMPORARY TABLE`。
- `smart-query/backend/app/datasources/doris.py:35,98-99`：`SET SESSION TRANSACTION READ ONLY` 在 4.1.5 被接受但 `@@tx_read_only` 保持 0，且非 root 用户写入仍成功；`SET tx_read_only=1` 也只改标志不阻止写入。原只读断言模型与 4.1.5 实际行为不符。
- `smart-query/backend/app/datasources/doris.py:40,43-50`：`_is_readonly_rejection` 只识别错误码 `1792` 或消息含 "read only"；Doris 4.1.5 对只读账号写操作的拒绝是权限错误（非 1792），不会被识别为 `write_rejected=true`。
- 复现：注册指向 4.1.5 的 Doris 数据源后调用 verify；或直接 `DorisAdapter.probe_readonly()`。期望：probe 完成只读校验；实际：`SMQ-DS-001`（`mysql_code: 1105`），verify 停在 `unverified`。

### 5.2 [高] `row_limit_truncation` 检查设计上永远无法通过
- `smart-query/backend/app/services/datasources.py:379-380`：用固定 SQL `"SELECT 1"` 搭配 `row_limit=cap + 1`（cap=5000）。
- `smart-query/backend/app/datasources/base.py:79-84`：`clamp_row_limit` 上限 5000，且 `SELECT 1` 恒返回 1 行；`services/datasources.py:381-395` 要求 `row_count > cap or truncated` 才 pass，否则 `skipped`。
- 又因 `_verification_status`（`services/datasources.py:408+`）要求所有 check 非 pass 即 unverified，**任何数据源都永远无法通过 verify 升为 verified**。
- 修复方向供架构侧参考（未改代码）：应使用能返回超过上限数据的有界查询（如固定表 `SELECT` 或按行上限+1 探测），或将该检查改为真正可执行并明确判定规则。

### 5.3 [高] Doris 参数占位符 `?` 与 aiomysql `%s` 不匹配，任何绑定参数（行过滤/参数化查询）直接 Python TypeError
- `smart-query/backend/app/sqlguard/ir.py:374-378`：非 pg 方言（含 doris）`placeholder()` 输出 `?`。
- `smart-query/backend/app/datasources/doris.py:188`：`cursor.execute(sql, params or None)` 交给 aiomysql，后者使用 `%s` pyformat。
- 实测：guard 渲染 `SELECT COUNT(*) FROM orders WHERE city = ?` + 参数 `("beijing",)` → 原始 `TypeError: not all arguments converted during string formatting`；`%s` 版本可正常返回 `[{'COUNT(*)': 2000}]`。
- 实测行过滤策略（`access_policy.row_filters` on `orders.city`）走 orchestrator 时异常被捕获，最终 SSE `error` 事件 `code: SMQ-DP-005`、`reason: execution_failed`，不会是裸 500，但查询不可用。
- 这是一个真实的 Doris 方言执行缺陷；按要求已停止修改生产代码并上报架构侧。

### 5.4 [中] `connect` 检查对错误凭据/不可达主机误报 pass
- `smart-query/backend/app/datasources/doris.py:74-92`：`connect()` 使用 `aiomysql.create_pool(minsize=self.settings.datasource_pool_min_size)`，`minsize=0` 时惰性建连，不实际建立连接即返回成功。
- 实测错误凭据与 127.0.0.1 不可达端口时 verify 的 `connect` 检查均为 `pass`，只有后续 probe 才失败。期望：建连检查应做一次真实 ping/validation；实际：误报 pass（`_run_verify_checks` `services/datasources.py:330-360` 依赖 `adapter.connect()` 即 pass）。

### 5.5 [中] sqlglot Doris 方言与 4.1.5 / validate 白名单不兼容
- `smart-query/backend/app/sqlguard/doris.py:388-407`：`_generic_function` 用 `node.sql_name().lower()` 作为函数名并只透传 `this`+`expressions`。
- `DATE_FORMAT(order_date,'%Y-%m')` → sqlglot 归一化为 `time_to_str` → `validate.py:450-458` 报 `SMQ-DP-006 function_not_allowed`（白名单含 `date_format`，但 `validate.py:69-202` 未含 `time_to_str`）。
- `DATE_TRUNC(...)` → `timestamp_trunc` 未在白名单 → `SMQ-DP-006`。
- `YEAR/MONTH/DAY(order_date)` → `ts_or_ds_to_date` 未在白名单 → `SMQ-DP-006`。
- `DATE_ADD/DATE_SUB/DATEDIFF` → `doris.py:388-407` 丢失 interval/unit 参数，写回（`dump()` 重新解析）报 `SMQ-DP-003 rule=writeback`：`Doris writeback failed: Required keyword: 'expression' missing for ... DateAdd/DateSub/DateDiff`。
- `CURRENT_DATE` → 被当作列（`doris.py:381` 分支位置/转换问题）→ `SMQ-DP-006 column_not_allowed`，尽管 `validate.py:547-559` 的列校验未放行。
- 复现：对真实 4.1.5 通过 `execute_guarded_sql` 执行上述 SQL。期望：合法 SELECT 外发执行成功；实际：在 guard/写回阶段被拒。已符合要求停止并上报。

### 5.6 [低] verify 缺少整体超时保护
- `smart-query/backend/app/services/datasources.py:414-481`：`verify_datasource` 直接 `await _run_verify_checks(...)`，没有类似 `test_datasource` 的 `asyncio.wait_for` 超时包装；`_run_verify_checks` 内 `adapter.run_select` 直接调用（`services/datasources.py:380`）也无 `asyncio.timeout`，只有 `execute_guarded_sql`（`sqlguard/execute.py:145-161`）才有 statement timeout。
- 影响：恶意或挂起的 Doris 端点可能长时间占用 verify 请求/连接（connect_timeout 只覆盖建连）。建议架构侧增加整体 verify 超时与语句超时。

---

## 6. Q&A 回合与 Doris 方言实测

### 6.1 语义模型与发布版本
- 语义模型：`qa_doris415_model`，id `4c4b0fe7-ef9b-4218-82c0-908e74990cd2`，`dialect=doris`；表 `orders` id `5f3ce371-b5dd-4849-b6df-ac4ff7f4f0ab`；指标 `order_count` id `6c42d25d-26b4-4a93-9801-c7c89e04ce7c`；prompt `sql` 模板 v1 id `efe3f323-cc46-49e8-a007-12244dd5a56f`。
- Release v1：id `7d2b3c82-9473-40d1-861c-66fcb73ab246`，release_id `5155a69c-5769-4c92-abab-6af4d6e13f82`，publish HTTP 200，门禁全过；warning gate_2：`"unverified Doris datasource accepted as mock probe result"`；快照中不含 secret_ref。
- Release v2（修改列中文业务名后，用于让中文问题命中维度）：id `9450a851-bde9-4bdf-b87c-c8a7c329118e`，release_id `020ad607-cbff-4a15-9835-d1a89e0845aa`，version 2，publish 200，同样 warning。

### 6.2 HTTP SSE 回合：被 availability gate 正确拦截（未完成真实 SSE 问答）
- 创建 session `63f81f56-3735-4827-8050-f4d9b5858960`，通过 HTTP 发起 turn：返回 **422** `SMQ-COMMON-422`，`details.reason: datasource_unverified`、`datasource_id: dc13f04e-...`、`dialect: doris`。
- 这是符合设计的门禁：未 verified 的 Doris 数据源禁止问答。因此**完整 HTTP SSE 端到端问答回合未验证**。

### 6.3 进程内 orchestrator 验证（桩 LLM，绕过门禁，明确非完整 SSE 验收）
- 为独立验证 sqlglot Doris 渲染 + 真实 Doris 执行 + 事件流，使用临时 QA harness（不修改生产代码）直接构造真实 snapshot/semantic tools/guard/真实 `DorisAdapter`/orchestrator，仅 LLM 经仓库预留的 `LlmClient` 缝替换为固定 SQL 桩（返回 `{"sql":"SELECT city, COUNT(*) AS order_count FROM orders GROUP BY city ORDER BY order_count DESC","dialect":"doris"}`），并绕过 availability gate（`DirectDorisProvider`）以观察真实执行。
- 事件序列：`accepted → intent → semantic_hits → sql_draft → sql_checked → rows_preview → chart_spec → done`
- 渲染后 SQL：`SELECT \`city\`, COUNT(*) AS \`order_count\` FROM \`orders\` GROUP BY \`city\` ORDER BY \`order_count\` DESC LIMIT 200 OFFSET 0`
- `rows_preview`：3 行 — `shenzhen 2000`、`shanghai 2000`、`beijing 2000`；`row_count=3`，`truncated=false`。
- 手工等价 SQL（直接对容器 Doris 4.1.5 执行 `SELECT city, COUNT(*) AS order_count FROM orders GROUP BY city ORDER BY order_count DESC`）：返回 3 行 — `shenzhen 2000`、`beijing 2000`、`shanghai 2000`。**行数与结果一致。**
- 带行过滤（`orders.city`）时事件流最终为 `error`：`code SMQ-DP-005`、`reason execution_failed`，根因见 §5.3 参数绑定缺陷；非裸 500。

### 6.4 sqlglot Doris 方言兼容性矩阵（真实 4.1.5 执行）
- PASS（guard 渲染 + 真实 Doris 4.1.5 执行成功）：
  `COUNT(*)`、`GROUP BY`/`SUM`/`ORDER BY`（结果 `shenzhen/shanghai/beijing 2000`，合计正确）、`CAST DECIMAL(10,2)`、`ROUND`、CTE、`UNION ALL`、子查询、`IF`/`COALESCE`、默认 `LIMIT 200`、`LIMIT 9999` 被钳制为 5000、`LIKE`/`IN`、`EXTRACT`、`SUBSTRING`/`SUBSTR`、`CONCAT`、`CONCAT_WS`、`ABS`、`LOWER`/`UPPER`、`CASE`、`BETWEEN`、`IS NOT NULL`、`GROUP_CONCAT`、`COUNT(DISTINCT)`、`SUM`/`AVG`。渲染使用反引号标识符与 `LIMIT n OFFSET 0`，真实执行无误。
- FAIL：见 §5.5（`DATE_FORMAT`、`DATE_TRUNC`、`YEAR/MONTH/DAY`、`DATE_ADD/DATE_SUB/DATEDIFF`、`CURRENT_DATE`）。
- 校验器对写操作/未知表/跨 schema 拒绝正确：`SMQ-DP-003 rule=select_only`、`SMQ-DP-006 table_not_allowed`、`SMQ-DP-006 cross_schema`。
- 实时超时：见 §3.2 e。

---

## 7. `ALLOWED_RUN_SELECT_CALLERS` 审查（`services/datasources.py`）

- 白名单位置：`smart-query/backend/tests/test_sqlguard.py:496-508`，包含 `sqlguard/execute.py`、`datasources/base.py`、`datasources/pg.py`、`datasources/doris.py`、`services/datasources.py`；配套 AST 扫描测试 `test_no_sql_execution_bypasses_the_guard`（`tests/test_sqlguard.py:518-531`）要求 `run_select` 定义仅出现在前三个适配器和执行器协议中、调用方仅出现在白名单文件且 `sqlguard/execute.py` 中 `guard_sql(` 位于 `run_select(` 之前。
- 本次对 `app/` 静态检索确认实际调用点只有：
  - `smart-query/backend/app/sqlguard/execute.py:151,163`（已先 `guard_sql` + `assert_select_only`）
  - `smart-query/backend/app/services/datasources.py:380`：`result = await adapter.run_select("SELECT 1", row_limit=cap + 1)`
- 风险评估：**当前无实际 SQL-guard 绕过风险**。`services/datasources.py:380` 执行的是固定字面量 `"SELECT 1"`，无用户输入、无参数、无表/列访问，仅由 `POST /admin/datasources/{id}/verify`（需 `datasource:write`）触发；`row_limit` 取自服务端 `settings.datasource_row_limit_max`（5000），不来自用户。即使绕过 guard 也不具备注入面。
- 残余治理风险（低）：
  1. 白名单是**文件级**而非调用点级：未来若有人在 `services/datasources.py` 新增其他 `run_select` 调用，AST 测试不会拦截。建议白名单粒度细化到 `(file, function, literal)` 或提供专用的固定探测方法。
  2. 该调用点正是 §5.2 有缺陷的 `row_limit_truncation` 检查，且未包 `asyncio.timeout`（§5.6）。
- 结论：**无高风险绕过**；但该白名单条目对应的检查本身不可用/恒 skipped，且缺少 timeout。

---

## 8. 审计、幂等/并发、权限与租户隔离抽查

### 8.1 审计与幂等/并发
- 对同一数据源连续调用 2 次 verify + 并发 5 次 verify：全部 HTTP 200，返回相同的 `unverified` / `failed_keys=["probe"]`；共产生 10 条 `datasource.verify` 审计（含先前调用），均为 `status=denied`、`verification_status=unverified`、`failed_keys=["probe"]`，`detail` 中无任何秘密内容（`has_secret=false`）。幂等性与并发一致性通过。
- 状态变更审计：verify 失败场景写 `denied` 审计；真实升 `verified` 路径因缺陷无法到达，其 `status=success` 审计分支未验证。
- `test` 接口不写 verify 审计/不改状态。

### 8.2 权限
- 只读用户 `qa_reader@example.com`（仅 `datasource:read`）：列表 200；`POST verify` → **403** `SMQ-RBAC-001`，`details.required_permission=datasource:write`；`POST test` → **403** `required_permission=datasource:test`。
- 未认证调用 verify → **401** `SMQ-AUTH-002`。
- 符合“verify 需要 `datasource:write`”。

### 8.3 租户隔离
- 租户 B（`qa_tenant_b`，用户 `boss_b@example.com` 超级管理员）：
  - GET 租户 A 数据源 → **404** `SMQ-CP-001 datasource_not_found`
  - POST verify 租户 A 数据源 → **404** `SMQ-CP-001`
  - 租户 B 数据源列表 total=0
- 携带 `X-Tenant-Id` 头不影响租户判定（只读用户仍只能访问本租户数据源，200）。隔离通过。

---

## 9. 可复现步骤摘要

1. 启动 Doris 4.1.5 容器（命令见 §1；确保清空代理变量、`--pids-limit=65536`）。
2. 用 root 连接 FE：创建库 `smq_qa`、表 `orders`、插入 6000 行（3 城市各 2000）；创建只读用户并 `GRANT SELECT_PRIV ON smq_qa.*`。凭据仅写入临时 secret 文件（`k8s-file:` 引用）。
3. 启动专用 PG/Redis，执行 Alembic upgrade head；用环境变量启动 admin-svc（18001）与 query-svc（18002），检查 `/healthz`。
4. `POST /api/v1/admin/datasources` 用 `secret_ref` 注册 Doris 数据源；`/test`；`POST /{id}/verify` 观察 `unverified` + `probe fail SMQ-DS-001`。
5. 用错误凭据/不可达主机重复注册与 verify 验证不升 verified；用只读用户/租户 B 用户验证 401/403/404；重复/并发 verify 检查审计与幂等。
6. 创建 dialect=doris 语义模型并发布 release；HTTP 发起 turn 预期 422 `datasource_unverified`；用进程内 QA harness（桩 LLM、真实 snapshot/guard/adapter）验证 `done` 事件与手工 SQL 行数一致；另对真实 Doris 执行方言/参数/超时矩阵。

临时脚本与日志位于本机临时目录（未入 git）：`<TEMP>/smq_qa_logs/`（适配器探针、方言矩阵、权限、release、orchestrator harness、错误路径脚本与脱敏 JSON/日志）；secret 文件位于 `<TEMP>/smq_qa_secret/`（未入报告与 git，请在收尾清理）。

---

## 10. 验收签署

| 验收条件 | 结果 |
| --- | --- |
| 五冒烟全部通过 | **否**（probe 语法不兼容失败；row_limit_truncation 恒 skipped；connect 误报；API 提前返回未产出 select_1/error_mapping） |
| 全部通过才 `verified` + `verified_at`；任一失败保持 `unverified` | **状态机行为符合**（实测保持 `unverified`、`verified_at=null`），但正路径无法达成 |
| 负向用例不升 verified | **通过**（错误凭据/不可达均 `unverified`、`verified_at=null`；但 connect 误报 pass） |
| Doris 方言 Q&A 真实可用 | **部分/未验证**：HTTP SSE 被 422 `datasource_unverified` 拦；进程内桩 LLM harness 可 `done` 且行数匹配（3=3），但 DATE_* 等函数与参数绑定存在真实缺陷 |
| 无高风险缺陷 | **否**（§5.1、§5.2、§5.3 为高） |
| 权限/隔离/审计/幂等 | **通过**（verify 需 `datasource:write`；跨租户 404；无凭据泄露；并发幂等；升 verified 的成功审计路径未验证） |

**最终签署：未验证（NO-GO）。** 阻断项：
1. Doris 4.1.5 只读探测 SQL 不兼容（`START TRANSACTION READ ONLY`、`CREATE TEMP TABLE` 语法错误；会话只读不生效/拒绝码未识别），verify 恒失败 `SMQ-DS-001`（`doris.py:35-50,124-170`）。
2. `row_limit_truncation` 恒 skipped，verify 永远无法升 `verified`（`services/datasources.py:379-395`、`base.py:79-84`）。
3. Doris `?` 占位符与 aiomysql `%s` 不匹配，参数化/行过滤必然 `TypeError`（`sqlguard/ir.py:374-378`、`datasources/doris.py:188`）。
4. sqlglot Doris 方言 `DATE_FORMAT/DATE_TRUNC/YEAR/MONTH/DAY/DATE_ADD/DATE_SUB/DATEDIFF/CURRENT_DATE` 不兼容（`sqlguard/doris.py:388-407`、`validate.py:69-202,450-458`）。
5. 真实 HTTP SSE 问答回合因数据源无法 verified 被门禁拦截；仅完成桩 LLM 进程内等价执行验证。

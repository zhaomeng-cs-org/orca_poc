# ADR-0011：Doris 4.1.5 只读判定、参数绑定与日期函数口径

- 状态：Accepted
- 日期：2027-01-02
- 相关：ADR-0010（数据源验证 API 与 Doris 启用口径）

## 背景

PR #12（ADR-0010）引入了 verify API，但 QA 在真实
`docker.io/apache/doris:all-in-one-4.1.5` 容器上复验为 **NO-GO**：只读探测与
建连在 4.1.5 上不兼容、行数截断检查恒 `skipped`、参数占位符不匹配、日期函数被
sqlglot 归一化后进不了白名单。这些是阻断验证与真实 SSE 问数回合的根因，需在
Doris 方言/适配器层按 4.1.5 实测行为定稿。

## 决策

### 只读保障来自账号授权，不依赖事务只读（F1）

4.1.5 下 `START TRANSACTION READ ONLY` 与 `CREATE TEMP TABLE` 都是 1105 语法错误，
`SET SESSION TRANSACTION READ ONLY` 被接受但 `@@tx_read_only` 不变且不阻止写。
因此 Doris 的只读由**账号授权**保证，`probe_readonly()` 采用两层确定性检查：

1. 授权面（主判据）：`SHOW GRANTS` 解析全部 `*_priv` 权限名，必须是纯只读集合
   （4.1.5 实测只读账号仅 `Select_priv` / `Usage_priv`）；出现任何写/管理权限
   （`Load_priv`/`Insert_priv`/`Create_priv`/`Admin_priv`/`Node_priv` 等）即 fail，
   并记录命中的权限名。
2. 负向写探测：执行固定、合法、不碰业务表的 `CREATE TABLE <db>.smq_probe_ro_<rand>(x TINYINT)`，
   只读账号必被拒（1105 + “Access denied / privilege”）；若意外成功立即 `DROP TABLE`
   清理并以 `account_is_writable` fail。

`_is_readonly_rejection` 只认“访问/权限被拒”文本（不再把 1105 语法错误判为只读拒绝）。

### 建连做真实校验（F2）

`aiomysql.create_pool(minsize=0)` 惰性，错误凭据/不可达会误报 `connect: pass`。
`connect()` 在建池后强制 `acquire` 并执行 `SELECT 1`（并设会话 `query_timeout`），
真实失败在建连阶段即映射：认证 `SMQ-DS-002`、网络 `SMQ-DS-001`。

### 行数截断检查用固定行生成探针（F3）

`row_limit_truncation` 改用固定、有界、只读、无用户输入的 ≥ `cap+1`（5001）行源：
Doris 用 `numbers("number"="<cap+1>")`，PG 用 `generate_series(1, <cap+1>)`；
经 adapter 以 `row_limit=cap+1` 取数并断言截断语义。已在真实 4.1.5 封顶 5000
行返回且 `truncated=true`。

### 参数占位符与字面 `%`（F4）

sqlglot 会把 `%s` 当模运算符解析，写回/`assert_select_only` 无法 round-trip `%s`，
因此 **guard 的 IR/写回继续用 `?` 占位符**（sqlglot 可解析）；Doris 适配器在
`run_select` 边界把位置占位符 `?` 转成 aiomysql pyformat `%s`，并在有绑定参数时把
语句里所有**字面 `%`**（含字符串字面量里的 `LIKE '%x%'`、取模运算）翻倍为 `%%`
（aiomysql 对整个语句做 `%`-格式化）。实测 `LIKE 'A%'` + 参数必须写成 `'A%%'`。
PG（asyncpg `$n`）行为不变。

### 日期函数映射（F5，架构侧口径）

sqlglot 把常见写法归一化为 `time_to_str`/`timestamp_trunc`/`ts_or_ds_to_date` 等
非白名单节点、`DATE_ADD/SUB` 丢 interval。在 `sqlguard/doris.py` 的 `_expr` 里把
这些节点改写成白名单函数，写回成 4.1.5 可直接执行的 SQL（均已在容器实测）：

| 用户写法 | 写回（4.1.5 可执行） |
| --- | --- |
| `DATE_FORMAT(d, fmt)` | `DATE_FORMAT(d, fmt)` |
| `DATE_TRUNC(unit, d)` | `DATE_TRUNC(d, 'UNIT')` |
| `YEAR/MONTH/DAY(d)` | 同名函数 |
| `DATE_ADD/SUB(d, INTERVAL n UNIT)` | 保留 `INTERVAL n UNIT` |
| `DATEDIFF(a, b)` | `DATEDIFF(a, b)` |
| `CURRENT_DATE`/`CURDATE()` | `CURRENT_DATE()`（作为标量函数，非列） |
| `CURRENT_TIMESTAMP` | `NOW()` |
| `NOW()` / `CURRENT_TIMESTAMP()` | 同名 |

新增 IR 节点 `IntervalExpr(quantity, unit)` 表达 `INTERVAL n UNIT`；validate 仅
校验 quantity 与允许的 interval 单位，不把 interval 当列。

### verify 健壮性（F6）

- `verify_datasource` 整体包 `asyncio.timeout(datasource_verify_timeout_seconds=30)`，
  超时作为 `verify_timeout` fail 记录，不裸 500。
- Doris 会话设 `query_timeout`（秒）作服务端超时兜底；驱动 `connect_timeout` 覆盖建连。
- `ALLOWED_RUN_SELECT_CALLERS` 白名单细化到 `file:function` 调用点
  （`sqlguard/execute.py:execute_guarded_sql` 与
  `services/datasources.py:_run_verify_checks`），AST 扫描断言调用点在函数级。
- 五项全过的 `verified` 成功审计路径实测可达。

### ProbeDetails 语义与 /test 回归（F1 follow-up R1/L3/L4）

- `ProbeDetails.tx_readonly` 是 **PG 专用**轴：`None` 表示该方言不依赖事务
  只读（如 Doris），而不是“探测失败”。`grants_ok`/`grant_reason` 是
  **Doris 专用**轴，PG 下为 `None`。响应序列化对 `None` 轴**省略该键**，
  每种方言只回显它能证明的轴，避免误读 `null=False`。`bool | None` 也修复了
  Doris `/test` 成功路径把 `tx_readonly=None` 塞进 `bool` 字段导致的 500
  （中等回归，R1 必修）。
- Doris 写探测的库名现按标识符白名单 `[A-Za-z0-9_$]+` 校验，非标识符直接
  fail `SMQ-DS-005`（`reason=invalid_probe_db`），SQL 用反引号引用库名；表名
  保持随机安全名（L3）。
- verify 的 `probe` 检查失败时 `detail` 除 `error_code` 外会带上 `reasons`
  （如 `grant_denied:*`/`account_is_writable`），不含凭据或语句明文（L4）。

## 后果

真实 4.1.5 只读账号上 verify 六项全部 `pass` → `verified` + `verified_at`，
真实 SSE 问数回合的门禁可被打开；Doris 日期函数与参数化行过滤可正常执行。
PG 适配器与 guard 行为不变。文档同步：README 7.2/7.3、ADR-0010、ADR README、
m3-acceptance 第 4 节。

## 何时重评

- 需要把“验证通过即启用”扩展到 PG，或引入自动周期性验证。
- 4.1.5 之后的 Doris 若改变 `SHOW GRANTS` 输出格式或日期函数语法，需回查 F1/F5。
- 若允许 guard 直接输出 `%s`（未来的 sqlglot 支持），可移除适配器的 `?`→`%s` 转换。

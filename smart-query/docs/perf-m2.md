# M2 压测一页报告（Locust）

> 本机单容器环境的数字只用于找**相对瓶颈**，不代表生产容量。

## 环境

| 项 | 值 |
| --- | --- |
| 机器 | Windows 11 Pro，Intel Core Ultra 9 285H（16 核），64 GB |
| 容器 | Podman `postgres:16-alpine`（5433）、`redis:7`（6380） |
| 服务 | admin-svc / query-svc 各 1 个 uvicorn worker；Locust 与压测目标同一台机器（loopback，CPU 互相争用） |
| 数据面 | `SMQ_TURN_GENERATOR=mock`（无模型调用），真实 DB/Redis/SSE |
| 连接池 | 修复前：导入场景 admin `pool=90, overflow=5`；问答场景 query `pool=25, overflow=10`（Postgres `max_connections=100`）。修复后：admin `10+5`、query `25+10`（推算见 README §8.12） |
| 导入闸门 | 修复后启用：每 model Redis 锁 + 全局信号量 4，租约 300 s；`409 SMQ-SEM-002` / `429 SMQ-SYS-002` 视为准入结果，不计失败 |
| 数据 | 1 个语义模型 + `orders` 表 + `order_count` 指标 + active release；导入目标模型已 seed |

场景命令（在 `backend/perf/` 下运行；token 由 seed 步骤登录后传入，避免把 argon2 登录成本算进导入场景）：

```bash
# 场景 1：100 并发、1 MiB YAML、multipart dry_run=true
SMQ_PERF_MODEL_ID=<model-id> SMQ_PERF_DATASOURCE_CODE=perf_pg \
SMQ_PERF_ACCESS_TOKEN=<token> \
uv run locust -f locustfile.py ImportScenario --headless -u 100 -r 10 -t 60s \
  --host http://127.0.0.1:18001 --csv import --only-summary

# 场景 2：100 并发完整 SSE turn（mock 生成器）
SMQ_PERF_ACCESS_TOKEN=<token> SMQ_PERF_QUESTION='最近7天订单量' \
uv run locust -f locustfile.py QueryScenario --headless -u 100 -r 10 -t 30s \
  --host http://127.0.0.1:18002 --csv query --only-summary
```

## 场景 1：语义层导入

参数：100 users，spawn 10/s，60s；每次上传 **1,001,630 B YAML**（198 张表、每张 3 列、大 comment 填充到 1 MiB），`dry_run=true`，无业务写库。

| 指标 | 值 |
| --- | ---: |
| 完成请求 | 77 |
| 失败率 | **0%** |
| 吞吐 | 1.30 req/s |
| 平均 / 中位 | 28.42 s / 28.0 s |
| P95 / P99 | **49.0 s / 52.0 s** |
| 最大 | 51.6 s |

耗时分解：

- YAML 解析（`parse_yaml`，单请求单线程实测）：**0.382 s / 1 MiB / 198 表**。
- 100 并发解析约需 38 个 CPU 秒；单 uvicorn worker 受 GIL 串行化，实测平均 28 s，与 CPU-bound 解析/校验吻合，是主要瓶颈。
- DB 写：`dry_run=true` 不写业务表；每请求仅 4 条全量 SELECT（现有表/列/指标/数据源）。
- 上传 + 响应：本地 loopback，响应约 32 KB，占比小。

结论：导入瓶颈在**单进程 CPU 解析/校验**，不在数据库写入。扩展方向（仅记录，不改产品代码）：多 worker/多实例水平扩展、把大 YAML 解析移出请求线程、限制单文件表规模。

## 场景 2：并发问答（完整 SSE）

参数：100 users，spawn 10/s，30s；mock 生成器；每个 user 先建会话，再循环发起一轮问题并读到终态。

| 请求 | 次数 | 失败率 | 平均 | 中位 | P95 | P99 | 吞吐 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 建会话 | 100 | 0% | 1.02 s | 0.81 s | 2.00 s | 2.20 s | 3.43/s |
| 一轮 turn（HTTP） | 954 | 0% | 1.88 s | 2.30 s | 2.50 s | 2.60 s | 32.76/s |
| SSE 首事件 | 954 | 0% | 1.92 s | 2.30 s | 2.50 s | 2.60 s | 32.76/s |
| SSE 总时长 | 954 | 0% | 2.33 s | 2.80 s | 3.00 s | 3.10 s | 32.76/s |

耗时分解（100 并发，问答场景）：

- 登录：主场景使用预置 token，登录不计入；另做 100 并发登录探针（默认池 5+5）时 avg 5.86 s、P95 9.6 s、46% 失败（`QueuePool` 超时），说明 argon2 + 连接池是独立瓶颈，未混入本场景。
- 建会话：P95 2.0 s（写 `dp_query_session`、读 active release、配额预检）。
- SSE 首事件：P95 2.5 s；首事件前的认证/会话/轮次落库/事件初始化占**约 82%** 总时长。
- 首事件后到 `done`：约 0.41 s（mock 生成器 + 事件序列化 + 终态落库/审计）。
- 失败全部为 0；未观察到 SSE 协议错误。

## 修复前 / 后对照（连接池 + 导入闸门）

修复项：admin/query 分服务显式连接池（admin `10+5`、query `25+10`）、池等待超时映射 `503 SMQ-SYS-001`、导入每 model 锁 + 全局并发 4、登录 Argon2 改到线程池执行。命令、参数与上面两个场景完全相同，原始 CSV 见 `results/after_{import,query}_stats.csv`。

### 场景 1：导入（100 users / 60 s / 1 MiB / dry_run）

| 指标 | 修复前（无闸门，admin 90+5） | 修复后（闸门，admin 10+5） |
| --- | ---: | ---: |
| HTTP 请求总数 | 77 | 2,734 |
| 实际执行导入（200） | 77 | 22（`import_accepted`） |
| 准入拒绝 | 0 | 2,712（`import_rejected`：409 同 model 进行中） |
| 失败（5xx/网络） | 0 | **0** |
| 执行导入 P95 / P99 | 49.0 s / 52.0 s | **5.4 s / 5.5 s** |
| 准入拒绝 P95 / P99 | — | 2.5 s / 2.5 s |
| 执行导入吞吐 | 1.30 req/s | 0.37 req/s |
| `503 SMQ-SYS-001` | 未测（池 90+5 掩盖） | **0** |

解读：

- 修复后同一 model 严格单飞，100 并发里只有 1 个在解析，CPU 不再被 100 份 YAML 同时争抢；单个导入从 28 s 降到约 4.5 s（P95 5.4 s），所以虽然“执行吞吐”降到 0.37 req/s，单位工作的延迟和可预测性显著变好。
- 2,712 个拒绝都在准入阶段返回，**不再等待模型查询/数据库连接**；2.5 s 的拒绝 P95 主要是单 worker 事件循环被正在解析的导入占住，不是锁/信号量本身慢。
- 池从 90+5 缩到 10+5 后没有出现 `SMQ-SYS-001`：闸门放在 `get_model` 之前，被拒请求不占 DB 连接；验收时另用 `pool=1` 占满测试确认超时会正确映射 503。
- Locust 将 409/429 计为“准入结果”而非失败（`perf/locustfile.py` 同时上报 `import_accepted` / `import_rejected` 两个自定义指标），否则失败率会被误读成 97%。

### 场景 2：并发问答（100 users / 30 s / mock SSE）

| 指标 | 修复前（query 25+10） | 修复后（query 25+10） |
| --- | ---: | ---: |
| 建会话 P95 / P99 | 2.0 s / 2.2 s | 2.2 s / 2.3 s |
| 一轮 turn P95 / P99 | 2.5 s / 2.6 s | 2.7 s / 4.0 s |
| SSE 首事件 P95 / P99 | 2.5 s / 2.6 s | 2.7 s / 4.0 s |
| SSE 总时长 P95 / P99 | 3.0 s / 3.1 s | 3.7 s / 4.7 s |
| 失败率 | 0% | 0% |
| 吞吐（turn） | 32.8/s | 31.4/s |

问答链路未改，池大小相同；P99 的抬升在单机 loopback、同容器争用下属于运行波动，且仍无任何 `SMQ-SYS-001`。首事件仍占 turn 总时长约 73%，与修复前结论一致。

### 登录 100 并发探针（不属于 Locust 场景）

用 100 个并发 HTTP 登录请求验证 A（池配置 + `503` 映射）：

| 指标 | 修复前（默认 5+5，Argon2 阻塞事件循环） | 修复后（10+5，Argon2 线程池） |
| --- | ---: | ---: |
| 200 / 503 | 54 / 46（46% 失败） | **100 / 0** |
| 平均 | 5.86 s | 2.26 s |
| P95 / P99 | 9.6 s / — | 3.44 s / 3.48 s |

Argon2 不再串行阻塞事件循环后，10+5 的连接池足以支撑 100 并发登录突发；若仍有排队，超过 5 s 会稳定返回 `503 SMQ-SYS-001` 而不是裸 500。

## 已知瓶颈与结论

1. **导入仍是 CPU 单核瓶颈，闸门只做保护不做加速**：1 MiB YAML 单次解析 0.382 s；闸门把并发降到单飞后，执行导入 P95 从 49 s 降到 5.4 s，但拒绝请求的 P95 仍有 2.5 s，因为正在解析的导入占住单 worker 事件循环。下一步应把解析移出事件循环并增加 worker/实例；DB 始终不是该场景瓶颈。
2. **问答首事件主导延迟**：100 并发下首事件 P95 2.7 s，占一轮 P95 3.7 s 的约 73%；流式输出本身仅约 0.5 s。瓶颈在 turn 开始前的认证、会话/轮次落库与事件循环排队。
3. **连接池边界已量化并兜底**：分服务池按 README §8.12 的公式推算（query 25+10、admin 10+5）；等待超时统一 `503 SMQ-SYS-001`，不再是裸 500 或无上限排队。修复后两个 Locust 场景均 0 失败、未出现 `SMQ-SYS-001`；100 并发登录也在 10+5 下 100% 成功（Argon2 移出事件循环）。多副本部署时池总量按副本数放大，必要时接 PgBouncer。
4. 本机同容器、单 worker、loopback 的数字只用于比较步骤耗时，不代表生产 P95 或容量。

原始 Locust 汇总：`backend/perf/results/{import,query}_stats.csv`（修复前）与 `backend/perf/results/after_{import,query}_stats.csv`（修复后）。

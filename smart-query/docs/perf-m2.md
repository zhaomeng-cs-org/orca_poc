# M2 压测一页报告（Locust）

> 本机单容器环境的数字只用于找**相对瓶颈**，不代表生产容量。

## 环境

| 项 | 值 |
| --- | --- |
| 机器 | Windows 11 Pro，Intel Core Ultra 9 285H（16 核），64 GB |
| 容器 | Podman `postgres:16-alpine`（5433）、`redis:7`（6380） |
| 服务 | admin-svc / query-svc 各 1 个 uvicorn worker；Locust 与压测目标同一台机器（loopback，CPU 互相争用） |
| 数据面 | `SMQ_TURN_GENERATOR=mock`（无模型调用），真实 DB/Redis/SSE |
| 连接池 | 导入场景 admin `pool=90, overflow=5`；问答场景 query `pool=25, overflow=10`（Postgres `max_connections=100`） |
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

## 已知瓶颈与结论

1. **导入是 CPU 单核瓶颈**：1 MiB YAML 单次解析 0.382 s；100 并发下单 worker 串行，P95 49 s、吞吐 1.3 req/s。加 worker/实例是首要手段，DB 不是该场景瓶颈。
2. **问答首事件主导延迟**：100 并发下首事件 P95 2.5 s，占一轮 P95 3.0 s 的约 83%；流式输出本身仅约 0.4 s。瓶颈在 turn 开始前的认证、会话/轮次落库与连接池排队。
3. **连接池是硬边界**：默认 `5+5` 在 100 并发登录/导入时出现大量 `QueuePool limit ... timed out`；调到 `90+5` 可让导入 0 失败，但接近 Postgres `max_connections=100`。生产需按实例数分配连接池或使用 PgBouncer。
4. 本机同容器、单 worker、loopback 的数字只用于比较步骤耗时，不代表生产 P95 或容量。

原始 Locust 汇总：`backend/perf/results/{import,query}_stats.csv`。

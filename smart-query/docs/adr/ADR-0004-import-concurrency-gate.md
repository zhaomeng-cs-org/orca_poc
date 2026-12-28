# ADR-0004：语义导入按 model 互斥并限制全局并发

- 状态：Accepted
- 日期：2026-12-29
- 相关：ADR-0003

## 背景

语义导入会一次性解析最大 5 MiB 的 YAML/CSV 并在一个事务里 upsert 整个模型，属于 CPU 与数据库双重重操作。M2 压测中 100 并发导入把单 worker 的解析串行化，单个请求 P95 达 49 s，并因请求在解析前先查库而把连接池推到 `QueuePool` 超时。仅调大连接池只是把压力转嫁给 PostgreSQL（`max_connections=100`），不能阻止同一模型被并发写坏或重复占用资源。

## 决策

- 每条导入请求在读取 model 之前经过 Redis 闸门（`app/services/import_gate.py`）：
  - 每个 `(tenant, model)` 一把 `SET NX EX` 锁，第二个导入立即 `409 SMQ-SEM-002`，`details.reason=import_in_progress` 且带 `model_id`。
  - 全局计数信号量（Redis ZSET + Lua，自动清理过期槽）限制并发导入数，默认 4，可用 `SMQ_IMPORT_MAX_CONCURRENCY` 调整；超出返回 `429 SMQ-SYS-002`，`retryable=true`。
- 锁与信号量槽都有 `SMQ_IMPORT_LOCK_TTL_SECONDS`（默认 300 s）租约，进程崩溃后自动释放；释放失败只记日志，不改变导入结果。
- 先拿闸门再查 model：被拒绝的请求不消耗数据库连接，这是 10+5 的 admin 池在 100 并发下不再超时的前提。
- 不新增 SSE 事件；新增两个可重试错误码 `SMQ-SYS-002` 与既有 `SMQ-SYS-001` 一起写入 README 错误码目录。
- 选择 429 而非 409 表示全局超限：它是瞬时容量问题，客户端应退避重试；409 专用于同一 model 的确定性冲突。

## 后果

- 同一模型不会并发导入；全局最多 4 个导入同时占用 CPU/连接，PostgreSQL 压力可预测。
- 100 并发下大多数请求得到快速 409（Locust 记为“准入拒绝”而非失败），执行导入 P95 从 49 s 降到 5.4 s；执行吞吐下降是预期背压，不是回归。
- 租约必须大于最慢导入；超租约仍在运行的导入可能与新请求并发（唯一约束兜底），需要时调大 TTL 或把导入移出请求进程。
- 拒绝延迟仍受单 worker 事件循环影响：正在解析的导入会占住循环，被拒请求 P95 约 2.5 s。要根治需把解析移出事件循环或多 worker。
- Redis 成为导入准入的依赖；不可用时返回 `503 SMQ-COMMON-503`（`reason=import_gate_unavailable`），不会静默放行。

## 何时重评

- 导入改为后台任务队列（Temporal/Celery），不再占用 HTTP 请求。
- 单模型导入时间接近或超过租约，或需要支持同一模型的排队导入。
- 多副本部署后需要跨实例的公平调度、优先级或按租户配额。

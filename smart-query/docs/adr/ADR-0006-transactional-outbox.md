# ADR-0006：Tier A 事务性 outbox 与独立 relay

- 状态：Accepted
- 日期：2026-12-29
- 相关：ADR-0005（RocketMQ 客户端与事件分层）、M3 事件总线
- 证据：`docs/mq-spike.md`（重启/重试实测）、`backend/tests/test_outbox.py`

## 背景

ADR-0005 把事件分成三层：Tier A 不可丢（`cp.release.activated`、`cp.semantic.changed`），Tier B 可丢但记账（`query.completed`、`query.slow`），审计绝不走 MQ。Tier A 需要满足两个互相牵制的条件：

1. 业务状态变更提交成功，事件就不能永久丢失；
2. broker/proxy 故障不能阻塞或回滚业务事务（spike 实测 SDK 故障期快速失败，不缓存消息）。

直接“先写库、再发 MQ”会留下提交成功但发送失败的空窗；把发送放进业务事务又会把 MQ 可用性绑进请求路径。

## 决策

新增 `cp_outbox` 表（迁移 `202612291300`）与独立 relay：

- Tier A 事件在业务事务内插入 `cp_outbox`（`event_id` 唯一，与消费者 Redis 去重键一致）。事务提交即事件“已承诺”；提交失败则事件与业务变更一起回滚。
- `app.outbox.relay` 是独立部署单元（`python -m app.outbox.relay`，`--once` 可单批执行），不依赖 admin/query ASGI 进程。轮询 `pending` 行 → 发送 → **broker ack 后**才标 `sent`（记 `sent_at`）；失败 `attempts+1`、写 `last_error`、指数退避 `next_attempt_at`；达到 `max_attempts` 标 `failed` 并 ERROR + `mq_outbox_failed_total`，不静默删除。
- relay 用 `SELECT ... FOR UPDATE SKIP LOCKED`，可多副本；`sent` 行不再发送，重复 relay 不产生副作用。
- 发布/激活在**同一事务**写 activation、outbox 与 `dp_audit_query_log`（审计红线见 README §10.1）；语义 CRUD/导入在各自提交前写 `cp.semantic.changed`。
- Tier B 不经过 outbox：`DirectEventPublisher` 直发，3 次指数退避后丢弃并计数 `mq_send_dropped_total{event_type}`。

## 后果

- 业务事务只多一次本地 INSERT，不受 MQ 可用性影响；代价是事件延迟从“同步发送”变成“relay 轮询间隔内”，因此数据面另有 30 s `release_version` 轮询兜底（事件是加速器，不是唯一通道）。
- relay 必须部署并告警：长时间停摆会让 `pending` 堆积；`failed` 行需要人工处理，不会自动重放。
- 多副本 relay 依赖 PostgreSQL 行锁；极端情况下同一行发送成功但提交 `sent` 前进程崩溃，会被再次发送——消费者侧 `event_id` 去重吸收这次重复（at-least-once）。
- `cp_outbox` 会随业务量增长，M3 只做状态索引；归档/清理策略在数据量明确后再定。

## 何时重评

- 事件量增大到轮询/行锁成为瓶颈，或需要毫秒级事件延迟时，评估逻辑复制（Debezium/CDC）替代轮询 relay。
- 需要严格 exactly-once 或跨库事务时。
- relay 运维成本过高、或部署环境无法提供独立进程时，重新评估 outbox 与直接发送的边界。

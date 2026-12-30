# M3 主链路：RocketMQ 事件生产 / 消费

本文件记录第三块把 `app/mq/` 基础设施接到主链路后的生产者、消费者、轮询与
`/healthz` 契约。所有集成测试都使用 fake producer / stub broker；真实 RocketMQ
的验证见文末，**未在 CI 验证**。

## 事件类型与投递语义

| 事件 | 层级 | 生产者 | 消费方 |
| --- | --- | --- | --- |
| `cp.release.activated` | Tier A（事务性 outbox） | `app/outbox/service.py:69` `enqueue_release_activated`，调用点 `app/services/release.py:792`；agent 复用 `enqueue_agent_activated`（`app/outbox/service.py:107`，调用点 `app/services/agent.py:176`） | `ReleaseSyncService.handle_event` |
| `cp.semantic.changed` | Tier A（事务性 outbox） | `app/outbox/service.py:140` `enqueue_semantic_changed`，调用点 `app/services/semantic.py:91` | `ReleaseSyncService.handle_event` |
| `query.completed` | Tier B（直发，可丢） | `app/mq/business_events.py:57` `build_terminal_events`，由 `app/query/sse.py:348` 在终态帧后调度 | 本块无消费者（仅生产端） |
| `query.failed` | Tier B | 同上；payload 仅含 `error_code` + 截断 300 字的 `error_message` | — |
| `query.slow` | Tier B | 同上；阈值常量 `QUERY_SLOW_THRESHOLD_MS = 5000.0`（`app/mq/business_events.py:22`） | — |

### Tier A：同事务 outbox

- `cp_outbox` 白名单常量锁死在 `app/mq/events.py`：`OUTBOX_ALLOWED_EVENT_TYPES =
  {cp.release.activated, cp.semantic.changed}`。`enqueue()` 对白名单外的类型抛
  `UnknownEventTypeError`，因此审计动作（`release.activated` 等）在结构上无法
  进入 MQ。
- 审计仍由 `record_audit()` 在同一业务事务内写 `dp_audit_query_log`；测试
  `test_audit_actions_are_outside_the_outbox_allow_list` 断言审计动作与 outbox
  白名单不相交。
- `cp.release.activated` payload 至少含 `release_id / tenant_id / version /
  target_summary / occurred_at`；relay 用行的 `created_at` 作为 envelope 的
  `occurred_at`，envelope 的唯一 `event_id` 即 outbox 行的 `event_id`。
- 事务回滚时 outbox 行随之消失（`tests/test_mq_pipeline.py` 与既有
  `tests/test_outbox.py` 覆盖）。

### Tier A 消费：热加载

- 注册点：`app/core/app_factory.py:196`
  `start_consumer_watchdog(settings, handler=release_sync.handle_event)`。
  只有 `query-svc`（数据面）启动消费者；admin-svc 不消费。
- 复用第一块的 `PullEventConsumer` + Redis dedupe
  （`SET smq:mq:dedup:{event_id} 1 NX EX 86400`）。同一 `event_id` 重复投递在
  `IdempotentHandler` 层被 ack 并跳过，缓存只失效一次。
- 缓存按 tenant 粒度记录 `release_version`，并暴露失效计数供测试验证。
- envelope 必须带 `event_id / tenant_id / occurred_at / version`；`cp.semantic.changed`
  的 `occurred_at` 也写入 payload。

### 30s 轮询兜底

- 常量：`RELEASE_POLL_INTERVAL_SECONDS = 30.0`（`app/query/release_sync.py:43`）。
  这是硬编码常量而不是可随意调大的 Settings 项；调大等于延长 MQ 断链时的配置
  陈旧窗口。
- 后台 `asyncio` 周期任务随 query-svc lifespan 启停（`ReleaseSyncService.start /
  stop`），查询 `cp_release_activation.is_current` 关联 `cp_release` 的每个 tenant
  最大 `version`，与内存值比较后主动失效。
- 轮询失败只记录到 `/healthz.release_sync.last_poll_error`，绝不抛出、不影响 200。

### `/healthz.release_sync`

紧邻 `outbox` 片段，示例（轮询成功后）：

```json
"release_sync": {
  "current_version": 12,
  "last_poll_at": "2026-12-29T10:11:12.345678+00:00",
  "stale_seconds": 3.2,
  "poll_interval_seconds": 30.0,
  "last_poll_error": null,
  "tenants": 1,
  "invalidations": 4
}
```

MQ 未启用（admin-svc 或未配置 consumer）时返回 `{"status": "disabled"}`。

## Tier B：终态直发

- `DirectEventPublisher` 三次指数退避（0.2s / 0.4s）后丢弃，WARN +
  `mq_send_dropped_total{event_type}` 计数。
- SSE 终态帧先 `yield` 给客户端，Tier B 发送由 `asyncio.create_task` 在后台执行；
  publisher 抛异常只记日志，流照常以 `event: done` 结束
  （`test_sse_done_not_blocked_by_failing_publisher`）。
- 开关：`SMQ_MQ_BUSINESS_EVENTS_ENABLED=true` 才会在 query-svc 构建直发
  publisher；默认关闭，避免没有 broker 的本地/测试环境每轮退避重试。
- 消息体均带唯一 `event_id`（`EventEnvelope.create` 生成 UUID4）。

## 部署注意

outbox relay 默认投递到 `SMQ_MQ_EVENT_TOPIC`（默认 `smq-events`），而消费者读取
`SMQ_MQ_CONSUMER_TOPIC`。数据面要真正收到事件，需把两者对齐：

```bash
SMQ_MQ_EVENT_TOPIC=smq-events
SMQ_MQ_CONSUMER_TOPIC=smq-events
SMQ_MQ_BUSINESS_EVENTS_ENABLED=true   # 需要 Tier B 时
```

## 测试

`backend/tests/test_mq_pipeline.py`：

- `test_release_publish_payload_has_required_fields`
- `test_agent_publish_writes_outbox_in_same_transaction`
- `test_outbox_rejects_non_allowlisted_event_types`
- `test_audit_actions_are_outside_the_outbox_allow_list`
- `test_relay_marks_pending_sent_with_fake_producer`
- `test_tier_a_consumer_dedupes_same_event_id`
- `test_tier_a_consumer_updates_semantic_changed_cache`
- `test_poll_fallback_detects_db_version_change`
- `test_failed_event_payload_has_no_sql_or_secrets`
- `test_slow_turn_emits_completed_and_slow`
- `test_sse_done_not_blocked_by_failing_publisher`
- `test_query_healthz_reports_release_sync`

## 真实 broker 手工验证

**已验证（2026-12-29）**：在真实 RocketMQ 5.3.2 namesrv/broker/proxy + PostgreSQL 16 + Redis 7 上
跑通了生产→relay→消费、幂等重投、broker/proxy 停机时的 30s 轮询兜底（实测 17.4s）、canary 恢复
（51.8s）、outbox 积压指标（2 分钟后 0→3）与 Tier B 断链不阻塞 SSE。逐条命令、输出、耗时与
“未验证项”见 [`verification-m3-brokers.md`](verification-m3-brokers.md)；`/healthz` 完整快照见
[`verification-m3-brokers/healthz-query-svc.json`](verification-m3-brokers/healthz-query-svc.json)。

可复用脚本：`scripts/verify-mq-mainlink.sh`（连续主链路，不要求 CI）。停机与轮询兜底演练按
`verification-m3-brokers.md` §6–§8 手工执行。

# M3 真实 RocketMQ 主链路现场验证

日期：2026-12-29　分支：`smq-m3`（起点 `3384b7e`）　性质：release blocker 现场验证

本文件只记录**在真实 RocketMQ 5.3.2 broker/proxy 与真实 PostgreSQL/Redis 上实际执行并观察到的结果**。
每条给出命令、输出片段、耗时与“已验证/未验证”标注；未执行的内容不写“应该可以”。

`/healthz` 的完整现场快照见 [`verification-m3-brokers/healthz-query-svc.json`](verification-m3-brokers/healthz-query-svc.json)
（含 `outbox`、`release_sync`、`mq_consumer`、`mq_metrics` 全部字段；其中 canary 的
`last_send_error` 里唯一的本地代理地址 `127.0.0.1:8081` 已脱敏，其余字段原样保留，
文件中不含任何账号、密码、连接串或 token）。

## 0. 结论总览

| # | 验证项 | 结论 | 关键实测 |
| --- | --- | --- | --- |
| 1 | 生产：activation 与 `cp_outbox` 同事务 | **已验证** | publish v1 后 1 行 `cp.release.activated` pending；强制失败事务回滚后 outbox/activation 均无新增 |
| 2 | relay：pending → sent、broker 可查 | **已验证** | `sent_at=12:39:52.753Z`；`mqadmin queryMsgByKey` 返回 message id `010101010100002F580B45441800000000` |
| 3 | 消费：dedupe + release 缓存前进 | **已验证** | 消费于 `12:39:52.851Z`；Redis key 存在 TTL 86387s；`current_version=1`、`invalidations=1` |
| 4 | 幂等：同 `event_id` 重投 | **已验证** | `mq.consume.duplicate`，`invalidations` 保持 1，无错误 |
| 5 | 轮询兜底 + canary 恢复 | **已验证** | broker/proxy 停机时直接改 DB activation，**17.4s** 感知 v2；重启后 **51.8s** 恢复 ok 并补消费 |
| 6 | outbox 积压指标 | **已验证** | `pending_stuck_over_2m` 在 2 分钟后由 0 → **3**，`pending_total=3` |
| 7 | Tier B 不阻塞问数 | **已验证** | 停机期间 SSE 正常 `done`（exit 0）；3 次 WARN 后 `mq_send_dropped_total{event_type="query.completed"}=1` |

现场发现并修复 1 个真实缺陷（见 §8）：canary 线程与 watchdog 线程并发 import
`rocketmq` 触发 Python 3.12 `_DeadlockError`，消费者线程启动即崩溃。修复随本验证单独 commit。

## 1. 环境与准备

| 项 | 值 |
| --- | --- |
| 容器 | Podman 5.7.1；`apache/rocketmq:5.3.2`（`smq-mqnamesrv` / `smq-mqbroker` / `smq-mqproxy`） |
| gRPC 入口 | `127.0.0.1:8081`（proxy；8080 是 remoting） |
| PostgreSQL | `localhost:5433`，PostgreSQL 16.13；**本次使用独立库 `smq_verify_m3`**（`alembic upgrade head` 到 `202612291400`） |
| Redis | `localhost:6380`，本次使用逻辑库 **3** |
| 服务 | `admin-svc :8001`、`query-svc :8002`、`python -m app.outbox.relay` |
| 生成器 | `SMQ_TURN_GENERATOR=mock`（Tier B 验证只关心“不阻塞”，不验证模型质量） |

使用独立库/逻辑库的原因：默认 `smq` 库里有前序块留下的 release/数据源，会影响版本号与观察。
独立库通过 admin-svc 启动时的幂等 seed 生成租户、26 个权限点与超管账号。

启动参数（三个进程，`SMQ_MQ_*` 关键项）：

```bash
cd smart-query/backend
export SMQ_DATABASE_URL=postgresql+asyncpg://smq:smq@localhost:5433/smq_verify_m3
export SMQ_REDIS_URL=redis://localhost:6380/3

# admin-svc
python -m uvicorn app.admin.main:app --host 127.0.0.1 --port 8001

# query-svc（数据面：消费者 + 30s 轮询 + Tier B 直发）
SMQ_TURN_GENERATOR=mock \
SMQ_MQ_CONSUMER_TOPIC=smq-events \
SMQ_MQ_BUSINESS_EVENTS_ENABLED=true \
SMQ_MQ_ENDPOINTS=127.0.0.1:8081 \
python -m uvicorn app.query.main:app --host 127.0.0.1 --port 8002

# relay（Tier A）
SMQ_MQ_EVENT_TOPIC=smq-events SMQ_MQ_ENDPOINTS=127.0.0.1:8081 \
python -m app.outbox.relay
```

主题准备（proxy 会对“查询时不存在的主题”缓存 40402，故先建主题再重启 proxy）：

```bash
podman exec smq-mqbroker sh -c \
  'cd /home/rocketmq/rocketmq-5.3.2/bin && \
   ./mqadmin updateTopic -n mqnamesrv:9876 -c DefaultCluster -t smq-events -r 4 -w 4 && \
   ./mqadmin updateSubGroup -n mqnamesrv:9876 -c DefaultCluster -g smq-event-consumer'
podman restart smq-mqproxy
```

观察：建主题成功，重启 proxy 后 producer 立即能发送（见 §3）。`smq-events` 为主题，
消费组 `smq-event-consumer`。

## 2. 验证 1：生产（activation 与 outbox 同一事务）— 已验证

### 2.1 正常路径

管理员通过发布动作触发激活（当前 API 没有单独的 `/activate`；`publish` 在发布门禁通过后
调用 `activate()` 并写 activation + outbox + 审计）。命令：

```bash
TOKEN=$(curl -s http://127.0.0.1:8001/api/v1/admin/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin@smq.io","password":"ChangeMe123!"}' | jq -r .access_token)

# 先建 draft（空语义层，门禁 1–5 均 pass）
curl -s -X POST http://127.0.0.1:8001/api/v1/admin/releases \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"description":"m3 verify v1"}'

# 发布 = 激活（target=tenant）
curl -s -X POST http://127.0.0.1:8001/api/v1/admin/releases/<release_id>/publish \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"target_type":"tenant","reason":"m3-verify-publish-v1"}'
```

发布响应：`version=1`、`status=published`、`activation.is_current=true`，5 个 gate 全 `pass`。
随后查询真实数据库（此时 relay **尚未启动**）：

```
event_id=99bdc5b4-fe60-4f03-9aaa-9143d620b624
event_type=cp.release.activated  event_version=1
status=pending  attempts=0  sent_at=None
created_at=2026-12-29 12:39:46.863528+00:00  payload.version=1
```

`GET /healthz` 同时显示 `outbox.pending_total=1`。**结论：激活提交时 outbox 行已存在。**

### 2.2 回滚路径（故意失败的事务）

用真实数据库、真实服务函数 `_stage_activation()` 在**同一事务**里写 activation + outbox，
然后主动抛错回滚（脚本 `/d/tmp/orca/verify-logs/rollback_probe.py`，只用于本次现场）：

```python
async with sf() as s:
    try:
        async with s.begin():
            release = await s.get(Release, V2)
            await release_service._stage_activation(
                s, tenant_id, release, "tenant", str(tenant_id),
                actor_id=None, reason="forced-failure-probe",
            )
            raise RuntimeError("intentional failure after staging")
    except RuntimeError as exc:
        print("forced error:", exc)
```

观察：

```
forced error: intentional failure after staging
outbox rows before/after: 1 1
activation rows before/after: 1 1
v2 activation rows: 0
ROLLBACK PROBE PASSED: no outbox row, no activation
```

**结论：回滚后 outbox 行与 activation 均不存在，二者确属同一事务。**

## 3. 验证 2：relay（发送、sent_at、broker 侧可查）— 已验证

启动 relay：

```bash
SMQ_DATABASE_URL=...sqm_verify_m3 SMQ_MQ_EVENT_TOPIC=smq-events \
SMQ_MQ_ENDPOINTS=127.0.0.1:8081 python -m app.outbox.relay
```

relay 日志与数据库：

```
12:39:52  mq.producer.started  endpoints=127.0.0.1:8081 topics=('smq-events',)
12:39:52  outbox.relay.started topic=smq-events
12:39:52  outbox.relay.batch   failed=0 retried=0 sent=1

status=sent  attempts=0
sent_at=2026-12-29 12:39:52.753570+00:00
last_error=None
```

broker 侧按 event_id 查消息：

```bash
podman exec smq-mqbroker sh -c \
 'cd /home/rocketmq/rocketmq-5.3.2/bin && ./mqadmin queryMsgByKey \
  -n mqnamesrv:9876 -t smq-events -k 99bdc5b4-fe60-4f03-9aaa-9143d620b624'
```

```
#Message ID                                        #QID  #Offset
010101010100002F580B45441800000000                    1    0
```

**结论：relay 只在 broker ack 后标 `sent`，`sent_at` 有值，broker 可按 key 查到消息。**
耗时：relay 启动后 ≤5s 内完成（本行在启动同秒发送）。

## 4. 验证 3：消费（dedupe + 缓存失效 + 版本前进）— 已验证

query-svc 以 `SMQ_MQ_CONSUMER_TOPIC=smq-events` 启动后，watchdog 日志显示
`mq.pull_consumer.started` 与 `mq.watchdog.started`。relay 发送 ~100ms 后消费者日志：

```
12:39:52.850Z  release_cache.invalidated  tenant_id=f12ca2c0-… version=1 generation=1
12:39:52.851Z  release_sync.event_applied event_id=99bdc5b4-…
               event_type=cp.release.activated version=1 changed=true
```

Redis 去重键：

```
EXISTS smq:mq:dedup:99bdc5b4-fe60-4f03-9aaa-9143d620b624 -> 1
TTL    -> 86387  (SMQ_MQ_DEDUP_TTL_SECONDS=86400)
```

`GET http://127.0.0.1:8002/healthz`：

```json
"release_sync": {
  "current_version": 1,
  "last_poll_at": "2026-12-29T12:39:58.796002+00:00",
  "stale_seconds": 7.2,
  "poll_interval_seconds": 30.0,
  "last_poll_error": null,
  "tenants": 1,
  "invalidations": 1
}
```

事件应用时间（12:39:52.851）早于该次轮询（12:39:58.796），说明版本前进来自**消费事件**而非轮询。
**结论：broker 事件被消费，dedupe 键出现，缓存失效计数 +1，current_version 前进到新版本。**

## 5. 验证 4：幂等（同 event_id 重投）— 已验证

把已发送行的状态改回 `pending`，让 relay 以**同一个 event_id** 重发：

```sql
update cp_outbox set status='pending'
where event_id='99bdc5b4-fe60-4f03-9aaa-9143d620b624';
```

relay 再次发送成功（`outbox.relay.batch sent=1`），消费者识别为重复：

```
{"event_id":"99bdc5b4-…","message_id":"010101010100002F580B45442C00000001",
 "event":"mq.consume.duplicate","level":"info","logger":"app.mq.consumer"}
```

`release_sync.invalidations`：重投前 **1**，重投后仍 **1**；无异常日志。
**结论：重复投递被 ack 并跳过，缓存不重复失效，不报错。**

## 6. 验证 5：轮询兜底与 canary 恢复（关键）— 已验证

### 6.1 停机 + 直接改数据库 activation

1. `12:42:08` 执行 `podman stop smq-mqproxy smq-mqbroker`，`12:42:30` 完成（broker 优雅停机约 22s）。
2. `12:42:41` 用 SQL 在**一个事务**内把当前 activation 从 v1 切到 v2
   （`is_current=false` + 插入 v2 的 current 行，reason=`direct-db-during-outage`，**不写 outbox**）。
3. 每秒轮询 `/healthz.release_sync.current_version`。

实际输出：

```
activation switched to v2 at 20:42:41
healthz immediately after switch: version=1 invalidations=1
DETECTED version=2 after 17.4s (invalidations=2)
```

**结论：MQ 完全不可用时，数据面在 17.4s（< 35s 上限）内靠 `RELEASE_POLL_INTERVAL_SECONDS=30`
感知到直接写库的新版本。** 期间 `/healthz` 仍为 200、数据库/Redis 均 ok。

停机期间消费者状态（`/healthz.mq_consumer`）：

```json
"status": "stalled", "live": false, "running": false,
"consecutive_receive_errors": 3, "rebuilds": 1,
"stall_reason": "receive_error", "last_stall_reason": "receive_error",
"counters": {
  "mq_consumer_receive_errors_total": 6,
  "mq_consumer_stalled_total{reason=\"receive_error\"}": 2,
  "mq_consumer_rebuild_total{reason=\"receive_error\"}": 2
}
```

watchdog 日志给出明确分类：`mq.watchdog.receive_failed`（`failed to fetch topic:smq-events route.`，
连续 3 次）→ `mq.watchdog.stall_receive_error`（`hint=check network/proxy`）。

### 6.2 重启 broker → canary 恢复

`12:43:10` 启动 broker（`mqadmin clusterList` 显示 `broker-a` V5_3_2、`ACTIVATED=true`），
`12:43:30` 启动 proxy。随后每秒轮询 `/healthz`，以“status=ok + running + 0 连续错误 +
canary 或消息计数增长”为恢复判据：

```
baseline canary_received=5 messages_consumed=8
t+  5.2s status=stalled running=False errs=3 rebuilds=3 ...
t+ 10.3s status=ok running=True errs=0 rebuilds=4 ...
t+ 51.8s status=ok running=True errs=0 ... msgs=9 canary_recv=6 send_ok_age=0.3
RECOVERED after 51.8s
```

**结论：重启后 51.8s 内消费者回到 `status=ok`、canary 重新到达、发送端恢复
（`last_send_ok_age_seconds=0.3`），远小于 3 分钟要求。**

### 6.3 积压事件补消费

见 §7：第二次停机期间产生的 3 条 Tier A 事件，在 broker 恢复后的 relay 重试窗口内被发送，
消费者在 `12:49:54–12:49:59` 依次应用 v3/v4/v5，`messages_consumed` 由 9 增至 13。
**结论：停机期间的积压事件在恢复后被补消费，无丢失。**

## 7. 验证 6：outbox 积压指标（不是测试桩）— 已验证

第二次停机（`12:45:05` 完成）期间，通过管理 API 真实发布了 v3/v4/v5 三个 release：

```
published v 3 d75f8bb7-8d52-45d7-8f52-dfcd639953a0 activation 7cf43ad2-…
published v 4 97c4a658-efd2-46f6-b245-e736402f64db activation 1dfe2f23-…
published v 5 8ce533ad-44d4-4e62-a5b7-9a8567daa855 activation 76a9be09-…
12:45:20
```

数据库立即出现 3 行 pending（`created_at=12:45:19–12:45:20`），relay 持续重试失败
（`attempts` 递增，`last_error=…Connection refused`）。

2 分钟后（`12:47:46`）读取 `/healthz.outbox`：

```json
{"pending_total": 3, "pending_stuck_over_2m": 3,
 "alert_threshold": 100, "degraded": false}
```

对比：发布前为 `pending_total=0, pending_stuck_over_2m=0`。
**结论：`pending_stuck_over_2m` 在 2 分钟后真实增长到 3，指标不是只靠单元测试。**

同时 `/healthz.release_sync.current_version` 已由轮询推进到 **5**（停机期间）。

恢复后（broker `12:47:52`、proxy `12:48:08` 启动），relay 按指数退避在 `12:49:52` 重试：

```
12:49:54  outbox.relay.batch  failed=0 retried=0 sent=3
```

3 行变 `status=sent, attempts=7, sent_at=12:49:54.524Z`；`/healthz.outbox` 回到
`pending_total=0, pending_stuck_over_2m=0`。消费者日志：

```
12:49:54.570Z  release_sync.event_applied  version=3 changed=true
12:49:59.081Z  release_cache.invalidated   version=5
12:49:59.614Z  release_sync.event_applied  version=4 changed=true
12:49:59.621Z  release_sync.event_applied  version=5 changed=true
```

## 8. 验证 7：Tier B 不阻塞问数 — 已验证

在 broker/proxy 停机期间（`12:45:27` 前后）运行真实问数 Demo（mock 生成器）：

```bash
python scripts/demo_query.py --question '最近7天订单量'
```

输出完整事件序并以 `done` 结束，进程退出码 **0**：

```
[sql_checked] {...}
[rows_preview] {"seq":5,...,"row_count":1,...}
[chart_spec] {"seq":6,"chart_type":"table",...}
[done] {"seq":7,"turn_id":"80b6d187-…","latency_ms":42,...}
exit=0
```

query-svc 日志先 3 次 WARN 再丢弃：

```
12:45:28.238Z mq.direct_send.failed attempt=1 ... "failed to fetch topic:smq-events route."
12:45:28.452Z mq.direct_send.failed attempt=2 ...
12:45:28.855Z mq.direct_send.failed attempt=3 ...
12:45:28.855Z mq.direct_send.dropped event_type=query.completed attempts=3
```

`/healthz.mq_metrics`：

```json
{"mq_send_dropped_total{event_type=\"query.completed\"}": 1,
 "mq_consumer_receive_errors_total": 21, ...}
```

**结论：Tier B 发送失败只产生 WARN 与丢弃计数，SSE 终态仍是 `done`，问数不被阻塞。**

## 9. 现场发现并修复的缺陷（单独 commit）

**现象**：query-svc 首次启动（真实 broker 环境）时，watchdog 线程在
`app/mq/consumer.py:226` 执行 `from rocketmq.v5.client import ...` 抛出：

```
_frozen_importlib._DeadlockError: deadlock detected by
_ModuleLock('rocketmq.v5.producer')
```

原因：canary 心跳线程（生产者，懒加载 `rocketmq.v5.producer`）与 watchdog 线程
（消费者，懒加载 `rocketmq.v5.client`）**同时**进入 `rocketmq` 包的循环 import，
Python 3.12 的模块锁检测到跨线程死锁，消费者线程直接退出。`/healthz.mq_consumer`
显示 `running=false`。

**修复（初版）**：`app/mq/runtime.py` 新增 `preload_client_sdk()`，在
`ConsumerRuntime.start()` 启动任何守护线程**之前**由调用线程一次性 import 完整客户端
模块图；线程内的懒加载随后命中 `sys.modules`，不再竞争模块锁。
新增回归测试 `tests/test_mq_watchdog.py::test_runtime_preloads_sdk_before_starting_threads`
断言顺序为 `preload → start:<watchdog thread>`。

**后续一般化**：该问题并不限于 RocketMQ。按 ADR-0007，预热统一到
`app/core/preload.py::preload_background_thread_imports()`，启动入口（ASGI lifespan、
导出 worker）先统一 import 所有会被后台线程/`asyncio.to_thread` 首次导入的第三方
模块；`ConsumerRuntime.start()` 只保留防御性调用。规则与清单见
`docs/adr/ADR-0007-background-thread-import-preload.md`。

修复后同一环境启动：`mq.pull_consumer.started`、`mq.watchdog.started` 均正常，
消费者持续消费（`messages_consumed` 从 4 增长到 13）。相关测试：

```
tests/test_mq_watchdog.py ................. [100%] 17 passed in 3.11s
```

## 10. 已验证 / 未验证清单

**已验证（真实 broker + 真实 PG/Redis）：**

1. activation 与 `cp.outbox` 同事务（正常提交 + 故意失败回滚）。
2. relay 仅 broker ack 后标 sent，`sent_at` 与 broker message id 可查。
3. 消费事件 → Redis dedupe key → 进程内 release 缓存失效、`current_version` 前进。
4. 同 `event_id` 重投幂等（不重复失效、不报错）。
5. broker/proxy 停机 30–60s：轮询兜底 17.4s 感知直接写库的版本；重启后 51.8s
   canary/消费者恢复并补消费积压事件。
6. 停机 2 分钟后 `outbox.pending_stuck_over_2m` 真实 0→3；恢复后归零。
7. 停机期间 Tier B 直发失败被 3 次 WARN + 计数吸收，SSE 仍 `done`。

**未验证（如实声明）：**

- **agent activate 路径**：本次用 release publish/activate 验证同一 outbox 写路径；
  `POST /api/v1/admin/agents/{id}/publish` 的 `cp.agent.activated` 未单独跑真实 broker。
  已补最小单测证据（假 sender，无 broker）：
  `tests/test_mq_pipeline.py::test_agent_activated_outbox_row_is_relayed` 断言 publish
  同事务写入 `event_type=cp.agent.activated` 的 `cp_outbox` 行，relay 取到同一
  event id/type/payload 并置 `sent`；真实 broker 路径仍共用同一 relay/consumer。
- **proxy 单独重启后 push/pull 实例级不自愈**：本次走的是 watchdog 重建路径
  （恢复记录见 §6.2）；未重新测量第一块 spike 的 push 对照实验。
- **Doris / MinIO / Temporal**：与本次 MQ 主链路无关，未在本轮验证；MinIO 仍为独立
  release blocker（见 README §15）。
- 本次使用独立验证库 `smq_verify_m3` 与 Redis DB 3，不是默认 `smq` / DB 0；
  两个 release 版本 v2/v3/v4/v5 的 publish 是验证动作，不构成产品环境数据。

## 11. 可复用脚本

`scripts/verify-mq-mainlink.sh` 封装了“建主题 → 起三个进程 → 发布 → relay → 消费 →
健康快照”的连续主链路验证（不要求 CI 执行，不会自动停 broker）。
停机、轮询兜底与 Tier B 断链演练的命令保留在本文件 §6–§8，便于按环境手工执行。

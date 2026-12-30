# ADR-0005：RocketMQ 事件总线客户端选型（5.x gRPC vs 4.9.x TCP）

- 状态：Accepted（有条件）
- 日期：2026-12-29（同日第二轮补充：消费模式 pull + 看门狗、生产者失败分级、DLQ 处置）
- 相关：ADR-0001、M3 异步事件（query.completed 等后续块）
- 证据：`docs/mq-spike.md`（实测命令、数字与失败记录）

## 背景

M3 起需要一条异步事件总线承载 `query.completed` 等事件，要求 Python 侧能发送、消费、失败重投、死信可查可消费，并用 Redis 做消费幂等。候选只有两条：

1. RocketMQ **5.x**（namesrv + broker + proxy）配官方 gRPC Python 客户端；
2. RocketMQ **4.9.x** 配 `rocketmq-client-python`（基于 `rocketmq-client-cpp` 的 TCP 客户端）。

选型的真正分水岭不是“收发通”，而是 **broker/proxy 重启后客户端能否自愈**，以及 **重投与死信的确定行为**。本 ADR 以实测为准，不采信文档承诺。

## 决策

采用 **RocketMQ 5.3.2 服务端 + 官方 gRPC Python 客户端 `rocketmq-python-client` 5.1.2**。

- 客户端来源：`apache/rocketmq-clients` 仓库 `python/` 目录，固定 commit `22971d39f07736af41dc96e8e84cc2e64ff81a58`，以可选依赖 `mq` 安装（`uv sync --extra mq`）。**不使用 PyPI 上的 `rocketmq-client` 0.1.0**：该包是只完成协议生成的占位实现（`rocketmq_client/foo.py` 仅一行），不能发送或消费。
- 服务端：`apache/rocketmq:5.3.2`，compose 增补 namesrv + broker + proxy，proxy gRPC 暴露 `localhost:8081`。
- 复用封装：`backend/app/mq/`（envelope / producer / consumer / dedup），不接入业务主链路。
- 消费幂等：`SET smq:mq:dedup:{event_id} 1 NX EX 86400`，处理失败时释放 claim，保证重投仍会执行。
- **消费模式：pull（`SimpleConsumer`），不用 push。** 消费量低（事件是加速器，不是数据面唯一通道），pull 把轮询节奏、可见性超时、ack 时机和“是否卡住”全部握在应用手里；proxy 重启后 pull 实例同样不自愈，但重建一个 `SimpleConsumer` 是确定且廉价的（实测约 2 s 内恢复消费），push 则需要重启进程且没有可观测的“闲置”信号。见下文“消费模式实测与看门狗”。
- **消费者由看门狗托管**（`app/mq/watchdog.py`）：连续 `receive` 失败（`stall_receive_error`）或 canary 超时/“空闲 + backlog>0”（`stall_silent`）即重建，两类分开打标签与计数；连续 3 次重建失败则退出容器交给编排器；存活探针在 stalled/fatal 时为 false。
- **生产者按失败代价分三层**（Tier A 本地 outbox 同事务落库；Tier B 进程内重试 3 次后计数丢弃；审计日志绝不走 MQ，见“生产者失败分级”）。
- **重试与死信明确设置**：业务消费组一律 `retryMaxTimes=3`（最多 4 次投递，约 20 s/跳），超限进 `%DLQ%<group>`；DLQ 保留 7 天、到期删除前汇总告警；重放不做自动，统一用 `mqadmin` 只读盘点 + 人工重投（先 dry-run）；M3 不自造 CLI。

不选 4.9.x TCP 的原因：

- `rocketmq-client-python` 只有 sdist，没有 wheel，依赖本地 `librocketmq.so`/C++ 运行时；Windows 直接 `NotImplementedError`，在 Linux 上也要自行编译 C++ 客户端，CI 与开发机成本高。
- 4.x TCP 协议不是 RocketMQ 官方推荐的新接入方式；5.x broker 仍兼容 TCP，但既然 5.x gRPC 路径实测可用，无需退回旧协议。
- 若 5.x 路线被下述风险否决，回退顺序是“5.3.2 broker + 4.9 TCP 客户端”（broker 保持 5.x），最后才是完整降级 4.9.x 服务端。

## 实测结论（详见 mq-spike.md）

| 能力 | 结果 |
| --- | --- |
| send（带 event_id/tenant_id/occurred_at/version） | 通过，1000 条顺序发送 p50 4.66 ms / p95 6.16 ms |
| consume（push，消费组语义） | 通过，1000 条约 2.81 s 消费完成 |
| retry | 通过，delivery_attempt 递增；配置 `retryMaxTimes=3` 时第 4 次投递后进 DLQ |
| DLQ | 通过，`%DLQ%<group>` 可 `topicStatus` 查询并被独立消费组消费 |
| Redis 幂等 | 通过，同一 `event_id` 两条消息只处理 1 次 |
| 连接重试：producer / proxy 重启 | 部分通过，故障期发送快速失败（不缓冲），恢复后首个成功 4.9 s |
| 连接重试：producer / broker 重启 | 部分通过，故障期快速失败，恢复 18.9 s（并发消费者场景 44.1 s）|
| 连接重试：push consumer / broker 重启 | 通过，路由恢复后立即续消费，消息不丢 |
| 连接重试：push consumer / proxy 重启 | **不通过**：90 s 内未自愈，proxy 持续返回 `50001 NullPointerException (ReceiveMessageActivity)` 与 `40015 cannot find client settings`，需重启消费者进程 |
| pull 消费（`SimpleConsumer.receive(16, 10)`）基线 | 通过，发送后 6.6 s 收到，0 错误 |
| 连接重试：pull consumer / proxy 重启 | **同一实例不自愈**：90 s 内 45 次轮询全部失败（`50001`/`40015`）；关闭并新建 `SimpleConsumer`（同组）后，积压消息在 121.1 s 收到，重建后实际恢复约 2 s（另含固定 5 s 设置上传等待） |
| 连接重试：pull consumer / broker 重启 | **通过**：producer 恢复（18.1 s）后同一实例立即收到消息，0 错误，无需重建 |

## 消费模式实测与看门狗

### 为什么选 pull（`SimpleConsumer`）

第二轮用同一套实验（长驻 producer + 单消费者，`podman stop/start` proxy 与 broker）测了 pull：

| 场景 | 同一 `SimpleConsumer` 实例 | 销毁并重建实例 |
| --- | --- | --- |
| proxy 重启 | 90 s 内 45 次 `receive` 全部失败（`50001`/`40015`） | 重建后积压消息在约 2 s 内收到（另有固定 5 s 设置上传等待） |
| broker 重启 | 自愈，producer 恢复（18.1 s）后立即收到消息 | 不需要（重建后轮询为空，因为消息已被消费） |
| 基线 | 消息 6.6 s 收到，0 错误 | — |

结论：**push 与 pull 在 proxy 重启后都做不到实例级自愈**，所以“能否自愈”不能作为二者分界。选 pull 的理由是故障后的恢复动作可控且可观测：

1. **重建便宜且确定**：pull 的消费进度在 broker 的队列 offset 上，不在客户端长连接/推送流里。关闭旧实例、新建同组 `SimpleConsumer` 后从 offset 继续，实测 2 s 级恢复；push 只能重启整个消费进程，且无法从进程内判断“推送流已坏”。
2. **轮询天然提供存活信号**：`receive` 的返回值就是 `last_consume_at`，空闲与失败都是显式状态。push 的 listener 不回调时，应用无法区分“没有消息”和“会话已坏”。
3. **流量低**：事件是加速器（权威状态在 `cp_` 表，数据面另有 30 s 轮询兜底），不需要 push 的长连接推送与客户端流控；每 5 s 一次空轮询的成本可忽略。
4. **ack 时机可控**：只在处理成功/判定重复后 ack，失败消息留在不可见窗口内等 broker 重投，语义与幂等桥接一致。

不选 push 的原因：proxy 重启后 90 s 内不自愈且无进程内恢复手段；push 回调的并发/流控对本项目是额外复杂度；push 并没有更强的一次性语义（同样是 at-least-once，仍要靠 Redis 去重）。`PushEventConsumer` 保留在代码中仅作为 spike 记录和对照。

实现要点（`app/mq/consumer.py::PullEventConsumer`）：

- `invisible_seconds` 最小 **10 s**，小于 10 会被 proxy 以 `40011 the invisibleTime is too small` 拒绝；默认 30 s。
- `startup()` 后必须等待客户端设置异步上传完成再首次 `receive`，否则 proxy 报 `50001 NullPointerException (ReceiveMessageActivity:63)` / `40015`；默认等待 5 s（实测安全）。
- 失败消息不 ack，成功与重复消息才 ack。

### 看门狗（`app/mq/watchdog.py`）

`ConsumerWatchdog` 持有一个 pull consumer，每 `poll_interval_seconds`（默认 5 s）调用一次 `receive_batch`，维护：

- `last_consume_at`：最后一次收到非空批次的时间（warm-up 时初始化为启动时间）。
- `idle_seconds`、`backlog`、`consecutive_receive_errors`、`rebuilds`、`rebuild_failures`、`stall_reason`。

停滞分为两类，标签、指标与日志分开：

1. **`stall_receive_error`（报错型）**：连续 `receive_error_threshold`（默认 3）次 `receive` 异常。覆盖 proxy 重启这类立即报错的故障；日志 `mq.watchdog.stall_receive_error`，hint=check network/proxy；计数 `mq_consumer_stalled_total{reason="receive_error"}` / `mq_consumer_rebuild_total{reason="receive_error"}`。
2. **`stall_silent`（静默型）**：连接正常但不再有消息。判定来源：
   - **canary**：超过 `canary_timeout_seconds`（默认 180 s）未收到 canary（且最近 timeout 内有成功发送）；
   - 或空闲 ≥ `idle_threshold_seconds`（默认 300 s）且 backlog 探针 ≥1。

   日志 `mq.watchdog.stall_silent`，hint=check subscription/routing；计数 `...{reason="silent"}`。

**canary 心跳**（`app/mq/canary.py`）是静默停滞的主探针：每 `canary_interval_seconds`（默认 60 s）往消费者订阅的每个 topic 发一条 `event_type=canary` 的固定消息。消费者在 **dedupe 与业务 handler 之前**识别、ack 并丢弃它，只更新 `CanaryTracker`；canary 因此不占 Redis 去重键（白名单）、不进业务处理、不写审计。它只需要 SDK 的普通 send/consume，不依赖 broker admin 能力。发送端自身失联或持续发送失败、最近 timeout 内没有成功发送时不据此判停滞，避免把“canary 发不出去”误判为消费中断。

重建动作：ERROR 日志（按原因分事件）+ 上述计数，关闭旧实例，用工厂新建一个 `SimpleConsumer`；成功则清零错误计数、刷新 `last_consume_at`，并重置 canary 静默窗口（避免每次轮询都重建）。**连续 3 次重建失败**：`mq_consumer_rebuild_failures_total`、`mq_consumer_fatal_total`，ERROR `mq.watchdog.fatal`，调用 `on_fatal`（默认 `SystemExit(1)`）让容器退出、由编排器重启。

存活探针：`liveness_ok` 在 `stalled` 或 `fatal` 时为 false；`healthz_fragment()` 输出 `status=ok|stalled|fatal`、`live`、`stall_reason`、canary 快照及完整状态，供 `/healthz` 与指标导出使用。

**backlog 探针是可选的补充**（`mqadmin consumerProgress` 的 offset 差值），需要 broker CLI 权限；没有它时静默停滞仍由 canary 覆盖，因此 M3 不再把“没有 backlog 探针”当作静默停滞不可发现的状态。

### admin offset 路径评估（lag = max_offset − 本地 progress）

曾评估用 gRPC 直接取每队列 max offset 作为主探针，结论是 **5.3.2 proxy 不可行**（实验见 `docs/mq-spike.md` §5.3）：

- 协议里 `QueryOffset(policy=END)` 就是每队列 max offset、`GetOffset` 是消费位点，但直连 proxy（带完整 client metadata）实测两者均 `UNIMPLEMENTED`；`QueryRoute`/`QueryAssignment` 正常。
- SDK 不封装这两个 RPC；`Message` 丢弃 `queue_id`/`queue_offset`；`receipt_handle` 只有当前消息的队列位点，没有队列尾部。
- Python 包没有 admin client（`admin.proto` 只有 `ChangeLogLevel` 且生成模块不可导入）；Java AdminClient 走 remoting，不引入 JVM 依赖。

因此 backlog 继续由 `mqadmin`（可选）提供，canary 是必备的静默停滞探针；若 proxy 将来实现 `QueryOffset(END)`，可在 `app/mq/backlog.py` 增加 gRPC 探针直接算 lag。

明确不做的：不在 watchdog 内做业务重试（重试交给 broker 的 `retryMaxTimes`）、不自动重放 DLQ、不在重建时改变消费组（同组重建才能从原 offset 续消费）。

## 生产者失败分级

事件按“丢了会怎样”分三层，写入 M3 设计：

### Tier A：不可丢（`cp.release.activated`、`cp.semantic.changed`）

- 业务事务内同时写 **local outbox 表**（与状态变更同一次 commit），事务成功即事件“已承诺”。
- 独立 relay 轮询 outbox 发送，**只有 broker ack 后才标记 sent**；失败保留待下次重试。
- 数据面额外每 **30 s 轮询 `release_version`** 作为兜底：事件只是加速器，不是唯一通道。即使 outbox relay 长时间故障，数据面仍能通过版本轮询收敛。
- 因此 Tier A 的 MQ 发送失败不阻塞业务事务，也不允许“事务成功但事件永久丢失”。

### Tier B：可丢但必须记账（`query.completed`、`query.slow`）

- 进程内重试 **3 次**，指数退避（建议 0.2 s / 0.4 s / 0.8 s，含抖动）。
- 3 次仍失败则丢弃，但必须 WARN 日志 + 计数 `mq_send_dropped_total{event_type}`。
- 该层事件丢失只影响体验（如完成通知、慢查询统计），不影响查询结果与审计。

### 审计日志：绝不经 MQ（红线）

`dp_audit_query_log`（尤其是 006 越权、导出、发布动作）**必须在业务事务内同步写库**。不得为了“解耦”把审计事件投递到 MQ：MQ 是 at-least-once 且可能丢/延迟/重放，审计要求的是“业务成功则记录必然存在”。这是不可协商的边界。

## 重试与死信（DLQ）处置

- 业务消费组统一显式设置 **`retryMaxTimes=3`**（`mqadmin updateSubGroup -r 3`），即最多 4 次投递；实测重投间隔约 20 s/跳（约 1、21、41、61 s），第 4 次失败后进入 `%DLQ%<group>`。不使用默认 16 次——那会把死信拖到小时级。
- **告警**：DLQ 出现新消息即告警到值班（按组/主题计数），不等待人工发现。告警只负责“叫醒人”，不触发任何自动重放。
- **保留 7 天**：broker `fileReservedTime=168`（小时）。注意这是 **broker 级 commitlog 文件年龄**，不是按主题的 TTL，实际删除以文件为单位，因此是“约 7 天”的上界。删除前由日巡检任务输出汇总日志（条数、`event_type` 分布、最早/最晚时间），供确认是否需要重放；该任务在 5 天龄时先给出“即将过期”汇总，避免删除时才发现。
- **重放方式**（人工、先演练）：M3 不自造 CLI，统一用 `mqadmin`。
  - 只读盘点：用 `mqadmin`（或控制台）按 `%DLQ%<group>` 查看条数、`event_type`、message_id 与时间范围；不写库、不消费。
  - 人工重投：先 dry-run 列出将重投的 message_id/event_type 并二次确认，再走运维既有的 `mqadmin` 重投流程，按原 `event_id` 投回原业务 topic；消费者侧 Redis 去重保证不会重复生效。
  - 绝不与告警联动自动重放：DLQ 往往意味着代码/数据问题，自动重放只会放大故障。



- 主链路可以按 5.x gRPC 客户端设计，但必须把“发送失败由调用方重试/落库补偿”作为前提：SDK 在 broker/proxy 故障时不缓存消息，直接抛 `AioRpcError`/`NotFoundException`/`InternalErrorException`。
- **proxy 重启不是透明运维操作**：producer 能自愈；运行中的 consumer（push 与 pull 都一样）会卡在设置丢失的坏循环。M3 依靠看门狗在进程内重建 pull consumer 来吸收这类重启，因此代理重启后无需人工滚动重启消费者，但必须保证 watchdog 与 canary 心跳真实生效（canary 发送端、消费者白名单、tracker 缺一不可）；不能把 proxy 当作可随时重启的无状态组件。
- 消费者退出策略是“重建 3 次仍失败就退出容器”，依赖编排器（K8s restartPolicy / compose restart）拉起；没有编排器时进程会直接退出，这是有意的失败可见化。
- Tier A 的 outbox relay 与数据面 30 s 版本轮询是 MQ 之外的第二条通道；上线前必须验证“relay 全停 5 分钟，数据面仍能拿到新版本”。
- 审计日志同步写库会略微增加业务事务时长；这是为满足不可丢失要求付出的确定成本。
- 重投节奏由 proxy/broker 控制，客户端策略里的 `next` 延迟不改变实际可见间隔：实测固定约 20 s 一跳，默认 16 次重投会拖到小时级。需要快速死信必须显式配置 `retryMaxTimes`（`mqadmin updateSubGroup -r`），并接受 20 s/次的节奏。
- 主题必须先创建：代理对不存在的主题缓存 40402，之后即使建好也要等缓存过期或重启 proxy。compose 用一次性 `mqinit` 在建 proxy 之前建主题。
- 客户端不在 PyPI、无版本化发布，升级只能钉 commit；需要把升级视为代码评审事件，并保留 4.9 TCP 回退预案。

## 何时重评

- 官方把 Python gRPC 客户端发布到 PyPI 并有稳定版本（≥5.1.x）后，改用包依赖并复测。
- 上游修复 proxy 重启后 consumer 设置丢失/`ReceiveMessageActivity` NPE，重新跑 `docs/mq-spike.md` 的重启实验。
- 需要事务消息、顺序消息、定时消息等本 spike 未覆盖的能力时。
- 事件量或可靠性要求超出单 broker 本地 compose（如需多副本、跨 AZ、Exactly-Once 语义）时。
- 4.9 TCP 客户端出现可用 manylinux wheel 且 5.x 路线风险不可接受时。

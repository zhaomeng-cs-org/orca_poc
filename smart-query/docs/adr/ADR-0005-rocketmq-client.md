# ADR-0005：RocketMQ 事件总线客户端选型（5.x gRPC vs 4.9.x TCP）

- 状态：Accepted（有条件）
- 日期：2026-12-29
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

## 后果

- 主链路可以按 5.x gRPC 客户端设计，但必须把“发送失败由调用方重试/落库补偿”作为前提：SDK 在 broker/proxy 故障时不缓存消息，直接抛 `AioRpcError`/`NotFoundException`/`InternalErrorException`。
- **proxy 重启不是透明运维操作**：producer 能自愈，但运行中的 push consumer 会卡在设置丢失的坏循环。M3 部署必须约定“proxy 重启后滚动重启消费者”，或等上游修复后重评；不能把 proxy 当作可随时重启的无状态组件。
- 重投节奏由 proxy/broker 控制，客户端策略里的 `next` 延迟不改变实际可见间隔：实测固定约 20 s 一跳，默认 16 次重投会拖到小时级。需要快速死信必须显式配置 `retryMaxTimes`（`mqadmin updateSubGroup -r`），并接受 20 s/次的节奏。
- 主题必须先创建：代理对不存在的主题缓存 40402，之后即使建好也要等缓存过期或重启 proxy。compose 用一次性 `mqinit` 在建 proxy 之前建主题。
- 客户端不在 PyPI、无版本化发布，升级只能钉 commit；需要把升级视为代码评审事件，并保留 4.9 TCP 回退预案。

## 何时重评

- 官方把 Python gRPC 客户端发布到 PyPI 并有稳定版本（≥5.1.x）后，改用包依赖并复测。
- 上游修复 proxy 重启后 consumer 设置丢失/`ReceiveMessageActivity` NPE，重新跑 `docs/mq-spike.md` 的重启实验。
- 需要事务消息、顺序消息、定时消息等本 spike 未覆盖的能力时。
- 事件量或可靠性要求超出单 broker 本地 compose（如需多副本、跨 AZ、Exactly-Once 语义）时。
- 4.9 TCP 客户端出现可用 manylinux wheel 且 5.x 路线风险不可接受时。

# RocketMQ 5.x gRPC Python 客户端 Spike（M3 前置）

日期：2026-12-29　分支：`smq-m3`（从 `smq-m2` 起）　结论见 [ADR-0005](adr/ADR-0005-rocketmq-client.md)

本 spike 只验证客户端与 MQ 语义，**不接入业务主链路**，不改 SSE/`cp_`/`dp_`。

## 1. 版本与环境

| 项 | 值 |
| --- | --- |
| server 镜像 | `apache/rocketmq:5.3.2`（amd64，383,759,549 B ≈ 366 MiB） |
| 客户端包 | `rocketmq-python-client` **5.1.2**，来自 `apache/rocketmq-clients` `python/`，commit `22971d39f07736af41dc96e8e84cc2e64ff81a58` |
| 客户端依赖 | `grpcio` / `grpcio-tools` / `protobuf 7.37.1` / `opentelemetry-*` |
| Python | 3.12.12（Windows 11 宿主；客户端为纯 Python，可跨平台） |
| 容器 | Podman 5.7.1（WSL machine，16 vCPU / 约 47 GiB 可用） |
| gRPC 端口 | proxy 容器内 **8081**（不是 8080；8080 是 remoting），宿主发布为 `localhost:8081` |
| 镜像拉取 | 经企业代理 `proxyhk.huawei.com:8080`。首次拉取因代理 MITM 根证书不在 Podman VM 信任库而 TLS 失败；将华为根 CA 导入 VM 的 `/etc/pki/ca-trust/source/anchors/` 后成功。未单独计时，数百 MB 量级、分钟级。 |

> PyPI 上的 `rocketmq-client` 0.1.0 **不可用**（只有协议生成骨架），必须从 Apache 仓库按 commit 安装。`pyproject.toml` 的 `mq` extra 已固定该 commit。

## 2. 启动 MQ 栈

compose 增补：[`deploy/docker-compose.mq.yml`](../deploy/docker-compose.mq.yml)，broker 配置：[`deploy/rocketmq/broker.conf`](../deploy/rocketmq/broker.conf)。

```bash
# 默认栈（PG/Redis）+ MQ 栈
cd smart-query
COMPOSE_PROJECT_NAME=smq podman compose \
  -f deploy/docker-compose.yml -f deploy/docker-compose.mq.yml up -d

# 或 docker compose（Makefile 的 mq-* 目标）
make mq-up
```

服务与端口：

| 服务 | 端口 | 说明 |
| --- | --- | --- |
| mqnamesrv | 9876 | 名称服务 |
| mqbroker | 10909/10911 | `brokerIP1=mqbroker`，供 compose 网络内客户端解析 |
| mqinit | 一次性 | 在 proxy 启动前创建 spike 主题并配置重试组 |
| mqproxy | **8081** | gRPC 入口；`--` 8080 是 remoting，不要映射错 |

`mqinit` 创建的主题：`smq-spike-send/consume/retry/dlq/idempotent/bench`；重试组 `smq-spike-retry-group`、`smq-spike-dlq-group`（`retryMaxTimes=3`，自定义重试策略 `[10s,20s,30s]`）。

本机 `podman compose` 调用的外部 provider（`docker-compose.exe` v5）在当前宿主会挂起，因此实验用等价 `podman run` 命令完成（见 §8）。compose 文件本身已用 `docker-compose config --quiet` 校验通过；`mqinit` 的 `$` 已按 compose 规则转义。

## 3. 客户端安装与测试

```bash
cd smart-query/backend
uv sync --extra mq
# 无 MQ 时：MQ 测试默认 skip；单元测试始终运行
uv run pytest tests/test_mq_envelope.py tests/test_mq_dedup.py -q
# 有 MQ 时：
uv run pytest tests/test_mq_spike.py --run-mq -v
# 或
make mq-test
```

`--run-mq`（或 `SMQ_MQ_TESTS=1`）打开 `@pytest.mark.mq`。默认 CI 无 MQ 时自动跳过。

## 4. 四件事实测

### 4.1 send

`RocketMqProducer.send_event` 写入 `event_id`、`tenant_id`、`occurred_at`、`version` 为 RocketMQ user property，同时写入 JSON body。实测返回 `message_id`，主题 `smq-spike-topic`：

```
SENT message_id:01010101010000AF940B450B6A00000000
```

### 4.2 consume

PushConsumer 订阅同一主题，消费组内单实例消费；收到 envelope 后字段与发送端一致（含 `occurred_at`）。消费组语义按 RocketMQ 默认集群消费：同组多实例分摊队列，不同组各收一份。

### 4.3 retry（重投次数与间隔）

默认组（`retryMaxTimes=16`），消费者始终返回 `ConsumeResult.FAILURE`：

| delivery_attempt | 相对首次投递 |
| --- | --- |
| 1 | 0.0 s |
| 2 | 20.0 s |
| 3 | 39.9 s |
| 4 | 59.9 s |
| 5 | 99.9 s |

结论：**可见重投间隔约 20 s 起，后段拉长**。客户端设置里虽有自定义 `next=[1,2,3]s`，实际到达间隔仍约 20 s —— 间隔由 proxy/broker 的最小不可见时间与重试调度决定，客户端 `backoff_policy` 的 `next` 不改变实际节奏。

配置 `retryMaxTimes=3` 后：

```
DELIVER 1 @1.3s, 2 @21.3s, 3 @41.2s, 4 @61.2s
```

即 **最大投递次数 = `retryMaxTimes + 1`**（3 次重试 + 首次投递），第 4 次仍失败后进 DLQ。`--run-mq` 测试用 `retryMaxTimes=1` 验证两次投递，约 21 s 完成。

### 4.4 DLQ

配置 `retryMaxTimes=3` 的组，失败消息进入 `%DLQ%smq-spike-dlq-group`：

```bash
mqadmin topicStatus -n mqnamesrv:9876 -t '%DLQ%smq-spike-dlq-group'
# broker-a  0  0  3  ...      -> Max Offset = 3
```

用独立消费组订阅 `%DLQ%smq-spike-dlq-group`，成功收到并 ack 3 条（`delivery_attempt=6` 为 DLQ 侧元数据）：

```
DLQ MSG 0101010101000079240B450C8400000000 6 dlq-me
DLQ MSG 0101010101000019C40B450CC500000000 6 dlq-me
DLQ MSG 01010101010000C7FC0B450CF100000000 6 dlq-me
TOTAL 3
```

**DLQ 可查询、可消费，消息不丢。** 查询侧用 `mqadmin`，消费侧用普通 gRPC 消费组。

### 4.5 Redis 消费幂等

`app/mq/dedup.py`：`SET smq:mq:dedup:{event_id} 1 NX EX 86400`。

- 首次投递 claim 成功 → 处理；重复投递 claim 失败 → 直接 ack，不重复处理。
- 处理抛异常时 `DEL` 该 key，保证 broker 重投仍会执行（否则会把重试误判为重复而丢弃）。
- 实测：同一 `event_id` 发两条消息，处理器只执行 1 次，key 在 Redis 中存在（TTL 24 h）。

## 5. 连接重试与自愈（选型分水岭）

实验方法：长驻 producer/consumer，`podman stop/start` 对应容器，记录失败语义、失败耗时与恢复时间。发送为同步调用，SDK **不缓存**故障期消息。

| 场景 | 故障期行为 | 自愈 |
| --- | --- | --- |
| producer，proxy 重启 | 立即抛 `AioRpcError UNAVAILABLE`（首次 1.81 s，之后 ~0 s） | 是：proxy 启动命令后 **4.9 s** 首个发送成功 |
| producer，broker 重启 | 先 `InternalErrorException 50001 connect to mqbroker:10911 failed`（9.03 s），随后 `NotFoundException 40402 no topic route`（快速失败） | 是：broker 启动后 **18.9 s** 恢复；与运行中 consumer 同时存在时实测 **44.1 s**，期间出现 `40014 TopicMessageType validate failed` 过渡错误 |
| push consumer，broker 重启 | 消费暂停；消息留在 broker | 是：broker 恢复后立即续消费，新消息 0 s 内收到，无丢失 |
| push consumer，proxy 重启 | 持续 `50001 NullPointerException (ReceiveMessageActivity:63)` + `40015 cannot find client settings for this client`，约 1 s/次热循环 | **否**：90 s 内未恢复，需重启消费者进程；消息仍在 broker，重启后可消费 |

补充：proxy 重启后，`SimpleConsumer.receive` 也会持续 `50001 NullPointerException`；新建 `PushConsumer` + 新消费组在旧主题上可正常工作。该状态不一致未完全根因定位，已作为风险写入 ADR-0005。

**结论：producer 连接层可自愈，push consumer 在 broker 重启下可自愈，但 proxy 重启会破坏运行中的 consumer 会话。** 这直接决定了运维约束：proxy 重启必须伴随消费者滚动重启，不能当无状态组件处理。

### 5.1 pull（`SimpleConsumer`）对照实验

第二轮用 `SimpleConsumer.receive(16, 10)`（每轮最多 16 条、不可见 10 s，10 s 是服务端最小值）重跑同一组重启实验，主题 `smq-pull-restart3`，日志关键行：

```
KEY SENT before @6.4s
INFO RECV before-3f76a8 @6.6s after_errors=0
KEY BASELINE (True, 0)
KEY PHASE proxy_restart
KEY PROXY_UP 0.0s
KEY PROXY_SEND True 4.1s
KEY PROXY_SELFHEAL (False, 45)
KEY PROXY_REBUILD_START
INFO RECV afterproxy-7e64b8 @121.1s after_errors=0
KEY PROXY_REBUILT (True, 0)
KEY PHASE broker_restart
KEY BROKER_SEND True 18.1s
INFO RECV afterbroker-f84006 @152.8s after_errors=0
KEY BROKER_SELFHEAL (True, 0)
```

| 场景 | 结果 |
| --- | --- |
| 基线 | 消息 6.6 s 收到，0 错误 |
| proxy 重启 | **同一实例不自愈**：90 s 内 45 次轮询全部失败；关闭后新建同组 `SimpleConsumer`，积压消息在 121.1 s 收到（含 5 s 设置上传等待，实际恢复约 2 s），0 错误 |
| broker 重启 | **同一实例自愈**：producer 恢复（18.1 s）后立即收到消息，0 错误，无需重建 |

结论：pull 与 push 都无法在 proxy 重启后实例级自愈，但 pull 的重建是确定、廉价、可从原 offset 续消费的；broker 重启对 pull 透明。**因此 M3 选 pull**（低消费量、需要显式的存活/backlog 信号），并用看门狗承担重建。push 保留为对照。

### 5.2 看门狗与 canary 心跳

`app/mq/watchdog.py` 的 `ConsumerWatchdog` 托管 pull consumer：每 5 s 轮询，记录 `last_consume_at`。停滞按原因分两类，指标与日志分开：

| 类型 | 触发 | 指标 | 日志与提示 |
| --- | --- | --- | --- |
| `receive_error` | 连续 3 次 `receive` 异常（proxy 重启快路径） | `mq_consumer_stalled_total{reason="receive_error"}`、`mq_consumer_rebuild_total{reason="receive_error"}` | ERROR `mq.watchdog.stall_receive_error`，hint=check network/proxy |
| `silent` | ① 超过 3 分钟未收到 canary（canary 仍在正常发送）；或 ② 空闲 ≥300 s 且 backlog ≥1 | `...{reason="silent"}` | ERROR `mq.watchdog.stall_silent`，hint=check subscription/routing |

**canary 心跳**（`app/mq/canary.py`）：独立守护线程每 60 s 往消费者订阅的每个 topic 发一条 `event_type=canary` 的固定消息；消费者在 dedupe 与业务处理**之前**识别并直接 ack 丢弃，只回调 `CanaryTracker.mark_received`。因此 canary 不写 Redis 去重键（白名单）、不进业务 handler、不写 `dp_audit_query_log`。若 3 分钟内一条 canary 都没收到（且最近 timeout 内有成功发送），判定 `stall_silent` → ERROR + 重建。canary **不需要任何 broker admin 能力**，是 proxy 只答不收、订阅/路由静默失效时的唯一可靠探针。发送端自身失联或持续发送失败（最近 timeout 内无成功发送）时不据此判断消费者，避免把“canary 发不出去”误判成消费停滞。

backlog 探针（`mqadmin consumerProgress` 的 offset 差值）是**可选补充**：它需要 broker CLI 权限，只覆盖“有积压但空闲”的场景；没有它时静默停滞仍由 canary 覆盖。连续 3 次重建失败退出容器（`SystemExit(1)`）；`liveness_ok` 在 stalled/fatal 时为 false，`healthz_fragment()` 给出 `status=ok|stalled|fatal`、`stall_reason=receive_error|silent` 与 canary 快照。

### 5.3 admin offset 路径评估（lag = max_offset − 本地 progress）

结论：**5.3.2 的 gRPC proxy 做不到，不能作为主探针。** 实测如下：

1. 协议层存在所需 RPC：`MessagingService` 的 `QueryOffsetRequest` 带 `message_queue` 与 `query_offset_policy`（`BEGINNING/END/TIMESTAMP`），`END` 语义上就是每队列 max offset；`GetOffsetRequest(group, message_queue)` 返回消费位点。若可用，lag 可直接逐队列相减。
2. 直连 proxy（`127.0.0.1:8081`，带 SDK 同样的 `x-mq-client-id`/`x-mq-language`/`x-mq-protocol`/`x-mq-client-version`/`authorization` metadata）：
   - `QueryRoute` 正常（20000，返回 4 个队列及 broker-a）；
   - `QueryAssignment` 正常（OK，队列 id=-1 表示全队列）；
   - `QueryOffset(END)`、`QueryOffset(BEGINNING)`、`GetOffset` 对每个队列都返回 `StatusCode.UNIMPLEMENTED`（`Method apache.rocketmq.v2.MessagingService/QueryOffset is unimplemented`）。
   - 缺少 metadata 时是 `40017 CLIENT_ID_REQUIRED`，不是协议/参数问题；补全后仍是 UNIMPLEMENTED，说明 proxy 未实现该 RPC。
3. Python SDK 层也没有替代：SDK 只封装上述业务 RPC，不调用 `QueryOffset`/`GetOffset`；`Message` 解析时丢弃 proto 里的 `queue_id`/`queue_offset`；`receipt_handle` 实测格式为 `0 <ts> 10000 6 0 broker-a <queueId> <queueOffset> <id>`，只能拿到“刚收到这条消息的队列位点”，拿不到队列尾部，无法据此算 lag。
4. Python 包里没有 admin client：`grpc_protocol/admin.proto` 只有 `ChangeLogLevel`，且生成模块的 import 是坏的（顶层 `import admin_pb2`）；Java 的 AdminClient（走 remoting 10911）才能直接读 max offset，但项目不引入 JVM 依赖。

因此本项目的 backlog 仍由 `mqadmin consumerProgress`（broker admin CLI）提供，作为**可选**补充；静默停滞的**主探针是 canary**。若将来 proxy 实现了 `QueryOffset(END)`，可直接在 `app/mq/backlog.py` 增加一个 gRPC 探针并把 `lag = max_offset − 消费位点` 接进看门狗，无需改协议或表结构。

## 6. 延迟与吞吐（1k 条）

单机、单 broker、单 proxy，顺序同步发送 1000 条（约 200 B JSON，含 4 个元数据属性）：

| 指标 | 值 |
| --- | --- |
| send 总耗时 | 4.94 s（约 202 msg/s） |
| send p50 | 4.66 ms |
| send p95 | 6.16 ms |
| send p99 | 7.90 ms |
| send max | 72.41 ms |
| consume 1000 条（含启动） | 2.81 s（约 355 msg/s） |

该数字只用于确认“可用”，不是容量基线；broker/proxy 本轮各给 256–512 MiB 堆。

## 7. 失败与绕坑记录

1. **镜像 TLS**：企业代理 MITM，Podman VM 不信任根 CA。把 `Huawei Web Secure Internet Gateway CA V2` 等根证书导入 VM 后 `update-ca-trust`。
2. **PyPI 包是空壳**：`pip install rocketmq-client` 装到 0.1.0，仅有 `foo.py`，无法收发。改用 git commit + `--no-build-isolation`（setup.py 导入 `protobuf`，需先装依赖与 setuptools）。
3. **proxy 端口**：gRPC 在 **8081**；映射成 `8081:8080` 会打到 remoting，表现为能连上但路由查询 40402。
4. **broker 配置路径**：镜像内没有 `/home/rocketmq/conf/`，配置需挂到 `/home/rocketmq/rocketmq-5.3.2/conf/broker.conf`，否则 broker 启动即 `NoSuchFileException`。
5. **Windows 路径转换**：Git Bash 会把 `podman ... -c /home/...` 的 `/home` 转成 `D:/tools/git/home`，需 `MSYS_NO_PATHCONV=1`（仅手工实验；compose 不受影响）。
6. **brokerIP1 用未解析主机名会 NPE**：broker 先于网络别名就绪时，`MessageExt.socketAddress2ByteBuffer` 空指针。确保 compose 同网络、`mqbroker` 从一开始可解析；必要时用稳定 IP。
7. **主题必须先建**：proxy 对不存在的主题缓存 40402（`topicRouteServiceCacheExpiredSeconds=300`），建好后仍可能 5 分钟内不可用，需重启 proxy 或等缓存过期。compose 用 `mqinit` 在 proxy 前建主题。
8. **重试间隔不可压缩**：即使客户端/组策略写 1 s，实际约 20 s/次；快速验证 DLQ 需把 `retryMaxTimes` 调到 1–3。
9. **broker 重启后的 40014**：路由恢复初期可能报 `TopicMessageType validate failed`，重试数秒后消失。
10. **consumer 会话不等价于连接**：TCP/HTTP2 连接恢复不代表消费设置恢复（40015），见 §5。
11. **pull 的不可见时间最小 10 s**：`receive(max, 5)` 会被 proxy 拒绝：`40011 the invisibleTime is too small. min is 10000`。该错误会被误读成“消费停滞”，做实验时先确认参数。
12. **`SimpleConsumer` 启动后不能立刻 `receive`**：客户端设置异步上传，过早轮询报 `50001 NullPointerException (ReceiveMessageActivity:63)` / `40015 cannot find client settings`。实测等待 5–6 s 后稳定；`PullEventConsumer` 默认 `settings_wait_seconds=5`。

## 8. 本机直跑等价命令（podman compose 不可用时的回退）

```bash
# 网络与卷
podman network create smq-mqnet
podman volume create smq_mqbroker_store

# namesrv
podman run -d --name smq-mqnamesrv --network smq-mqnet -p 9876:9876 \
  -e JAVA_OPT_EXT='-server -Xms256m -Xmx256m -Xmn128m' \
  apache/rocketmq:5.3.2 sh mqnamesrv

# broker（配置用 podman cp 放进容器，避免 WSL 下 bind mount 不可读）
MSYS_NO_PATHCONV=1 podman create --name smq-mqbroker --network smq-mqnet \
  -p 10909:10909 -p 10911:10911 \
  -e NAMESRV_ADDR=mqnamesrv:9876 \
  -e JAVA_OPT_EXT='-server -Xms512m -Xmx512m -Xmn256m' \
  -v smq_mqbroker_store:/home/rocketmq/store \
  apache/rocketmq:5.3.2 sh mqbroker -c /home/rocketmq/rocketmq-5.3.2/conf/broker.conf
podman cp deploy/rocketmq/broker.conf \
  smq-mqbroker:/home/rocketmq/rocketmq-5.3.2/conf/broker.conf
podman start smq-mqbroker

# 建主题（必须在 proxy 之前）
MSYS_NO_PATHCONV=1 podman exec smq-mqbroker sh -c \
  'cd /home/rocketmq/rocketmq-*/bin && ./mqadmin updateTopic \
   -n mqnamesrv:9876 -c DefaultCluster -t smq-spike-send -r 4 -w 4'

# proxy（gRPC 8081）
podman run -d --name smq-mqproxy --network smq-mqnet -p 8081:8081 \
  -e NAMESRV_ADDR=mqnamesrv:9876 \
  -e JAVA_OPT_EXT='-server -Xms256m -Xmx256m -Xmn128m' \
  apache/rocketmq:5.3.2 sh mqproxy -n mqnamesrv:9876
```

> 该回退路径要求 `mqnamesrv`/`mqbroker` 与 proxy 在同一自定义网络且有可解析的主机名；否则 broker 注册失败或 proxy 建系统主题失败（`create system broadcast topic ... failed`）。

## 9. 对应代码与测试

| 内容 | 位置 |
| --- | --- |
| envelope（四字段契约） | `backend/app/mq/envelope.py` |
| 生产者 | `backend/app/mq/producer.py` |
| 推送消费者 + 幂等桥接 | `backend/app/mq/consumer.py` |
| pull 消费者（M3 选择） | `backend/app/mq/consumer.py::PullEventConsumer` |
| 消费者看门狗 | `backend/app/mq/watchdog.py` |
| canary 心跳与 tracker | `backend/app/mq/canary.py` |
| 运行时装配（canary + watchdog 线程） | `backend/app/mq/runtime.py` |
| Redis 去重 | `backend/app/mq/dedup.py` |
| 单元测试（envelope / dedup） | `backend/tests/test_mq_envelope.py`、`test_mq_dedup.py` |
| 单元测试（canary） | `backend/tests/test_mq_canary.py` |
| 单元测试（pull / watchdog） | `backend/tests/test_mq_watchdog.py` |
| 集成测试（send/consume/retry/DLQ/幂等） | `backend/tests/test_mq_spike.py` |

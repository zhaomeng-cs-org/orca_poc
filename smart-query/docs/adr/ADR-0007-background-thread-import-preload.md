# ADR-0007：后台线程首次 import 的第三方模块必须在启动入口预热

- 状态：Accepted
- 日期：2026-12-29
- 相关：ADR-0005（RocketMQ 客户端）、`docs/verification-m3-brokers.md`

## 背景

M3 真 broker 主链路验证时，query-svc 启动后 `mq-consumer-watchdog` 线程直接退出，
`/healthz` 的 `mq_consumer` 不再存活。根因不是 broker，而是 Python 3.12 的
import 机制：

- `rocketmq` 包的 `__init__` 会循环地导入 producer / consumer 子模块，导入图本身
  不是线程安全的；
- 看门狗线程首次构建 `PullEventConsumer` 时 `import rocketmq...`，金丝雀线程首次
  构建 `RocketMqProducer` 时也 `import rocketmq...`，两个线程同时进入同一张导入图；
- Python 3.12 的 per-module import lock 在这种循环导入 + 多线程竞争下抛出
  `_DeadlockError`，看门狗线程启动即死。

只修 `rocketmq` 不够：`asyncio.to_thread`（Tier B 发布、outbox relay、导出对象存储、
密码校验）同样在后台线程里执行首次 import，例如 passlib 在第一次 `verify` 时才加载
argon2 handler 和 `argon2` 包。任何"第一次 import 发生在后台线程"的第三方模块都有
同类风险，只是触发概率不同。

## 决策

1. 新增统一预热入口 `app/core/preload.py`：
   `preload_background_thread_imports()` 显式 `import` 所有会被后台线程首次导入的
   第三方模块，清单 `BACKGROUND_THREAD_MODULES` 按代码实际调用点枚举并注释来源。
2. 启动入口在启动任何线程（含 asyncio 默认 executor 的首次使用）之前调用它：
   - ASGI 服务：`app/core/app_factory.py` 的 lifespan 第一段；
   - 独立导出 worker：`app/export/worker.py` 的 `main()`；
   - `ConsumerRuntime.start()` 保留一次防御性调用，覆盖不经 app 工厂直接启动的用法。
3. **规则**：任何后台线程中首次 import 的第三方模块，必须加入
   `BACKGROUND_THREAD_MODULES` 并在启动入口预加载。新增此类调用点时，先补清单再写
   代码；缺失可选依赖时预热静默跳过，由功能点按原有方式报错。
4. 回归测试 `backend/tests/test_mq_watchdog.py` 断言预热发生在
   `ConsumerRuntime` 线程 `start()` 之前，并校验清单包含 RocketMQ 子模块；注释与本
   ADR 互相指向。清单本身只是文档，**执法由
   `backend/tests/test_thread_import_guard.py` 负责**：子进程安装 `sys.meta_path`
   观察器，跑启动预热与 watchdog/canary/轮询/executor 约 1 秒，任何非主线程发起的
   import 都判红。需要放宽时，正确做法是改成启动入口预加载，而不是往白名单里加模块。

## 后果

- 启动时多一次性导入若干模块（毫秒级，且多数本来就会在首个请求时导入），换来
  后台线程不再参与首次 import。
- 清单是手工维护的：新增后台线程 / `asyncio.to_thread` 调用点时容易漏。代码评审需
  对照本条规则；测试只保证"清单中的模块都预热了、且先于线程启动"，无法自动发现
  未列入清单的新模块。
- 可选 extra 缺失时预热不报错，因此不能把预热当作依赖完整性检查。

## 何时重评

- Python 未来版本使 import 机制对循环导入 + 多线程安全（需以真实 broker 启动验证为
  准），可简化该入口；
- 引入新的后台线程实现（线程池、Temporal 同步 activity、第三方消费者）时，重新核对
  清单；
- 预热清单增长到影响启动时延，改为按服务裁剪并记录各服务的实际后台线程导入面。

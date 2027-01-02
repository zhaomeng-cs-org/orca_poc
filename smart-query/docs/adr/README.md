# 架构决策记录（ADR）

凡偏离外部契约、修改数据模型（Alembic 迁移）或引入新组件/依赖/基础设施，先在本目录新增 ADR，再实现。编号从 ADR-0001 连续递增，文件名 `ADR-NNNN-short-title.md`；每条至少包含背景、决策、后果、何时重评。

| 编号 | 标题 | 状态 |
| --- | --- | --- |
| [ADR-0001](ADR-0001-deterministic-intent-plan-format.md) | intent / plan / format 走确定性实现 | Accepted |
| [ADR-0002](ADR-0002-deterministic-tool-invocation.md) | 工具由编排层确定性调用并硬限次数 | Accepted |
| [ADR-0003](ADR-0003-forbidden-sql-returns-006.md) | 越权 SQL 使用 SMQ-DP-006 | Accepted |
| [ADR-0004](ADR-0004-import-concurrency-gate.md) | 语义导入按 model 互斥并限制全局并发 | Accepted |
| [ADR-0005](ADR-0005-rocketmq-client.md) | RocketMQ 客户端选型：5.x gRPC + pull 消费 + 看门狗（条件接受） | Accepted |
| [ADR-0006](ADR-0006-transactional-outbox.md) | Tier A 事务性 outbox 与独立 relay | Accepted |
| [ADR-0007](ADR-0007-background-thread-import-preload.md) | 后台线程首次 import 的第三方模块在启动入口预热 | Accepted |
| [ADR-0008](ADR-0008-export-reguards-sql.md) | 导出始终用当前安全层重新守卫，并逐页记录真正执行的 SQL | Accepted |
| [ADR-0009](ADR-0009-rocketmq-git-dependency-build-isolation.md) | 锁文件不入库时，git 依赖在 CI 构建期的供应链风险与处置 | Accepted（有条件） |
| [ADR-0010](ADR-0010-datasource-verification.md) | 数据源验证 API（复用 datasource:write）与 Doris 启用口径 | Accepted |
| [ADR-0011](ADR-0011-doris-415-readonly-and-dialect.md) | Doris 4.1.5 只读判定、参数绑定与日期函数口径 | Accepted |

相关证据：`docs/m2-report.md`（确定性通过率）、`docs/perf-m2.md`（压测基线）、`docs/mq-spike.md`（RocketMQ 四件事与重启实验）。

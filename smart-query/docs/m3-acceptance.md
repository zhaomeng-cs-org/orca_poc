# M3 验收清单（给评审）

用途：评审逐项勾选，不接受“已验证”三个字。每一项给出**验证方式**（谁、在什么环境、跑了什么）
与**证据文件路径**（可点开复核）。本文件是**交付验收**，不是运维上线检查单
（后者见 [`pre-launch-checklist.md`](pre-launch-checklist.md)）。

- 基线：`main` head `0caad96`（合并后 `origin/main` 的 `git rev-parse origin/main` 前 7 位），
  迁移单 head `202612301000`。**#8 与 #9 是产品代码变更，原代码基线 `99ca798` 作废；此前的
  文档提交不改变代码基线。** #8 = 导出审计缺口修复（`format` / `snapshot_load` 失败也留行，
  `backend/app/export/activities.py`）；#9 = 映射型 `snapshot_load` 失败补 `stage`。
- 三条测试数字各自按自身基线与命令记录，不相加、不互相替代：
  - **本地（`#8`/`#9` 之后，head `0caad96`）**：隔离测试库 + 独立 Redis db、真实 PostgreSQL 16.13 +
    Redis 7，命令 `pytest -n 4` → **471 passed / 4 skipped**；`make ci` 全绿。
  - **QA 回归（基线 `a5a063e`）**：真实 PostgreSQL 16 + Redis、隔离测试库，命令 `pytest -n 4` →
    **537 passed / 9 skipped**。
  - **独立复验（执行基线代码 blob `54309f4`）**：隔离测试库 + 独立 Redis db、真实 PostgreSQL 16 +
    Redis 7，命令 `pytest -n 4` → **467 passed / 4 skipped**。
- **当前代码基线：head `0caad96`（`main`）。** head `0caad96` 的代码状态对应 run `52720986007`
  （该 run 的 head 是 `ddd1f57`，差异仅文档）。原 `99ca798` 的 push run `52710319594`
  （四个 job 全部 success）**作废为代码基线**，只作为 `#8`/`#9` 之前的历史 run；迁移单 head
  仍为 `202612301000`。
- **历史 run（已被后续 head 取代）**：head `b9e1cd0` 及其之前的 CI run（四个 job 全部 success —
  `ruff + mypy`、`pytest -n 4`、`OpenAPI + SSE drift`、`frontend lint + vue-tsc + test + build`）
  均属历史，只作为过程记录留在 [`ci-first-run.md`](ci-first-run.md)；不要再把其中任一 run 号
  当作当前基线。
- **`b9e1cd0` 的文档增量：未复审 / 无需复审。** 该提交只改
  `docs/pre-launch-checklist.md`、`docs/m3-acceptance.md`、`docs/m3-delivery-report.md`、
  `docs/adr/ADR-0005-rocketmq-client.md`、`README.md` 五个文档，无代码、测试、迁移或
  OpenAPI 变更；它不新增验收证据，也不表示这些文字经过 QA/架构复审。验收结论仍以代码
  变更及其对应 CI run 为准。
- 装 `mq` extra 时的 9 skipped = 6 条真实 RocketMQ spike（未加 `--run-mq`）+ 3 条 LiteLLM live smoke。

**验证口径规则（固定，逐项必填）**

每一项在“当前状态/验证方式”里必须写明结论来自哪里，**只能二选一，不许留空**：

- `CI 已验证（run <id>）` —— 该断言在 GitHub Actions 的对应 job 里真实执行并通过，附 run id；
- `仅本地验证（<环境 + 命令/记录>）` —— 只在交付方环境跑过，CI 未覆盖、或 CI 尚未跑到该步骤。

CI 只是重跑同一批 Makefile 目标，**不等于“本地绿 = CI 绿”**；首次 run 52658814505（历史）的失败与
修复过程见 [`ci-first-run.md`](ci-first-run.md)。尚未勾选 [x] 的项也必须填这一行，缺什么、
为什么不能算数要写清楚。

> **基线口径（固定）**：run id 一律按“**当前基线 + 历史**”两段式书写——当前基线写具体 head
> （能查到真实 run id 时一并写出），历史只写“历史 run（已被后续 head 取代）”。后续 docs-only
> 提交会把基线往前推时，保持此格式，不要退回单一 run 号。

### 最终验收结论（QA 签字 + 独立复验，2026-12-30）

**结论：可以合并。** 以下两份证据分别记录，互不替代。

**证据一：QA & Perf Reviewer 最终签字（稍后到达）**

**QA & Perf Reviewer 的复验在 `54309f4` 上完成；签字消息因投递延迟于稍后到达**（QA 消息 id
`msg_651e4a4e3c16`，2026-12-30 签收落地）。签字到达前，验收侧并行启动了独立只读复验 worker
作为补充证据（见证据二）；**QA 签字结论晚于独立复验到达**，两段各自独立记录，不合并为
“双证据通过”。

- `stage`：针对 `54309f4`（基线 `a5a063e`；diff 23 文件全在 `smart-query/`，产品代码零改动）。
- 结论原文：**“可以合并”**。
- 环境：真实 PostgreSQL 16 + Redis，隔离测试库。
- 范围与结论：**P1–P8 通过** —— P1 指纹 a–f 全过（七个字段逐一直改库、provider 也拦、已发布快照
  改 host 后 `POST /turns` 由 200 转 422、仅改 name/description 不重置、NULL 指纹老行不误判、
  409 `SMQ-DS-006`、迁移往返 + 单头）；P2 导出通过（422 且 `dp_export_task` / `dp_export_sql`
  零新增、提交后降级仍被 provider 拦）；P3 / P8② 前端通过；P5 / P6 通过；QA 回归基线
  `a5a063e` 上 **537 passed / 9 skipped**。结论：**可以合并**。
- 遗留（不阻断合并）：1 个决策项（`fetch_page` 两个非执行异常未落审计行）与 3 个非阻断项。
- **QA 未验证 / 未覆盖**：CI run 的 runner 记录本身、真实 Doris/MinIO/Temporal/Nginx 拓扑、
  内网 npm 源、真实浏览器 E2E。

**证据二：独立只读复验 worker（只测不改）**

**独立复验通过（2026-12-30）**：复验对象为代码 blob `54309f4`（复验期间工作区推进到 `2a9f17f`，
逐个核对下列 7 个文件的 blob 与 `54309f4` 一致）：

- `backend/app/datasources/availability.py`
- `backend/app/services/datasources.py`
- `backend/app/export/service.py`
- `backend/app/export/activities.py`
- `backend/alembic/versions/202612301000_cp_datasource_config_fingerprint.py`
- `frontend/src/components/ErrorPanel.vue`
- `frontend/src/views/admin/SemanticModelsView.vue`

**上述 blob 与 `54309f4` 相同。** 复验范围 P1–P8；口径为 **`仅本地验证（独立复验）`**，不是
`CI 已验证`：隔离测试库、真实 PostgreSQL 16 + Redis 7（复验使用独立测试库与独立 Redis db），
命令 `pytest -n 4`（执行基线代码 blob `54309f4`）→ **467 passed / 4 skipped**；`ruff` / `mypy` / `vue-tsc` / 前端
**50 tests + build** 全绿。**未覆盖**：真实 Temporal 工作流、真实浏览器 E2E。

**复验执行者**：独立只读复验 worker（只测不改、独立测试库 / 独立 Redis db）——非 QA 签字。

> 两份证据的 passed/skipped 口径不同（独立复验（执行基线代码 blob `54309f4`）
> `467 passed / 4 skipped`；QA 回归（基线 `a5a063e`）`537 passed / 9 skipped`），各自按自身运行配置记录，不相加、不互相替代；与上文交付方自查
> （如 `#8`/`#9` 之前的 `453 passed`，head `99ca798`）的差异保留为过程记录。

### PR #8 最终 QA 签字（导出审计缺口修复，2026-12-30）

**结论：可以合并。** 这是对 PR #8 的单独复核，与上文 M3 整体验收签字（`54309f4` / `a5a063e`）
不是同一次，单独记录、互不替代。

- **证据**：PR #8 复核报告——`format` 失败行 `executed_sql` 与 `dataset.calls` 中该页实收 SQL
  逐字节一致（值为 `WITH __smq_export_page AS (...) LIMIT 2 OFFSET 0`）、
  `error_code=SMQ-COMMON-500`、`details={"stage":"format","audit_kind":"page"}`、
  `row_count IS NULL`；`snapshot_load` 行 `executed_sql IS NULL` 且重抛同一异常实例；五类场景
  各恰好每页一行（总行数 COUNT+page=2）；append-only 用八字段前后快照验证只新增 1 行；既有
  三条路径 `details` 仍只有 `audit_kind`。
- **head**：`d898499`（`origin/hotfix/m3-audit-qa`）。

**如实记录（范围与已知问题）**

1. 字面 `git diff 54309f4..d898499` 为 11 个文件；其中 PR #8 的三个提交（`86668db` / `fe2bc9a` /
   `d898499`）才是 5 个预期文件，其余 README 与 5 个 docs 来自区间内的文档提交，产品代码零变更。
   验收口径按 hotfix 三提交收窄，不把 11 文件写成 PR #8 范围。
2. `test_migration_0007_downgrade_restores_legacy_columns` 首次全量失败、单跑与后续全量均未
   复现，未归因；建议在干净库上复跑留证。
3. 预执行 stage 现在覆盖 permission → snapshot_load → verify_identity；`_load_task` 失败发生在
   `try` 之前不落审计行（该场景没有 page 尝试），属文档边界。

| # | 验收项 | 状态 |
| --- | --- | --- |
| 1 | `dp_query_sql` 四态落库与导出 `turn_id` | [x] |
| 2 | 真实 RocketMQ 主链路 | [x] |
| 3 | MinIO 真实实例导出 + 预签名 15 分钟 | [~] 本地真实 MinIO 已验证；compose 整栈/控制台/15 分钟墙钟未验 |
| 4 | Doris 五项真实 smoke | [ ] **BLOCKER** |
| 5 | Temporal/MinIO/Nginx 真实拓扑导出 | [ ] |

---

## 1. `dp_query_sql` 四态落库与导出 `turn_id` — [x]

**验证口径**：`仅本地验证（QA 签字 + 独立复验）`（2026-12-30）
—— 证据一：QA & Perf Reviewer 针对 `origin/smq-m3` @ `54309f4`（基线 `a5a063e`，产品代码零改动），
在真实 PostgreSQL 16 + Redis、隔离测试库上复核 P1–P8 并签字“可以合并”，QA 回归基线
`a5a063e` 上 **537 passed / 9 skipped**；证据二：独立只读复验 worker（只测不改、独立测试库 /
独立 Redis db）在代码 blob `54309f4`、真实 PostgreSQL 16 + Redis 7 下以 `pytest -n 4` 复跑
本项断言，执行基线代码 blob `54309f4` 上 **467 passed / 4 skipped**，并逐个核对 7 个文件
blob 与 `54309f4` 一致；两份证据见上文
“最终验收结论”。历史 run（`52707957956` / `52707964219`，head `b9e1cd0`，已被后续 head
取代）的 `pytest -n 4` job 也在真实 PostgreSQL 16 + Redis 7 service 上执行过本项自动化断言并全过；
`OpenAPI + SSE drift` job 同时确认导出契约产物与在线 schema 不漂移。更早的独立 QA 签字
（`679f658`）是**本地真实环境复验**，不属于 CI，也**不代表当前 head**，见下。

**验证方式**

- 环境：真实 PostgreSQL 16.13（`localhost:5433`）+ 真实 Redis 7（`localhost:6380`）。
  测试库由 `backend/tests/conftest.py` 每 session `DROP DATABASE … WITH (FORCE)` 后重建，
  `pytest -n 4` 下每个 worker 使用独立 `smq_test_gwN`，互不干扰。
- 独立 QA 签字（基线 `679f658`）：QA 在 `679f658` 独立复验并出具**“清除 `dp_query_sql` 阻断”**
  结论——真实 PostgreSQL 16/Redis、隔离库、只测不改；两条原探针在加强断言后通过；
  扩展边界 5 条通过；四态全库双向 drift 零错位；导出与权限快照回归通过。
  **签字范围仅到 `679f658`**：其后的 `c0e0f52`、`b57a6af`、`7232b28`、`a8f7ddc`
  属于加固与增量（`details` 合并、写入守卫边界、导出再守卫与逐页审计、参数化边界），
  **未再经 QA 复验**，不能理解为 QA 签的是最终 head。
- 交付方本地复跑（自查，非 QA 签字）：在真实 PG16/Redis + 隔离测试库上执行
  `cd backend && uv run pytest -n 4 tests/test_query_sql_audit.py tests/test_query_sql_write_guard.py tests/test_export.py -q`，
  结果 `35 passed, 2 warnings in 23.43s`。覆盖
  `queued/running/succeeded/failed`（阻断/超时/执行失败/成功）四态落库、
  `details` 合并写入、`drop_unknown_refs` 终态净化，以及导出每页审计携带
  来源 `turn_id`（`turn_id` 不存在时写 NULL 并记入 `details.stale_refs`）。
  同一 head（`#8`/`#9` 之后的 `0caad96`）的交付方自查全量结果为 `pytest -n 4` → `471 passed / 4 skipped`
  （隔离测试库 + 独立 Redis db）；`#8`/`#9` 之前的 `453 passed`（head `99ca798`）仅作过程记录；
  最终独立复验（执行基线代码 blob `54309f4`）结果为 `467 passed / 4 skipped`（见上文“最终验收结论”）。

**证据文件**

- `backend/tests/test_query_sql_audit.py` —— 四态、`prepare/finish` 合并、`re_guarded`/`policy_diff`。
- `backend/tests/test_query_sql_write_guard.py` —— 终态写入必须经过净化的结构守卫（防回退启发式）。
- `backend/tests/test_export.py` —— 导出逐页审计、`turn_id` 关联、`COUNT(*)` 行（`page_no=0`、`audit_kind=count`）。
- `backend/tests/test_export_sql_audit.py` —— `dp_export_sql` append-only 与 stale ref 处理。

## 2. 真实 RocketMQ 主链路 — [x]

**验证口径**：`仅本地验证`（Podman + 真实 `apache/rocketmq:5.3.2`，命令与输出见
`docs/verification-m3-brokers.md`）。CI 不装 `mq` extra、不传 `--run-mq`，6 条 spike
按设计 skip，因此 **CI 不覆盖本项**；这一项永远是本地实测口径。

**验证方式**

- 环境：Podman 5.7.1 + `apache/rocketmq:5.3.2`（namesrv/broker/proxy，gRPC `127.0.0.1:8081`）、
  真实 PostgreSQL 16 与 Redis 7，独立库 `smq_verify_m3` + Redis 逻辑库 3。
- 验证内容：activation 与 `cp_outbox` 同事务；relay 投递后 `mqadmin queryMsgByKey` 可查；
  消费后 Redis 去重键与 release 缓存前进；同 `event_id` 重投幂等；broker 停机时 30 s 轮询兜底
  （实测 17.4 s 感知、51.8 s canary 恢复）；`outbox.pending_stuck_over_2m` 由 0→3；
  Tier B 断链不阻塞 SSE。
- 结论：**已验证（2026-12-29，可放行）**。现场发现并修复 Python 3.12 后台线程并发 import
  的 `_DeadlockError`，见 ADR-0007。

**证据文件**

- `docs/verification-m3-brokers.md` —— 逐条命令、输出片段、耗时、结论总览。
- `docs/verification-m3-brokers/healthz-query-svc.json` —— 当时 `/healthz` 完整快照
  （`outbox`、`release_sync`、`mq_consumer`、`mq_metrics`；唯一本地代理地址已脱敏，无凭据）。
- `scripts/verify-mq-mainlink.sh` —— 可复用的连续主链路验证脚本（不要求 CI 运行）。

## 3. MinIO 真实实例导出 + 预签名 15 分钟 — [~] 本地已验证（部分）

**验证口径**：`仅本地验证`。2026-12-30 起，本环境改用**本地已有的
`cgr.dev/chainguard/minio:latest`**（官方 `minio/minio` / `minio/mc` 仍拉取 403），
真实 MinIO 已启动并跑通一次完整导出；仍未覆盖 compose 整栈、浏览器控制台与
15 分钟墙钟。

**当前状态**

- compose 已切到 `cgr.dev/chainguard/minio:latest`（uid 65532、无 shell/`mc`），
  `user: "0"` 仅供本地命名卷；`minio-init`/`mc` 已删除，桶由应用首次上传时惰性创建
  （`S3Storage._ensure_bucket`，单测
  `test_export_storage_creates_bucket_lazily_on_first_write`）。
- **真实 MinIO 实测（2026-12-30）**：MinIO 容器 `:9000` API / `:9001` 控制台 +
  真实 Temporal（host 网络）+ 本地 PostgreSQL 快照；目标桶 `smq-exports-live`
  **事先不存在**。执行 `ExportQueryWorkflow` 后：任务 `succeeded`、3 页、48 字节；
  桶被自动创建且只含该对象；对象为 UTF-8 BOM + `id,amount` + 5 行；`head` 返回 48。
- **预签名**：`GET` 预签名 URL 返回 `200` 且内容与对象一致；用 `expires_in=1`
  签名后等待 3 秒返回 `403 Request has expired`；篡改签名返回
  `403 SignatureDoesNotMatch`；匿名访问返回 `403 AccessDenied`。TTL 900 时
  URL 带 `X-Amz-Expires=900`。
- **仍未验证**：`docker-compose.export.yml` / `docker-compose.full.yml` 一键起栈
  （本次是等价的手工容器）；`:9001` 控制台页面与浏览器下载；生产对外预签名域名；
  15 分钟墙钟（只验证了签名过期的服务端行为）；Chainguard 镜像未固定 digest。
- 自动化证据仍是 **`FakeStorage`** 契约测试，CI 不启动真实 MinIO。

**缺什么**

1. MinIO 生产镜像来源与**固定 digest**（本机使用本地缓存的 `latest`）。
2. compose 整栈复跑（`make export-up`，确认无 `minio-init` 也能首次建桶）。
3. 浏览器/HTTP 可达的预签名域名（不是容器内 `minio:9000`；生产通常是外部域名或已配置的回调地址）。
4. 15 分钟墙钟：同一 URL 等待 >15 分钟后应 403，重新轮询拿到新链接。

**怎么复验**

```bash
make export-up                      # Chainguard 镜像；无 minio-init，首传自动建桶
# 创建一次导出并走完工作流，然后：
curl -s <progress-url> | jq -r .download_url      # 浏览器打开，确认 200 + CSV 内容
sleep 901
curl -sI "<同一 download_url>"                    # 期望 403（签名过期）
```

把命令输出、HTTP 状态与下载文件头两行贴进本节后，才能勾选 [x]。

## 4. Doris 五项真实 smoke — [ ] **BLOCKER**

**验证口径**：`仅本地验证`，且**未完成**——现有证据全部是 mock（`test_datasource_doris.py`
的 aiomysql mock），CI 跑的也是同一批 mock 用例，**mock 通过不构成真实验证**，本项不能因
CI 变绿而勾选。需要 owner 提供真实 Doris 2.1 后按本节“怎么复验”逐条记录。

**当前状态**

- **未完成。** 本环境没有 Doris 实例，也没有 owner 提供的连接信息。现有证据全部基于
  mock：`backend/tests/test_datasource_doris.py` 的模块 docstring 明写
  “aiomysql mocked; no real Doris available”，只验证适配器边界（探活 SQL、只读会话、
  错误映射、类型归一化），不能证明目标版本 2.1 的实际行为。
- `verification_status` 因此保持 `unverified`，健康检查里的 `checks.datasources`
  也不会把 mock 结果提升为已验证。
- 问数面已硬拦截：未验证的 Doris 数据源在管理端读取模型中为
  `query_available=false`、`unavailable_reason="datasource_unverified"`，创建 turn 返回
  422（`error.details.reason="datasource_unverified"`），执行器提供者重查后也会拒绝；
  前端数据源选择器（语义模型表单）新建时只列 `query_available=true` 的项；编辑既有模型时，
  原数据源若已不可用仍会显示并标注“问数不可用”，避免保存无关改动时静默丢失绑定。即“Doris 路由默认关闭”
  在服务端生效，不会因前端绕过而打到未验证实例。

**缺什么**：owner 提供一个可连的 Doris 2.1 实例（host/port/只读账号），以及五项 smoke 的
预期结果定义（探活、元数据读取、受限 SELECT、超时/取消、错误码映射）。

**怎么复验**：在 owner 环境用只读账号注册数据源 → 执行 `POST /api/v1/admin/datasources/{id}/test`
记录探活结果 → 完成五项 smoke 后按 `docs/pre-launch-checklist.md` 第二节第 11 步用**手工 SQL**
把 `verification_status` 置 `verified`（M3 没有写该字段的 API；测试直接改库不算证据）→
按五项逐条记录请求、响应与耗时；把输出与变更单附在本节后勾选。**不得**用 mock 结果代替。

## 5. Temporal/MinIO/Nginx 真实拓扑导出 — [ ]

**验证口径**：`仅本地验证`，且只覆盖片段：ASGI + `FakeStorage` 的进程内断言，以及
`nginx:1.27-alpine nginx -t` 的**语法检查**（2026-12-29，本地）。CI 不启动 Nginx/Temporal、
不建镜像（workflow 明确不做镜像构建与部署），**CI 不覆盖真实拓扑**。

**当前状态**

- 仅完成 **ASGI + FakeStorage** 验证：导出 API、Temporal 客户端 handoff 的错误分支
  （不可达返回 503）、分页/CSV/审计逻辑都在进程内断言过。
- **部分验证**：真实 Temporal + 真实 MinIO（Chainguard 镜像）已手工串通一次导出
  （2026-12-30，见第 3 项）；但**未接 Nginx**，也未用 `docker-compose.full.yml` 一键起栈。
  Nginx 配置已用 `nginx:1.27-alpine nginx -t` 做**语法检查并通过**（2026-12-29），
  但没有真实请求观察 SSE 断流/缓冲行为。
- 本项剩余依赖：compose 整栈（Nginx + query-svc + worker + Temporal + MinIO）与 SSE 实测。

**怎么复验**：`docker compose -f deploy/docker-compose.full.yml up -d` 后，从
`http://localhost:8080` 登录并创建导出，确认：Nginx → query-svc → Temporal → export-worker
→ MinIO 全链路；用浏览器 DevTools 确认 SSE 逐条到达而非一次性到达；导出完成后从预签名
链接下载。把拓扑图、容器 `ps`、请求时间线和下载结果附在本节后勾选。

---

## CI 覆盖不到的项

CI 全绿只代表“自动化门禁”通过（`ruff + mypy`、`pytest -n 4`、`OpenAPI + SSE drift`、
前端 `lint + vue-tsc + test + build`）。下面这些**不在 CI 覆盖范围内**，不要因为
run（head `b9e1cd0`，已被后续 head 取代）是绿的就把它们当作已验收：

| 项 | 状态 | 为什么 CI 不覆盖 | 失败会怎样 / 怎么发现 |
| --- | --- | --- | --- |
| 真实 RocketMQ 主链路（第 2 项） | 仅本地验证（Podman + 真实 broker，2026-12-29） | CI 不装 `mq` extra、不传 `--run-mq`，6 条 spike 按设计 skip | 发送/消费/重投/DLQ/看门狗任一坏掉，CI 不会红；上线后靠 `/healthz` 的 `mq_consumer` / `outbox` 指标与 broker 告警发现 |
| 真实 MinIO 导出 + 预签名（第 3 项） | 本地真实 MinIO 已验证（2026-12-30，Chainguard 镜像；compose 整栈/控制台/15 分钟墙钟未验） | CI 只跑 `FakeStorage` 契约测试，不验证真实 S3 兼容、预签名域名与过期 403 | 导出下载 403/404、签名提前失效；CI 不会红，上线后首次导出人工验证 |
| Doris 五项 smoke（第 4 项，**BLOCKER**） | 未验证（全 mock） | CI 跑的是 `aiomysql` mock，只能证明适配器边界 | Doris 方言在真实 2.1 上不可用或超时/取消行为不同；上线前必须按本节复验 |
| Temporal/MinIO/Nginx 真实拓扑（第 5 项） | 部分（真实 Temporal + 真实 MinIO 手工串通；无 Nginx、无 compose 整栈、`nginx -t` 语法） | workflow 明确不做镜像构建与部署，不启动这些服务 | SSE 被缓冲、导出链路断在 Temporal/MinIO；CI 不会红，需按 `deploy/docker-compose.full.yml` 端到端跑一次 |
| 前端镜像构建 | 未完成（本环境容器内 npm 源不可达） | CI 只做 lint/typecheck/test/build，不建镜像 | 构建机无 npm 源时镜像构建失败；CI 不会红，首次有源构建机时补记 |
| 真实浏览器 E2E | 未做 | CI 只跑 Vitest 与构建 | 登录→问数→导出在真实浏览器中的交互问题 CI 发现不了 |

**另**：`ruff + mypy` / `pytest -n 4` / `OpenAPI + SSE drift` / 前端
`lint + vue-tsc + test + build` 这四类检查已由历史 run（`52707957956` / `52707964219`，
head `b9e1cd0`，已被后续 head 取代）在 CI 上验证，本地与 CI
跑的是同一批 Makefile 目标；但这不等于上面这些真实外部依赖项也通过了。

---

## 已知缺口（不在五项 blocker 内，但评审应知道）

- **已知问题一：审计写入失败时该页可能整页无行。** `_record_failed_page` 只用
  `contextlib.suppress(SQLAlchemyError)` 抑制审计写入异常（`backend/app/export/activities.py`），
  这是 best-effort 设计；若审计写入抛出的是非 `SQLAlchemyError` 异常，该页就没有审计行。
  后果：导出失败时该页在 `dp_export_sql` 中查不到记录，事后无法从审计表还原“哪个阶段失败”；
  现状：原业务异常仍会向上抛出（不被吞掉），排查仍需应用日志，本次不修。
- **已知问题二：`test_missing_references_are_nulled_and_annotated` 单独运行会失败、`pytest -n 4` 才绿。**
  单独运行在 `_tenant_id()` 处失败（`assert tenant is not None`，`default` tenant 由同 session 的
  其它用例创建），属既有测试隔离性问题，非 #8/#9 引入。后果：定向单跑该用例会红，误判为回归；
  现状：`pytest -n 4`（每 worker 独立库、顺序覆盖）下通过，保留为已知问题，本次不修。
- 前端**未展示**导出详情里的 `re_guarded` / `policy_diff`：API 已返回（仅详情端点），
  类型已生成，页面没有渲染。验收时如需解释“导出为何与轮次 SQL 不同”，目前只能查审计表/API。
- `dp_export_sql` **没有清理作业**：表是 append-only，保留策略未定，M3 不运行清理任务。
  上线后需按增长量制定归档/分区方案（见上线前检查单“导出审计表增长”）。
- ~~`plan_pages` 的 `COUNT(*)` 未审计~~ —— **已补齐**：`plan_pages` 以 `page_no=0`、
  `audit_kind=count` 写入 `dp_export_sql`（`backend/app/export/activities.py`，
  `tests/test_export_sql_audit.py` 覆盖）。
- **multipart 三文件导入表单未做**：后端 `_multipart_payload` 接受 `tables` / `columns` / `metrics`
  三个命名文件，前端目前只有单文件 `file` 上传（一份 YAML 或 CSV）。需要三文件分离时走 API。
- **表/字段的页面级 CRUD 未做**：语义模型详情页可查看表、可增删改指标，但没有表/字段的
  新建、编辑、删除表单；这些操作仍走导入或 API。
- **真实浏览器 E2E 未做**：前端验证止于 Vitest 组件/逻辑测试与 `vue-tsc` + Vite 构建，
  没有 Playwright/Cypress 级别的登录→问数→导出真实浏览器回归。

## 与上线前检查单的分工

- 本文回答“交付物是否满足验收标准”，勾选依据是测试/现场记录。
- [`pre-launch-checklist.md`](pre-launch-checklist.md) 回答“运维第一次上线要准备什么、
  哪些操作必须人工确认、没验证的项会以什么形式出事”。两者不互相替代。

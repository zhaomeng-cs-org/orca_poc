# M3 第七块交付回报

日期：2026-12-30　分支：`smq-m3`　范围：部署骨架 + 最小 CI + 验收清单 + 上线前检查单。
本块**未改业务逻辑**；只新增交付物、配置与文档。

## 1. 镜像

| 镜像 | 构建文件 | 角色/内容 | 端口 | 用户 |
| --- | --- | --- | --- | --- |
| `smq/backend:${VERSION}` | `deploy/docker/backend.Dockerfile` | 一个镜像四种角色，运行时由 command 区分：`app.admin` / `app.query` / `app.export.worker` / `app.outbox.relay` | 8001 / 8002 | uid 10001（非 root） |
| `smq/frontend:${VERSION}` | `deploy/docker/frontend.Dockerfile` | Node 22 构建 → `nginx:1.27-alpine` 静态托管（不再跑 dev server） | 8080 | nginx 官方镜像（master root，worker 降权） |

- 后端多阶段：builder `uv sync --frozen --no-dev`，runtime 只拷 `.venv` + `app/` + `alembic/`，
  无编译器、无 uv、无 dev 依赖；`HEALTHCHECK` 调 `/app/healthcheck.py live`（打 `/healthz`）。
- 标签统一为 `smq/backend:${VERSION}` / `smq/frontend:${VERSION}`；compose 与 K8s 使用同一组名字，
  示例 `VERSION=1.0.0`（`Makefile` 的 `VERSION ?= 1.0.0`、K8s `kustomization.yaml` 的 `images:`）。
- 构建前置：`backend/uv.lock` 不入库，构建前需 `cd backend && uv lock`；`.dockerignore` 排除
  `.env`、`.venv`、`node_modules`、`dist`、tests/perf。

## 2. 端口

| 组件 | 容器内 | compose 宿主 | K8s |
| --- | --- | --- | --- |
| admin-svc | 8001 | 8001 | Service 8001 |
| query-svc | 8002 | 8002 | Service 8002 |
| frontend/Nginx | 8080 | 8080 | Service 8080 + Ingress |
| PostgreSQL 16 | 5432 | 5433 | `smq-postgres.smq.svc:5432` |
| Redis 7 | 6379 | 6380 | `smq-redis.smq.svc:6379` |
| Temporal / UI | 7233 / 8088 | 7233 / 8088 | `smq-temporal.smq.svc:7233` |
| RocketMQ proxy (gRPC) | 8081 | 8081 | `smq-rocketmq-proxy.smq.svc:8081` |
| RocketMQ namesrv | 9876 | 9876 | `smq-rocketmq-namesrv.smq.svc:9876` |
| MinIO | 9000 / 9001 | 9000 / 9001 | `smq-minio.smq.svc:9000` |
| LiteLLM | 4000 | 4000 | `smq-litellm.smq.svc:4000` |

## 3. 环境变量清单

完整分组见 README §17.3；K8s 非敏感项在 `deploy/k8s/configmap.yaml`，敏感项在
`deploy/k8s/secret.example.yaml`（仅占位符）。关键项：

- Secret：`SMQ_DATABASE_URL`、`SMQ_REDIS_URL`、`SMQ_JWT_SECRET`、
  `SMQ_BOOTSTRAP_ADMIN_PASSWORD`、`SMQ_STORAGE_SECRET`、`SMQ_LITELLM_API_KEY`。
- ConfigMap/环境：`SMQ_ENVIRONMENT`、`SMQ_LOG_*`、`SMQ_*_DB_POOL_*`、
  `SMQ_RBAC_FINGERPRINT_MODE`、`SMQ_MQ_*`、`SMQ_TEMPORAL_*`、`SMQ_STORAGE_*`
  （含 `SMQ_STORAGE_SECRET_REF=env:SMQ_STORAGE_SECRET`）、`SMQ_LITELLM_API_BASE`、
  `SMQ_TURN_*`、`SMQ_SSE_*`、`SMQ_EXPORT_*`、`SMQ_IMPORT_*`。
- 探针：`SMQ_HEALTHCHECK_PORT`（compose 设为 8001/8002）。

## 4. compose ↔ K8s 差异表

完整表在 README §17.6。结论：**镜像名、进程端口、`SMQ_*` 变量名完全一致**；
差异仅为编排层内容：

| 项 | Compose | K8s |
| --- | --- | --- |
| 中间件地址 | `postgres` / `redis` / `temporal` / `mqproxy` / `minio` / `litellm` | `smq-*.smq.svc`（端口一致） |
| 配置来源 | `environment:` + 开发默认值 | ConfigMap + Secret |
| 健康检查 | `healthcheck:` | `livenessProbe` + `readinessProbe` |
| 资源/副本 | 不限制 / 各 1 | requests+limits / 2-2-1-1-2 |
| 入口 | 宿主 8080 | Ingress + TLS → frontend |
| 迁移 | 手动 `make migrate` | `migrate-job.yaml` |
| 中间件生命周期 | compose 管理 | 平台提供，本目录只引用 |

权威：**compose 为本地开发权威，K8s 为部署权威**；上表“编排差异”之外的任何不同都算缺陷。

## 5. CI

- 实现：`smart-query/Makefile` 的 `ci`（及 `ci-lock` / `ci-lint` / `ci-frontend` /
  `ci-test` / `ci-contract`）；工作流 `.github/workflows/ci.yml` 四个 job 只调用这些目标。
- 代码基线（2026-12-30 更新）：`main` head `0caad96`（`git rev-parse origin/main` 前 7 位）；
  其 CI run 为 `52720986007`（该 run 的 head 是 `ddd1f57`，与 `0caad96` 仅文档差异）。
  **#8 与 #9 是产品代码变更，原代码基线 `99ca798` 作废；此前的文档提交不改变代码基线。**
  #8 = 导出审计缺口修复（`format` / `snapshot_load` 失败也留行），#9 = 映射型
  `snapshot_load` 失败补 `stage`。
- 本地结果（2026-12-30，head `0caad96`，`#8`/`#9` 之后）：隔离测试库 + 独立 Redis db、
  真实 PostgreSQL 16.13 + Redis 7，命令 `pytest -n 4` → **471 passed / 4 skipped**；
  `make ci` **全绿**；ruff/mypy、前端 lint/typecheck/test/build、OpenAPI+SSE 契约漂移全部通过。
- 记录：`docs/ci-first-run.md`。GitHub Actions **尚未首次运行**，README 措辞为
  “本地 make ci 通过，CI 待首次运行验证”。（2026-12-30 补记：历史 run `52663947650` 已四个
  job 全绿；CI 基线按 `m3-acceptance.md` 的“当前基线 + 历史”两段式记录——原 `99ca798` 的
  push run `52710319594`（四个 job 全部 success）作废为代码基线，只作为 `#8`/`#9` 之前的历史
  run，`b9e1cd0` 及其之前的 run 均属历史。）

## 6. 验收清单五项状态

`docs/m3-acceptance.md`：

1. `dp_query_sql` 四态与导出 `turn_id` — **[x]**，证据 3 个测试文件，真实 PG16/Redis、隔离库、只测不改，
   定向复跑 `35 passed`，交付方自查全量 `pytest -n 4` → `471 passed / 4 skipped`（head
   `0caad96`，`#8`/`#9` 之后；隔离测试库 + 独立 Redis db）；最终独立复验（执行基线代码 blob
   `54309f4`）`467 passed / 4 skipped`
   （见 §11）。
2. 真实 RocketMQ 主链路 — **[x]**，证据 `docs/verification-m3-brokers.md` +
   `docs/verification-m3-brokers/healthz-query-svc.json`。
3. MinIO 真实实例 + 预签名 15 分钟 — **[ ] BLOCKER**，镜像拉取 403，当前仅 FakeStorage/moto；
   本期 owner 已确认不提供镜像来源（见 §8）。
4. Doris 五项真实 smoke — **[ ] BLOCKER**，本期 owner 已确认不提供 Doris 2.1 实例（见 §8），
   仅 mock；数据源保持 `unverified`，路由关闭。启用路径见 ADR-0010（验证 API，首选）。
5. Temporal/MinIO/Nginx 真实拓扑导出 — **[ ]**，仅 ASGI + FakeStorage；Nginx 已过 `nginx -t`。

## 7. 上线前检查单三段覆盖

`docs/pre-launch-checklist.md`：

1. **环境前提**：Doris（本期 owner 确认不提供，路由关闭）、MinIO 镜像来源（本期不提供，
   导出按 S3 兼容接口交付）、代理与镜像源、Temporal/namespace、
   RocketMQ topic 与 DLQ 7 天、PG 独立 temporal 库、PG 备份与恢复演练、监控/告警接线、
   TLS 与域名、Redis 指纹键空间、密钥、镜像标签。
2. **必须人工确认的操作**：首次发布+激活、首次导出（手动点预签名链接）、DLQ 重放
   （统一 `mqadmin` 只读盘点 + 人工重投，先 dry-run；M3 不提供自造 CLI）、
   权限变更后指纹刷新、导出审计表增长、版本回滚演练（只加不删的迁移策略）。
3. **已知未验证项及风险后果**：13 条（4-1…4-13），逐条写“没验什么 → 可能出什么问题 → 怎么发现”。

## 8. owner 确认的交付口径与已知未验证项

**owner 答复（2026-12-30，原文引用）**：

> 2026-12-30：不提供 Doris 2.1 实例、不提供 MinIO 镜像来源，按既定口径交付。

据此本期交付口径，**不修改任何默认值、代码、测试或迁移**。该 2026-12-30 口径（含“不提供
Doris 2.1 实例”原文）为历史事实，**已被下方 2027-01-02 指令取代**，保留作基线：

- **MinIO/S3 导出**：按 S3 兼容接口交付，预签名仅在 moto 下验证，真实预签名未验；上线后
  首次配置由运维手工验证（检查单第 2 节第 5 步）。本期不再等待镜像来源；对应风险与止损见
  检查单 [4-1 MinIO 真实预签名 / 镜像 403](pre-launch-checklist.md)。
- **Doris（旧口径）**：方言适配保留但五项 smoke 未验，产品侧标注“仅 PG 已验证”，Doris 路由默认关闭
  直到 smoke 通过。数据源保持 `verification_status=unverified`、`query_available=false`，
  创建 turn 的 422 拦截保留；对应风险与止损见检查单
  [4-2 Doris 五项真实 smoke](pre-launch-checklist.md)。
- 检查单第 2 节第 11 步（Doris 置 `verified`）旧口径下**不执行**，条目保留；历史基线不动：
  此前“手工 SQL / M3 无 API”的记载不改，手工 SQL 仅保留为兜底。

**owner 指令（2027-01-02，取代上述 2026-12-30 口径）**：

> 目标版本改为 **Doris 4.1.5**，镜像 `docker.io/apache/doris:all-in-one-4.1.5`；五项 smoke 不再
> 等 2.1 实例，改在该 all-in-one-4.1.5 容器上由 QA 执行。

**当前生效口径（2027-01-02 起）**：Doris 通过验证 API（`POST /datasources/{id}/verify`，
`datasource:write`，ADR-0010）在 `docker.io/apache/doris:all-in-one-4.1.5` 容器上运行五项 smoke，
全过并由 QA 签字后置 `verified`，进入问数路由；verified gating（非 PG 方言须 `verified` 才可用）
与未验证 Doris turn 的 422 拦截均不变。旧 2026-12-30 口径与历史基线数字保留，但**已被 2027-01-02
指令取代**；不得把“不提供 Doris 4.1.5 实例”安到 2026-12-30 的旧话上（当时原话为不提供 2.1 实例）。

口径全文见 `docs/pre-launch-checklist.md` 第三节“owner 已确认的交付口径（2026-12-30）”。

## 9. 本块应做但未做的项

1. **真实 MinIO 验证**（blocker）：`minio/minio` / `minio/mc` 在 Docker Hub/Quay 均 403，未启动过真实 MinIO；
   预签名 15 分钟未在真实实例验证。
2. **Doris 五项真实 smoke**（blocker）：未在 docker.io/apache/doris:all-in-one-4.1.5 容器上执行，仅 mock。
3. **真实 Temporal + MinIO + Nginx 端到端导出**：未做；Nginx 只做了 `nginx -t` 语法验证。
4. **DLQ 重放 CLI**：M3 不做 CLI（运维已认 `mqadmin`，自造 CLI 多一份维护成本）；上线前检查单统一按 `mqadmin` 只读盘点 + 人工重投（先 dry-run）描述。
5. **前端镜像构建未在本环境完成**：容器内 `npm ci` 长时间无进展（依赖源不可达/极慢），
   构建被终止；宿主机 `npm ci && npm run build` 与后端镜像构建均通过。
6. **K8s 清单未 apply/dry-run**：环境无 kubectl；已用 YAML 解析校验，compose 用
   `podman compose config` 渲染校验。
7. **GitHub Actions 首次运行**：~~未触发~~（2026-12-30 补记：历史 run `52663947650`
   四个 job 全部 success，过程与修复记录见 `docs/ci-first-run.md`；原 `99ca798` 的 push run
   `52710319594`（四个 job 全部 success）**作废为代码基线**，只作为 `#8`/`#9` 之前的历史 run；
   当前代码基线为 `main` head `0caad96`，更早的 run 归入历史，分段见 `m3-acceptance.md`）。
8. **前端镜像 HEALTHCHECK**：Podman 默认 OCI 格式忽略 `HEALTHCHECK`；Docker 构建会写入，K8s 探针不依赖它。
9. 验收清单“已知缺口”中的业务侧项（前端未展示 `re_guarded`、`dp_export_sql` 无清理作业、
   multipart 三文件表单、表/字段页面级 CRUD、真实浏览器 E2E）不在本块范围，均已在
   `docs/m3-acceptance.md` 列明。

## 10. 本块实际执行的验证

- `make ci` 全绿（见 §5）。
- `podman build -f deploy/docker/backend.Dockerfile` 成功；容器内 `id` = uid 10001、
  `import app.admin.main, app.query.main` 成功、`alembic --version` = 1.20.1。
- `nginx:1.27-alpine nginx -t` 对 `deploy/nginx/{nginx.conf,conf.d/*}` 语法通过。
- `podman compose -f deploy/docker-compose.full.yml config` 渲染成功，镜像为
  `smq/backend:1.0.0` / `smq/frontend:1.0.0`。
- 全部 K8s YAML 与 `.github/workflows/ci.yml` 通过 YAML 解析。

## 11. 最终验收结论与 QA 过程记录（2026-12-30）

**结论：可以合并。** 两份并行证据分别记录，互不替代。

### 11.1 QA & Perf Reviewer 最终签字

**时间线：QA & Perf Reviewer 的复验在 `54309f4` 上完成；签字消息因投递延迟于稍后到达**（QA 消息
id `msg_651e4a4e3c16`，2026-12-30 签收落地）。等待期间，验收侧并行启动了独立只读复验 worker
作为补充证据（见 11.2）；**QA 签字结论晚于独立复验到达**，两段各自独立记录，不合并为
“双证据通过”。

- `stage`：针对 `origin/smq-m3` @ `54309f4`（基线 `a5a063e`；diff 23 文件全在 `smart-query/`，
  产品代码零改动）。
- 结论原文：**“可以合并”**。
- 环境：真实 PostgreSQL 16 + Redis，隔离测试库。
- 范围与结论：**P1–P8 通过** —— P1 指纹 a–f 全过（七个字段逐一直改库、provider 也拦、已发布
  快照改 host 后 `POST /turns` 由 200 转 422、仅改 name/description 不重置、NULL 指纹老行不
  误判、409 `SMQ-DS-006`、迁移往返 + 单头）；P2 导出通过（422 且 `dp_export_task` /
  `dp_export_sql` 零新增、提交后降级仍被 provider 拦）；P3 / P8② 前端通过；P5 / P6 通过；
  QA 回归基线 `a5a063e` 上 **537 passed / 9 skipped**。结论：**可以合并**。
- 遗留（不阻断合并）：1 个决策项（`fetch_page` 两个非执行异常未落审计行）与 3 个非阻断项。
- **QA 未验证 / 未覆盖**：CI run 的 runner 记录本身、真实 Doris/MinIO/Temporal/Nginx 拓扑、
  内网 npm 源、真实浏览器 E2E。

### 11.2 独立只读复验 worker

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
> `467 passed / 4 skipped`；QA 回归（基线 `a5a063e`）`537 passed / 9 skipped`），各自按自身运行配置记录，不相加、不互相替代。

### 11.3 PR #8 最终 QA 签字（导出审计缺口修复，2026-12-30）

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

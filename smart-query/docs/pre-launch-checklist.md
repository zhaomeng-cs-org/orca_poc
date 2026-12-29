# 上线前检查单（给运维）

这是**运维上线检查单**，不是验收清单。验收结论见 [`m3-acceptance.md`](m3-acceptance.md)。
本文件回答三个问题：环境要先准备好什么；哪些操作必须人工确认；哪些东西**没验证过**，
以及没验证会以什么形式出事、怎么发现。

勾选前请把“确认人 / 时间 / 证据（命令输出、截图、工单号）”写在每项后面。

---

## 一、环境前提（上线前必须就绪）

- [ ] **Doris 实例**：owner 提供可连的 Doris 2.1（host/port/只读账号），并完成
  `m3-acceptance.md` 第 4 项五项 smoke。未完成则数据源 `verification_status` 保持
  `unverified`，不要把 Doris 数据源接入生产问数。
- [ ] **MinIO 镜像来源**：交付环境 Docker Hub/Quay 均 403，必须提供**离线 tar**
  （`docker load`）或**私有仓库**地址。确认 `minio/minio` 与 `minio/mc` 两个镜像都能拉到；
  只拉到一个等于没有（`minio-init` 会失败）。
- [ ] **代理与镜像源**：构建机与集群节点能访问 Python/Node 依赖源；`backend/uv.lock`
  **不在 git 中**（仓库代理限制），构建前先 `cd backend && uv lock`，否则
  `uv sync --frozen` 会因缺锁文件失败。
- [ ] **Temporal**：集群可达，`SMQ_TEMPORAL_NAMESPACE`（默认 `smart-query`）已创建；
  PostgreSQL 中 `temporal` / `temporal_visibility` **独立 database** 已存在
  （`deploy/postgres/init-temporal.sql` 只在全新数据卷初始化时执行，老卷要手工 `createdb`）。
- [ ] **RocketMQ**：namesrv、broker、gRPC proxy 均可达；`SMQ_MQ_EVENT_TOPIC`（默认
  `smq-events`）已创建，消费组重试策略为 10s/20s/30s 后进 `%DLQ%<group>`；
  `broker.conf` 的 `fileReservedTime=168`（约 7 天）已确认，DLQ 不会被过早删除。
  注意：topic 必须在 proxy 启动前创建，否则 proxy 会缓存“无路由”。
- [ ] **PostgreSQL**：应用库与 Temporal 库分开；连接数按 `README §8.12` 预留
  （admin 15 + query 35 + worker/relay/迁移的余量）。
- [ ] **Redis**：独立逻辑库；确认权限指纹键空间（`SMQ_REDIS_KEY_PREFIX=smq`）没有与其它
  系统共用同一 DB 的前缀冲突。`SMQ_RBAC_FINGERPRINT_MODE` 生产建议 `strict`
  （Redis 故障时 503，而不是回源 DB 放慢）。
- [ ] **密钥**：`SMQ_JWT_SECRET`（≥32 字符随机）、`SMQ_BOOTSTRAP_ADMIN_PASSWORD`、
  `SMQ_STORAGE_SECRET`（JSON access/secret key）、`SMQ_LITELLM_API_KEY` 全部来自
  密钥管理，不在 git、不在 ConfigMap。确认 `deploy/k8s/secret.example.yaml` 没有被
  `kubectl apply -k` 带进集群。
- [ ] **镜像标签**：`smq/backend:${VERSION}` 与 `smq/frontend:${VERSION}` 用同一个
  `VERSION` 构建并推送；K8s 的 `kustomization.yaml` 与 compose 的 `VERSION` 一致。

## 二、必须人工确认的操作

- [ ] **首次发布 + 激活**：先跑迁移 Job（`kubectl apply -f deploy/k8s/migrate-job.yaml`，
  等 `condition=complete`），再滚动 Deployment。首次登录后确认 26 个权限点、`super_admin`
  角色、默认租户已 seed；发布一个 release 并**激活**，确认 `cp_outbox` 同事务写入、
  relay 投递成功（`/healthz.outbox.pending_total` 回落到 0）、query-svc 的
  `/healthz.release_sync` 前进。
- [ ] **首次导出**：在浏览器从预签名 URL **手动点开**，确认：
  - URL 域名对客户端可达（不是容器内 `minio:9000`）；
  - 下载到完整 CSV（含 UTF-8 BOM、表头、行数正确）；
  - 15 分钟后同一 URL 返回 403，重新轮询进度接口能拿到新链接。
  任何一步失败都不要继续放量。
- [ ] **DLQ 重放**：先演练再执行。**注意**：仓库目前**没有实现** `smq-dlq` CLI
  （README §10 中的 `smq-dlq replay --dry-run` 是约定的运维接口名，不是现有命令）。
  首次上线前必须由 owner 决定：实现该工具，或使用等价 `mqadmin` 流程（查
  `%DLQ%<group>` 条数与 event_type → 人工构造重投 → 观察去重键不重复写审计）。
  无论哪种，都必须先 `--dry-run`/只读盘点，禁止直接批量重放。
- [ ] **权限变更后的指纹刷新**：修改角色/权限后，确认调用 `invalidate_permissions()`
  （管理接口或部署脚本），旧 access token 在 TTL 内不应继续持有旧权限。抽查一个用户：
  改权限 → 立即用旧 token 请求 → 期望 `401 SMQ-AUTH-006`。
- [ ] **导出审计表增长**：上线后每日看 `dp_export_sql` 行数与磁盘增量，
  以及 `dp_query_sql` 增长。M3 **没有清理作业**（append-only，保留策略未定），
  必须在上线前确定保留天数与归档方式，否则磁盘会先于业务告警。
- [ ] **中间件健康**：`/healthz` 的 `checks.database`、`checks.redis`、
  `outbox.pending_stuck_over_2m`、`mq_consumer.status` 全部为 healthy；
  readiness 不通过时不要把 Pod 加回 Service。

## 三、已知未验证项及风险后果

逐条格式：**没验什么 → 可能出什么问题 → 出问题怎么发现**。

1. **没在真实 MinIO 上验预签名**（只用 FakeStorage/moto）→ bucket 策略或外部域名配错时，
   导出链接返回 403 或指向不可达的 `minio:9000` → 发现方式：首次导出后**手动点开链接**；
   日常看导出任务 `succeeded` 但用户下载失败的比例。
2. **没在真实 Doris 上跑五项 smoke**（仅 mock）→ SQL 方言/类型/超时行为与 mock 不一致，
   问数报错或静默返回错误结果 → 发现方式：接入后逐条执行五项 smoke；看
   `SMQ-DP-*` 错误率与 datasource `verification_status`。
3. **没在真实 Temporal + MinIO + Nginx 拓扑跑端到端导出**（仅 ASGI + FakeStorage）→
   任务卡在 Temporal、worker 拿不到任务、Nginx 提前断流 → 发现方式：上线后首个导出
   全链路计时；`/healthz` 的 Temporal 503、worker 日志、Nginx `upstream_response_time`。
4. **Nginx SSE 配置只做了 `nginx -t` 语法检查**（未做真实长连接压测）→ 事件成批到达或连接在
   60s 被掐断，前端表现为“转圈很久然后失败” → 发现方式：浏览器 DevTools 看事件到达时间；
   对照 `proxy_read_timeout 60s` 与后端同步执行 20s 硬上限。
5. **没有真实浏览器 E2E**（只有 Vitest + 构建）→ 登录态、路由、SSE 渲染在真实浏览器
   可能出问题 → 发现方式：上线前用真实浏览器按“登录→问数→导出”走一遍；观察前端错误上报。
6. **前端未展示 `re_guarded` / `policy_diff`** → 运维/评审无法从页面判断导出为何与轮次 SQL
   不同，容易误判为篡改 → 发现方式：查 `dp_export_sql` 与导出详情 API；在页面补齐前
   把这一点写进操作手册。
7. **`dp_export_sql` 无清理作业** → 表无限增长，磁盘/备份窗口先出问题 → 发现方式：
   每日行数与表大小监控；设置容量告警。
8. **`smq-dlq` CLI 不存在** → 出现 DLQ 时运维按文档执行会“命令找不到”，延误处理 →
   发现方式：上线前演练一次；在 runbook 中改成实际可执行的 `mqadmin` 步骤或先实现工具。
9. **multipart 三文件导入前端未做**（页面只有单文件）→ 需要 tables/columns/metrics 分文件
   导入时只能走 API，误操作会得到 422 → 发现方式：导入失败的错误码与表单提示；
   培训/文档注明 API 用法。
10. **表/字段页面级 CRUD 未做** → 运营想改单个字段只能重新导入，容易覆盖模型 → 发现方式：
    导入审计与版本 diff；上线前明确“改语义层走导入”的流程。
11. **单 broker / 单副本中间件（本地 compose 拓扑）** → broker 或 MinIO 挂掉时导出/事件
    中断；生产必须用 HA 拓扑，不要照搬 compose → 发现方式：`/healthz.mq_consumer` 的
    `stall_reason`、DLQ 条数、Temporal 任务积压。
12. **`backend/uv.lock` 不在 git** → 新构建机直接 `docker build` 会失败；即使生成，锁文件
    与开发机也可能不同 → 发现方式：构建日志中 `uv sync --frozen` 的报错；CI 的
    `uv lock --check`。生产构建必须使用与 CI 相同的锁文件产物。
13. **镜像来自 Docker Hub/Quay 的 403 环境** → 拉不到 `postgres/redis/temporal/rocketmq/minio`
    时整栈起不来 → 发现方式：`docker compose up` 的 pull 错误；提前准备离线 tar/私有仓库。

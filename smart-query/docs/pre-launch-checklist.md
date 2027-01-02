# 上线前检查单（给运维）

这是**运维上线检查单**，不是验收清单。验收结论见 [`m3-acceptance.md`](m3-acceptance.md)。
本文件回答三个问题：环境要先准备好什么；哪些操作必须人工确认；哪些东西**没验证过**，
以及没验证会以什么形式出事、怎么发现。

勾选前请把“确认人 / 时间 / 证据（命令输出、截图、工单号）”写在每项后面。

> **基线口径（固定）**：`m3-acceptance.md` 的 CI run id 按“**当前基线 + 历史**”两段式书写——
> 当前基线写具体 head（能查到真实 run id 时一并写出），历史只写“历史 run（已被后续 head
> 取代）”。后续 docs-only 提交会把基线往前推时，保持此格式，不要退回单一 run 号。
> 当前代码基线为 `main` head `0caad96`；其 CI run 为 `52720986007`（该 run 的 head 是
> `ddd1f57`，与 `0caad96` 仅文档差异）。历史 run：原 `99ca798` 的 push run `52710319594`
> （四个 job 全部 success）已被后续 head 取代，归入历史；历史 run 见
> [`m3-acceptance.md`](m3-acceptance.md) 与 [`ci-first-run.md`](ci-first-run.md)。

---

## 一、环境前提（上线前必须就绪）

- [ ] **Doris 4.1.5 容器 smoke**：**本期未执行，Doris 路由关闭**。数据源保持
  `verification_status=unverified`、`query_available=false`，创建 turn 返回 422；
  不要把 Doris 数据源接入生产问数。下一期在 docker.io/apache/doris:all-in-one-4.1.5 容器上按 `m3-acceptance.md` 第 4 项完成
  五项 smoke，再按第 2 节第 11 步手工置 `verified`。
- [ ] **MinIO / S3 导出**：**本期不提供 MinIO 镜像来源**，导出按 S3 兼容接口交付，
  真实预签名由运维首配验证（第 2 节第 5 步）。若交付环境仍部署 MinIO 容器，需由运维提供
  **离线 tar**（`docker load`）或**私有仓库**地址，且 `minio/minio` 与 `minio/mc` 两个镜像
  都要能拉到（缺一个 `minio-init` 就会失败）；否则改用现成的 S3 兼容对象存储并配置
  `SMQ_STORAGE_*`。
- [ ] **代理与镜像源**：构建机与集群节点能访问 Python/Node 依赖源；`backend/uv.lock`
  **不在 git 中**（仓库代理限制），构建前先 `cd backend && uv lock`，否则
  `uv sync --frozen` 会因缺锁文件失败。前端 lock 的 `resolved` 指内网镜像
  （`mirrors.tools.huawei.com`）：**CI 验证的是公网源安装，内网源安装没有在 CI 覆盖**；
  首次在内网构建/部署前必须人工执行 `cd frontend && npm ci --no-audit --no-fund`，
  判据与失败回退见第 2 节第 10 步和 4-4。
- [ ] **Temporal**：集群可达，`SMQ_TEMPORAL_NAMESPACE`（默认 `smart-query`）已创建；
  PostgreSQL 中 `temporal` / `temporal_visibility` **独立 database** 已存在
  （`deploy/postgres/init-temporal.sql` 只在全新数据卷初始化时执行，老卷要手工 `createdb`）。
- [ ] **RocketMQ**：namesrv、broker、gRPC proxy 均可达；`SMQ_MQ_EVENT_TOPIC`（默认
  `smq-events`）已创建，消费组重试策略为 10s/20s/30s 后进 `%DLQ%<group>`；
  `broker.conf` 的 `fileReservedTime=168`（约 7 天）已确认，DLQ 不会被过早删除。
  注意：topic 必须在 proxy 启动前创建，否则 proxy 会缓存“无路由”。
- [ ] **PostgreSQL**：应用库与 Temporal 库分开；连接数按 `README §8.12` 预留
  （admin 15 + query 35 + worker/relay/迁移的余量）。
- [ ] **PG 备份与恢复**：确认备份已开启、保留天数已记录，并且**在独立库做过一次真实恢复**
  （只看备份任务成功不算）。判据：`pg_restore` 到独立库成功；`alembic current` 与生产预期
  一致；随机抽 3 张表 `count(*)` 与原库一致。确认人 / 时间 / 命令输出写在本项后。
- [ ] **监控与告警接线**：写清谁在采集（Prometheus 或其它）、告警发到哪个通道，至少覆盖
  四条：MQ 消费停滞（`stall_reason`）、outbox 积压（`outbox.pending_stuck_over_2m`）、
  导出失败率、HTTP 5xx 错误率。判据：**制造一次真实告警并在告警通道实际收到**（记录告警
  时间、接收人、截图或消息链接）；“配置好了”不算。
- [ ] **TLS 与域名**：Nginx 证书到期日写在本单：`____`；证书到期告警挂在上一条的告警通道上；
  预签名 URL 使用的外部域名可解析。判据：`curl -I https://<预签名域名>/` 不因 DNS/TLS 失败
  （返回 403 等 HTTP 响应即可）；首个真实导出后再对预签名 URL 执行 `curl -I`，期望 200/206；
  证书到期告警已实际收到一次。
- [ ] **Redis**：独立逻辑库；确认权限指纹键空间（`SMQ_REDIS_KEY_PREFIX=smq`）没有与其它
  系统共用同一 DB 的前缀冲突。`SMQ_RBAC_FINGERPRINT_MODE` 生产建议 `strict`
  （Redis 故障时 503，而不是回源 DB 放慢）。
- [ ] **密钥**：`SMQ_JWT_SECRET`（≥32 字符随机）、`SMQ_BOOTSTRAP_ADMIN_PASSWORD`、
  `SMQ_STORAGE_SECRET`（JSON access/secret key）、`SMQ_LITELLM_API_KEY` 全部来自
  密钥管理，不在 git、不在 ConfigMap。确认 `deploy/k8s/secret.example.yaml` 没有被
  `kubectl apply -k` 带进集群。
- [ ] **镜像标签**：`smq/backend:${VERSION}` 与 `smq/frontend:${VERSION}` 用同一个
  `VERSION` 构建并推送；K8s 的 `kustomization.yaml` 与 compose 的 `VERSION` 一致。

## 二、必须人工确认的操作（按顺序执行，每步都有判据）

顺序不能反：先迁移，再 seed/登录，再发布+激活，最后才开问数与导出。每一步“判据”不满足
就停在这一步，不要带着半成品继续。

1. [ ] **迁移 Job 完成**：`kubectl apply -f deploy/k8s/migrate-job.yaml`，等
   `condition=complete`。判据：`SELECT version_num FROM alembic_version;` 只有**一行**，
   且等于 `alembic heads` 的单一 head（`202612301000`）；多行即失败，不得继续滚动。
2. [ ] **seed 与登录**：启动 admin-svc 后确认默认租户、`super_admin` 角色、26 个权限点已
   seed；用 bootstrap 管理员登录。判据：`POST /api/v1/admin/auth/login` 返回 200；
   `/api/v1/admin/permissions` 条数为 26；管理员能看到 `datasource:write` 等权限。
3. [ ] **首次发布 + 激活**：创建一个只含 PG 数据源的 release，publish 后激活到租户。
   判据：publish 返回 200 且 gate 全过；`cp_release_activation` 中该 target 只有一条
   `is_current=true`；`/healthz.outbox.pending_total` 在 60s 内回落到 0；
   `/healthz.release_sync` 的时间戳前进。任何一项不满足都不要创建用户会话。
4. [ ] **首次问数（真实 PG）**：创建一个 session 并提一个已知答案的问题。判据：SSE 依次
   收到 `accepted → … → done`，`dp_query_turn.status=done`，结果行数与手工 SQL 一致。
5. [ ] **首次导出（真实对象存储时）**：浏览器手动点开预签名 URL。判据：HTTP 200、
   下载 CSV 行数/表头正确、UTF-8 BOM 存在；**15 分钟后同一 URL 返回 403**；重新轮询进度
   接口能拿到新链接并下载成功。任何一步失败即停止放量（止损见表 4-1）。
6. [ ] **SSE 长连接**：浏览器 DevTools 的 Network → `event-stream`。判据：事件逐条到达
   （不是一次性成批），单条间隔 < 60s，连接未在 60s 被 Nginx 掐断。
7. [ ] **健康检查**：`/healthz` 的 `checks.database`、`checks.redis`、
   `outbox.pending_stuck_over_2m`、`mq_consumer.status` 全部 healthy。判据：readiness
   通过；不通过时不要把 Pod 加回 Service。
8. [ ] **DLQ 演练**：先只读盘点 `%DLQ%<group>` 条数与 event_type，再演练一次人工重投。
   判据：盘点不写库；重投后 Redis 去重键存在、审计不重复；本仓库 M3 **不提供 DLQ CLI**，
   必须走 `mqadmin` 流程（见 4-9）。
9. [ ] **权限变更指纹**：改一个用户的角色，确认调用 `invalidate_permissions()`。判据：
   用**修改前**的 access token 立即请求 → 期望 `401 SMQ-AUTH-006`，而不是继续持有旧权限。
10. [ ] **内网 npm 安装（构建机，首次部署必做）**：`cd frontend && npm ci --no-audit --no-fund`。
    判据：退出码 0，`npm ls --depth=0` 无 missing/invalid，`git status --porcelain -- frontend/package-lock.json`
    为空。CI 只验证公网源（见 4-4），这一步不能省。
11. [ ] **Doris 置 `verified`（仅在启用 Doris 前）**：**首选使用验证 API**
    `POST /datasources/{id}/verify`（`datasource:write`，见 ADR-0010）——它运行五项 smoke，
    全过才写 `verified` 和 `verified_at`，任一 fail/skipped 置 `unverified` 并记录失败项，写审计且幂等。
    **手工 SQL 保留为兜底**：确需手动时（五项实况已由 QA 在 `m3-acceptance.md` 第 4 节签字），
    再执行 `UPDATE cp_datasource SET verification_status='verified', verified_at=now() WHERE code='<doris-code>';`。
    判据：执行前 `SELECT verification_status, config_fingerprint FROM cp_datasource WHERE code=...;`
    为 `unverified` 且指纹非空；执行后为 `verified`；问数数据源读取模型
    `query_available=true`；变更单附真实 smoke 证据（容器版本 4.1.5、五项请求/响应、耗时）与执行人。
    **不得**用 `POST /datasources/{id}/test` 代替：探测只写 `status/last_tested_at`，从不写
    `verification_status`。PG 不需要这一步（PG 是已验方言），但改过 host/secret_ref 的 PG 也
    必须重新探测，否则 `query_available=false`。
    历史基线不动：本项此前“M3 无对应 API”的记录不改，仅在此标注自 ADR-0010 起验证 API 已可用。
    **本项本期不执行**；在 docker.io/apache/doris:all-in-one-4.1.5 容器（QA 侧）上走验证 API 照做。
12. [ ] **版本回滚演练（发布前做一次并记录耗时）**：
    a. **镜像回滚**：把 admin/query/worker 的镜像 tag 从 `${VERSION}` 改回上一版并滚动。
       判据：`/healthz` ready；登录成功；一条只读问数返回 `done`。
    b. **迁移是否需要回退**：本仓库迁移策略是**只加不删**（新增列可空或带默认，旧代码不读
       新列），因此**默认不回退迁移**；只有本次发布含破坏性变更（本单没有）才执行
       `alembic downgrade <上一个 head>`。判据：只回滚镜像、不执行 downgrade，旧版本仍能启动。
    c. **回退后旧版本能否读新 schema**：判据：上一版 admin/query/worker 在已升级到
       `202612301000` 的库上完成启动、登录、一条问数与一次导出（至少健康检查 + 只读查询），
       日志无 `UndefinedColumn` / `ProgrammingError`。
    演练完成后把镜像 tag 切回 `${VERSION}`，确认 `/healthz` 恢复，并把两次切换耗时写在本项后。

## 三、owner 已确认的交付口径（2026-12-30）

**owner 答复（2026-12-30，原文引用）**：不提供 Doris 2.1 实例、不提供 MinIO 镜像来源，
按既定口径交付。据此本期交付口径当时为：

> ① MinIO/S3 导出按 S3 兼容接口交付，预签名仅在 moto 下验证，真实预签名未验，上线后首次
> 配置需运维手工验证；
> ② Doris 方言适配保留但五项 smoke 未验，产品侧标注“仅 PG 已验证”，Doris 路由默认关闭
> 直到 smoke 通过。

上述 2026-12-30 口径（含“不提供 Doris 2.1 实例”原文）已由 owner 确认，保留为历史基线；
**已被下方 2027-01-02 指令取代**，运维按第 4 节对应行执行止损，交付报告原样引用本节旧口径时
需标注已过时。

**owner 指令（2027-01-02，取代上述口径）**：

> 目标版本改为 **Doris 4.1.5**，镜像 `docker.io/apache/doris:all-in-one-4.1.5`；五项 smoke 不再
> 等 2.1 实例，改在该 all-in-one-4.1.5 容器上由 QA 执行。

**当前生效口径（2027-01-02 起）**：Doris 通过验证 API（`POST /datasources/{id}/verify`，
`datasource:write`，ADR-0010）在 `docker.io/apache/doris:all-in-one-4.1.5` 容器上运行五项 smoke，
全过并由 QA 签字后置 `verified`，进入问数路由；verified gating 与未验证 Doris turn 的 422 拦截
不变。旧 2026-12-30 口径与历史基线数字保留但**已被 2027-01-02 指令取代**；不要把“不提供 Doris
4.1.5 实例”安到 2026-12-30 的旧话上（当时原话为不提供 2.1 实例）。

## 四、已知未验证项及后果（最坏会发生什么 + 发生时怎么止损）

每条三列缺一不可：只看后果没有止损的清单是吓人用的，不是给运维用的。

| # | 未验证项 | 最坏会发生什么 | 怎么发现 | 止损动作 |
| --- | --- | --- | --- | --- |
| 4-1 | MinIO 真实预签名 / 镜像 403（只验过 FakeStorage、moto） | 首次导出预签名链接 **404 / 403 / 域名不可达**（指向容器内 `minio:9000` 或 bucket 策略错）；`minio/minio`、`minio/mc` 拉不到时整栈起不来 | 首次导出人工点开链接；`docker compose up` 的 pull 错误；导出任务 `succeeded` 但用户下载失败的比例 | **切本地卷兜底**：导出落本地磁盘卷，运维按工单手工拷贝给用户；镜像改用离线 tar / 私有仓库，镜像未就绪不放量 |
| 4-2 | Doris 五项真实 smoke（全 mock） | 真实 4.1.5 上 SQL 方言/类型/超时/取消行为与 mock 不一致，问数报错或**静默返回错误结果** | datasource 仍是 `unverified`；`SMQ-DS-*` / `SMQ-DP-*` 错误率；adapter 日志 | **Doris 路由默认关闭**：保持 `verification_status=unverified` → `query_available=false`，turn 直接 422；产品标注“仅 PG 已验证”；smoke 全过后再人工置 verified |
| 4-3 | Temporal + MinIO + Nginx 真实拓扑导出 | 任务卡在 Temporal、worker 拿不到任务、Nginx 提前断流，导出永远不完成或链接失效 | 首个导出全链路计时；`/healthz` 的 Temporal 503；worker 日志；Nginx `upstream_response_time` | 关闭导出入口（或只保留小文件同步导出），回退上一版本；用 `deploy/docker-compose.full.yml` 复现并修复后再开 |
| 4-4 | 内网 npm 源安装（CI 不覆盖） | 内网构建机 `npm ci` 因镜像不可达/缺包失败，前端镜像构建不出来；有人为过构建改 lock 导致两套源漂移 | 构建日志出现 `ENOTFOUND`/`EINTEGRITY`；`git status --porcelain -- frontend/package-lock.json` 非空 | 按 README §11：`npm cache clean --force` 重试 → 查镜像可达与 lock 未改 → 仍失败则记录 debug log 找运维；**不改 lock、不跳 integrity**，必要时临时公网源构建并标注产物不可作为发布基准 |
| 4-5 | CI 现场生成锁文件（上游发新版致构建漂移） | 同一 commit 两次 CI 解析出不同间接依赖，某天突然红或产物行为变化；git 依赖构建期缺包直接装不上 | CI 红在 `ci-deps-backend`；对比两次 run 的包版本；`uv lock --check` | 用 ADR-0009 的 `extra-build-dependencies` 固定关键包；把失败版本临时 pin 住并开 ADR 重评；长期改为提交 `uv.lock` 或预构建 wheel |
| 4-6 | Nginx SSE 配置只做过 `nginx -t` | 事件成批到达或连接 60s 被掐断，前端表现为“转圈很久然后失败” | 浏览器 DevTools 事件到达时间；Nginx `proxy_read_timeout` | 调 `proxy_buffering off` / `proxy_read_timeout`，回滚上一版 nginx.conf，验证后重新灰度 |
| 4-7 | 真实浏览器 E2E 未做 | 登录态、路由、SSE 渲染在真实浏览器出错，Vitest 全绿也发现不了 | 上线前人工“登录→问数→导出”走查；前端错误上报 | 回滚前端镜像到上一版；修复后先灰度一个用户再放量 |
| 4-8 | 单 broker / 单副本 compose 拓扑 | broker 或 MinIO 挂掉时导出/事件中断，生产照搬 compose 会直接停服 | `/healthz.mq_consumer` 的 `stall_reason`、DLQ 条数、Temporal 积压 | 生产必须 HA；故障时先切只读/停止导出，按 MQ runbook 重启并观察 `outbox.pending_stuck_over_2m` |
| 4-9 | `smq-dlq` CLI 不存在 | 出现 DLQ 时运维按文档执行“命令找不到”，延误处理 | 上线前演练一次 | **M3 不做 CLI**：统一 `mqadmin` 只读盘点 + 人工重投（先 dry-run），禁止批量自动重放。理由：运维本来就认 mqadmin，自造 CLI 多一份要维护的代码 |
| 4-10 | `dp_export_sql` / `dp_query_sql` 无清理作业 | 表无限增长，磁盘/备份窗口先于业务告警耗尽 | 每日行数与表大小监控 | 上线前定保留天数；手工归档/分区，设置容量告警；扩容只能临时顶住 |
| 4-11 | 前端未展示 `re_guarded` / `policy_diff` | 运维/评审无法从页面判断导出为何与轮次 SQL 不同，误判为篡改 | 查 `dp_export_sql` 与导出详情 API | 在页面补齐前把“查审计表/API”写进操作手册；不要据此直接回滚 |
| 4-12 | 生产构建机无 `backend/uv.lock` | `docker build` 在 `uv sync --frozen` 处失败；现场生成的锁与开发机不同 | 构建日志；`uv lock --check` | 用与 CI 相同流程现场 `uv lock` 构建；把生成的锁作为产物随镜像 tag 记录，失败不重试到“碰运气” |
| 4-13 | TOCTOU 残余风险：发布快照→权限变更、provider 可用性检查→connect 之间的时间窗 | 管理员在 provider 判定可用之后、`connect` 之前删行/改状态/换 secret，连接仍可能按旧坐标建立（连到已撤回实例或读到窗口期数据）；权限在建流与执行之间被收回时，该 turn/导出仍可能跑完 | 对照审计时间：turn/export 的 `datasource_id` 与 `cp_datasource.updated_at`、`dp_query_turn.created_at` 与权限变更/`SMQ-AUTH-006` 日志；adapter 连接日志指向已删/已改数据源 | 客户端不可触达该窗口，且能改可用性的 actor 本就有权限，这是**已接受的管理员级残余风险**；发现即按审计事件处理：立刻作废该数据源 `secret_ref`/轮换凭据、停用问数与导出入口、`invalidate_permissions()`，保留 `dp_audit_query_log`/`dp_export_sql` 复盘；不要对外解释成客户端可用性旁路 |

> 说明：`m3-acceptance.md` 的 CI 结果只覆盖自动化检查，**不覆盖上表任何一项**；
> CI 绿不等于这些外部依赖已验证。

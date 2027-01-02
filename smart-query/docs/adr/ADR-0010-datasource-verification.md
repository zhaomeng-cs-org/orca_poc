# ADR-0010：数据源验证 API 与 Doris 启用口径

- 状态：Accepted
- 日期：2027-01-01
- 相关：ADR-0001、ADR-0002、ADR-0004

## 背景

M3 之前，`verification_status` 只能靠“复核过的临时 SQL + 手工 smoke 证据”置为
`verified`（见 `docs/m3-acceptance.md` 与 `docs/pre-launch-checklist.md`）；数据面
按 `query_availability` 的硬 gating（非 PG 方言必须 `verified`）阻止 Doris 进入问数
平面，但没有写入 `verified` 的受控 API。Doris 接入需要一个可审计、可幂等、PG 不回归
的验证入口，同时保持安全 gating 不变。

## 决策

- 新增 `POST /api/v1/admin/datasources/{id}/verify`，**复用 `datasource:write` 权限点，
  不新增权限码**；租户隔离、凭据走 `secret_ref` 不回显，与现有 `/test` 一致。
- 验证运行五项 smoke：建连、`SELECT 1`、写语句必须被拒绝、LIMIT（默认 200 / 超 5000）
  截断实际生效、错误码映射 `SMQ-DS-*`/执行路径超时与执行错误映射。响应为
  `{verification_status, checks[], verified_at, failed_keys}`。Doris 的只读判定按
  ADR-0011 走“账号授权（`SHOW GRANTS`）＋负向写探针”，不依赖事务只读；五项定义见 ADR-0011。
- **全部 check 为 `pass` 才置 `verified`**；任一 `fail` 或 `skipped` 置 `unverified` 并记录
  失败项。`row_limit_truncation` 已用固定行生成探针在 docker.io/apache/doris:all-in-one-4.1.5
  上实测通过（ADR-0011），不再恒为 `skipped`。
- 新增 `cp_datasource.verified_at`（Alembic 迁移 202701010900）记录最近一次全过验证时间，
  并通过 `DatasourceRead` 暴露给前端展示“最近验证时间”。
- **启用口径改为“验证通过即启用”**：`query_availability` 的 gating **不变**（非 PG 方言
  必须 `verified` 才可用；PG 维持默认可用、不回归）。本机制把原先“手工置 verified”替换为
  受控、幂等、写审计的 API，不再要求复核 SQL。
- 每次验证在同一事务写审计 `datasource.verify`（success/denied），detail 保留各 check 结果与
  failed_keys；幂等（重复调用仅重评估）。

## 后果

- 管理面多一个受控写入口；前端用“验证”按钮（`datasource:write`）触发，未验证明确提示
  “验证通过前不可用于问数”，问数页 422 只展示业务文案、不展示技术栈。
- Doris 在真实实例可用前始终 `unverified`，问数平面不被打开；gating 与 ADR-0004 一致。
- 数据模型新增一列（含迁移），OpenAPI 产物与前端 `gen:api` 类型需同步重生成。

## 何时重评

- 需要把“验证通过即启用”扩展到 PG（PG 改为须验证）或引入自动周期性验证。
- 需要把五项 smoke 拆成更细的子码或加入连通性/能力探测之外的检查。
- Doris 4.1.5 的只读/日期/绑定口径变更（`SHOW GRANTS` 输出格式或日期函数语法变化）按 ADR-0011 回查。

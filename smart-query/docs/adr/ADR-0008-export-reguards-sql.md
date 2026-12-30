# ADR-0008：导出始终用当前安全层重新守卫，并逐页记录真正执行的 SQL

- 状态：Accepted
- 日期：2026-12-29
- 相关：ADR-0003（越权 SQL）、`docs/adr/ADR-0007-background-thread-import-preload.md`、
  `backend/alembic/versions/202612291500_dp_query_sql_audit.py`

## 背景

导出请求只带 `turn_id`，语句来自 `dp_query_sql`：`draft_sql` 是模型原始输出，
`rewritten_sql` 是生成该轮时安全层重写后真正执行过的语句。生成轮次与导出之间，
发布快照、权限、行过滤/列脱敏策略都可能变化。若导出直接回放
`rewritten_sql`，就会绕过变化后的策略；若发现变化就拒绝导出，用户会失去已经
得到的结果，且无法解释哪条策略导致失败。

同时，`dp_query_sql` 只记录"这一轮打算执行的语句"，不记录导出分页包装器、
每页实际条数与时延，也没有失败页的痕迹；出问题时无法证明当时到底发给 adapter
的是什么。

## 决策

1. **执行永远以当前安全层为准。** 导出任务保存 `source_sql`（轮次的
   `draft_sql`），`plan_pages` / `fetch_page` 每次都把 `source_sql` 连同分页包装器
   交给 `execute_guarded_sql`，用当前发布快照与当前 RBAC 权限重新守卫。任务创建
   时的指纹（`sql_ir_hash`）只用于确认"重新守卫的输入没有变"，不是执行语句本身。
2. **变化不拒绝导出，但必须可见。** `prepare_export` 把当前守卫结果与轮次的
   `rewritten_sql` 做归一化比较：
   - 相同：`dp_export_task.re_guarded = false`，`policy_diff = NULL`；
   - 不同：`re_guarded = true`，`policy_diff` 记录 `before_sql` / `after_sql`、
     当前 `applied_policies`、token 级 diff 与说明。导出照常进行。
3. **`dp_export_sql` 是 append-only 的逐页审计。** 每执行一页（成功或失败）追加
   一行，而不是更新状态：`executed_sql` 是真正传给 adapter 的语句（含
   `PAGE_WRAPPER`、`LIMIT/OFFSET`）；成功页记录 `row_count`、`duration_ms`；
   失败页记录 `error_code` / `error_message`，`executed_sql` 为 NULL（若失败发生在
   执行前）。重试会再追加一行，历史尝试不被覆盖。每行同时冗余
   `re_guarded` / `policy_diff`，使页面审计不依赖任务行是否仍存在。
4. **引用不存在的场景置 NULL 并注明。** 写审计前在同一事务里校验
   `dp_export_task` / `dp_query_turn` 是否存在：缺失的引用写 NULL，并在
   `details.stale_refs` 记录原 id，避免因清理/级联删除把审计写入变成外键错误。
   `export_id` 外键为 `ON DELETE RESTRICT`（有审计的任务不可删），`turn_id` 为
   `SET NULL`。
5. **保留期未定。** M3 不运行任何清理任务；表/列注释与
   `dp_query_sql` 一致写明 "retention policy undecided, no M3 cleanup job"。

## 后果

- 客户端可能拿到与轮次展示不完全相同的语句（更严格的过滤/脱敏），但
  `GET /query/exports/{id}` 的 `re_guarded` / `policy_diff` 让它可解释。
- 每页多一次 INSERT 与一次引用存在性查询；相对一次数据源查询可忽略。
- append-only 表会随导出页数增长且 M3 无清理任务，容量需在保留策略确定后评估。
- 失败页重试会产生多行审计；"最终成功"要看 `dp_export_task.status`，不能只数
  `dp_export_sql` 行数。
- `executed_sql` 可能包含绑定参数占位符（`$1`），参数值不在该表中；这是有意的
  脱敏边界（行过滤参数可能是租户/用户标识）。

## 何时重评

- 引入导出保留/清理策略时（需同时定义 `dp_export_sql` 与失败任务的处理）；
- 安全层需要"导出时拒绝"的语义（例如策略要求显式确认）时，重新评估第 2 条；
- 审计量增长到需要分区或对象存储归档时，重评存储形态与查询接口。

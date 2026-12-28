# M2 确定性 intent / format 通过率

## 口径

数据集：`backend/tests/test_query_orchestrator.py` 的 `GOLDEN_CASES`，共 **30 条**中文问数问题。所有统计只使用确定性代码，不调用任何模型。

- **intent 通过**：`_parse_intent()` 返回 `intent="query"`，且期望指标 code 出现在 `intent.metrics` 中（不要求它是唯一命中；同义词/多指标命中不算失败）。
- **format 通过**：按 golden SQL 的形状构造一行的类型正确的结果（无 GROUP BY → 单度量标量；GROUP BY 维度 → 度量 + 字符串维度；按天 `date_trunc('day')` → 度量 + timestamp 时间维度），经 `format_preview()` + `rule_chart()` 后，`chart_type` 与期望形状一致，且 `row_count`/`truncated` 正确、不抛异常。
  - 期望形状：无 GROUP BY → `table`；GROUP BY 非时间维度 → `bar`；GROUP BY 天 → `line`。30 条 golden 中没有占比问法，因此不涉及 `pie`。

复现：`uv run pytest tests/test_query_orchestrator.py`（30 条 golden 结构测试）。本表数字由同一 `GOLDEN_CASES` 做一次性统计得出，不另引入生产依赖或脚本。

## 结果

| 步骤 | 通过 / 总数 | 通过率 | 切换阈值 | 判断 |
| --- | ---: | ---: | ---: | --- |
| 确定性 intent 命中正确指标 | 30 / 30 | **100%** | <85% 切模型 | 保持确定性 |
| 确定性 format（预览 + 图表规则） | 30 / 30 | **100%** | <90% 切模型 | 保持确定性 |

30 条 golden 覆盖：订单量、GMV/销售额/成交额、客单价、客户数/新增客户，时间范围（今天/昨天/近 N 天/上周/本月/上季度/今年），维度（渠道/来源、订单状态、地区、按天），以及无时间过滤的分组查询。指标同义词（如“订单数”“销售额”“成交额”“平均订单金额”“新增客户”）全部由确定性 intent 命中。

## 决策

两项均高于切换阈值，**不切换**：

- intent 继续走确定性解析（`intent` 角色模板仅保留在快照中，不发起模型调用）。
- format 继续走确定性预览 + 图表规则；仅 `table` 规则下可选调用 `format` 角色补充建议，且建议必须复验（`SMQ_TURN_CHART_LLM_SUGGESTION`）。

如果后续 golden 集扩展后 intent <85%，按既有角色别名/提示词把 `intent` 切换为模型调用；format <90% 时同样切换 `format`。切换必须保持 SSE 事件契约不变，并重新跑本报告口径。

## 限制

- golden 集是当前发布快照的 5 个可见指标/2 张表，不代表开放域问法；真实用户口语、未登记指标/字段仍走 `clarify`。
- format 统计验证的是“结果类型形状 → 图表规则”，不评价真实 SQL 返回值的业务正确性；后者由 golden 的结构化 IR 断言覆盖。
- 本报告不改变任何契约；`docs/perf-m2.md` 的压测数字与本报告无关。

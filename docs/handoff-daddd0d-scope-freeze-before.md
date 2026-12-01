# 开发前交接：M1 完整回归范围冻结与跳过理由校验（最小闭环）

日期：2026-11-16　基线：`daddd0d`　执行：Claude Code
（相关模块本会话已通读：rule_candidate_validation / rule_regression_experiment /
rule_regression_jobs / rule_release）

## 缺口判定（实查证据）

1. **未经批准 skip 仍被实验通过**：`run_full_regression` 的 reasons 逻辑
   只有「全跳过」（``passed_count + xpass_count < 1`` →
   all_skipped_no_passing_tests）与 failed 计数——**部分 skipped/xfail
   不产生任何不通过原因**：10 收集 7 过 3 跳过 → `passed=True`。
   `skipped_test_ids` 仅记录、无判定消费。
2. **范围未冻结**：targets/excluded 是模块常量，上一块已做入口快照
   （spec/报告同源）+ 服务绑定核验，但缺**可独立复验的冻结锚**——
   无范围版本标识、无摘要，审计者只能按值比对两份列表，无法确认
   「这份范围就是冻结声明的那份」。
3. 调用方（请求参数）无法影响范围/跳过清单——两者均为服务端常量；
   本卡把「常量即正确」升级为「服务端冻结 + 逐条校验 + 摘要锚定」。

## 选定的最小闭环（服务端固定来源，不信任调用方输入）

1. **冻结范围锚**：``_FULL_REGRESSION_SCOPE_VERSION``（冻结版本标识）
   + ``full_regression_scope_digest(targets, excluded)``（公开纯函数，
   排序列表 JSON 的 sha256）——``FullRegressionResult`` 新增
   ``scope_version``/``scope_sha256`` 字段（报告落档，审计者可重算
   比对）；
2. **跳过逐条校验**（纯函数 + executor 接线）：新增
   ``_unapproved_skip_reasons(outcome_map)``——``skipped``/``xfail``
   项必须逐条命中服务端冻结清单 ``_APPROVED_SKIPS``（精确 nodeid →
   已批准理由；**默认空 = 任何 skip/xfail 均未批准**）；未批准项逐条
   构成不通过原因（截断 50）；``xpass`` 视为通过（单独计数，不要求
   批准——如实记录）。executor reasons 接线：存在未批准 skip →
   ``unapproved_skip``；
3. **实验服务闭环**：开始事务 ``run_params`` 记录范围摘要；结束事务
   绑定核验追加 ``result.scope_sha256 == 绑定摘要``（摘要不符即
   abandoned）——范围绑定从「按值比对两份列表」升级为「摘要锚定」。

## 明确不做（如实）

- ``_APPROVED_SKIPS`` 默认空清单 = 任何 skip/xfail 都使实验不通过
  （批准流程/工具不存在，如实）；即使逐条批准，``all_skipped_no_
  passing_tests`` 等既有判定不变——**任何 skip 不作为发布通过依据**
- 不写正式成绩表、不产发布凭据、不改发布/安全闸判定；非 Windows
  平台拒绝路径不变
- **诚实边界不变**：自报注入摘要=报告一致性（不证明每测试实际使用
  候选）；ABA/依赖实际文件未覆盖；结束事务失败可能保留 running

## 交付物（计划）

1. ``rule_candidate_validation.py``：冻结锚常量+摘要函数+逐条校验纯
   函数+executor reasons 接线+result 新字段；docstring 补冻结口径；
2. ``tests/test_full_regression_scope_freeze.py``（新）：真实子进程
   跳过负例/批准正例/错 id 仍拒 + 摘要锚定与审计复验单测；
3. ``rule_regression_experiment.py``：范围摘要进 run_params + 结束
   绑定核验追加；4. 本文件 + 开发后交接；交付计划条目不划掉。

## 边界（如实）

不运行真实模型/合同（真实子进程跑合成 mini 测试）；不部署、不推送、
不提交（交 Codex 审核）；实验产物仍是实验成绩，不是正式发布证据。

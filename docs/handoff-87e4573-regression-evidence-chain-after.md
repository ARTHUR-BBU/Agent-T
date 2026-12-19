# 开发后交接：M1 证据链接线——实验成绩落库（实验 scope）+ 代次盖章

> **复测修复轮（后经实测验收，2026-11-16）**：①
> ``test_publish_entry_rejects_experiment_evidence`` 的 request_id
> 「pub-reject-0001」仅 15 字符，被 ``_arguments`` 的 16–128 合规校验
> 最先拦截、未到达完整回归门禁——改为 19 字符合规值
> 「pub-reject-00000001」，负例现直达目标断言；② pyright
> ``_job(...)`` 可空下标——补非空断言后再取 result_id；③ 误导性旧
> 注释修正（二次复核撤回 scope 过滤后残留）：实验模块 docstring、
> 测试文件 docstring 与分组标题、``rule_release.py`` 常量注释——统一
> 改为「发布查询保持最新任意行原语义（晚写入异常行会使发布拒绝而非
> 被忽略，不按 scope 放宽）」。
> **实测验收（Codex）**：规则实验及发布专项 **28 passed（109.70s）**，
> **Ruff / Pyright 通过**。**正式生产者仍未完成**：
> ``complete_candidate_regression`` scope 的完整回归结果行没有生产者
> （实验成绩按裁定留在任务仓库 result_evidence_json，不入正式成绩
> 表），发布对真实完整回归保持事实性关闭——属 M1 第 5/6 项后续块。

> **阻断修复轮（独立审核两项阻断，2026-11-16）**：首版「实验成绩写入
> `rule_full_regression_results`（实验 scope）+ 盖章」被否——①
> `finish_job` 返回 expired 时任务已 abandoned，但插入语句仍执行
> （过期分支写成绩）；② 发布最新行查询未按 scope 过滤，晚写入实验行
> 会遮挡原有正式成绩。修复按审核裁定**优先回退**：实验成绩**彻底不进
> 正式成绩表**——撤销写入/盖章/``RuleReleaseService`` 构造/
> ``_EXPERIMENT_REGRESSION_SCOPE``，成绩回到任务仓库
> ``result_evidence_json``（本就不受租约过期影响：只有 completed 分支
> 携带终态证据，expired 分支 result_id/终态证据恒 NULL）；保留两个
> 真实用例：真实租约过期（margin=0+假时钟）→ abandoned + 终态字段
> NULL + 正式表零写入；**真实发布入口拒绝实验成绩**（合成发布链其余
> 要件，以实验成绩 id 作 full_result_id →「尚未通过完整回归」）。
> **基线修正**：本块实际基线为 ``5177ed1``（初稿误写 87e4573）。
>
> **二次复核撤回（同日）**：阻断②的「按 scope 过滤最新行」被独立
> 复核否决——实验成绩已不入正式表，过滤属**不必要的安全语义放宽**
> （较晚的非正式/异常行可能被忽略）。已恢复 ``rule_release.py``
> **原有最新任意行查询与原发布判断**（更严格：任何晚写入异常行都会
> 使发布拒绝而非被忽略），删除依赖该策略的
> ``test_latest_formal_full_result_filters_scope``；真实过期负例与
> 发布入口负例保留。预期复测：实验专项既有用例 + 2 用例 + Ruff/
> Pyright 0（未经实跑）。首版方案档案保留于下方原节（已撤回，不得
> 据其引用）。

日期：2026-11-16　基线：`5177ed1`（修正，原误写 87e4573）　执行：Claude Code　测试执行：Codex
（本会话不运行命令——以下为代码层描述，**未经实跑**）

## 交付内容（3 文件改动 + 1 测试文件追加）

1. **`app/services/rule_regression_experiment.py`**：completed 实验在
   **结束事务内**追加写 `rule_full_regression_results`（id 与任务
   result_id 同值绑定；passed 如实 0/1；input_manifest=结束指纹——
   已核验三方一致；scope 固定 `_EXPERIMENT_REGRESSION_SCOPE =
   "experiment_candidate_regression"`）+ 恢复代次>0 时经
   `RuleReleaseService.validation.stamp_evidence` 盖章
   （evidence_kind='full_regression'，代次=开始时绑定的当前代次）。
   表存在性经 `run_experiment` 内、**显式事务外**构造
   `RuleReleaseService` 幂等保证（其构造器自持 BEGIN IMMEDIATE，
   事务内构造会自锁——沿 review 账本同款教训）。返回值新增
   `evidence_id`。docstring 诚实边界改写：撤回「不写
   rule_full_regression_results」旧口径，明示**发布闸按
   scope=complete_candidate_regression 精确匹配拒绝，实验行结构性
   不可用于发布；正式发布的完整回归生产者仍未接入**。
2. **`app/services/rule_release.py`**：抽模块常量
   ``_COMPLETE_REGRESSION_SCOPE = "complete_candidate_regression"``（
   发布闸第 248 行 scope 精确匹配改用常量，行为零变化）；更新恢复
   代次核验处的过期陈述——完整回归结果表现有生产者**仅实验链线**，
   正式 scope 生产者仍未接入，发布对真实完整回归保持事实性关闭。
3. **`tests/test_rule_regression_experiment.py`**：模块 docstring 同步；
   追加 3 用例（复用 ``experiment_env``/``_fake_result``/unlock 行
   助手）：
   - ``test_completed_experiment_writes_experiment_scope_evidence``：
     恰一行证据（scope=实验标记 ≠ ``_COMPLETE_REGRESSION_SCOPE``、
     passed=1、候选/基线/指纹绑定、id=任务 result_id）；代次 0 不
     盖章；
   - ``test_evidence_stamped_at_current_recovery_generation``：unlock
     行后（代次 1）completed → 盖章存在且 =1（发布侧
     full_regression 盖章核验的生产路径接通）；
   - ``test_failed_evidence_recorded_and_abandoned_writes_none``：
     passed=0 失败证据如实落库（发布闸 passed=1 天然拒绝）+ 清场废弃
     路径**零证据行**、任务 abandoned 未处置。

## 判定与边界（如实）

- **选型依据**：发布闸对完整回归行要求
  ``scope='complete_candidate_regression'`` 精确匹配 + ``passed=1`` +
  恢复代次盖章——实验行以 scope 判别实现**结构性**发布隔离（不以
  文字承诺作边界）；合成结果不会成为发布证据。
- **这不是正式发布能力**：``complete_candidate_regression`` scope 的
  生产者（真实全量回归、可信凭据、范围固定与跳过归因）仍未接入；
  发布对真实完整回归保持事实性关闭（rule_release 注释同步更新）。
- 既有用例兼容性：新增落库不影响既有断言（逐用例核对：无任何用例
  断言「外部证据表为空」）；``real_chain_env``（迷你仓真实链路）下
  ``RuleReleaseService`` 构造器幂等、指纹已指向迷你仓，行为一致。
- 预期复测：``python -X utf8 -m pytest
  tests/test_rule_regression_experiment.py -v``（既有 N + 新 3 用例）
  + Ruff/Pyright 0——**未经实跑**。
- 不调用真实模型/真实合同；不部署；不执行 shell；不提交；规则发布
  门禁判定逻辑未改（仅抽常量与更新注释）；交付计划 M1 条目不划掉。

## 开放项（后续块）

- ``complete_candidate_regression`` scope 的可信生产者（真实执行器、
  固定范围、跳过归因、凭据链）——M1 第 5/6 项核心；
- 审核侧是否也核验 full_regression 证据章（当前仅发布侧核验三证
  盖章）；
- 实验成绩行的运营可见性（管理员 UI 展示实验历史）未接。

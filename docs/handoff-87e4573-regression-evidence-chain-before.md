# 开发前交接：M1 证据链接线——实验成绩落库（实验 scope）+ 代次盖章

日期：2026-11-16　基线：`5177ed1`（初稿误写 87e4573，独立审核后修正为实际基线）　执行：Claude Code
（本会话不运行命令；上一轮已通读回归仓库/互斥/验证服务/发布链/实验服务，结论为本文件依据）

## 缺口判定（现状与证据）

1. ``rule_release.py:236`` 自认：**完整回归证据行（
   ``rule_full_regression_results``）没有生产者**——「恢复后无人能为其
   盖章，发布事实性关闭直至可信生产者接入」；发布闸要求
   ``scope='complete_candidate_regression'`` 精确匹配。
2. ``rule_regression_experiment.py``（实验服务，专项已验）结束事务只把
   成绩写进任务仓库自身 ``result_evidence_json``，**不写任何外部证据行**。
3. 发布侧证据代次核验（rule_release.py:237-244）要求金标/审核/完整回归
   三份证据在恢复代次>0 时**全部盖章且等于当前代次**——盖章生产路径
   对 ``full_regression`` 类型缺失。

## 选定的最小闭环

**completed 实验在结束事务内追加写 ``rule_full_regression_results``
（scope 固定 ``experiment_candidate_regression``）+ 恢复代次盖章**：

- **结构性发布隔离**：发布闸按 scope 精确匹配拒绝——实验行 scope ≠
  ``complete_candidate_regression``，**结构上不可用于发布**（不以文字
  承诺作边界）；passed=0 的失败证据行也被发布闸 ``passed=1`` 天然拒绝；
- **代次绑定**：恢复代次已在结束事务核验等于 start_generation；
  代次>0 时随证据行盖章=该代次（发布侧核验依据接通）；
- **表存在性**：``run_experiment`` 内、显式事务外构造
  ``RuleReleaseService``（幂等建表，含完整回归结果/发布事件/验证三表/
  恢复账本）——结束事务内构造会自锁（沿 review 账本同款教训）；
- **废弃路径零写入**：abandoned（清场不确定/指纹漂移/租约过期）不写
  任何证据行。

## 交付物（计划）

1. ``rule_regression_experiment.py``：结束事务落库+盖章；docstring
   诚实边界改写（撤回「不写 rule_full_regression_results」旧口径）；
2. ``rule_release.py``：抽 ``_COMPLETE_REGRESSION_SCOPE`` 常量供发布闸
   与测试共用；更新 :236 陈述（实验生产者已存在、正式 scope 仍无
   生产者，发布对真实完整回归保持事实性关闭）；
3. ``tests/test_rule_regression_experiment.py`` 追加 3 用例（复用
   ``experiment_env`` 夹具与 ``_fake_result``）：completed→实验 scope
   证据行+不盖章（代次 0）；恢复代次>0→盖章=当前代次；passed=0 证据
   行如实落库+废弃路径零写入；
4. 本文件 + 开发后交接；交付计划 M1 条目不划掉（验收归用户/Codex）。

## 边界（如实）

实验成绩**不是正式发布回归证据**（scope 判别是结构边界）；不调用
真实模型/真实合同（测试 monkeypatch 执行器）；不部署；不运行 shell；
规则发布门禁判定逻辑不改（只抽常量与更新注释）。

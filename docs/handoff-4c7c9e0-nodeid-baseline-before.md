# 开发前交接：M1 必跑 nodeid 清单的服务端冻结基线与比对组件（实验）

日期：2026-11-16　基线：`4c7c9e0`（范围冻结与跳过校验已提交）　执行：Claude Code

## 任务（boss 指令原文要点）

具体必跑 nodeid 清单尚无可信固定基线，路径摘要不能代表测试集合。根据已有执行器和测试设计一个**最小可验证的服务端清单比较组件**：

1. **不可接受 HTTP/调用方任意提供的可信基线**——预期清单必须服务端冻结存储；
2. 检测**缺失/新增/重复**以及 **skip/xfail**；
3. 失败必须拒绝（不得当作通过）；
4. 不写正式成绩、不开放发布；
5. 若真实清单冻结/审批流程无法安全完成，**明确标为实验**并写出仍缺部分。

## 现状（本块依赖的事实）

- 执行器（`rule_candidate_validation.py`）安全完成路径产出 `outcome_map`（nodeid→结果），报告仅带计数 + 前 50 明细 + `collected_scope_sha256`（全集合摘要，摘要锚定但**无逐项集合可比对**）；
- `scope_sha256` 只锚定 targets/excluded 路径（如实降级口径），目录收缩不被检出；
- 实验服务（`rule_regression_experiment.py`）结束事务已有输入/候选/范围绑定核验，不符即 `abandon_job` 持久阻断。

## 设计（最小可验证）

1. **新模块 `app/services/rule_regression_baseline.py`（实验组件）**：
   - 两张表：`rule_regression_scope_baseline`（按 (scope_sha256, input_manifest_sha256) 冻结预期 nodeid 清单 + 服务端计算的摘要 + frozen_at/frozen_by）与 `rule_regression_collected_nodeids`（每次安全完成实验的**完整收集集合**追加落档——因任务仓库 result_evidence_json 有 64KB 上限，全量集合不能塞进成绩证据，须独立落档）；
   - 纯比较函数：缺失（冻结有、实跑无）/新增（实跑有、冻结无）/重复（执行器报告的同 nodeid 多次上报）/skips 类别报告；
   - **信任边界如实**：冻结入口是服务端维护函数（无 HTTP 路由；本块仅测试直连调用）；「冻结清单如何被可信生成与审批」**挂账**——组件整体标注实验。
2. **执行器**：子进程 Recorder 统计同 nodeid 多次上报（重复=异常，fail-closed，含 teardown 失败等罕见情形不豁免——挂账）→ 报告 `duplicate_nodeids`；结果新增 `collected_nodeids`（完整集合，不截断，结果文件 ≤1MB 已有界）、`duplicate_nodeids`、`skipped_or_xfail_nodeids`；重复上报入不通过原因。
3. **实验服务**：开始事务要求 (scope, 开始完整指纹) 的冻结基线**已存在**——缺失即拒绝（任务不创建、无阻断泄露，fail-closed）；结束事务内比对完整收集集合 vs 冻结清单——缺失/新增/重复任一非空 → `abandon_job` 持久阻断；基线中途被删 → 比对不可行 → 同样废弃。skip/xfail 的拒绝点**保持在执行器**（上一块已验收的「一律不通过」语义：completed + passed=False，不得当作通过），比对组件如实报告 skips 类别但不改变该语义（保持重试路径，避免把结果失败升级为持久阻断）。
4. **明确不做**：不写正式成绩表、不接发布、不改发布/安全闸；正式 `complete_candidate_regression` 生产者仍挂账。

## 验证计划

合成测试：纯比较函数直测、冻结/读取/摘要与损坏 fail-closed、实验集成（无基线拒绝开始 / 匹配完成并落档可审计 / 新增 / 缺失 / 重复 / 中途删基线 → 均废弃）。跑既有实验专项 + 冻结专项回归；ruff、触碰文件 pyright、`git diff --check`。不推送、不部署、不提交；完成后交 Codex 安全审核。

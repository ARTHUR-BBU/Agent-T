# 开发后交接：M1 必跑 nodeid 清单的服务端冻结基线与比对组件（实验）

日期：2026-11-16　基线：`4c7c9e0`　执行：Claude Code（含实跑）

## 交付内容（1 新服务模块 + 2 服务文件修改 + 1 新测试文件 + 1 测试文件适配）

1. **`app/services/rule_regression_baseline.py`（新，实验组件）**：
   - 两张表：`rule_regression_scope_baseline`（按 (scope_sha256,
     input_manifest_sha256) 主键冻结预期必跑 nodeid 清单 + 服务端计算
     摘要 + frozen_at/frozen_by）与 `rule_regression_collected_nodeids`
     （每次安全完成实验的**完整收集集合**追加落档，result_id 主键——
     任务仓库 result_evidence_json 有 64KB 上限，全量集合独立落档供审
     计脱离服务复验）；
   - `freeze_expected_nodeids`（服务端维护入口，**无 HTTP 路由**；空
     清单/非法键拒绝；摘要服务端计算，调用方无法注入）；`get_expected_
     nodeids`（行损坏=摘要不符 → **fail-closed 抛错**，与「未冻结=None」
     严格区分）；`nodeids_digest`（冻结/落档/审计重算同一实现）；
   - `compare_nodeids` 纯比较：**缺失**（冻结有实跑无）/ **新增**（实
     跑有冻结无）/ **重复**（执行器报告的同 nodeid 多次上报）+
     **skips 类别如实报告**；`comparison_ok`：缺失/新增/重复任一非空
     即不通过。
2. **`app/services/rule_candidate_validation.py`（执行器）**：
   - 子进程 Recorder 统计同 nodeid 多次命中报告过滤的**重复上报**（异
     常，fail-closed；teardown 失败等罕见多重报告不豁免，保守挂账），
     结果 JSON 增加 `duplicate_nodeids`；
   - `_read_structured_outcomes` 扩展读取重复清单（有界校验：>256 项
     或单项超长 → 结构无效整体拒收，不部分采信）；
   - `FullRegressionResult` 新增 `collected_nodeids`（完整收集集合，
     不截断；结果文件 ≤1MB 已有界）、`duplicate_nodeids`、
     `skipped_or_xfail_nodeids`；重复上报入不通过原因
     `duplicate_nodeids_reported`。
3. **`app/services/rule_regression_experiment.py`（实验服务）**：
   - **开始门（fail-closed）**：开始事务内要求 (范围标识, 开始完整指
     纹) 的冻结清单已存在——缺失即拒绝，任务不创建、无阻断泄露；
   - **结束比对（失败必须拒绝）**：完整收集集合 vs 冻结清单——缺失/
     新增/重复任一非空、或基线缺失/损坏（中途被删/绕开模块改动）→
     `abandon_job` 持久阻断；
   - **完成落档**：安全完成后完整集合追加落档独立表；落档失败=整事
     务回滚保持 running（如实不放行）；
   - **skip/xfail 拒绝点保持在执行器**（上一块验收语义：completed +
     passed=False，允许重试），比对仅如实报告类别——不把结果失败升
     级为持久阻断，也不放宽「任何 skip 不作为通过依据」。
4. **`tests/test_rule_regression_baseline.py`（新，12 用例）**：纯比较
   直测 / 冻结-读取-摘要往返与拒绝 / 篡改 fail-closed / 实验无基线拒
   绝（零任务行）/ 完成落档可审计（摘要重算+成绩标识回联）/ 新增 /
   缺失 / 重复 / 中途删基线 → 均 abandoned 持久阻断 / skip 保持执行器
   拒绝语义 / 真实子进程新字段（mini 仓 1 过 1 跳）/ 解析器有界校验。
5. **`tests/test_rule_regression_experiment.py`（适配）**：夹具冻结合
   成基线（合成范围/指纹）；`_fake_result` 带新字段；真实迷你仓链路
   用例按真实范围/指纹冻结基线。

## 实测结果（本轮 Claude 实跑，合成临时数据）

| 命令 | 退出码 | 结果 |
|---|---|---|
| `pytest tests/test_rule_regression_baseline.py -q` | **0** | **12 passed（33.82s）** |
| `pytest tests/test_rule_regression_experiment.py tests/test_full_regression_scope_freeze.py -q` | **0** | **28 passed（121.09s）** 零回归 |
| 三文件合并 `pytest … -q` | **0** | **40 passed（171.62s）** |
| `python -m ruff check app tests` | **0** | All checks passed |
| `python -m pyright`（5 个触碰文件） | **0** | 0 errors |
| `git diff --check` | **0** | 仅 LF/CRLF 信息性提示 |

## 边界（如实）与仍缺部分（**组件为实验性质**）

- **「冻结清单如何被可信生成与审批」挂账**：冻结入口是服务端维护函
  数（本块仅测试直连调用），无运维流程、无审批人、未与仓库冻结提交
  锚定；覆盖冻结（INSERT OR REPLACE）本身亦无审批——因此组件整体
  **不得作为任何正式通过依据**；
- 比对是**执行器报告一致性**口径：不证明运行中途文件未被改动（ABA/
  依赖实际文件沿上线挂账）；重复上报不豁免 teardown 失败等罕见多重
  报告（保守拒绝）；
- skip/xfail 逐项原因的记录与精确比对仍未实现（沿上块挂账）；基线按
  (范围标识, 完整输入指纹) 绑定——不同候选各自需要冻结，属「每个候
  选必跑集合逐一冻结」的诚实语义，生产化前需配套冻结流程；
- **不写正式成绩表**（`rule_full_regression_results` 零写入，既有负例
  继续覆盖）、**不接发布**、不改发布/安全闸；正式
  `complete_candidate_regression` 生产者仍未接入；交付计划 M1 条目不
  划掉；
- 测试文件局部 pyright hints（fake 签名未用参数）为既有模式，非本块
  引入。

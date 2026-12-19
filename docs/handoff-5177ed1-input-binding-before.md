# 开发前交接：M1 完整回归执行输入闭环——「运行所用」绑定核验

日期：2026-11-16　基线：`daddd0d`（初稿误写 5177ed1，独立审核后修正为实际基线）　执行：Claude Code
（本会话不运行命令；关键模块已于本会话通读：rule_regression_experiment /
rule_regression_jobs / rule_job_mutex / rule_candidate_validation /
rule_release）

## 现状判定（逐项对照 boss 要求）

| 要求 | 现状 |
|---|---|
| 运行所用**候选**可检验绑定 | 部分：executor 上报 `injected_candidate_sha256`（实际注入工作区的字节摘要）+ `injection_verified`，但**结束事务从不与数据库候选摘要比对**——注入漂移只能靠人看证据行 |
| 运行所用**基线**可检验绑定 | 已具备：结束事务内 `baseline2 == baseline` 且代次一致，漂移 → 拒绝保持 running |
| 运行所用**完整回归范围**可检验绑定 | 缺口：开始事务把 `targets/excluded`（服务端常量，请求参数不可及）绑定进 `evidence_json`，但结束事务**从不与执行器实际运行的范围**（`result.targets/excluded`）比对——绑定写了没人核 |
| 不可由请求者伪造 | 请求参数只有 candidate_id/timeout_seconds（有界）；候选来自 append-only 表+sha 核验、范围来自服务端常量、指纹服务端计算——请求面无法影响绑定；本卡把「服务端自证」升级为「结束事务强制核验 + 任务行可审计」 |

## 选定的最小闭环（明确缺口修复，独立可测）

**结束事务内新增两道「运行所用」绑定核验**（纯比较，不新增 IO）：

1. **候选绑定**：`result.injected_candidate_sha256 == rule_candidates.sha256`
   且 `injection_verified is True`——运行所用字节 == 数据库候选字节；
2. **范围绑定**：`result.targets/excluded == evidence_json 绑定的
   targets/excluded`——运行所用范围 == 开始绑定的范围。

任一不符 → 走既有 `abandon_job` 持久废弃路径（不标记成功、不写成绩）。
可审计性：绑定字段全部落在任务行（`evidence_json`/
`result_evidence_json`；状态机触发器强制 running→终态时两列不可变），
审计者可脱离本服务复验。

## 诚实边界（不变，如实声明）

- 开始指纹是开始事务**前**快照；「指纹→事务」窗口与中途 **ABA**
  （改后还原）不可检——需不可变构建/快照文件系统，本架构做不到，
  不冒充（沿线如实声明）；
- 指纹计算非沙箱；本服务产物仍是**实验成绩**，不入正式成绩表、
  不产发布凭据（正式 scope 生产者仍未接入）；
- 不放宽发布/安全闸（发布判定零改动）；不接真实模型/合同。

## 交付物（计划）

1. `rule_regression_experiment.py`：结束事务绑定核验（候选注入摘要 +
   范围）并入既有 abandoned 判定；docstring 补记；
2. `tests/test_rule_regression_experiment.py`：夹具补范围常量桩（绑定
   口径与合成执行器一致）；追加 3 用例（注入候选漂移 → abandoned；
   范围漂移 → abandoned；completed 行的绑定字段审计可复验）；
3. 本文件 + 开发后交接；交付计划 M1 条目不划掉。

## 边界（如实）

不运行命令（Codex 实跑）；合成数据；不接真实模型/合同；不部署；
不放宽发布/安全闸（发布判定零改动）。

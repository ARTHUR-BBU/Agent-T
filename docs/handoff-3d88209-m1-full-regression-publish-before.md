# 开发前交接：M1 真实完整回归→具名审核→正式发布路径（最小纵向切片）

日期：2026-11-17　基线：`3d88209`　执行：Claude Code

## 任务（boss 指令要点）

M1 最关键主链路：真实完整回归→具名审核→正式发布；复用既有运行器/
清单/安全闸/证据表，查明阻止可信完整回归生产者接线的实际缺口；选可
运行可验证的最小纵向切片；未经可信固定测试集合/候选绑定/环境/恢复代
次验证不得生成正式通过证据，不得放宽发布门禁；受控执行器+隔离合成数
据；前提不能实现则明确阻断并推进可独立完成的缺口。

## 缺口盘点（阻止接线的实际缺口）

| 件 | 现状 |
|---|---|
| 受控执行器 | `run_full_regression`（隔离工作区副本+真实子进程+服务端固定 targets/excluded，**零生产表写入**——「发布接线另行设计审核」） |
| 生产表 | `rule_full_regression_results`（append-only 三触发器）——**无生产者**：发布对真实完整回归事实性关闭（rule_release docstring 如实声明） |
| 互斥/安全闸 | `RegressionJobRepository.start_job/finish_job`（与实验回归/金标双向互斥；abandoned 持久阻断）；`regression_block_state` |
| 恢复代次 | `unlock_generation`/`stamp_evidence`/`evidence_stamp`（施工卡B；发布凭章判定） |
| 具名审核/发布 | HTTP 端点齐备（前两块已验矩阵） |

**实际缺口=接线层**：执行器结果→生产表行（含候选绑定/环境清单/代次
盖章/互斥登记）的服务与 HTTP 入口缺失。

## 纵向切片设计（新服务 + 发布域同闸端点 + 全链路测试）

1. **新服务** `app/services/rule_full_regression_service.py`：
   `run_for_candidate`（admin）=开始事务（候选摘要/绑定核验→环境清单→
   `start_job` 互斥登记）→槽内真实执行器→记录事务（绑定复验→
   `finish_job` 先于落行——租约过期=场景不确定零证据行（append-only
   不可回改）→结果行（scope=complete_candidate_regression）→
   `stamp_evidence`）；未通过也如实落行 passed=0（发布只认最新行
   passed=1，失败行天然阻断）；阻断类启动失败先提交后 409（标记持久）；
2. **端点** POST `/candidates/{id}/full-regression`（`_release_accounts`
   同闸：试验+五开关+管理员；同步执行，时限 60–3600s）；
3. **不放宽任何发布门禁**：金标/审核/完整回归行/代次绑定/清单比对/凭
   章判定全部原样；
4. **测试** `tests/test_m1_full_regression_publish_chain.py`：全链路
   HTTP（初始化→提交→金标替身→完整回归**真实子进程受控迷你套件**→
   具名审核 self_review=False→发布 generation=2→事件/DB 行/任务行断
   言）+ 负向（非管理员 403/代次绑定失效 422 零任务行/试验关闭 404）。

## 已知预存问题（stash 实证，非本块引入）

`test_full_regression_executor.py::test_executor_runs_real_child_records
_honestly` 在 HEAD 即失败：策略提交 `4c7c9e0`（skip/xfail 一律拒绝）
未同步旧执行器测试（`be99dd3` 期望 skip 后仍 passed=True）——测试期
望过期，归属原会话；本块迷你套件无 skip 不受影响，不越界修他人测试。

## 验证计划

链路专项 + 规则面回归 + ruff/pyright/git diff --check。不提交推送部署，
交 Codex 审核。

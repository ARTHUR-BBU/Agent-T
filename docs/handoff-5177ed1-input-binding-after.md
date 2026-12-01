# 开发后交接：M1 完整回归执行输入闭环——「运行所用」绑定核验

> **执行器阻断修复轮（独立审核 + 本轮实跑，2026-11-16）**：① 执行器
> （``rule_candidate_validation.run_full_regression``）启动时把全局
> 范围写子进程 spec、返回时却**重读全局常量**填报告——修复为**入口
> 不可变范围快照**（子进程 spec 由快照序列化生成、结果报告引用同一
> 快照，两者按值一致；任务开始绑定是另一次读取、按值比对，不是同一
> 对象）；② 全部说明改为
> **执行器报告一致性口径**：``injected_candidate_sha256`` 是子进程在
> pytest.main 前自报的摘要，``injection_verified`` 仅表示「自报 ==
> 请求候选」——**不证明每个测试实际使用候选配置**；ABA（改后还原）/
> 测试对其他实际文件的依赖未覆盖；实验服务同步注明**结束事务失败
> （DB 故障/复验异常）任务可能保持 running**（租约过期阻断链接管）；
> ③ 新增**真实子进程范围漂移负向测试**
> （``test_regression_scope_snapshot_survives_global_drift``：全局
> 常量二次读取漂移 → 入口快照保证 spec/报告共用、漂移值不进报告）；
> ④ 实验服务绑定核验沿用（自报口径已软化）。**本文件基线修正为
> ``daddd0d``**（原误写 5177ed1）。本轮实测结果见文末「本轮实跑记录」。

## 本轮实跑记录（Claude，2026-11-16，合成临时库）

| 命令 | 退出码 | 结果 |
|---|---|---|
| `python -X utf8 -m pytest tests/test_rule_regression_experiment.py -v`（两轮） | **0 / 0** | **23 passed**（89.39s / 113.59s）——含新增范围快照真实子进程漂移负例、绑定核验三用例 |
| `python -m ruff check app tests`（首轮 1 个未用导入已修） | **0** | All checks passed |
| `python -m pyright app/services/rule_candidate_validation.py app/services/rule_regression_experiment.py app/services/rule_release.py app/services/rule_job_mutex.py` | **0** | 0 errors（本块触碰文件全部干净） |
| `python -m pyright app`（全量） | **1** | **13 errors，全部位于本块未触碰文件**：routes_local_owned_upload.py(9)/graph/pipeline.py(1)/owned_review_precheck.py(1)/regression_process.py(2)——属当前基线上其他会话的工作或环境差异，非本块引入；已如实上报，不在本块越界修复 |
| `git diff --check` | **0** | 仅 LF/CRLF 行尾提示（信息性） |

日期：2026-11-16　基线：`daddd0d`（修正，原误写 5177ed1）　执行：Claude Code　测试执行：Codex 与本轮 Claude 实跑

## 交付内容（1 服务改动 + 1 测试文件）

1. **`app/services/rule_regression_experiment.py`**：结束事务内新增两道
   **「运行所用」绑定核验**（纯比较；并入既有 abandoned 判定，任一
   不符 → `abandon_job` 持久废弃、不标记成功、零成绩）：
   - **候选绑定**：执行器上报的 `injected_candidate_sha256`（实际写入
     工作区的候选字节摘要）必须等于 `rule_candidates.sha256`（数据库
     候选），且 `injection_verified is True`——运行所用候选就是数据库
     里那份候选。注入自检只证明「工作区字节 == 上报摘要」，此前从不
     证明「上报摘要 == 数据库候选」——本核验补上该缺口；
   - **范围绑定**：执行器实际运行的 `targets/excluded` 必须等于开始
     事务绑定进 `evidence_json` 的范围（服务端常量，非请求参数）——
     此前绑定只写不核。
   任务行扩展读取 `evidence_json`（`json` 导入新增）；模块 docstring
   新增「运行所用绑定核验」节。
2. **`tests/test_rule_regression_experiment.py`**：
   - ``experiment_env`` 夹具补范围常量桩（
     `_FULL_REGRESSION_TARGETS=("tests",)` / `_EXCLUDED=()`——开始
     绑定与合成执行器上报两侧同源；`real_chain_env` 自有覆写不受影
     响）；
   - 追加 3 用例：`test_injected_candidate_drift_abandons`（注入候选
     漂移：候选一致性与注入自检**都通过**、但注入字节 ≠ 数据库候选
     → abandoned——正是绑定核验要拦的形态）；
     `test_scope_drift_abandons`（运行范围漂移 → abandoned）；
     `test_run_bindings_auditable_from_task_row`（**可审计性**：
     completed 后脱离本服务、仅凭任务行复验——注入摘要 ==
     `rule_candidates.sha256`（append-only）且开始绑定范围 == 实际
     运行范围）。

## 为什么这构成「不可由请求者伪造」的绑定（如实论证）

- 请求参数仅 `candidate_id`/`timeout_seconds`（有界校验）；候选字节
  来自 append-only `rule_candidates`（触发器禁改禁删）+ 事务内 sha
  核验；范围/指纹全部服务端计算——**请求面无法影响任何绑定源**；
- 新核验把「服务端写入的绑定」升级为「结束事务强制比对的绑定」：
  任何环节（注入 bug/范围漂移/执行器上报异常）导致运行所用 ≠ 绑定，
  结果只能是 abandoned（持久阻断），**不存在「不符仍 completed」的
  路径**；
- 审计可复验：绑定两侧全部落在任务行（状态机触发器强制 running→
  终态时 `evidence_json`/`result_evidence_json` 不可变）+ 候选摘要对
  append-only 表——脱离本服务可独立核。

## 诚实边界（不变 + 本卡新知）

- 开始指纹事务前快照窗口、中途 **ABA**（改后还原）仍不可检——需不
  可变构建/快照 FS，本架构做不到，不冒充（docstring 沿线声明）；
- 指纹计算非沙箱；本服务产物是**实验成绩**：不入正式成绩表、不产
  发布凭据、发布对真实完整回归保持事实性关闭（``complete_candidate_
  regression`` 生产者仍未接入）；发布/安全闸判定零改动；
- 既有用例兼容性：``_fake_result`` 默认 targets/injected 与夹具桩
  同源——既有 completed/abandoned 用例不受新核验影响（逐用例核对；
  实跑为准）。

## 测试命令（Codex 执行）

```
python -X utf8 -m pytest tests/test_rule_regression_experiment.py -v
python -m ruff check app tests
python -m pyright app
```

预期：既有 28 + 新 3 = **31 passed** + Ruff/Pyright 0（未经实跑）。

## 开放项

- 候选/基线/范围的**服务端签名或外部锚定**（对抗管理员离线改库）——
  属离线处置边界，程序侧不做冒充；
- ``complete_candidate_regression`` 可信生产者（M1 第 5/6 项）；
- 非本地执行环境的输入快照（不可变构建）。

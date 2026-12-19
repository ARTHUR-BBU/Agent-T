# 修复轮②交接：独立审核复现两项阻断（nodeid 实验对照基线组件）

日期：2026-11-17　基线：`4c7c9e0`（组件仍在工作树未提交）　执行：Claude Code（含实跑）

## 逐条核实与修复

1. **INSERT OR REPLACE 绕过收集表触发器（确认，已修）**：默认
   `recursive_triggers=0` 下，REPLACE 为解决主键冲突所做的内部删除不
   触发 DELETE 触发器——`INSERT OR REPLACE` 可覆盖同一 result_id 的
   落档行。修复：收集表新增 **BEFORE INSERT 存在性触发器**
   `rule_regression_collected_no_replace`（WHEN EXISTS 同 result_id →
   RAISE ABORT；与 `rule_validation_results.validation_no_replace` 同
   一成熟模式）。触发器随 `_OBJECTS`/`_SCHEMA_STATEMENTS` 单一来源，
   **运行时严格校验、迁移参考库 DDL、结构核验三方自动同步**（无需另
   行登记）。测试：
   - `test_triggers_block_update_delete_and_replace`（重命名扩展）：显
     式断言默认连接 `recursive_triggers=0`；INSERT OR REPLACE 同
     result_id → IntegrityError 且**原行未被覆盖**（内容仍为原清单）
     ；不同 result_id 追加仍可用；
   - 迁移副本用例扩展：副本上同形态 REPLACE 被拒 + `ensure_tables`
     副本通过（参考 DDL 同步覆盖）。
   注意：基线表的覆盖式再冻结（INSERT OR REPLACE）**保持允许**——维
   护语义，无审批挂账，服务以开始摘要绑定+结束复核拦截中途覆盖（上
   一轮④）。
2. **「卸触发器离线直改一定被摘要检出」声称错误（确认，已更正）**：
   可同时改写 `nodeids_json` 与 `nodeids_sha256`（并卸触发器）的直改
   **不能**被摘要核验检出——摘要只检**偶然损坏/误操作**（位翻转、部
   分写入、改内容忘改摘要）。更正位置：模块 docstring（触发器防线/
   摘要核验两条重写）、损坏用例 docstring（改为「摘要未同步改写」口
   径）、`handoff-4c7c9e0-nodeid-baseline-fix.md` 顶部更正块、交付计
   划两处措辞。**不声称防恶意改库**；防恶意改库需库外锚定（签名/外
   部账本），挂账。开始绑定+结束复核的拦截对象同样是「中途覆盖再生
   冻结」这一误操作/流程违规口径。
3. **键值关系如实解释（更正后口径）**：基线键中的完整指纹是**候选注
   入前的原工作树**指纹，标识「实验时的输入环境」；候选身份由任务行
   `candidate_sha256`（append-only 候选表摘要）单独绑定。基线锚定
   「该输入环境下应跑哪些测试」，**不锚定候选本身**：同一工作树状态
   可被不同候选复用同一基线——正确的前提是候选不影响 pytest 收集集
   合；若候选会改变收集，此键设计无法检出（**该情形未覆盖，挂账**）
   。模块 docstring 已按此重写。

## 实测结果（Claude 实跑，隔离临时库合成数据）

| 命令 | 退出码 | 结果 |
|---|---|---|
| `pytest tests/test_rule_regression_baseline.py -q` | 见下方合并行 | 并入合并跑 |
| `pytest tests/test_rule_regression_baseline.py tests/test_rule_regression_experiment.py tests/test_full_regression_scope_freeze.py tests/test_account_review_migration.py tests/test_migration_inspection.py -q` | **0** | **71 passed（219.36s）**（触发器用例扩展 + 迁移副本 REPLACE 负例；零回归；首轮 15 failed 系 `_OBJECTS` 登记漏新触发器——建库含它、核验不认，补登记后全过，如实记录） |
| `python -m ruff check app tests` | **0** | All checks passed |
| `python -m pyright`（8 个触碰文件） | **0** | 0 errors |
| `git diff --check` | **0** | 仅 LF/CRLF 信息性提示 |

## 边界（如实）

- 触发器与摘要核验均为**运行时误操作防线**：离线卸触发器+同步改内
  容与摘要的改库不被检出（库外锚定挂账）；
- 基线覆盖式再冻结仍无审批流程（挂账）；候选影响收集集合的键设计缺
  口挂账；比对仍是执行器报告一致性口径；ABA/逐项 skip 原因比对沿上
  线挂账；
- 组件保持**实验性质**：不写正式成绩表、不接发布、不改发布/安全闸
  ；交付计划 M1 条目不划掉。

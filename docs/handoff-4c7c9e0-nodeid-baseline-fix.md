# 修复轮交接：独立审核五项阻断（nodeid 实验对照基线组件）

> **⚠️ 本文件两处声称已被独立审核纠正（2026-11-17，见
> `handoff-4c7c9e0-nodeid-baseline-fix2.md`）**：
> ①下文「离线直改由读取时行内摘要核验拦截」**错误**——离线直改者
> 可同时改写内容与摘要（并卸触发器），摘要核验**只检偶然损坏**（摘
> 要未同步改写的位翻转/部分写入/改内容忘改摘要），**不声称防恶意改
> 库**；②INSERT OR REPLACE 可绕过收集表 UPDATE/DELETE 触发器覆盖同
> 一 result_id（默认 recursive_triggers=0）——已由 BEFORE INSERT 存
> 在性触发器补强。防恶意改库需库外锚定（签名/外部账本），挂账。

日期：2026-11-16　基线：`4c7c9e0`（本组件未提交，工作树）　执行：Claude Code（含实跑）

## 逐条核实与修复

1. **expired/abandoned 收口仍写收集证据（确认，已修）**：原实现
   `record_collected_nodeids` 位于 completed 分支但在 `finish_job`
   返回值检查之前——租约过期（outcome=expired，任务已 abandoned）时
   仍会写落档行。修复：`if finished["outcome"] == "completed"` 才写；
   新增负例 `test_expired_finish_writes_no_collected_evidence`（过期
   后落档表零行）。同形覆盖：废弃路径测试断言零落档行。
2. **完整 nodeids 随 asdict 撞 64KB 上限（确认，已修）**：`asdict`
   结果含 `collected_nodeids`/`duplicate_nodeids`/`skipped_or_xfail_
   nodeids`，大套件（2000 项实测 >64KB）会致 finish_job 超限回滚。
   修复：任务行证据只存三份列表的**摘要+计数**（`nodeids_digest` /
   新增 `sequence_digest` 保留顺序与重复）+ `full_nodeids_persisted`
   标记；完整集合仅独立落档表（行内摘要与落档摘要可交叉核验）。新增
   `test_large_suite_row_evidence_bounded_and_full_list_persisted`：
   2000 项大套件 completed、任务行 <64KB、落档行含完整 2000 项、双摘
   要一致。
3. **两表无结构校验/触发器/迁移登记（确认，已修）**：
   - `ensure_tables` 重写为严格结构防线：两表**成对**存在（恰缺其一
     拒绝）；表与触发器定义与可信 DDL 逐字（折叠空白）比对；未知触
     发器拒绝；全新库建后自检；既有库只核验不补装（fail-closed）。
     归一化对称剥离 `IF NOT EXISTS`（SQLite 存储文本不含该短语）；
   - **追加防篡改触发器**：两表 UPDATE/DELETE 一律 ABORT；基线覆盖式
     再冻结走维护函数 INSERT OR REPLACE（recursive_triggers 默认关时
     REPLACE 内部删除不触发；若被显式开启则覆盖被拒——fail-closed 方
     向，如实记录）；运行时直改触发器拦截，**离线直改**（卸触发器）
     由读取时行内摘要核验拦截（损坏用例改为卸触发器的真实威胁形态）；
   - **迁移/巡检登记**：`migration_inspection._ACCOUNT_TABLES` 纳入两
     表；`_inspect` 报告冻结/落档行计数；`account_review_migration`
     参考库脚本经 `create_reference_objects`（DDL 同源）建表+触发器、
     `_check_schema` 逐字覆盖；迁移成对检查（恰缺其一拒绝）；数据随
     逐表复制+哈希核对保留。**真实迁移测试**（隔离临时库，合成数据）
     `test_migration_preserves_nodeid_baseline_tables_rows_and_triggers`：
     建表→冻结+落档→迁移→副本行完整保留、副本触发器生效（UPDATE 被拒）、
     副本通过运行时同口径 `ensure_tables`。
4. **基线可被中途 REPLACE、结束可能用另一份基线（确认，已修）**：
   开始事务把**基线清单摘要**绑进任务证据（`baseline_nodeids_sha256`
   /`baseline_nodeids_count`）；结束事务复核——当前基线摘要 ≠ 开始绑
   定摘要（中途覆盖式再冻结）→ `baseline_ok=False` → abandoned 持久
   阻断。新增 `test_baseline_replaced_midrun_abandons`（运行中同键
   REPLACE 不同清单 → abandoned + 零落档行）。
5. **基线来源审批未实现（确认，措辞与口径已收紧）**：模块/服务/测试
   docstring 统一为「**实验对照清单**」——不得称「可信正式基线」，
   不得作为任何正式通过依据；键值口径显式化：基线键中的完整指纹是
   **候选注入前的原工作树**完整指纹，候选身份由 `candidate_sha256`
   在任务行单独绑定，两者不可混淆（`_validate_keys` 拒绝信息同口径）。
   组件整体保持实验性质；运行范围仍限隔离临时/测试库（服务为管理员
   专用无 HTTP 路由；不写正式成绩表、不接发布、不改发布/安全闸）。

## 实测结果（Claude 实跑，隔离临时库合成数据）

| 命令 | 退出码 | 结果 |
|---|---|---|
| `pytest tests/test_rule_regression_baseline.py -q` | **0** | **17 passed（43.46s）**（新增 5 修复用例） |
| 实验+范围冻结+迁移+巡检四专项 | **0** | **53 passed + 1 修后通过**（54 全过；迁移用例首跑 `BEGIN IMMEDIATE` 前置缺失已修） |
| 五专项合并 `-q` | **0** | **71 passed（248.63s）** |
| `python -m ruff check app tests` | **0** | All checks passed |
| `python -m pyright`（8 个触碰文件） | **0** | 0 errors |
| `git diff --check` | **0** | 仅 LF/CRLF 信息性提示 |

## 边界（如实）

- 覆盖式再冻结仍无审批流程（挂账）——运行时由摘要绑定+结束复核拦截
  中途覆盖，但**经审批的新基线替换流程不存在**；离线卸触发器直改在
  **读取时**被摘要核验拦截，不声称能阻止离线写入本身；
- `recursive_triggers` 被显式开启时覆盖式再冻结会被 DELETE 触发器拒
  绝（维护函数不可用）——fail-closed 方向，运维影响如实记录；
- 比对仍是执行器报告一致性口径；ABA/逐项 skip 原因比对沿上线挂账；
  冻结/审批流程挂账——组件为实验性质，不划掉交付计划条目。

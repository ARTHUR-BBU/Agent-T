# 开发后交接：M1 完整回归范围冻结与跳过理由校验

> **阻断修复轮（独立复核三项，基线实际 `6473496`，2026-11-16）**：
> ① scope_digest 只锚定 targets/excluded **路径**，不含收集 nodeid——
> 目录少到只剩 1 项不被检出，**不得声称完整冻结**：已如实降级为
> 「实验路径标识」（docstring/测试/本文件统一口径），完整 nodeid 全量
> 冻结**挂账未实现**；② `_unapproved_skip_reasons` 只查 nodeid 白名单、
> 不核对实际跳过原因——按裁定取**保守首版：一律拒绝所有 skipped/
> xfail**（白名单常量 `_APPROVED_SKIPS` 移除、不被信任；逐项原因记录
> 与精确比对挂账）；③ 明细仅前 50 项不能审计全部——新增
> **`collected_scope_sha256`**（排序 nodeid::outcome 全集合 sha256，
> 安全完成路径才有值；超时/中断留空=未核验），50 截断如实声明、完整
> 集合由摘要锚定，明细级完整落档仍挂账。新增用例：白名单不被信任、
> 60 未批准 skip 截断外全集合摘要检得变化。**本轮实测：冻结专项 5
> passed + 实验专项 23 passed（28 passed / 116.31s 一并跑）+ ruff 0 +
> 触碰文件 pyright 0 + git diff --check 0**（Claude 实跑，合成数据）。
> 首版「冻结/批准清单」档案保留于下方原节（口径已被降级/移除，不得
> 据其引用）。

日期：2026-11-16　基线：`daddd0d`（首版）/ `6473496`（修复轮实际）　执行：Claude Code（含实跑）

## 交付内容（2 服务/执行器文件 + 1 新测试文件）

1. **`app/services/rule_candidate_validation.py`**：
   - **冻结锚**：``_FULL_REGRESSION_SCOPE_VERSION = "frozen-2026-11-16"``
     + **``_APPROVED_SKIPS: dict[str, str] = {}``**（服务端冻结的已批准
     跳过清单，精确 nodeid → 已批准理由；**默认空 = 任何 skip/xfail 均
     未批准**——批准流程/工具不存在即如实拒绝）。均为服务端常量，
     请求/调用方输入不可修改；
   - **``full_regression_scope_digest(targets, excluded)``**：公开纯函
     数（排序列表 JSON 的 sha256；非列表 fail-closed）——报告落档、
     实验开始绑定、审计重算三方共用同一实现；
   - **``_unapproved_skip_reasons(outcome_map)``**：纯函数逐条校验——
     skipped/xfail 未命中冻结清单即构成不通过原因（截断 50）；xpass
     视为通过（单独计数，不要求批准）；
   - executor reasons 接线：存在未批准 skip → ``unapproved_skip``
     （**修复：部分 skipped/xfail 此前不产生任何不通过原因、被实验
     判为通过**）；
   - ``FullRegressionResult`` 新增 ``scope_version``/``scope_sha256``
     （报告落档；scope_sha256 = 入口范围快照的摘要，审计者可由报告内
     targets/excluded 重算比对）；docstring 补范围冻结口径。
2. **`app/services/rule_regression_experiment.py`**：开始事务
   ``run_params`` 记录 ``scope_sha256``（开始绑定范围的摘要锚）；结束
   事务绑定核验追加 ``result.scope_sha256 == 绑定摘要``——范围绑定从
   「按值比对两份列表」升级为「摘要锚定」，摘要不符即 abandoned。
3. **`tests/test_full_regression_scope_freeze.py`（新，5 用例）**：
   - 真实子进程负例：部分未批准 skip（1 过 1 跳）→ passed=False +
     unapproved_skip + skipped_test_ids 留痕；
   - 精确 nodeid 批准 → 中性化（其余判定不放宽，一过即非全跳过）；
   - 错批准 id → 仍拒（精确匹配，不模糊放行）；
   - 纯函数直测（默认空清单/精确批准/错 id；xpass 不要求批准）；
   - 冻结锚：摘要对同范围稳定、异范围不同；报告 scope_sha256 可由
     报告内范围重算比对（审计锚定）+ scope_version 落档。

## 实测结果（本轮 Claude 实跑，合成临时数据）

| 命令 | 退出码 | 结果 |
|---|---|---|
| `python -X utf8 -m pytest tests/test_full_regression_scope_freeze.py -v` | **0** | **5 passed（32.79s）**——首轮 RuleSnapshot 版本参数错误 4 error，修夹具后通过 |
| `python -X utf8 -m pytest tests/test_rule_regression_experiment.py -q` | **0** | **23 passed（82.18s）**——既有用例零回归 |
| `python -m ruff check app tests` | **0** | All checks passed |
| `python -m pyright`（3 个触碰文件） | **0** | 0 errors |
| `git diff --check` | **0** | 仅 LF/CRLF 信息性提示 |

## 边界（如实）与开放项

- ``_APPROVED_SKIPS`` 默认空 = **任何 skip/xfail 都使实验不通过**；
  批准的运营流程/工具不存在（未来块）；即使逐条批准，
  ``all_skipped_no_passing_tests`` 等既有判定不放宽——**任何 skip 不
  作为发布通过依据**；
- 跳过校验是**执行器报告一致性**判定：不证明被跳过测试「本应如何」，
  也不覆盖 ABA/依赖实际文件（沿线上边界）；
- 结束事务失败（DB 故障/复验异常）任务可能保留 running（租约过期
  阻断链接管）；
- **正式生产者仍未接入**：本专项产物是实验成绩——不写正式成绩表、
  不产发布凭据、不放宽发布/安全闸；发布对真实完整回归保持事实性
  关闭；交付计划 M1 条目不划掉；
- ``_APPROVED_SKIPS``/范围版本变更流程（谁批准、如何记录）属后续
  治理块；测试文件局部 pyright hints（fake 签名未用参数）为既有
  模式，非本块引入。

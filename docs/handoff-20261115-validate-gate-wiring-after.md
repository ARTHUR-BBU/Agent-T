# 开发后交接：gate_lock 接入 RuleValidationService.validate（试验开关）

日期：2026-11-15　基线：`9bbccea`　执行：Claude Code　测试执行：Codex
（本会话不运行任何命令；最终验收以 codex 实测为准，见下节）

## ✅ 验收记录（codex 实测，2026-11-15 终轮）

- **专项复跑通过**：codex 用隔离临时库复跑
  `tests/test_rule_validation_gate_wiring.py` → **7 passed in 31.83s**；
  **ruff** 检查服务与测试两文件**通过**；**pyright** 同两文件
  **0 errors**（仓库其他文件漂移 13 错与本批无关，挂账在案）。
- **此前组合测试如实记录**：组合跑为 **38 passed / 4 failed**——四个
  失败断言（candidate_sha256 比较排除误设）已修，并由上述专项复跑
  验证通过；**不声称最终组合全绿**（组合套件未在修复后整体重跑）。
- **独立安全与代码审核**：本轮**无阻断**发现。
- **范围边界（如实）**：受控双进程用例使用**合成 runner**，**未验证
  真实金标并发**（真实金标路径由现有 rule 域套件单独覆盖，见第五轮
  记录的覆盖划分）；开关 `RULE_VALIDATION_GATE_LOCK` **默认关闭**；
  **未完成**：真实恢复/解锁流程（施工卡C）、部署、全量回归。

## ⚠️ 第五轮修复记录（codex 专项实测 + 独立审核，2026-11-15）

实测结果如实记录：`tests/test_rule_validation_gate_wiring.py` →
**38 passed / 4 failed**；4 项失败全部在 `_assert_success_consistent`。
已修四点（仅改该测试文件与本文档）：

1. **candidate_sha256 比较修正（4 failed 根因）**：`result_json` 是
   `asdict(result)`，本就含 `candidate_sha256`，而 `_META_KEYS` 把它
   排除在比较之外 → 逐键比较必然不等。已从 `_META_KEYS` 移除该字段，
   恢复参与逐键比较；其值仍与 result 行同名列显式核对（原有断言保留）。
2. **半写竞态修正（独立审核）**：父进程此前仅等竞争方结果文件
   exists 即读取——文件可能只写了一半。改为**等竞争方退出并校验
   退出码（==0）后再读结果**（写盘先于进程退出，退出即完整）；
   90 秒超时与 finally 补信号/kill+wait 清理保持不变。
3. **模块 docstring 纠正**：竞争用例说明从「真实金标（分钟级）」改为
   「**合成可控 runner**（父进程控制持锁、时序确定，不执行真实金标；
   真实金标路径由现有 rule 域套件覆盖）」——不再声称真实金标。
4. **默认关闭测试显式清除 `RULE_VALIDATION_GATE_LOCK`**（delenv），
   不受外部环境残留影响。

## ⚠️ 第三轮修复记录（codex 审核三点，2026-11-15）

1. **`_assert_success_consistent` 比较侧 JSON 归一化**：`asdict` 保留
   tuple（如 `failed_test_ids`），`result_json` 里是 list，直接比较会因
   `tuple != list` 误报——比较侧改为经 `json.loads(json.dumps(...))`
   归一化后再比。
2. **双进程竞争改为父进程控制持锁（时序确定，不再依赖金标耗时）**：
   子进程 runner 换成**合成可控**版——胜者进入金标段即写 `in_runner`
   通知父进程并轮询 `release_runner` 受控维持持锁（有界 120 秒）；父
   进程确认**竞争方 out 结果确实为 busy**（已真实触发服务侧 10 秒闸锁
   超时拒绝）**之后**才写释放信号放行胜者；竞争方退出改为有界等待
   （消除读盘/退出窗口竞态）。所有等待有界（屏障 120s / 进入 runner
   60s / busy 落盘 90s / 退出 60s / 兜底 kill+wait 10s）；finally 先补
   写释放信号（失败走兜底强杀：OS 关句柄自动释放闸锁）再无条件
   kill+wait。
   **合成 runner 与真实金标覆盖范围（如实划分）**：
   - 本用例（合成可控 runner）：证明**跨进程互斥、busy 超时拒绝、
     busy 者未创建 job、持锁贯穿金标段、锁/槽位正常释放**——时序确定，
     结果不受金标快慢影响；
   - **真实金标 runner 不在本用例覆盖内**：真实金标 validate 成功入库
     由现有 rule 域套件与演示链路真实浏览器测试覆盖；本用例只验证
     锁协调语义，不重复承担金标执行验证。
3. **基线注释/SQL 逐字恢复（第四轮完成）**：boss 将基线副本放入项目
   目录 `baseline-9bbccea.py`，已读取并按基线**逐字恢复**三处（只动
   这一区域，锁接入全部保留）：
   - SQL **前**注释：误粘的诊断模块 R8 注释（_safe/query_issues 哨兵
     语义）→ 恢复为基线的施工卡-20261114-2 / P1 长注释块（ALTER
     TABLE 改写 sqlite_master、追加式账本三条目、诚实边界、TEXT
     PRIMARY KEY 可空、代次 typeof 强制整数）；
   - `_RECOVERY_SCHEMA_SQL` 本体：删除误增的第二份
     `rule_validation_recovery_marker` CREATE——基线只有一份，位于
     evidence 触发器之后、marker 触发器之前（此前会话记录「重复是
     9bbccea 原样」系误判，以基线副本为准更正）；
   - SQL **后**注释：恢复为基线的诚实边界块（no_replace 试装后因
     7490240 合法库无法启动而撤下、INSERT OR REPLACE 不声称已解决、
     缺失触发器 fail-closed），原被截剩的「账本域触发器 → 所属表」
     一行保留为该块末行；
   - `_RECOVERY_EXPECTED_TRIGGERS` 及其余代码逐字核对与基线一致，
     未改动。

## ⚠️ 回归修复记录（独立双重审核发现，2026-11-15 第二轮）

**如实记录**：接线时一次锚点错位后，我曾用**整文件重写**恢复，该重写
引入严重回归，被独立双重审核发现。本轮按 codex 指令「先准确读取当前
文件再做最小定点修复」完成，**未再整文件重写**：

1. **validate 成功分支缺 `_audit` + `completed` 构造**（最严重）：事务
   提交后 `return completed` 会抛 UnboundLocalError，且无审计——默认
   开关关闭也受影响。已按 9bbccea 原文定点恢复两行（`stamp_evidence`
   之后：`self.accounts._audit(conn, actor_id, "validate_rule_candidate",
   candidate_id)` + `completed = {... **asdict(result)}`）。
2. **finally 中 `gate_ctx.close()` 若抛错会跳过 `_VALIDATION_SLOTS.
   release`**：已改嵌套 try/finally——close 异常原样上抛，但槽位保证
   归还。新增测试 `test_gate_close_failure_still_releases_slot`
   （close 必炸的桩；断言 close 异常上抛 + 关闭开关后立即再次 validate
   成功证明槽位未泄漏）。
3. **测试文件修复**：
   - 补 `from pathlib import Path`（原文件缺，收集即 NameError）
   - `_CHILD_VALIDATE_TEMPLATE` 内 dict 字面量大括号 `{{ }}` 转义
     （原文件 `.format` 会 KeyError/错替换）
   - 真实双进程用例加**握手屏障**：子进程各自写 ready → 父进程确认
     两份 ready 才写 go 放行——保证两进程真实重叠竞争（不再依赖
     进程启动时序碰运气）
   - 子进程**启动失败与 finally 均无条件 kill+wait**（原 finally 只
     kill 不 wait，不残留进程）
   - 真实取锁的 4 个用例（busy / runner 异常 / 域分离 / 真实双进程）
     加 `_WINDOWS_ONLY` skipif；默认关闭与平台拒绝用例不取真实锁，
     保持全平台覆盖
   - **成功路径统一断言** `_assert_success_consistent`（默认关闭、
     busy 释放后、域分离、close 失败后再验证四处调用）：返回值非空、
     `account_audit` 含 `validate_rule_candidate`（actor+target 匹配）、
     job 行 completed 且 candidate_id 匹配、result 行与返回值逐字段
     一致（candidate_sha256/base_generation/actor_id/created_at +
     result_json 与返回 dict 非元数据键逐键相等）

### 基线恢复状态（第四轮更新）

- 88-91 注释块、`_RECOVERY_SCHEMA_SQL`、SQL 后注释块：**已按
  `baseline-9bbccea.py` 逐字恢复**（详见第三轮修复记录 #3，第四轮
  完成）——此前「重复 marker CREATE 是 9bbccea 原样」的会话记录系
  误判，已以基线副本为准更正并删除误增的一份。
- 其余与锁无关的删改（如 validate 是否原有 docstring、个别注释措辞）：
  请 codex 以 git diff 相对 9bbccea 复核，如有列出我定点恢复。

## 交付内容（接线主体，第一轮记录）

### 1. `app/services/rule_validation_service.py`

- **开关**：环境变量 `RULE_VALIDATION_GATE_LOCK=1`；**缺失/其他值 =
  原行为零变化**（含 Linux 默认兼容——gate_lock 延迟导入 + 非 Windows
  调用时才抛明确平台异常）
- **布线**：validate() 在槽位获取之后、启动事务之前调用
  `_acquire_optional_gate(self)`（ExitStack）——开启时以**账户库实体**
  为域持有跨进程闸锁（超时固定 10 秒），**贯穿启动事务、金标 runner、
  收尾事务与异常收尾事务**，在 finally 中**最后**释放（槽位之前，
  嵌套 try/finally 保障）——互斥覆盖到闸状态完全落定
- **失败语义**（均在 job 创建前 → job 未创建、槽位正常归还、异常原样
  上抛）：`GateLockBusy`（他进程持锁）/`GateLockPlatformUnsupported`
  （非 Windows 开启，明确拒绝）/资源失败（RuntimeError）
- **嵌套死锁核查**：全程单把闸锁（无锁嵌套）；闸锁为文件字节锁 + 无
  FILE_SHARE_DELETE 的库句柄，与 validate 自身开启的 SQLite 连接共存
  （R9/R11 已实测）；runner 子进程默认不继承句柄（close_fds）；维护
  循环与其他流程不取闸锁
- 帮手 `_acquire_optional_gate` 为模块级函数（StopIteration/异常路径
  全部 stack.close()）
- 既有行为零变化：开关关闭路径 `_acquire_optional_gate` 直接返回 None；
  新增 import 仅 contextlib/gate_lock

### 2. `tests/test_rule_validation_gate_wiring.py`（7 个测试函数）

1. 默认关闭：`acquire_gate_lock` 被替换为即抛断言的桩 → validate 成功
   （证明默认路径根本不取锁）+ **成功路径统一断言**
2. 开启 + 他方持锁：validate 抛 `GateLockBusy`、**job 未创建**、槽位
   不泄漏（释放持锁后正常再验证 + 统一断言）【Windows 专用】
3. runner 异常：闸锁安全释放（立即可再获取）+ 任务置 failed【Windows 专用】
4. 平台拒绝：非 Windows 明确异常 + job 未创建（monkeypatch 模拟，不取
   真实锁，全平台可跑）
5. 域分离：持**另一库**闸锁不影响本库 validate + 统一断言【Windows 专用】
6. **闸锁关闭失败仍归还槽位**（本轮新增，见回归修复 #2）
7. **真实双进程同库竞争**（**合成可控 runner + 父进程控制持锁**，时序
   确定）：握手屏障放行 → 胜者写 in_runner 通知进入金标段并受控维持
   持锁 → 父进程确认竞争方确实 busy（真实触发 10 秒超时拒绝）后才放行
   → 恰好一成一 busy（busy 者无 job）；胜者结束后父进程立即可获取闸锁；
   子进程环境白名单并剔除 API_KEY/BASIC_AUTH；失败路径无条件 kill+wait
   【Windows 专用】

## 边界（如实）

- **不声称**：阻止旧版/未参与进程；闸锁不构成清场或可解锁依据（边界随
  GateLockHandle 交付）
- **未实现**：解锁/恢复流程、正式发布、完整回归生产者——均未实现
- **真实竞争用例的时序确定性**：已由「父进程控制持锁」设计保证（见第
  三轮修复 #2）——重叠、busy 拒绝、释放全部由信号握手驱动，不依赖
  金标耗时或启动时序；代价是该用例不再执行真实金标（覆盖范围划分见
  同节，如实声明）
- **基线恢复已完成**（第四轮，按 `baseline-9bbccea.py` 逐字恢复注释与
  SQL，锁接入保留）；整个文件与 9bbccea 的字节一致性仍请 codex 以
  git diff 终验
- 本会话不运行任何命令——测试/ruff/pyright 均由 codex 实跑，结果见
  顶部「验收记录」（专项复跑 7 passed + 两文件 0 错；组合套件修复后
  未整体重跑，不称全绿）。开发期复核点已由 codex 逐项覆盖：默认路径
  零变化、成功路径审计与 job/result 一致、close 异常后槽位归还、异常
  收尾在锁内完成、双进程恰一成一 busy、非 Windows 收集跳过正常
- 未提交、未推送、未部署、未碰真实库密钥

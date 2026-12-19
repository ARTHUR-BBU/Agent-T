# 开发后交接：M1 第二块——审核/发布守卫接入回归互斥

日期：2026-11-15　基线：`5c2b9a4`　执行：Claude Code　测试执行：Codex
（本会话不运行命令——以下为代码层描述，**未经实跑**）

## ✅ 最终实测状态（Codex 复测，如实口径）

- **guard 专项**：`tests/test_rule_guard_wiring.py` **17 passed in
  50.77s**（含双进程竞速、撤权重验、幂等重放、rollback 固化、两方
  向串行化定向覆盖）；
- **关联套件**：`test_rule_review_ledger.py` + `test_rule_release.py`
  + `test_local_rule_release_api.py` **20 passed in 42.15s**（既有行
  为零回归）；
- **相关文件 Ruff 0 / Pyright 0**；
- **独立终审结论**：本机实验范围内**无新确定性阻断**。

### 边界（如实，不得据此宣称正式发布可用）

- 本块全部测试证据均为**本机合成的竞赛/实验证据**（合成金标 runner
  、测试专用完整回归装配），不构成生产证据；
- **rollback 未受该守卫约束**（应急通道既有策略，固化测试非安全声
  明）；
- **真实完整回归及发布链未验收**：完整回归成绩无生产写入路径，发
  布保持事实关闭；
- **全量回归未跑**（旧迁移+金标等套件未在本块最终态重跑）；
- 进度表未改写（待真实验收）。

## ⚠️ 第五轮修订（实测 16 passed 1 failed + pyright 9 错）

## ⚠️ 第五轮修订（实测 16 passed 1 failed + pyright 9 错）

1. **发布竞速子进程 NameError**：第三轮导入修正时误删了模板的
   `from app.services.account_store import AccountStore`——子进程报
   `AccountStore is not defined`。已恢复三行导入（`rule_release` 模
  块 + `AccountStore` + `RuleReleaseService`），补丁与装配逻辑不变。
2. **`rule_job_mutex.regression_block_message`（pyright 134-135）**
   ：`Any | None` 作 `dict.get` 键——改为显式 `isinstance(kind, str)`
   收窄，非 str 一律走兜底文案（不静默放行、不泄露细节）。
3. **`rule_review_ledger`（pyright 260/261/287/341/343/345/386，共
   7 处）**：`validation_service` 为 `RuleValidationService | None`
   （仅 versioned/approve 分支赋值）——在四处**使用点之前**插入显
   式 None 收窄守卫（None 流入即 `RuntimeError` fail-closed，不静默
   放行）：review 恢复代次核验前、review 盖章前、get versioned 分
   支入口、get 环境核验第二事务前。**非 versioned 行为零变化**（守
   卫仅在「versioned 分支但服务缺失」的漂移形态触发——正常路径不可
   达）；模块内同型报错全部覆盖（与 pyright 报错行一一对应）。
4. 预期复测：guard 专项 **17 passed 0 failed**、Ruff 0、pyright
   app/tests 0 错。

## ⚠️ 第四轮修订（独立复核：撤权测试确定性信号 + 竞速顺序口径如实化）

1. **撤权测试改确定性信号钩子**（替代 `sleep(0.5)` 猜时序）：
   phase1 事务内 `_session` 鉴权先于 `current_input_manifest` 调用
   （调用序：鉴权 → 候选核验 → 快照 → 清单计算）——以清单计算处
   置位的事件为「首次鉴权已完成」的**确定性证明**；置位时线程下一
   步必然进入写锁获取（账本构造器/第二阶段事务均 BEGIN IMMEDIATE，
   被持锁连接阻塞），撤权提交与 phase2 重验的先后由写锁串行化保证
   ，不依赖时序猜测。断言不变：AuthenticationError + 审核行不写 +
   过期回归行保持 running。
2. **竞速顺序口径如实修正**：一次竞速只观测**一个**串行化顺序，
   不能宣称「双方先后顺序都已验证」。两个方向以小范围定向确定性
   用例补齐：
   - 「审核/发布**先行**」后效：新增
     `test_approve_publish_then_regression_starts_cleanly`——
     approve+publish 成功后回归随后正常启动，执行守卫零残留阻断
     （无金标 running、无回归废弃标记、control 未落闸）；
   - 「回归**先行**」：既有阻断用例已确定性覆盖（回归 running 阻断
     approve/publish、过期→先提交后拒绝→未处置持续阻断三路）。
   竞速用例的价值定位于**真实并发机制**（同库 BEGIN IMMEDIATE 互斥
   、竞争下无半写）而非顺序枚举，交接与测试 docstring 均如实声明。

## ⚠️ 第三轮修订（实测 14 passed 2 failed：竞速模板两处缺陷）

第二轮竞速用例实测 **14 passed 2 failed**——两个双进程竞速用例在
`template.format(root=...)` 即抛 `IndexError: Replacement index 0
out of range`。根因与修复（只改测试模板，断言/错误输出/超时清理
原样保留）：

1. **`_RACE_REGRESSION_TEMPLATE` 的 `evidence={}` 未转义**——空
   dict 字面量被 format 当作位置字段 `{}`（索引 0）→ IndexError；
   两个竞速用例共用该模板，故同时失败。已改 `evidence={{}}`（format
   后即运行时正确的空 dict，仓库侧 `_bounded_json` 契约照常通过）。
2. **`_RACE_PUBLISH_TEMPLATE` 的自引用导入不存在**：
   `from app.services.rule_release import RuleReleaseService,
   rule_release` ——模块没有 `rule_release` 属性可导入。已改为
   `from app.services import rule_release` + `from
   app.services.rule_release import RuleReleaseService`（子进程内
   `rule_release.current_full_manifest = ...` 补丁语义不变）。
3. **全模板复查**：三个模板逐处核对花括号（approve/publish 的结果
   字典均已 `{{}}` 转义、无 f-string、无其他裸字面量）与导入（均
   为真实存在的符号）；各模板恰含一个 `{root}` 占位符。
4. 预期复测：`tests/test_rule_guard_wiring.py` **16 passed 0
   failed**。

## ⚠️ 第二轮验收补齐（codex 首轮实测 + 独立审查四点）

首轮实测如实记录：`tests/test_rule_guard_wiring.py` **11 passed in
47.21s，Ruff 0**。独立审查指出四项关键验收缺口，已补真实测试：

1. **双独立进程竞速（2 用例）**：回归 start_job 与 approve / publish
   各自真实两进程竞速（ready→go 双向屏障、提前退出即报、finally
   清理；子进程环境凭据白名单 + site 路径口径同既有竞速套件）。不变
   量（同库写事务串行化）：**审核/发布被阻断 ⇔ 回归行已先提交且审
   核行/发布事件为 0（无半写，拒绝文案词根定位为回归守卫）**；审核
   /发布成功 ⇔ 其事务先于回归行落盘（写入完整），回归随后合法启动
   ——approve/publish 不构成金标 running，互斥域如实区分。竞速父环
   境 manifests **不打补丁**（金标 runner 以真实输入清单计算证据，
   无补丁子进程重算一致）；发布子进程仅补完整回归清单以匹配测试专
   用装配行。
2. **会话在写锁等待期间被撤销**：持锁连接迫使 approve 阻塞，撤销会
   话后释放锁——写事务内 `_session` 重验拒绝（AuthenticationError）
   ，审核行不写、过期回归标记**不被触发**（行保持 running）——无凭
   据触发的状态改变不提交。线程时序如实声明：无论子线程卡在 phase1
   前还是写锁上，最终保证一致。
3. **已完成 publish 的 request_id 幂等重放位于守卫前**（既有契约）
   ：重放只返回原事件、发布事件仍 1 行、回归 running 行零触碰；即
   使此时回归任务在运行（守卫本应阻断「新」发布）也不阻断——**如
   实声明：重放不重新过守卫属既有设计（回放无状态改变），非本块放
   宽**；对照断言：新 request_id 同参数被守卫阻断。
4. **rollback 未接守卫——既有行为固化（非安全声明）**：回归 running
   + 金标闸 blocked 时回滚仍可执行（应急通道优先），回归行不被回滚
   触碰/处置。**未验证/策略待定如实列出**：回滚期间回归任务持续运
   行不阻断、回滚不校验金标闸、回滚是否需要独立确认流程——均属后
   续策略决定，**不宣称 rollback 已被互斥保护**。

发布事实边界重申：竞速/回滚测试中的完整回归证据均为测试专用装配，
无生产写入路径——**正式完整回归成绩尚不存在，发布保持事实关闭**。

## 交付内容（2 既有文件小改 + 1 helper + 1 新测试文件 + 守卫测试扩展）

### 1. `rule_review_ledger.review`（审核 approve 执行守卫）

versioned+approve 写事务内、`require_validation_ready` 之后、审核行
写入之前：

```python
RegressionJobRepository.ensure_repository(conn)          # 同事务原子升级
regression_block = regression_block_state(conn, time.time())
if regression_block is not None:
    conn.commit()                                        # 标记先提交
    raise RuntimeError(regression_block_message(...))    # 后拒绝
```

- 阻断时本事务**不写审核行/不盖章**（检查位于首个写入点之前）；
- 过期 running → 同事务置 abandoned 并**随显式 commit 持久化**（提交
  不是处置；过期不证明进程清场）→ 提交后按文案拒绝；
- **reject 不接线**（codex 三轮裁定退回畅通性维持）；非 versioned
  approve（本机历史记录路径）不接线（与金标闸同范围）；
- 鉴权先行不变：`_session(admin=True)` 在检查之前——无凭据/无权用户
  不触发任何状态改变。

### 2. `rule_release.publish` phase2（发布执行守卫）

`require_validation_ready` 之后同款三行接线（同一文案 helper）：
- 幂等回放**先行于**本检查（命中既有事件直接返回，无状态改变）；
- 阻断时版本切换/发布事件/审计**零写入**（事务无半态）；
- phase1 只读阶段不接线；**rollback 不接线**（应急通道，现状既不查
  金标闸也不查回归——如实边界：回滚不构成全流程互斥的一部分）。

### 3. `rule_job_mutex.regression_block_message`（拒绝文案单一来源）

词根与 validate 拒绝文案一致（「实验回归任务进行中」「已标记废弃」
「未处置」子串兼容既有测试口径）；未知形态兜底文案，不泄露细节。

### 4. 只读守卫零改动（`rule_validation_guard` 原样）

「不在普通只读守卫中写入」——守卫模块一行未动；金标闸检查语义照旧
（blocked 含已过期 running 金标 → 拒绝）。

### 5. 仓库守卫测试扩展（`test_rule_regression_jobs.py`）

`test_no_app_module_imports_repository`：白名单从 1 个接入点扩展为
**3 个受控接入点**（validate / review / release——本块接线所需），
核验收紧为「接入点集合精确相等 + 每处恰一个 from-import」，漂移立即
报错；其余模块继续全量 AST 禁止（守卫未删、精神保持）。

## 新测试（`tests/test_rule_guard_wiring.py`，10 用例，服务级真实路径）

夹具 `wiring_env`：versioned 全链路（普通用户提交 + 合成金标 validate
完成 + manifests 与既有发布套件同口径 monkeypatch）；回归行经仓库
`start_job` 真实状态机播种。

1. approve 被回归 running 阻断：审核行不写、回归行原样、发布事件 0；
2. approve 过期回归：先提交后拒绝（abandoned 持久、disposition 空）
   + 重试「未处置」持续阻断（提交不是处置）；
3. 无权用户/无凭据 token：鉴权先行，零状态改变（回归行原样、无审核
   行）；
4. reject 退回不受回归阻断（退回畅通性维持）；
5. 无任务正常路径：approve 通过、零回归副作用行、自审标志如实；
6. **旧库原子升级**：仓库两表整体缺失 → approve 同事务升级成功、
   marker 随事务持久（整体删除边界如实）；
7. **坏库 fail-closed**：仅标记行缺失（触发器逐字重建法，损坏精确单
   一）→ approve「标记行缺失」拒绝、审核行不写；
8. publish 被回归 running 阻断：发布事件 0、无新版本行、active 代次
   不变（事务无半态）；
9. publish 过期→未处置持续阻断（发布事件始终 0）+ 回归路径不落金标
   闸（blocked 仍 0、回归 id 绝不入 control）；
10. 金标闸 blocked → publish 既有守卫「待检查」拒绝（回归侧未触碰）。

## 边界（如实）

- **发布保持事实关闭**：publish 正常路径依赖完整回归证据，其生产写
  入路径不存在（`_insert_full_result` 与既有套件同为测试专用装配）；
  正式完整回归成绩**尚不存在**，不得伪造或宣称可发布；
- 全流程互斥仍未完整验收：跨进程协议外旧版进程不阻；disposition 处
  置工具仍不存在（未处置 abandoned 恢复途径缺失是刻意安全语义）；
- 本会话不运行命令；全部交 Codex 独立实测（见下）。

## 请 codex 执行与审核（第二轮）

1. `python -X utf8 -m pytest -q tests/test_rule_guard_wiring.py
   tests/test_rule_regression_jobs.py tests/test_rule_job_mutex.py
   tests/test_rule_release.py tests/test_rule_review_ledger.py` +
   ruff + pyright（全部 0 基线）；竞速两用例含子进程启动，预计各
   数十秒；
2. 第二轮四点复核：竞速不变量与无半写（两分支口径如实——approve/
   publish 先赢时回归随后合法启动，不伪称「同时只存在其一」）；撤
   销会话的重验拒绝与零状态改变；幂等重放契约的如实声明；rollback
   固化测试不构成安全声明；
2a. 第四轮复核：撤权测试的确定性信号钩子（事件置位=首次鉴权完成、
   写锁保证撤权先于 phase2 重验）；竞速一次只观测一个串行化顺序的
   如实口径与两方向定向覆盖（先行后效用例 + 既有回归先行阻断用例）；
3. 首轮既有点继续复核：接线位于鉴权之后/首写之前；阻断路径
   commit-then-raise 的提交内容**仅限**过期标记与仓库升级；reject/
   非 versioned/rollback 未接线；守卫模块零改动；
4. 对 M1 下一块（处置工具/受控恢复）的设计意见。

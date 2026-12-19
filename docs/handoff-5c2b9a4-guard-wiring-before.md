# 开发前交接：M1 第二块——审核/发布守卫接入回归互斥

日期：2026-11-15　基线：`5c2b9a4`　执行：Claude Code
（本会话不运行命令——以下为代码层现状核实与设计，**未经实跑**）

## 目标（boss 指令拆解）

真实执行路径（审核 approve / 发布 publish）在**同一鉴权写事务**内
fail-closed 检查：①金标安全闸 ②回归任务 running / 未处置
abandoned。约束：

- 不在普通只读守卫中写入；无凭据/无权用户触发的状态改变不得提交；
- 正常旧库显式**原子升级**；marker 缺失/损坏**不静默创建**；
- 用户/管理员权限如实区分（自审已获允许）；**过期不意味着进程清场**；
- 正式完整回归成绩尚不存在——不伪造、不放开发布；
- 最小接线；开发前后交接；真实 API/服务级测试。

## 现状核实（逐文件，本会话已通读）

### `rule_validation_guard.py`（只读守卫，不改）

- `validation_state(conn)`：无验证域表 → ready（未初始化旧库）；闸落
  或 running（含**已过期** running）→ blocked；只读，零写入。
- `require_validation_ready`：raise 文案「测试正在进行或进程状态待检
  查，暂不能审核通过或发布」。**全仓库恰两处调用**：审核
  `rule_review_ledger.review`（versioned+approve 分支内）与发布
  `rule_release.publish`（第二阶段）。`rollback` **不调用**（应急通
  道，现状如此）。

### `rule_review_ledger.review`（审核路径）

- 写事务 `BEGIN IMMEDIATE` → `_session(conn, token, admin=True)`
  **鉴权先行** → `require_validation_ready`（仅 versioned+approve）
  → 候选/基线完整性 → 金标证据链核验（job completed + result 契约
  + 恢复代次盖章 + 环境清单一致 + expected_validation_id）→ INSERT
  审核行（显式列名）→ 仅 versioned+approve 盖章。
- **reject 不查闸不盖章**（codex 三轮裁定：退回路径不得被账本异常连
  带阻断）——本块维持。**非 versioned approve** 是「本机历史记录」
  路径，不查闸——本块维持（接线范围 = versioned+approve）。
- 自审已获允许：`self_review = actor == submitted_by` 照旧。
- 首个写入点 = 审核 INSERT（L262）——阻断检查必须在其前。

### `rule_release.publish`（发布路径）

- **双阶段**：phase1 只读（BEGIN，鉴权+候选+快照+清单计算）；phase2
  `BEGIN IMMEDIATE` → 鉴权 → **幂等回放先行**（actor+request_id 命
  中直接返回既有事件，不再过闸——回放无状态改变）→
  `require_validation_ready`（L191）→ 候选/基线完整性 → 证据链
  （job/validation/review/full 四方绑定 + 金标证据契约 + 恢复代次三
  章核验 + 完整回归记录）→ 写版本/切换/事件/审计。
- **完整回归证据无生产写入路径**（`_insert_synthetic_full_result`
  仅为测试夹具，注释明示）——发布对真实流量事实性关闭，本块不打开。
- phase2 首个写入点 = 版本 INSERT（L240）——阻断检查必须在其前。

### `rollback`（不接线，如实声明）

- 现状既不查金标闸也不查回归（应急恢复通道）；本块**维持不接线**，
  避免「卡死的回归任务阻断事故回滚」。边界如实：回滚不构成全流程
  互斥的一部分。

### 迁移/诊断（已在前块完成，本块只消费）

- `RegressionJobRepository.ensure_repository`：全新库整体创建（整体
  删除不可区分边界）；恰缺其一/标记行缺失/定义篡改/未知对象/索引属
  性不符一律 fail-closed RuntimeError，**不静默补装**——本块旧库升
  级与坏库反例直接复用。
- `rule_job_mutex.regression_block_state`：running 未过期 → 阻断
  （无写入）；过期 → **同事务**置 abandoned（提交不是处置）→ 阻断
  ；未处置 abandoned → 持续阻断。**过期标记不证明旧进程已结束**。
- `migration_inspection` 已计回归两表；`account_review_migration`
  已有成对/标记/running 拒绝；`rule_validation_diagnosis` 已收录
  reason=`expired_job`（前一轮修正）。

### 测试现状

- `test_rule_review_ledger.py`：非 versioned 账本（不走金标闸）；
  自审/权限/重复决定/并发单决/append-only 触发器已覆盖。
- `test_rule_release.py`：`setup_release` 夹具（manifests monkeypatch
  `"a"*64`/`"c"*64` + 合成金标 runner + validate + versioned approve
 ）；`_insert_synthetic_full_result` 测试专用装配；已覆盖发布权限/
  完整回归缺失/金标闸两态（blocked/running）/并发单赢+rollback。
- `tests/helpers.create_active_account`：建号+首登改密。

## 接线设计（最小改动）

1. **`rule_job_mutex`** 新增 `regression_block_message(block)`：拒绝
   文案单一来源；词根与 validate 拒绝文案一致（「实验回归任务进行中
   」「已标记废弃」「未处置」子串兼容）。
2. **`rule_review_ledger.review`**（versioned+approve 分支）：
   `require_validation_ready(conn)` 之后、候选核验之前——
   `RegressionJobRepository.ensure_repository(conn)`（同事务显式原子
   升级；坏库 fail-closed）+ `regression_block_state(conn, time.time
   ())`；阻断 → **显式 commit**（过期 abandoned 标记/仓库创建持久化
   ，提交不是处置）→ `RuntimeError(regression_block_message(...))`。
   事务其余部分（审核行/盖章）不写。
3. **`rule_release.publish`** phase2：`require_validation_ready` 之后
   同款接线；阻断 → commit → RuntimeError；版本切换/发布事件不写。
   phase1 只读不接线；幂等回放先行不接线（无状态改变）。
4. **守卫模块零改动**（保持只读）；**rollback 零改动**（如实边界）。
5. 鉴权顺序不变：两处接线的状态改变均只能由**已鉴权管理员**触发；
   无凭据用户在 `_session` 即被拒，不产生任何提交。

## 测试计划（`tests/test_rule_guard_wiring.py`，服务级真实路径）

夹具复用 `setup_release` 模式（manifests monkeypatch + 合成金标 +
versioned 提交 + validate + approve 前置）。用例：

1. 回归 running（未过期）→ approve 拒绝「进行中」：审核行未写、回归
   行原样、发布事件 0；
2. 过期 running → approve 拒绝「已标记废弃」且 **abandoned 行已持久
   （disposition 仍空）**；重试 → 持续阻断「未处置」（提交不是处置
   ；过期≠清场）；
3. 其他用户 approve → AuthorizationError，回归行原样；无凭据 token →
   AuthenticationError，同样零状态改变；reject 决定不受回归阻断
   （退回路径维持畅通）；
4. 无任务正常路径 → approve 成功：仓库在场、回归行 0、审核行+盖章
   正常；
5. 正常旧库（仓库两表整体缺失→drop 触发器+表）→ approve 同事务原子
   升级成功（整体删除边界如实）；
6. 坏库（标记行缺失，触发器逐字重建法）→ approve fail-closed「标记
   行缺失」，审核行未写；
7. 发布阻断：回归 running/未处置两路 → RuntimeError，发布事件 0、
   active version 代次不变（事务回滚无半态）；金标闸 blocked →
   publish 拒绝「待检查」（既有守卫）且回归侧未被触碰；
8. 发布正常路径仅以测试专用装配（`_insert_synthetic_full_result`
   同款）验证守卫放行——**不构成生产完整回归生产者，发布保持关闭**。

## 边界（如实）

- 接线后**全流程互斥仍未完成**：竞速互斥（validate/start）+ 执行守
  卫（review/publish）已覆盖，但跨进程协议外旧版进程不阻；诊断/恢
  复工具（disposition 写入）仍不存在；
- publish 正常路径测试依赖测试专用完整回归装配——生产发布事实关闭
  不变；正式完整回归成绩**尚不存在**；
- 本会话不运行命令：全部改动交 Codex 独立实测。

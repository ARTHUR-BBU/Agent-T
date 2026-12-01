# M1 块 A 设计：审批制 nodeid 收集基线 + 正式生产者接线（2026-11-23）

## 一句话方向

给已有的"实验对照清单"组件装上**审批锁**：冻结的必跑清单只有经过具名审批，才有资格当正式完整回归的对照基准；审批与清单摘要绑定，清单改一个字审批即失效。硬门禁 `_FULL_REGRESSION_TRUST_READY` 本轮**不动**，只把三条前置里的第一条做成真实现。

## 类比

现在仓库里有一份"考试范围清单"，但它是实习生随手贴在墙上的（维护直连、无审批、可随手覆盖）——监考老师（正式生产者）根本不敢拿它当准绳，所以正式发布一直锁死。本轮做的事：清单必须由出卷人签字（冻结人具名）、教务审核盖章（审批行落库、与清单内容指纹绑定）才能上墙；清单换一版，旧章自动作废，必须重新盖章。

## 现状（证据）

- `rule_regression_baseline.py`：`freeze_expected_nodeids` 冻结清单（键 = 范围标识+原工作树指纹+候选摘要三元组），**无审批状态**、INSERT OR REPLACE 可无审批覆盖（docstring 自认挂账）、无 HTTP 路由（维护直连）。
- `rule_full_regression_service.py:51`：`_FULL_REGRESSION_TRUST_READY=False`，三条前置白纸黑字：①审批制完整 nodeid 基线未实现 ②依赖/环境文件级绑定未实现 ③未独立验收。
- 实验路径已有完整收集/比对/落档组件（比对函数为纯函数可复用）。

## 方案（新表 + 接线，不动存量 schema）

1. **新表 `rule_regression_baseline_approvals`**（append-only + 防篡改触发器 + 迁移参考库同源——沿用 `rule_full_regression_requests` 先例）：
   - 列：审批 id、三元组键（scope/input_manifest/candidate 摘要）、`nodeids_sha256`（审批绑定的清单指纹）、审批人 id（FK account_users）、`self_approved`（审批人==冻结人时置 1，如实具名）、审批理由（必填）、created_at。
   - 审批有效性判定：同键 + 同 `nodeids_sha256` 的审批行存在 → 有效；基线被覆盖为不同内容 → 指纹不符 → 旧审批自动失效（**闭合"覆盖无审批"挂账**，无需改基线表）。
2. **服务层函数**（无 HTTP，本块范围收窄）：
   - `approve_baseline(conn, *, 三元组, nodeids_sha256, approver_id, reason)`：基线存在且指纹一致才可批；审批行 append-only。
   - `get_baseline_approval(conn, 三元组, nodeids_sha256)`：读审批态。
   - freeze 的 docstring 同步更新（审批机制已实现，冻结仍不等于已审批）。
3. **正式生产者接线**（`rule_full_regression_service`）：
   - 任务开始：按本次（范围标识、输入清单、候选摘要）查基线 → **无基线或未审批 → 拒绝启动**（fail-closed，零任务行，原因入档）；
   - 任务结束：执行器上报的完整收集集合与**已审批**基线比对（复用现有纯比较函数），缺失/新增/重复任一 → abandoned 持久阻断；
   - 审批检查发生在既有绑定核验链内（同事务）。
4. **硬门禁不动**：`_FULL_REGRESSION_TRUST_READY` 仍 False（剩依赖绑定+独立验收两条前置）；本轮 `passed` 仍恒 False，如实落 `not_passed` 原因。

## 明确不做（本轮边界）

- 依赖/环境文件级绑定 → **块 B**（下一批：解释器+三方包+环境清单绑定进任务证据）。
- 审批的 HTTP 路由/UI → 后续（M2 端点矩阵块一并做权限面）。
- 放开硬门禁 → 必须三条前置齐 + 独立验收 + **用户明确批准**，本轮不碰。

## 测试计划

- 审批状态机专项：未审批拒绝 / 指纹不符拒绝 / 覆盖后旧审批失效 / 自审批如实置位 / 审批行防篡改触发器 / 非管理员拒绝。
- 正式链路专项：已审批基线 + 迷你套件全绿 → 技术条件齐但 `passed=False`（门禁未开，原因含剩余两条前置）；未审批基线 → 拒绝启动零任务行；清单漂移 → abandoned。
- 全量回归 + ruff + 触碰文件 pyright + git diff --check，全门禁独立实跑（Hermes）。

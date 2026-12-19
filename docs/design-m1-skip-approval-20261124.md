# M1-E 设计：完整回归 skip 审批白名单（块 A 延续，2026-11-24）

## 为什么

真实全量回归 2302 项含 7 个 skipped（Windows 平台条件 skip，如 POSIX
专属进程组用例）。执行器层 skipped/xfail 一律拒绝（保守首版，rcv 注释
早写明「批准白名单与逐项原因比对未实现，挂账」），服务层继承
not_passed_reasons 且 evidence_eligible 要求 passed=True → Windows 上
正式完整回归永远不通过。需要具名审批通道，其余 fail-closed 语义不变。

## 语义

- 新表 `rule_regression_skip_approvals`（append-only + 防 UPDATE/DELETE/
  REPLACE 触发器，与审批表同款风格）：绑定**基线审批行**
  （baseline_approval_id）+ nodeid + 理由（去空白 ≥8 字）+ 具名审批人；
  UNIQUE(approval_id, nodeid)，UNIQUE 触发器兜底——同一审批重复批准
  同一项拒绝（要改清单须重新走基线审批）。
- `approve_skips` 前置 fail-closed：审批行存在；**self_approved=1 拒绝**
  （冻结人=审批人不得给自己开豁免）；每个 nodeid 必须在该审批当前绑定
  的基线 nodeids 集合内（越界列前 3 项拒绝）；基线被覆盖 → 指纹不符 →
  要求先重新冻结并审批。
- 服务层豁免：仅当 unapproved_skip 是执行器唯一不通过原因（短码集合
  ⊆ {unapproved_skip}）且全部实跑跳过项都在白名单内时，移除该原因并
  技术通过；否则追加「未审批跳过 N 项（审批白名单外）」如实入档。

## 边界（如实）

- xfail 与 skip 同走白名单（执行器上报统一 skipped_or_xfail_nodeids）。
- 批准 ≠ 要求跳过：批准项实际通过不计失败（白名单只是允许，不是预期）。
- 理由文本只存表里，证据（result_evidence/响应）只落 approval_id 与
  applied/approved 计数，不塞全文。
- 基线重新审批 → 新 approval_id → 旧 skip 白名单自动失效（绑定即失效，
  存储面测试钉死）。
- 执行器 rcv 零改动（仍保守记 unapproved_skip）；硬门禁
  _FULL_REGRESSION_TRUST_READY 本块不动——豁免只影响
  evidence_eligible，passed 仍恒 False。

"""Bidirectional same-database mutex between gold and regression jobs.

M1 首块：金标验证任务（rule_validation_jobs）与实验回归任务
（rule_regression_jobs）的同库双向互斥检查。只操作调用方传入的显式
事务连接——检查/标记均在调用方的 BEGIN IMMEDIATE 事务内完成（与
各自任务创建同事务）；**过期/废弃标记的拒绝必须由调用方在事务成功
提交后报告**（本模块只返回状态 dict，标记写入后自身不抛业务异常）。

诚实边界：
- control 写入只发生在**金标域过期清理**，last_job_id 恒为金标 job id
  （回归任务 id 绝不写入 control）；
- 金标过期清理镜像 validate 自身语义（abandoned + 落闸，已阻断时
  保留原原因），供回归侧触发时复用；拒绝在调用方提交后报告；
- 未处置回归 abandoned 行（disposition IS NULL）对**双侧**持续阻断
  （处置工具未实现，模块不提供任何解除途径）；
- 跨进程不阻止「不认识本协议的旧版进程」；不产发布成绩、不接发布；
- **全流程互斥/发布安全不在此宣称**：审核/发布门
  （require_validation_ready）当前只校验金标闸，不含本互斥——运行中
  的回归任务不阻断审核/发布，属 M1 后续接线块（如实在案，禁止对外
  宣称已完成全流程互斥或发布安全）。
"""
from __future__ import annotations

import sqlite3
from typing import Any


def regression_block_state(conn: sqlite3.Connection, now: float) -> dict[str, Any] | None:
    """回归任务侧状态（金标 validate 启动事务内调用）。

    前置要求（双审②）：调用方必须**先完成会话/候选权限重验**（金标
    validate 中即 _candidate 的鉴权与权限检查）再调用本函数——权限
    不足的用户不得触发回归任务仓库迁移或过期标记。返回：

    - None——不阻断，金标可创建任务；
    - {"kind": "running", "job_id"}——未过期回归运行中（阻断，无写入）；
    - {"kind": "expired_abandoned", "job_id", "expire_alerts"}——过期
      回归行已在**本事务**标记 abandoned（持久化随调用方提交）；调用
      方须在提交成功后报告拒绝；
    - {"kind": "undisposed_abandoned", "job_ids"}——存在未处置 abandoned
      行（持续阻断，处置工具未实现）。"""
    running = conn.execute(
        "SELECT id,lease_until,disposition FROM rule_regression_jobs "
        "WHERE status='running' ORDER BY started_at DESC LIMIT 1").fetchone()
    if running is not None:
        if running[1] > now:
            return {"kind": "running", "job_id": running[0]}
        conn.execute(
            "UPDATE rule_regression_jobs SET status='abandoned' "
            "WHERE id=? AND status='running'", (running[0],))
        return {"kind": "expired_abandoned", "job_id": running[0],
                "expire_alerts": [{"kind": "expired_job_abandoned",
                                   "job_id": running[0]}]}
    pending = [row[0] for row in conn.execute(
        "SELECT id FROM rule_regression_jobs "
        "WHERE status='abandoned' AND disposition IS NULL ORDER BY started_at")]
    if pending:
        return {"kind": "undisposed_abandoned", "job_ids": pending}
    return None


def gold_block_state_and_cleanup(conn: sqlite3.Connection, now: float) -> dict[str, Any] | None:
    """金标任务侧状态与过期清理（回归仓库 start 事务内调用）。返回：

    - None——不阻断，回归可创建任务；
    - {"kind": "running", "job_id"}——未过期金标运行中（回归侧 busy，
      无写入）；
    - {"kind": "expired_cleaned", "job_id", "alerts"}——过期金标行已在
      **本事务**镜像 validate 自身语义清理：任务置 abandoned + control
      落闸（reason='expired_job'——独立复审修正：复用诊断
      rule_validation_diagnosis._KNOWN_REASONS 既有已知值，语义同为
      「验证任务过期」，不扩展恢复协议词表；last_job_id=金标 id，
      已阻断时保留原字段）；调用方（回归仓库按「标记写入后只返回」
      协议）在提交成功后报告阻断，且**不得**在该事务创建回归任务；
    - {"kind": "control_blocked"}——金标安全闸已落（历史过期/异常），
      回归侧阻断（闸未离线恢复前不放行，双审①）。

    fail-closed（双审①）：金标任务表/闸表缺失、闸控制行缺失一律
    RuntimeError——缺表/缺行**不得视为安全**。"""
    for table in ("rule_validation_jobs", "rule_validation_control"):
        present = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,)).fetchone()
        if present is None:
            raise RuntimeError(f"金标任务表缺失（{table}），需离线核查")
    control = conn.execute(
        "SELECT blocked FROM rule_validation_control WHERE id=1").fetchone()
    if control is None:
        raise RuntimeError("规则验证控制行缺失，需离线核查")
    if control[0]:
        return {"kind": "control_blocked"}
    running = conn.execute(
        "SELECT id,lease_until FROM rule_validation_jobs "
        "WHERE status='running' ORDER BY started_at DESC LIMIT 1").fetchone()
    if running is not None:
        if running[1] > now:
            return {"kind": "running", "job_id": running[0]}
        # 金标域过期清理：镜像 validate 自身语义（abandoned + 原子落闸，
        # 已阻断时保留原原因/时间/任务号——last_job_id 恒为金标 id）。
        # 独立复审修正：reason 复用诊断词表既有已知值 expired_job——
        # 语义同为「验证任务过期」，gold_expired_job 未被诊断收录会让
        # 诊断回显「未知原因」；不扩展恢复协议词表，告警 kind 不变
        conn.execute(
            "UPDATE rule_validation_jobs SET status='abandoned' "
            "WHERE id=? AND status='running'", (running[0],))
        cursor = conn.execute(
            "UPDATE rule_validation_control SET blocked=1, "
            "reason=CASE WHEN blocked=1 THEN reason ELSE ? END, "
            "updated_at=CASE WHEN blocked=1 THEN updated_at ELSE ? END, "
            "last_job_id=CASE WHEN blocked=1 THEN last_job_id ELSE ? END WHERE id=1",
            ("expired_job", now, running[0]))
        if cursor.rowcount != 1:
            raise RuntimeError("测试安全状态不可用")
        return {"kind": "expired_cleaned", "job_id": running[0],
                "alerts": [{"kind": "gold_expired_job_abandoned",
                            "job_id": running[0]}]}
    return None


# —— M1 第二块：审核/发布守卫接线（拒绝文案单一来源）——

_REGRESSION_BLOCK_MESSAGES = {
    "running": "实验回归任务进行中，暂不能审核通过或发布",
    "expired_abandoned": "过期实验回归任务已标记废弃（提交不是处置），"
                         "须离线处置后重试",
    "undisposed_abandoned": "存在未处置的实验回归任务，须先离线处置",
}


def regression_block_message(block: dict[str, Any]) -> str:
    """审核/发布守卫接线的拒绝文案（与 validate 拒绝文案同一词根，
    便于测试与运营口径一致；未知形态走兜底文案，不泄露内部细节）。"""
    fallback = "实验回归任务状态异常，暂不能审核通过或发布"
    kind = block.get("kind")
    # 显式类型收窄（pyright）：非 str 的 kind 一律走兜底文案，不静默放行
    if not isinstance(kind, str):
        return fallback
    return _REGRESSION_BLOCK_MESSAGES.get(kind, fallback)

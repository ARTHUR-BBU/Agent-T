"""Read-only offline diagnosis of the rule-validation safety gate.

安全恢复 v4 第一小块（codex 裁定范围）：**只读诊断**——不含解锁、不删除/
清理、不迁移、不重启机器。调用方必须**显式指定**账户库绝对路径（不读
`ACCOUNT_DB_PATH` 等任何环境变量做回退）；库不存在/目录/相对路径直接拒绝。

连接使用 sqlite 只读模式（`mode=ro` + `query_only` + `trusted_schema=OFF`），
不经 `AccountStore` 等会建表的构造器，**不写入主库文件**。诚实限定（codex
复跑实测口径）：mode=ro/query_only **不保证** WAL 模式下的 `-wal`/`-shm`
附属文件完全不被创建或更新——以 WAL 库实测（含打开中的写连接、未
checkpoint 的最新提交值可见性）并在此如实声明；不使用 `immutable=1`。

报告拆分 `guard_state`（guard 原始判定）与 `overall`（诊断总体）：
- 分节查询缺列/结构无法解读 → `overall=unknown`（guard 状态亦报 unknown）
- 结构损坏（表缺一/标记行缺失/触发器缺失或未知/integrity 非 ok）→ `invalid`
- 三表齐但恢复账本三表全缺 → `unknown`（**无法区分未初始化旧库与账本整体
  丢失，待确认**——绝不 ready）
- 其余才采信 guard（ready/blocked/running）
控制行 reason 只回显已知白名单值，未知原因不回显原文。触发器仅核验
**名称与所属表**，未验证内容——不构成防护已验证的声明。不输出 token/
合同内容/密钥。**不可声称进程清场或可安全解锁**——每份报告固定携带
边界文案。
"""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from app.services.rule_validation_guard import validation_state
from app.services.rule_validation_service import _RECOVERY_EXPECTED_TRIGGERS

_VALIDATION_TABLES = ("rule_validation_control", "rule_validation_jobs", "rule_validation_results")
_LEDGER_TABLES = ("rule_validation_recovery_log", "rule_evidence_generations",
                  "rule_validation_recovery_marker")
_KNOWN_REASONS = {"", "uncertain_process", "expired_job",
                  "控制行缺失，防御阻断，需离线核查"}
_RUNNING_LIMIT = 50
_BOUNDARIES = (
    "本诊断为只读检查，不构成进程清场证明：事故发生时的进程与子进程是否已退出无法核验",
    "临时工作区（TEMP 下 agent-t-rule-check-* 残留）未核验",
    "本诊断不构成可安全解锁的依据；解锁须经受控离线流程（尚未实现）",
    "服务进程内存中的锁定标志对本工具不可见（仅数据库状态可查）",
    "只读模式下 WAL 附属文件（-wal/-shm）仍可能被创建或更新；主库文件不写入",
    "触发器仅按名称与所属表核验，未验证触发器内容——不构成防护已验证的声明",
)


def _reject_path(path: Path) -> None:
    if not path.is_absolute():
        raise ValueError("账户数据库必须使用绝对路径（显式指定，不读环境变量）")
    if not path.exists():
        raise ValueError(f"账户数据库不存在：{path}")  # 拒绝不存在库，不创建
    if not path.is_file():
        raise ValueError(f"账户数据库路径不是文件：{path}")


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}


def _trigger_snapshot(conn: sqlite3.Connection, full_ledger: bool) -> dict[str, Any]:
    """账本域齐备时核验预期触发器的**名称与所属表**（不验证内容——不构成
    防护已验证）；不齐备时如实声明不适用（整域缺失属历史形态）。"""
    if not full_ledger:
        return {"expected_triggers_missing": [], "unknown_triggers": [],
                "trigger_check": "not_applicable（账本域不完整）"}
    existing = {row[0]: row[1] for row in conn.execute(
        "SELECT name,tbl_name FROM sqlite_master WHERE type='trigger'")}
    missing = sorted(name for name, table in _RECOVERY_EXPECTED_TRIGGERS.items()
                     if existing.get(name) != table)
    unknown = sorted(name for name, table in existing.items()
                     if table in _LEDGER_TABLES and name not in _RECOVERY_EXPECTED_TRIGGERS)
    if missing or unknown:
        verdict = "failed"
    else:
        verdict = "ok（仅核验名称与所属表；触发器内容未验证，不构成防护已验证）"
    return {"expected_triggers_missing": missing, "unknown_triggers": unknown,
            "trigger_check": verdict}


def _job_brief(row: sqlite3.Row) -> dict[str, Any]:
    # exists 显式为 True：与挂空形态（exists=False +「无法核验」注记）契约一致，
    # 消费方不会把查到的事故 job 误判为查不到（codex 复跑 R7）
    return {"id": row["id"], "exists": True,
            "candidate_id": row["candidate_id"], "actor_id": row["actor_id"],
            "status": row["status"], "started_at": row["started_at"],
            "lease_until": row["lease_until"],
            "lease_expired": bool(row["lease_until"] is not None and row["lease_until"] <= time.time())}


def diagnose_gate(db_path: Path) -> dict[str, Any]:
    """只读诊断目标账户库的规则验证安全闸状态；返回 JSON 可序列化字典。

    主库文件不写入（`query_only` 拦截 + 快照哈希测试锁定）；WAL 附属文件
    可能被创建或更新（见模块说明，如实限定）。"""
    path = Path(db_path)
    _reject_path(path)
    report: dict[str, Any] = {
        "db_path": str(path.resolve()),
        "read_only": True,
        "scope": "只读诊断（主库文件不写入；WAL 附属文件可能创建或变化）；"
                 "不含解锁、清理、迁移；不构成可安全解锁依据",
        "boundaries": list(_BOUNDARIES),
    }
    uri = path.resolve().as_uri() + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error:
        # codex R8：连接失败与其他失败统一字段口径——overall/guard_state
        # 一律 unknown，调用方无需按失败类型分支处理；不泄露异常明细
        report["readable"] = False
        report["error"] = "sqlite3.Error"
        report["overall"] = "unknown"
        report["guard_state"] = "unknown"
        return report
    with closing(conn):
        conn.row_factory = sqlite3.Row
        damage_issues: list[str] = []   # 结构/防护损坏 → invalid
        query_issues: list[str] = []    # 缺列/无法解读 → unknown
        try:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("BEGIN")
            integrity = conn.execute("PRAGMA quick_check").fetchone()[0]
        except sqlite3.DatabaseError:
            # codex R8：同上统一 unknown；只报异常类名，不泄露明细
            report["readable"] = False
            report["error"] = "sqlite3.DatabaseError"  # 文件非 SQLite 或严重损坏
            report["overall"] = "unknown"
            report["guard_state"] = "unknown"
            return report
        report["readable"] = True
        report["integrity"] = integrity
        if integrity != "ok":
            damage_issues.append("integrity_not_ok")

        def _safe(query: str, params: tuple = ()) -> Any:
            """缺列/无法解读统一安全查询：错误记入 query_issues（overall
            unknown），返回 None 哨兵；不向调用方抛异常、不泄露明细。"""
            try:
                return conn.execute(query, params).fetchall()
            except sqlite3.Error:
                query_issues.append("query_failed")
                return None

        tables = _table_names(conn)
        trio = sorted(set(_VALIDATION_TABLES) & tables)
        ledger = sorted(set(_LEDGER_TABLES) & tables)
        full_ledger = len(ledger) == len(_LEDGER_TABLES)
        trigger_state = _trigger_snapshot(conn, full_ledger)
        if trio and len(trio) < len(_VALIDATION_TABLES):
            damage_issues.append("validation_tables_partial")
        if ledger and not full_ledger:
            damage_issues.append("recovery_tables_partial")
        marker_row_present = False
        marker_rows = None
        structure_note = None
        if full_ledger:
            # codex R8：marker 初始化行查询也走 _safe——同名表缺列不抛
            # OperationalError，统一记 query_issues → overall unknown
            marker_rows = _safe("SELECT initialized_at FROM rule_validation_recovery_marker "
                                "WHERE id=1")
            marker_row_present = bool(marker_rows)
            if marker_rows is not None and not marker_rows:
                damage_issues.append("recovery_marker_row_missing")
            damage_issues.extend(
                f"trigger:{name}" for name in trigger_state["expected_triggers_missing"])
            damage_issues.extend(
                f"trigger_unknown:{name}" for name in trigger_state["unknown_triggers"])
        elif trio and len(trio) == len(_VALIDATION_TABLES):
            # 验证三表齐但恢复账本**全部缺失**（codex R7 安全复审）：无法
            # 区分未初始化旧库与账本整体丢失 → 总体不得 ready（unknown 待确认）
            structure_note = "recovery_ledger_missing（未初始化旧库或账本整体丢失，待确认）"
        if not trio:
            structure_note = "validation_tables_missing（验证域从未初始化或为无关库，待确认）"
        report["structure"] = {
            "validation_tables": trio,
            "validation_complete": len(trio) == len(_VALIDATION_TABLES),
            "recovery_tables": ledger,
            "recovery_ledger_complete": full_ledger,
            "recovery_ledger_state": structure_note,
            "marker_row_present": marker_row_present,
            "damage_issues": damage_issues,
            "query_issues": query_issues,
            **trigger_state,
        }
        # 分节查询统一安全报错：缺列/无法解读 → query_issues（overall unknown）
        control = None
        if "rule_validation_control" in tables:
            rows = _safe("SELECT blocked,reason,updated_at,last_job_id "
                         "FROM rule_validation_control WHERE id=1")
            if rows is None:
                control = {"query_failed": True}
            elif rows:
                control = dict(rows[0])
                control["blocked"] = bool(control["blocked"])
                reason = control.get("reason")
                control["reason_known"] = reason in _KNOWN_REASONS
                if not control["reason_known"]:
                    control["reason"] = "<未知原因，未回显>"
            else:
                control = None  # 表在、行缺失（防御性阻断形态，结构事实照报）
        report["gate"] = {"table_present": "rule_validation_control" in tables,
                          "row_present": control is not None and not control.get("query_failed"),
                          "control": control}
        # guard 原始判定（结构无法解读时可能抛错 → unknown）
        try:
            guard_state = validation_state(conn)
        except sqlite3.Error:
            guard_state = "unknown"
        report["guard_state"] = guard_state
        # 事故 job（last_job_id 解析；挂空如实报「无法核验」）
        incident = None
        if control is not None and not control.get("query_failed") and control.get("last_job_id") \
                and "rule_validation_jobs" in tables:
            rows = _safe("SELECT id,candidate_id,actor_id,status,started_at,lease_until "
                         "FROM rule_validation_jobs WHERE id=?", (control["last_job_id"],))
            if rows is None:
                incident = {"id": control["last_job_id"], "query_failed": True,
                            "note": "事故任务查询失败，无法核验"}
            elif rows:
                incident = _job_brief(rows[0])
            else:
                incident = {"id": control["last_job_id"], "exists": False,
                            "note": "事故任务行不存在，无法核验当时现场"}
        report["incident_job"] = incident
        # running 任务与计数
        if "rule_validation_jobs" in tables:
            rows = _safe("SELECT id,candidate_id,actor_id,status,started_at,lease_until "
                         "FROM rule_validation_jobs WHERE status='running' "
                         "ORDER BY started_at LIMIT ?", (_RUNNING_LIMIT,))
            if rows is None:
                report["running_jobs"] = None
                report["running_truncated"] = None
            else:
                report["running_jobs"] = [_job_brief(row) for row in rows]
                report["running_truncated"] = len(rows) == _RUNNING_LIMIT
            counts: dict[str, Any] = {}
            for status in ("running", "completed", "failed", "abandoned"):
                count_rows = _safe("SELECT COUNT(*) FROM rule_validation_jobs WHERE status=?",
                                   (status,))
                counts[status] = count_rows[0][0] if count_rows is not None else None
            report["job_counts"] = counts
        else:
            report["running_jobs"] = None
            report["job_counts"] = None
        # 恢复域状态（缺失计 None；计数查询失败计 query_failed 哨兵）
        recovery: dict[str, Any] = {}
        if "rule_validation_recovery_log" in tables:
            unlock_rows = _safe("SELECT COUNT(*) FROM rule_validation_recovery_log "
                                "WHERE action='unlock'")
            recovery["unlock_generation"] = (unlock_rows[0][0]
                                             if unlock_rows is not None else "query_failed")
        else:
            recovery["unlock_generation"] = None
        if "rule_evidence_generations" in tables:
            stamp_rows = _safe("SELECT COUNT(*) FROM rule_evidence_generations")
            recovery["evidence_stamp_count"] = (stamp_rows[0][0]
                                                if stamp_rows is not None else "query_failed")
        else:
            recovery["evidence_stamp_count"] = None
        # codex R8：marker 初始化时间复用上方 _safe 查询结果（缺列 →
        # query_failed 记账 + None 哨兵，不抛异常）
        recovery["marker_initialized_at"] = (marker_rows[0][0]
                                             if marker_rows else None)
        report["recovery"] = recovery
        # 总体判定（codex R7 安全复审）：
        # ① 缺列/无法解读 → unknown（guard 未知照报）
        # ② 结构损坏 → invalid
        # ③ 三表全缺、或三表齐但恢复账本全缺 → unknown（待确认，绝不 ready）
        # ④ 其余采信 guard
        if query_issues:
            report["overall"] = "unknown"
        elif damage_issues:
            report["overall"] = "invalid"
        elif not trio or not full_ledger:
            report["overall"] = "unknown"
        else:
            report["overall"] = guard_state
        return report

"""离线风险闸只读诊断测试（合成库；安全恢复 v4 第一小块）。

覆盖：数据库不存在（拒绝且不创建文件）/相对路径/目录/非 SQLite 文件/
无表空库（overall=unknown）/坏结构（部分表→invalid）/锁定/正在运行/
事故 job（合法运行→abandoned 过渡）/未知原因不回显/账本代次/目标主库
字节不变/WAL 附属文件如实限定/显式路径与 ACCOUNT_DB_PATH 区分/无 token。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid

import pytest

from app.services.account_store import AccountStore
from app.services.rule_validation_diagnosis import diagnose_gate
from app.services.rule_validation_service import RuleValidationService

_PASSWORD = "testing-password-123"


@pytest.fixture
def full_domain(tmp_path, monkeypatch):
    """合成账户库 + 完整验证域；ACCOUNT_DB_PATH 指向**另一个**干扰库——
    诊断必须只看显式传入的路径。"""
    other = AccountStore(tmp_path / "other.sqlite")
    other.bootstrap_admin("decoy", "干扰库管理员", _PASSWORD)
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(tmp_path / "other.sqlite"))
    accounts = AccountStore(tmp_path / "demo.sqlite")
    accounts.bootstrap_admin("admin", "管理员", _PASSWORD)
    RuleValidationService(accounts)
    return accounts


def uuid_hex() -> str:
    return uuid.uuid4().hex


def _actor_id(accounts) -> str:
    with accounts._connect() as conn:
        return conn.execute("SELECT id FROM account_users LIMIT 1").fetchone()[0]


def _insert_candidate(accounts, actor_id: str) -> str:
    """合法候选行（外键与摘要一致）——job 外键依赖 rule_candidates。"""
    content = b"demo rule bytes"
    digest = hashlib.sha256(content).hexdigest()
    baseline = b"demo baseline bytes"
    base_digest = hashlib.sha256(baseline).hexdigest()
    candidate_id = uuid_hex()
    with accounts._connect() as conn, conn:
        conn.execute("INSERT INTO rule_candidates "
                     "(id,category,content,sha256,base_sha256,baseline,base_generation,"
                     "submitted_by,created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                     (candidate_id, "procurement", content, digest, base_digest, baseline,
                      1, actor_id, time.time()))
    return candidate_id


def _insert_running_job(accounts, candidate_id: str) -> str:
    """合法 running 任务（结果为空、无并发 running）；金标触发器放行。"""
    actor_id = _actor_id(accounts)
    job_id = uuid_hex()
    now = time.time()
    with accounts._connect() as conn, conn:
        conn.execute("INSERT INTO rule_validation_jobs "
                     "(id,candidate_id,actor_id,status,started_at,lease_until,result_id) "
                     "VALUES (?,?,?,?,?,?,?)",
                     (job_id, candidate_id, actor_id, "running", now, now + 600, None))
    return job_id


def _arm_block(accounts, reason="uncertain_process", job_id=None):
    with accounts._connect() as conn, conn:
        conn.execute("UPDATE rule_validation_control SET blocked=1, reason=?, updated_at=?, "
                     "last_job_id=? WHERE id=1", (reason, time.time(), job_id))


def test_rejects_missing_relative_and_directory_paths(tmp_path):
    missing = tmp_path / "nope.sqlite"
    with pytest.raises(ValueError, match="不存在"):
        diagnose_gate(missing)
    assert not missing.exists()  # 拒绝的同时绝不创建目标文件
    with pytest.raises(ValueError, match="绝对路径"):
        diagnose_gate("relative.sqlite")
    with pytest.raises(ValueError, match="不是文件"):
        diagnose_gate(tmp_path)


def test_unreadable_file_reported_without_content(tmp_path):
    junk = tmp_path / "junk.sqlite"
    junk.write_bytes(b"this is not a sqlite database" * 10)
    report = diagnose_gate(junk)
    assert report["readable"] is False and report["error"] == "sqlite3.DatabaseError"
    assert report["boundaries"]  # 边界文案仍在


def test_empty_or_unrelated_database_overall_unknown(tmp_path):
    path = tmp_path / "empty.sqlite"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE unrelated (x TEXT)")  # 仅有无关表
    report = diagnose_gate(path)
    assert report["readable"] is True
    assert report["structure"]["validation_tables"] == []
    assert report["guard_state"] == "ready"  # guard 原始判定（从未初始化=ready）
    assert report["overall"] == "unknown"  # 诊断总体：无法区分未初始化与无关库，绝不 ready
    assert "validation_tables_missing" in report["structure"]["recovery_ledger_state"] or \
        report["structure"]["recovery_ledger_state"]
    assert report["structure"]["damage_issues"] == []
    assert report["structure"]["query_issues"] == []
    assert any("不构成可安全解锁" in text for text in report["boundaries"])


def test_partial_structure_is_invalid(tmp_path):
    """验证三表只建了一半：guard 原样判定照旧输出，诊断总体 invalid
    （codex：raw guard 状态与诊断总体分离，结构不完整绝不给 ready）。"""
    path = tmp_path / "partial.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", _PASSWORD)
    RuleValidationService(accounts)
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("DROP TABLE rule_validation_results")
    report = diagnose_gate(path)
    assert report["guard_state"] == "ready"  # guard 原样判定照报（不篡改）
    assert report["overall"] == "invalid"  # 诊断总体：结构不完整，绝不 ready
    assert "validation_tables_partial" in report["structure"]["damage_issues"]


def test_missing_recovery_ledger_is_unknown_not_ready(full_domain, tmp_path):
    """codex R7 安全复审：验证三表齐但恢复账本三表**全部缺失**——无法区分
    未初始化旧库与账本整体丢失 → 总体 unknown（待确认），绝不 ready；
    guard 原样判定照报。"""
    accounts = full_domain
    with sqlite3.connect(accounts.path) as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        for name in ("recovery_log_no_update", "recovery_log_no_delete", "recovery_log_no_replace",
                     "evidence_generation_no_update", "evidence_generation_no_delete",
                     "evidence_generation_no_replace",
                     "recovery_marker_no_delete", "recovery_marker_no_update"):
            conn.execute(f"DROP TRIGGER IF EXISTS {name}")
        for name in ("rule_validation_recovery_log", "rule_evidence_generations",
                     "rule_validation_recovery_marker"):
            conn.execute(f"DROP TABLE IF EXISTS {name}")
    report = diagnose_gate(accounts.path)
    assert report["structure"]["validation_complete"] is True
    assert report["structure"]["recovery_ledger_complete"] is False
    assert "recovery_ledger_missing" in report["structure"]["recovery_ledger_state"]
    assert report["guard_state"] == "ready"  # guard 原样照报
    assert report["overall"] == "unknown"  # 绝不 ready：待确认
    assert report["structure"]["damage_issues"] == []  # 不是损坏，是待确认


def test_missing_column_queries_safe_and_overall_unknown(full_domain):
    """codex R7：结构查询遇缺列统一安全处理——overall unknown、guard 未知
    照报，不抛异常。"""
    accounts = full_domain
    with sqlite3.connect(accounts.path) as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("DROP TRIGGER validation_control_no_delete")
        conn.execute("ALTER TABLE rule_validation_control RENAME COLUMN reason TO reason_x")
    report = diagnose_gate(accounts.path)
    assert report["overall"] == "unknown"  # 缺列=无法解读，绝不 ready/invalid
    assert "query_failed" in report["structure"]["query_issues"]
    assert report["gate"]["control"]["query_failed"] is True


def test_missing_marker_column_safe_unknown(full_domain):
    """codex R8：同名 marker 表缺 initialized_at 列也走 _safe——统一
    unknown、不向调用方抛 OperationalError。"""
    accounts = full_domain
    with sqlite3.connect(accounts.path) as conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.execute("DROP TRIGGER recovery_marker_no_update")
        conn.execute("ALTER TABLE rule_validation_recovery_marker "
                     "RENAME COLUMN initialized_at TO initialized_at_x")
    report = diagnose_gate(accounts.path)
    assert report["overall"] == "unknown"
    assert "query_failed" in report["structure"]["query_issues"]
    assert report["recovery"]["marker_initialized_at"] is None  # 安全哨兵，无异常
    assert "OperationalError" not in json.dumps(report)


def test_non_sqlite_file_reports_uniform_unknown(tmp_path):
    """codex R8：非 SQLite 文件与连接失败统一字段——overall/guard_state
    均 unknown，错误只含异常类名，无明细泄露。"""
    junk = tmp_path / "junk.sqlite"
    junk.write_bytes(b"this is not a sqlite database" * 10)
    report = diagnose_gate(junk)
    assert report["readable"] is False
    assert report["error"] == "sqlite3.DatabaseError"  # 只报异常类名
    assert report["overall"] == "unknown"
    assert report["guard_state"] == "unknown"
    assert "file is not a database" not in json.dumps(report)  # 不泄露底层明细


def test_locked_gate_unknown_reason_redacted(full_domain):
    _arm_block(full_domain, "某用户输入的自由文本原因——可能含敏感信息")
    report = diagnose_gate(full_domain.path)
    assert report["overall"] == "blocked"
    assert report["guard_state"] == "blocked"
    control = report["gate"]["control"]
    assert control["blocked"] is True
    assert control["reason_known"] is False
    assert control["reason"] == "<未知原因，未回显>"  # 原文不回显
    assert "敏感信息" not in json.dumps(report)
    assert report["recovery"]["unlock_generation"] == 0
    assert report["structure"]["expected_triggers_missing"] == []


def test_known_reason_and_job_counts_reported(full_domain):
    job_id = _insert_running_job(full_domain, _insert_candidate(full_domain, _actor_id(full_domain)))
    with full_domain._connect() as conn, conn:
        conn.execute("UPDATE rule_validation_jobs SET status='abandoned' WHERE id=?", (job_id,))
    _arm_block(full_domain, "expired_job", job_id)  # 已知白名单原因
    report = diagnose_gate(full_domain.path)
    assert report["overall"] == "blocked"
    control = report["gate"]["control"]
    assert control["blocked"] is True and control["reason"] == "expired_job"
    assert control["reason_known"] is True
    assert report["job_counts"]["abandoned"] == 1
    assert report["incident_job"]["id"] == job_id


def test_running_job_reported_once_with_expiry_flag(full_domain):
    candidate = _insert_candidate(full_domain, _actor_id(full_domain))
    _insert_running_job(full_domain, candidate)
    report = diagnose_gate(full_domain.path)
    assert len(report["running_jobs"]) == 1  # 唯一 running 约束下恰一条
    assert report["running_jobs"][0]["lease_expired"] is False
    assert report["guard_state"] == "running"
    assert report["overall"] == "running"
    assert report["job_counts"]["running"] == 1


def test_incident_job_via_legal_transition(full_domain):
    """completed 直接插入被触发器阻止——合法路径：running → abandoned 过渡。"""
    candidate = _insert_candidate(full_domain, _actor_id(full_domain))
    job_id = _insert_running_job(full_domain, candidate)
    with full_domain._connect() as conn, conn:
        conn.execute("UPDATE rule_validation_jobs SET status='abandoned' WHERE id=?", (job_id,))
    _arm_block(full_domain, "expired_job", job_id)
    report = diagnose_gate(full_domain.path)
    assert report["incident_job"]["id"] == job_id
    assert report["incident_job"]["status"] == "abandoned"
    assert report["incident_job"]["exists"] is True


def test_dangling_last_job_id_reported_as_unverifiable(full_domain):
    _arm_block(full_domain, "expired_job", "f" * 32)  # 指向不存在的事故任务
    report = diagnose_gate(full_domain.path)
    assert report["incident_job"]["exists"] is False
    assert "无法核验" in report["incident_job"]["note"]


def test_main_file_never_mutated(full_domain):
    path = full_domain.path
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    report = diagnose_gate(path)
    assert report["read_only"] is True
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before  # 主库字节不变


def test_wal_open_writer_latest_value_visible_and_main_file_untouched(tmp_path):
    """codex R7：WAL 库保持**写连接打开**并提交未 checkpoint 的 blocked 状态
    ——诊断必须读到最新提交值（不用 immutable=1，那会忽略 WAL 读到过期
    内容）；诊断前后**主库** SHA256 一致（-wal/-shm 附属文件允许变化）。"""
    path = tmp_path / "wal.sqlite"
    accounts = AccountStore(path)
    accounts.bootstrap_admin("admin", "管理员", _PASSWORD)
    RuleValidationService(accounts)
    writer = sqlite3.connect(path)  # 写连接保持打开（不关闭 → 不触发收尾 checkpoint）
    writer.execute("PRAGMA journal_mode=WAL")
    _arm_block(accounts, "expired_job")  # 已提交、未 checkpoint 的最新状态
    before_sha = hashlib.sha256(path.read_bytes()).hexdigest()
    try:
        report = diagnose_gate(path)
        # 最新已提交值可见（写连接未关、数据尚未并回主库）
        assert report["gate"]["control"]["blocked"] is True
        assert report["gate"]["control"]["reason"] == "expired_job"
        assert report["guard_state"] == "blocked"
        assert report["overall"] == "blocked"
        # 主库 SHA256 诊断前后一致（附属文件允许变化）
        assert hashlib.sha256(path.read_bytes()).hexdigest() == before_sha
        assert any("WAL" in text for text in report["boundaries"])
    finally:
        writer.close()


def test_explicit_path_wins_over_account_db_path_env(full_domain, monkeypatch):
    """诊断只看显式路径：环境变量指向另一库不改变结果。"""
    _arm_block(full_domain, "uncertain_process")  # demo 库：锁定
    monkeypatch.setenv("ACCOUNT_DB_PATH", str(full_domain.path.parent / "other.sqlite"))
    report = diagnose_gate(full_domain.path)
    assert report["db_path"] == str(full_domain.path.resolve())
    assert report["gate"]["control"]["blocked"] is True  # 干扰库状态未串入


def test_output_contains_no_tokens(full_domain):
    token = full_domain.login("admin", _PASSWORD)  # 产生一条会话（token 仅在此）
    report = diagnose_gate(full_domain.path)
    dumped = json.dumps(report, ensure_ascii=False)
    assert token not in dumped and token.lower() not in dumped.lower()
    assert "account_sessions" not in dumped

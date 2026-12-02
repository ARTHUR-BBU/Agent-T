# -*- coding: utf-8 -*-
"""规则试验读取的基线状态判定（2A）：判定在读取的同一只读事务内，
按**表形态学**（正常 initialize 同事务齐建两表）区分可确认未初始化与
加载故障。codex 复核二三反例（只剩版本表/只剩空活动版本表/有历史版本
无活动指针）在此逐形态钉死。直调方（precheck/worker/upload）的
``except ValueError`` 拒绝契约由子类继承保留。"""
import sqlite3

import pytest

from app.services.rule_execution_trial import (
    RuleBaselineUninitialized,
    read_trial_versions,
)

VERSION_ID = "0123456789abcdef0123456789abcdef"
VERSIONS_DDL = ("CREATE TABLE rule_versions (id TEXT PRIMARY KEY, "
                "category TEXT, sha256 TEXT, content BLOB, "
                "actor_id TEXT, created_at REAL)")
ACTIVE_DDL = ("CREATE TABLE rule_active_versions ("
              "category TEXT NOT NULL, version_id TEXT NOT NULL, "
              "generation INTEGER NOT NULL, PRIMARY KEY (category))")


def _prepare(path, *, has_versions: bool, versions_rows: int = 0,
             has_active: bool, active_rows: int = 0) -> None:
    with sqlite3.connect(path) as conn:
        if has_versions:
            conn.execute(VERSIONS_DDL)
            for _ in range(versions_rows):
                conn.execute("INSERT INTO rule_versions VALUES (?,?,?,?,?,?)",
                             (VERSION_ID, "procurement", "0" * 64, b"x", "actor", 1.0))
        if has_active:
            conn.execute(ACTIVE_DDL)
            for _ in range(active_rows):
                conn.execute("INSERT INTO rule_active_versions VALUES (?,?,?)",
                             ("procurement", VERSION_ID, 1))


UNINITIALIZED = pytest.mark.parametrize("shape", [
    pytest.param(dict(has_versions=False, has_active=False), id="两表齐缺=从未初始化"),
    pytest.param(dict(has_versions=True, versions_rows=0,
                      has_active=True, active_rows=0), id="两表皆空=已实例化未初始化"),
])
FAULT = pytest.mark.parametrize("shape", [
    pytest.param(dict(has_versions=True, versions_rows=1,
                      has_active=False), id="只剩版本表（有行）"),
    pytest.param(dict(has_versions=True, versions_rows=0,
                      has_active=False), id="只剩版本表（空）"),
    pytest.param(dict(has_versions=False,
                      has_active=True, active_rows=1), id="只剩活动版本表（有行）"),
    pytest.param(dict(has_versions=False,
                      has_active=True, active_rows=0), id="只剩活动版本表（空）"),
    pytest.param(dict(has_versions=True, versions_rows=1,
                      has_active=True, active_rows=0), id="有历史版本无活动指针"),
])


@UNINITIALIZED
def test_uninitialized_shapes_raise_dedicated_subtype(tmp_path, shape):
    """两种真实首次使用形态 → 专用子类（_trial_versions 据此加标识头）。"""
    db = tmp_path / "accounts.sqlite"
    _prepare(db, **shape)
    with pytest.raises(RuleBaselineUninitialized, match="规则基线尚未初始化"):
        read_trial_versions(db)


@FAULT
def test_fault_shapes_raise_plain_valueerror_never_uninitialized(tmp_path, shape):
    """codex 三反例等故障形态 → 普通 ValueError（**不得**是专用子类——
    直调方拒绝行为不变，HTTP 层不给初始化标识）。"""
    db = tmp_path / "accounts.sqlite"
    _prepare(db, **shape)
    with pytest.raises(ValueError) as excinfo:
        read_trial_versions(db)
    assert not isinstance(excinfo.value, RuleBaselineUninitialized), \
        f"{shape}：故障形态不得被判成未初始化"


@pytest.mark.parametrize("shape", [
    pytest.param(dict(has_versions=False, has_active=False), id="两表齐缺但有审计记录"),
    pytest.param(dict(has_versions=True, versions_rows=0,
                      has_active=True, active_rows=0), id="两表皆空但有审计记录"),
])
def test_audit_record_with_lost_or_empty_tables_is_fault(tmp_path, shape):
    """codex 复核三：initialize 必写 account_audit——有初始化审计记录而
    规则表缺失/清空 = 数据丢失事故，抛普通 ValueError（故障），**绝不**
    判成未初始化（否则误导重建基线掩盖丢数据）。"""
    db = tmp_path / "accounts.sqlite"
    _prepare(db, **shape)
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE account_audit (id TEXT PRIMARY KEY, "
                     "actor_id TEXT, action TEXT, target_id TEXT, created_at REAL)")
        conn.execute("INSERT INTO account_audit VALUES "
                     "(?, 'actor', 'initialize_rule_version', 'v1', 1.0)",
                     (VERSION_ID,))
    with pytest.raises(ValueError) as excinfo:
        read_trial_versions(db)
    assert not isinstance(excinfo.value, RuleBaselineUninitialized), \
        f"{shape['id']}：审计在而规则表丢/空=事故，不得判成未初始化"
    assert "初始化审计" in str(excinfo.value)


def test_column_structure_mismatch_is_fault_not_uninitialized(tmp_path):
    """codex 复核三：手工同名列不对的规则表（COUNT(*) 会成功）——空表
    先用实际读取语句验证必要字段，列缺失按加载故障处理。"""
    db = tmp_path / "accounts.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE rule_versions (id TEXT PRIMARY KEY, "
                     "bogus_column TEXT)")  # 同名但缺必要字段
        conn.execute("CREATE TABLE rule_active_versions ("
                     "category TEXT NOT NULL, version_id TEXT NOT NULL, "
                     "generation INTEGER NOT NULL, PRIMARY KEY (category))")
    with pytest.raises(sqlite3.OperationalError):
        read_trial_versions(db)


def test_normal_baseline_reads_through(tmp_path):
    """正常基线（两表齐、有行、摘要一致）照常读出——判定不拦正常路径。"""
    import hashlib

    from app.services.rule_snapshot import capture_rule_snapshot

    db = tmp_path / "accounts.sqlite"
    _prepare(db, has_versions=True, versions_rows=1,
             has_active=True, active_rows=1)
    content = capture_rule_snapshot("procurement").config_bytes  # 真实品类配置
    digest = hashlib.sha256(content).hexdigest()
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE rule_versions SET content=?, sha256=? WHERE id=?",
                     (content, digest, VERSION_ID))
    versions = read_trial_versions(db)
    assert set(versions) == {"procurement"}
    assert versions["procurement"].sha256 == digest


def test_subclass_of_valueerror_preserves_caller_contract():
    """直调方契约：专用子类是 ValueError 的子类——precheck/worker/upload
    的 ``except ValueError`` 拒绝行为原样保留。"""
    assert issubclass(RuleBaselineUninitialized, ValueError)

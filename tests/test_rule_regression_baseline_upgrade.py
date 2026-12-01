# -*- coding: utf-8 -*-
"""M1 旧结构基线库离线升级专项（实验维护组件；合成隔离临时库）。

覆盖 boss 指令：仅操作隔离副本（源字节零改动）/ 不猜测候选归属（旧
行原样归档、新表从空开始）/ 保留全部其余内容（账户/审计/安全闸/验证
历史）/ 失败时源与目标均不被破坏（结构不符/行损坏/单表/已是新结构 →
拒绝且无目标）/ 升级后实验拒绝直至逐候选重建（重建路径端到端）/ 升
级库可走通用迁移。

边界如实：isolation_confirmed 为操作者断言；存量存在与否未经盘点；
升级无审计行（归档表+报告即证据，挂账）；不产发布证据。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path

import pytest

from app.services import rule_regression_baseline
from app.services import rule_regression_baseline_upgrade as upgrade
from app.services import rule_regression_experiment
from app.services.account_review_migration import create_migrated_copy
from app.services.account_store import AccountStore
from app.services.rule_candidate_validation import full_regression_scope_digest
from app.services.rule_snapshot import capture_rule_snapshot
from app.services.rule_validation_service import RuleValidationService
from app.services.rule_versions import RuleVersionStore
from app.services.store import ReviewStore
from tests.test_rule_regression_experiment import _FAKE_NODEIDS, _fake_result

_PASSWORD = "testing-password-123"


def _legacy_freeze(conn: sqlite3.Connection, *, scope: str, manifest: str,
                   nodeids: list[str]) -> None:
    """初版形态写入（6 列直插；摘要同源函数计算）。"""
    payload = json.dumps(sorted(set(nodeids)), ensure_ascii=True,
                         separators=(",", ":"))
    conn.execute(
        "INSERT INTO rule_regression_scope_baseline VALUES (?,?,?,?,?,?)",
        (scope, manifest, payload,
         rule_regression_baseline.nodeids_digest(nodeids), time.time(),
         "legacy-maintenance"))


def _build_source(account: Path, *, legacy: bool = True,
                  corrupt: bool = False) -> None:
    """合成源副本（调用方给定文件路径）：真实账户/金标基础设施/规则
    版本 +（可选）初版两表与历史行（触发器由同一常量生成——与组件校
    验逐字一致）。"""
    accounts = AccountStore(account)
    accounts.bootstrap_admin("admin", "管理员", _PASSWORD)
    token = accounts.login("admin", _PASSWORD)
    RuleValidationService(accounts)
    original = capture_rule_snapshot("procurement").config_bytes
    RuleVersionStore(accounts).initialize(token, "procurement", original)
    if not legacy:
        return
    scope = "a" * 64
    manifest = "b" * 64
    with closing(sqlite3.connect(account)) as conn, conn:
        conn.execute(upgrade._LEGACY_BASELINE_DDL)
        conn.execute(upgrade._LEGACY_COLLECTED_DDL)
        for name, table in upgrade._LEGACY_TRIGGER_TABLES.items():
            conn.execute(upgrade._legacy_trigger_ddl(name, table))
        _legacy_freeze(conn, scope=scope, manifest=manifest,
                       nodeids=["tests/test_a.py::test_one",
                                "tests/test_a.py::test_two"])
        collected = ["tests/test_a.py::test_one"]
        payload = json.dumps(collected, ensure_ascii=True,
                             separators=(",", ":"))
        if corrupt:
            payload = json.dumps(["tests/test_a.py::test_two"],
                                 ensure_ascii=True, separators=(",", ":"))
        conn.execute(
            "INSERT INTO rule_regression_collected_nodeids "
            "VALUES (?,?,?,?,?,?)",
            ("d" * 32, scope, manifest, payload,
             rule_regression_baseline.nodeids_digest(collected), time.time()))


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_upgrade_archives_rows_and_preserves_all_content(tmp_path):
    """升级归档主路径：源（真实账户/金标基础设施/规则版本 + 初版两表
    历史行）→ 输出新结构表为空、归档行逐字保留且触发器生效、其余内容
    （闸控制行/规则版本/审计行）原样、源字节不变、ensure_tables 在输
    出上通过。"""
    account = tmp_path / "source.sqlite"
    _build_source(account)
    before = _sha(account)
    with closing(sqlite3.connect(account)) as conn:
        control_row = conn.execute(
            "SELECT blocked FROM rule_validation_control WHERE id=1"
        ).fetchone()
        version_row = conn.execute(
            "SELECT sha256 FROM rule_versions").fetchone()
        audit_count = conn.execute(
            "SELECT COUNT(*) FROM account_audit").fetchone()[0]
    target = tmp_path / "out"
    report = upgrade.create_baseline_keyed_copy(account, target,
                                                isolation_confirmed=True)
    assert report["created"] is True and report["mode"] == "archived"
    assert report["archived_baseline_rows"] == 1
    assert report["archived_collected_rows"] == 1
    assert report["rebuild_required"] is True
    assert _sha(account) == before, "源副本字节零改动"
    with closing(sqlite3.connect(target / "agent-t.sqlite")) as conn:
        # 新结构表从空开始（不猜测、不自动授予候选归属）
        assert conn.execute(
            "SELECT COUNT(*) FROM rule_regression_scope_baseline"
        ).fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM rule_regression_collected_nodeids"
        ).fetchone()[0] == 0
        # 归档行逐字保留（列结构与初版相同，仅表名不同）
        archived = conn.execute(
            f"SELECT scope_sha256, input_manifest_sha256, nodeids_json, "
            f"frozen_by FROM {upgrade._ARCHIVE_BASELINE_TABLE}").fetchall()
        assert len(archived) == 1
        assert archived[0][0] == "a" * 64 and archived[0][1] == "b" * 64
        assert json.loads(archived[0][2]) == ["tests/test_a.py::test_one",
                                              "tests/test_a.py::test_two"]
        assert archived[0][3] == "legacy-maintenance"
        assert conn.execute(
            f"SELECT COUNT(*) FROM {upgrade._ARCHIVE_COLLECTED_TABLE}"
        ).fetchone()[0] == 1
        # 归档表存储 SQL 无引号包裹表名（独立审核：ALTER RENAME 会存带
        # 引号表名致通用迁移结构比对拒绝——本组件显式建表，必须无引号）
        for table in upgrade._ARCHIVE_TABLES:
            stored = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND "
                "name=?", (table,)).fetchone()[0]
            assert '"' not in stored, f"{table} 存储 SQL 不得含引号表名"
        # 归档防篡改触发器生效
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(f"UPDATE {upgrade._ARCHIVE_BASELINE_TABLE} "
                         "SET frozen_by='tamper'")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(f"DELETE FROM {upgrade._ARCHIVE_COLLECTED_TABLE}")
        # 覆盖拒绝（独立审核①：默认 recursive_triggers=0 下 INSERT OR
        # REPLACE 绕过 DELETE 触发器——BEFORE INSERT 同键存在性必须拒绝；
        # 基线归档=复合主键、收集归档=result_id）
        assert conn.execute("PRAGMA recursive_triggers").fetchone()[0] == 0
        with pytest.raises(sqlite3.IntegrityError, match="覆盖已存在行"):
            conn.execute(
                f"INSERT OR REPLACE INTO {upgrade._ARCHIVE_BASELINE_TABLE} "
                "SELECT * FROM " + upgrade._ARCHIVE_BASELINE_TABLE)
        with pytest.raises(sqlite3.IntegrityError, match="覆盖已存在行"):
            conn.execute(
                f"INSERT OR REPLACE INTO {upgrade._ARCHIVE_COLLECTED_TABLE} "
                "SELECT * FROM " + upgrade._ARCHIVE_COLLECTED_TABLE)
        assert conn.execute(
            "SELECT blocked FROM rule_validation_control WHERE id=1"
        ).fetchone()[0] == control_row[0], "安全闸控制行原样"
        assert conn.execute(
            "SELECT sha256 FROM rule_versions").fetchone()[0] == version_row[0]
        assert conn.execute(
            "SELECT COUNT(*) FROM account_audit").fetchone()[0] == audit_count
        # 当前结构严格核验在输出上通过
        rule_regression_baseline.ensure_tables(conn)


def test_upgrade_fresh_path_without_legacy_tables(tmp_path):
    """源无初版基线表 → 仅创建当前结构空表（mode=fresh，无归档表），
    其余内容原样、源字节不变。"""
    account = tmp_path / "source.sqlite"
    _build_source(account, legacy=False)
    before = _sha(account)
    target = tmp_path / "out"
    report = upgrade.create_baseline_keyed_copy(account, target,
                                                isolation_confirmed=True)
    assert report["mode"] == "fresh"
    assert _sha(account) == before
    with closing(sqlite3.connect(target / "agent-t.sqlite")) as conn:
        assert conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (upgrade._ARCHIVE_BASELINE_TABLE,)).fetchone() is None, (
            "fresh 路径不产生归档表")
        rule_regression_baseline.ensure_tables(conn)


def test_upgrade_rejections_leave_source_and_target_untouched(tmp_path):
    """失败安全性：①初版两表恰缺其一；②归档行摘要损坏；③源已是当前
    结构；④isolation_confirmed 非 True——均拒绝且源字节不变、无目标。"""
    # ① 恰缺其一（真实账户设施 + 只建初版基线表——基础设施核验在前）
    single = tmp_path / "single.sqlite"
    _build_source(single, legacy=False)
    with closing(sqlite3.connect(single)) as conn, conn:
        conn.execute(upgrade._LEGACY_BASELINE_DDL)
    before = _sha(single)
    target = tmp_path / "out1"
    with pytest.raises(RuntimeError, match="恰缺其一"):
        upgrade.create_baseline_keyed_copy(single, target,
                                           isolation_confirmed=True)
    assert _sha(single) == before and not target.exists()
    # ② 行摘要损坏
    corrupt = tmp_path / "corrupt.sqlite"
    _build_source(corrupt, legacy=True, corrupt=True)
    before = _sha(corrupt)
    target = tmp_path / "out2"
    with pytest.raises(RuntimeError, match="行摘要不符"):
        upgrade.create_baseline_keyed_copy(corrupt, target,
                                           isolation_confirmed=True)
    assert _sha(corrupt) == before and not target.exists()
    # ③ 源已是当前结构（真实账户库 + 新结构表——基础设施核验在前）
    modern = tmp_path / "modern.sqlite"
    _build_source(modern, legacy=False)
    with closing(sqlite3.connect(modern)) as conn, conn:
        rule_regression_baseline.ensure_tables(conn)
    before = _sha(modern)
    target = tmp_path / "out3"
    with pytest.raises(RuntimeError, match="无需升级"):
        upgrade.create_baseline_keyed_copy(modern, target,
                                           isolation_confirmed=True)
    assert _sha(modern) == before and not target.exists()
    # ④ 操作者断言缺失
    source = tmp_path / "plain.sqlite"
    _build_source(source)
    target = tmp_path / "out4"
    with pytest.raises(ValueError, match="隔离副本"):
        upgrade.create_baseline_keyed_copy(source, target,
                                           isolation_confirmed=False)
    assert not target.exists()


def test_upgrade_rejects_archive_only_and_empty_file(tmp_path):
    """独立审核③④：①归档表存在而当前表缺失（结构不完整/已升级形态）
    → 拒绝（不得误判 fresh）；②完全空 SQLite 文件（无账户/验证设施）
    → 拒绝（不得报升级成功——初始化请用运行时，非本组件）。均源字节
    不变、无目标。"""
    from app.services.account_store import AccountStore
    from app.services.rule_validation_service import RuleValidationService
    from app.services.rule_snapshot import capture_rule_snapshot
    from app.services.rule_versions import RuleVersionStore

    # ① 归档表存在 + 真实账户设施、当前表缺失
    archive_only = tmp_path / "archive-only.sqlite"
    accounts = AccountStore(archive_only)
    accounts.bootstrap_admin("admin", "管理员", _PASSWORD)
    token = accounts.login("admin", _PASSWORD)
    RuleValidationService(accounts)
    original = capture_rule_snapshot("procurement").config_bytes
    RuleVersionStore(accounts).initialize(token, "procurement", original)
    with closing(sqlite3.connect(archive_only)) as conn, conn:
        for statement in upgrade._ARCHIVE_DDL:
            conn.execute(statement)
    before = _sha(archive_only)
    target = tmp_path / "out1"
    with pytest.raises(RuntimeError, match="归档表"):
        upgrade.create_baseline_keyed_copy(archive_only, target,
                                           isolation_confirmed=True)
    assert _sha(archive_only) == before and not target.exists()
    # ② 完全空 SQLite 文件（无任何表）→ 同源核验拒绝
    empty = tmp_path / "empty.sqlite"
    sqlite3.connect(empty).close()
    before = _sha(empty)
    target = tmp_path / "out2"
    with pytest.raises(RuntimeError, match="缺少账户必备基础表"):
        upgrade.create_baseline_keyed_copy(empty, target,
                                           isolation_confirmed=True)
    assert _sha(empty) == before and not target.exists()


def test_upgrade_rejects_fake_account_db_and_partial_validation_tables(
        tmp_path):
    """独立审核（同源严格核验）：①伪库（CREATE TABLE account_users(x)
    + control(id) + 控制行 + 初版基线表/触发器齐备）→ 同源逐字比对拒绝
    （假列/缺安全闸触发器 fail-closed），源字节不变、无目标；②真实账
    户库缺验证结果表（控制/任务/结果三表不完整）→ 拒绝。均不猜测、不
    升级。"""
    # ① 审核方伪库原样复现
    fake = tmp_path / "fake.sqlite"
    with closing(sqlite3.connect(fake)) as conn, conn:
        conn.execute(upgrade._LEGACY_BASELINE_DDL)
        conn.execute(upgrade._LEGACY_COLLECTED_DDL)
        for name, table in upgrade._LEGACY_TRIGGER_TABLES.items():
            conn.execute(upgrade._legacy_trigger_ddl(name, table))
        conn.execute("CREATE TABLE account_users (x TEXT)")
        conn.execute("CREATE TABLE account_sessions (x TEXT)")
        conn.execute("CREATE TABLE account_login_attempts (x TEXT)")
        conn.execute("CREATE TABLE account_login_budget (x TEXT)")
        conn.execute("CREATE TABLE account_audit (x TEXT)")
        conn.execute("CREATE TABLE rule_validation_control (id INTEGER)")
        conn.execute("CREATE TABLE rule_validation_jobs (x TEXT)")
        conn.execute("CREATE TABLE rule_validation_results (x TEXT)")
        conn.execute("INSERT INTO rule_validation_control VALUES (1)")
    before = _sha(fake)
    target = tmp_path / "out1"
    with pytest.raises(RuntimeError, match="结构不受支持"):
        upgrade.create_baseline_keyed_copy(fake, target,
                                           isolation_confirmed=True)
    assert _sha(fake) == before and not target.exists()
    # ② 真实账户库缺验证结果表
    partial = tmp_path / "partial.sqlite"
    _build_source(partial, legacy=False)
    with closing(sqlite3.connect(partial)) as conn, conn:
        conn.execute("DROP TABLE rule_validation_results")
    before = _sha(partial)
    target = tmp_path / "out2"
    with pytest.raises(RuntimeError, match="缺少账户必备基础表"):
        upgrade.create_baseline_keyed_copy(partial, target,
                                           isolation_confirmed=True)
    assert _sha(partial) == before and not target.exists()


def test_upgrade_preserves_blocked_gate_and_old_jobs(tmp_path, monkeypatch):
    """落闸状态端到端（独立复核要求）：真实账户库**持久落闸 blocked=1**
    （原因/时间/任务标识）+ 未处置 abandoned 旧任务 + 初版基线表 → 离
    线升级后**源与副本均保持锁定**（四元组含 updated_at）、防复位触发
    器在副本上有效、旧任务原样且外键完整。运行时断言说明（独立复核更
    正口径）：本用例的「未处置」拒绝来自 abandoned 任务先行阻断——
    **只覆盖任务侧持续阻断，不单独证明 blocked=1 控制闸**；控制闸自身
    的运行时拒绝见
    `test_upgrade_preserves_blocked_control_gate_alone`。"""
    from app.services.rule_regression_experiment import (
        RegressionExperimentService,
    )
    from app.services.rule_regression_jobs import RegressionJobRepository

    account = tmp_path / "source.sqlite"
    accounts = AccountStore(account)
    accounts.bootstrap_admin("admin", "管理员", _PASSWORD)
    token = accounts.login("admin", _PASSWORD)
    RuleValidationService(accounts)
    original = capture_rule_snapshot("procurement").config_bytes
    RuleVersionStore(accounts).initialize(token, "procurement", original)
    content = original + b"\n# gate-variant\n"
    digest = hashlib.sha256(content).hexdigest()
    candidate_id = uuid.uuid4().hex
    with closing(sqlite3.connect(account)) as conn, conn:
        conn.row_factory = sqlite3.Row  # 任务仓库契约（按名取列）
        conn.execute("BEGIN IMMEDIATE")
        actor_id = conn.execute("SELECT id FROM account_users "
                                "WHERE username='admin'").fetchone()[0]
        conn.execute(
            "INSERT INTO rule_candidates (id,category,content,sha256,"
            "base_sha256,baseline,base_generation,submitted_by,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (candidate_id, "procurement", content, digest,
             hashlib.sha256(original).hexdigest(), original, 1,
             actor_id, time.time()))
        # 初版基线两表 + 历史行（触发器同源常量）
        conn.execute(upgrade._LEGACY_BASELINE_DDL)
        conn.execute(upgrade._LEGACY_COLLECTED_DDL)
        for name, table in upgrade._LEGACY_TRIGGER_TABLES.items():
            conn.execute(upgrade._legacy_trigger_ddl(name, table))
        _legacy_freeze(conn, scope="a" * 64, manifest="b" * 64,
                       nodeids=list(_FAKE_NODEIDS))
        # 持久任务仓库 + 一条未处置 abandoned 旧任务
        RegressionJobRepository.ensure_repository(conn)
        started = RegressionJobRepository.start_job(
            conn, candidate_id=candidate_id, candidate_sha256=digest,
            base_generation=1, recovery_generation=0,
            input_manifest_sha256="b" * 64, excluded=[], evidence={},
            actor_id="actor-gate", now=time.time(), lease_seconds=600)
        assert started["started"] is True, started
        job_id = started["job_id"]
        done = RegressionJobRepository.abandon_job(
            conn, job_id=job_id, actor_id="actor-gate", now=time.time() + 1)
        assert done["outcome"] == "abandoned"
        # 持久落闸（blocked=1 + 原因/时间/任务标识；写法同金标过期路径
        # 的受保护 UPDATE——防复位触发器只拦 1→0 复位）
        gate_updated_at = time.time()
        conn.execute(
            "UPDATE rule_validation_control SET blocked=1, reason=?, "
            "updated_at=?, last_job_id=? WHERE id=1",
            ("expired_job", gate_updated_at, job_id))
    before = _sha(account)
    target = tmp_path / "out"
    report = upgrade.create_baseline_keyed_copy(account, target,
                                                isolation_confirmed=True)
    assert report["created"] is True and report["mode"] == "archived"
    assert _sha(account) == before, "源副本字节零改动"
    gate_query = ("SELECT blocked, reason, updated_at, last_job_id FROM "
                  "rule_validation_control WHERE id=1")
    expected_gate = (1, "expired_job", gate_updated_at, job_id)
    with closing(sqlite3.connect(account)) as conn:
        assert conn.execute(gate_query).fetchone() == expected_gate, (
            "源保持锁定状态")
    out_db = target / "agent-t.sqlite"
    with closing(sqlite3.connect(out_db)) as conn:
        # 副本保持锁定 + 原因/任务标识原样
        assert conn.execute(gate_query).fetchone() == expected_gate
        # 防复位触发器在副本上有效：1→0 复位与删除均拒绝
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE rule_validation_control SET blocked=0 "
                         "WHERE id=1")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM rule_validation_control WHERE id=1")
        # 旧任务原样（未处置 abandoned）+ 外键完整 + 两域结构核验通过
        job = conn.execute(
            "SELECT status, disposition FROM rule_regression_jobs "
            "WHERE id=?", (job_id,)).fetchone()
        assert job == ("abandoned", None), "旧任务原样（未处置）"
        assert conn.execute("PRAGMA foreign_key_check").fetchone() is None
        rule_regression_baseline.ensure_tables(conn)
        conn.row_factory = sqlite3.Row  # 任务仓库契约（按名取列）
        RegressionJobRepository.ensure_repository(conn)
    # 运行时在副本上被闸拒绝（未处置 abandoned 持续阻断）
    out_accounts = AccountStore(out_db)
    out_token = out_accounts.login("admin", _PASSWORD)
    service = RegressionExperimentService(out_accounts)
    monkeypatch.setattr(rule_regression_experiment, "current_full_manifest",
                        lambda: "f" * 64)
    with pytest.raises(RuntimeError, match="未处置"):
        service.run_experiment(out_token, candidate_id, timeout_seconds=60)
    # 源上同样被闸拒绝（锁定状态未因升级改变）
    src_service = RegressionExperimentService(accounts)
    with pytest.raises(RuntimeError, match="未处置"):
        src_service.run_experiment(token, candidate_id, timeout_seconds=60)


def test_upgrade_preserves_blocked_control_gate_alone(tmp_path, monkeypatch):
    """**blocked=1 自身的运行时门禁**（独立复核更正：上一用例的「未处
    置」拒绝来自 abandoned 任务先行阻断，不能单独证明控制闸）——无任
    何任务行的合成旧库：仅持久落闸（blocked=1/reason/updated_at/
    last_job_id=NULL）+ 初版基线表 → 真实升级后：①控制行**四元组（含
    updated_at）**源与副本相等（迁移前后对照）；②控制闸原语
    gold_block_state_and_cleanup 在**副本与源连接**均返回
    control_blocked（源侧只读证明锁定升级前已存在——源为初版结构，重
    建冻结属升级行为，**源不跑真实实验入口**）；③**仅升级副本**跑真实
    实验入口（先逐候选重建冻结使清单门放行），被**控制闸**拒绝（「金
    标安全闸已落」文案——任务侧「未处置」文案不出现）。"""
    from app.services.rule_job_mutex import gold_block_state_and_cleanup
    from app.services.rule_regression_experiment import (
        RegressionExperimentService,
    )
    from app.services.rule_regression_jobs import RegressionJobRepository

    account = tmp_path / "source.sqlite"
    accounts = AccountStore(account)
    accounts.bootstrap_admin("admin", "管理员", _PASSWORD)
    token = accounts.login("admin", _PASSWORD)
    RuleValidationService(accounts)
    original = capture_rule_snapshot("procurement").config_bytes
    RuleVersionStore(accounts).initialize(token, "procurement", original)
    content = original + b"\n# gate-alone-variant\n"
    digest = hashlib.sha256(content).hexdigest()
    candidate_id = uuid.uuid4().hex
    with closing(sqlite3.connect(account)) as conn, conn:
        conn.row_factory = sqlite3.Row  # 任务仓库契约（按名取列）
        conn.execute("BEGIN IMMEDIATE")
        actor_id = conn.execute("SELECT id FROM account_users "
                                "WHERE username='admin'").fetchone()[0]
        conn.execute(
            "INSERT INTO rule_candidates (id,category,content,sha256,"
            "base_sha256,baseline,base_generation,submitted_by,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (candidate_id, "procurement", content, digest,
             hashlib.sha256(original).hexdigest(), original, 1,
             actor_id, time.time()))
        conn.execute(upgrade._LEGACY_BASELINE_DDL)
        conn.execute(upgrade._LEGACY_COLLECTED_DDL)
        for name, table in upgrade._LEGACY_TRIGGER_TABLES.items():
            conn.execute(upgrade._legacy_trigger_ddl(name, table))
        _legacy_freeze(conn, scope="a" * 64, manifest="b" * 64,
                       nodeids=list(_FAKE_NODEIDS))
        # 持久任务仓库表（闸原语 fail-closed 要求表存在）——但**零任务
        # 行**：控制闸是本库唯一的阻断源
        RegressionJobRepository.ensure_repository(conn)
        # 仅持久落闸：
        gate_updated_at = time.time()
        conn.execute(
            "UPDATE rule_validation_control SET blocked=1, reason=?, "
            "updated_at=?, last_job_id=NULL WHERE id=1",
            ("expired_job", gate_updated_at))
    before = _sha(account)
    target = tmp_path / "out"
    report = upgrade.create_baseline_keyed_copy(account, target,
                                                isolation_confirmed=True)
    assert report["created"] is True and report["mode"] == "archived"
    assert _sha(account) == before
    gate_query = ("SELECT blocked, reason, updated_at, last_job_id FROM "
                  "rule_validation_control WHERE id=1")
    expected_gate = (1, "expired_job", gate_updated_at, None)
    with closing(sqlite3.connect(account)) as conn:
        assert conn.execute(gate_query).fetchone() == expected_gate
    out_db = target / "agent-t.sqlite"
    with closing(sqlite3.connect(out_db)) as conn:
        # ① 四元组（含 updated_at）迁移前后对照相等
        assert conn.execute(gate_query).fetchone() == expected_gate
        # 零任务行（回归任务表存在但零行；验证任务表零行）——控制闸是
        # 唯一阻断源
        assert conn.execute(
            "SELECT COUNT(*) FROM rule_regression_jobs").fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM rule_validation_jobs").fetchone()[0] == 0
        # ② 控制闸原语：blocked=1 自身返回 control_blocked（实验经仓
        # 库 start 路径消费该闸）
        assert gold_block_state_and_cleanup(conn, time.time()) == {
            "kind": "control_blocked"}
    # ③ 真实实验入口（**仅升级副本**；源为初版结构，重建冻结属升级
    # 行为，不在源上跑）：控制闸在仓库 start 路径检查、位于清单基线门
    # 之后——副本先逐候选重建冻结（维护函数），使清单门放行、只剩控
    # 制闸作为阻断源 → run_experiment 被**控制闸**拒绝（金标安全闸文
    # 案，非任务侧文案）。源侧的「锁定升级前已存在」由闸原语在源连接
    # 上只读证明（见上方原语断言）。
    from app.services import rule_candidate_validation

    with closing(sqlite3.connect(account)) as conn:
        assert gold_block_state_and_cleanup(conn, time.time()) == {
            "kind": "control_blocked"}, "锁定状态升级前已在源上存在（只读证明）"

    monkeypatch.setattr(rule_candidate_validation, "_FULL_REGRESSION_TARGETS",
                        ("tests",))
    monkeypatch.setattr(rule_candidate_validation, "_FULL_REGRESSION_EXCLUDED",
                        ())
    rebuild_scope = full_regression_scope_digest(("tests",), ())
    with closing(sqlite3.connect(out_db)) as conn, conn:
        rule_regression_baseline.freeze_expected_nodeids(
            conn, scope_sha256=rebuild_scope,
            input_manifest_sha256="f" * 64, candidate_sha256=digest,
            nodeids=list(_FAKE_NODEIDS), frozen_by="rebuild-maintenance")
    out_accounts = AccountStore(out_db)
    out_token = out_accounts.login("admin", _PASSWORD)
    service = RegressionExperimentService(out_accounts)
    monkeypatch.setattr(rule_regression_experiment, "current_full_manifest",
                        lambda: "f" * 64)
    with pytest.raises(RuntimeError, match="安全闸已落"):
        service.run_experiment(out_token, candidate_id, timeout_seconds=60)


def test_upgrade_rejects_missing_account_base_tables(tmp_path):
    """独立审核（必备基础表集合）：真实账户库 DROP account_sessions 后
    调用升级 → 拒绝（缺 session 表即非可升级账户库；审计/限流等同集
    强制），源字节不变、无目标——可选业务表仍保持可选（存在则逐字匹
    配，缺失不拒绝，见其余真实库用例）。"""
    account = tmp_path / "source.sqlite"
    _build_source(account, legacy=False)
    with closing(sqlite3.connect(account)) as conn, conn:
        conn.execute("DROP TABLE account_sessions")
    before = _sha(account)
    target = tmp_path / "out"
    with pytest.raises(RuntimeError, match="缺少账户必备基础表"):
        upgrade.create_baseline_keyed_copy(account, target,
                                           isolation_confirmed=True)
    assert _sha(account) == before and not target.exists()
    # 完整真实库（同一构建，不 DROP）升级通过——必备集合不误伤真实库
    intact = tmp_path / "intact.sqlite"
    _build_source(intact, legacy=False)
    report = upgrade.create_baseline_keyed_copy(intact, tmp_path / "out-ok",
                                                isolation_confirmed=True)
    assert report["created"] is True


def test_upgraded_db_refuses_experiment_until_per_candidate_rebuild(
        tmp_path, monkeypatch):
    """端到端：含候选与历史行的初版库 → 升级 → 实验拒绝（新表空，无
    冻结基线——不自动授予归属）→ **逐候选重建冻结后同一候选实验正常
    完成**（重建路径可用；完整集合落档候选自描述）。"""
    from app.services.rule_regression_experiment import (
        RegressionExperimentService,
    )
    from app.services import rule_candidate_validation

    # 范围常量收窄（沿 experiment_env 夹具口径）：服务端 scope 与重建
    # 冻结的 scope 三元组一致
    monkeypatch.setattr(rule_candidate_validation, "_FULL_REGRESSION_TARGETS",
                        ("tests",))
    monkeypatch.setattr(rule_candidate_validation, "_FULL_REGRESSION_EXCLUDED",
                        ())

    # —— 源库：实验环境 + 初版基线表（含历史行）——
    account = tmp_path / "source.sqlite"
    accounts = AccountStore(account)
    accounts.bootstrap_admin("admin", "管理员", _PASSWORD)
    token = accounts.login("admin", _PASSWORD)
    RuleValidationService(accounts)
    original = capture_rule_snapshot("procurement").config_bytes
    RuleVersionStore(accounts).initialize(token, "procurement", original)
    content = original + b"\n# upgrade-variant\n"
    digest = hashlib.sha256(content).hexdigest()
    candidate_id = uuid.uuid4().hex
    with closing(sqlite3.connect(account)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        actor_id = conn.execute("SELECT id FROM account_users "
                                "WHERE username='admin'").fetchone()[0]
        conn.execute(
            "INSERT INTO rule_candidates (id,category,content,sha256,"
            "base_sha256,baseline,base_generation,submitted_by,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (candidate_id, "procurement", content, digest,
             hashlib.sha256(original).hexdigest(), original, 1,
             actor_id, time.time()))
        conn.execute(upgrade._LEGACY_BASELINE_DDL)
        conn.execute(upgrade._LEGACY_COLLECTED_DDL)
        for name, table in upgrade._LEGACY_TRIGGER_TABLES.items():
            conn.execute(upgrade._legacy_trigger_ddl(name, table))
        _legacy_freeze(conn, scope="a" * 64, manifest="b" * 64,
                       nodeids=list(_FAKE_NODEIDS))
    target = tmp_path / "out"
    report = upgrade.create_baseline_keyed_copy(account, target,
                                                isolation_confirmed=True)
    assert report["mode"] == "archived"

    # —— 升级后的库：实验拒绝（无候选冻结基线）——
    out_db = target / "agent-t.sqlite"
    out_accounts = AccountStore(out_db)
    out_token = out_accounts.login("admin", _PASSWORD)
    service = RegressionExperimentService(out_accounts)
    monkeypatch.setattr(rule_regression_experiment, "current_full_manifest",
                        lambda: "f" * 64)
    with pytest.raises(RuntimeError, match="范围基线未冻结"):
        service.run_experiment(out_token, candidate_id, timeout_seconds=60)
    with closing(sqlite3.connect(out_db)) as conn:
        # 开始门在任务创建前拒绝；任务表可能尚未建（拒绝事务回滚）
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='rule_regression_jobs'").fetchone()
        assert exists is None or conn.execute(
            "SELECT COUNT(*) FROM rule_regression_jobs").fetchone()[0] == 0

    # —— 逐候选重建（维护函数，实验对照口径）→ 同一候选实验完成 ——
    scope = full_regression_scope_digest(("tests",), ())
    with closing(sqlite3.connect(out_db)) as conn, conn:
        rule_regression_baseline.freeze_expected_nodeids(
            conn, scope_sha256=scope, input_manifest_sha256="f" * 64,
            candidate_sha256=digest, nodeids=list(_FAKE_NODEIDS),
            frozen_by="rebuild-maintenance")
    monkeypatch.setattr(rule_regression_experiment, "run_full_regression",
                        lambda snapshot, *, timeout_seconds:
                        _fake_result(digest, passed=True))
    outcome = service.run_experiment(out_token, candidate_id,
                                     timeout_seconds=60)
    assert outcome["outcome"] == "completed"
    with closing(sqlite3.connect(out_db)) as conn:
        row = conn.execute(
            "SELECT candidate_sha256, nodeids_json FROM "
            "rule_regression_collected_nodeids").fetchone()
    assert row[0] == digest
    assert json.loads(row[1]) == sorted(_FAKE_NODEIDS)


def test_upgraded_copy_passes_general_migration(tmp_path):
    """协同闭环：升级输出 → 通用迁移成功（归档对象在参考库中可识别，
    归档行随副本保留）。"""
    account = tmp_path / "source.sqlite"
    _build_source(account)
    review = tmp_path / "review.sqlite"
    reviews = ReviewStore(str(review))
    reviews.create(filename="synthetic.txt", status="done",
                   text="synthetic content")
    upgraded = tmp_path / "upgraded"
    upgrade.create_baseline_keyed_copy(account, upgraded,
                                       isolation_confirmed=True)
    target = tmp_path / "final"
    result = create_migrated_copy(upgraded / "agent-t.sqlite", review,
                                  target, maintenance_confirmed=True)
    assert result["created"] is True
    with closing(sqlite3.connect(target / "agent-t.sqlite")) as conn:
        assert conn.execute(
            f"SELECT COUNT(*) FROM {upgrade._ARCHIVE_BASELINE_TABLE}"
        ).fetchone()[0] == 1, "归档行随通用迁移保留"
        assert conn.execute(
            "SELECT COUNT(*) FROM rule_regression_scope_baseline"
        ).fetchone()[0] == 0
        # 迁移后副本的归档覆盖拒绝同样生效（独立审核①要求覆盖迁移副本）
        assert conn.execute(
            "PRAGMA recursive_triggers").fetchone()[0] == 0
        with pytest.raises(sqlite3.IntegrityError, match="覆盖已存在行"):
            conn.execute(
                f"INSERT OR REPLACE INTO {upgrade._ARCHIVE_BASELINE_TABLE} "
                "SELECT * FROM " + upgrade._ARCHIVE_BASELINE_TABLE)

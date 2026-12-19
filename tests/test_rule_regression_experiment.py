"""M1 第三块：最小真实回归实验接线（服务级真实路径测试，临时合成库）。

覆盖 boss 清单：启动（管理员认证+绑定证据+非管理员拒绝）/成功（真实
执行器链路：迷你合成仓+真实 app/config 拷贝+单 mini 测试）/非零（安
全完成如实记录失败证据，允许重试——与清场类失败严格区分）/过期（确
定性假时钟→租约过期→abandoned 持久阻断）/崩溃（uncertain 事件→保
持 running→租约过期→abandoned→持续阻断）/撤权（运行中撤销会话→结
束重验拒绝→保持 running）/漂移（基线代次中途变化→结束复验拒绝→保
持 running）/不确定（incomplete_preserved→abandoned 持久阻断→重试
持续被拒）。

边界如实：本服务的成功/失败证据**只写实验任务仓库
result_evidence_json**——不入正式完整回归成绩表（独立审核裁定回退：
避免遮挡正式成绩、避免改变发布证据语义；发布查询保持最新任意行原
语义，晚写入异常行会使发布拒绝而非被忽略）；真实发布入口拒绝实验
成绩（负例覆盖）；不产发布凭据、不接发布；测试中完整回归证据均为
合成装配或迷你合成仓真实链路，不构成生产发布能力。"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path

import pytest

from app.services.account_store import AccountStore, AuthorizationError
from app.services import rule_candidate_validation
from app.services import rule_regression_baseline
from app.services import rule_regression_experiment
from app.services.rule_candidate_validation import (
    FullRegressionResult,
    full_regression_scope_digest,
)
from app.services.rule_regression_jobs import RegressionJobRepository
from app.services.rule_snapshot import capture_rule_snapshot
from app.services.rule_validation_service import RuleValidationService
from app.services.rule_versions import RuleVersionStore
from tests.helpers import create_active_account

_PASSWORD = "testing-password-123"
_USER_PASSWORD = "alice-password-123"
_ROOT = Path(__file__).resolve().parents[1]
# 合成执行器的稳定收集集合（与夹具冻结的 nodeid 基线一致——清单比对
# 组件的开始门与结束比对均依赖该冻结行）
_FAKE_NODEIDS = ("tests::fake-case",)


@pytest.fixture
def experiment_env(tmp_path, monkeypatch):
    """合成账户库 + 金标基础设施（闸/恢复账本，互斥与代次依赖）+ 真
    实 procurement 品类版本 + 直插候选（基线+注释变体；append-only 表
    ，FK 用真实 admin user id）+ 实验服务。仓库表预先幂等初始化；完整
    输入指纹以常量桩替换（真实链路夹具再覆写为迷你仓真实指纹）。"""
    from app.services.rule_regression_experiment import RegressionExperimentService

    # 完整输入指纹常量桩（写锁外计算真实实现耗秒级；桩用例确定性秒级）
    monkeypatch.setattr(rule_regression_experiment, "current_full_manifest",
                        lambda: "f" * 64)
    # 回归范围常量桩：开始绑定的 scope 与合成执行器上报的范围一致
    # （_fake_result 固定 targets=("tests",)/excluded=()）——绑定核验
    # 用例各自覆写执行器上报值制造漂移
    monkeypatch.setattr(rule_candidate_validation, "_FULL_REGRESSION_TARGETS",
                        ("tests",))
    monkeypatch.setattr(rule_candidate_validation, "_FULL_REGRESSION_EXCLUDED", ())
    accounts = AccountStore(tmp_path / "accounts.sqlite")
    accounts.bootstrap_admin("admin", "管理员", _PASSWORD)
    admin_token = accounts.login("admin", _PASSWORD)
    create_active_account(accounts, admin_token, "alice", "用户",
                          _USER_PASSWORD, "user")
    user_token = accounts.login("alice", _USER_PASSWORD)
    RuleValidationService(accounts)  # 金标三表+闸控制行+恢复账本
    snapshot = capture_rule_snapshot("procurement")
    baseline = snapshot.config_bytes
    # 真实初始化（首轮实测修正：fixture 缺基线版本致 _baseline 全挂）：
    # initialize 校验内容与当前文件一致，管理员权限正确
    RuleVersionStore(accounts).initialize(admin_token, "procurement", baseline)
    content = baseline + b"\n# experiment-variant\n"
    candidate_id = uuid.uuid4().hex
    service = RegressionExperimentService(accounts)
    with closing(accounts._connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        actor_id = conn.execute("SELECT id FROM account_users "
                                "WHERE username='admin'").fetchone()[0]
        conn.execute(
            "INSERT INTO rule_candidates (id,category,content,sha256,base_sha256,"
            "baseline,base_generation,submitted_by,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (candidate_id, "procurement", content,
             hashlib.sha256(content).hexdigest(),
             hashlib.sha256(baseline).hexdigest(), baseline, 1,
             actor_id, time.time()))
        RegressionJobRepository.ensure_repository(conn)
        # nodeid 冻结基线（清单比对组件）：按 (合成范围, 指纹, 候选摘要)
        # 三元组冻结合成清单——服务的开始门与结束比对依赖该行（缺基线
        # =实验拒绝；键含候选摘要=不同候选不共用基线）
        rule_regression_baseline.ensure_tables(conn)
        rule_regression_baseline.freeze_expected_nodeids(
            conn, scope_sha256=full_regression_scope_digest(("tests",), ()),
            input_manifest_sha256="f" * 64,
            candidate_sha256=hashlib.sha256(content).hexdigest(),
            nodeids=list(_FAKE_NODEIDS), frozen_by="test")
    return {"accounts": accounts, "db_path": tmp_path / "accounts.sqlite",
            "admin_token": admin_token, "user_token": user_token,
            "candidate_id": candidate_id, "content": content,
            "digest": hashlib.sha256(content).hexdigest(),
            "service": service}


def _regression_rows(env) -> list:
    with closing(env["accounts"]._connect()) as conn:
        return conn.execute(
            "SELECT id,status,disposition FROM rule_regression_jobs "
            "ORDER BY started_at").fetchall()


def _job(env, job_id: str) -> sqlite3.Row | None:
    with closing(env["accounts"]._connect()) as conn:
        return conn.execute("SELECT * FROM rule_regression_jobs "
                            "WHERE id=?", (job_id,)).fetchone()


def _fake_result(sha: str, *, passed: bool = True, run_state: str = "completed",
                 timed_out: bool = False, exit_code: int | None = 0,
                 reasons: tuple[str, ...] = (),
                 input_manifest: str = "f" * 64,
                 integrity_ok: bool = True,
                 scope_digest: str | None = None) -> FullRegressionResult:
    from app.services.rule_candidate_validation import full_regression_scope_digest
    return FullRegressionResult(
        category="procurement", candidate_sha256=sha,
        injected_candidate_sha256=sha, injection_verified=True,
        probe_differs=True, input_manifest_sha256=input_manifest,
        input_integrity_checked=True, input_integrity_ok=integrity_ok,
        config_manifest_sha256="c" * 64, config_manifest_after="c" * 64,
        targets=("tests",), excluded=(), passed=passed,
        not_passed_reasons=tuple(reasons), passed_tests=3, collected_tests=3,
        skipped_tests=0, xfail_tests=0, xpass_tests=0, failed_test_ids=(),
        skipped_test_ids=(), exit_code=exit_code, timed_out=timed_out,
        interrupted_descendants=False, duration_seconds=1.0, run_state=run_state,
        scope_version="frozen-2026-11-16",
        scope_sha256=scope_digest if scope_digest is not None
        else full_regression_scope_digest(("tests",), ()),
        collected_nodeids=_FAKE_NODEIDS, duplicate_nodeids=(),
        skipped_or_xfail_nodeids=())


# —— 启动：管理员认证、绑定证据、非管理员拒绝 ——

def test_experiment_requires_admin_and_binds_evidence(experiment_env,
                                                      monkeypatch):
    env = experiment_env
    with pytest.raises(AuthorizationError):
        env["service"].run_experiment(env["user_token"], env["candidate_id"],
                                      timeout_seconds=60)
    assert _regression_rows(env) == []  # 非管理员零写入

    def fake(snapshot, *, timeout_seconds):
        return _fake_result(env["digest"], passed=True)

    monkeypatch.setattr(rule_regression_experiment, "run_full_regression", fake)
    outcome = env["service"].run_experiment(env["admin_token"],
                                            env["candidate_id"],
                                            timeout_seconds=60)
    assert outcome["outcome"] == "completed" and outcome["passed"] is True
    rows = _regression_rows(env)
    assert len(rows) == 1 and rows[0]["status"] == "completed"
    job = _job(env, outcome["job_id"])
    assert job is not None and job["result_id"] is not None
    evidence = json.loads(job["result_evidence_json"])
    assert evidence["run_state"] == "completed"
    assert evidence["injection_verified"] is True
    params = json.loads(job["evidence_json"])
    assert params["candidate_sha256"] == env["digest"]
    assert params["base_generation"] == 1
    assert params["category"] == "procurement"
    assert params["full_input_manifest_sha256"] == "f" * 64  # 完整输入指纹绑定
    with closing(env["accounts"]._connect()) as conn:
        audit = conn.execute("SELECT COUNT(*) FROM account_audit "
                             "WHERE action='run_regression_experiment'").fetchone()[0]
    assert audit == 1


# —— 成功：真实执行器链路（迷你合成仓） ——

@pytest.fixture
def real_chain_env(experiment_env, tmp_path, monkeypatch):
    """迷你合成仓：拷贝真实 app/config（排除缓存/密钥文件）+ 单个必过
    mini 测试；执行器 _ROOT/目标集合/排除与 checklist.CONFIG_DIR 指向
    迷你仓——清单、注入校验、完整性核验、子进程链路全真实。服务的完
    整输入指纹同样指向迷你仓（rule_release._ROOT 与执行器 _ROOT 同根
    同函数 → 开始/结束/执行器三方指纹真实相等）。"""
    from app.services import checklist, rule_release

    root = tmp_path / "mini-root"
    (root / "tests").mkdir(parents=True)
    shutil.copytree(_ROOT / "app", root / "app",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(_ROOT / "config", root / "config",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc",
                                                  ".env", ".env.*"))
    # 真实 gold 清单（current_input_manifest → _manifest）会读取下列路
    # 径（复测修正）：套件文件、conftest、helpers、fixtures——全部以**
    # 合成文件**满足（不改生产清单/生产 fixture）：
    # - suite/conftest/helpers 仅入清单哈希；子进程实际只运行 mini 目标
    #   （targets 已收窄），空 conftest 不影响收集
    (root / "tests" / "test_procurement_gold.py").write_text(
        "# 合成套件桩：仅满足清单读取；mini 目标不收集本文件\n",
        encoding="utf-8")
    (root / "tests" / "conftest.py").write_text("", encoding="utf-8")
    (root / "tests" / "helpers.py").write_text("", encoding="utf-8")
    fixtures_dir = root / "fixtures"
    fixtures_dir.mkdir()
    (fixtures_dir / "procurement_sample.txt").write_text(
        "合成采购样例文本（仅满足清单读取）\n", encoding="utf-8")
    # 复测修正（完整核对 _manifest 无条件读取清单）：pyproject.toml 是
    # 最后一个缺失项——合成最小内容，**不含 pytest 配置节**（避免改变
    # 子进程 rootdir/配置发现）
    (root / "pyproject.toml").write_text(
        '[project]\nname = "mini-root"\nversion = "0.0.0"\n',
        encoding="utf-8")
    (root / "tests" / "test_mini.py").write_text(
        "def test_mini():\n    assert True\n", encoding="utf-8")
    monkeypatch.setattr(rule_candidate_validation, "_ROOT", root)
    monkeypatch.setattr(rule_candidate_validation, "_FULL_REGRESSION_TARGETS",
                        ("tests/test_mini.py",))
    monkeypatch.setattr(rule_candidate_validation, "_FULL_REGRESSION_EXCLUDED", ())
    monkeypatch.setattr(checklist, "CONFIG_DIR", root / "config")
    # 服务侧完整输入指纹：恢复真实实现并指向迷你仓（覆盖夹具常量桩）
    monkeypatch.setattr(rule_release, "_ROOT", root)
    monkeypatch.setattr(rule_regression_experiment, "current_full_manifest",
                        rule_release.current_full_manifest)
    return experiment_env


@pytest.mark.skipif(os.name != "nt", reason="候选回归执行器/隔离环境为 Windows 专属（Linux 明确拒绝或路径语义不同）；非 Windows CI 跳过，由本地全量与 17 份回归门禁覆盖")
def test_experiment_success_real_executor_chain(real_chain_env):
    from app.services import rule_release

    env = real_chain_env
    # nodeid 冻结基线（清单比对组件）：真实迷你仓范围/指纹 + mini 单测
    manifest = rule_release.current_full_manifest()
    with closing(env["accounts"]._connect()) as conn, conn:
        rule_regression_baseline.ensure_tables(conn)
        rule_regression_baseline.freeze_expected_nodeids(
            conn,
            scope_sha256=full_regression_scope_digest(
                ("tests/test_mini.py",), ()),
            input_manifest_sha256=manifest,
            candidate_sha256=env["digest"],
            nodeids=["tests/test_mini.py::test_mini"], frozen_by="test")
    outcome = env["service"].run_experiment(env["admin_token"],
                                            env["candidate_id"],
                                            timeout_seconds=120)
    assert outcome["outcome"] == "completed"
    assert outcome["passed"] is True and outcome["run_state"] == "completed"
    assert outcome["not_passed_reasons"] == []
    job = _job(env, outcome["job_id"])
    assert job is not None and job["status"] == "completed"
    evidence = json.loads(job["result_evidence_json"])
    assert evidence["exit_code"] == 0
    assert evidence["injection_verified"] is True
    assert evidence["input_integrity_ok"] is True
    assert evidence["collected_tests"] == 1 and evidence["passed_tests"] == 1


# —— 非零：安全完成的失败如实记录（允许重试；与清场类失败严格区分）——

def test_experiment_safe_failure_records_honest_evidence(experiment_env,
                                                         monkeypatch):
    env = experiment_env

    def fake(snapshot, *, timeout_seconds):
        return _fake_result(env["digest"], passed=False, exit_code=1,
                            reasons=("exit_code_nonzero",))

    monkeypatch.setattr(rule_regression_experiment, "run_full_regression", fake)
    outcome = env["service"].run_experiment(env["admin_token"],
                                            env["candidate_id"],
                                            timeout_seconds=60)
    assert outcome["passed"] is False
    assert outcome["not_passed_reasons"] == ["exit_code_nonzero"]
    job = _job(env, outcome["job_id"])
    assert job is not None and job["status"] == "completed"  # 安全完成≠清场类失败
    evidence = json.loads(job["result_evidence_json"])
    assert evidence["passed"] is False
    assert "exit_code_nonzero" in evidence["not_passed_reasons"]


# —— 不确定：incomplete_preserved → abandoned 持久阻断 ——

def test_experiment_uncertain_run_persists_abandoned_block(experiment_env,
                                                           monkeypatch):
    env = experiment_env

    def fake(snapshot, *, timeout_seconds):
        return _fake_result(env["digest"], passed=False, run_state="incomplete_preserved",
                            timed_out=True, exit_code=None,
                            reasons=("timed_out", "exit_code_unknown"))

    monkeypatch.setattr(rule_regression_experiment, "run_full_regression", fake)
    with pytest.raises(RuntimeError, match="持久阻断"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)
    rows = _regression_rows(env)
    assert len(rows) == 1 and rows[0]["status"] == "abandoned"
    assert rows[0]["disposition"] is None  # 提交不是处置；解除途径不存在
    with pytest.raises(RuntimeError, match="未处置"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)  # 重试持续被拒


# —— 过期：确定性假时钟 → 租约过期 → abandoned 持久阻断 ——

def test_experiment_lease_expiry_marks_abandoned(experiment_env, monkeypatch):
    from app.services.rule_regression_experiment import RegressionExperimentService

    env = experiment_env
    started_at = time.time()
    calls = {"n": 0}

    def fake_now() -> float:
        calls["n"] += 1
        return started_at if calls["n"] == 1 else started_at + 100000.0

    monkeypatch.setattr(RegressionExperimentService, "_now",
                        staticmethod(fake_now))

    def fake(snapshot, *, timeout_seconds):
        return _fake_result(env["digest"], passed=True)

    monkeypatch.setattr(rule_regression_experiment, "run_full_regression", fake)
    with pytest.raises(RuntimeError, match="租约.*过期"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)
    rows = _regression_rows(env)
    assert len(rows) == 1 and rows[0]["status"] == "abandoned"
    assert rows[0]["disposition"] is None
    with pytest.raises(RuntimeError, match="未处置"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)


# —— 崩溃：uncertain 事件 → 保持 running → 租约过期 → 持续阻断 ——

def test_experiment_crash_keeps_running_then_persists_block(experiment_env,
                                                            monkeypatch):
    from app.services import rule_regression_experiment as module

    env = experiment_env

    def crashing_executor(snapshot, *, timeout_seconds):
        # 模拟执行器进程树控制失败路径：置进程内不确定事件并抛出
        rule_candidate_validation._PROCESS_CONTROL_UNCERTAIN.set()
        raise RuntimeError("回归进程树未能及时关闭")

    monkeypatch.setattr(module, "run_full_regression", crashing_executor)
    try:
        with pytest.raises(RuntimeError, match="进程树"):
            env["service"].run_experiment(env["admin_token"],
                                          env["candidate_id"],
                                          timeout_seconds=60)
    finally:
        # 测试内模拟「服务重启」：进程内事件清零（持久阻断由租约链承担）
        rule_candidate_validation._PROCESS_CONTROL_UNCERTAIN.clear()
    rows = _regression_rows(env)
    assert len(rows) == 1 and rows[0]["status"] == "running"  # 崩溃不收尾
    # 租约过期：后续启动按仓库过期语义标记 abandoned（持久阻断）
    with closing(env["accounts"]._connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        RegressionJobRepository.expire_stale_jobs(conn, now=time.time() + 100000.0)
    rows = _regression_rows(env)
    assert rows[0]["status"] == "abandoned" and rows[0]["disposition"] is None
    with pytest.raises(RuntimeError, match="未处置"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)


# —— 撤权：运行中撤销会话 → 结束重验拒绝 → 保持 running ——

def test_experiment_session_revoked_midrun_keeps_running(experiment_env,
                                                         monkeypatch):
    env = experiment_env

    def revoking_executor(snapshot, *, timeout_seconds):
        # 执行期间管理员会话被撤销（确定性：桩内直接撤）
        with closing(env["accounts"]._connect()) as conn, conn:
            conn.execute("DELETE FROM account_sessions")
        return _fake_result(env["digest"], passed=True)

    monkeypatch.setattr(rule_regression_experiment, "run_full_regression",
                        revoking_executor)
    from app.services.account_store import AuthenticationError
    with pytest.raises(AuthenticationError):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)
    rows = _regression_rows(env)
    assert len(rows) == 1 and rows[0]["status"] == "running"  # 撤权不收尾不放行


# —— 漂移：基线代次中途变化 → 结束复验拒绝 → 保持 running ——

def test_experiment_baseline_drift_detected_keeps_running(experiment_env,
                                                          monkeypatch):
    env = experiment_env

    def drifting_executor(snapshot, *, timeout_seconds):
        with closing(env["accounts"]._connect()) as conn, conn:
            # 触发器只允许 generation=OLD+1 的推进——即真实漂移形态
            conn.execute("UPDATE rule_active_versions SET generation=generation+1 "
                         "WHERE category='procurement'")
        return _fake_result(env["digest"], passed=True)

    monkeypatch.setattr(rule_regression_experiment, "run_full_regression",
                        drifting_executor)
    with pytest.raises(ValueError, match="基线在实验期间已变化"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)
    rows = _regression_rows(env)
    assert len(rows) == 1 and rows[0]["status"] == "running"  # 漂移不放行


# —— M1 第四块：完整输入证据核验（开始→执行→结束各阶段漂移）——

def test_input_drift_start_vs_executor_abandons(experiment_env, monkeypatch):
    """开始→执行阶段漂移：执行器输入清单 ≠ 开始指纹 → 不得标记成功
    → abandoned 持久阻断。"""
    env = experiment_env

    def fake(snapshot, *, timeout_seconds):
        return _fake_result(env["digest"], passed=True,
                            input_manifest="e" * 64)  # 与开始指纹不一致

    monkeypatch.setattr(rule_regression_experiment, "run_full_regression", fake)
    with pytest.raises(RuntimeError, match="持久阻断"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)
    rows = _regression_rows(env)
    assert rows[0]["status"] == "abandoned" and rows[0]["disposition"] is None


def test_input_drift_before_finish_abandons(experiment_env, monkeypatch):
    """执行→结束阶段漂移：结束重算指纹 ≠ 开始指纹（首次调用后环境变
    化）→ 不得标记成功 → abandoned 持久阻断。"""
    env = experiment_env
    calls = {"n": 0}

    def drifting_manifest():
        calls["n"] += 1
        return "f" * 64 if calls["n"] == 1 else "e" * 64

    def fake(snapshot, *, timeout_seconds):
        return _fake_result(env["digest"], passed=True)  # 清单与开始一致

    monkeypatch.setattr(rule_regression_experiment, "current_full_manifest",
                        drifting_manifest)
    monkeypatch.setattr(rule_regression_experiment, "run_full_regression", fake)
    with pytest.raises(RuntimeError, match="持久阻断"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)
    rows = _regression_rows(env)
    assert rows[0]["status"] == "abandoned" and rows[0]["disposition"] is None


def test_input_integrity_failure_abandons(experiment_env, monkeypatch):
    """执行器完整性核验未通过（input_integrity_ok=False）→ 不得标记
    成功 → abandoned 持久阻断（即使清单三方一致）。"""
    env = experiment_env

    def fake(snapshot, *, timeout_seconds):
        return _fake_result(env["digest"], passed=True,
                            integrity_ok=False)

    monkeypatch.setattr(rule_regression_experiment, "run_full_regression", fake)
    with pytest.raises(RuntimeError, match="持久阻断"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)
    rows = _regression_rows(env)
    assert rows[0]["status"] == "abandoned" and rows[0]["disposition"] is None


def test_fingerprint_read_failure_abandons(experiment_env, monkeypatch):
    """结束指纹读取失败（不可核验）→ 不得标记成功 → abandoned 持久
    阻断。"""
    env = experiment_env
    calls = {"n": 0}

    def failing_manifest():
        calls["n"] += 1
        if calls["n"] == 1:
            return "f" * 64  # 开始指纹正常
        raise OSError("输入清单读取失败（模拟）")

    def fake(snapshot, *, timeout_seconds):
        return _fake_result(env["digest"], passed=True)

    monkeypatch.setattr(rule_regression_experiment, "current_full_manifest",
                        failing_manifest)
    monkeypatch.setattr(rule_regression_experiment, "run_full_regression", fake)
    with pytest.raises(RuntimeError, match="持久阻断"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)
    rows = _regression_rows(env)
    assert rows[0]["status"] == "abandoned" and rows[0]["disposition"] is None


def test_start_fingerprint_failure_releases_slot(experiment_env, monkeypatch):
    """独立审核修正（槽位泄漏）：**开始**指纹读取抛错发生在 try/finally
    内——槽位保证归还，后续启动不被永久拒绝；任务行零产生（干净中止
    ）。恢复后（第二次读取成功）实验可正常完成。"""
    env = experiment_env
    calls = {"n": 0}

    def failing_manifest():
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("开始指纹读取失败（模拟）")
        return "f" * 64  # 恢复后正常

    def fake(snapshot, *, timeout_seconds):
        return _fake_result(env["digest"], passed=True)

    monkeypatch.setattr(rule_regression_experiment, "current_full_manifest",
                        failing_manifest)
    monkeypatch.setattr(rule_regression_experiment, "run_full_regression", fake)
    with pytest.raises(OSError):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)
    assert _regression_rows(env) == []  # 干净中止：无任务行
    # 槽位已归还（finally）：恢复后再次启动正常完成——不被永久拒绝
    outcome = env["service"].run_experiment(env["admin_token"],
                                            env["candidate_id"],
                                            timeout_seconds=60)
    assert outcome["outcome"] == "completed" and outcome["passed"] is True
    assert calls["n"] == 3  # 第二次运行：开始+结束各读一次指纹


def test_unauthorized_identity_skips_expensive_scan(experiment_env, monkeypatch):
    """只读管理员预校验：无效/无权身份在耗时全仓扫描**之前**被拒——
    指纹函数不被调用；写事务内重验维持（既有撤权用例覆盖）。"""
    from app.services.account_store import AuthenticationError

    env = experiment_env
    scanned = {"n": 0}

    def counting_manifest():
        scanned["n"] += 1
        return "f" * 64

    monkeypatch.setattr(rule_regression_experiment, "current_full_manifest",
                        counting_manifest)
    with pytest.raises(AuthorizationError):
        env["service"].run_experiment(env["user_token"], env["candidate_id"],
                                      timeout_seconds=60)
    with pytest.raises(AuthenticationError):
        env["service"].run_experiment("invalid-token-" + "x" * 16,
                                      env["candidate_id"], timeout_seconds=60)
    assert scanned["n"] == 0  # 无效身份不做耗时扫描
    assert _regression_rows(env) == []


# —— 第二轮验收补充：真实恢复代次绑定 / 损坏账本 fail-closed ——

def _insert_unlock_row(env, *, actor_id: str) -> None:
    """测试专用：受控写入一条 unlock 行（代次 +1；append-only 触发器
    只禁 UPDATE/DELETE/REPLACE，INSERT 合法；生产写入器属被否决的恢
    复工具，不存在）。"""
    with closing(env["accounts"]._connect()) as conn, conn:
        conn.execute(
            "INSERT INTO rule_validation_recovery_log "
            "(id,action,actor_id,incident_reason,last_job_id,evidence_json,"
            "db_file_identity,created_at) VALUES (?,?,?,?,?,?,?,?)",
            (uuid.uuid4().hex, "unlock", actor_id, "experiment-test", None,
             "{}", "test-identity", time.time()))


def test_experiment_binds_real_recovery_generation(experiment_env, monkeypatch):
    """非零代次绑定：开始事务先读真实代次并写入任务行（不再写死 0）；
    运行期间代次推进 → 结束复验拒绝、任务保持 running（不放行）。"""
    env = experiment_env
    with closing(env["accounts"]._connect()) as conn:
        admin_id = conn.execute("SELECT id FROM account_users "
                                "WHERE username='admin'").fetchone()[0]
    _insert_unlock_row(env, actor_id=admin_id)  # 代次 → 1

    def advancing_executor(snapshot, *, timeout_seconds):
        # 运行中途又发生一次恢复（代次 1 → 2）
        _insert_unlock_row(env, actor_id=admin_id)
        return _fake_result(env["digest"], passed=True)

    monkeypatch.setattr(rule_regression_experiment, "run_full_regression",
                        advancing_executor)
    with pytest.raises(RuntimeError, match="安全恢复"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)
    rows = _regression_rows(env)
    assert len(rows) == 1 and rows[0]["status"] == "running"  # 不放行
    job = _job(env, rows[0]["id"])
    assert job is not None
    assert job["recovery_generation"] == 1  # 开始时真实代次绑定
    params = json.loads(job["evidence_json"])
    assert params["recovery_generation"] == 1


def test_experiment_fails_closed_on_corrupt_recovery_ledger(experiment_env):
    """损坏账本（卸保护触发器=触发器缺失损坏形态）→ 开始事务严格一致
    性核验 fail-closed（复用验证服务构造器同一检查；不自动修复、不在
    事务内重入构造器），零任务行产生。"""
    env = experiment_env
    with closing(env["accounts"]._connect()) as conn, conn:
        conn.execute("DROP TRIGGER recovery_log_no_update")
    with pytest.raises(RuntimeError, match="恢复账本触发器缺失"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)
    assert _regression_rows(env) == []


# —— 仓库 abandon_job 契约（本轮新增的唯一显式废弃 API）——

def test_abandon_job_contract(experiment_env, monkeypatch):
    """abandon_job：仅原发起账户、仅 running（含租约已过）、不写处置
    三字段；abandoned 后未处置持续阻断。顺序如实：契约直调**先于**服
    务不确定路径——未处置 abandoned 会阻断后续 start_job，故先在干净
    库上直调（回滚不留痕），再做服务路径，最后断言持续阻断。"""
    env = experiment_env
    service = env["service"]

    def fake(snapshot, *, timeout_seconds):
        return _fake_result(env["digest"], passed=False,
                            run_state="incomplete_preserved",
                            timed_out=True, exit_code=None,
                            reasons=("timed_out",))

    monkeypatch.setattr(rule_regression_experiment, "run_full_regression", fake)
    # ① 仓库契约直调（干净库新 running 行）：启动结果先检查（不得假设
    # started）+ 合法构造前置核验（闸未落、无未处置行、时钟未越租约）
    with closing(env["accounts"]._connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        RegressionJobRepository.ensure_repository(conn)
        assert conn.execute("SELECT blocked FROM rule_validation_control "
                            "WHERE id=1").fetchone()[0] == 0
        assert RegressionJobRepository.list_pending_disposal(conn) == []
        now = time.time()
        started = RegressionJobRepository.start_job(
            conn, candidate_id=env["candidate_id"],
            candidate_sha256=env["digest"], base_generation=1,
            recovery_generation=0, input_manifest_sha256="b" * 64,
            excluded=[], evidence={}, actor_id="actor-ab",
            now=now, lease_seconds=600)
        assert started["started"] is True, f"启动被阻断：{started}"
        job_id = started["job_id"]
        with pytest.raises(ValueError, match="只允许原发起账户"):
            RegressionJobRepository.abandon_job(
                conn, job_id=job_id, actor_id="actor-other", now=now + 1)
        done = RegressionJobRepository.abandon_job(
            conn, job_id=job_id, actor_id="actor-ab", now=now + 1)
        assert done["outcome"] == "abandoned"
        with pytest.raises(ValueError, match="不在运行态"):
            RegressionJobRepository.abandon_job(
                conn, job_id=job_id, actor_id="actor-ab", now=now + 2)
        conn.rollback()  # 直调行不留痕（回滚到事务前）
    assert _regression_rows(env) == []
    # ② 服务不确定路径经 abandon_job 持久废弃
    with pytest.raises(RuntimeError, match="持久阻断"):
        service.run_experiment(env["admin_token"], env["candidate_id"],
                               timeout_seconds=60)
    rows = _regression_rows(env)
    assert len(rows) == 1 and rows[0]["status"] == "abandoned"
    job = _job(env, rows[0]["id"])
    assert job is not None
    assert job["disposition"] is None and job["disposed_at"] is None \
        and job["disposed_by"] is None  # 处置字段零写入
    # ③ 未处置 abandoned 持续阻断后续实验（其他连接同理——既有守卫）
    with pytest.raises(RuntimeError, match="未处置"):
        service.run_experiment(env["admin_token"], env["candidate_id"],
                               timeout_seconds=60)


# —— 阻断修复回归：过期零成绩 / 发布入口拒绝实验成绩 ——

def _formal_full_rows(env) -> list:
    """正式完整回归成绩表行数（表可能不存在——实验不再触碰该表）。"""
    with closing(env["accounts"]._connect()) as conn:
        present = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                               "AND name='rule_full_regression_results'").fetchone()
        if present is None:
            return []
        return conn.execute("SELECT id,scope FROM rule_full_regression_results").fetchall()


def test_expired_lease_abandons_without_external_evidence(experiment_env,
                                                          monkeypatch):
    """真实租约过期（margin=0 + 确定性假时钟）：finish_job 返回 expired
    → 任务 abandoned、result_id/终态证据 NULL；**零成绩零盖章零外部
    表写入**（阻断①：过期分支不得写成绩）。"""
    env = experiment_env
    monkeypatch.setattr(rule_regression_experiment, "_LEASE_MARGIN_SECONDS", 0)
    calls = {"n": 0}

    def fake_now():
        calls["n"] += 1
        # 第 1 次=开始事务（真实时刻）；其后=结束事务（跳到 1 小时后，
        # 租约 60 秒必过期）
        return time.time() + (3600 if calls["n"] >= 2 else 0)

    monkeypatch.setattr(rule_regression_experiment.RegressionExperimentService,
                        "_now", staticmethod(fake_now))

    def fake(snapshot, *, timeout_seconds):
        return _fake_result(env["digest"], passed=True)

    monkeypatch.setattr(rule_regression_experiment, "run_full_regression", fake)
    with pytest.raises(RuntimeError, match="租约在运行期间过期"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)
    rows = _regression_rows(env)
    assert len(rows) == 1 and rows[0]["status"] == "abandoned"
    assert rows[0]["disposition"] is None
    job = _job(env, rows[0]["id"])
    assert job is not None
    assert job["result_id"] is None and job["result_evidence_json"] is None, (
        "过期收口不得写任何成绩/终态证据")
    assert _formal_full_rows(env) == [], "过期分支零外部成绩表写入"


def test_publish_entry_rejects_experiment_evidence(experiment_env, monkeypatch):
    """真实发布入口拒绝实验成绩（独立审核负例）：实验结果只存在于任务
    仓库 result_evidence_json、正式成绩表零行——publish 即便拿实验成绩
    id 当 full_result_id，也以「尚未通过完整回归」拒绝（实验成绩不是
    正式证据）。发布链其余要件以合成行满足（金标 manifest/全仓清单
    monkeypatch 为常量）。"""
    from app.services.rule_release import RuleReleaseService

    env = experiment_env
    release = RuleReleaseService(env["accounts"])
    monkeypatch.setattr(rule_regression_experiment, "run_full_regression",
                        lambda snapshot, *, timeout_seconds:
                        _fake_result(env["digest"], passed=True))
    outcome = env["service"].run_experiment(env["admin_token"],
                                            env["candidate_id"],
                                            timeout_seconds=60)
    assert outcome["outcome"] == "completed"
    assert _formal_full_rows(env) == [], "实验成绩不得进入正式成绩表"
    job_row = _job(env, outcome["job_id"])
    assert job_row is not None, "实验任务行必须存在"
    assert job_row["result_id"], "completed 实验必须携带成绩标识"
    experiment_result_id = job_row["result_id"]

    # 合成发布链其余要件（金标 job/results + approve 审核 + 详情行）
    monkeypatch.setattr("app.services.rule_release.current_input_manifest",
                        lambda snapshot: "b" * 64)
    monkeypatch.setattr("app.services.rule_release.current_full_manifest",
                        lambda: "d" * 64)
    now = time.time()
    with closing(env["accounts"]._connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        actor_id = conn.execute("SELECT id FROM account_users "
                                "WHERE username='admin'").fetchone()[0]
        conn.execute("INSERT INTO rule_candidate_details (candidate_id,reason,"
                     "change_json,examples_json) VALUES (?,?,?,?)",
                     (env["candidate_id"], "合成详情", "{}", "{}"))
        conn.execute(
            "INSERT INTO rule_validation_results (id,candidate_id,candidate_sha256,"
            "base_generation,actor_id,created_at,result_json) VALUES (?,?,?,?,?,?,?)",
            ("v" * 32, env["candidate_id"], env["digest"], 1, actor_id, now,
             json.dumps({"passed": True, "candidate_sha256": env["digest"],
                         "category": "procurement",
                         "input_manifest_sha256": "b" * 64, "exit_code": 0,
                         "collected_tests": 3, "passed_tests": 3,
                         "skipped_tests": 0, "failed_test_ids": []})))
        conn.execute(
            "INSERT INTO rule_validation_jobs (id,candidate_id,actor_id,status,"
            "started_at,lease_until,result_id) VALUES (?,?,?,?,?,?,?)",
            ("j" * 32, env["candidate_id"], actor_id, "running", now,
             now + 600, None))
        conn.execute("UPDATE rule_validation_jobs SET status='completed', "
                     "result_id=? WHERE id=?", ("v" * 32, "j" * 32))
        conn.execute(
            "INSERT INTO rule_candidate_reviews (id,candidate_id,candidate_sha256,"
            "reviewer_id,decision,reason,self_review,validation_id,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            ("r" * 32, env["candidate_id"], env["digest"], actor_id,
             "approve", "合成审核", 1, "v" * 32, now))

    with pytest.raises(ValueError, match="尚未通过完整回归"):
        release.publish(env["admin_token"], env["candidate_id"],
                        expected_generation=1, validation_id="v" * 32,
                        review_id="r" * 32, full_result_id=experiment_result_id,
                        request_id="pub-reject-00000001")


# —— M1 输入闭环：运行所用候选/范围的绑定核验（结束事务内强制） ——

def test_injected_candidate_drift_abandons(experiment_env, monkeypatch):
    """候选绑定核验（报告一致性口径）：执行器**自报注入摘要** ≠ 数据库
    候选摘要（injection_verified 仍为 True——注入自检只证明「写进工作
    区的字节 == 上报摘要」，不证明「上报摘要 == 数据库候选」，更不证明
    每个测试实际使用候选配置）→ 不得标记成功 → abandoned 持久阻断。"""
    import dataclasses

    env = experiment_env

    def fake(snapshot, *, timeout_seconds):
        result = _fake_result(env["digest"], passed=True)
        # 候选一致性通过（candidate_sha256==digest）、注入自检通过，
        # 但自报注入的是别的字节——正是绑定核验要拦的形态
        return dataclasses.replace(result, injected_candidate_sha256="9" * 64)

    monkeypatch.setattr(rule_regression_experiment, "run_full_regression", fake)
    with pytest.raises(RuntimeError, match="持久阻断"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)
    rows = _regression_rows(env)
    assert len(rows) == 1 and rows[0]["status"] == "abandoned"
    assert rows[0]["disposition"] is None


def test_scope_drift_abandons(experiment_env, monkeypatch):
    """范围绑定核验（报告一致性口径）：执行器**报告的** targets ≠ 开始
    绑定的范围 → 不得标记成功 → abandoned 持久阻断（完整回归范围绑定
    可检验；报告使用入口快照，spec 同源）。"""
    import dataclasses

    env = experiment_env

    def fake(snapshot, *, timeout_seconds):
        result = _fake_result(env["digest"], passed=True)
        return dataclasses.replace(result, targets=("drifted-target",))

    monkeypatch.setattr(rule_regression_experiment, "run_full_regression", fake)
    with pytest.raises(RuntimeError, match="持久阻断"):
        env["service"].run_experiment(env["admin_token"], env["candidate_id"],
                                      timeout_seconds=60)
    rows = _regression_rows(env)
    assert len(rows) == 1 and rows[0]["status"] == "abandoned"
    assert rows[0]["disposition"] is None


def test_run_bindings_auditable_from_task_row(experiment_env, monkeypatch):
    """绑定可审计性（报告一致性口径）：completed 后，审计者**脱离本服
    务**仅凭任务行即可复验执行器报告的绑定——①自报注入候选摘要 ==
    rule_candidates.sha256（append-only 表）；②开始绑定的范围 == 执行
    器报告的运行范围。此为**报告一致性**复验：不证明每个测试实际使用
    候选配置，不覆盖 ABA/依赖实际文件。"""
    env = experiment_env

    def fake(snapshot, *, timeout_seconds):
        return _fake_result(env["digest"], passed=True)

    monkeypatch.setattr(rule_regression_experiment, "run_full_regression", fake)
    outcome = env["service"].run_experiment(env["admin_token"],
                                            env["candidate_id"],
                                            timeout_seconds=60)
    assert outcome["outcome"] == "completed"
    row = _job(env, outcome["job_id"])
    assert row is not None and row["status"] == "completed"
    bound = json.loads(row["evidence_json"])
    evidence = json.loads(row["result_evidence_json"])
    # ① 候选绑定：注入摘要 == 数据库候选摘要（append-only，不可改）
    with closing(env["accounts"]._connect()) as conn:
        candidate_sha = conn.execute("SELECT sha256 FROM rule_candidates "
                                     "WHERE id=?",
                                     (env["candidate_id"],)).fetchone()[0]
    assert evidence["injected_candidate_sha256"] == candidate_sha == env["digest"]
    assert evidence["injection_verified"] is True
    # ② 范围绑定：开始绑定 == 实际运行（服务端常量两侧同源）
    assert tuple(bound["targets"]) == tuple(evidence["targets"])
    assert tuple(bound["excluded"]) == tuple(evidence["excluded"])


# —— 独立审核阻断回归：范围快照（spec 与结果报告共用同一份） ——

@pytest.mark.skipif(os.name != "nt", reason="候选回归执行器/隔离环境为 Windows 专属（Linux 明确拒绝或路径语义不同）；非 Windows CI 跳过，由本地全量与 17 份回归门禁覆盖")
def test_regression_scope_snapshot_survives_global_drift(real_chain_env,
                                                         monkeypatch):
    """真实子进程 + 范围漂移负向：全局范围常量若在函数内被二次读取时
    漂移，**入口不可变快照**保证 spec 与结果报告共用同一份——结果忠实
    反映实际执行范围，不被结束时的全局漂移改写（修复前：结果在返回时
    重读全局常量，漂移值会进入报告）。"""
    from app.services import rule_candidate_validation

    env = real_chain_env

    class _ShiftingTargets:
        """第一次迭代返回真实 mini 目标（入口快照）；此后迭代返回漂移值
        （修复前：返回时重读全局 → 漂移值进入报告）。"""

        def __init__(self):
            self.reads = 0

        def __iter__(self):
            self.reads += 1
            return iter(("tests/test_mini.py",) if self.reads == 1
                        else ("drifted-after-start",))

    monkeypatch.setattr(rule_candidate_validation,
                        "_FULL_REGRESSION_TARGETS", _ShiftingTargets())
    from app.services.rule_snapshot import RuleSnapshot
    snapshot = RuleSnapshot("procurement", env["content"],
                            env["digest"][:12])
    result = rule_candidate_validation.run_full_regression(
        snapshot, timeout_seconds=120)
    assert result.run_state == "completed"
    assert result.targets == ("tests/test_mini.py",), (
        "结果必须使用入口不可变快照（不被结束时全局漂移改写）")
    assert "drifted-after-start" not in result.targets
    assert result.excluded == ()
    assert result.collected_tests == 1 and result.passed is True, (
        "真实子进程按快照范围执行（mini 目标实际收集并通过）")

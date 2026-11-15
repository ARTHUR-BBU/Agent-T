"""M1 第二块：审核/发布守卫接入回归互斥（服务级真实路径测试）。

覆盖：审核 approve 被回归 running/过期/未处置阻断（过期标记先提交后
拒绝、提交不是处置）；其他用户与无凭据零状态改变；reject 退回路径
不受回归阻断；无任务正常路径；正常旧库同事务原子升级；坏库 fail-
closed（marker 缺失不静默创建）；发布阻断与事务无半态；金标闸照旧
（回归路径不落闸）。第二轮验收补齐：双独立进程竞速（回归 start vs
approve/publish，同库事务互斥与无半写）、会话在写锁等待期间被撤销
（写事务内重验拒绝且零状态改变）、已完成 publish 的 request_id 幂
等重放位于守卫前（只返回原事件、不新增发布，如实声明）、rollback
未接守卫的既有行为固化（非安全声明）。全部合成临时库；完整回归证
据仅测试专用装配（无生产写入路径——发布保持事实关闭，正式完整回
归成绩尚不存在）。"""
from __future__ import annotations

import hashlib
import json
import os
import site
import subprocess
import sys
import sysconfig
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path

import pytest

from app.services.account_store import AccountStore, AuthenticationError, AuthorizationError
from app.services.rule_candidate_validation import GoldCheckResult, current_input_manifest
from app.services.rule_regression_jobs import RegressionJobRepository
from app.services.rule_release import RuleReleaseService
from app.services.rule_review_ledger import RuleReviewLedger
from app.services.rule_snapshot import capture_rule_snapshot
from app.services.rule_submission import RuleSubmissionService
from app.services.rule_validation_service import RuleValidationService
from app.services.rule_versions import RuleVersionStore
from tests.helpers import create_active_account

_ADMIN_PASSWORD = "testing-password-123"
_USER_PASSWORD = "alice-password-123"
_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def wiring_env(tmp_path, monkeypatch):
    """versioned 全链路：基线+候选（普通用户提交）+合成金标 validate
    完成（审核/发布前置就绪）；manifests 与既有发布套件同口径。"""
    from app.services import rule_release, rule_review_ledger, rule_validation_service

    monkeypatch.setattr(rule_review_ledger, "current_input_manifest", lambda s: "a" * 64)
    monkeypatch.setattr(rule_release, "current_input_manifest", lambda s: "a" * 64)
    monkeypatch.setattr(rule_release, "current_full_manifest", lambda: "c" * 64)
    accounts = AccountStore(tmp_path / "accounts.sqlite")
    accounts.bootstrap_admin("admin", "管理员", _ADMIN_PASSWORD)
    admin_token = accounts.login("admin", _ADMIN_PASSWORD)
    create_active_account(accounts, admin_token, "alice", "用户", _USER_PASSWORD, "user")
    user_token = accounts.login("alice", _USER_PASSWORD)
    snapshot = capture_rule_snapshot("procurement")
    initial = RuleVersionStore(accounts).initialize(
        admin_token, "procurement", snapshot.config_bytes)
    draft = {"category": "procurement", "operation": "add",
             "item_id": "wiring_delivery", "name": "交付清单",
             "description": "检查交付清单", "reason": "明确交付范围",
             "segment": "B", "literal": "交付清单",
             "positive": "依照交付清单验收", "negative": "仅安排验收",
             "base_sha256": hashlib.sha256(snapshot.config_bytes).hexdigest()}
    candidate = RuleSubmissionService(accounts).submit(
        user_token, draft, expected_generation=1, request_id=uuid.uuid4().hex)

    def runner(candidate_snapshot):
        return GoldCheckResult(
            category=candidate_snapshot.category,
            candidate_sha256=hashlib.sha256(
                candidate_snapshot.config_bytes).hexdigest(),
            input_manifest_sha256="a" * 64, suite="tests/gold.py", passed=True,
            passed_tests=3, collected_tests=3, skipped_tests=0,
            failed_test_ids=(), exit_code=0, output_sha256="b" * 64)

    monkeypatch.setattr(rule_validation_service, "run_gold_checks", runner)
    validation = RuleValidationService(accounts).validate(user_token, candidate["id"])
    return {"accounts": accounts, "db_path": tmp_path / "accounts.sqlite",
            "admin_token": admin_token, "user_token": user_token,
            "initial": initial, "candidate": candidate, "validation": validation,
            "ledger": RuleReviewLedger(accounts, versioned=True),
            "release": RuleReleaseService(accounts)}


def _seed_regression(env, *, expired: bool = False, actor: str = "actor-wiring") -> dict:
    """经仓库 start_job 播种回归任务行（真实状态机；accounts 连接
    Row+外键开启——回归表无外键引用，合成 actor 合法）。"""
    accounts = env["accounts"]
    now = time.time()
    with closing(accounts._connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        result = RegressionJobRepository.start_job(
            conn, candidate_id=env["candidate"]["id"],
            candidate_sha256=env["candidate"]["sha256"],
            base_generation=env["candidate"]["base_generation"],
            recovery_generation=0, input_manifest_sha256="b" * 64,
            excluded=[], evidence={}, actor_id=actor,
            now=now - (2000.0 if expired else 0), lease_seconds=600)
        assert result["started"] is True
        return result


def _regression_rows(accounts) -> list:
    with closing(accounts._connect()) as conn:
        return conn.execute("SELECT id,status,disposition FROM rule_regression_jobs "
                            "ORDER BY started_at").fetchall()


def _count(accounts, sql: str) -> int:
    with closing(accounts._connect()) as conn:
        return conn.execute(sql).fetchone()[0]


def _approve(env) -> dict:
    return env["ledger"].review(
        env["admin_token"], env["candidate"]["id"], env["candidate"]["sha256"],
        "approve", "审核通过", expected_validation_id=env["validation"]["id"])


def _insert_full_result(env) -> str:
    """测试专用装配（与既有发布套件同款）：完整回归成绩无生产写入
    路径——本装配不构成生产者，发布保持事实关闭。"""
    result_id = uuid.uuid4().hex
    with closing(env["accounts"]._connect()) as conn, conn:
        conn.execute(
            "INSERT INTO rule_full_regression_results VALUES (?,?,?,?,?,?,?,?)",
            (result_id, env["candidate"]["id"], env["candidate"]["sha256"],
             env["candidate"]["base_generation"], "c" * 64, 1,
             "complete_candidate_regression", time.time()))
    return result_id


# —— 审核 approve：回归侧阻断 ——

def test_review_approve_blocked_by_running_regression(wiring_env):
    env = wiring_env
    _seed_regression(env)
    with pytest.raises(RuntimeError, match="实验回归任务进行中"):
        _approve(env)
    assert _count(env["accounts"], "SELECT COUNT(*) FROM rule_candidate_reviews") == 0
    rows = _regression_rows(env["accounts"])
    assert len(rows) == 1 and rows[0]["status"] == "running"  # 回归行原样
    assert _count(env["accounts"], "SELECT COUNT(*) FROM rule_release_events") == 0


def test_review_approve_marks_expired_then_rejects_after_commit(wiring_env):
    """过期回归 → 拒绝文案含「已标记废弃」且 **abandoned 行已随事务
    提交持久化**（先提交后拒绝的直接证明，disposition 仍空——提交不
    是处置）；重试 → 未处置持续阻断（过期不意味着进程清场）。"""
    env = wiring_env
    _seed_regression(env, expired=True)
    with pytest.raises(RuntimeError, match="已标记废弃"):
        _approve(env)
    rows = _regression_rows(env["accounts"])
    assert rows[0]["status"] == "abandoned" and rows[0]["disposition"] is None
    assert _count(env["accounts"], "SELECT COUNT(*) FROM rule_candidate_reviews") == 0
    with pytest.raises(RuntimeError, match="未处置"):
        _approve(env)


def test_review_non_admin_and_invalid_token_trigger_no_state_change(wiring_env):
    """无权用户/无凭据调用：鉴权先行——回归行原样、审核行不写、过期
    标记不被触发（状态改变只允许由已鉴权管理员路径产生）。"""
    env = wiring_env
    _seed_regression(env)
    with pytest.raises(AuthorizationError):
        env["ledger"].review(
            env["user_token"], env["candidate"]["id"], env["candidate"]["sha256"],
            "approve", "无权", expected_validation_id=env["validation"]["id"])
    with pytest.raises(AuthenticationError):
        env["ledger"].review(
            "invalid-token-" + "x" * 16, env["candidate"]["id"],
            env["candidate"]["sha256"], "approve", "无凭据",
            expected_validation_id=env["validation"]["id"])
    rows = _regression_rows(env["accounts"])
    assert len(rows) == 1 and rows[0]["status"] == "running"  # 零状态改变
    assert _count(env["accounts"], "SELECT COUNT(*) FROM rule_candidate_reviews") == 0


def test_review_reject_unaffected_by_regression(wiring_env):
    """reject 退回路径不受回归阻断（codex 三轮裁定的退回畅通性维持）；
    回归行不被触碰。"""
    env = wiring_env
    _seed_regression(env)
    review = env["ledger"].review(
        env["admin_token"], env["candidate"]["id"], env["candidate"]["sha256"],
        "reject", "退回修改")
    assert review["decision"] == "reject"
    rows = _regression_rows(env["accounts"])
    assert rows[0]["status"] == "running"


def test_review_approve_normal_path_without_tasks(wiring_env):
    """无回归任务 → approve 正常通过（守卫零副作用：无回归行产生）；
    自审标志如实（管理员审普通用户候选）。"""
    env = wiring_env
    review = _approve(env)
    assert review["self_review"] is False
    assert _regression_rows(env["accounts"]) == []
    assert _count(env["accounts"], "SELECT COUNT(*) FROM rule_candidate_reviews") == 1


# —— 审核 approve：旧库升级与坏库 fail-closed ——

def test_review_approve_upgrades_missing_repository_atomically(wiring_env):
    """M1 前旧库（仓库两表整体缺失）→ approve 同事务**显式原子升级**
    并放行；marker 随审核事务一并持久（整体删除与全新库不可区分是
    模块如实边界）。"""
    env = wiring_env
    with closing(env["accounts"]._connect()) as conn, conn:
        # 卸表即卸触发器/索引（SQLite 随表自动移除）——构造整体缺失
        conn.execute("DROP TABLE rule_regression_jobs")
        conn.execute("DROP TABLE rule_regression_jobs_marker")
    review = _approve(env)
    assert review["id"]
    with closing(env["accounts"]._connect()) as conn:
        marker = conn.execute("SELECT initialized_at FROM rule_regression_jobs_marker "
                              "WHERE id=1").fetchone()
    assert marker is not None  # 升级随事务提交
    assert _regression_rows(env["accounts"]) == []


def test_review_approve_fails_closed_on_missing_marker_row(wiring_env):
    """坏库（仅「标记行缺失」单一损坏：卸保护触发器→删行→按原文逐字
    重建）→ approve fail-closed「标记行缺失」，审核行未写——不静默
    创建/补装。"""
    env = wiring_env
    with closing(env["accounts"]._connect()) as conn, conn:
        original = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='trigger' "
            "AND name='regression_job_marker_no_delete'").fetchone()[0]
        conn.execute("DROP TRIGGER regression_job_marker_no_delete")
        conn.execute("DELETE FROM rule_regression_jobs_marker WHERE id=1")
        conn.execute(original)  # 逐字重建，损坏精确为单一目标
    with pytest.raises(RuntimeError, match="标记行缺失"):
        _approve(env)
    assert _count(env["accounts"], "SELECT COUNT(*) FROM rule_candidate_reviews") == 0


# —— 发布 publish：阻断与事务无半态 ——

def test_publish_blocked_by_running_regression_rolls_back_clean(wiring_env):
    """回归 running → publish 拒绝「进行中」：无发布事件、无新版本行、
    active 代次不变（事务回滚无半态）。"""
    env = wiring_env
    review = _approve(env)
    full = _insert_full_result(env)
    _seed_regression(env, actor="actor-pub")
    with pytest.raises(RuntimeError, match="实验回归任务进行中"):
        env["release"].publish(
            env["admin_token"], env["candidate"]["id"], expected_generation=1,
            validation_id=env["validation"]["id"], review_id=review["id"],
            full_result_id=full, request_id=uuid.uuid4().hex)
    assert _count(env["accounts"], "SELECT COUNT(*) FROM rule_release_events") == 0
    with closing(env["accounts"]._connect()) as conn:
        active = conn.execute("SELECT generation,version_id FROM rule_active_versions "
                              "WHERE category='procurement'").fetchone()
        version_count = _count(env["accounts"], "SELECT COUNT(*) FROM rule_versions")
    assert active["generation"] == 1
    assert active["version_id"] == env["initial"]["id"] and version_count == 1


def test_publish_blocked_by_undisposed_abandoned_persistently(wiring_env):
    """过期回归 → publish「已标记废弃」（标记持久化）；重试 → 未处置
    持续阻断；发布事件始终为 0（提交不是处置）。"""
    env = wiring_env
    review = _approve(env)
    full = _insert_full_result(env)
    _seed_regression(env, expired=True)
    kwargs = {"expected_generation": 1, "validation_id": env["validation"]["id"],
              "review_id": review["id"], "full_result_id": full}
    with pytest.raises(RuntimeError, match="已标记废弃"):
        env["release"].publish(env["admin_token"], env["candidate"]["id"],
                               request_id=uuid.uuid4().hex, **kwargs)
    assert _count(env["accounts"], "SELECT COUNT(*) FROM rule_release_events") == 0
    with pytest.raises(RuntimeError, match="未处置"):
        env["release"].publish(env["admin_token"], env["candidate"]["id"],
                               request_id=uuid.uuid4().hex, **kwargs)
    assert _count(env["accounts"], "SELECT COUNT(*) FROM rule_release_events") == 0


def test_publish_regression_path_never_touches_gold_gate(wiring_env):
    """回归侧阻断路径不落金标闸（blocked 仍 0、last_job_id 仍空——
    control 只属金标域，回归 id 绝不入 control）。"""
    env = wiring_env
    review = _approve(env)
    full = _insert_full_result(env)
    _seed_regression(env, expired=True)
    with pytest.raises(RuntimeError):
        env["release"].publish(
            env["admin_token"], env["candidate"]["id"], expected_generation=1,
            validation_id=env["validation"]["id"], review_id=review["id"],
            full_result_id=full, request_id=uuid.uuid4().hex)
    with closing(env["accounts"]._connect()) as conn:
        control = conn.execute("SELECT blocked,reason,last_job_id FROM "
                               "rule_validation_control WHERE id=1").fetchone()
    assert control["blocked"] == 0 and control["last_job_id"] is None


def test_publish_rejects_when_gold_gate_blocked(wiring_env):
    """金标闸已落 → publish 既有守卫拒绝（「待检查」文案）；回归侧
    未被触碰。"""
    env = wiring_env
    review = _approve(env)
    full = _insert_full_result(env)
    with closing(env["accounts"]._connect()) as conn, conn:
        conn.execute("UPDATE rule_validation_control SET blocked=1,"
                     "reason='uncertain_process',updated_at=? WHERE id=1",
                     (time.time(),))
    with pytest.raises(RuntimeError, match="待检查"):
        env["release"].publish(
            env["admin_token"], env["candidate"]["id"], expected_generation=1,
            validation_id=env["validation"]["id"], review_id=review["id"],
            full_result_id=full, request_id=uuid.uuid4().hex)
    assert _count(env["accounts"], "SELECT COUNT(*) FROM rule_release_events") == 0


# —— 第二轮验收①：双独立进程竞速（回归 start vs approve/publish）——

# 子进程模板（自包含；大括号已转义）。凭据口径与既有竞速套件一致：
# 合成库 token 经 argv 传入，环境白名单不含密钥类变量。
_RACE_APPROVE_TEMPLATE = """
import json, sys, time
from pathlib import Path
sys.path.insert(0, r"{root}")
from app.services.account_store import AccountStore
from app.services.rule_review_ledger import RuleReviewLedger

ready = Path(sys.argv[1]); go = Path(sys.argv[2]); out = Path(sys.argv[3])
db = Path(sys.argv[4]); token = sys.argv[5]
candidate_id = sys.argv[6]; sha = sys.argv[7]; validation_id = sys.argv[8]
ledger = RuleReviewLedger(AccountStore(db), versioned=True)
ready.write_text("approve-ready", encoding="utf-8")
deadline = time.time() + 60
while not go.exists():
    if time.time() > deadline:
        raise SystemExit("go never arrived")
    time.sleep(0.02)
try:
    review = ledger.review(token, candidate_id, sha, "approve", "竞速审核",
                           expected_validation_id=validation_id)
    result = {{"outcome": "approved", "review_id": review["id"]}}
except Exception as exc:
    result = {{"outcome": "approve_error", "type": type(exc).__name__,
              "message": str(exc)[:200]}}
out.write_text(json.dumps(result), encoding="utf-8")
"""

_RACE_PUBLISH_TEMPLATE = """
import json, sys, time
from pathlib import Path
sys.path.insert(0, r"{root}")
from app.services import rule_release
from app.services.account_store import AccountStore
from app.services.rule_release import RuleReleaseService

# 子进程内补丁（仅完整回归清单，匹配父进程测试专用装配行）；
# 输入清单保持真实计算，与金标证据中的真实清单一致
rule_release.current_full_manifest = lambda: "c" * 64
ready = Path(sys.argv[1]); go = Path(sys.argv[2]); out = Path(sys.argv[3])
db = Path(sys.argv[4]); token = sys.argv[5]
candidate_id = sys.argv[6]; validation_id = sys.argv[7]
review_id = sys.argv[8]; full_result_id = sys.argv[9]
service = RuleReleaseService(AccountStore(db))
ready.write_text("publish-ready", encoding="utf-8")
deadline = time.time() + 60
while not go.exists():
    if time.time() > deadline:
        raise SystemExit("go never arrived")
    time.sleep(0.02)
try:
    event = service.publish(token, candidate_id, expected_generation=1,
                            validation_id=validation_id, review_id=review_id,
                            full_result_id=full_result_id,
                            request_id="race-publish-00000001")
    result = {{"outcome": "published", "event_id": event["id"]}}
except Exception as exc:
    result = {{"outcome": "publish_error", "type": type(exc).__name__,
              "message": str(exc)[:200]}}
out.write_text(json.dumps(result), encoding="utf-8")
"""

_RACE_REGRESSION_TEMPLATE = """
import json, sqlite3, sys, time
from pathlib import Path
sys.path.insert(0, r"{root}")
from app.services.rule_regression_jobs import RegressionJobRepository

ready = Path(sys.argv[1]); go = Path(sys.argv[2]); out = Path(sys.argv[3])
db = Path(sys.argv[4])
conn = sqlite3.connect(db)
conn.row_factory = sqlite3.Row
ready.write_text("regression-ready", encoding="utf-8")
deadline = time.time() + 60
while not go.exists():
    if time.time() > deadline:
        raise SystemExit("go never arrived")
    time.sleep(0.02)
try:
    conn.execute("BEGIN IMMEDIATE")
    started = RegressionJobRepository.start_job(
        conn, candidate_id="c" * 8, candidate_sha256="a" * 64,
        base_generation=1, recovery_generation=0,
        input_manifest_sha256="b" * 64, excluded=[], evidence={{}},
        actor_id="actor-race", now=time.time(), lease_seconds=600)
    conn.commit()
    result = {{"outcome": "regression_started", "job_id": started["job_id"]}}
except Exception as exc:
    try:
        conn.rollback()
    except Exception:
        pass
    result = {{"outcome": "regression_error", "type": type(exc).__name__,
              "message": str(exc)[:200]}}
out.write_text(json.dumps(result), encoding="utf-8")
"""


def _child_env() -> dict:
    """子进程环境：凭据白名单（不含密钥类变量）+ 显式 site 路径拼入
    PYTHONPATH（PYTHONNOUSERSITE=1 下 PyYAML 位于 user site 的既有同款
    缓解口径）。"""
    env = {key: os.environ[key] for key in
           ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP",
            "TMP", "APPDATA") if key in os.environ}
    package_paths = {sysconfig.get_path("purelib"),
                     sysconfig.get_path("platlib"),
                     site.getusersitepackages()}
    import_paths = [str(_ROOT)] + sorted(str(p) for p in package_paths
                                         if p and Path(p).is_dir())
    env.update(PYTHONPATH=os.pathsep.join(import_paths), PYTHONUTF8="1",
               PYTHONNOUSERSITE="1")
    return env


def _log_tail(path: Path, limit: int = 600) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-limit:]
    except OSError:
        return "<日志不可读>"


def _run_race(tmp_path, specs, readies, go, outputs) -> list[dict]:
    """双向屏障竞速：ready→go 两级；启动期提前退出即报（退出码+日志尾
    部）；finally kill+wait 清理。"""
    env = _child_env()
    procs: list = []
    handles: list = []
    try:
        for index, (script, args) in enumerate(specs):
            out_log = tmp_path / f"race-{index}-stdout.log"
            err_log = tmp_path / f"race-{index}-stderr.log"
            out_handle = out_log.open("w", encoding="utf-8")
            err_handle = err_log.open("w", encoding="utf-8")
            handles += [out_handle, err_handle]
            procs.append(subprocess.Popen(
                [sys.executable, str(script), *args], cwd=str(_ROOT),
                env=env, stdout=out_handle, stderr=err_handle))
        deadline = time.time() + 60
        while not all(ready.exists() for ready in readies):
            for index, proc in enumerate(procs):
                if proc.poll() is not None and not outputs[index].exists():
                    pytest.fail(f"子进程 {index} 提前退出"
                                f"（code={proc.returncode}）；尾部：\n"
                                + _log_tail(tmp_path / f"race-{index}-stderr.log"))
            if time.time() > deadline:
                pytest.fail("子进程 60 秒未就绪；尾部：\n" + "\n".join(
                    _log_tail(tmp_path / f"race-{index}-stderr.log")
                    for index in range(len(specs))))
            time.sleep(0.02)
        go.write_text("go", encoding="utf-8")
        deadline = time.time() + 120
        while any(proc.poll() is None for proc in procs):
            if time.time() > deadline:
                pytest.fail("子进程 120 秒未完成")
            time.sleep(0.05)
        return [json.loads(out.read_text(encoding="utf-8")) for out in outputs]
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        for handle in handles:
            try:
                handle.close()
            except ValueError:
                pass


@pytest.fixture
def race_env(tmp_path, monkeypatch):
    """竞速父环境：manifests **不打补丁**——金标 runner 以真实输入清单
    计算证据，子进程（无补丁）重算结果一致，approve/publish 的环境核
    验在真实路径下通过。"""
    from app.services import rule_validation_service

    accounts = AccountStore(tmp_path / "accounts.sqlite")
    accounts.bootstrap_admin("admin", "管理员", _ADMIN_PASSWORD)
    admin_token = accounts.login("admin", _ADMIN_PASSWORD)
    create_active_account(accounts, admin_token, "alice", "用户", _USER_PASSWORD, "user")
    user_token = accounts.login("alice", _USER_PASSWORD)
    snapshot = capture_rule_snapshot("procurement")
    initial = RuleVersionStore(accounts).initialize(
        admin_token, "procurement", snapshot.config_bytes)
    draft = {"category": "procurement", "operation": "add",
             "item_id": "race_wiring_delivery", "name": "交付清单",
             "description": "检查交付清单", "reason": "明确交付范围",
             "segment": "B", "literal": "交付清单",
             "positive": "依照交付清单验收", "negative": "仅安排验收",
             "base_sha256": hashlib.sha256(snapshot.config_bytes).hexdigest()}
    candidate = RuleSubmissionService(accounts).submit(
        user_token, draft, expected_generation=1, request_id=uuid.uuid4().hex)

    def runner(candidate_snapshot):
        return GoldCheckResult(
            category=candidate_snapshot.category,
            candidate_sha256=hashlib.sha256(
                candidate_snapshot.config_bytes).hexdigest(),
            input_manifest_sha256=current_input_manifest(candidate_snapshot),
            suite="tests/gold.py", passed=True,
            passed_tests=3, collected_tests=3, skipped_tests=0,
            failed_test_ids=(), exit_code=0, output_sha256="b" * 64)

    monkeypatch.setattr(rule_validation_service, "run_gold_checks", runner)
    validation = RuleValidationService(accounts).validate(user_token, candidate["id"])
    return {"accounts": accounts, "db_path": tmp_path / "accounts.sqlite",
            "admin_token": admin_token, "initial": initial,
            "candidate": candidate, "validation": validation,
            "ledger": RuleReviewLedger(accounts, versioned=True),
            "release": RuleReleaseService(accounts)}


def test_cross_process_race_regression_vs_approve(race_env, tmp_path):
    """双独立进程竞速：回归 start_job 与审核 approve 真实并发。不变量
    （同库写事务串行化）：审核被阻断 ⇔ 回归行已先提交且审核行 0（无
    半写）；审核成功 ⇔ 其事务先于回归行落盘（审核行完整），回归随后
    合法启动（approve 不构成金标 running——互斥域如实区分）。两分支
    下回归任务最终均合法 running；子进程无意外崩溃。"""
    env = race_env
    scripts = {}
    for name, template in (("race_approve.py", _RACE_APPROVE_TEMPLATE),
                           ("race_regression.py", _RACE_REGRESSION_TEMPLATE)):
        path = tmp_path / name
        path.write_text(template.format(root=str(_ROOT)), encoding="utf-8")
        scripts[name] = path
    readies = [tmp_path / "approve-ready.signal",
               tmp_path / "regression-ready.signal"]
    go = tmp_path / "go.signal"
    outputs = [tmp_path / "approve-out.json", tmp_path / "regression-out.json"]
    specs = [(scripts["race_approve.py"],
              [str(readies[0]), str(go), str(outputs[0]), str(env["db_path"]),
               env["admin_token"], env["candidate"]["id"],
               env["candidate"]["sha256"], env["validation"]["id"]]),
             (scripts["race_regression.py"],
              [str(readies[1]), str(go), str(outputs[1]), str(env["db_path"])])]
    approve_out, regression_out = _run_race(tmp_path, specs, readies, go, outputs)
    assert regression_out["outcome"] == "regression_started", regression_out
    with closing(env["accounts"]._connect()) as conn:
        review_count = conn.execute(
            "SELECT COUNT(*) FROM rule_candidate_reviews").fetchone()[0]
        regression_rows = conn.execute(
            "SELECT status FROM rule_regression_jobs").fetchall()
    if approve_out["outcome"] == "approved":
        # 审核事务先赢：审核行完整落盘；回归随后合法启动（0 或 1 行）
        assert review_count == 1
        assert len(regression_rows) in (0, 1)
        for row in regression_rows:
            assert row["status"] == "running"
    else:
        # 回归事务先赢：审核被守卫阻断（文案词根定位——非环境漂移等
        # 无关失败），审核行未写（无半写）
        assert approve_out["outcome"] == "approve_error", approve_out
        assert "回归" in approve_out["message"], approve_out
        assert review_count == 0
        assert len(regression_rows) == 1
        assert regression_rows[0]["status"] == "running"


def test_cross_process_race_regression_vs_publish(race_env, tmp_path):
    """双独立进程竞速：回归 start_job 与发布 publish 真实并发。不变量：
    发布被阻断 ⇔ 回归行已先提交且发布事件 0（active 代次不变）；发
    布成功 ⇔ 事件完整落盘，回归随后合法启动。完整回归证据仍为测试
    专用装配——不构成生产发布能力。"""
    env = race_env
    review = env["ledger"].review(
        env["admin_token"], env["candidate"]["id"], env["candidate"]["sha256"],
        "approve", "竞速前置审核",
        expected_validation_id=env["validation"]["id"])
    result_id = uuid.uuid4().hex
    with closing(env["accounts"]._connect()) as conn, conn:
        conn.execute("INSERT INTO rule_full_regression_results VALUES (?,?,?,?,?,?,?,?)",
                     (result_id, env["candidate"]["id"], env["candidate"]["sha256"],
                      env["candidate"]["base_generation"], "c" * 64, 1,
                      "complete_candidate_regression", time.time()))
    scripts = {}
    for name, template in (("race_publish.py", _RACE_PUBLISH_TEMPLATE),
                           ("race_regression.py", _RACE_REGRESSION_TEMPLATE)):
        path = tmp_path / name
        path.write_text(template.format(root=str(_ROOT)), encoding="utf-8")
        scripts[name] = path
    readies = [tmp_path / "publish-ready.signal",
               tmp_path / "regression-ready.signal"]
    go = tmp_path / "go.signal"
    outputs = [tmp_path / "publish-out.json", tmp_path / "regression-out.json"]
    specs = [(scripts["race_publish.py"],
              [str(readies[0]), str(go), str(outputs[0]), str(env["db_path"]),
               env["admin_token"], env["candidate"]["id"],
               env["validation"]["id"], review["id"], result_id]),
             (scripts["race_regression.py"],
              [str(readies[1]), str(go), str(outputs[1]), str(env["db_path"])])]
    publish_out, regression_out = _run_race(tmp_path, specs, readies, go, outputs)
    assert regression_out["outcome"] == "regression_started", regression_out
    with closing(env["accounts"]._connect()) as conn:
        events = conn.execute("SELECT COUNT(*) FROM rule_release_events").fetchone()[0]
        active = conn.execute("SELECT generation FROM rule_active_versions "
                              "WHERE category='procurement'").fetchone()
        regression_rows = conn.execute(
            "SELECT status FROM rule_regression_jobs").fetchall()
    if publish_out["outcome"] == "published":
        assert events == 1 and active["generation"] == 2
        assert len(regression_rows) in (0, 1)
        for row in regression_rows:
            assert row["status"] == "running"
    else:
        assert publish_out["outcome"] == "publish_error", publish_out
        assert "回归" in publish_out["message"], publish_out
        assert events == 0 and active["generation"] == 1  # 事务无半态
        assert len(regression_rows) == 1
        assert regression_rows[0]["status"] == "running"


# —— 第二轮验收②：会话在写锁等待期间被撤销 ——

def test_review_write_tx_reverifies_revoked_session(wiring_env, monkeypatch):
    """phase1 鉴权通过后、写事务获锁前会话被撤销：写事务内 `_session`
    重验拒绝（AuthenticationError）——审核行不写、回归状态零改变
    （无凭据触发的状态改变不提交；过期标记亦不被触发）。**确定性信
    号**（独立复核修正，替代 sleep 猜时序）：phase1 事务内 `_session`
    鉴权先于 `current_input_manifest` 调用（调用序：鉴权 → 候选核验
    → 快照 → 清单计算）——事件置位即「首次鉴权已完成」的确定性证明
    ，此时线程下一步必然进入写锁获取（账本构造器/第二阶段事务均为
    BEGIN IMMEDIATE，被持锁连接阻塞）；撤权提交与 phase2 重验的先后
    由写锁串行化保证，不依赖时序猜测。"""
    import sqlite3

    from app.services import rule_review_ledger

    env = wiring_env
    _seed_regression(env, expired=True)
    phase1_authenticated = threading.Event()

    def mark_phase1(snapshot):
        # 替换 fixture 的常量补丁：事件置位 = phase1 事务已结束且
        # _session 鉴权已通过（调用序保证）
        phase1_authenticated.set()
        return "a" * 64

    monkeypatch.setattr(rule_review_ledger, "current_input_manifest", mark_phase1)
    holder = sqlite3.connect(env["db_path"], timeout=10)
    outcome: dict = {}

    def attempt():
        try:
            _approve(env)
            outcome["error"] = None
        except Exception as exc:  # 线程内收集，主线程断言
            outcome["error"] = f"{type(exc).__name__}: {exc}"

    try:
        holder.execute("BEGIN IMMEDIATE")  # 持写锁：阻塞线程后续写事务
        thread = threading.Thread(target=attempt, daemon=True)
        thread.start()
        # 确定性等待：首次鉴权已完成（信号置位），线程正阻塞在写锁上
        assert phase1_authenticated.wait(timeout=30), (
            "phase1 鉴权信号 30 秒未置位")
        # 在持锁连接自身事务内撤销会话（与其他写互斥），提交即释放锁
        # ——撤权必然先于 phase2 重验（写锁串行化，非时序猜测）
        holder.execute("DELETE FROM account_sessions")
        holder.commit()
        thread.join(timeout=60)
        assert not thread.is_alive(), "审核线程 60 秒未返回"
    finally:
        holder.close()
    assert outcome["error"] is not None, "被撤销会话不应通过审核"
    assert "AuthenticationError" in outcome["error"], outcome["error"]
    assert _count(env["accounts"],
                  "SELECT COUNT(*) FROM rule_candidate_reviews") == 0
    rows = _regression_rows(env["accounts"])
    assert rows[0]["status"] == "running"  # 撤销路径未触发过期标记


# —— 第二轮验收③：已完成 publish 的幂等重放位于守卫前 ——

def test_publish_idempotent_replay_precedes_guard(wiring_env):
    """已完成 publish 的 request_id 幂等重放**位于守卫之前**（既有契
    约）：重放只返回原事件、不新增发布行、不触碰回归状态——即使此时
    回归任务正在运行、守卫本应阻断「新」发布。如实声明：重放不重新
    过守卫属既有设计（回放无状态改变），非本块放宽；对照：新
    request_id 同参数会被守卫阻断。"""
    env = wiring_env
    review = _approve(env)
    full = _insert_full_result(env)
    request_id = uuid.uuid4().hex
    first = env["release"].publish(
        env["admin_token"], env["candidate"]["id"], expected_generation=1,
        validation_id=env["validation"]["id"], review_id=review["id"],
        full_result_id=full, request_id=request_id)
    assert first["generation"] == 2
    _seed_regression(env, actor="actor-replay")
    replay = env["release"].publish(
        env["admin_token"], env["candidate"]["id"], expected_generation=1,
        validation_id=env["validation"]["id"], review_id=review["id"],
        full_result_id=full, request_id=request_id)
    assert replay["id"] == first["id"]  # 只返回原事件
    assert _count(env["accounts"],
                  "SELECT COUNT(*) FROM rule_release_events") == 1
    rows = _regression_rows(env["accounts"])
    assert len(rows) == 1 and rows[0]["status"] == "running"  # 重放零触碰
    with pytest.raises(RuntimeError, match="实验回归任务进行中"):
        env["release"].publish(
            env["admin_token"], env["candidate"]["id"], expected_generation=1,
            validation_id=env["validation"]["id"], review_id=review["id"],
            full_result_id=full, request_id=uuid.uuid4().hex)  # 新请求被阻断


# —— 第二轮验收④：rollback 未接守卫——既有行为固化（非安全声明）——

def test_rollback_stays_unwired_existing_behavior(wiring_env):
    """rollback 未接守卫属**既有策略**：回归 running + 金标闸 blocked
    时回滚仍可执行（应急通道优先）——本测试仅固化现状，**不构成回滚
    已被互斥保护的声明**。未验证/策略待定如实列出：回滚期间回归任务
    持续运行不阻断、回滚不校验金标闸、回滚是否需要独立确认流程——均
    属后续策略决定。"""
    env = wiring_env
    review = _approve(env)
    full = _insert_full_result(env)
    published = env["release"].publish(
        env["admin_token"], env["candidate"]["id"], expected_generation=1,
        validation_id=env["validation"]["id"], review_id=review["id"],
        full_result_id=full, request_id=uuid.uuid4().hex)
    assert published["generation"] == 2
    _seed_regression(env, actor="actor-rollback")
    with closing(env["accounts"]._connect()) as conn, conn:
        conn.execute("UPDATE rule_validation_control SET blocked=1,"
                     "reason='uncertain_process',updated_at=? WHERE id=1",
                     (time.time(),))
    restored = env["release"].rollback(
        env["admin_token"], "procurement", env["initial"]["id"],
        expected_generation=2, reason="应急恢复", request_id=uuid.uuid4().hex)
    assert restored["generation"] == 3
    assert restored["version_id"] == env["initial"]["id"]
    rows = _regression_rows(env["accounts"])
    assert rows[0]["status"] == "running"  # 回滚不触碰/不处置回归任务


# —— 第二轮验收①补充：串行化两方向的定向确定性覆盖 ——

def test_approve_publish_then_regression_starts_cleanly(wiring_env):
    """竞速一次只观测一个串行化顺序；「审核/发布先行」方向的**后效**
    在此定向确定性覆盖：approve 与 publish 成功后，回归 start_job 随
    后正常启动——执行守卫不残留任何阻断回归的中间态（无金标 running
    行、无回归废弃标记、control 未落闸）。「回归先行」方向由既有阻断
    用例（running/过期/未处置三路）确定性覆盖。"""
    env = wiring_env
    review = _approve(env)
    full = _insert_full_result(env)
    published = env["release"].publish(
        env["admin_token"], env["candidate"]["id"], expected_generation=1,
        validation_id=env["validation"]["id"], review_id=review["id"],
        full_result_id=full, request_id=uuid.uuid4().hex)
    assert published["generation"] == 2
    _seed_regression(env, actor="actor-after")
    rows = _regression_rows(env["accounts"])
    assert len(rows) == 1 and rows[0]["status"] == "running"  # 随后正常启动
    with closing(env["accounts"]._connect()) as conn:
        control = conn.execute("SELECT blocked,last_job_id FROM "
                               "rule_validation_control WHERE id=1").fetchone()
        gold_running = conn.execute("SELECT COUNT(*) FROM rule_validation_jobs "
                                    "WHERE status='running'").fetchone()[0]
    assert control["blocked"] == 0 and control["last_job_id"] is None
    assert gold_running == 0  # 无残留阻断回归的中间态

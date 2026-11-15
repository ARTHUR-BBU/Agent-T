"""M1 双向互斥测试：金标验证任务与实验回归任务同库互斥。

覆盖：mutex 单元四象限；validate 进程内集成（回归 running/过期/未处置
三路阻断 + 「标记先提交后拒绝」持久性证明 + 旧库迁移幂等）；真实
跨进程竞速（双向屏障，金标子进程合成 runner、回归子进程 start_job，
互斥不变量：金标成功 ⇔ 回归未启动）。全部合成/临时库。
"""
from __future__ import annotations

import hashlib
import json
import os
import site
import sqlite3
import subprocess
import sys
import sysconfig
import time
import uuid
from contextlib import closing
from pathlib import Path

import pytest

from app.services import rule_job_mutex
from app.services import rule_validation_service as rvs
from app.services.account_store import AccountStore
from app.services.rule_candidate_validation import GoldCheckResult
from app.services.rule_regression_jobs import RegressionJobRepository
from app.services.rule_snapshot import capture_rule_snapshot
from app.services.rule_submission import RuleSubmissionService
from app.services.rule_validation_service import RuleValidationService
from app.services.rule_versions import RuleVersionStore

_ROOT = Path(__file__).resolve().parents[1]
_PASSWORD = "DemoAdmin#2026"

# —— 进程内集成夹具（合成 runner）——

def _synthetic_runner(snapshot):
    return GoldCheckResult(
        category=snapshot.category,
        candidate_sha256=hashlib.sha256(snapshot.config_bytes).hexdigest(),
        input_manifest_sha256="a" * 64, suite="tests/gold.py", passed=True,
        passed_tests=3, collected_tests=3, skipped_tests=0,
        failed_test_ids=(), exit_code=0, output_sha256="b" * 64)


@pytest.fixture
def validation_env(tmp_path, monkeypatch):
    """合成账户库 + 基线 + 候选（真实提交）；金标 runner 合成。"""
    accounts = AccountStore(tmp_path / "accounts.sqlite")
    accounts.bootstrap_admin("admin", "管理员", _PASSWORD)
    token = accounts.login("admin", _PASSWORD)
    RuleValidationService(accounts)
    snapshot = capture_rule_snapshot("procurement")
    RuleVersionStore(accounts).initialize(token, "procurement", snapshot.config_bytes)
    draft = {"category": "procurement", "operation": "add",
             "item_id": "mutex_delivery", "name": "交付清单",
             "description": "检查交付清单", "reason": "明确交付范围",
             "segment": "B", "literal": "交付清单",
             "positive": "依照交付清单验收", "negative": "仅安排验收",
             "base_sha256": hashlib.sha256(snapshot.config_bytes).hexdigest()}
    candidate = RuleSubmissionService(accounts).submit(
        token, draft, expected_generation=1, request_id=uuid.uuid4().hex)
    monkeypatch.setattr(rvs, "run_gold_checks", _synthetic_runner)
    # 第七轮端到端：诊断测试需要账户库绝对路径（diagnose_gate 要求显式
    # 绝对路径，不经环境变量回退）
    return {"accounts": accounts, "token": token, "candidate": candidate,
            "db_path": tmp_path / "accounts.sqlite"}


def _seed_regression(env: dict, *, expired: bool = False) -> dict:
    """在验证库上初始化回归仓库并播种一条回归任务行。"""
    accounts = env["accounts"]
    now = time.time()
    with closing(accounts._connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        RegressionJobRepository.ensure_repository(conn)
        result = RegressionJobRepository.start_job(
            conn, candidate_id=env["candidate"]["id"],
            candidate_sha256="a" * 64, base_generation=1, recovery_generation=0,
            input_manifest_sha256="b" * 64, excluded=[], evidence={},
            actor_id="actor-reg", now=now - (2000.0 if expired else 0),
            lease_seconds=600)
        assert result["started"] is True
        return result


def _regression_rows(accounts) -> list[dict]:
    with closing(accounts._connect()) as conn:
        rows = conn.execute(
            "SELECT id,status,disposition FROM rule_regression_jobs "
            "ORDER BY started_at").fetchall()
        return [{"id": r[0], "status": r[1], "disposition": r[2]} for r in rows]


# —— validate 进程内集成（回归侧→金标侧阻断）——

def test_validate_blocked_by_running_regression(validation_env):
    """未过期回归运行中 → validate 拒绝、金标 job 未创建；回归行原样。"""
    env = validation_env
    _seed_regression(env)
    with pytest.raises(RuntimeError, match="实验回归任务进行中"):
        RuleValidationService(env["accounts"]).validate(
            env["token"], env["candidate"]["id"])
    rows = _regression_rows(env["accounts"])
    assert len(rows) == 1 and rows[0]["status"] == "running"
    with closing(env["accounts"]._connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM rule_validation_jobs"
                            ).fetchone()[0] == 0


def test_validate_expires_regression_then_rejects_after_commit(validation_env):
    """过期回归 → validate 抛「已标记废弃」——**先提交后拒绝**证明：
    异常抛出后 abandoned 行已持久化；金标 job 未创建；control 未被本
    路径触碰（回归 id 绝不入 control）。"""
    env = validation_env
    _seed_regression(env, expired=True)
    with pytest.raises(RuntimeError, match="已标记废弃"):
        RuleValidationService(env["accounts"]).validate(
            env["token"], env["candidate"]["id"])
    rows = _regression_rows(env["accounts"])
    assert rows[0]["status"] == "abandoned"  # 标记随事务提交持久化
    assert rows[0]["disposition"] is None    # 处置通道未动（工具未实现）
    with closing(env["accounts"]._connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM rule_validation_jobs"
                            ).fetchone()[0] == 0
        control = conn.execute("SELECT blocked,reason,last_job_id FROM "
                               "rule_validation_control WHERE id=1").fetchone()
        assert control[0] == 0 and control[2] is None  # 回归路径不落闸


def test_validate_blocked_by_undisposed_abandoned(validation_env):
    """未处置 abandoned → validate 持续阻断（处置工具未实现）。"""
    env = validation_env
    _seed_regression(env, expired=True)
    accounts = env["accounts"]
    with closing(accounts._connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        RegressionJobRepository.expire_stale_jobs(conn, now=time.time())
    with pytest.raises(RuntimeError, match="未处置的实验回归任务"):
        RuleValidationService(accounts).validate(env["token"],
                                                 env["candidate"]["id"])


def test_validate_migrates_missing_repository(tmp_path, monkeypatch):
    """旧库迁移：金标库无回归仓库 → ensure 幂等建库后 validate 正常
    完成（合成 runner）；仓库对象齐备。"""
    accounts = AccountStore(tmp_path / "accounts.sqlite")
    accounts.bootstrap_admin("admin", "管理员", _PASSWORD)
    token = accounts.login("admin", _PASSWORD)
    RuleValidationService(accounts)
    snapshot = capture_rule_snapshot("procurement")
    RuleVersionStore(accounts).initialize(token, "procurement",
                                          snapshot.config_bytes)
    draft = {"category": "procurement", "operation": "add",
             "item_id": "migrate_delivery", "name": "交付清单",
             "description": "检查交付清单", "reason": "明确交付范围",
             "segment": "B", "literal": "交付清单",
             "positive": "依照交付清单验收", "negative": "仅安排验收",
             "base_sha256": hashlib.sha256(snapshot.config_bytes).hexdigest()}
    candidate = RuleSubmissionService(accounts).submit(
        token, draft, expected_generation=1, request_id=uuid.uuid4().hex)
    monkeypatch.setattr(rvs, "run_gold_checks", _synthetic_runner)
    with closing(accounts._connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name="
                            "'rule_regression_jobs'").fetchone()[0] == 0
    completed = RuleValidationService(accounts).validate(token, candidate["id"])
    assert completed["passed"] is True
    with closing(accounts._connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE name="
                            "'rule_regression_jobs'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM rule_regression_jobs"
                            ).fetchone()[0] == 0  # 无阻断行


# —— mutex 单元（金标侧→回归侧阻断由仓库测试覆盖，此处补直调）——

def test_mutex_gold_expired_cleanup_direct(tmp_path):
    """gold_block_state_and_cleanup 直调：过期金标 → abandoned+落闸
    （last_job_id=金标 id）；未过期 → running 阻断；缺表/缺行 fail-
    closed（双审①）。表结构含 started_at（mutex 按其排序）。"""
    conn = sqlite3.connect(tmp_path / "gold.sqlite")
    try:
        conn.execute("CREATE TABLE rule_validation_control (id INTEGER PRIMARY KEY,"
                     "blocked INTEGER,reason TEXT,updated_at REAL,last_job_id TEXT)")
        # 复测修正：简化 fixture 补齐**真实 schema 的控制行防护触发器**
        # （缺行 fail-closed 用例需先卸触发器才能删行；不得因 fixture
        # 简化而跳过或放宽安全断言）
        conn.execute("CREATE TRIGGER validation_control_no_delete BEFORE DELETE "
                     "ON rule_validation_control"
                     " BEGIN SELECT RAISE(ABORT, 'validation control is retained'); END;")
        conn.execute("CREATE TRIGGER validation_control_no_online_reset BEFORE UPDATE "
                     "ON rule_validation_control"
                     " WHEN OLD.blocked=1 AND NEW.blocked=0"
                     " BEGIN SELECT RAISE(ABORT, 'validation control requires offline recovery'); END;")
        conn.execute("CREATE TABLE rule_validation_jobs (id TEXT PRIMARY KEY,"
                     "candidate_id TEXT,actor_id TEXT,status TEXT,started_at REAL,"
                     "lease_until REAL,result_id TEXT)")
        conn.execute("INSERT INTO rule_validation_control VALUES (1,0,'',0,NULL)")
        # codex 复测修正：显式列名与值一一对应（7 列含 result_id=NULL）
        conn.execute("INSERT INTO rule_validation_jobs (id,candidate_id,"
                     "actor_id,status,started_at,lease_until,result_id) "
                     "VALUES (?, 'c', 'actor-gold', 'running', ?, ?, NULL)",
                     ("g" * 32, 100.0, 200.0))
        conn.commit()
        blocked = rule_job_mutex.gold_block_state_and_cleanup(conn, 200.0)
        assert blocked is not None  # pyright：Optional 返回值索引前收窄
        assert blocked["kind"] == "expired_cleaned"
        assert blocked["job_id"] == "g" * 32
        assert conn.execute("SELECT blocked,reason,last_job_id FROM "
                            "rule_validation_control WHERE id=1").fetchone() \
            == (1, "expired_job", blocked["job_id"])  # 复用诊断词表已知值
        # 闸已落：即使仍有过期 running 行，先返回 control_blocked
        # （键集合精确断言——双审②：不得含 job_id/alerts 等多余键）
        again = rule_job_mutex.gold_block_state_and_cleanup(conn, 300.0)
        assert again is not None  # pyright：Optional 返回值遍历前收窄
        assert again == {"kind": "control_blocked"}
        assert set(again) == {"kind"}
        # running 分支改用**独立干净库**构造（安全复核 1：闸已落的原库
        # 改回 running 不符合安全语义——control_blocked 先于 running 判定）
        clean = sqlite3.connect(tmp_path / "gold-clean.sqlite")
        try:
            clean.execute("CREATE TABLE rule_validation_control (id INTEGER "
                          "PRIMARY KEY, blocked INTEGER, reason TEXT, "
                          "updated_at REAL, last_job_id TEXT)")
            clean.execute("CREATE TABLE rule_validation_jobs (id TEXT PRIMARY KEY,"
                          "candidate_id TEXT,actor_id TEXT,status TEXT,"
                          "started_at REAL,lease_until REAL,result_id TEXT)")
            clean.execute("INSERT INTO rule_validation_control VALUES (1,0,'',0,NULL)")
            clean.execute("INSERT INTO rule_validation_jobs (id,candidate_id,"
                          "actor_id,status,started_at,lease_until,result_id) "
                          "VALUES (?, 'c', 'actor-gold', 'running', ?, ?, NULL)",
                          ("g" * 32, 100.0, 9999.0))
            clean.commit()
            running = rule_job_mutex.gold_block_state_and_cleanup(clean, 200.0)
            assert running == {"kind": "running", "job_id": "g" * 32}
            assert clean.execute("SELECT blocked FROM rule_validation_control "
                                 "WHERE id=1").fetchone()[0] == 0  # running 分支不落闸
        finally:
            clean.close()
        # fail-closed：闸行缺失（双审①：缺行不得视为安全）
        conn.execute("DROP TRIGGER validation_control_no_delete")
        conn.execute("DELETE FROM rule_validation_control WHERE id=1")
        with pytest.raises(RuntimeError, match="控制行缺失"):
            rule_job_mutex.gold_block_state_and_cleanup(conn, 200.0)
    finally:
        conn.close()


# —— 独立复审端到端：金标过期落闸 → 只读诊断回显已知原因 ——

def test_gold_expired_gate_diagnosed_with_known_reason(validation_env):
    """过期金标 → 回归 start 同事务清理并落闸（reason='expired_job'——
    复用诊断词表既有已知值，不再显示「未知原因」）→ diagnose_gate 只读
    诊断：reason_known=True、事故 job 简报指向该金标行（abandoned）；
    未认证读法限制原样保留（相对路径拒绝、只读标志、边界文案、不回显
    token）。"""
    from app.services.rule_validation_diagnosis import diagnose_gate
    env = validation_env
    accounts = env["accounts"]
    gold_id = "g" * 32
    # 金标表 actor_id 外键引用 account_users（accounts._connect 开启
    # 外键强制）——须用管理员真实 user id，合成 actor 不可用
    with closing(accounts._connect()) as conn:
        actor_id = conn.execute(
            "SELECT id FROM account_users WHERE username='admin'").fetchone()[0]
    now = time.time()
    with closing(accounts._connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        # 回归仓库表尚不存在（validate 未跑过）——同事务幂等初始化；
        # start_job 的金标侧检查依赖仓库成对存在
        RegressionJobRepository.ensure_repository(conn)
        # 状态机只放行 running 新行：带过期租约的 running 直插合法
        conn.execute(
            "INSERT INTO rule_validation_jobs (id,candidate_id,actor_id,"
            "status,started_at,lease_until) VALUES (?,?,?,'running',?,?)",
            (gold_id, env["candidate"]["id"], actor_id, now - 3600.0,
             now - 3000.0))
        result = RegressionJobRepository.start_job(
            conn, candidate_id="r" * 8, candidate_sha256="a" * 64,
            base_generation=1, recovery_generation=0,
            input_manifest_sha256="b" * 64, excluded=[], evidence={},
            actor_id="actor-reg", now=now, lease_seconds=600)
        assert result["started"] is False
        assert result["outcome"] == "gold_expired_blocked"
    # 提交后（诊断自建只读连接）：已知原因回显 + 事故 job 简报
    report = diagnose_gate(env["db_path"])
    gate = report["gate"]["control"]
    assert gate is not None and gate["blocked"] is True
    assert gate["reason"] == "expired_job" and gate["reason_known"] is True
    assert gate["last_job_id"] == gold_id
    incident = report["incident_job"]
    assert incident is not None and incident["exists"] is True
    assert incident["id"] == gold_id and incident["status"] == "abandoned"
    # 未认证读法限制原样：相对路径拒绝；只读标志 + 边界文案 + 不回显 token
    with pytest.raises(ValueError, match="绝对路径"):
        diagnose_gate(Path("accounts.sqlite"))
    assert report["read_only"] is True and report["boundaries"]
    assert env["token"] not in json.dumps(report, ensure_ascii=False)


# —— 真实跨进程竞速（双向屏障；金标子进程合成 runner）——

_RACE_GOLD_TEMPLATE = """
import json, sys, time
from pathlib import Path
sys.path.insert(0, r"{root}")
from app.services import rule_validation_service as rvs
from app.services.rule_candidate_validation import GoldCheckResult


def _runner(snapshot):
    return GoldCheckResult(
        category=snapshot.category,
        candidate_sha256=hashlib.sha256(snapshot.config_bytes).hexdigest(),
        input_manifest_sha256="a" * 64, suite="tests/gold.py", passed=True,
        passed_tests=3, collected_tests=3, skipped_tests=0,
        failed_test_ids=(), exit_code=0, output_sha256="b" * 64)


import hashlib
rvs.run_gold_checks = _runner
from app.services.account_store import AccountStore
from app.services.rule_validation_service import RuleValidationService
ready = Path(sys.argv[1]); go = Path(sys.argv[2]); out = Path(sys.argv[3])
db = Path(sys.argv[4]); token = sys.argv[5]; candidate_id = sys.argv[6]
regression_out = Path(sys.argv[7])
accounts = AccountStore(db)
ready.write_text("gold-ready", encoding="utf-8")
deadline = time.time() + 60
while not go.exists():
    if time.time() > deadline:
        raise SystemExit("go never arrived")
    time.sleep(0.02)


def _waiter(snapshot):
    # 时序确定性：金标合成 runner 等待回归方尝试落盘后才完成——
    # 杜绝「金标先完成 → 回归未见运行行 → 误启动」的假互斥
    deadline = time.time() + 60
    while not regression_out.exists():
        if time.time() > deadline:
            raise SystemExit("regression outcome never arrived")
        time.sleep(0.02)
    return _runner(snapshot)


rvs.run_gold_checks = _waiter
try:
    RuleValidationService(accounts).validate(token, candidate_id)
    result = {{"outcome": "gold_success"}}
except Exception as exc:
    result = {{"outcome": "gold_error", "type": type(exc).__name__,
              "message": str(exc)[:200]}}
out.write_text(json.dumps(result), encoding="utf-8")
"""

_RACE_REGRESSION_TEMPLATE = """
import json, sqlite3, sys, time
from pathlib import Path
sys.path.insert(0, r"{root}")
from app.services.rule_regression_jobs import (
    RegressionJobBusy, RegressionJobRepository)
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
conn.execute("BEGIN IMMEDIATE")
try:
    result = RegressionJobRepository.start_job(
        conn, candidate_id="c" * 8, candidate_sha256="a" * 64,
        base_generation=1, recovery_generation=0,
        input_manifest_sha256="b" * 64, excluded=[], evidence={{}},
        actor_id="actor-race", now=time.time(), lease_seconds=600)
    conn.commit()
    outcome = "regression_started" if result["started"] else result["outcome"]
except RegressionJobBusy as exc:
    conn.rollback()
    outcome = "busy"
out.write_text(json.dumps({{"outcome": outcome}}), encoding="utf-8")
"""


@pytest.mark.skipif(os.name != "nt", reason="跨进程竞速在 Windows 实测")
def test_real_cross_process_bidirectional_mutex(tmp_path, monkeypatch):
    """真实并发跨进程（双向屏障）：金标子进程（合成 runner）与回归子
    进程（start_job）同库竞速 → 互斥不变量「金标成功 ⇔ 回归未启动；
    回归启动 ⇔ 金标被拒」；败者得到 busy/阻断；超时与 finally
    kill+wait 清理。"""
    import hashlib as _hashlib
    monkeypatch.setenv("RULE_VALIDATION_GATE_LOCK", "")  # 默认关闭
    db_path = tmp_path / "race.sqlite"
    accounts = AccountStore(db_path)
    accounts.bootstrap_admin("admin", "管理员", _PASSWORD)
    token = accounts.login("admin", _PASSWORD)
    RuleValidationService(accounts)
    snapshot = capture_rule_snapshot("procurement")
    RuleVersionStore(accounts).initialize(token, "procurement",
                                          snapshot.config_bytes)
    draft = {"category": "procurement", "operation": "add",
             "item_id": "race_mutex_delivery", "name": "交付清单",
             "description": "检查交付清单", "reason": "明确交付范围",
             "segment": "B", "literal": "交付清单",
             "positive": "依照交付清单验收", "negative": "仅安排验收",
             "base_sha256": _hashlib.sha256(snapshot.config_bytes).hexdigest()}
    candidate = RuleSubmissionService(accounts).submit(
        token, draft, expected_generation=1, request_id=uuid.uuid4().hex)
    with closing(accounts._connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        RegressionJobRepository.ensure_repository(conn)

    env = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "WINDIR",
                                            "COMSPEC", "PATHEXT", "TEMP",
                                            "TMP", "APPDATA")
           if key in os.environ}
    # 与既有 gold runner 同口径（凭据白名单保持不变）：显式把 site
    # 路径拼进 PYTHONPATH——PYTHONNOUSERSITE=1 下本机 PyYAML 位于
    # user site，经 site.getusersitepackages() 直接定位
    package_paths = {sysconfig.get_path("purelib"),
                     sysconfig.get_path("platlib"),
                     site.getusersitepackages()}
    import_paths = [str(_ROOT)] + sorted(str(p) for p in package_paths
                                         if p and Path(p).is_dir())
    env.update(PYTHONPATH=os.pathsep.join(import_paths), PYTHONUTF8="1",
               PYTHONNOUSERSITE="1",
               STORE_DB_PATH=str(tmp_path / "reviews.sqlite"),
               PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    for name in list(env):
        if "API_KEY" in name.upper() or "BASIC_AUTH" in name.upper():
            env.pop(name)
    scripts = {}
    for name, template in (("race_gold.py", _RACE_GOLD_TEMPLATE),
                           ("race_regression.py", _RACE_REGRESSION_TEMPLATE)):
        path = tmp_path / name
        path.write_text(template.format(root=str(_ROOT)), encoding="utf-8")
        scripts[name] = path

    readies = [tmp_path / "gold-ready.signal", tmp_path / "regression-ready.signal"]
    go = tmp_path / "go.signal"
    procs = []
    outputs = [tmp_path / "gold-out.json", tmp_path / "regression-out.json"]
    labels = ["gold", "regression"]
    err_logs = [tmp_path / "gold-stderr.log", tmp_path / "regression-stderr.log"]
    out_logs = [tmp_path / "gold-stdout.log", tmp_path / "regression-stdout.log"]

    def _log_tail(path: Path, limit: int = 600) -> str:
        try:
            return path.read_text(encoding="utf-8", errors="replace")[-limit:]
        except OSError:
            return "<日志不可读>"

    try:
        specs = [(scripts["race_gold.py"],
                  [str(readies[0]), str(go), str(outputs[0]), str(db_path),
                   token, candidate["id"], str(outputs[1])]),
                 (scripts["race_regression.py"],
                  [str(readies[1]), str(go), str(outputs[1]), str(db_path)])]
        log_handles = []
        for (script, args), err_log, out_log in zip(specs, err_logs, out_logs):
            out_handle = out_log.open("w", encoding="utf-8")
            err_handle = err_log.open("w", encoding="utf-8")
            log_handles += [out_handle, err_handle]
            procs.append(subprocess.Popen(
                [sys.executable, str(script), *args], cwd=str(_ROOT),
                env=env, stdout=out_handle, stderr=err_handle))
        for handle in log_handles:
            handle.close()

        def _premature_exit(index: int) -> str | None:
            """启动期任一子进程退出且未产出结果文件 → 立即返回退出码与
            限长 stderr/stdout 尾部（不再空等 60 秒）。"""
            proc = procs[index]
            if proc.poll() is None or outputs[index].exists():
                return None
            return (f"子进程 {labels[index]} 提前退出"
                    f"（code={proc.returncode}）；stderr 尾部：\n"
                    f"{_log_tail(err_logs[index])}\nstdout 尾部：\n"
                    f"{_log_tail(out_logs[index])}")

        # 双向屏障①：两子进程各自就位（任何提前退出立即报告）
        deadline = time.time() + 60
        while not all(ready.exists() for ready in readies):
            for index, proc in enumerate(procs):
                problem = _premature_exit(index)
                if problem is not None:
                    pytest.fail(problem)
            if time.time() > deadline:
                pytest.fail("子进程未在 60 秒内就绪；尾部：\n"
                            + "\n".join(_log_tail(log) for log in err_logs))
            time.sleep(0.02)
        # 屏障②：同时放行 → 真实竞速（等待期同样对提前退出即报）
        go.write_text("go", encoding="utf-8")
        deadline = time.time() + 90
        while any(proc.poll() is None for proc in procs):
            for index, proc in enumerate(procs):
                problem = _premature_exit(index)
                if problem is not None:
                    pytest.fail(problem)
            if time.time() > deadline:
                pytest.fail("子进程未在 90 秒内完成")
            time.sleep(0.05)
        results = [json.loads(out.read_text(encoding="utf-8")) for out in outputs]
    finally:
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass

    gold_out, regression_out = results
    gold_won = gold_out["outcome"] == "gold_success"
    regression_won = regression_out["outcome"] == "regression_started"
    # 互斥不变量：不同时成功/启动
    assert not (gold_won and regression_won), \
        f"互斥被破坏：{gold_out} / {regression_out}"
    assert gold_won or regression_won, f"双方均未启动：{gold_out} / {regression_out}"
    # 败者得到阻断信号
    if gold_won:
        assert regression_out["outcome"] == "busy", regression_out
    else:
        assert gold_out["outcome"] == "gold_error", gold_out
        assert "回归" in gold_out["message"], gold_out
    # 库内不变量：恰一个运行/完成域 winner，且败者无行
    with closing(AccountStore(db_path)._connect()) as conn:
        gold_rows = conn.execute(
            "SELECT status FROM rule_validation_jobs").fetchall()
        regression_rows = conn.execute(
            "SELECT status FROM rule_regression_jobs").fetchall()
    if gold_won:
        assert [row[0] for row in gold_rows] == ["completed"]
        assert regression_rows == []
    else:
        assert gold_rows == []
        assert [row[0] for row in regression_rows] == ["running"]


# —— 双审②：validate 鉴权先于回归状态处理（撤销/无权不得触发标记）——

def test_validate_unauthorized_cannot_mutate_regression(validation_env):
    """无效令牌 → 鉴权先行拒绝；过期回归行**保持 running**（过期标记
    未被无权调用触发）；仓库表未被创建（迁移也位于鉴权之后）。"""
    env = validation_env
    _seed_regression(env, expired=True)
    with closing(env["accounts"]._connect()) as conn:
        repo_existed = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name="
            "'rule_regression_jobs'").fetchone()[0]
    with pytest.raises(Exception):  # AuthenticationError（鉴权先行）
        RuleValidationService(env["accounts"]).validate(
            "invalid-token-" + "x" * 16, env["candidate"]["id"])
    rows = _regression_rows(env["accounts"])
    assert rows[0]["status"] == "running", "无权调用不得触发过期标记"
    with closing(env["accounts"]._connect()) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name="
            "'rule_regression_jobs'").fetchone()[0] == repo_existed


def test_validate_wrong_user_cannot_mutate_regression(validation_env):
    """双审②修正：复用管理员建**无权普通用户**（走完临时密码改密流
    程，得到真实登录态）→ 对管理员候选发起 validate → 权限拒绝；
    过期回归行保持 running、仓库表不被初始化（鉴权/权限先于状态处理
    的直接证明）。"""
    env = validation_env
    _seed_regression(env, expired=True)
    with closing(env["accounts"]._connect()) as conn:
        repo_existed = conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name="
            "'rule_regression_jobs'").fetchone()[0]
    # 管理员创建无权普通用户；临时密码改密后获得正常登录态
    env["accounts"].create_user(env["token"], "second-user", "普通用户",
                                _PASSWORD + "x", "user")
    other_token = env["accounts"].login("second-user", _PASSWORD + "x")
    env["accounts"].change_password(other_token, _PASSWORD + "x",
                                    _PASSWORD + "y")
    # 账户 API 语义核对（account_store.change_password）改密即撤销该
    # 用户全部旧会话——须重新 login 取得新 session 再断言权限分支
    other_token = env["accounts"].login("second-user", _PASSWORD + "y")
    # 候选由管理员提交：普通用户触发权限分支（先于回归状态处理）
    from app.services.account_store import AuthorizationError
    with pytest.raises(AuthorizationError, match="无权"):
        RuleValidationService(env["accounts"]).validate(
            other_token, env["candidate"]["id"])
    rows = _regression_rows(env["accounts"])
    assert rows[0]["status"] == "running", "无权调用不得触发过期标记"
    with closing(env["accounts"]._connect()) as conn:
        assert conn.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE name="
            "'rule_regression_jobs'").fetchone()[0] == repo_existed


# —— 双审③：初始化 → 迁移保留未处置 abandoned + 坏库反例 ——

def _build_migration_sources(tmp_path: Path) -> tuple[Path, Path]:
    """合成账户库（含仓库与一条**未处置 abandoned** 行）+ 合同库
    （真实 reviews 表与一条有效记录）。"""
    from app.services.rule_release import RuleReleaseService
    account_db = tmp_path / "accounts.sqlite"
    review_db = tmp_path / "reviews.sqlite"
    accounts = AccountStore(account_db)
    accounts.bootstrap_admin("admin", "管理员", _PASSWORD)
    RuleValidationService(accounts)
    RuleReleaseService(accounts)
    with closing(accounts._connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        RegressionJobRepository.ensure_repository(conn)
        RegressionJobRepository.start_job(
            conn, candidate_id="c" * 8, candidate_sha256="a" * 64,
            base_generation=1, recovery_generation=0,
            input_manifest_sha256="b" * 64, excluded=[], evidence={},
            actor_id="actor-mig", now=1.0, lease_seconds=600)
        RegressionJobRepository.expire_stale_jobs(conn, now=1.0 + 600.0 + 1)
    # 参考库生成同时初始化 review 源库（复用迁移工具内部装配）
    from app.services.account_review_migration import _reference
    _reference(account_db, review_db, tmp_path)
    with closing(sqlite3.connect(review_db)) as conn, conn:
        conn.execute("INSERT INTO reviews (id,created_at,data) VALUES (?,?,?)",
                     ("rev" * 8, 1.0, json.dumps({"id": "rev" * 8,
                                                  "status": "done"})))
    return account_db, review_db


def test_migration_preserves_pending_disposal(tmp_path):
    """初始化 → 巡检报告 pending=1 → 迁移副本**完整保留**未处置
    abandoned 行（迁移不等于处置，disposition 仍空）。"""
    from app.services.account_review_migration import (
        _DATABASE_FILENAME, create_migrated_copy)
    from app.services.migration_inspection import inspect_migration_sources
    account_db, review_db = _build_migration_sources(tmp_path)
    inspection = inspect_migration_sources(account_db, review_db)
    assert inspection["account"]["pending_disposal_regression_jobs"] == 1
    assert inspection["account"]["running_regression_jobs"] == 0
    target = tmp_path / "migrated"
    report = create_migrated_copy(account_db, review_db, target,
                                  maintenance_confirmed=True)
    assert report["created"] is True
    with closing(sqlite3.connect(target / _DATABASE_FILENAME)) as conn:
        rows = conn.execute(
            "SELECT status,disposition FROM rule_regression_jobs").fetchall()
    assert rows == [("abandoned", None)]  # pending 完整延续，处置字段仍空


@pytest.mark.parametrize("corruption,match", [
    ("drop-marker-table", "恰缺其一"),
    ("delete-marker-row", "标记行缺失"),
    ("seed-running-job", "进行中的实验回归任务"),
])
def test_migration_rejects_corrupt_regression_repository(
        tmp_path, corruption, match):
    """反例三路：仓库恰缺一表 / 标记行缺失 / 存在运行中回归任务——
    create_migrated_copy 一律拒绝且**不产出目标目录**（坏库不得复制
    并报告成功）。"""
    import shutil
    from app.services.account_review_migration import create_migrated_copy
    account_db, review_db = _build_migration_sources(tmp_path)
    work = tmp_path / f"corrupt-{corruption}"
    work.mkdir()
    account_copy = work / "accounts.sqlite"
    review_copy = work / "reviews.sqlite"
    shutil.copy(account_db, account_copy)
    shutil.copy(review_db, review_copy)
    conn = sqlite3.connect(account_copy)
    conn.row_factory = sqlite3.Row
    if corruption == "drop-marker-table":
        conn.execute("DROP TABLE rule_regression_jobs_marker")
    elif corruption == "delete-marker-row":
        # 只制造「标记行缺失」这一种损坏：删除保护触发器后必须**逐字
        # 原文重建**——否则 _check_schema 会先拒绝缺失触发器，测不到
        # 目标拒绝路径。sqlite_master 存储的 sql 已剥离 IF NOT EXISTS，
        # 按原文重建后存储形式应与原文一致（确认重建成功再继续）。
        marker_trig = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='trigger' "
            "AND name='regression_job_marker_no_delete'").fetchone()
        assert marker_trig is not None and marker_trig[0], (
            "fixture 缺少标记表保护触发器，无法构造目标损坏")
        original_trigger_sql = marker_trig[0]
        conn.execute("DROP TRIGGER regression_job_marker_no_delete")
        conn.execute("DELETE FROM rule_regression_jobs_marker WHERE id=1")
        conn.execute(original_trigger_sql)
        rebuilt = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='trigger' "
            "AND name='regression_job_marker_no_delete'").fetchone()
        assert rebuilt is not None and rebuilt[0], "触发器重建失败"
        assert " ".join(rebuilt[0].split()) == " ".join(
            original_trigger_sql.split()), "重建后触发器定义与原文不一致"
    else:
        # 双审修正：使用合规 64 位摘要（SQL 内 'a'*64 是算术表达式会
        # 得 0 再触发 CHECK——须以参数绑定传入）；迁移拒绝原因精确断言
        conn.execute(
            "INSERT INTO rule_regression_jobs (id,candidate_id,candidate_sha256,"
            "base_generation,recovery_generation,input_manifest_sha256,"
            "excluded_json,evidence_json,result_evidence_json,actor_id,status,"
            "started_at,lease_until) VALUES (?,?,?,1,0,?,'[]','{}',"
            "NULL,'actor-bad','running',1.0,9999.0)",
            ("b" * 32, "c" * 8, "a" * 64, "b" * 64))
    conn.commit()
    conn.close()
    target = work / "migrated"
    with pytest.raises(ValueError, match=match):
        create_migrated_copy(account_copy, review_copy, target,
                             maintenance_confirmed=True)
    assert not target.exists(), "坏库不得产出迁移目录"

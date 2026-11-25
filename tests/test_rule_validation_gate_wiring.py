"""gate_lock 接入 RuleValidationService.validate 的试验开关测试。

开关 RULE_VALIDATION_GATE_LOCK：默认关闭（原行为零变化）；开启时 validate
以账户库实体为域持有跨进程闸锁，贯穿启动事务、金标 runner、收尾事务与
异常收尾；GateLockBusy/平台拒绝时 job 未创建、槽位正常归还；finally 中
闸锁释放自身失败也不能跳过槽位归还。成功路径统一断言返回值、审计
（account_audit validate_rule_candidate）、job/result 行一致。真实独立
进程同库竞争用例使用**合成可控 runner**（父进程控制持锁、时序确定，
**不执行真实金标**；真实金标路径由现有 rule 域套件覆盖）；全部
合成数据与临时库。
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from app.services import rule_validation_service
from app.services.account_store import AccountStore
from app.services.gate_lock import GateLockBusy, GateLockPlatformUnsupported, acquire_gate_lock
from app.services.rule_candidate_validation import GoldCheckResult
from app.services.rule_snapshot import capture_rule_snapshot
from app.services.rule_submission import RuleSubmissionService
from app.services.rule_validation_service import RuleValidationService
from app.services.rule_versions import RuleVersionStore

_ROOT = Path(__file__).resolve().parents[1]
_PASSWORD = "DemoAdmin#2026"

# codex 回归修复 2026-11-15：真实取锁的用例在非 Windows 清晰 skip
# （gate_lock 为 Windows 专用；默认关闭路径测试不取锁、保持全平台覆盖）
_WINDOWS_ONLY = pytest.mark.skipif(os.name != "nt",
                                   reason="跨进程闸锁为 Windows 专用（真实 Linux 未验收）")


def _runner(snapshot):
    return GoldCheckResult(category=snapshot.category,
                           candidate_sha256=hashlib.sha256(snapshot.config_bytes).hexdigest(),
                           input_manifest_sha256="a" * 64, suite="tests/gold.py", passed=True,
                           passed_tests=3, collected_tests=3, skipped_tests=0, failed_test_ids=(),
                           exit_code=0, output_sha256="b" * 64)


@pytest.fixture
def wiring_env(tmp_path, monkeypatch):
    """合成账户库 + 基线 + 候选（真实提交）；金标 runner 合成。"""
    accounts = AccountStore(tmp_path / "accounts.sqlite")
    accounts.bootstrap_admin("admin", "管理员", _PASSWORD)
    token = accounts.login("admin", _PASSWORD)
    RuleValidationService(accounts)
    snapshot = capture_rule_snapshot("procurement")
    RuleVersionStore(accounts).initialize(token, "procurement", snapshot.config_bytes)
    draft = {"category": "procurement", "operation": "add", "item_id": "wiring_delivery",
             "name": "样例交付条款", "description": "检查样例交付条款", "reason": "明确交付范围",
             "segment": "B", "literal": "样例交付条款", "positive": "依照样例交付条款验收",
             "negative": "仅安排验收",
             "base_sha256": hashlib.sha256(snapshot.config_bytes).hexdigest()}
    candidate = RuleSubmissionService(accounts).submit(token, draft, expected_generation=1,
                                                       request_id=uuid.uuid4().hex)
    monkeypatch.setattr(rule_validation_service, "run_gold_checks", _runner)
    return {"accounts": accounts, "token": token, "candidate": candidate}


def _set_gate(monkeypatch, enabled):
    if enabled:
        monkeypatch.setenv("RULE_VALIDATION_GATE_LOCK", "1")
    else:
        monkeypatch.delenv("RULE_VALIDATION_GATE_LOCK", raising=False)


# 成功路径返回 dict 的元数据键（其余键应与 results.result_json 逐键一致）；
# codex 实测修正：candidate_sha256 不排除——result_json 是 asdict(result)，
# 本身含该字段，必须参与逐键比较（值另与 result 行同名列显式核对）
_META_KEYS = {"id", "candidate_id", "base_generation", "actor_id", "created_at"}


def _assert_success_consistent(accounts, completed, candidate_id):
    """codex 回归修复 2026-11-15：成功路径统一断言——返回值非空、
    审计（account_audit validate_rule_candidate）、job/result 行与返回值
    一致（默认关闭与开启路径均调用）。"""
    assert completed["id"] and completed["candidate_id"] == candidate_id
    with sqlite3.connect(accounts.path) as conn:
        conn.row_factory = sqlite3.Row
        result_row = conn.execute("SELECT * FROM rule_validation_results WHERE id=?",
                                  (completed["id"],)).fetchone()
        job_row = conn.execute("SELECT * FROM rule_validation_jobs WHERE result_id=?",
                               (completed["id"],)).fetchone()
        audit_count = conn.execute(
            "SELECT COUNT(*) FROM account_audit WHERE action='validate_rule_candidate' "
            "AND target_id=? AND actor_id=?",
            (candidate_id, completed["actor_id"])).fetchone()[0]
    assert result_row is not None, "结果行缺失（_audit/completed 回归的检测点）"
    assert job_row is not None and job_row["status"] == "completed"
    assert job_row["candidate_id"] == candidate_id
    assert result_row["candidate_id"] == candidate_id
    assert result_row["candidate_sha256"] == completed["candidate_sha256"]
    assert result_row["base_generation"] == completed["base_generation"]
    assert result_row["actor_id"] == completed["actor_id"]
    assert result_row["created_at"] == completed["created_at"]
    # codex 2026-11-15：比较侧经 JSON 序列化反序列化归一化——
    # asdict 保留 tuple（如 failed_test_ids），result_json 里是 list，
    # 直接比较会因 tuple != list 误报
    assert json.loads(result_row["result_json"]) == json.loads(json.dumps(
        {key: value for key, value in completed.items() if key not in _META_KEYS}))
    assert audit_count >= 1, "缺少 validate_rule_candidate 审计行"


def test_default_off_never_acquires_gate(wiring_env, monkeypatch):
    """开关缺失（默认）：validate 不取闸锁，行为零变化（返回/审计/job
    /result 一致）。显式清除 RULE_VALIDATION_GATE_LOCK，不受外部环境
    残留影响。"""
    accounts = wiring_env["accounts"]
    _set_gate(monkeypatch, False)
    monkeypatch.setattr(rule_validation_service, "acquire_gate_lock",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("默认路径不应取闸锁")))
    completed = RuleValidationService(accounts).validate(wiring_env["token"],
                                                         wiring_env["candidate"]["id"])
    assert completed["passed"] is True
    _assert_success_consistent(accounts, completed, wiring_env["candidate"]["id"])


@_WINDOWS_ONLY
def test_gate_busy_while_held_blocks_validate_with_no_job(wiring_env, monkeypatch):
    """开启开关：他进程（本进程模拟）持锁 → validate 抛 GateLockBusy、
    job 未创建、槽位不泄漏（释放后可正常再验证，返回/审计/job/result
    一致）。"""
    accounts = wiring_env["accounts"]
    _set_gate(monkeypatch, True)
    hold = acquire_gate_lock(accounts.path, timeout_seconds=5.0)
    hold.__enter__()
    try:
        with pytest.raises(GateLockBusy):
            RuleValidationService(accounts).validate(wiring_env["token"],
                                                     wiring_env["candidate"]["id"])
        with sqlite3.connect(accounts.path) as conn:
            assert conn.execute("SELECT COUNT(*) FROM rule_validation_jobs").fetchone()[0] == 0
    finally:
        hold.__exit__(None, None, None)
    # 槽位已归还：释放持锁后正常验证
    completed = RuleValidationService(accounts).validate(wiring_env["token"],
                                                         wiring_env["candidate"]["id"])
    assert completed["passed"] is True
    _assert_success_consistent(accounts, completed, wiring_env["candidate"]["id"])


@_WINDOWS_ONLY
def test_runner_exception_releases_gate_and_marks_failed(wiring_env, monkeypatch):
    """runner 异常：闸锁安全释放（立即可再获取）、任务置 failed。"""
    accounts = wiring_env["accounts"]
    _set_gate(monkeypatch, True)
    monkeypatch.setattr(rule_validation_service, "run_gold_checks",
                        lambda snapshot: (_ for _ in ()).throw(RuntimeError("runner boom")))
    with pytest.raises(RuntimeError, match="runner boom"):
        RuleValidationService(accounts).validate(wiring_env["token"],
                                                 wiring_env["candidate"]["id"])
    # 闸锁已释放（强杀/异常路径 OS 释放 + 上下文显式解锁）
    with acquire_gate_lock(accounts.path, timeout_seconds=5.0):
        pass
    with sqlite3.connect(accounts.path) as conn:
        assert conn.execute("SELECT status FROM rule_validation_jobs WHERE candidate_id=? "
                            "ORDER BY rowid DESC LIMIT 1",
                            (wiring_env["candidate"]["id"],)).fetchone()[0] == "failed"


def test_platform_unsupported_rejects_explicitly(wiring_env, monkeypatch):
    """非 Windows 开启 → GateLockPlatformUnsupported 明确拒绝（job 未创建）。"""
    accounts = wiring_env["accounts"]
    _set_gate(monkeypatch, True)

    def unsupported(*args, **kwargs):
        raise GateLockPlatformUnsupported("当前平台尚不支持跨进程闸锁")

    monkeypatch.setattr(rule_validation_service, "acquire_gate_lock", unsupported)
    with pytest.raises(GateLockPlatformUnsupported):
        RuleValidationService(accounts).validate(wiring_env["token"],
                                                 wiring_env["candidate"]["id"])
    with sqlite3.connect(accounts.path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM rule_validation_jobs").fetchone()[0] == 0


@_WINDOWS_ONLY
def test_domain_separation_other_db_lock_does_not_block(wiring_env, monkeypatch, tmp_path):
    """域分离：持**另一库**的闸锁不影响本库 validate（锁域按文件实体）。"""
    accounts = wiring_env["accounts"]
    _set_gate(monkeypatch, True)
    other_db = tmp_path / "other.sqlite"
    AccountStore(other_db).bootstrap_admin("decoy", "干扰", _PASSWORD)
    with acquire_gate_lock(other_db, timeout_seconds=5.0):
        completed = RuleValidationService(accounts).validate(wiring_env["token"],
                                                             wiring_env["candidate"]["id"])
        assert completed["passed"] is True
        _assert_success_consistent(accounts, completed, wiring_env["candidate"]["id"])


# 竞争子进程脚本（codex 2026-11-15：时序确定性不再依赖金标耗时）：
# 登录 → 打补丁的可控 runner（进入后写 in_runner 通知父进程，轮询
# release_runner 受父进程控制维持持锁，等待有界 120 秒）→ 写 ready →
# 等 go → validate → 写结果。dict 大括号必须转义为 {{ }}（.format）。
_CHILD_RACE_TEMPLATE = """
import hashlib, json, sys, time
from pathlib import Path
sys.path.insert(0, r"{root}")
from app.services.account_store import AccountStore
from app.services import rule_validation_service as srv
from app.services.rule_candidate_validation import GoldCheckResult
db = Path(sys.argv[1]); out = Path(sys.argv[2])
ready = Path(sys.argv[4]); go = Path(sys.argv[5])
in_runner = Path(sys.argv[6]); release_runner = Path(sys.argv[7])

def _controlled_runner(snapshot):
    in_runner.write_text("in", encoding="utf-8")
    deadline = time.time() + 120
    while not release_runner.exists():
        if time.time() > deadline:
            raise SystemExit("release signal never arrived")
        time.sleep(0.05)
    return GoldCheckResult(category=snapshot.category,
                           candidate_sha256=hashlib.sha256(snapshot.config_bytes).hexdigest(),
                           input_manifest_sha256="a" * 64, suite="tests/gold.py", passed=True,
                           passed_tests=3, collected_tests=3, skipped_tests=0,
                           failed_test_ids=(), exit_code=0, output_sha256="b" * 64)

srv.run_gold_checks = _controlled_runner
accounts = AccountStore(db)
token = accounts.login("admin", "DemoAdmin#2026")
ready.write_text("ready", encoding="utf-8")
deadline = time.time() + 120
while not go.exists():
    if time.time() > deadline:
        raise SystemExit("go signal never arrived")
    time.sleep(0.05)
try:
    completed = srv.RuleValidationService(accounts).validate(token, sys.argv[3])
    result = {{"outcome": "success", "passed": bool(completed.get("passed"))}}
except Exception as exc:
    name = type(exc).__name__
    result = {{"outcome": "busy" if name == "GateLockBusy" else "error", "error": name}}
out.write_text(json.dumps(result), encoding="utf-8")
"""


@_WINDOWS_ONLY
def test_real_two_process_same_db_competition(tmp_path, monkeypatch):
    """真实独立进程同库竞争（**父进程控制持锁，时序确定**）：
    ① 握手屏障放行两子进程同时进入 validate；② 胜者经可控 runner 写
    in_runner 通知父进程「已持锁进入金标段」，受父进程控制**持续持锁**；
    ③ 父进程等竞争方**退出并校验退出码**、确认其结果确实为 busy（即
    竞争方已真实触发 10 秒闸锁超时拒绝）**之后**才写 release_runner
    放行胜者（避免仅等结果文件 exists 的半写竞态）；④ 双方结束后
    恰好一成一 busy（busy 者未创建 job），父进程可获取闸锁（正常释放）。
    所有等待有界、spawn 失败与 finally 均无条件 kill+wait，不残留进程。
    注意：本用例 runner 为**合成可控**（时序确定性）；真实金标路径的
    validate 成功入库由现有 rule 域套件覆盖（见交接文档覆盖范围说明）。
    开关关闭时不会出现 busy。"""
    account_db = tmp_path / "accounts.sqlite"
    accounts = AccountStore(account_db)
    accounts.bootstrap_admin("admin", "管理员", _PASSWORD)
    token = accounts.login("admin", _PASSWORD)
    RuleValidationService(accounts)
    snapshot = capture_rule_snapshot("procurement")
    RuleVersionStore(accounts).initialize(token, "procurement", snapshot.config_bytes)
    draft = {"category": "procurement", "operation": "add", "item_id": "race_delivery",
             "name": "样例交付条款", "description": "检查样例交付条款", "reason": "明确交付范围",
             "segment": "B", "literal": "样例交付条款", "positive": "依照样例交付条款验收",
             "negative": "仅安排验收",
             "base_sha256": hashlib.sha256(snapshot.config_bytes).hexdigest()}
    candidate = RuleSubmissionService(accounts).submit(token, draft, expected_generation=1,
                                                       request_id=uuid.uuid4().hex)
    child = tmp_path / "child_race_validate.py"
    child.write_text(_CHILD_RACE_TEMPLATE.format(root=str(_ROOT)), encoding="utf-8")
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC",
                                      "PATHEXT", "TEMP", "TMP", "APPDATA",
                                      "LOCALAPPDATA", "USERPROFILE") if k in os.environ}
    env.update(ACCOUNT_DB_PATH=str(account_db), STORE_DB_PATH=str(tmp_path / "reviews.sqlite"),
               RULE_VALIDATION_GATE_LOCK="1", PYTHONIOENCODING="utf-8")
    for name in list(env):
        if "API_KEY" in name.upper() or "BASIC_AUTH" in name.upper():
            env.pop(name)
    readies = [tmp_path / "ready1.signal", tmp_path / "ready2.signal"]
    in_runners = [tmp_path / "in_runner1.signal", tmp_path / "in_runner2.signal"]
    releases = [tmp_path / "release_runner1.signal", tmp_path / "release_runner2.signal"]
    go = tmp_path / "go.signal"
    procs, outs = [], []
    try:
        for index in range(2):
            out = tmp_path / f"out{index + 1}.json"
            outs.append(out)
            # spawn 失败（OSError）直接上抛 → finally 回收已启动的进程
            procs.append(subprocess.Popen(
                [sys.executable, str(child), str(account_db), str(out),
                 str(candidate["id"]), str(readies[index]), str(go),
                 str(in_runners[index]), str(releases[index])],
                cwd=str(_ROOT), env=env, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL))
        # ① 握手屏障：两个子进程都已到达 validate 入口前
        deadline = time.time() + 120
        while not all(ready.exists() for ready in readies):
            if all(proc.poll() is not None for proc in procs):
                pytest.fail(f"子进程全部提前退出（codes={[p.returncode for p in procs]}）")
            if time.time() > deadline:
                pytest.fail("子进程未在 120 秒内就绪")
            time.sleep(0.05)
        assert all(proc.poll() is None for proc in procs)  # 两进程均存活待放行
        go.write_text("go", encoding="utf-8")
        # ② 等胜者通知「已持锁进入金标段」（有界）
        deadline = time.time() + 60
        while not any(signal.exists() for signal in in_runners):
            if all(proc.poll() is not None for proc in procs):
                pytest.fail(f"放行后子进程全部退出，无人进入 runner"
                            f"（codes={[p.returncode for p in procs]}）")
            if time.time() > deadline:
                pytest.fail("60 秒内没有子进程进入金标段（in_runner 未出现）")
            time.sleep(0.05)
        holder = next(i for i, signal in enumerate(in_runners) if signal.exists())
        contender = 1 - holder
        # ③ 等竞争方**确实触发超时拒绝**（有界；服务侧闸锁超时固定 10 秒，
        #    90 秒上限留足余量）。codex 独立审核修正：等竞争方**退出并校验
        #    退出码**后再读结果——仅等结果文件 exists 即读取有半写竞态
        deadline = time.time() + 90
        while procs[contender].poll() is None:
            if time.time() > deadline:
                pytest.fail("竞争方未在 90 秒内完成超时拒绝并退出")
            time.sleep(0.05)
        assert procs[contender].returncode == 0, \
            f"竞争方异常退出（code={procs[contender].returncode}）"
        contender_result = json.loads(outs[contender].read_text(encoding="utf-8"))
        assert contender_result["outcome"] == "busy", \
            f"竞争方应因闸锁超时被拒，实际：{contender_result}"
        # ④ 释放持锁方（写两份释放信号，只有胜者在等）
        for release in releases:
            release.write_text("release", encoding="utf-8")
        deadline = time.time() + 60
        for proc in procs:
            proc.wait(timeout=max(5, deadline - time.time()))
        results = [json.loads(out.read_text(encoding="utf-8")) for out in outs]
    finally:
        # codex 2026-11-15：回收无条件执行——先补写释放信号（失败走兜底
        # 强杀：OS 关句柄自动释放闸锁），kill 后必须 wait，不残留进程
        for release in releases:
            if not release.exists():
                try:
                    release.write_text("release", encoding="utf-8")
                except OSError:
                    pass
        for proc in procs:
            if proc.poll() is None:
                proc.kill()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
    outcomes = sorted(r["outcome"] for r in results)
    assert outcomes == ["busy", "success"], f"子进程结果：{results}"
    success = next(r for r in results if r["outcome"] == "success")
    assert success["passed"] is True
    with sqlite3.connect(account_db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM rule_validation_jobs WHERE "
                            "status='completed'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM rule_validation_jobs WHERE "
                            "status IN ('running','failed')").fetchone()[0] == 0
    # 胜者结束后闸锁正常释放（父进程立即可获取）
    with acquire_gate_lock(account_db, timeout_seconds=5.0):
        pass


def test_gate_close_failure_still_releases_slot(wiring_env, monkeypatch):
    """codex 回归修复 2026-11-15：finally 中 gate_ctx.close() 自身抛错也
    不能跳过 _VALIDATION_SLOTS.release（嵌套 try/finally）——close 异常
    原样上抛（验证结果作废于调用方视角），但槽位保证已归还（关闭开关后
    立即再次 validate 成功）。"""
    accounts = wiring_env["accounts"]
    _set_gate(monkeypatch, True)

    class _BrokenClose:
        """进入正常、退出（close）必炸的桩：模拟闸锁释放自身失败。"""

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            raise RuntimeError("闸锁关闭失败")

    monkeypatch.setattr(rule_validation_service, "acquire_gate_lock",
                        lambda *a, **k: _BrokenClose())
    with pytest.raises(RuntimeError, match="闸锁关闭失败"):
        RuleValidationService(accounts).validate(wiring_env["token"],
                                                 wiring_env["candidate"]["id"])
    # 槽位未泄漏：关闭开关后立即再次 validate 成功（返回/审计/job/result 一致）
    _set_gate(monkeypatch, False)
    completed = RuleValidationService(accounts).validate(wiring_env["token"],
                                                         wiring_env["candidate"]["id"])
    assert completed["passed"] is True
    _assert_success_consistent(accounts, completed, wiring_env["candidate"]["id"])

"""最小跨进程闸锁测试（合成库 + 真实子进程；Windows 文件锁语义）。

覆盖：同实体互斥（真实子进程持锁→本进程被拒）/强杀后 OS 自动释放/
路径别名同域/不同库不同域/超时有界/上下文异常释放/边界元数据存在。
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.services.account_store import AccountStore
from app.services.gate_lock import GateLockBusy, acquire_gate_lock

_ROOT = Path(__file__).resolve().parents[1]
_PASSWORD = "testing-password-123"

# codex R8：msvcrt 延迟导入后 Linux 收集不再报错，但闸锁本身 Windows 专用
# ——非 Windows 平台整模块跳过（真实 Linux 未验收，继续挂账）
pytestmark = pytest.mark.skipif(os.name != "nt",
                                reason="跨进程闸锁为 Windows 专用（真实 Linux 未验收）")

# 持锁子进程脚本：获取锁 → 写信号 → 持有 hold 秒（或被杀）
_HOLDER_TEMPLATE = """
import sys, time
from pathlib import Path
sys.path.insert(0, r"{root}")
from app.services.gate_lock import acquire_gate_lock
signal_path = Path(sys.argv[1])
db_path = Path(sys.argv[2])
hold_seconds = float(sys.argv[3])
with acquire_gate_lock(db_path, timeout_seconds=5.0):
    signal_path.write_text("held", encoding="utf-8")
    time.sleep(hold_seconds)
"""

# R11 持锁-until-释放脚本：获取锁 → 写 held → 轮询等待释放信号文件 → 退出
_HOLD_RELEASE_TEMPLATE = """
import sys, time
from pathlib import Path
sys.path.insert(0, r"{root}")
from app.services.gate_lock import acquire_gate_lock
held_path = Path(sys.argv[1])
release_path = Path(sys.argv[2])
db_path = Path(sys.argv[3])
with acquire_gate_lock(db_path, timeout_seconds=5.0):
    held_path.write_text("held", encoding="utf-8")
    deadline = time.time() + 120
    while not release_path.exists():
        if time.time() > deadline:
            raise SystemExit("release signal never arrived")
        time.sleep(0.05)
"""


@pytest.fixture
def demo_db(tmp_path):
    path = tmp_path / "demo.sqlite"
    store = AccountStore(path)
    store.bootstrap_admin("admin", "管理员", _PASSWORD)
    return path


def _start_holder(tmp_path, db_path, hold_seconds=3.0, env_overrides=None):
    holder_script = tmp_path / "holder.py"
    holder_script.write_text(_HOLDER_TEMPLATE.format(root=str(_ROOT)), encoding="utf-8")
    signal = tmp_path / "held.signal"
    if signal.exists():
        signal.unlink()
    # 子进程 stderr 落临时文件：提前退出时给出**无敏感信息**的诊断尾部
    # （codex R10：不能只看到 code 1）；路径均为合成演示路径
    log_path = tmp_path / "holder.stderr.log"
    env = dict(os.environ)
    if env_overrides:
        env.update(env_overrides)
    proc = subprocess.Popen(
        [sys.executable, str(holder_script), str(signal), str(db_path), str(hold_seconds)],
        cwd=str(_ROOT), env=env, stdout=subprocess.DEVNULL,
        stderr=log_path.open("w", encoding="utf-8"))
    deadline = time.time() + 20
    while not signal.exists():
        if proc.poll() is not None:
            tail = ""
            try:
                tail = log_path.read_text(encoding="utf-8", errors="replace")[-600:]
            except OSError:
                pass
            pytest.fail(f"持锁子进程提前退出（code={proc.returncode}）"
                        f"；stderr 尾部：\n{tail}")
        if time.time() > deadline:
            proc.kill()
            pytest.fail("持锁子进程未在 20 秒内写信号")
        time.sleep(0.05)
    return proc, signal


def _wait_exit(proc, timeout=10):
    proc.wait(timeout=timeout)


def test_same_entity_mutex_between_real_processes(demo_db, tmp_path):
    proc, _ = _start_holder(tmp_path, demo_db, hold_seconds=3.0)
    try:
        # 持锁期间：本进程获取被拒（有界超时）
        with pytest.raises(GateLockBusy, match="闸锁被其他"):
            acquire_gate_lock(demo_db, timeout_seconds=1.0).__enter__()
        # 子进程自然退出（释放）后：立即可获取
        _wait_exit(proc)
        with acquire_gate_lock(demo_db, timeout_seconds=5.0):
            pass
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)


def test_lock_released_after_holder_killed(demo_db, tmp_path):
    """codex 关键属性：持锁进程被强杀 → OS 关闭句柄 → 锁自动可得（无陈锁）。"""
    proc, _ = _start_holder(tmp_path, demo_db, hold_seconds=60.0)
    try:
        with pytest.raises(GateLockBusy):
            acquire_gate_lock(demo_db, timeout_seconds=0.5).__enter__()
        proc.kill()  # 真实强杀
        _wait_exit(proc)
        started = time.monotonic()
        with acquire_gate_lock(demo_db, timeout_seconds=5.0):
            elapsed = time.monotonic() - started
        assert elapsed < 5.0  # OS 自动释放，秒级可得
    finally:
        if proc.poll() is None:
            proc.wait(timeout=10)


def test_path_alias_maps_to_same_lock_domain(demo_db, tmp_path):
    proc, _ = _start_holder(tmp_path, demo_db, hold_seconds=3.0)
    alias = demo_db.parent / "alias.sqlite"
    try:
        os.link(demo_db, alias)  # 硬链接：不同路径字符串、同一物理文件实体
        with pytest.raises(GateLockBusy):
            acquire_gate_lock(alias, timeout_seconds=1.0).__enter__()
    finally:
        # codex R9：清理前先 terminate/wait——持删除保护句柄的进程没退出时
        # unlink 硬链接会被 OS 拒绝；保证不残留进程后再清理
        proc.terminate()
        _wait_exit(proc)
        if alias.exists():
            try:
                os.unlink(alias)
            except FileNotFoundError:
                pass


def test_different_databases_are_different_domains(tmp_path):
    db_a = tmp_path / "a.sqlite"
    db_b = tmp_path / "b.sqlite"
    for path in (db_a, db_b):
        AccountStore(path).bootstrap_admin("admin", "管理员", _PASSWORD)
    with acquire_gate_lock(db_a, timeout_seconds=5.0) as lock_a:
        with acquire_gate_lock(db_b, timeout_seconds=5.0) as lock_b:
            assert lock_a.lock_path != lock_b.lock_path  # 两域互不阻塞


def test_timeout_is_bounded(demo_db, tmp_path):
    proc, _ = _start_holder(tmp_path, demo_db, hold_seconds=3.0)
    try:
        started = time.monotonic()
        with pytest.raises(GateLockBusy):
            acquire_gate_lock(demo_db, timeout_seconds=0.5).__enter__()
        elapsed = time.monotonic() - started
        assert 0.4 <= elapsed < 3.0  # 超时被尊重且短于持锁时长
    finally:
        proc.terminate()
        _wait_exit(proc)


def test_context_exception_releases_lock(demo_db):
    with pytest.raises(RuntimeError, match="boom"):
        with acquire_gate_lock(demo_db, timeout_seconds=5.0):
            raise RuntimeError("boom")
    with acquire_gate_lock(demo_db, timeout_seconds=5.0) as lock:  # 异常后立即可再获取
        assert "不认识本锁" in " ".join(lock.boundaries)
        assert "不受控" in " ".join(lock.boundaries)
        assert "不构成可安全解锁" in " ".join(lock.boundaries)


def test_different_userprofile_and_temp_env_same_lock_domain(demo_db, tmp_path):
    """codex R8/R9：锁目录从 Windows 用户令牌取可信 profile（不读环境变量）
    ——子进程 USERPROFILE 与 TEMP/TMP 都被改写仍互斥（锁域不分裂）。"""
    proc, _ = _start_holder(tmp_path, demo_db, hold_seconds=3.0, env_overrides={
        "USERPROFILE": str(tmp_path / "fake-profile"),
        "TEMP": str(tmp_path / "holder-temp"), "TMP": str(tmp_path / "holder-temp")})
    try:
        with pytest.raises(GateLockBusy):
            acquire_gate_lock(demo_db, timeout_seconds=1.0).__enter__()
    finally:
        proc.terminate()
        _wait_exit(proc)


@pytest.mark.parametrize("journal_mode", ["DELETE", "WAL"])
def test_sqlite_read_write_commit_works_while_held(demo_db, tmp_path, journal_mode):
    """codex R9：持**禁止删除**的目标库句柄时，sqlite 正常读、写、提交
    （DELETE 与 WAL 两种日志模式分别验证）——删除保护不破坏正常业务 IO。"""
    with sqlite3.connect(demo_db) as conn:
        conn.execute(f"PRAGMA journal_mode={journal_mode}")
    proc, _ = _start_holder(tmp_path, demo_db, hold_seconds=3.0)
    try:
        with acquire_gate_lock(demo_db, timeout_seconds=5.0):
            with sqlite3.connect(demo_db) as conn:
                conn.execute("CREATE TABLE IF NOT EXISTS probe (k TEXT PRIMARY KEY, v TEXT)")
                conn.execute("INSERT OR REPLACE INTO probe VALUES ('k', 'v1')")
            with sqlite3.connect(demo_db) as reader:
                assert reader.execute("SELECT v FROM probe WHERE k='k'").fetchone()[0] == "v1"
    finally:
        proc.terminate()
        _wait_exit(proc)


def test_db_replace_blocked_while_held(demo_db, tmp_path):
    """codex R8：持锁期间目标库句柄不含 FILE_SHARE_DELETE——删除/替换被
    OS 拒绝（锁域稳定的物理保证）。"""
    proc, _ = _start_holder(tmp_path, demo_db, hold_seconds=3.0)
    try:
        with pytest.raises(OSError):
            os.replace(demo_db, tmp_path / "moved.sqlite")
        assert demo_db.exists()  # 原文件未被移走
    finally:
        proc.terminate()
        _wait_exit(proc)
    # 持锁期结束后：替换恢复可用（保护随句柄关闭解除）
    os.replace(demo_db, tmp_path / "moved.sqlite")
    assert not demo_db.exists()


def test_invalid_paths_rejected(demo_db):
    with pytest.raises(ValueError, match="绝对路径"):
        acquire_gate_lock(Path("relative.sqlite"), timeout_seconds=1.0).__enter__()
    with pytest.raises(ValueError, match="不存在或不是文件"):
        acquire_gate_lock(demo_db.parent / "nope.sqlite", timeout_seconds=1.0).__enter__()
    with pytest.raises(ValueError, match="超时参数无效"):
        acquire_gate_lock(demo_db, timeout_seconds=0).__enter__()


@pytest.mark.parametrize("journal_mode", ["DELETE", "WAL"])
def test_sqlite_rw_commit_while_another_real_process_holds_lock(demo_db, tmp_path,
                                                                journal_mode):
    """codex R11 独立审核补测：进程 A **真实持锁且持续持有**（事件/文件握手、
    直到收到释放信号才退出）时，进程 B 真实连接同一合成库完成读、写、提交
    ——证明 SQLite 事务与协调锁**在并发持锁场景下兼容**（此前用例是等持有
    者退出后单进程验证，覆盖不足）。并严格验证：每个断言阶段 A 仍存活；
    B 的写事务提交结束后，冲突获取仍被拒（busy 来自协调锁而非 B 的 SQLite
    锁——两类锁可区分）。失败时 finally 回收 A 及全部子进程；只用临时库。"""
    held = tmp_path / "held.signal"
    release = tmp_path / "release.signal"
    # 日志模式在持锁开始前设定（A 只持字节锁、无 sqlite 连接，无交叠）
    with sqlite3.connect(demo_db) as conn:
        conn.execute(f"PRAGMA journal_mode={journal_mode}")
        conn.execute("CREATE TABLE IF NOT EXISTS probe (k TEXT PRIMARY KEY, v TEXT)")
    holder = tmp_path / "hold_release.py"
    holder.write_text(_HOLD_RELEASE_TEMPLATE.format(root=str(_ROOT)), encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(holder), str(held), str(release), str(demo_db)],
        cwd=str(_ROOT), env=dict(os.environ),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        # 握手①：A 已实际持锁
        deadline = time.time() + 20
        while not held.exists():
            if proc.poll() is not None:
                pytest.fail(f"进程 A 提前退出（code={proc.returncode}）")
            if time.time() > deadline:
                pytest.fail("进程 A 未在 20 秒内持锁")
            time.sleep(0.05)
        assert proc.poll() is None  # A 存活持锁（阶段0）

        # B 在 A 仍持锁时：真实连接同一库 → 写+提交 → 读验证
        with sqlite3.connect(demo_db) as conn:
            conn.execute("INSERT OR REPLACE INTO probe VALUES ('k', 'written-under-lock')")
        assert proc.poll() is None  # A 存活持锁（阶段1：写+提交后）
        with sqlite3.connect(demo_db) as reader:
            assert reader.execute(
                "SELECT v FROM probe WHERE k='k'").fetchone()[0] == "written-under-lock"
        assert proc.poll() is None  # A 存活持锁（阶段2：读后）

        # 冲突获取仍被拒：B 的 SQLite 写事务**已提交结束**（无残留 SQLite 锁），
        # 此刻 busy 只能来自 A 持有的**协调锁**——两类锁可区分
        with pytest.raises(GateLockBusy):
            acquire_gate_lock(demo_db, timeout_seconds=0.8).__enter__()
        assert proc.poll() is None  # A 存活持锁（阶段3：冲突获取被拒后）
    finally:
        # codex R12：回收 A 必须无条件执行——写释放信号自身失败不能掩盖
        # 原测试异常，也不能跳过 wait/kill
        try:
            if not release.exists():
                release.write_text("release", encoding="utf-8")
        except OSError:
            pass  # 信号写不进去就走兜底强杀路径
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)

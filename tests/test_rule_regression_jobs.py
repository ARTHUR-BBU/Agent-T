"""实验性持久回归任务仓库测试（合成临时库，sqlite3 直连）。

覆盖：建库幂等与对象齐备；成对校验与**精确定义比对**（同名冒充/
文案篡改/非唯一索引替换/未知对象拒）；非事务拒绝；start 正常/busy/
**过期阻断与未处置 abandoned 持续阻断（提交不是处置、无自动解除、
两连接可见）**；入参前置验证（修改前拒绝）；finish 终态严格与租约
过期；批量过期（直插单行）；触发器/标记/REPLACE 防护；零挂接与
「无处置途径」源码守卫。"""
from __future__ import annotations

import ast
import sqlite3
from pathlib import Path

import pytest

from app.services.rule_regression_jobs import (
    RegressionJobBusy,
    RegressionJobRepository,
)
from app.services.rule_validation_service import _VALIDATION_SCHEMA_SQL

_NOW = 1_000_000.0
_LEASE = 600.0
_BINDING = {
    "candidate_id": "cand" * 8,
    "candidate_sha256": "a" * 64,
    "base_generation": 3,
    "recovery_generation": 2,
    "input_manifest_sha256": "b" * 64,
    "excluded": ["tests/test_live.py"],
    "evidence": {"fixed_set": "v1", "injection_verified": True},
}


def _repo(db_path: Path) -> sqlite3.Connection:
    """M1 双审④修正：用**真实金标 schema**（导入 _VALIDATION_SCHEMA_SQL
    逐字建库 + 闸控制行）初始化——start 的金标联动检查依赖金标任务/闸
    表，缺表即 OperationalError；不得把缺表视为安全。合成 actor/
    candidate 不建主档，故不启用外键强制。"""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(_VALIDATION_SCHEMA_SQL)
    # 幂等初始化（复测修正：同一库文件二次 _repo 时控制行已存在，无条件
    # INSERT 触发 UNIQUE constraint failed）——INSERT OR IGNORE 仅在缺行
    # 时补初始行；已存在的控制行（含 blocked=1 落闸状态）**原样保留**，
    # 不得被夹具重置。表结构已对照 _VALIDATION_SCHEMA_SQL 核实：
    # rule_validation_control(id CHECK(id=1), blocked IN (0,1),
    # reason, updated_at, last_job_id)。
    conn.execute("INSERT OR IGNORE INTO rule_validation_control "
                 "(id,blocked,reason,updated_at,last_job_id) VALUES (1,0,'',0,NULL)")
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    RegressionJobRepository.ensure_repository(conn)
    return conn


def _start(conn: sqlite3.Connection, *, actor: str = "actor-1",
           now: float = _NOW) -> dict:
    return RegressionJobRepository.start_job(
        conn, actor_id=actor, now=now, lease_seconds=_LEASE, **_BINDING)


def _finish(conn: sqlite3.Connection, job_id: str, *, actor: str = "actor-1",
            now: float = _NOW + _LEASE - 1, outcome: str = "completed",
            result_id: str | None = None,
            result_evidence: dict | None = None) -> dict:
    if outcome == "completed":
        result_id = result_id if result_id is not None else "res" * 8
        result_evidence = result_evidence if result_evidence is not None else \
            {"run_state": "completed", "injection_verified": True}
    return RegressionJobRepository.finish_job(
        conn, job_id=job_id, actor_id=actor, now=now, outcome=outcome,
        result_id=result_id, result_evidence=result_evidence)


def _job_or_fail(conn: sqlite3.Connection, job_id: str) -> dict:
    job = RegressionJobRepository.get_job(conn, job_id)
    assert job is not None, "任务行缺失"
    return job


def _running_or_fail(conn: sqlite3.Connection, now: float = _NOW) -> dict:
    running = RegressionJobRepository.get_running(conn, now=now)
    assert running is not None, "running 行缺失"
    return running


def test_repository_bootstrap_idempotent_and_complete(tmp_path):
    """全新库同事务建库；二次调用幂等（sqlite_master 已剥 IF NOT
    EXISTS，定义比对必须以 SQLite 实际规范形式为基准——第三版实测
    核心回归点）；对象齐备且主键 autoindex 不误报未知索引。"""
    with _repo(tmp_path / "jobs.sqlite") as conn:
        again = RegressionJobRepository.ensure_repository(conn)
        assert again == {"created": False}
        expected = {"rule_regression_jobs", "rule_regression_jobs_marker",
                    "one_running_regression",
                    "regression_job_no_delete", "regression_job_no_replace",
                    "regression_job_transition", "regression_job_marker_no_delete",
                    "regression_job_marker_no_update",
                    "regression_job_marker_no_replace"}
        assert expected <= {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','index','trigger')")}
        marker = conn.execute(
            "SELECT initialized_at FROM rule_regression_jobs_marker WHERE id=1"
        ).fetchone()
        assert marker is not None
        # SQLite 为主键产生的 autoindex 合法，不得误报未知索引
        autoindexes = [row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index' AND "
            "name LIKE 'sqlite_autoindex_%'")]
        assert autoindexes, "主键 autoindex 未生成（环境异常）"
        conn.commit()


def test_second_initialization_on_committed_db(tmp_path):
    """第三版核心回归：同一库文件在提交后用新连接再次初始化——合法库
    必须通过（IF NOT EXISTS 已被 sqlite_master 剥离，比对基准为内存库
    实际规范形式）。"""
    db_path = tmp_path / "jobs.sqlite"
    with _repo(db_path) as conn:
        conn.commit()
    with _repo(db_path) as conn:
        assert RegressionJobRepository.ensure_repository(conn) == {"created": False}
        conn.commit()


def test_running_to_terminal_forbids_disposal_prefill(tmp_path):
    """双审安全修正：running→终态（含 abandoned）同事务预填
    disposition/disposed_at/disposed_by 绕过持续阻断——触发器强制所有
    running→终态的处置字段为空（直接 SQL 绕过测试）。abandoned 的
    处置通道保留给未来离线工具：三字段齐备才放行，缺一即拒。"""
    with _repo(tmp_path / "jobs.sqlite") as conn:
        started = _start(conn)
        job_id = started["job_id"]
        now = _NOW + _LEASE + 1
        # running→abandoned 预填处置字段：拒绝（不得绕过持续阻断）
        with pytest.raises(sqlite3.IntegrityError, match="invalid regression job transition"):
            conn.execute("UPDATE rule_regression_jobs SET status='abandoned', "
                         "disposition='offline_reviewed', disposed_at=?, "
                         "disposed_by=? WHERE id=? AND status='running'",
                         (now, "recovery-tool", job_id))
        # running→completed 预填处置字段：同样拒绝
        with pytest.raises(sqlite3.IntegrityError, match="invalid regression job transition"):
            conn.execute("UPDATE rule_regression_jobs SET status='completed', "
                         "result_id=?, result_evidence_json='{\"a\":1}', "
                         "disposition='offline_reviewed', disposed_at=?, "
                         "disposed_by=? WHERE id=? AND status='running'",
                         ("r" * 32, now, "recovery-tool", job_id))
        # 正常 running→abandoned（处置字段为空）仍合法
        conn.execute("UPDATE rule_regression_jobs SET status='abandoned' "
                     "WHERE id=? AND status='running'", (job_id,))
        # abandoned 处置通道（未来离线工具专用；模块无此方法）：三字段
        # 齐备才放行
        with pytest.raises(sqlite3.IntegrityError, match="invalid regression job transition"):
            conn.execute("UPDATE rule_regression_jobs SET disposition="
                         "'offline_reviewed' WHERE id=?", (job_id,))
        conn.execute("UPDATE rule_regression_jobs SET disposition="
                     "'offline_reviewed', disposed_at=?, disposed_by=? "
                     "WHERE id=?", (now, "recovery-tool", job_id))
        disposed = _job_or_fail(conn, job_id)
        assert disposed["disposition"] == "offline_reviewed"
        assert disposed["status"] == "abandoned"
        # 处置完成后 start 才不再阻断（处置通道即唯一解除途径）
        retried = _start(conn, actor="actor-2", now=now + 1)
        assert retried["started"] is True
        conn.commit()


def test_repository_structural_checks_fail_closed(tmp_path):
    """成对校验 + **精确定义比对**：恰缺一表/缺标记行/触发器文案篡改/
    WHEN 0 冒充/唯一索引降级/未知触发器/未知索引/缺索引一律
    fail-closed，不自动补装。"""
    def fresh(name: str) -> sqlite3.Connection:
        return _repo(tmp_path / f"{name}.sqlite")

    # ① DROP jobs 表（marker 在）→ 拒
    conn = fresh("drop-jobs")
    with pytest.raises(RuntimeError, match="恰缺其一"):
        with conn:
            conn.execute("DROP TABLE rule_regression_jobs")
            RegressionJobRepository.ensure_repository(conn)
    conn.close()

    # ② DROP marker 表（jobs 在）→ 拒
    conn = fresh("drop-marker")
    with pytest.raises(RuntimeError, match="恰缺其一"):
        with conn:
            conn.execute("DROP TABLE rule_regression_jobs_marker")
            RegressionJobRepository.ensure_repository(conn)
    conn.close()

    # ③ 删标记行（两表都在）→ 拒
    conn = fresh("del-marker-row")
    with pytest.raises(RuntimeError, match="标记行缺失"):
        with conn:
            conn.execute("DROP TRIGGER regression_job_marker_no_delete")
            conn.execute("DELETE FROM rule_regression_jobs_marker")
            RegressionJobRepository.ensure_repository(conn)
    conn.close()

    # ④ 触发器文案篡改（同名重建、RAISE 文案不对）→ 精确比对拒绝
    conn = fresh("tamper-trigger-message")
    with pytest.raises(RuntimeError, match="定义不符或缺失"):
        with conn:
            conn.execute("DROP TRIGGER regression_job_transition")
            conn.execute("CREATE TRIGGER regression_job_transition "
                         "BEFORE UPDATE ON rule_regression_jobs "
                         "BEGIN SELECT RAISE(ABORT, 'different message'); END;")
            RegressionJobRepository.ensure_repository(conn)
    conn.close()

    # ⑤ WHEN 0 冒充（消息对但永不触发）→ 精确比对拒绝
    conn = fresh("fake-trigger-when0")
    with pytest.raises(RuntimeError, match="定义不符或缺失"):
        with conn:
            conn.execute("DROP TRIGGER regression_job_no_delete")
            conn.execute("CREATE TRIGGER regression_job_no_delete "
                         "BEFORE DELETE ON rule_regression_jobs "
                         "WHEN 0 "
                         "BEGIN SELECT RAISE(ABORT, 'regression jobs are retained'); END;")
            RegressionJobRepository.ensure_repository(conn)
    conn.close()

    # ⑥ 唯一部分索引被同名非唯一索引替换 → 用户索引定义比对拒绝
    conn = fresh("tamper-index")
    with pytest.raises(RuntimeError, match="索引定义不符"):
        with conn:
            conn.execute("DROP INDEX one_running_regression")
            conn.execute("CREATE INDEX one_running_regression "
                         "ON rule_regression_jobs ((1)) WHERE status='running'")
            RegressionJobRepository.ensure_repository(conn)
    conn.close()

    # ⑦ 未知触发器 → 拒
    conn = fresh("unknown-trigger")
    with pytest.raises(RuntimeError, match="未知触发器"):
        with conn:
            conn.execute("CREATE TRIGGER rogue BEFORE INSERT ON rule_regression_jobs"
                         " BEGIN SELECT RAISE(ABORT, 'rogue'); END;")
            RegressionJobRepository.ensure_repository(conn)
    conn.close()

    # ⑧ 未知索引（伪造候选列索引）→ 拒
    conn = fresh("forged-index")
    with pytest.raises(RuntimeError, match="未知索引"):
        with conn:
            conn.execute("CREATE INDEX forged_candidate_idx "
                         "ON rule_regression_jobs (candidate_id)")
            RegressionJobRepository.ensure_repository(conn)
    conn.close()

    # ⑨ 缺索引 → 拒
    conn = fresh("del-index")
    with pytest.raises(RuntimeError, match="索引缺失"):
        with conn:
            conn.execute("DROP INDEX one_running_regression")
            RegressionJobRepository.ensure_repository(conn)
    conn.close()

    # ⑩ 大写字符串状态伪造索引（WHERE status='RUNNING'）→ 保大小写
    # 逐字比对拒绝（不得被全量 lower 混同）
    conn = fresh("forged-upper-index")
    with pytest.raises(RuntimeError, match="索引定义不符"):
        with conn:
            conn.execute("DROP INDEX one_running_regression")
            conn.execute("CREATE UNIQUE INDEX one_running_regression "
                         "ON rule_regression_jobs ((1)) WHERE status='RUNNING'")
            RegressionJobRepository.ensure_repository(conn)
    conn.close()

    # ⑪ 大写状态行：表 CHECK 直接拒绝
    conn = fresh("upper-status-row")
    with pytest.raises(sqlite3.IntegrityError):
        with conn:
            conn.execute(
                "INSERT INTO rule_regression_jobs (id,candidate_id,candidate_sha256,"
                "base_generation,recovery_generation,input_manifest_sha256,"
                "excluded_json,evidence_json,result_evidence_json,actor_id,status,"
                "started_at,lease_until) VALUES (?,?,?,1,0,?,'[]','{}',NULL,?,"
                "'RUNNING',1.0,2.0)", ("u" * 32, "c" * 8, "a" * 64, "b" * 64,
                                       "actor-1"))
    conn.close()


def test_requires_explicit_transaction(tmp_path):
    """非事务连接调用一律拒绝（模块自身不 commit/rollback）。"""
    conn = _repo(tmp_path / "jobs.sqlite")
    conn.rollback()
    with pytest.raises(RuntimeError, match="显式事务"):
        RegressionJobRepository.ensure_repository(conn)
    conn.close()


def test_requires_sqlite3_row_factory(tmp_path):
    """终复核契约：默认 tuple 连接 fail-fast（方法按名取列，tuple 不受
    支持）——写方法与只读方法均拒绝。"""
    db_path = tmp_path / "jobs.sqlite"
    with _repo(db_path) as conn:
        conn.commit()
    plain = sqlite3.connect(db_path)  # 默认 row_factory（tuple）
    try:
        plain.execute("BEGIN IMMEDIATE")
        with pytest.raises(RuntimeError, match="row_factory"):
            RegressionJobRepository.ensure_repository(plain)
        with pytest.raises(RuntimeError, match="row_factory"):
            RegressionJobRepository.get_job(plain, "j" * 32)
    finally:
        plain.close()


def test_finish_rejects_empty_result_evidence(tmp_path):
    """终复核契约：completed 的终态证据须为**非空**对象——空 dict 拒绝
    （文案契约「非空终态证据」如实执行）。"""
    with _repo(tmp_path / "jobs.sqlite") as conn:
        started = _start(conn)
        with pytest.raises(ValueError, match="completed 必须携带"):
            _finish(conn, started["job_id"], result_evidence={})
        job = _job_or_fail(conn, started["job_id"])
        assert job["status"] == "running"  # 拒绝后任务保持运行态
        conn.rollback()


def test_no_app_module_imports_repository():
    """零挂接反向检查（AST）：app 包内仅**五个受控接入点**可导入实验
    仓库——M1 金标 validate 启动事务 / M1 第二块审核 approve 守卫 /
    M1 第二块发布 publish 守卫 / M1 第三块实验接线服务（本次明确授权
    ）/ M1 完整回归生产者任务行仓库；其余任何模块（API、路由、发布路
    入。白名单自身核验：每个接入点有且仅有已知的一处 from-import
    （RegressionJobRepository），接入点漂移（移除/改名/换模块/多处导
    入）立即报错——不静默放宽或留空挂白名单。边界如实：覆盖仓库内
    app 包的静态 import/from-import（含函数级导入）；动态导入
    （importlib/字符串拼接）不在覆盖范围（交 codex 交叉验证）。"""
    repo_root = Path(__file__).resolve().parents[1]
    allowed_importers = {
        "rule_validation_service.py",     # M1：validate 启动事务互斥检查
        "rule_review_ledger.py",          # M1 第二块：审核 approve 执行守卫
        "rule_release.py",                # M1 第二块：发布 publish 执行守卫
        "rule_regression_experiment.py",  # M1 第三块：实验接线服务
        "rule_full_regression_service.py",  # M1 完整回归生产者：任务行仓库
    }                                       # （f35cab6 接线时白名单漏加，本文件不在
                                            # M1 七件套门禁内故未被抓到；2026-11-23 补）
    offenders: list[str] = []
    allowed_hits: list[str] = []
    allowed_modules: set[str] = set()
    for path in sorted((repo_root / "app").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        for node in ast.walk(tree):
            hits: list[str] = []
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.endswith("rule_regression_jobs"):
                        hits.append(
                            f"{path.relative_to(repo_root)}:{node.lineno} import")
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                names = [alias.name for alias in node.names]
                # 尾部匹配覆盖完整路径 from-import；包路径（app /
                # app.services）+ 导入名匹配覆盖「from 包 import 模块」
                # 形式（守卫盲区加固）
                if module.split(".")[-1] == "rule_regression_jobs" or (
                        module in {"app", "app.services"}
                        and "rule_regression_jobs" in names):
                    hits.append(
                        f"{path.relative_to(repo_root)}:{node.lineno} from-import")
            if not hits:
                continue
            if path.name in allowed_importers:
                allowed_hits += hits
                allowed_modules.add(path.name)
            else:
                offenders += hits
    # 白名单自身核验：接入点集合精确、每处恰一个 from-import
    assert allowed_modules == allowed_importers and len(allowed_hits) == 5 \
        and all(hit.endswith("from-import") for hit in allowed_hits), \
        f"金标接入点漂移，白名单需随实际接线复核：{allowed_hits}"
    assert not offenders, f"app 包内其他模块不得导入实验仓库：{offenders}"


def test_no_app_module_imports_experiment_service():
    """实验服务零生产调用（逆向守卫）：app 包内任何模块不得导入
    rule_regression_experiment——实验服务当前**仅测试调用**（无 HTTP
    路由、无发布/API 接线）；任何生产接入（路由/发布/正式回归链）属
    未来独立审核范围，出现导入即本守卫报错。边界如实：覆盖静态
    import/from-import（含函数级导入）；动态导入不在覆盖范围（交
    codex 交叉验证）。"""
    repo_root = Path(__file__).resolve().parents[1]
    offenders: list[str] = []
    for path in sorted((repo_root / "app").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.endswith("rule_regression_experiment"):
                        offenders.append(
                            f"{path.relative_to(repo_root)}:{node.lineno} import")
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                names = [alias.name for alias in node.names]
                if module.split(".")[-1] == "rule_regression_experiment" or (
                        module in {"app", "app.services"}
                        and "rule_regression_experiment" in names):
                    offenders.append(
                        f"{path.relative_to(repo_root)}:{node.lineno} from-import")
    assert not offenders, \
        f"实验服务不得被其他生产模块导入（零生产调用）：{offenders}"


def test_start_validates_before_any_write(tmp_path):
    """双审修正：入参（类型/有限时间/长度/JSON 上限）在**任何修改前**
    拒绝——失败后任务行数保持 0。"""
    with _repo(tmp_path / "jobs.sqlite") as conn:
        # 先合并全量默认再逐键覆盖（codex 复测修正：避免与调用处的
        # now/lease_seconds 关键字重复）
        defaults = dict(_BINDING, actor_id="actor-1", now=_NOW,
                        lease_seconds=_LEASE)
        bad_calls: list[dict] = [
            {**defaults, "candidate_sha256": "short"},
            {**defaults, "input_manifest_sha256": "zz" * 32},
            {**defaults, "base_generation": 0},
            {**defaults, "recovery_generation": -1},
            {**defaults, "excluded": "not-a-list"},
            {**defaults, "evidence": "not-a-dict"},
            {**defaults, "actor_id": ""},
            {**defaults, "now": float("nan")},
            {**defaults, "now": float("inf")},
            {**defaults, "lease_seconds": 0},
            {**defaults, "lease_seconds": _LEASE * 100},
        ]
        for bad in bad_calls:
            with pytest.raises(ValueError):
                RegressionJobRepository.start_job(conn, **bad)
        assert conn.execute(
            "SELECT COUNT(*) FROM rule_regression_jobs").fetchone()[0] == 0
        conn.commit()


def test_start_finish_completed_binding_immutable(tmp_path):
    """start(started=True)→finish(completed)：终态证据独立列严格绑定；
    绑定列 UPDATE 被触发器拒绝；无告警。"""
    with _repo(tmp_path / "jobs.sqlite") as conn:
        started = _start(conn)
        assert started["started"] is True
        assert started["expire_alerts"] == []
        job_id = started["job_id"]
        finished = _finish(conn, job_id)
        assert finished == {"job_id": job_id, "outcome": "completed",
                            "expire_alerts": []}
        job = _job_or_fail(conn, job_id)
        assert job["status"] == "completed"
        assert job["result_id"] == "res" * 8
        assert job["result_evidence_json"] is not None
        assert '"injection_verified": true' in job["result_evidence_json"]
        assert job["candidate_sha256"] == _BINDING["candidate_sha256"]
        assert job["recovery_generation"] == _BINDING["recovery_generation"]
        with pytest.raises(sqlite3.IntegrityError, match="invalid regression job transition"):
            conn.execute("UPDATE rule_regression_jobs SET candidate_sha256=? WHERE id=?",
                         ("c" * 64, job_id))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE rule_regression_jobs SET lease_until=? WHERE id=?",
                         (_NOW + 1.0, job_id))
        conn.commit()


def test_start_busy_while_running(tmp_path):
    """未过期 running 行 → RegressionJobBusy（不产生第二行）。"""
    with _repo(tmp_path / "jobs.sqlite") as conn:
        first = _start(conn)
        with pytest.raises(RegressionJobBusy):
            _start(conn, actor="actor-2", now=_NOW + 10)
        assert _running_or_fail(conn, now=_NOW + 10)["id"] == first["job_id"]
        conn.commit()


def test_start_expired_blocks_without_new_task(tmp_path):
    """过期阻断：start 发现过期 running → 仅标 abandoned 并阻断，不
    创建新任务（行数不变）。"""
    with _repo(tmp_path / "jobs.sqlite") as conn:
        stale = _start(conn)
        blocked = _start(conn, actor="actor-2", now=_NOW + _LEASE + 1)
        assert blocked["started"] is False
        assert blocked["outcome"] == "expired_blocked"
        assert blocked["job_id"] == stale["job_id"]
        assert blocked["expire_alerts"] == [{"kind": "expired_job_abandoned",
                                             "job_id": stale["job_id"]}]
        assert conn.execute("SELECT COUNT(*) FROM rule_regression_jobs"
                            ).fetchone()[0] == 1
        conn.commit()


def test_commit_is_not_disposal_blocks_persistently(tmp_path):
    """双审核心修正：提交不是处置——未处置 abandoned 行**持续阻断**
    start（跨连接、跨多次重试均如此），模块不提供任何自动解除或
    处置途径。"""
    db_path = tmp_path / "jobs.sqlite"
    with _repo(db_path) as conn:
        stale = _start(conn)
        first = _start(conn, actor="actor-2", now=_NOW + _LEASE + 1)
        assert first["started"] is False
        assert first["outcome"] == "expired_blocked"
        conn.commit()

    # 第二连接：提交后 abandoned 可见且无 running
    with sqlite3.connect(db_path) as other:
        other.row_factory = sqlite3.Row
        stale_row = RegressionJobRepository.get_job(other, stale["job_id"])
        assert stale_row is not None
        assert stale_row["status"] == "abandoned"
        assert stale_row["disposition"] is None
        assert RegressionJobRepository.get_running(other, now=_NOW + _LEASE + 2) \
            is None

    # 重试 start：**持续阻断**（提交不是处置）——多次重试结果一致
    for attempt_now in (_NOW + _LEASE + 2, _NOW + 10 * _LEASE):
        with _repo(db_path) as conn:
            blocked = _start(conn, actor="actor-3", now=attempt_now)
            assert blocked["started"] is False
            assert blocked["outcome"] == "abandoned_pending_disposal"
            assert blocked["job_ids"] == [stale["job_id"]]
            assert conn.execute("SELECT COUNT(*) FROM rule_regression_jobs"
                                ).fetchone()[0] == 1
            conn.commit()

    # 无处置途径：模块不存在任何解除方法，源码不含 disposition 写入
    assert not any(name.startswith("dispose") or name.startswith("resolve")
                   for name in dir(RegressionJobRepository))
    source = Path(__file__).resolve().parents[1].joinpath(
        "app", "services", "rule_regression_jobs.py").read_text(encoding="utf-8")
    assert "SET disposition" not in source
    pending = RegressionJobRepository.list_pending_disposal(
        _repo(db_path))
    assert len(pending) == 1 and pending[0]["id"] == stale["job_id"]


def test_expire_stale_jobs_single_running_row(tmp_path):
    """批量过期：唯一运行索引决定同一时刻至多一个 running 行——直插
    单个过期 running 行，清理后返回告警；completed 行不受影响；清理
    后 start 因未处置 abandoned 持续阻断。"""
    with _repo(tmp_path / "jobs.sqlite") as conn:
        conn.execute(
            "INSERT INTO rule_regression_jobs (id,candidate_id,candidate_sha256,"
            "base_generation,recovery_generation,input_manifest_sha256,"
            "excluded_json,evidence_json,result_evidence_json,actor_id,status,"
            "started_at,lease_until) VALUES (?,?,?,1,0,?,'[]','{}',NULL,?,"
            "'running',?,?)", ("j" * 32, "c" * 8, "a" * 64, "b" * 64,
                               "actor-1", _NOW, _NOW + _LEASE))
        # completed 直插行（codex 复测修正：14 列 9 占位符一一对应——
        # result_evidence_json 只出现一次，位于 actor_id 之前）
        conn.execute(
            "INSERT INTO rule_regression_jobs (id,candidate_id,candidate_sha256,"
            "base_generation,recovery_generation,input_manifest_sha256,"
            "excluded_json,evidence_json,result_evidence_json,actor_id,status,"
            "started_at,lease_until,result_id) "
            "VALUES (?,?,?,1,0,?,'[]','{}',?,?,'completed',?,?,?)",
            ("k" * 32, "c" * 8, "a" * 64, "b" * 64,
             '{"run_state": "completed"}', "actor-2", _NOW + 1, _NOW + _LEASE + 1,
             "r" * 32))
        alerts = RegressionJobRepository.expire_stale_jobs(
            conn, now=_NOW + 2 * _LEASE)
        assert [alert["job_id"] for alert in alerts] == ["j" * 32]
        abandoned = _job_or_fail(conn, "j" * 32)
        assert abandoned["status"] == "abandoned"
        assert abandoned["disposition"] is None
        completed = _job_or_fail(conn, "k" * 32)
        assert completed["status"] == "completed"
        blocked = _start(conn, actor="actor-3", now=_NOW + 3 * _LEASE)
        assert blocked["started"] is False
        assert blocked["outcome"] == "abandoned_pending_disposal"
        conn.commit()


def test_finish_expired_writes_no_result(tmp_path):
    """finish 时租约已过 → abandoned（未处置）+ alerts，不写终态；此后
    start 持续阻断。"""
    with _repo(tmp_path / "jobs.sqlite") as conn:
        started = _start(conn)
        finished = _finish(conn, started["job_id"], now=_NOW + _LEASE + 1)
        assert finished["outcome"] == "expired"
        assert finished["expire_alerts"] == [{"kind": "expired_job_abandoned",
                                              "job_id": started["job_id"]}]
        job = _job_or_fail(conn, started["job_id"])
        assert job["status"] == "abandoned"
        assert job["result_id"] is None and job["result_evidence_json"] is None
        blocked = _start(conn, actor="actor-2", now=_NOW + _LEASE + 2)
        assert blocked["started"] is False
        assert blocked["outcome"] == "abandoned_pending_disposal"
        conn.commit()


def test_finish_strict_terminal_contract(tmp_path):
    """终态严格：failed 带 result/证据被拒；completed 缺任一被拒；异
    actor 被拒；非 running 二次终态被拒；绕过模块 UPDATE 也被触发器拒。"""
    with _repo(tmp_path / "jobs.sqlite") as conn:
        started = _start(conn)
        job_id = started["job_id"]
        with pytest.raises(ValueError, match="只允许原发起账户"):
            _finish(conn, job_id, actor="actor-2")
        with pytest.raises(ValueError, match="failed 不得携带"):
            RegressionJobRepository.finish_job(
                conn, job_id=job_id, actor_id="actor-1", now=_NOW + 1,
                outcome="failed", result_id="r" * 32, result_evidence=None)
        with pytest.raises(ValueError, match="failed 不得携带"):
            RegressionJobRepository.finish_job(
                conn, job_id=job_id, actor_id="actor-1", now=_NOW + 1,
                outcome="failed", result_id=None,
                result_evidence={"run_state": "x"})
        with pytest.raises(ValueError, match="completed 必须携带"):
            RegressionJobRepository.finish_job(
                conn, job_id=job_id, actor_id="actor-1", now=_NOW + 1,
                outcome="completed", result_id=None, result_evidence=None)
        with pytest.raises(ValueError, match="completed 必须携带"):
            RegressionJobRepository.finish_job(
                conn, job_id=job_id, actor_id="actor-1", now=_NOW + 1,
                outcome="completed", result_id="r" * 32, result_evidence=None)
        finished = _finish(conn, job_id, outcome="failed")
        assert finished["outcome"] == "failed"
        with pytest.raises(ValueError, match="不在运行态"):
            _finish(conn, job_id)
        with pytest.raises(sqlite3.IntegrityError, match="invalid regression job transition"):
            conn.execute("UPDATE rule_regression_jobs SET status='completed' WHERE id=?",
                         (job_id,))
        conn.commit()


def test_delete_replace_and_marker_triggers_reject(tmp_path):
    """DELETE/REPLACE 任务行、改删标记行、marker REPLACE 防护一律拒绝。"""
    with _repo(tmp_path / "jobs.sqlite") as conn:
        started = _start(conn)
        job_id = started["job_id"]
        with pytest.raises(sqlite3.IntegrityError, match="retained"):
            conn.execute("DELETE FROM rule_regression_jobs WHERE id=?", (job_id,))
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("INSERT INTO rule_regression_jobs (id,candidate_id,"
                         "candidate_sha256,base_generation,recovery_generation,"
                         "input_manifest_sha256,excluded_json,evidence_json,"
                         "actor_id,status,started_at,lease_until) "
                         "VALUES (?,?,?,'a',1,0,'b','[]','{}','x',"
                         "'running',1.0)", (job_id, "c" * 8, "a" * 64))
        with pytest.raises(sqlite3.IntegrityError, match="marker is retained"):
            conn.execute("DELETE FROM rule_regression_jobs_marker WHERE id=1")
        with pytest.raises(sqlite3.IntegrityError, match="marker is retained"):
            conn.execute("UPDATE rule_regression_jobs_marker SET initialized_at=0.0 "
                         "WHERE id=1")
        with pytest.raises(sqlite3.IntegrityError, match="marker is retained"):
            conn.execute("INSERT OR REPLACE INTO rule_regression_jobs_marker "
                         "(id,initialized_at) VALUES (1, 2.0)")
        conn.commit()


def test_repository_wired_to_nothing():
    """挂接边界断言（M1 后演进）：模块源码仍不得引用发布/服务层符号
    （金标任务表的直接 SQL 联动属 M1 设计范围，经 rule_job_mutex
    实现，不在本模块内）。"""
    source = Path(__file__).resolve().parents[1].joinpath(
        "app", "services", "rule_regression_jobs.py").read_text(encoding="utf-8")
    for forbidden in ("complete_candidate_regression",
                      "rule_full_regression_results",
                      "require_validation_ready",
                      "RuleReleaseService",
                      "RuleValidationService",
                      "arm_control", "APIRouter", "publish",
                      "rule_validation_control", "rule_validation_jobs"):
        assert forbidden not in source, f"仓库模块不得引用 {forbidden}"


def test_gold_control_blocked_blocks_regression_with_retry(tmp_path):
    """双审①：金标闸已落（历史过期/异常）→ 回归阻断（闸未恢复前不放
    行）；第二连接确认提交后状态可见、重试仍阻断（闸须离线恢复）。"""
    db_path = tmp_path / "jobs.sqlite"
    with _repo(db_path) as conn:
        _seed_gold(conn, status="abandoned")  # 闸因历史过期而落
        # 第七轮修正：模拟历史落闸也用真实可产生的已知值 expired_job
        # （mutex 现复用诊断词表既有原因，不再写入 gold_expired_job）
        conn.execute("UPDATE rule_validation_control SET blocked=1, "
                     "reason='expired_job', updated_at=?, last_job_id=? "
                     "WHERE id=1", (_NOW, "g" * 32))
        blocked = _start(conn, actor="actor-reg", now=_NOW + 10)
        assert blocked["started"] is False
        assert blocked["outcome"] == "gold_control_blocked"
        # KeyError 回归防护：control_blocked 无金标 job 可引用
        assert "gold_job_id" not in blocked
        assert conn.execute("SELECT COUNT(*) FROM rule_regression_jobs"
                            ).fetchone()[0] == 0
        conn.commit()
    # 第二连接：提交后可见，且重试仍阻断（闸未离线恢复）
    with _repo(db_path) as conn:
        control = conn.execute("SELECT blocked,reason FROM rule_validation_control "
                               "WHERE id=1").fetchone()
        assert control[0] == 1 and control[1] == "expired_job"
        blocked = _start(conn, actor="actor-reg", now=_NOW + 20)
        assert blocked["started"] is False
        assert blocked["outcome"] == "gold_control_blocked"
        conn.commit()


def test_gold_control_missing_fails_closed(tmp_path):
    """双审①：闸控制行缺失（模拟损坏：先卸防护触发器再删行）→
    fail-closed RuntimeError，不得视为安全。"""
    with _repo(tmp_path / "jobs.sqlite") as conn:
        conn.execute("DROP TRIGGER validation_control_no_delete")
        conn.execute("DELETE FROM rule_validation_control WHERE id=1")
        with pytest.raises(RuntimeError, match="控制行缺失"):
            _start(conn, actor="actor-reg", now=_NOW)
        conn.rollback()  # 不固化破坏
        conn.commit()


def test_gold_tables_missing_fails_closed(tmp_path):
    """双审④：金标表缺失 → fail-closed（不得视为安全/不阻断）。"""
    db_path = tmp_path / "jobs.sqlite"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("BEGIN IMMEDIATE")
    RegressionJobRepository.ensure_repository(conn)
    from app.services.rule_job_mutex import gold_block_state_and_cleanup
    with pytest.raises(RuntimeError, match="金标任务表缺失"):
        gold_block_state_and_cleanup(conn, _NOW)
    conn.rollback()
    conn.close()


def _seed_gold(conn: sqlite3.Connection, *, job_id: str = "g" * 32,
               status: str = "running", started: float = _NOW,
               lease: float = _NOW + 600.0) -> None:
    """金标 schema 已由 _repo 的真实 DDL 建立；此处只播种任务行。
    复测修正：状态机插入触发器 validation_job_valid_insert 只放行
    running 且 result_id 为空的新行——非 running 终态直插被拒。因此
    请求非 running 状态时：先插 running，再按真实状态机合法转移
    （UPDATE 仅改 status，其余字段原样，通过 validation_job_transition）；
    不改被测代码、不卸触发器。"""
    conn.execute("INSERT INTO rule_validation_jobs (id,candidate_id,actor_id,"
                 "status,started_at,lease_until) VALUES (?,?,?,?,?,?)",
                 (job_id, "c" * 8, "actor-gold", "running", started, lease))
    if status != "running":
        conn.execute("UPDATE rule_validation_jobs SET status=? WHERE id=?",
                     (status, job_id))


def test_gold_running_unexpired_blocks_regression(tmp_path):
    """M1 双向互斥（金标→回归）：未过期金标运行中 → RegressionJobBusy、
    无回归任务创建、金标行不被触碰。"""
    with _repo(tmp_path / "jobs.sqlite") as conn:
        _seed_gold(conn)
        with pytest.raises(RegressionJobBusy, match="金标验证任务"):
            _start(conn, actor="actor-reg", now=_NOW + 10)
        assert conn.execute("SELECT COUNT(*) FROM rule_regression_jobs"
                            ).fetchone()[0] == 0
        gold = conn.execute("SELECT status FROM rule_validation_jobs "
                            "WHERE id=?", ("g" * 32,)).fetchone()
        assert gold[0] == "running"
        conn.commit()


def test_gold_expired_cleaned_then_blocked_with_control(tmp_path):
    """M1 双向互斥：过期金标 → 本事务内按金标域语义清理（abandoned +
    control 落闸，last_job_id=金标 id、回归 id 绝不入 control）→ 回归
    按「标记后只返回」协议阻断（不创建回归任务）。"""
    with _repo(tmp_path / "jobs.sqlite") as conn:
        _seed_gold(conn, lease=_NOW + 100.0)  # 已过期
        result = _start(conn, actor="actor-reg", now=_NOW + 200.0)
        assert result["started"] is False
        assert result["outcome"] == "gold_expired_blocked"
        assert result["gold_job_id"] == "g" * 32
        assert conn.execute("SELECT COUNT(*) FROM rule_regression_jobs"
                            ).fetchone()[0] == 0
        gold = conn.execute("SELECT status FROM rule_validation_jobs "
                            "WHERE id=?", ("g" * 32,)).fetchone()
        assert gold[0] == "abandoned"
        control = conn.execute("SELECT blocked,reason,last_job_id "
                               "FROM rule_validation_control WHERE id=1").fetchone()
        assert control[0] == 1
        assert control[1] == "expired_job"  # 第七轮：复用诊断词表既有已知值
        assert control[2] == "g" * 32  # control 只含金标 id
        conn.commit()

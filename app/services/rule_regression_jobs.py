"""Experimental persistent regression job repository; wired to nothing.

实验性持久回归任务仓库（独立小块，零挂接）：不被任何 API/路由或
验证/发布/审核流程引用；不写任何安全闸表、不写正式回归结果表、
不产生任何发布凭据、不写正式回归范围字面的成绩。只操作调用方传入的
明确 SQLite 连接，模块自身不 commit、不 rollback。

事务协议（调用方契约，如实版）：
0. 连接契约：**row_factory 必须为 sqlite3.Row**（方法按名取列）——
   写方法还要求调用方已开启显式写事务；只读方法不要求事务；
1. 写方法要求调用方已开启显式写事务（检查 conn.in_transaction，
   否则拒绝）；
2. **入参验证先于一切修改**：类型/有限时间/长度/JSON 上限在写库前
   逐一拒绝；
3. **过期/未处置持续阻断语义**：start 遇过期 running 行 → 仅置
   abandoned（持久标记）并返回阻断，**不创建新任务**；此后任何
   **未处置 abandoned 行**都会持续阻断 start——提交不是处置，模块
   **不提供任何自动解除**（本实验模块没有恢复途径，处置属未来离线
   工具；唯一仓库层信号是行上的 disposition 字段，本模块没有任何
   写入它的方法）；abandoned 不证明旧进程已结束、非清场证明；
4. **事务失败如实说明**：标记写入后本方法自身不再抛业务异常，但
   调用方回滚或连接失败时标记随之回滚——模块**不承诺**「绝不抛」、
   不承诺跨回滚存活，只保证自身不在标记后制造新的失败路径；
5. 过期处理的告警信息只随返回值 `expire_alerts` 带回——调用方必须
   在提交成功后才消费（落闸/日志/通知属未来接线层，本块不存在）。

结构校验（解决「CREATE IF NOT EXISTS 区分不了表被删与旧库升级」）：
标记表 + 成对校验 + **精确定义比对**——每个触发器与唯一部分索引都把
库内规范化 SQL 与**可信完整定义**逐字比对（并核对所属表），任何同名
冒充（改文案、加 WHEN 0、降级 UNIQUE）、未知对象一律 fail-closed 且
不自动补装。

诚实边界（逐条，不做冒充）：
- **尚未跨金标互斥**：唯一运行索引只约束本表；金标任务另表，两者可
  同时运行——共享数据库事务互斥属未来接线步，本块不存在；
- **尚未正式落闸**：不写任何安全闸行；expire_alerts 的消费方不存在；
- **全表含标记被有权限者整体删除**时，结构与全新库无法区分，按新库
  重建（与恢复账本同款离线处置边界）；
- `abandoned`/未处置阻断**不证明旧进程已结束**，也不提供清场依据；
- 不做业务绑定校验（候选存在性/审核链/幂等 request_id 属接线步）；
  不写任何审计表；**没有恢复/解除途径**（disposition 的写入方法
  不存在于本模块）。
"""
from __future__ import annotations

import json
import math
import sqlite3
import time
import uuid
from typing import Any

from app.services.rule_job_mutex import gold_block_state_and_cleanup

_JOBS_TABLE = "rule_regression_jobs"
_MARKER_TABLE = "rule_regression_jobs_marker"
_UNIQUE_INDEX = "one_running_regression"

_TEXT_MAX = 128
_SHA_LEN = 64
_JSON_MAX_BYTES = 65536
_TIME_MAX = 10 ** 11
_LEASE_MAX = 21600  # 6 小时：执行器上限 16000s（2026-11-24 校准）+ 600s 租约余量仍在界内

# —— 可信完整定义（建库与结构校验共用同一份，杜绝「只看名字」冒充）——
_TRIGGER_DEFINITIONS: dict[str, tuple[str, str]] = {
    "regression_job_no_delete": (
        _JOBS_TABLE,
        f"""CREATE TRIGGER IF NOT EXISTS regression_job_no_delete BEFORE DELETE ON {_JOBS_TABLE}
        BEGIN SELECT RAISE(ABORT, 'regression jobs are retained'); END""",
    ),
    "regression_job_no_replace": (
        _JOBS_TABLE,
        f"""CREATE TRIGGER IF NOT EXISTS regression_job_no_replace BEFORE INSERT ON {_JOBS_TABLE}
        WHEN EXISTS (SELECT 1 FROM {_JOBS_TABLE} WHERE id=NEW.id)
        BEGIN SELECT RAISE(ABORT, 'regression jobs are append-only'); END""",
    ),
    "regression_job_transition": (
        _JOBS_TABLE,
        f"""CREATE TRIGGER IF NOT EXISTS regression_job_transition BEFORE UPDATE ON {_JOBS_TABLE}
        WHEN (OLD.status = 'running'
              AND (NEW.status NOT IN ('completed','failed','abandoned')
                   OR NEW.id != OLD.id OR NEW.candidate_id != OLD.candidate_id
                   OR NEW.candidate_sha256 != OLD.candidate_sha256
                   OR NEW.base_generation != OLD.base_generation
                   OR NEW.recovery_generation != OLD.recovery_generation
                   OR NEW.input_manifest_sha256 != OLD.input_manifest_sha256
                   OR NEW.excluded_json != OLD.excluded_json
                   OR NEW.actor_id != OLD.actor_id
                   OR NEW.started_at != OLD.started_at
                   OR NEW.lease_until != OLD.lease_until
                   OR NEW.evidence_json != OLD.evidence_json
                   OR NEW.disposition IS NOT NULL OR NEW.disposed_at IS NOT NULL
                   OR NEW.disposed_by IS NOT NULL
                   OR (NEW.status = 'completed' AND (NEW.result_id IS NULL OR NEW.result_evidence_json IS NULL))
                   OR (NEW.status != 'completed' AND (NEW.result_id IS NOT NULL OR NEW.result_evidence_json IS NOT NULL))))
             OR (OLD.status = 'abandoned'
                 AND (NEW.status != 'abandoned'
                      OR NEW.id != OLD.id OR NEW.candidate_id != OLD.candidate_id
                      OR NEW.candidate_sha256 != OLD.candidate_sha256
                      OR NEW.base_generation != OLD.base_generation
                      OR NEW.recovery_generation != OLD.recovery_generation
                      OR NEW.input_manifest_sha256 != OLD.input_manifest_sha256
                      OR NEW.excluded_json != OLD.excluded_json
                      OR NEW.evidence_json != OLD.evidence_json
                      OR NEW.result_id IS NOT NULL
                      OR NEW.result_evidence_json IS NOT NULL
                      OR NEW.started_at != OLD.started_at
                      OR NEW.lease_until != OLD.lease_until
                      OR NEW.actor_id != OLD.actor_id
                      OR NEW.disposition IS NULL OR NEW.disposed_at IS NULL
                      OR NEW.disposed_by IS NULL))
             OR (OLD.status IN ('completed','failed'))
        BEGIN SELECT RAISE(ABORT, 'invalid regression job transition'); END""",
    ),
    "regression_job_marker_no_delete": (
        _MARKER_TABLE,
        f"""CREATE TRIGGER IF NOT EXISTS regression_job_marker_no_delete BEFORE DELETE ON {_MARKER_TABLE}
        BEGIN SELECT RAISE(ABORT, 'regression marker is retained'); END""",
    ),
    "regression_job_marker_no_update": (
        _MARKER_TABLE,
        f"""CREATE TRIGGER IF NOT EXISTS regression_job_marker_no_update BEFORE UPDATE ON {_MARKER_TABLE}
        BEGIN SELECT RAISE(ABORT, 'regression marker is retained'); END""",
    ),
    "regression_job_marker_no_replace": (
        _MARKER_TABLE,
        f"""CREATE TRIGGER IF NOT EXISTS regression_job_marker_no_replace BEFORE INSERT ON {_MARKER_TABLE}
        WHEN EXISTS (SELECT 1 FROM {_MARKER_TABLE} WHERE id=NEW.id)
        BEGIN SELECT RAISE(ABORT, 'regression marker is retained'); END""",
    ),
}
_UNIQUE_INDEX_DEFINITION = (
    f"""CREATE UNIQUE INDEX IF NOT EXISTS {_UNIQUE_INDEX}
        ON {_JOBS_TABLE} ((1)) WHERE status='running'"""
)

# 逐条 execute（executescript 会隐式提交，不能包在调用方事务内）
_REPO_SCHEMA_STATEMENTS = (
    f"""CREATE TABLE IF NOT EXISTS {_JOBS_TABLE} (
        id TEXT PRIMARY KEY CHECK(length(id)=32 AND typeof(id)='text'),
        candidate_id TEXT NOT NULL CHECK(length(candidate_id) BETWEEN 1 AND {_TEXT_MAX}),
        candidate_sha256 TEXT NOT NULL CHECK(length(candidate_sha256)={_SHA_LEN}),
        base_generation INTEGER NOT NULL
            CHECK(typeof(base_generation)='integer' AND base_generation >= 1),
        recovery_generation INTEGER NOT NULL
            CHECK(typeof(recovery_generation)='integer' AND recovery_generation >= 0),
        input_manifest_sha256 TEXT NOT NULL
            CHECK(length(input_manifest_sha256)={_SHA_LEN}),
        excluded_json TEXT NOT NULL
            CHECK(length(excluded_json) BETWEEN 2 AND {_JSON_MAX_BYTES}),
        evidence_json TEXT NOT NULL
            CHECK(length(evidence_json) BETWEEN 2 AND {_JSON_MAX_BYTES}),
        result_evidence_json TEXT
            CHECK(result_evidence_json IS NULL
                  OR length(result_evidence_json) BETWEEN 2 AND {_JSON_MAX_BYTES}),
        actor_id TEXT NOT NULL CHECK(length(actor_id) BETWEEN 1 AND {_TEXT_MAX}),
        status TEXT NOT NULL CHECK(status IN ('running','completed','failed','abandoned')),
        started_at REAL NOT NULL CHECK(typeof(started_at)='real' AND started_at >= 0),
        lease_until REAL NOT NULL CHECK(typeof(lease_until)='real'),
        result_id TEXT,
        disposition TEXT CHECK(disposition IS NULL OR length(disposition) BETWEEN 1 AND 64),
        disposed_at REAL CHECK(disposed_at IS NULL OR typeof(disposed_at)='real'),
        disposed_by TEXT CHECK(disposed_by IS NULL OR length(disposed_by) BETWEEN 1 AND {_TEXT_MAX})
    )""",
    f"""CREATE TABLE IF NOT EXISTS {_MARKER_TABLE} (
        id INTEGER PRIMARY KEY CHECK(id=1),
        initialized_at REAL NOT NULL CHECK(typeof(initialized_at)='real')
    )""",
    *(definition for _, definition in _TRIGGER_DEFINITIONS.values()),
    _UNIQUE_INDEX_DEFINITION,
)


class RegressionJobBusy(RuntimeError):
    """已有未过期回归任务在运行（唯一运行约束）。"""


def _norm_sql(sql: str | None) -> str:
    """仅折叠空白——**保留字符串大小写**（双审修正：全量 lower 会把
    WHERE status='RUNNING' 错认成 status='running'；比对基准是同一
    SQLite 参考库 sqlite_master 保留原大小写的 SQL，逐字比对）。"""
    return " ".join((sql or "").split())


def _index_profile(conn: sqlite3.Connection, table: str) -> dict[str, Any]:
    """PRAGMA index_list + index_xinfo 采集表上**全部**索引的结构画像：
    {name: (unique, origin, partial, columns)}——含 sqlite_master.sql 为
    NULL 的主键 autoindex（双审修正：不能依赖 sqlite_master 非空 SQL）；
    columns 按 seqno 取 (cid, name, desc, collate, key)，表达式索引的
    name 为 NULL、cid 为负，SQLite 两侧采集口径一致、可精确比对。"""
    profile: dict[str, Any] = {}
    for listing in conn.execute(f"PRAGMA index_list('{table}')"):
        name, unique, origin, partial = listing[1], listing[2], listing[3], listing[4]
        columns = []
        for info in conn.execute(f"PRAGMA index_xinfo('{name}')"):
            columns.append((info[1], info[2], info[3], info[4], info[5]))
        profile[name] = (unique, origin, partial, tuple(columns))
    return profile


_CANONICAL_CACHE: dict[str, Any] | None = None


def _canonical_objects() -> dict[str, Any]:
    """同一份可信 DDL 在临时内存库**实际执行**后读回的 SQLite 存储
    规范形式：表定义/触发器/用户索引的 SQL（保大小写、仅折叠空白）
    + 每表**全部索引**的 PRAGMA 结构画像（含 sql 为 NULL 的 autoindex，
    双审修正）。结果按模块缓存（DDL 为常量，规范形式确定）。"""
    global _CANONICAL_CACHE
    if _CANONICAL_CACHE is None:
        reference = sqlite3.connect(":memory:")
        try:
            for statement in _REPO_SCHEMA_STATEMENTS:
                reference.execute(statement)
            cache: dict[str, Any] = {"tables": {}, "triggers": {},
                                     "indexes": {}, "index_profiles": {}}
            for kind, bucket in (("table", "tables"), ("trigger", "triggers"),
                                 ("index", "indexes")):
                for row in reference.execute(
                    "SELECT name,tbl_name,sql FROM sqlite_master "
                    "WHERE type=? AND sql IS NOT NULL", (kind,)):
                    cache[bucket][row[0]] = (row[1], _norm_sql(row[2]))
            for table in (_JOBS_TABLE, _MARKER_TABLE):
                cache["index_profiles"][table] = _index_profile(reference, table)
            _CANONICAL_CACHE = cache
        finally:
            reference.close()
    return _CANONICAL_CACHE


def _bounded_text(value: Any, name: str, *, maximum: int = _TEXT_MAX) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= maximum:
        raise ValueError(f"{name} 无效（须为 1–{maximum} 字符文本）")
    return value


def _sha_text(value: Any, name: str) -> str:
    if (not isinstance(value, str) or len(value) != _SHA_LEN
            or any(ch not in "0123456789abcdef" for ch in value)):
        raise ValueError(f"{name} 无效（须为 {_SHA_LEN} 位十六进制摘要）")
    return value


def _bounded_json(value: Any, name: str, *, max_bytes: int = _JSON_MAX_BYTES) -> str:
    if name == "excluded_json" and not isinstance(value, list):
        raise ValueError("excluded 无效（须为字符串列表）")
    if name == "evidence_json" and not isinstance(value, dict):
        raise ValueError("evidence 无效（须为对象）")
    if name == "result_evidence_json" and not isinstance(value, dict):
        raise ValueError("终态证据无效（须为对象）")
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} 无法序列化") from exc
    if not 2 <= len(text.encode("utf-8")) <= max_bytes:
        raise ValueError(f"{name} 序列化超限（上限 {max_bytes} 字节）")
    return text


def _finite_number(value: Any, name: str, *, maximum: float,
                   allow_zero: bool = True) -> float:
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0
            or (value == 0 and not allow_zero) or value > maximum):
        raise ValueError(f"{name} 无效（须为有限数值且 ≤{maximum:g}）")
    return float(value)


class RegressionJobRepository:
    """实验性持久回归任务仓库（零挂接；详见模块 docstring）。"""

    @staticmethod
    def _require_conn(conn: sqlite3.Connection) -> None:
        """连接契约（写方法统一前置校验）：①调用方已开启显式写事务；
        ②row_factory=sqlite3.Row——方法按名取列（row["字段"]），默认
        tuple 不受支持，fail-fast 而非隐式错位。"""
        RegressionJobRepository._require_row_factory(conn)
        if not conn.in_transaction:
            raise RuntimeError("回归任务仓库操作要求调用方已开启显式事务")

    @staticmethod
    def _require_row_factory(conn: sqlite3.Connection) -> None:
        if conn.row_factory is not sqlite3.Row:
            raise RuntimeError("回归任务仓库要求连接 row_factory=sqlite3.Row"
                               "（方法按名取列）")

    @staticmethod
    def ensure_repository(conn: sqlite3.Connection) -> dict[str, Any]:
        """任务/标记成对校验 + **精确定义比对**（触发器/用户索引与可信
        完整定义逐字比对并核对所属表）+ **全部索引 PRAGMA 结构画像等值**
        （含 sqlite_master.sql 为 NULL 的主键 autoindex；本仓库域内任何
        未知索引/触发器都拒绝）。全新库同事务建库。返回
        {"created": bool}。结构损坏/被篡改一律 RuntimeError（fail-closed，
        不自动补装）。"""
        RegressionJobRepository._require_conn(conn)
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
            f"('{_JOBS_TABLE}','{_MARKER_TABLE}')")}
        jobs_present = _JOBS_TABLE in tables
        marker_present = _MARKER_TABLE in tables
        if jobs_present != marker_present:
            raise RuntimeError("回归任务仓库结构不完整（任务表/标记恰缺其一），需离线核查")
        if not jobs_present:
            # 全新库（诚实边界：jobs+marker+标记行被整体删除时与此不可区分）
            for statement in _REPO_SCHEMA_STATEMENTS:
                conn.execute(statement)
            conn.execute(f"INSERT INTO {_MARKER_TABLE}(id,initialized_at) VALUES (1,?)",
                         (time.time(),))
            return {"created": True}
        marker_row = conn.execute(
            f"SELECT initialized_at FROM {_MARKER_TABLE} WHERE id=1").fetchone()
        if marker_row is None:
            raise RuntimeError("回归任务标记行缺失，需离线核查")
        canonical = _canonical_objects()
        # 表定义逐字（保大小写）比对
        for table_name, (expected_tbl, expected_sql) in canonical["tables"].items():
            table_row = conn.execute(
                "SELECT tbl_name,sql FROM sqlite_master WHERE type='table' AND name=?",
                (table_name,)).fetchone()
            if table_row is None or table_row[0] != expected_tbl \
                    or _norm_sql(table_row[1]) != expected_sql:
                raise RuntimeError(f"回归任务表定义不符或缺失（{table_name}），需离线核查")
        marker_row = conn.execute(
            f"SELECT initialized_at FROM {_MARKER_TABLE} WHERE id=1").fetchone()
        if marker_row is None:
            raise RuntimeError("回归任务标记行缺失，需离线核查")
        triggers = {row[0]: (row[1], _norm_sql(row[2])) for row in conn.execute(
            "SELECT name,tbl_name,sql FROM sqlite_master WHERE type='trigger' "
            f"AND tbl_name IN ('{_JOBS_TABLE}','{_MARKER_TABLE}')")}
        unknown = sorted(name for name in triggers
                         if name not in _TRIGGER_DEFINITIONS)
        if unknown:
            raise RuntimeError("回归任务仓库存在未知触发器（%s），需离线核查"
                               % ",".join(unknown))
        for name, _ in _TRIGGER_DEFINITIONS.items():
            entry = triggers.get(name)
            expected_tbl_name, expected_sql = canonical["triggers"][name]
            if entry is None or entry[0] != expected_tbl_name \
                    or entry[1] != expected_sql:
                raise RuntimeError(
                    f"回归任务触发器定义不符或缺失（{name}），需离线核查")
        # 用户索引（sql 非空）：未知/缺失/定义不符三路逐一拒绝
        user_indexes = {row[0]: (row[1], _norm_sql(row[2])) for row in conn.execute(
            "SELECT name,tbl_name,sql FROM sqlite_master WHERE type='index' "
            "AND sql IS NOT NULL "
            f"AND tbl_name IN ('{_JOBS_TABLE}','{_MARKER_TABLE}')")}
        unknown_indexes = sorted(name for name in user_indexes
                                 if name not in canonical["indexes"])
        if unknown_indexes:
            raise RuntimeError("回归任务仓库存在未知索引（%s），需离线核查"
                               % ",".join(unknown_indexes))
        missing_indexes = sorted(name for name in canonical["indexes"]
                                 if name not in user_indexes)
        if missing_indexes:
            raise RuntimeError("回归任务仓库索引缺失（%s），需离线核查"
                               % ",".join(missing_indexes))
        for name, (expected_tbl_name, expected_sql) in canonical["indexes"].items():
            entry = user_indexes[name]
            if entry[0] != expected_tbl_name or entry[1] != expected_sql:
                raise RuntimeError(
                    f"回归任务索引定义不符（{name}），需离线核查")
        # 全部索引（含 sql 为 NULL 的 autoindex）：PRAGMA 结构画像与参考
        # 库逐表精确等值——名称/unique/origin/partial/列结构任何差异即拒
        for table_name, expected_profile in canonical["index_profiles"].items():
            actual_profile = _index_profile(conn, table_name)
            if set(actual_profile) != set(expected_profile):
                raise RuntimeError(
                    f"回归任务仓库索引集合与参考不一致（{table_name}），需离线核查")
            if actual_profile != expected_profile:
                raise RuntimeError(
                    f"回归任务索引属性或列结构不符（{table_name}），需离线核查")
        # 显式断言 one_running：UNIQUE + origin=c + partial=1（清晰报错）
        one_running_profile = canonical["index_profiles"][_JOBS_TABLE][_UNIQUE_INDEX]
        if one_running_profile[:3] != (1, "c", 1):
            raise RuntimeError("回归任务唯一运行索引属性不符"
                               "（须 CREATE 产生的 UNIQUE 部分索引），需离线核查")
        return {"created": False}

    @staticmethod
    def _pending_disposal_ids(conn: sqlite3.Connection) -> list[str]:
        return [row[0] for row in conn.execute(
            f"SELECT id FROM {_JOBS_TABLE} "
            "WHERE status='abandoned' AND disposition IS NULL ORDER BY started_at")]

    @staticmethod
    def start_job(conn: sqlite3.Connection, *, candidate_id: str,
                  candidate_sha256: str, base_generation: int,
                  recovery_generation: int, input_manifest_sha256: str,
                  excluded: list[str], evidence: dict[str, Any],
                  actor_id: str, now: float, lease_seconds: float) -> dict[str, Any]:
        """启动回归任务。返回：
        - {"started": True, "job_id", "lease_until", "expire_alerts": []}
        - {"started": False, "outcome": "expired_blocked", "job_id",
           "expire_alerts": [...]}——发现过期回归 running 行：仅置
          abandoned（持久标记）并阻断，不创建新任务；
        - {"started": False, "outcome": "abandoned_pending_disposal",
           "job_ids": [...]}——存在**未处置 abandoned 行**：持续阻断；
        - {"started": False, "outcome": "gold_expired_blocked",
           "gold_job_id", "alerts"}——M1 双向互斥：发现**过期金标任务**，
          已在本事务内按金标域语义清理（abandoned + control 落闸，
          last_job_id=金标 id），提交后须处置；不创建回归任务。
          未过期金标运行中 → RegressionJobBusy（无写入）。
          **提交不是处置**：模块不提供任何自动解除、没有任何写入
          disposition 的方法（恢复途径属未来离线工具，未实现）；
          abandoned 不证明旧进程已结束、非清场证明。

        事务诚实边界：标记写入后本方法自身不再抛业务异常；调用方回滚
        或连接失败时标记随之回滚——模块不承诺跨回滚存活。"""
        RegressionJobRepository._require_conn(conn)
        # 入参验证先于一切修改（类型/有限时间/长度/JSON 上限）
        _bounded_text(candidate_id, "candidate_id")
        _sha_text(candidate_sha256, "candidate_sha256")
        if isinstance(base_generation, bool) or not isinstance(base_generation, int) \
                or base_generation < 1:
            raise ValueError("规则基线代次无效")
        if isinstance(recovery_generation, bool) or not isinstance(recovery_generation, int) \
                or recovery_generation < 0:
            raise ValueError("恢复代次无效")
        _sha_text(input_manifest_sha256, "input_manifest_sha256")
        excluded_json = _bounded_json(excluded, "excluded_json")
        evidence_json = _bounded_json(evidence, "evidence_json")
        _bounded_text(actor_id, "actor_id")
        now_f = _finite_number(now, "now", maximum=_TIME_MAX)
        lease = _finite_number(lease_seconds, "lease_seconds",
                               maximum=_LEASE_MAX, allow_zero=False)
        RegressionJobRepository.ensure_repository(conn)
        running = conn.execute(
            f"SELECT id,lease_until FROM {_JOBS_TABLE} WHERE status='running' "
            "ORDER BY started_at DESC LIMIT 1").fetchone()
        if running is not None:
            if running["lease_until"] > now_f:
                raise RegressionJobBusy("已有未过期回归任务在运行")
            # 过期：仅标记 abandoned 并阻断（持久标记随调用方事务提交；
            # 本方法此后只返回，不制造新失败路径）
            conn.execute(f"UPDATE {_JOBS_TABLE} SET status='abandoned' "
                         "WHERE id=? AND status='running'", (running["id"],))
            return {"started": False, "outcome": "expired_blocked",
                    "job_id": running["id"],
                    "expire_alerts": [{"kind": "expired_job_abandoned",
                                       "job_id": running["id"]}]}
        pending = RegressionJobRepository._pending_disposal_ids(conn)
        if pending:
            return {"started": False, "outcome": "abandoned_pending_disposal",
                    "job_ids": pending, "expire_alerts": []}
        # M1 双向互斥（同 BEGIN IMMEDIATE 事务）：未完成金标任务阻断——
        # 未过期运行中 → busy（无写入）；过期金标 → 本事务内按金标域
        # 语义清理（abandoned + control 落闸，last_job_id=金标 id），
        # 按仓库「标记写入后只返回」协议阻断（调用方提交后处置），
        # 不创建回归任务
        gold_block = gold_block_state_and_cleanup(conn, now_f)
        if gold_block is not None:
            if gold_block["kind"] == "running":
                raise RegressionJobBusy("已有金标验证任务在运行")
            if gold_block["kind"] == "control_blocked":
                # 金标闸已落（历史过期/异常）：无 job 可引用，拒绝即可
                return {"started": False, "outcome": "gold_control_blocked",
                        "alerts": [], "expire_alerts": []}
            return {"started": False, "outcome": "gold_expired_blocked",
                    "gold_job_id": gold_block["job_id"],
                    "alerts": gold_block["alerts"], "expire_alerts": []}
        job_id = uuid.uuid4().hex
        lease_until = now_f + lease
        try:
            conn.execute(
                f"INSERT INTO {_JOBS_TABLE} "
                "(id,candidate_id,candidate_sha256,base_generation,recovery_generation,"
                "input_manifest_sha256,excluded_json,evidence_json,result_evidence_json,"
                "actor_id,status,started_at,lease_until,result_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,'running',?,?,NULL)", (
                    job_id, candidate_id, candidate_sha256, base_generation,
                    recovery_generation, input_manifest_sha256,
                    excluded_json, evidence_json, None, actor_id,
                    now_f, lease_until,
                ))
        except sqlite3.IntegrityError as exc:
            raise RegressionJobBusy("已有回归任务在运行（唯一运行约束）") from exc
        return {"started": True, "job_id": job_id,
                "lease_until": lease_until, "expire_alerts": []}

    @staticmethod
    def finish_job(conn: sqlite3.Connection, *, job_id: str, actor_id: str,
                   now: float, outcome: str, result_id: str | None = None,
                   result_evidence: dict[str, Any] | None = None) -> dict[str, Any]:
        """终态转移。返回
        {"job_id","outcome": "completed"|"failed"|"expired","expire_alerts"}。

        租约已过 → 置 abandoned（未处置持久标记，将持续阻断后续 start）
        + alerts，**不写终态证据**、outcome="expired"。completed 必须携带
        result_id 与非空终态证据（触发器层强制）；failed 两者必须为空。"""
        RegressionJobRepository._require_conn(conn)
        _bounded_text(job_id, "job_id")
        _bounded_text(actor_id, "actor_id")
        if outcome not in ("completed", "failed"):
            raise ValueError("回归任务终态无效")
        now_f = _finite_number(now, "now", maximum=_TIME_MAX)
        RegressionJobRepository.ensure_repository(conn)
        row = conn.execute(
            f"SELECT id,actor_id,status,lease_until FROM {_JOBS_TABLE} WHERE id=?",
            (job_id,)).fetchone()
        if row is None:
            raise ValueError("回归任务不存在")
        if row["status"] != "running":
            raise ValueError("回归任务不在运行态")
        if row["actor_id"] != actor_id:
            raise ValueError("回归任务终态只允许原发起账户提交")
        if row["lease_until"] <= now_f:
            conn.execute(f"UPDATE {_JOBS_TABLE} SET status='abandoned' "
                         "WHERE id=? AND status='running'", (job_id,))
            return {"job_id": job_id, "outcome": "expired",
                    "expire_alerts": [{"kind": "expired_job_abandoned",
                                       "job_id": job_id}]}
        if outcome == "completed":
            # 先判「携带齐全」（文案契约：终态证据须为**非空**对象），
            # 再做格式校验
            if (not result_id or not isinstance(result_evidence, dict)
                    or not result_evidence):
                raise ValueError("completed 必须携带结果 id 与非空终态证据")
            _bounded_text(result_id, "result_id")
            result_evidence_json = _bounded_json(result_evidence, "result_evidence_json")
        else:
            if result_id is not None or result_evidence is not None:
                raise ValueError("failed 不得携带结果 id 或终态证据")
            result_id = None
            result_evidence_json = None
        conn.execute(
            f"UPDATE {_JOBS_TABLE} SET status=?, result_id=?, result_evidence_json=? "
            "WHERE id=? AND status='running'",
            (outcome, result_id, result_evidence_json, job_id))
        return {"job_id": job_id, "outcome": outcome, "expire_alerts": []}

    @staticmethod
    def abandon_job(conn: sqlite3.Connection, *, job_id: str, actor_id: str,
                    now: float) -> dict[str, Any]:
        """受控废弃（独立小块新增，codex 复核裁定）：运行中任务在**进程
        清理不确定/超时**时的持久阻断路径——finish_job 不接受 abandoned
        （completed/failed 之外一律拒绝），本方法是唯一显式废弃 API。

        契约（与 start/finish 同型）：
        - 显式事务 + Row（_require_conn）；
        - 仅原发起账户；仅 running 行（含租约已过期——与过期语义一致，
          仍是 abandoned）；
        - **不写 disposition/disposed_at/disposed_by**（处置通道不属于
          本方法；未处置 abandoned 此后持续阻断，无自动解除）；
        - running→abandoned 由状态机触发器放行（绑定列强制不变）；
        - 标记写入后本方法自身不再抛业务异常（同 finish 协议）。
        返回 {"job_id","outcome":"abandoned","alerts":[...]}。"""
        RegressionJobRepository._require_conn(conn)
        _bounded_text(job_id, "job_id")
        _bounded_text(actor_id, "actor_id")
        _finite_number(now, "now", maximum=_TIME_MAX)
        RegressionJobRepository.ensure_repository(conn)
        row = conn.execute(
            f"SELECT id,actor_id,status FROM {_JOBS_TABLE} WHERE id=?",
            (job_id,)).fetchone()
        if row is None:
            raise ValueError("回归任务不存在")
        if row["status"] != "running":
            raise ValueError("回归任务不在运行态")
        if row["actor_id"] != actor_id:
            raise ValueError("回归任务废弃只允许原发起账户提交")
        conn.execute(f"UPDATE {_JOBS_TABLE} SET status='abandoned' "
                     "WHERE id=? AND status='running'", (job_id,))
        return {"job_id": job_id, "outcome": "abandoned",
                "alerts": [{"kind": "experiment_abandoned", "job_id": job_id}]}

    @staticmethod
    def expire_stale_jobs(conn: sqlite3.Connection, *, now: float) -> list[dict[str, Any]]:
        """显式过期清理：全部过期 running 行置 abandoned（未处置持久
        标记——此后持续阻断 start），返回告警列表（提交成功后才可消费）。"""
        RegressionJobRepository._require_conn(conn)
        now_f = _finite_number(now, "now", maximum=_TIME_MAX)
        RegressionJobRepository.ensure_repository(conn)
        rows = conn.execute(
            f"SELECT id FROM {_JOBS_TABLE} WHERE status='running' AND lease_until<=?",
            (now_f,)).fetchall()
        alerts: list[dict[str, Any]] = []
        for row in rows:
            conn.execute(f"UPDATE {_JOBS_TABLE} SET status='abandoned' "
                         "WHERE id=? AND status='running'", (row["id"],))
            alerts.append({"kind": "expired_job_abandoned", "job_id": row["id"]})
        return alerts

    @staticmethod
    def list_pending_disposal(conn: sqlite3.Connection) -> list[dict[str, Any]]:
        """未处置 abandoned 行清单（只读；供未来离线处置工具审阅——
        本模块没有任何写入 disposition 的方法）。不要求事务，仍要求
        row_factory=sqlite3.Row。"""
        RegressionJobRepository._require_row_factory(conn)
        rows = conn.execute(
            f"SELECT * FROM {_JOBS_TABLE} "
            "WHERE status='abandoned' AND disposition IS NULL ORDER BY started_at"
        ).fetchall()
        return [{key: row[key] for key in row.keys()} for row in rows]

    @staticmethod
    def get_running(conn: sqlite3.Connection, *, now: float) -> dict[str, Any] | None:
        """当前 running 行（含是否已过租约的如实标注）；只读（不要求
        事务，仍要求 row_factory=sqlite3.Row）。"""
        RegressionJobRepository._require_row_factory(conn)
        now_f = _finite_number(now, "now", maximum=_TIME_MAX)
        row = conn.execute(
            f"SELECT * FROM {_JOBS_TABLE} WHERE status='running' "
            "ORDER BY started_at DESC LIMIT 1").fetchone()
        if row is None:
            return None
        result = {key: row[key] for key in ("id", "candidate_id", "candidate_sha256",
                                            "base_generation", "recovery_generation",
                                            "input_manifest_sha256", "excluded_json",
                                            "actor_id", "started_at", "lease_until")}
        result["lease_expired"] = bool(row["lease_until"] <= now_f)
        return result

    @staticmethod
    def get_job(conn: sqlite3.Connection, job_id: str) -> dict[str, Any] | None:
        """按 id 取任务全字段（只读；不要求事务，仍要求
        row_factory=sqlite3.Row）。"""
        RegressionJobRepository._require_row_factory(conn)
        row = conn.execute(
            f"SELECT * FROM {_JOBS_TABLE} WHERE id=?", (job_id,)).fetchone()
        if row is None:
            return None
        return {key: row[key] for key in row.keys()}

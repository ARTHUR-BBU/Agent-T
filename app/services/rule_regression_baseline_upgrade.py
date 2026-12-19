"""旧版（c6867ef）两列表 nodeid 基线库 → 三元组键控结构的离线升级（实验维护组件）。

按 boss 指令的最小安全设计：
- **仅操作用户指定的源副本**：源以读写锁（BEGIN IMMEDIATE 阻并发写）+
  只读快照（`_snapshot`）进入临时目录——**源文件字节不被本组件改动**；
  全部修改发生在临时输出文件的单一事务内，成功才原子发布全新目标目录
  （目标已存在拒绝）；任何失败 → 临时文件丢弃、无目标、源未动。
- **不猜测归属**：旧冻结/落档行不含候选身份，**无法安全归属——不猜测、
  不自动授予**：旧行整体原样归档到 `*_legacy_v1` 表（逐行摘要核验，损
  坏即拒绝），新结构表**从空开始**——实验在升级后的库上拒绝（无冻结
  基线），重建路径 = 逐候选 `freeze_expected_nodeids` 重新冻结（实验
  对照口径，来源审批挂账）。**升级不制造任何可发布证据**。
- **保留完整历史/审计/安全闸/证据**：输出从源整库快照起步，仅改名两
  张基线表、替换其触发器、创建新结构表；其余全部对象与数据原样；完成
  后 `ensure_tables` 严格核验 + integrity/foreign_key 检查。
- **结构 fail-closed**：源两表必须恰为初版 DDL（逐字比对；已是新结构
  → 拒绝「无需升级」；单表/未知结构 → 拒绝）；触发器恰为初版五件；
  行摘要不符 → 拒绝。

诚实边界（逐条）：
- `isolation_confirmed` 是**操作者断言**：组件无法证明源副本非生产库；
  只读+快照保证源文件字节不被本组件改动，但快照非跨库原子（建议停服
  拷贝后再升级）。**旧结构库存量存在与否未经盘点**——不得断言旧结构
  库不存在；
- 归档表防篡改触发器随升级重建（UPDATE/DELETE/覆盖拒绝）；摘要核验
  只检偶然损坏，不防恶意改库（沿基线模块口径，库外锚定挂账）；
- 升级动作本身**无审计行/审批流**（离线维护组件，无账户会话；归档表
  与输出报告即证据，挂账）；
- 实验组件边界不变：不写正式成绩、不接发布、不产发布凭据。
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from app.services import rule_regression_baseline
from app.services.account_review_migration import _publish_directory, _reference
from app.services.migration_inspection import _snapshot
from app.services.rule_regression_baseline import _norm_sql

_DATABASE_FILENAME = "agent-t.sqlite"

# —— 初版（c6867ef）结构逐字常量：仅用于源校验与归档，不得用于新建 ——

_LEGACY_BASELINE_TABLE = "rule_regression_scope_baseline"
_LEGACY_COLLECTED_TABLE = "rule_regression_collected_nodeids"

_LEGACY_BASELINE_DDL = (
    f"CREATE TABLE {_LEGACY_BASELINE_TABLE} ("
    "scope_sha256 TEXT NOT NULL CHECK(length(scope_sha256)=64), "
    "input_manifest_sha256 TEXT NOT NULL "
    "CHECK(length(input_manifest_sha256)=64), "
    "nodeids_json TEXT NOT NULL CHECK(length(nodeids_json) BETWEEN 2 AND "
    "2097152), "
    "nodeids_sha256 TEXT NOT NULL CHECK(length(nodeids_sha256)=64), "
    "frozen_at REAL NOT NULL, "
    "frozen_by TEXT NOT NULL CHECK(length(frozen_by) BETWEEN 1 AND 128), "
    "PRIMARY KEY (scope_sha256, input_manifest_sha256))"
)
_LEGACY_COLLECTED_DDL = (
    f"CREATE TABLE {_LEGACY_COLLECTED_TABLE} ("
    "result_id TEXT NOT NULL PRIMARY KEY "
    "CHECK(length(result_id) BETWEEN 1 AND 64), "
    "scope_sha256 TEXT NOT NULL CHECK(length(scope_sha256)=64), "
    "input_manifest_sha256 TEXT NOT NULL "
    "CHECK(length(input_manifest_sha256)=64), "
    "nodeids_json TEXT NOT NULL CHECK(length(nodeids_json) BETWEEN 2 AND "
    "2097152), "
    "nodeids_sha256 TEXT NOT NULL CHECK(length(nodeids_sha256)=64), "
    "recorded_at REAL NOT NULL)"
)

# 触发器名 → 初版表名（显式配对，不做 SQL 文本解析）
_LEGACY_TRIGGER_TABLES: dict[str, str] = {
    "rule_regression_baseline_no_update": _LEGACY_BASELINE_TABLE,
    "rule_regression_baseline_no_delete": _LEGACY_BASELINE_TABLE,
    "rule_regression_collected_no_update": _LEGACY_COLLECTED_TABLE,
    "rule_regression_collected_no_delete": _LEGACY_COLLECTED_TABLE,
    "rule_regression_collected_no_replace": _LEGACY_COLLECTED_TABLE,
}


def _legacy_trigger_ddl(name: str, table: str) -> str:
    """初版触发器 DDL（逐字，仅表名按配对注入）。"""
    if name.endswith("_no_replace"):
        return (
            f"CREATE TRIGGER {name} BEFORE INSERT ON {table} "
            f"WHEN EXISTS (SELECT 1 FROM {table} "
            f"WHERE result_id=NEW.result_id) "
            "BEGIN SELECT RAISE(ABORT, "
            "'收集集合落档为追加式，不允许覆盖同一成绩标识（含 INSERT OR REPLACE）'); END")
    if "_baseline_" in name:
        message = ("冻结基线不允许 UPDATE（覆盖式再冻结走维护函数 "
                   "INSERT OR REPLACE）" if name.endswith("no_update")
                   else "冻结基线不允许 DELETE")
    else:
        message = ("收集集合落档为追加式，不允许 UPDATE"
                   if name.endswith("no_update")
                   else "收集集合落档为追加式，不允许 DELETE")
    event = "UPDATE" if name.endswith("no_update") else "DELETE"
    return (f"CREATE TRIGGER {name} BEFORE {event} ON {table} "
            f"BEGIN SELECT RAISE(ABORT, '{message}'); END")


# 归档表（改名保留原始列与数据；列结构与初版逐字相同，仅表名不同）
_ARCHIVE_BASELINE_TABLE = _LEGACY_BASELINE_TABLE + "_legacy_v1"
_ARCHIVE_COLLECTED_TABLE = _LEGACY_COLLECTED_TABLE + "_legacy_v1"
_ARCHIVE_BASELINE_DDL = _LEGACY_BASELINE_DDL.replace(
    _LEGACY_BASELINE_TABLE, _ARCHIVE_BASELINE_TABLE)
_ARCHIVE_COLLECTED_DDL = _LEGACY_COLLECTED_DDL.replace(
    _LEGACY_COLLECTED_TABLE, _ARCHIVE_COLLECTED_TABLE)
_ARCHIVE_DDL = (_ARCHIVE_BASELINE_DDL, _ARCHIVE_COLLECTED_DDL)
_ARCHIVE_TABLES = (_ARCHIVE_BASELINE_TABLE, _ARCHIVE_COLLECTED_TABLE)

# 归档防篡改触发器（新建；UPDATE/DELETE 拒绝 + **BEFORE INSERT 同键
# 存在性拒绝**——独立审核复现：默认 recursive_triggers=0 下 INSERT OR
# REPLACE 的内部删除不触发 DELETE 触发器，基线归档表（复合主键）与收
# 集归档表（result_id 主键）都须存在性检查补强）
_ARCHIVE_TRIGGER_TABLES: dict[str, str] = {
    "legacy_baseline_no_update": _ARCHIVE_BASELINE_TABLE,
    "legacy_baseline_no_delete": _ARCHIVE_BASELINE_TABLE,
    "legacy_collected_no_update": _ARCHIVE_COLLECTED_TABLE,
    "legacy_collected_no_delete": _ARCHIVE_COLLECTED_TABLE,
}
# 覆盖拒绝（同键存在性检查）：表 → 主键列
_ARCHIVE_REPLACE_TRIGGERS: dict[str, tuple[str, tuple[str, ...]]] = {
    "legacy_baseline_no_replace": (
        _ARCHIVE_BASELINE_TABLE,
        ("scope_sha256", "input_manifest_sha256")),
    "legacy_collected_no_replace": (
        _ARCHIVE_COLLECTED_TABLE, ("result_id",)),
}


def _archive_trigger_ddl(name: str, table: str) -> str:
    """归档防篡改触发器 DDL（消息标明归档只读；覆盖拒绝经 BEFORE
    INSERT 同键存在性检查——默认 recursive_triggers=0 下 REPLACE 的
    内部删除不触发 DELETE 触发器，DELETE 触发器挡不住）。"""
    if name in _ARCHIVE_REPLACE_TRIGGERS:
        key_columns = _ARCHIVE_REPLACE_TRIGGERS[name][1]
        condition = " AND ".join(f"{column}=NEW.{column}"
                                 for column in key_columns)
        return (
            f"CREATE TRIGGER {name} BEFORE INSERT ON {table} "
            f"WHEN EXISTS (SELECT 1 FROM {table} WHERE {condition}) "
            "BEGIN SELECT RAISE(ABORT, '归档表只读（覆盖已存在行拒绝）'); END")
    event = "UPDATE" if name.endswith("no_update") else "DELETE"
    return (f"CREATE TRIGGER {name} BEFORE {event} ON {table} "
            "BEGIN SELECT RAISE(ABORT, '归档表只读（"
            + ("UPDATE" if event == "UPDATE" else "DELETE")
            + " 拒绝）'); END")


def _archive_trigger_pairs() -> dict[str, str]:
    """全部归档触发器名 → 所属归档表（拒绝类 + 覆盖类）。"""
    return {**_ARCHIVE_TRIGGER_TABLES,
            **{name: table for name, (table, _key_columns)
               in _ARCHIVE_REPLACE_TRIGGERS.items()}}


def create_archive_reference_objects(conn: sqlite3.Connection) -> None:
    """迁移参考库/升级流程用：建归档两表（初版列结构、归档表名，空表）
    + 七件防篡改触发器（UPDATE/DELETE 拒绝 + 同键覆盖拒绝）——升级后
    的库经通用迁移时结构核验可识别归档对象。"""
    for statement in _ARCHIVE_DDL:
        conn.execute(statement)
    for name, table in _archive_trigger_pairs().items():
        conn.execute(_archive_trigger_ddl(name, table))


def _legacy_objects(conn: sqlite3.Connection) -> dict[str, tuple[str, str]]:
    rows = conn.execute(
        "SELECT name,tbl_name,sql FROM sqlite_master WHERE "
        f"(type='table' AND name IN ('{_LEGACY_BASELINE_TABLE}',"
        f"'{_LEGACY_COLLECTED_TABLE}')) "
        f"OR (type='trigger' AND tbl_name IN ('{_LEGACY_BASELINE_TABLE}',"
        f"'{_LEGACY_COLLECTED_TABLE}'))").fetchall()
    return {row[0]: (row[1], _norm_sql(row[2])) for row in rows}


# 基线域四表（结构由本模块初版/当前校验负责，基础设施同源核验排除）
_BASELINE_DOMAIN_TABLES = {_LEGACY_BASELINE_TABLE, _LEGACY_COLLECTED_TABLE,
                           _ARCHIVE_BASELINE_TABLE, _ARCHIVE_COLLECTED_TABLE}

# 账户必备基础表（独立审核：AccountStore bootstrap 实际建表集合——含
# session/审计/限流；缺一即非可升级账户库，fail-closed）+ 验证三表。
# 可选业务表（ owned_ask_attempts、rule_full_regression_results 等懒建
# 表）保持可选——存在则须逐字匹配，缺失不拒绝。
_REQUIRED_INFRASTRUCTURE_TABLES = frozenset({
    "account_users", "account_sessions", "account_login_attempts",
    "account_login_budget", "account_audit",
    "rule_validation_control", "rule_validation_jobs",
    "rule_validation_results",
})


def _validate_account_infrastructure(conn: sqlite3.Connection,
                                     reference_account: Path) -> None:
    """账户/验证基础设施**同源严格结构核验**（独立审核：仅查表名+控制
    行可被伪库骗过；缺 account_sessions 曾被接受）：复用通用迁移的可
    信参考库（与运行时建库同源生成）与 `_check_schema` 的逐字比较逻辑
    ，排除基线域四表（其结构由本模块初版/当前校验负责）。必备基础表
    缺一（含 session/审计/限流）、假结构、验证三表不完整、安全闸触发
    器缺失或被改——一律 fail-closed；可选业务表存在则逐字匹配、缺失
    不拒绝。"""
    from app.services.account_review_migration import (
        _ACCOUNT_TABLES,
        _objects,
    )
    from app.services.account_review_migration import _open
    with closing(_open(reference_account)) as ref:
        actual_all = _objects(conn)
        trusted_all = _objects(ref)
    actual = {key: value for key, value in actual_all.items()
              if value[0] not in _BASELINE_DOMAIN_TABLES}
    trusted = {key: value for key, value in trusted_all.items()
               if value[0] not in _BASELINE_DOMAIN_TABLES}
    tables = {name for kind, name in actual if kind == "table"}
    missing_required = sorted(_REQUIRED_INFRASTRUCTURE_TABLES - tables)
    if missing_required:
        raise RuntimeError("源缺少账户必备基础表（%s）——不是可升级的账"
                           "户库，需离线核查" % ",".join(missing_required))
    if not tables <= (set(_ACCOUNT_TABLES) - _BASELINE_DOMAIN_TABLES):
        raise RuntimeError("源包含未知表（非可升级账户库）")
    for key, value in actual.items():
        if key[0] not in {"table", "index", "trigger"} or key not in trusted \
                or trusted[key] != value:
            raise RuntimeError("源数据库结构不受支持（同源核验）")
    if any(key not in actual for key, (table, _sql) in trusted.items()
           if table in tables):
        raise RuntimeError("源数据库缺少必要的索引或触发器（同源核验）")
    if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise RuntimeError("源数据库完整性检查失败")


def _validate_legacy_source(conn: sqlite3.Connection,
                            reference_account: Path) -> dict[str, int]:
    """源校验（fail-closed）：①基础设施**同源严格结构核验**（账户表/
    验证三表/安全闸触发器逐字比对+控制行——空文件/伪库不得报升级成
    功）；②归档表存在即拒绝（已升级或结构不完整，不重复升级）；③两
    表恰为初版 DDL（已是新结构=「无需升级」拒绝；恰缺其一/未知结构=
    拒绝）；④触发器恰为初版五件；⑤行摘要逐行核验（偶然损坏拒绝，不
    修改任何行）。返回行数统计。"""
    # ① 同源严格结构核验（伪库/缺表/假列/触发器缺失在此拒绝）
    _validate_account_infrastructure(conn, reference_account)
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    if conn.execute("SELECT 1 FROM rule_validation_control WHERE id=1"
                    ).fetchone() is None:
        raise RuntimeError("验证安全闸控制行缺失（id=1），需离线核查")
    # ② 归档表存在即拒绝
    archive_present = sorted(set(_ARCHIVE_TABLES) & tables)
    if archive_present:
        raise RuntimeError("源已含归档表（%s）——疑似已升级或结构不完整，"
                           "本组件不重复升级" % ",".join(archive_present))
    objects = _legacy_objects(conn)
    baseline_sql = objects.get(_LEGACY_BASELINE_TABLE)
    collected_sql = objects.get(_LEGACY_COLLECTED_TABLE)
    if baseline_sql is None and collected_sql is None:
        return {"baseline_rows": 0, "collected_rows": 0, "fresh": 1}
    if baseline_sql is None or collected_sql is None:
        raise RuntimeError("初版基线两表恰缺其一，需离线核查")
    current = {
        _LEGACY_BASELINE_TABLE:
            _norm_sql(rule_regression_baseline._BASELINE_DDL),
        _LEGACY_COLLECTED_TABLE:
            _norm_sql(rule_regression_baseline._COLLECTED_DDL),
    }
    legacy = {
        _LEGACY_BASELINE_TABLE: _norm_sql(_LEGACY_BASELINE_DDL),
        _LEGACY_COLLECTED_TABLE: _norm_sql(_LEGACY_COLLECTED_DDL),
    }
    for name in (_LEGACY_BASELINE_TABLE, _LEGACY_COLLECTED_TABLE):
        actual = objects[name][1]
        if actual == current[name]:
            raise RuntimeError("源库已是当前结构，无需升级")
        if actual != legacy[name]:
            raise RuntimeError(f"源表结构既非初版亦非当前（{name}），"
                               "需离线核查")
    unknown = sorted(
        name for name in objects
        if name not in _LEGACY_TRIGGER_TABLES
        and name not in (_LEGACY_BASELINE_TABLE, _LEGACY_COLLECTED_TABLE))
    if unknown:
        raise RuntimeError("初版基线表存在未知触发器（%s），需离线核查"
                           % ",".join(unknown))
    for name, table in _LEGACY_TRIGGER_TABLES.items():
        entry = objects.get(name)
        expected = (table, _norm_sql(_legacy_trigger_ddl(name, table)))
        if entry is None or entry[0] != expected[0] or entry[1] != expected[1]:
            raise RuntimeError(f"初版触发器定义不符或缺失（{name}），"
                               "需离线核查")
    counts: dict[str, int] = {}
    for table in (_LEGACY_BASELINE_TABLE, _LEGACY_COLLECTED_TABLE):
        rows = conn.execute(
            f"SELECT nodeids_json, nodeids_sha256 FROM {table}").fetchall()
        for nodeids_json, nodeids_sha256 in rows:
            try:
                nodeids = json.loads(nodeids_json)
            except (ValueError, TypeError) as exc:
                raise RuntimeError(f"初版行清单损坏（{table}）") from exc
            if (not isinstance(nodeids, list)
                    or not all(isinstance(item, str) for item in nodeids)
                    or rule_regression_baseline.nodeids_digest(nodeids)
                    != nodeids_sha256):
                raise RuntimeError(f"初版行摘要不符（{table}），需离线核查")
        counts[table] = len(rows)
    return {"baseline_rows": counts[_LEGACY_BASELINE_TABLE],
            "collected_rows": counts[_LEGACY_COLLECTED_TABLE], "fresh": 0}


@contextmanager
def _lock_copy(path: Path):
    """源副本写锁（BEGIN IMMEDIATE 阻并发写；锁本身不写内容）。"""
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True,
                                 timeout=1)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        yield


def create_baseline_keyed_copy(source_path: Path, target_path: Path, *,
                               isolation_confirmed: bool) -> dict[str, Any]:
    """离线升级入口（实验维护组件，无 HTTP 路由）：把初版两列表基线库
    的隔离副本升级为三元组键控结构。仅读源（快照前加写锁阻并发写），
    输出为全新目录（agent-t.sqlite，原子发布）；失败时源副本与目标均
    不被破坏。旧基线无法安全归属候选——原样归档，新表从空开始（重建
    路径见模块 docstring）。"""
    if isolation_confirmed is not True:
        raise ValueError("需要操作者确认源为隔离副本（组件无法证明，"
                         "布尔为断言）")
    source, target = Path(source_path), Path(target_path)
    if not source.is_absolute() or not target.is_absolute():
        raise ValueError("源副本与目标必须为绝对路径")
    if not source.is_file():
        raise ValueError("源副本不存在")
    source = source.resolve()
    target = target.parent.resolve() / target.name
    if source == target or os.path.lexists(target):
        raise ValueError("目标已存在或与源冲突")
    with _lock_copy(source), tempfile.TemporaryDirectory(
            prefix="agent-t-baseline-upgrade-",
            dir=target.parent) as temp_text:
        temp = Path(temp_text)
        staging = temp / "package"
        staging.mkdir()
        out = staging / _DATABASE_FILENAME
        _snapshot(source, out, time.monotonic() + 30)
        # 可信参考库（与运行时建库同源生成）——基础设施同源严格核验用
        reference_account, reference_review = (temp / "ra.sqlite",
                                               temp / "rr.sqlite")
        _reference(reference_account, reference_review, temp)
        with closing(sqlite3.connect(out)) as conn, conn:
            counts = _validate_legacy_source(conn, reference_account)
            if counts["fresh"]:
                # 源无初版基线表：仅创建当前结构（空表；其余内容原样）
                rule_regression_baseline.create_reference_objects(conn)
            else:
                # 归档（**不用 ALTER RENAME**——其在 sqlite_master 存带
                # 引号表名，与迁移参考库逐字比对不符）：显式建归档表
                # （DDL 同源）+ INSERT SELECT 逐行复制 → DROP 旧表（触
                # 发器随表移除）→ 归档防篡改触发器 → 创建当前结构（空
                # 表）。行已在校验阶段逐行摘要核验。
                conn.execute(_ARCHIVE_BASELINE_DDL)
                conn.execute(_ARCHIVE_COLLECTED_DDL)
                conn.execute(f"INSERT INTO {_ARCHIVE_BASELINE_TABLE} "
                             f"SELECT * FROM {_LEGACY_BASELINE_TABLE}")
                conn.execute(f"INSERT INTO {_ARCHIVE_COLLECTED_TABLE} "
                             f"SELECT * FROM {_LEGACY_COLLECTED_TABLE}")
                conn.execute(f"DROP TABLE {_LEGACY_BASELINE_TABLE}")
                conn.execute(f"DROP TABLE {_LEGACY_COLLECTED_TABLE}")
                # 归档防篡改触发器（含 BEFORE INSERT 同键覆盖拒绝）
                for name, table in _archive_trigger_pairs().items():
                    conn.execute(_archive_trigger_ddl(name, table))
                rule_regression_baseline.create_reference_objects(conn)
            # 目标核验：当前结构严格校验 + 完整性 + 归档行数一致 + 新表空
            rule_regression_baseline.ensure_tables(conn)
            if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise RuntimeError("升级副本完整性检查失败")
            if conn.execute("PRAGMA foreign_key_check").fetchone():
                raise RuntimeError("升级副本外键检查失败")
            archived_counts = {
                _ARCHIVE_BASELINE_TABLE: counts["baseline_rows"],
                _ARCHIVE_COLLECTED_TABLE: counts["collected_rows"],
            }
            for archive, expected_count in (archived_counts.items()
                                            if not counts["fresh"] else ()):
                actual = conn.execute(
                    f"SELECT COUNT(*) FROM {archive}").fetchone()[0]
                if actual != expected_count:
                    raise RuntimeError(f"归档行数不一致（{archive}）")
            for current_table in (rule_regression_baseline._BASELINE_TABLE,
                                  rule_regression_baseline._COLLECTED_TABLE):
                empty = conn.execute(
                    f"SELECT COUNT(*) FROM {current_table}").fetchone()[0]
                if empty != 0:
                    raise RuntimeError("新结构表必须从空开始")
        _publish_directory(staging, target)
    return {"created": True, "database_filename": _DATABASE_FILENAME,
            "mode": "fresh" if counts["fresh"] else "archived",
            "mode_description": (
                # 独立审核：fresh=账户库从未有初版基线表，仅初始化空基
                # 线表——不是结构升级
                "fresh=源为真实账户库但从未有初版基线表，仅初始化空基"
                "线表（非结构升级）"
                if counts["fresh"] else
                "archived=初版基线行已逐行核验并原样归档"),
            "archived_baseline_rows": counts["baseline_rows"],
            "archived_collected_rows": counts["collected_rows"],
            "new_table_rows": 0, "rebuild_required": True,
            "limitations": (
                "旧基线不含候选身份，未归属任何候选（不猜测、不自动授"
                "予）；新表为空，实验将拒绝直至逐候选重新冻结（实验对"
                "照口径，来源审批挂账）；isolation_confirmed 为操作者"
                "断言；快照非跨库原子。")}

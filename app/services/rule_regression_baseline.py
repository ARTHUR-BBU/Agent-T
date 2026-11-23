"""M1 nodeid 清单**实验对照基线**存储与比对（实验组件；不写正式成绩、不接发布）。

按 boss 指令的最小可验证设计：
- 预期必跑 nodeid 清单由**服务端冻结存储**（按 (范围标识, 完整输入指
  纹) 主键）——HTTP/调用方输入不能提供或修改「基线」；冻结入口是服
  务端维护函数（无 HTTP 路由），行内摘要由本模块计算。
- 纯比较函数检测：缺失（冻结有、实跑无）/新增（实跑有、冻结无）/
  重复（执行器报告的同 nodeid 多次上报）；skip/xfail 类别如实报告
  （拒绝点在执行器：一律不通过，见 rule_candidate_validation）。
- 每次安全完成实验的完整收集集合追加落档（任务仓库 result_evidence_json
  有 64KB 上限，任务行只存摘要+计数，全量集合独立落档供审计脱离服务
  复验）。

诚实边界（逐条，不做冒充）：
- **审批层已实现（M1 块 A），冻结 ≠ 已审批**：`approve_baseline` 具名
  审批落库（append-only+防篡改触发器），审批与清单指纹绑定——基线被
  覆盖为不同内容旧审批自动失效；正式生产者（rule_full_regression_
  service）开始前查审批、结束按已审批基线比对。**不夸大为"已可信任"
  **：依赖/环境文件级绑定与独立验收等前置仍未完成（见
  rule_full_regression_service._TRUST_PREREQUISITES_UNMET）；审批入口
  本层无 HTTP/角色门禁（属后续 M2 端点矩阵块）；与仓库冻结提交的锚定
  仍不存在。未审批的冻结内容仍只能称「实验对照清单」。
- **键值口径（M1 键控缺口闭合）**：基线键 = (范围标识, **候选注入前
  的原工作树完整指纹**, **候选摘要**) 三元组——锚定「该输入环境下、
  该候选字节」的必跑集合。候选摘要入键（独立审核缺口修复）：不同候
  选**不共用**基线——即使候选会改变 pytest 收集集合，也必须逐一冻结
  才能开跑（无候选键冻结入口不存在）；冻结时的候选摘要由实验开始事
  务用事务内已核验的候选行摘要作为键查询——键查得即证明「冻结的候选
  字节 == 本次实验候选字节」（可验证输入绑定），结束事务以同三元组
  重查+清单摘要复核。若候选不影响收集集合，逐候选冻结属**安全方向
  的冗余**（如实记录）。工作树指纹与候选摘要语义不同（环境状态 vs
  候选字节），列名已区分，不可混用。
- **摘要核验只防偶然损坏，不防恶意改库（独立审核修正，更正此前声称
  ）**：行内摘要的检出能力限于摘要未被同步改写的损坏/误操作（位翻转
  /部分写入/改内容忘改摘要）；**离线直改者可同时改写内容与摘要并卸
  除触发器，摘要核验不能检出**——不声称防恶意改库；防恶意改库需库外
  锚定（签名/外部账本），挂账。实验服务在开始事务绑定基线摘要、结束
  事务复核——该复核拦截的是「中途覆盖再冻结」，同样是**误操作/流程
  违规**口径，不是恶意改库防线。
- 触发器防线（独立审核修正补强）：基线表 UPDATE/DELETE 被拒（覆盖式
  再冻结经 INSERT OR REPLACE，**无审批流程**，挂账）；收集落档表为
  追加式——UPDATE/DELETE 与**同 result_id 覆盖**（INSERT OR REPLACE；
  默认 recursive_triggers=0 下 REPLACE 内部删除不触发 DELETE 触发器
  ，故须 BEFORE INSERT 存在性检查补强）均被触发器拒绝。触发器同样可
  被离线卸除——防线口径同上，不声称防恶意改库。
- **存量库升级/迁移 fail-closed（键控变更）**：本表结构较初版新增
  candidate_sha256 键列——旧 schema 库在 `ensure_tables` 逐字比对处
  RuntimeError（需离线核查），任何写入前拒绝，**旧行原样保留**（不
  自动升级、不删除不改写存量数据；**旧结构迁移必须另行设计**——本
  模块只有 fail-closed 拒绝，没有升级/转换代码）；迁移参考 DDL 与本
  模块常量同源，旧 schema 源库被迁移结构核验拒绝（独立复核已用真实
  初版代码创建旧表+历史行实证：运行时与迁移均拒绝、源库 SHA256 不
  变、无目标产生）。**存量存在与否未经盘点**——不得断言旧结构库不
  存在。
- 结构防线（独立审核修正）：两表**成对**存在，表与触发器定义与可信
  DDL 逐字比对（折叠空白），未知触发器拒绝——结构损坏 fail-closed，
  不自动补装。
- 不写 rule_full_regression_results、不接发布、不改发布/安全闸；
  本模块产出的任何比对结果都是实验证据。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import uuid
from collections.abc import Mapping
from typing import Any, Sequence

# nodeids_json 单行上限（完整回归数千 nodeid × ≤2048 字符仍有界）
_NODEIDS_JSON_MAX_BYTES = 2 * 1024 * 1024
_MAX_NODEIDS = 100_000
_MAX_NODEID_LENGTH = 2048

_BASELINE_TABLE = "rule_regression_scope_baseline"
_COLLECTED_TABLE = "rule_regression_collected_nodeids"
# M1 块 A：审批制基线表（append-only；与基线指纹绑定——基线被覆盖为
# 不同内容 → 旧审批因指纹不符自动失效，不改基线表 schema）
_APPROVALS_TABLE = "rule_regression_baseline_approvals"

# 可信 DDL（表 + 追加防篡改触发器；运行时建库、迁移参考库、结构核验
# 三方同源）。基线覆盖式再冻结经 INSERT OR REPLACE（recursive_triggers
# 默认关——REPLACE 内部删除不触发 DELETE 触发器；若被显式开启则覆盖
# 被拒，fail-closed 方向）；收集落档表的同 result_id 覆盖由 BEFORE
# INSERT 存在性触发器拒绝（同一默认连接形态实测覆盖）；直改
# UPDATE/DELETE 一律拒绝。
_BASELINE_DDL = (
    f"CREATE TABLE IF NOT EXISTS {_BASELINE_TABLE} ("
    "scope_sha256 TEXT NOT NULL CHECK(length(scope_sha256)=64), "
    "input_manifest_sha256 TEXT NOT NULL "
    "CHECK(length(input_manifest_sha256)=64), "
    "candidate_sha256 TEXT NOT NULL CHECK(length(candidate_sha256)=64), "
    "nodeids_json TEXT NOT NULL CHECK(length(nodeids_json) BETWEEN 2 AND "
    f"{_NODEIDS_JSON_MAX_BYTES}), "
    "nodeids_sha256 TEXT NOT NULL CHECK(length(nodeids_sha256)=64), "
    "frozen_at REAL NOT NULL, "
    "frozen_by TEXT NOT NULL CHECK(length(frozen_by) BETWEEN 1 AND 128), "
    "PRIMARY KEY (scope_sha256, input_manifest_sha256, candidate_sha256))"
)
_COLLECTED_DDL = (
    f"CREATE TABLE IF NOT EXISTS {_COLLECTED_TABLE} ("
    "result_id TEXT NOT NULL PRIMARY KEY "
    "CHECK(length(result_id) BETWEEN 1 AND 64), "
    "scope_sha256 TEXT NOT NULL CHECK(length(scope_sha256)=64), "
    "input_manifest_sha256 TEXT NOT NULL "
    "CHECK(length(input_manifest_sha256)=64), "
    "candidate_sha256 TEXT NOT NULL CHECK(length(candidate_sha256)=64), "
    "nodeids_json TEXT NOT NULL CHECK(length(nodeids_json) BETWEEN 2 AND "
    f"{_NODEIDS_JSON_MAX_BYTES}), "
    "nodeids_sha256 TEXT NOT NULL CHECK(length(nodeids_sha256)=64), "
    "recorded_at REAL NOT NULL)"
)
_BASELINE_TRIGGERS = (
    f"CREATE TRIGGER rule_regression_baseline_no_update BEFORE UPDATE ON "
    f"{_BASELINE_TABLE} BEGIN SELECT RAISE(ABORT, "
    "'冻结基线不允许 UPDATE（覆盖式再冻结走维护函数 INSERT OR REPLACE）'); END",
    f"CREATE TRIGGER rule_regression_baseline_no_delete BEFORE DELETE ON "
    f"{_BASELINE_TABLE} BEGIN SELECT RAISE(ABORT, "
    "'冻结基线不允许 DELETE'); END",
)
_COLLECTED_TRIGGERS = (
    f"CREATE TRIGGER rule_regression_collected_no_update BEFORE UPDATE ON "
    f"{_COLLECTED_TABLE} BEGIN SELECT RAISE(ABORT, "
    "'收集集合落档为追加式，不允许 UPDATE'); END",
    f"CREATE TRIGGER rule_regression_collected_no_delete BEFORE DELETE ON "
    f"{_COLLECTED_TABLE} BEGIN SELECT RAISE(ABORT, "
    "'收集集合落档为追加式，不允许 DELETE'); END",
    # 独立审核修正：默认 recursive_triggers=0 下 INSERT OR REPLACE 的
    # 内部删除不触发 DELETE 触发器——同 result_id 覆盖必须由 BEFORE
    # INSERT 存在性检查拒绝（与 rule_validation_results 的
    # validation_no_replace 同一模式）
    f"CREATE TRIGGER rule_regression_collected_no_replace BEFORE INSERT "
    f"ON {_COLLECTED_TABLE} "
    f"WHEN EXISTS (SELECT 1 FROM {_COLLECTED_TABLE} "
    f"WHERE result_id=NEW.result_id) "
    "BEGIN SELECT RAISE(ABORT, "
    "'收集集合落档为追加式，不允许覆盖同一成绩标识（含 INSERT OR REPLACE）'); END",
)
_SCHEMA_STATEMENTS = (_BASELINE_DDL, _COLLECTED_DDL,
                      *_BASELINE_TRIGGERS, *_COLLECTED_TRIGGERS)
# 审批表单一权威 DDL（append-only 三触发器：UPDATE/DELETE 拒绝 + 同
# approval_id 或同「键+清单指纹」的 INSERT OR REPLACE/重复审批拒绝——
# 同内容覆盖产生同指纹，旧审批仍有效无需重批；不同内容=新指纹可重批）
_APPROVALS_DDL = (
    f"CREATE TABLE IF NOT EXISTS {_APPROVALS_TABLE} ("
    "approval_id TEXT NOT NULL PRIMARY KEY "
    "CHECK(length(approval_id) BETWEEN 1 AND 64), "
    "scope_sha256 TEXT NOT NULL CHECK(length(scope_sha256)=64), "
    "input_manifest_sha256 TEXT NOT NULL "
    "CHECK(length(input_manifest_sha256)=64), "
    "candidate_sha256 TEXT NOT NULL CHECK(length(candidate_sha256)=64), "
    "nodeids_sha256 TEXT NOT NULL CHECK(length(nodeids_sha256)=64), "
    "approver_id TEXT NOT NULL REFERENCES account_users(id), "
    "self_approved INTEGER NOT NULL CHECK(self_approved IN (0,1)), "
    "reason TEXT NOT NULL CHECK(length(reason) BETWEEN 1 AND 1000), "
    "created_at REAL NOT NULL)"
)
_APPROVALS_TRIGGERS = (
    f"CREATE TRIGGER rule_regression_baseline_approvals_no_update BEFORE "
    f"UPDATE ON {_APPROVALS_TABLE} BEGIN SELECT RAISE(ABORT, "
    "'审批记录为追加式，不允许 UPDATE'); END",
    f"CREATE TRIGGER rule_regression_baseline_approvals_no_delete BEFORE "
    f"DELETE ON {_APPROVALS_TABLE} BEGIN SELECT RAISE(ABORT, "
    "'审批记录为追加式，不允许 DELETE'); END",
    f"CREATE TRIGGER rule_regression_baseline_approvals_no_replace BEFORE "
    f"INSERT ON {_APPROVALS_TABLE} "
    f"WHEN EXISTS (SELECT 1 FROM {_APPROVALS_TABLE} WHERE "
    f"approval_id=NEW.approval_id OR (scope_sha256=NEW.scope_sha256 AND "
    f"input_manifest_sha256=NEW.input_manifest_sha256 AND "
    f"candidate_sha256=NEW.candidate_sha256 AND "
    f"nodeids_sha256=NEW.nodeids_sha256)) "
    "BEGIN SELECT RAISE(ABORT, "
    "'同一基线指纹不重复审批（重新审批须先重新冻结产生新指纹）'); END",
)
# 可信对象显式登记（名称, 所属表, DDL）——不做脆弱的 SQL 文本解析
_OBJECTS: tuple[tuple[str, str, str], ...] = (
    (_BASELINE_TABLE, _BASELINE_TABLE, _BASELINE_DDL),
    (_COLLECTED_TABLE, _COLLECTED_TABLE, _COLLECTED_DDL),
    ("rule_regression_baseline_no_update", _BASELINE_TABLE,
     _BASELINE_TRIGGERS[0]),
    ("rule_regression_baseline_no_delete", _BASELINE_TABLE,
     _BASELINE_TRIGGERS[1]),
    ("rule_regression_collected_no_update", _COLLECTED_TABLE,
     _COLLECTED_TRIGGERS[0]),
    ("rule_regression_collected_no_delete", _COLLECTED_TABLE,
     _COLLECTED_TRIGGERS[1]),
    ("rule_regression_collected_no_replace", _COLLECTED_TABLE,
     _COLLECTED_TRIGGERS[2]),
)
_TABLE_NAMES = (_BASELINE_TABLE, _COLLECTED_TABLE)


def _norm_sql(sql: str | None) -> str:
    """折叠空白并**对称剥离 IF NOT EXISTS 前缀**（SQLite 存储的
    sqlite_master.sql 不含该短语；两侧同规则归一，保留大小写——与任
    务仓库 `_norm_sql` 同口径再加前缀处理）。"""
    text = " ".join((sql or "").split())
    if text.startswith("CREATE TABLE IF NOT EXISTS "):
        text = "CREATE TABLE " + text[len("CREATE TABLE IF NOT EXISTS "):]
    elif text.startswith("CREATE TRIGGER IF NOT EXISTS "):
        text = "CREATE TRIGGER " + text[len("CREATE TRIGGER IF NOT EXISTS "):]
    return text


def _expected_objects() -> dict[str, tuple[str, str]]:
    """可信对象画像：名称 → (所属表, 折叠空白后的 DDL)。"""
    return {name: (table, _norm_sql(sql)) for name, table, sql in _OBJECTS}


def _actual_objects(conn: sqlite3.Connection,
                    *, with_sql: bool) -> dict[str, tuple[str, str]]:
    """两表上的实际对象画像：名称 → (所属表, [折叠空白 DDL])。"""
    columns = "name,tbl_name,sql" if with_sql else "name,tbl_name,''"
    rows = conn.execute(
        f"SELECT {columns} FROM sqlite_master WHERE type='table' AND name IN "
        f"('{_BASELINE_TABLE}','{_COLLECTED_TABLE}') "
        f"OR type='trigger' AND tbl_name IN "
        f"('{_BASELINE_TABLE}','{_COLLECTED_TABLE}')").fetchall()
    return {row[0]: (row[1], _norm_sql(row[2])) for row in rows}


def _validate_tables(conn: sqlite3.Connection) -> bool:
    """结构防线：两表成对；表与触发器定义与可信 DDL 逐字（折叠空白）
    比对；未知触发器拒绝；触发器缺失/定义不符拒绝。返回是否新建库。"""
    objects = _actual_objects(conn, with_sql=False)
    baseline_present = _BASELINE_TABLE in objects
    collected_present = _COLLECTED_TABLE in objects
    if baseline_present != collected_present:
        raise RuntimeError("nodeid 清单基线两表不完整（恰缺其一），需离线核查")
    if not baseline_present:
        for statement in _SCHEMA_STATEMENTS:
            conn.execute(statement)
        return True
    # 既有库：逐字结构比对（fail-closed，不自动补装）
    actual_sql = _actual_objects(conn, with_sql=True)
    for name, (expected_tbl, expected_sql) in _expected_objects().items():
        entry = actual_sql.get(name)
        if (entry is None or entry[0] != expected_tbl
                or entry[1] != expected_sql):
            kind = "表" if name in _TABLE_NAMES else "触发器"
            raise RuntimeError(f"nodeid 基线{kind}定义不符或缺失（{name}），"
                               "需离线核查")
    return False


def ensure_tables(conn: sqlite3.Connection) -> None:
    """幂等结构核验/建库（调用方事务内执行）：全新库建表+触发器并
    **建后自检**（DDL 逐字比对）；既有库只核验——结构损坏/被篡改一律
    RuntimeError（fail-closed）。"""
    created = _validate_tables(conn)
    if created:
        actual = _actual_objects(conn, with_sql=True)
        for name, (expected_tbl, expected_sql) in _expected_objects().items():
            entry = actual.get(name)
            if (entry is None or entry[0] != expected_tbl
                    or entry[1] != expected_sql):
                raise RuntimeError(f"nodeid 基线结构自检失败（{name}）")
    else:
        # 既有库：未知触发器同样拒绝（结构比对只覆盖可信名单）
        for name in _actual_objects(conn, with_sql=False):
            if name not in _expected_objects():
                raise RuntimeError("nodeid 基线表存在未知触发器（%s），"
                                   "需离线核查" % name)


def create_reference_objects(conn: sqlite3.Connection) -> None:
    """迁移参考库用：建两表+触发器+审批表（与运行时 DDL 同源逐字——
    M1 块 A：审批表纳入迁移参考库，未注册表的库会被旧迁移拒绝）。"""
    for statement in _SCHEMA_STATEMENTS:
        conn.execute(statement)
    ensure_approvals_table(conn)


_APPROVALS_CANONICAL_STORED_SQL = " ".join(
    _norm_sql(_APPROVALS_DDL).split()).lower()
_APPROVALS_EXPECTED_TRIGGERS = {
    name: " ".join(_norm_sql(sql).split()).lower()
    for name, sql in zip(
        ("rule_regression_baseline_approvals_no_update",
         "rule_regression_baseline_approvals_no_delete",
         "rule_regression_baseline_approvals_no_replace"),
        _APPROVALS_TRIGGERS)
}

# —— M1-E：skip 审批白名单表（块 A 延续，与审批表同款风格：append-only
# 三触发器、sha/长度校验、单一权威 DDL 三方同源）——
# 执行器保守语义不变（见 skip 一律记 unapproved_skip）；豁免在服务层凭
# 本表生效：绑定**基线审批行**（approval_id），基线重新审批 → 新
# approval_id → 旧 skip 审批自动失效。理由必填且去空白后 ≥8 字。
_SKIP_APPROVALS_TABLE = "rule_regression_skip_approvals"
_SKIP_APPROVALS_DDL = (
    f"CREATE TABLE IF NOT EXISTS {_SKIP_APPROVALS_TABLE} ("
    "id TEXT NOT NULL PRIMARY KEY CHECK(length(id) BETWEEN 1 AND 64), "
    "baseline_approval_id TEXT NOT NULL "
    "CHECK(length(baseline_approval_id) BETWEEN 1 AND 64), "
    "nodeid TEXT NOT NULL CHECK(length(nodeid) BETWEEN 1 AND "
    f"{_MAX_NODEID_LENGTH}), "
    "reason TEXT NOT NULL CHECK(length(trim(reason))>=8), "
    "approved_by TEXT NOT NULL CHECK(length(approved_by) BETWEEN 1 AND 64), "
    "created_at REAL NOT NULL, "
    "UNIQUE(baseline_approval_id, nodeid))"
)
_SKIP_APPROVALS_TRIGGERS = (
    f"CREATE TRIGGER rule_regression_skip_approvals_no_update BEFORE "
    f"UPDATE ON {_SKIP_APPROVALS_TABLE} BEGIN SELECT RAISE(ABORT, "
    "'skip 审批记录为追加式，不允许 UPDATE'); END",
    f"CREATE TRIGGER rule_regression_skip_approvals_no_delete BEFORE "
    f"DELETE ON {_SKIP_APPROVALS_TABLE} BEGIN SELECT RAISE(ABORT, "
    "'skip 审批记录为追加式，不允许 DELETE'); END",
    f"CREATE TRIGGER rule_regression_skip_approvals_no_replace BEFORE "
    f"INSERT ON {_SKIP_APPROVALS_TABLE} "
    f"WHEN EXISTS (SELECT 1 FROM {_SKIP_APPROVALS_TABLE} WHERE "
    f"id=NEW.id OR (baseline_approval_id=NEW.baseline_approval_id AND "
    f"nodeid=NEW.nodeid)) "
    "BEGIN SELECT RAISE(ABORT, "
    "'同一基线审批不重复批准同一跳过项（修改须重新走基线审批）'); END",
)
_SKIP_APPROVALS_CANONICAL_STORED_SQL = " ".join(
    _norm_sql(_SKIP_APPROVALS_DDL).split()).lower()
_SKIP_APPROVALS_EXPECTED_TRIGGERS = {
    name: " ".join(_norm_sql(sql).split()).lower()
    for name, sql in zip(
        ("rule_regression_skip_approvals_no_update",
         "rule_regression_skip_approvals_no_delete",
         "rule_regression_skip_approvals_no_replace"),
        _SKIP_APPROVALS_TRIGGERS)
}


def ensure_approvals_table(conn: sqlite3.Connection) -> None:
    """审批表幂等建库/结构核验（调用方事务内执行；fail-closed）。

    先查后建（`rule_full_regression_requests` 先例同款）：已存在同名表
    必须与单一权威 `_APPROVALS_DDL` 的存储形态（剥 IF NOT EXISTS+空白
    归一+小写——`sqlite_master.sql` 不含 IF NOT EXISTS）逐字比对；触发
    器三件须齐备且逐字一致；本表上的未知触发器拒绝；任何不符
    RuntimeError——不补空表、不删表重建、不自动补装触发器。"""
    existing = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
        (_APPROVALS_TABLE,)).fetchone()
    if existing is None:
        conn.execute(_APPROVALS_DDL)
        for trigger in _APPROVALS_TRIGGERS:
            conn.execute(trigger)
    else:
        stored = existing[0]
        if (not isinstance(stored, str)
                or " ".join(stored.split()).lower()
                != _APPROVALS_CANONICAL_STORED_SQL):
            raise RuntimeError(
                f"{_APPROVALS_TABLE} 表结构不受支持：与单一权威 DDL 不符，"
                "需离线核查（不补空表、不删表重建）")
        triggers = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='trigger' "
            "AND tbl_name=?", (_APPROVALS_TABLE,)).fetchall()
        seen: dict[str, str] = {}
        for row in triggers:
            name, sql = row[0], row[1]
            if name not in _APPROVALS_EXPECTED_TRIGGERS:
                raise RuntimeError(
                    f"{_APPROVALS_TABLE} 存在未知触发器（{name}），需离线核查")
            if (not isinstance(sql, str)
                    or " ".join(sql.split()).lower()
                    != _APPROVALS_EXPECTED_TRIGGERS[name]):
                raise RuntimeError(
                    f"{_APPROVALS_TABLE} 触发器定义不符（{name}），需离线核查")
            seen[name] = sql
        missing = sorted(set(_APPROVALS_EXPECTED_TRIGGERS) - set(seen))
        if missing:
            raise RuntimeError(
                f"{_APPROVALS_TABLE} 防篡改触发器缺失（{missing}），需离线核查")
    # M1-E：skip 审批白名单表与审批表同生命周期（幂等建库/结构核验
    # ——所有 ensure_approvals_table 调用点自动覆盖，不漏）。必须在
    # if/else 之后：新建分支与已存在分支都要走到（Claude 首版只挂在
    # 已存在分支，审批表新建的库 skip 表缺失——Hermes 门禁抓到）
    ensure_skip_approvals_table(conn)


def ensure_skip_approvals_table(conn: sqlite3.Connection) -> None:
    """skip 审批表幂等建库/结构核验（ensure_approvals_table 末尾自动调
    用；调用方事务内执行；fail-closed——先查后建、逐字比对、未知触发
    器拒绝，与 ensure_approvals_table 同款口径，不补空表、不删表重建）。"""
    existing = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
        (_SKIP_APPROVALS_TABLE,)).fetchone()
    if existing is None:
        conn.execute(_SKIP_APPROVALS_DDL)
        for trigger in _SKIP_APPROVALS_TRIGGERS:
            conn.execute(trigger)
        return
    stored = existing[0]
    if (not isinstance(stored, str)
            or " ".join(stored.split()).lower()
            != _SKIP_APPROVALS_CANONICAL_STORED_SQL):
        raise RuntimeError(
            f"{_SKIP_APPROVALS_TABLE} 表结构不受支持：与单一权威 DDL 不符，"
            "需离线核查（不补空表、不删表重建）")
    triggers = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='trigger' "
        "AND tbl_name=?", (_SKIP_APPROVALS_TABLE,)).fetchall()
    seen: dict[str, str] = {}
    for row in triggers:
        name, sql = row[0], row[1]
        if name not in _SKIP_APPROVALS_EXPECTED_TRIGGERS:
            raise RuntimeError(
                f"{_SKIP_APPROVALS_TABLE} 存在未知触发器（{name}），需离线核查")
        if (not isinstance(sql, str)
                or " ".join(sql.split()).lower()
                != _SKIP_APPROVALS_EXPECTED_TRIGGERS[name]):
            raise RuntimeError(
                f"{_SKIP_APPROVALS_TABLE} 触发器定义不符（{name}），需离线核查")
        seen[name] = sql
    missing = sorted(set(_SKIP_APPROVALS_EXPECTED_TRIGGERS) - set(seen))
    if missing:
        raise RuntimeError(
            f"{_SKIP_APPROVALS_TABLE} 防篡改触发器缺失（{missing}），需离线核查")


def nodeids_digest(nodeids: Sequence[str]) -> str:
    """清单摘要：排序去重列表 JSON 的 sha256（冻结、落档、审计重算共
    用同一实现）。"""
    payload = json.dumps(sorted(set(nodeids)), ensure_ascii=True,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def sequence_digest(items: Sequence[str]) -> str:
    """序列摘要：**保留顺序与重复**的 JSON sha256（重复/跳过清单的
    绑定用；与 nodeids_digest 语义不同，不可互替）。"""
    payload = json.dumps(list(items), ensure_ascii=True,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


# 任务行展示明细的字节预算（64KB 行上限内的保守预算；摘要+计数承担
# 完整性锚定，预算只管展示前缀）
_DISPLAY_PREFIX_MAX_BYTES = 4096


def bounded_display_prefix(items: Sequence[Any], *,
                           max_bytes: int = _DISPLAY_PREFIX_MAX_BYTES
                           ) -> dict[str, Any]:
    """任务行展示明细的字节有界前缀（独立审核剩余 64KB 边界修复）：
    按序列化字节预算保留**完整项前缀**（不截断单项、中间不跳项），
    预算耗尽即停。返回 {"prefix": 保留项列表, "count": 全量条数,
    "sha256": 全量序列摘要（sequence_digest）, "truncated": 是否发生
    截断}——全量列表不入 64KB 任务行，完整性由摘要+计数锚定。"""
    entries = [item if isinstance(item, str) else str(item)
               for item in (items or ())]
    kept: list[str] = []
    used = 2  # json "[]" 开销
    truncated = False
    for entry in entries:
        cost = len(json.dumps(entry, ensure_ascii=True).encode("utf-8")) + 1
        if used + cost > max_bytes:
            truncated = True
            break
        kept.append(entry)
        used += cost
    return {"prefix": kept, "count": len(entries),
            "sha256": sequence_digest(entries), "truncated": truncated}


def _validate_nodeids(nodeids: Sequence[Any]) -> list[str]:
    if not isinstance(nodeids, (list, tuple)) or len(nodeids) > _MAX_NODEIDS:
        raise ValueError("nodeid 清单无效")
    for item in nodeids:
        if not isinstance(item, str) or not 1 <= len(item) <= _MAX_NODEID_LENGTH:
            raise ValueError("nodeid 清单含无效项")
    return sorted(set(nodeids))


def _validate_keys(scope_sha256: Any, input_manifest_sha256: Any,
                   candidate_sha256: Any) -> None:
    if not isinstance(scope_sha256, str) or len(scope_sha256) != 64:
        raise ValueError("范围标识无效")
    if (not isinstance(input_manifest_sha256, str)
            or len(input_manifest_sha256) != 64):
        raise ValueError("输入指纹无效（须为候选注入前的原工作树完整指纹，"
                         "不可用候选字节摘要替代）")
    if not isinstance(candidate_sha256, str) or len(candidate_sha256) != 64:
        raise ValueError("候选摘要无效（逐候选键控必填，无缺省入口）")


def freeze_expected_nodeids(conn: sqlite3.Connection, *,
                            scope_sha256: str,
                            input_manifest_sha256: str,
                            candidate_sha256: str,
                            nodeids: Sequence[Any],
                            frozen_by: str) -> str:
    """服务端维护入口（无 HTTP 路由）：冻结预期必跑清单。**候选摘要必
    填**（键控缺口闭合：不同候选不共用基线，无缺省入口）。INSERT OR
    REPLACE 覆盖同键旧冻结（M1 块 A：审批机制已实现——覆盖为不同内容
    产生新清单指纹，旧审批因指纹绑定自动失效，须重新审批；同内容覆盖
    指纹不变，旧审批仍有效）；摘要由本模块服务端计算，调用方无法注入
    摘要；空清单拒绝（冻结「什么都不跑」无意义）。**冻结 ≠ 已审批**：
    冻结后须经 `approve_baseline` 具名审批方可作为正式完整回归对照基
    准（依赖/环境绑定与独立验收等其他前置见
    rule_full_regression_service._TRUST_PREREQUISITES_UNMET——审批层已
    实现，不夸大为"已可信任"）。"""
    _validate_keys(scope_sha256, input_manifest_sha256, candidate_sha256)
    if not isinstance(frozen_by, str) or not 1 <= len(frozen_by) <= 128:
        raise ValueError("冻结人无效")
    cleaned = _validate_nodeids(nodeids)
    if not cleaned:
        raise ValueError("冻结清单不能为空")
    payload = json.dumps(cleaned, ensure_ascii=True, separators=(",", ":"))
    digest = nodeids_digest(cleaned)
    conn.execute(
        f"INSERT OR REPLACE INTO {_BASELINE_TABLE} "
        "(scope_sha256, input_manifest_sha256, candidate_sha256, "
        "nodeids_json, nodeids_sha256, frozen_at, frozen_by) "
        "VALUES (?,?,?,?,?,?,?)",
        (scope_sha256, input_manifest_sha256, candidate_sha256, payload,
         digest, time.time(), frozen_by))
    return digest


def get_expected_baseline(conn: sqlite3.Connection, scope_sha256: str,
                          input_manifest_sha256: str,
                          candidate_sha256: str
                          ) -> dict[str, Any] | None:
    """读取冻结基线（键含候选摘要——**错候选查得 None，不共用基线**）：
    返回 {"nodeids": 排序去重元组, "nodeids_sha256": 摘要}；不存在返
    回 None；行损坏（摘要不符/结构无效）fail-closed 抛 RuntimeError——
    不静默当缺失（缺失=未冻结，损坏=库被绕开本模块改动）。"""
    _validate_keys(scope_sha256, input_manifest_sha256, candidate_sha256)
    row = conn.execute(
        f"SELECT nodeids_json, nodeids_sha256 FROM {_BASELINE_TABLE} "
        "WHERE scope_sha256=? AND input_manifest_sha256=? "
        "AND candidate_sha256=?",
        (scope_sha256, input_manifest_sha256, candidate_sha256)).fetchone()
    if row is None:
        return None
    try:
        nodeids = json.loads(row["nodeids_json"])
        if (not isinstance(nodeids, list)
                or not all(isinstance(item, str)
                           and 1 <= len(item) <= _MAX_NODEID_LENGTH
                           for item in nodeids)
                or nodeids_digest(nodeids) != row["nodeids_sha256"]):
            raise ValueError("冻结清单摘要核验失败")
    except (ValueError, TypeError) as exc:
        raise RuntimeError("冻结清单损坏（fail-closed）") from exc
    return {"nodeids": tuple(nodeids), "nodeids_sha256": row["nodeids_sha256"]}


def get_expected_nodeids(conn: sqlite3.Connection, scope_sha256: str,
                         input_manifest_sha256: str,
                         candidate_sha256: str) -> tuple[str, ...] | None:
    """兼容入口：仅返回冻结清单（摘要见 get_expected_baseline）。"""
    baseline = get_expected_baseline(conn, scope_sha256, input_manifest_sha256,
                                     candidate_sha256)
    return None if baseline is None else baseline["nodeids"]


def approve_baseline(conn: sqlite3.Connection, *,
                     scope_sha256: str, input_manifest_sha256: str,
                     candidate_sha256: str, approver_id: str,
                     reason: str) -> dict[str, Any]:
    """M1 块 A：具名审批冻结基线（append-only 落库；本层无 HTTP 路由、
    无角色门禁——角色面属后续 M2 端点矩阵块，本层以 approver_id 具名 +
    append-only + 指纹绑定闭合「覆盖无审批」挂账）。

    前置校验：基线存在且行内清单摘要核验通过（get_expected_baseline，
    损坏 fail-closed）；审批理由非空。`self_approved` 如实置位：审批人
    == 冻结人（frozen_by）时为 1。同键+同清单指纹重复审批被触发器拒绝
    （同内容覆盖指纹不变 → 旧审批仍有效，无需重批）。"""
    _validate_keys(scope_sha256, input_manifest_sha256, candidate_sha256)
    if not isinstance(approver_id, str) or not 1 <= len(approver_id) <= 64:
        raise ValueError("审批人无效")
    if (not isinstance(reason, str)
            or not 1 <= len(reason.strip()) <= 1000):
        raise ValueError("审批理由必填（1–1000 字符）")
    baseline = get_expected_baseline(conn, scope_sha256, input_manifest_sha256,
                                     candidate_sha256)
    if baseline is None:
        raise ValueError("基线不存在，不能审批（先冻结再审批）")
    frozen_by = conn.execute(
        f"SELECT frozen_by FROM {_BASELINE_TABLE} "
        "WHERE scope_sha256=? AND input_manifest_sha256=? "
        "AND candidate_sha256=?",
        (scope_sha256, input_manifest_sha256, candidate_sha256)).fetchone()
    nodeids_sha256 = baseline["nodeids_sha256"]
    self_approved = 1 if (frozen_by is not None
                          and frozen_by[0] == approver_id) else 0
    approval_id = uuid.uuid4().hex
    conn.execute(
        f"INSERT INTO {_APPROVALS_TABLE} "
        "(approval_id,scope_sha256,input_manifest_sha256,candidate_sha256,"
        "nodeids_sha256,approver_id,self_approved,reason,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (approval_id, scope_sha256, input_manifest_sha256, candidate_sha256,
         nodeids_sha256, approver_id, self_approved, reason.strip(),
         time.time()))
    return {"approval_id": approval_id, "nodeids_sha256": nodeids_sha256,
            "self_approved": bool(self_approved),
            "approver_id": approver_id}


def get_baseline_approval(conn: sqlite3.Connection, *,
                          scope_sha256: str, input_manifest_sha256: str,
                          candidate_sha256: str,
                          nodeids_sha256: str) -> dict[str, Any] | None:
    """读审批态：**同键+同清单指纹**的最新审批行；指纹不符（基线被覆盖
    为不同内容）→ None——旧审批自动失效（指纹绑定闭合）。无匹配返回
    None（未审批）。"""
    _validate_keys(scope_sha256, input_manifest_sha256, candidate_sha256)
    if (not isinstance(nodeids_sha256, str)
            or len(nodeids_sha256) != 64):
        raise ValueError("清单指纹无效")
    row = conn.execute(
        f"SELECT approval_id,approver_id,self_approved,reason,created_at "
        f"FROM {_APPROVALS_TABLE} WHERE scope_sha256=? AND "
        "input_manifest_sha256=? AND candidate_sha256=? AND "
        "nodeids_sha256=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (scope_sha256, input_manifest_sha256, candidate_sha256,
         nodeids_sha256)).fetchone()
    if row is None:
        return None
    return {"approval_id": row["approval_id"], "approver_id": row["approver_id"],
            "self_approved": bool(row["self_approved"]), "reason": row["reason"],
            "created_at": row["created_at"], "nodeids_sha256": nodeids_sha256}


def approve_skips(conn: sqlite3.Connection, *,
                  baseline_approval_id: str, skips: Mapping[str, str],
                  approver_id: str, now: float | None = None) -> dict[str, Any]:
    """M1-E：对**已审批基线**具名批准允许跳过的测试清单（append-only）。

    fail-closed 前置：①审批行存在且 self_approved=0（自审批基线不得批
    skip——批准人与冻结人相同等于单方面给自己开豁免，如实拒绝）；②每
    个 nodeid 必须在该审批**当前绑定**的基线 nodeids 集合内（基线被覆
    盖为不同内容 → 指纹不符 → RuntimeError 要求先重新冻结并审批基线；
    越界项 RuntimeError 列出前 3 个）；③理由去空白后 ≥8 字（≤1000，与
    基线审批理由同上限）；④同一 (approval_id,nodeid) 重复 → RuntimeError
    （append-only 不覆盖——要改清单就重新走基线审批）。
    返回 {"baseline_approval_id", "count", "skips": {nodeid: reason}}。"""
    if not isinstance(baseline_approval_id, str) or not 1 <= len(baseline_approval_id) <= 64:
        raise ValueError("基线审批标识无效")
    if not isinstance(approver_id, str) or not 1 <= len(approver_id) <= 64:
        raise ValueError("审批人无效")
    if not isinstance(skips, Mapping) or not skips:
        raise ValueError("skip 清单无效（须为非空 nodeid→理由映射）")
    approval = conn.execute(
        f"SELECT scope_sha256, input_manifest_sha256, candidate_sha256, "
        f"nodeids_sha256, self_approved FROM {_APPROVALS_TABLE} "
        "WHERE approval_id=?", (baseline_approval_id,)).fetchone()
    if approval is None:
        raise RuntimeError("基线审批行不存在，不能批准跳过（fail-closed）")
    if approval["self_approved"]:
        raise RuntimeError(
            "自审批基线不得批准跳过白名单（冻结人与审批人相同，"
            "单方面给自己开豁免——fail-closed）")
    baseline = get_expected_baseline(conn, approval["scope_sha256"],
                                     approval["input_manifest_sha256"],
                                     approval["candidate_sha256"])
    if (baseline is None
            or baseline["nodeids_sha256"] != approval["nodeids_sha256"]):
        raise RuntimeError(
            "基线已被覆盖或缺失，审批绑定失效——先重新冻结并审批基线，"
            "再对新审批行批准跳过清单")
    allowed = set(baseline["nodeids"])
    outside = sorted(str(nodeid) for nodeid in skips
                     if str(nodeid) not in allowed)
    if outside:
        raise RuntimeError(
            "跳过项不在基线 nodeids 集合内（fail-closed，前 3 项："
            f"{outside[:3]}）——白名单只能豁免基线内实际收集到的测试")
    cleaned: dict[str, str] = {}
    for nodeid, reason in skips.items():
        nodeid = str(nodeid)
        if not nodeid or len(nodeid) > _MAX_NODEID_LENGTH:
            raise ValueError(f"nodeid 无效：{nodeid[:50]}")
        if (not isinstance(reason, str) or not 8 <= len(reason.strip()) <= 1000):
            raise ValueError(
                f"跳过理由必填（去空白后 8–1000 字符）：{nodeid[:50]}")
        cleaned[nodeid] = reason.strip()
    stamped = time.time() if now is None else float(now)
    for nodeid, reason in cleaned.items():
        duplicate = conn.execute(
            f"SELECT 1 FROM {_SKIP_APPROVALS_TABLE} WHERE "
            "baseline_approval_id=? AND nodeid=?",
            (baseline_approval_id, nodeid)).fetchone()
        if duplicate is not None:
            raise RuntimeError(
                f"同一基线审批已批准过该跳过项（append-only 不覆盖，"
                f"前缀：{nodeid[:80]}）——要改清单须重新走基线审批")
        conn.execute(
            f"INSERT INTO {_SKIP_APPROVALS_TABLE} "
            "(id, baseline_approval_id, nodeid, reason, approved_by, created_at) "
            "VALUES (?,?,?,?,?,?)",
            (uuid.uuid4().hex, baseline_approval_id, nodeid, reason,
             approver_id, stamped))
    return {"baseline_approval_id": baseline_approval_id,
            "count": len(cleaned), "skips": dict(cleaned)}


def get_skip_approvals(conn: sqlite3.Connection, *,
                       baseline_approval_id: str) -> dict[str, str]:
    """读某基线审批行的跳过白名单（nodeid→reason）。读取时核验行完整
    （nodeid/reason 非空字符串——损坏 fail-closed RuntimeError，不静默
    当空名单）。"""
    if (not isinstance(baseline_approval_id, str)
            or not 1 <= len(baseline_approval_id) <= 64):
        raise ValueError("基线审批标识无效")
    result: dict[str, str] = {}
    for row in conn.execute(
            f"SELECT nodeid, reason FROM {_SKIP_APPROVALS_TABLE} WHERE "
            "baseline_approval_id=? ORDER BY nodeid", (baseline_approval_id,)):
        nodeid, reason = row[0], row[1]
        if (not isinstance(nodeid, str) or not nodeid
                or not isinstance(reason, str) or not reason.strip()):
            raise RuntimeError(
                "skip 审批行损坏（nodeid/reason 非法，fail-closed）")
        result[nodeid] = reason
    return result


def skip_exemption(conn: sqlite3.Connection, *,
                   baseline_approval_id: str,
                   skipped_nodeids: Sequence[str]) -> dict[str, Any]:
    """对实跑上报的 skipped/xfail 清单做白名单豁免判定（纯读，无副作用）。

    返回 {"approved": nodeid→理由（该审批全部白名单）, "applied": 实跑
    跳过且已批准（排序）, "unapproved": 实跑跳过未批准（排序）,
    "unapproved_count": int}——执行器保守语义不变（仍记 unapproved_skip），
    豁免判定由服务层凭本函数结果执行。"""
    approved = get_skip_approvals(conn, baseline_approval_id=baseline_approval_id)
    skipped = [str(nodeid) for nodeid in (skipped_nodeids or ())]
    applied = sorted(nodeid for nodeid in skipped if nodeid in approved)
    unapproved = sorted(nodeid for nodeid in skipped if nodeid not in approved)
    return {"approved": approved, "applied": applied,
            "unapproved": unapproved, "unapproved_count": len(unapproved)}


def record_collected_nodeids(conn: sqlite3.Connection, *, result_id: str,
                             scope_sha256: str,
                             input_manifest_sha256: str,
                             candidate_sha256: str,
                             nodeids: Sequence[Any]) -> str:
    """完整收集集合追加落档（result_id 主键 → 一次成绩至多一份集合；
    追加式触发器拒绝 UPDATE/DELETE 与同 result_id 覆盖——含 INSERT OR
    REPLACE，默认 recursive_triggers=0 下 REPLACE 绕过 DELETE 触发器，
    由 BEFORE INSERT 存在性检查拦截）。候选摘要必填（落档行自描述候选
    身份，审计可脱离任务行核对）。允许空集合（如实记录「未收集」）。"""
    if not isinstance(result_id, str) or not 1 <= len(result_id) <= 64:
        raise ValueError("成绩标识无效")
    _validate_keys(scope_sha256, input_manifest_sha256, candidate_sha256)
    cleaned = _validate_nodeids(nodeids)
    payload = json.dumps(cleaned, ensure_ascii=True, separators=(",", ":"))
    digest = nodeids_digest(cleaned)
    conn.execute(
        f"INSERT INTO {_COLLECTED_TABLE} "
        "(result_id, scope_sha256, input_manifest_sha256, candidate_sha256, "
        "nodeids_json, nodeids_sha256, recorded_at) VALUES (?,?,?,?,?,?,?)",
        (result_id, scope_sha256, input_manifest_sha256, candidate_sha256,
         payload, digest, time.time()))
    return digest


def compare_nodeids(expected: Sequence[str] | None,
                    collected: Sequence[str] | None, *,
                    duplicate_nodeids: Sequence[str] = (),
                    skipped_nodeids: Sequence[str] = ()
                    ) -> dict[str, tuple[str, ...]]:
    """纯比较（无 IO、无状态）：返回排序元组字典。
    missing=冻结有实跑无；extra=实跑有冻结无；duplicates=执行器报告
    的同 nodeid 多次上报；skips=实跑集合中的 skipped/xfail（拒绝点在
    执行器——一律不通过；此处如实报告类别，不改变该语义）。"""
    expected_set = set(expected or ())
    collected_set = set(collected or ())
    return {
        "missing": tuple(sorted(expected_set - collected_set)),
        "extra": tuple(sorted(collected_set - expected_set)),
        "duplicates": tuple(sorted(set(duplicate_nodeids or ()))),
        "skips": tuple(sorted(set(skipped_nodeids or ()))),
    }


def comparison_ok(diff: dict[str, tuple[str, ...]]) -> bool:
    """集合级比对是否通过：缺失/新增/重复任一非空即不通过（失败必须
    拒绝）；skip/xfail 的拒绝点在执行器（completed + passed=False），
    不计入集合级判定（保持结果失败的重试语义，不升级为持久阻断）。"""
    return not (diff.get("missing") or diff.get("extra")
                or diff.get("duplicates"))

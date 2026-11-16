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
- **基线来源审批未实现**：冻结入口的运维流程、审批人、与仓库冻结提
  交的锚定均不存在——本组件只提供存储 + 摘要 + 比对原语，冻结内容
  只能称「**实验对照清单**」，不得称「可信正式基线」，不得作为任何
  正式通过依据；组件整体为**实验性质**。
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
from typing import Any, Sequence

# nodeids_json 单行上限（完整回归数千 nodeid × ≤2048 字符仍有界）
_NODEIDS_JSON_MAX_BYTES = 2 * 1024 * 1024
_MAX_NODEIDS = 100_000
_MAX_NODEID_LENGTH = 2048

_BASELINE_TABLE = "rule_regression_scope_baseline"
_COLLECTED_TABLE = "rule_regression_collected_nodeids"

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
    """迁移参考库用：建两表+触发器（与运行时 DDL 同源逐字）。"""
    for statement in _SCHEMA_STATEMENTS:
        conn.execute(statement)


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
    """服务端维护入口（无 HTTP 路由；**来源审批未实现**——冻结内容只
    能称实验对照清单，挂账）：冻结预期必跑清单。**候选摘要必填**（键
    控缺口闭合：不同候选不共用基线，无缺省入口）。INSERT OR REPLACE
    覆盖同键旧冻结（覆盖行为本身无审批，挂账；实验服务以开始绑定摘要
    +结束复核拦截中途覆盖）；摘要由本模块服务端计算，调用方无法注入
    摘要；空清单拒绝（冻结「什么都不跑」无意义）。"""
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

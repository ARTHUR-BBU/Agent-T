"""Bounded recovery for the explicitly enabled local account experiment."""
from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
from contextlib import closing

from app.api.routes_local_accounts import _database_path
from app.services import store as store_module
from app.services.account_store import AccountStore
from app.services.owned_llm_ledger import OwnedLLMLedger
from app.services.owned_review_jobs import OwnedReviewJobs
from app.services.owned_review_store import OwnedReviewStore
from app.services.store import ReviewStore

logger = logging.getLogger(__name__)
_LIMIT = 100
_INTERVAL_SECONDS = 30
_NOT_INITIALIZED = "账户数据库尚未初始化"
# FB-20（2026-12-01）：recover_once 前置检查「库文件不存在」的那句原文
# ——新部署未建管理员时的预期态，与 _NOT_INITIALIZED 同类（判定只认
# 类型 + 全等，字样相近的变体是真故障，见 run 的注释与测试反例）
_DB_MISSING = "账户数据库不存在"


def enabled() -> bool:
    return (store_module._ACCOUNT_MODE == "1" and os.getenv("ACCOUNT_LOCAL_ENABLED") == "1"
            and os.getenv("CONTRACT_ACCOUNT_UPLOAD_TRIAL") == "1"
            and os.getenv("CONTRACT_ACCOUNT_READ_TRIAL") == "1"
            and os.getenv("RULE_EXECUTION_DB_TRIAL") == "1")


def recover_once() -> tuple[int, int]:
    """Reconcile first: an interrupted outbound request has an unknown outcome."""
    path = _database_path()
    if path.is_dir():
        # 与「不存在」区分：路径指向目录=配置错误（正常运行不会把目录
        # 变成数据库），永远按真故障处理，绝不进预期态静默
        raise RuntimeError("账户数据库路径配置的是目录，不是文件")
    if not path.is_file():
        raise RuntimeError(_DB_MISSING)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {"account_users", "account_sessions", "reviews", "owned_review_jobs"}.issubset(names):
        raise RuntimeError(_NOT_INITIALIZED)
    accounts = AccountStore(path)
    # 数据行完整性扫描跳过（见 OwnedReviewJobs.__init__ 注记）——损坏库
    # 恰恰是恢复的对象；reap_stale 的隔离机制负责自愈违例行
    jobs = OwnedReviewJobs(OwnedReviewStore(accounts, ReviewStore(str(path))),
                           data_integrity_check=False)
    if "owned_llm_attempts" in names:
        # 账本同样可能带孤儿行（codex P1-1）：先放宽构造，孤儿收口在
        # reconcile 内部完成；常规路径（上传等）仍走严格检查
        ledger = OwnedLLMLedger(jobs, data_integrity_check=False)
    else:
        ledger = None
    attempts = ledger.reconcile(limit=_LIMIT) if ledger is not None else 0
    stale = jobs.reap_stale(limit=_LIMIT)
    # codex 二轮 P1-3 + 三轮 P2-5 + 四轮 P2-3/P2-4 + 五轮 P2-3/P2-4 + 六轮
    # P2-2/P2-4：按真实调用链分类报告，不给未经结论支撑的断言——
    # ① 事实层：「数据库存在外键违例」（有界扫描，超限如实报截断）
    # ② 影响层按真实调用链分三类（六轮 P2-2）：
    #    上传入口 _services 构造 jobs+ledger+worker → 严格检查覆盖
    #    owned_review_jobs / owned_llm_attempts / owned_review_worker_claims；
    #    后续预审路径检查 owned_review_precheck_claims / _results。
    #    各表独立有界探测（PRAGMA foreign_key_check(表名)），不受全库
    #    截断影响——截断时相关表影响如实标「未知」而非「正常」
    # ③ 归属不一致（含 owner 为 NULL，IS NOT 比较）→ 本身不构成外键
    #    违例，上传状态另见外键告警
    # 扫描边界如实口径（codex 七轮 P2-3）：返回行数受限（每批 200、
    # 累计上限 500，超出部分丢弃并如实报告截断）；**数据库扫描时长
    # 未限制、大库行为未验证**——不能声称整轮巡检运行时间有界
    _UPLOAD_CRITICAL_TABLES = ("owned_review_jobs", "owned_llm_attempts",
                               "owned_review_worker_claims")
    _PRECHECK_TABLES = ("owned_review_precheck_claims", "owned_review_precheck_results")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        # 关键表逐表有界探测（不受全库截断影响，结果确定）；表可能不存在
        # （缺账本/预审旧库）——不存在即无行，跳过
        _existing_tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        _critical_hits: list[str] = []
        for _table in _UPLOAD_CRITICAL_TABLES + _PRECHECK_TABLES:
            if _table not in _existing_tables:
                continue
            _cursor = conn.execute(f"PRAGMA foreign_key_check({_table})")
            _found = _cursor.fetchmany(50)
            if _found:
                _critical_hits.append(_table)
        # 其余全库违例（事实层）：有界扫描，超限如实报截断——截断后
        # 未扫到的表影响**未知**，不断言其正常
        _fk_violations: list[tuple] = []
        _fk_truncated = False
        _cursor = conn.execute("PRAGMA foreign_key_check")
        while True:
            _batch = _cursor.fetchmany(200)
            if not _batch:
                break
            _room = 500 - len(_fk_violations)
            if _room <= 0:
                _fk_truncated = True
                break
            _fk_violations.extend(_batch[:_room])
            if len(_batch) > _room:
                _fk_truncated = True
                break
        _violation_tables = {row[0] for row in _fk_violations}
        _upload_hit = bool(set(_critical_hits) & set(_UPLOAD_CRITICAL_TABLES))
        _precheck_hit = bool(set(_critical_hits) & set(_PRECHECK_TABLES))
        _owner_mismatch = 0
        _has_ledger = "owned_llm_attempts" in {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if _has_ledger:
            _owner_mismatch = conn.execute(
                "SELECT COUNT(*) FROM owned_llm_attempts a "
                "JOIN owned_review_jobs j ON j.id=a.job_id "
                "JOIN reviews r ON r.id=j.review_id "
                "WHERE r.owner_user_id IS NOT j.owner_user_id").fetchone()[0]
    if _violation_tables:
        logger.error("账户任务恢复：数据库存在外键违例（涉及表：%s%s）",
                     ",".join(sorted(_violation_tables)),
                     "；违例行数较多，全库扫描已截断——未扫到相关表的表，"
                     "影响状态未知" if _fk_truncated else "")
    if _upload_hit:
        logger.error("账户任务恢复：外键违例涉及上传入口严格检查的表"
                     "（%s）——上传相关检查将拒绝，需离线迁移修复",
                     ",".join(sorted(set(_critical_hits) & set(_UPLOAD_CRITICAL_TABLES))))
    if _precheck_hit:
        logger.error("账户任务恢复：外键违例涉及预审路径的表（%s）——"
                     "后续预审相关检查将拒绝，需离线迁移修复",
                     ",".join(sorted(set(_critical_hits) & set(_PRECHECK_TABLES))))
    if _owner_mismatch:
        logger.error("账户任务恢复：账本存在 %d 行归属不一致记录（含 owner 为空的"
                     "情况）；该归属问题本身不构成外键违例，上传状态另见外键告警",
                     _owner_mismatch)
    return attempts, stale


async def run(stop: asyncio.Event) -> None:
    # FB-11 + FB-20（2026-12-01，codex 复核轮修订）：两种「新部署未开张」
    # 预期态——同一连续状态只提示一次 WARNING（部署同款 uvicorn 默认日志
    # 栈的 lastResort 只放行 WARNING 及以上，INFO 对运维不可见），状态解
    # 除（某轮成功或出现别的异常）后再次出现才重新提示。判定只认
    # recover_once 前置检查的**原文**（类型 + 全等，不用子串）：字样相近
    # 的变体、路径指向目录、以及「曾见过库（含开张成功轮与「有账户表无
    # 审查表」态——后者库里已有管理员账号）之后库又消失」都是真故障，
    # 照旧每轮 ERROR。
    not_initialized_reported = False
    db_missing_reported = False
    ever_had_db = False
    while not stop.is_set():
        delay = _INTERVAL_SECONDS
        try:
            attempts, stale = await asyncio.to_thread(recover_once)
            not_initialized_reported = False
            db_missing_reported = False
            ever_had_db = True
            if attempts == _LIMIT or stale == _LIMIT:
                delay = 1
        except Exception as exc:
            # 只认前置检查那两句原文（类型 + 全等）：字样相近的其它
            # RuntimeError（如 OwnedReviewJobs 的「账户合同数据库尚未初始化」、
            # 带路径后缀的「不存在（路径：…）」）是真故障
            if isinstance(exc, RuntimeError) and str(exc) == _NOT_INITIALIZED:
                # 该态=库文件存在且已被本轮打开核验过（有账户表、无审查
                # 表）——同样构成「见过库」：此后库丢失意味着管理员账号
                # 一并丢失，必须按真故障 ERROR，不得再提示「等待创建首
                # 位管理员」误导重复初始化（codex 复核二）
                ever_had_db = True
                if not not_initialized_reported:
                    not_initialized_reported = True
                    logger.warning("账户数据库尚未初始化：尚无审查任务，等待首次上传")
            elif isinstance(exc, RuntimeError) and str(exc) == _DB_MISSING:
                if ever_had_db:
                    # 曾见过可用库后库又消失=真故障（数据丢失事故），
                    # 每轮 ERROR 且带原文，绝不静默
                    not_initialized_reported = False
                    logger.error("账户任务恢复失败：%s：%s", type(exc).__name__, exc)
                elif not db_missing_reported:
                    db_missing_reported = True
                    logger.warning("账户库尚未初始化，等待创建首位管理员")
            else:
                not_initialized_reported = False
                db_missing_reported = False
                logger.error("账户任务恢复失败：%s", type(exc).__name__)
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except TimeoutError:
            pass

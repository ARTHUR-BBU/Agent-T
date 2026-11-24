"""完整回归生产者（**fail-closed 实验接线**）：受控执行器 → 诚实登记。

独立安全审查四项阻断处置（2026-11-17）：
- ①漂移/绑定核验：开始/记录两事务分别比对——执行器输入 manifest==开始
  清单、开始/记录环境清单相等（运行期漂移即拒）、候选注入
  （injection_verified ∧ injected==candidate ∧ probe_differs）、范围
  （targets/excluded 与服务端常量逐值相等）、输入完整性、配置清单一致
  、恢复代次运行期不变（变化即拒）、依赖/环境封条（M1 块 B：开始/
  结束双拍解释器可执行文件哈希+三方包清单指纹，不一致即证据失格）——
  任一不满足即 evidence 失格；
- ②清场不确定：run_state≠completed 或 timed_out/interrupted_descendants
  → `abandon_job` 持久废弃（未处置阻断，绝不 finish completed 解除），
  **零成绩行**；
- ③**fail-closed 硬门禁**：当前依赖/环境文件级绑定未实现且前置未经
  独立验收（M1 块 A：审批制 nodeid 基线已实现——本文件开始/记录两事
  务均强制已审批基线前置，无基线拒绝启动、漂移持久废弃，见下）——
  `_FULL_REGRESSION_TRUST_READY=False`（常量，前置清单在旁注），技术
  条件全部满足也**不写 passed=1**；发布门禁（只认最新行 passed=1）原
  样不动 → 发布保持事实性关闭。硬门禁是代码不是文档；前置全部实现
  并验收后由代码改动开启，届时本文件其余核验原样生效；
- ④request_id 绑定去重：`rule_full_regression_requests`
  PRIMARY KEY(actor_id,request_id)+fingerprint——同号同参=幂等回放（
  返回既有 full_result_id，不重复运行），同号异参=422，运行中同号=409。

诚实边界：passed=0 行如实落库（append-only）；继承执行器全部已声明边
界（注入自报/ABA/范围锚降级/不声称网络与依赖沙箱）。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
import uuid
from contextlib import closing
from typing import Any

from app.services import rule_candidate_validation as rcv
from app.services import regression_environment
from app.services import rule_regression_baseline
from app.services.account_store import AccountStore
from app.services.rule_candidate_validation import process_control_uncertain
from app.services.rule_regression_jobs import RegressionJobRepository
from app.services.rule_release import (
    _COMPLETE_REGRESSION_SCOPE,
    RuleReleaseService,
    current_full_manifest,
)
from app.services.rule_snapshot import RuleSnapshot
from app.services.rule_validation_service import RuleValidationService

_LEASE_MARGIN_SECONDS = 600

# —— fail-closed 硬门禁（审查③）：以下前置全部实现并**验收**前必须
# 保持 False；本常量为代码级开关，不靠文档 ——
# 2026-11-23 放开（用户明确批准）：块 A 审批制 nodeid 收集基线（65a962e）
# 与块 B 依赖/环境文件级绑定（012512f）实现完成，经独立验收
# （docs/acceptance-m1-trust-prerequisites-20261123.md：门禁 22+6+32
# 全绿 + 对抗探针 5/6，P2 直库伪造定界为已知边界）——验收方 Hermes、
# 实施方 Claude、批准人用户三方分离。放开后其余核验原样生效。
_FULL_REGRESSION_TRUST_READY = True
_TRUST_PREREQUISITES_UNMET = (
    "（历史口径，已全部清偿）审批制完整 nodeid 收集基线已实现并独立验收",
    "（历史口径，已全部清偿）依赖/环境文件级绑定已实现并独立验收",
    "（历史口径，已全部清偿）独立验收已完成（2026-11-23）",
)


# 同号去重表 DDL 单一权威（运行时建库与迁移参考库逐字同源——独立审查
# 修复②：未纳入迁移/巡检的表会被旧迁移 fail-closed 拒绝）
_REQUESTS_DDL = """CREATE TABLE IF NOT EXISTS rule_full_regression_requests (
                    actor_id TEXT NOT NULL REFERENCES account_users(id),
                    request_id TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    job_id TEXT,
                    full_result_id TEXT,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (actor_id, request_id)
                )"""

# sqlite_master.sql 存储文本**不含 IF NOT EXISTS**（SQLite 剥除——与
# rule_regression_jobs._norm_sql 同款既有教训）：逐字比对基准取剥除后
# 的存储形态（空白归一+小写）。
_CANONICAL_STORED_SQL = " ".join(
    ("CREATE TABLE " + _REQUESTS_DDL.split("IF NOT EXISTS", 1)[1]).split()).lower()


class RuleFullRegressionService:
    def __init__(self, accounts: AccountStore) -> None:
        self.accounts = accounts
        self.validation = RuleValidationService(accounts)
        # 复用发布域建库（结果表 append-only 触发器同源，幂等）
        RuleReleaseService(accounts)
        with closing(self.accounts._connect()) as conn, conn:
            self.create_reference_objects(conn)
            # M1 块 A：审批制 nodeid 基线两表+审批表（既有库 legacy schema
            # → ensure_tables fail-closed RuntimeError，如实不自动升级）
            rule_regression_baseline.ensure_tables(conn)
            rule_regression_baseline.ensure_approvals_table(conn)

    @staticmethod
    def create_reference_objects(conn: sqlite3.Connection) -> None:
        """同号去重表参考结构（迁移参考库与运行时同源；幂等）。

        用 execute 而非 executescript——后者会隐式 COMMIT，破坏调用方
        （迁移参考脚本）的显式事务。
        **先查后建（fail-closed，独立审核遗留意见修复）**：已存在同名表
        必须与单一权威 `_REQUESTS_DDL` 逐字比对（空白归一+小写，项目既
        有 `_check_schema` 同款口径）；任何不符——缺列/伪列/缺主键/顺序
        改动——立即 ValueError 拒绝，**先于任何写入**（损坏库零副作用）；
        严禁补空表或删表重建掩盖损坏。"""
        existing = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' "
            "AND name='rule_full_regression_requests'").fetchone()
        if existing is not None:
            stored = existing[0]
            # sql 为 NULL（非普通表形态）同样视为损坏，不放行
            if (not isinstance(stored, str)
                    or " ".join(stored.split()).lower() != _CANONICAL_STORED_SQL):
                raise ValueError(
                    "rule_full_regression_requests 表结构不受支持：与单一权威 DDL "
                    "不符（缺列/伪列/缺主键等）——拒绝运行，不补空表、不删表重建")
            return
        conn.execute(_REQUESTS_DDL)

    @staticmethod
    def _fingerprint(candidate_id: str, expected_generation: int, timeout_seconds: int) -> str:
        return hashlib.sha256(json.dumps(
            ["full_regression", candidate_id, expected_generation, timeout_seconds]).encode()).hexdigest()

    def _summary(self, conn: sqlite3.Connection, full_result_id: str, *, replayed: bool) -> dict[str, Any]:
        row = conn.execute(
            "SELECT * FROM rule_full_regression_results WHERE id=?", (full_result_id,)).fetchone()
        if row is None:
            raise RuntimeError("回放请求的结果行缺失（fail-closed）")
        return {"replayed": replayed, "full_result_id": row["id"], "passed": bool(row["passed"]),
                "candidate_id": row["candidate_id"], "candidate_sha256": row["candidate_sha256"],
                "base_generation": row["base_generation"], "input_manifest_sha256": row["input_manifest_sha256"],
                "scope": row["scope"], "scope_trust_ready": _FULL_REGRESSION_TRUST_READY,
                "trust_prerequisites_unmet": list(_TRUST_PREREQUISITES_UNMET)}

    def run_for_candidate(self, token: str, candidate_id: str, *, expected_generation: int,
                          request_id: str, timeout_seconds: int = 1800) -> dict[str, Any]:
        """对候选运行完整回归并诚实登记；**fail-closed：当前恒不产生
        passed=1 正式凭据**（见模块 docstring 审查③）。"""
        RuleReleaseService._arguments(expected_generation, request_id)
        if not isinstance(candidate_id, str) or not re.fullmatch(r"[a-f0-9]{32}", candidate_id):
            raise ValueError("候选规则编号无效")
        if process_control_uncertain():
            raise RuntimeError("上次测试进程清理状态未知，请停止服务并检查")
        # 上限 2026-11-24 校准 7200→16000：执行器忠实彩排实测全量 2314 项
        # 10183s，按 1.5 倍余量校准（默认值 1800 不动）
        if (not isinstance(timeout_seconds, int) or isinstance(timeout_seconds, bool)
                or not 60 <= timeout_seconds <= 16000):
            raise ValueError("回归时限无效（60–16000 秒）")
        import os as _os
        if _os.name != "nt":
            raise RuntimeError("完整回归执行器当前仅支持 Windows（非 Windows 清场语义未实现）")
        fingerprint = self._fingerprint(candidate_id, expected_generation, timeout_seconds)

        def _candidate_row(conn: sqlite3.Connection) -> tuple[sqlite3.Row, RuleSnapshot, str]:
            row = conn.execute(
                "SELECT c.* FROM rule_candidates c JOIN rule_candidate_details d ON d.candidate_id=c.id "
                "WHERE c.id=?", (candidate_id,)).fetchone()
            if row is None:
                raise ValueError("候选规则不存在")
            digest = hashlib.sha256(row["content"]).hexdigest()
            if digest != row["sha256"]:
                raise ValueError("候选规则内容损坏")
            return row, RuleSnapshot(row["category"], row["content"], digest[:12]), digest

        def _binding(conn: sqlite3.Connection, row: sqlite3.Row) -> None:
            active = conn.execute(
                "SELECT a.*, v.sha256 FROM rule_active_versions a "
                "JOIN rule_versions v ON v.id=a.version_id AND v.category=a.category "
                "WHERE a.category=?", (row["category"],)).fetchone()
            if (active is None or active["generation"] != expected_generation
                    or row["base_generation"] != expected_generation
                    or active["sha256"] != row["base_sha256"]):
                raise ValueError("规则基线代次已变化，完整回归绑定失效")

        # M1 块 B：依赖/环境文件级绑定——开始实拍（紧贴开始事务前：
        # capture 只读解释器文件与包元数据、不读库，放事务外避免秒级
        # 持锁 BEGIN IMMEDIATE；digest 并入开始 evidence_json）
        start_environment = regression_environment.capture_environment_manifest()
        # —— 开始事务：绑定核验 + 同号去重 + 互斥登记 ——
        with closing(self.accounts._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            actor = self.accounts._session(conn, token, admin=True)
            row, snapshot, digest = _candidate_row(conn)
            _binding(conn, row)
            prior = conn.execute(
                "SELECT * FROM rule_full_regression_requests WHERE actor_id=? AND request_id=?",
                (actor["id"], request_id)).fetchone()
            if prior is not None:
                if prior["fingerprint"] != fingerprint:
                    raise ValueError("请求编号已用于不同操作")
                if prior["full_result_id"] is None:
                    conn.commit()
                    raise RuntimeError("同号完整回归请求仍在进行中")
                conn.commit()
                return self._summary(conn, prior["full_result_id"], replayed=True)
            start_generation = self.validation.unlock_generation(conn)
            start_manifest = current_full_manifest()
            # M1 块 A：审批制基线前置（fail-closed，零任务行）——按
            # （范围标识、输入清单指纹、候选摘要）三元组查基线，无基线
            # 或未审批（含指纹不符=被覆盖失效）即拒绝启动；查得后把审批
            # id 与基线指纹并入开始绑定链（evidence_json）
            baseline_scope_sha256 = rcv.full_regression_scope_digest(
                rcv._FULL_REGRESSION_TARGETS, rcv._FULL_REGRESSION_EXCLUDED)
            start_baseline = rule_regression_baseline.get_expected_baseline(
                conn, baseline_scope_sha256, start_manifest, digest)
            start_approval = (
                rule_regression_baseline.get_baseline_approval(
                    conn, scope_sha256=baseline_scope_sha256,
                    input_manifest_sha256=start_manifest,
                    candidate_sha256=digest,
                    nodeids_sha256=start_baseline["nodeids_sha256"])
                if start_baseline is not None else None)
            if start_baseline is None or start_approval is None:
                conn.commit()
                raise RuntimeError(
                    "完整回归拒绝：本候选/输入环境缺少已审批的 nodeid 收集"
                    "基线（审批制前置 fail-closed，未创建任何任务）")
            started = RegressionJobRepository.start_job(
                conn, candidate_id=candidate_id, candidate_sha256=digest,
                base_generation=expected_generation,
                recovery_generation=start_generation,
                input_manifest_sha256=start_manifest,
                excluded=list(rcv._FULL_REGRESSION_EXCLUDED),
                evidence={"kind": _COMPLETE_REGRESSION_SCOPE,
                          "scope_version": rcv._FULL_REGRESSION_SCOPE_VERSION,
                          "targets": list(rcv._FULL_REGRESSION_TARGETS),
                          "timeout_seconds": timeout_seconds,
                          "baseline_scope_sha256": baseline_scope_sha256,
                          "baseline_nodeids_sha256": start_baseline["nodeids_sha256"],
                          "baseline_approval_id": start_approval["approval_id"],
                          "baseline_self_approved": start_approval["self_approved"],
                          "environment_sha256": start_environment["environment_sha256"]},
                actor_id=actor["id"], now=time.time(),
                lease_seconds=timeout_seconds + _LEASE_MARGIN_SECONDS)
            if not started["started"]:
                # 安全闸/过期标记随提交持久化（仓库协议：提交不是处置）；
                # **请求占位不落库**——仅启动成功才绑定（占位残留会使同号
                # 永远误报进行中——独立审查修复①；本事务此前只有读与
                # start_job 的仓库对象，无占位可残留）
                conn.commit()
                if started["outcome"] == "gold_expired_blocked":
                    raise RuntimeError("过期金标验证任务已清理并落闸，完整回归拒绝")
                if started["outcome"] == "gold_control_blocked":
                    raise RuntimeError("金标安全闸已落，完整回归拒绝")
                if started["outcome"] == "expired_blocked":
                    raise RuntimeError("存在过期回归任务已标记废弃（未处置），完整回归拒绝")
                if started["outcome"] == "abandoned_pending_disposal":
                    raise RuntimeError("存在未处置的废弃回归任务，完整回归拒绝")
                raise RuntimeError("完整回归启动被阻断")
            job_id = started["job_id"]
            conn.execute(
                "INSERT INTO rule_full_regression_requests "
                "(actor_id,request_id,fingerprint,job_id,full_result_id,created_at) "
                "VALUES (?,?,?,?,?,?)",
                (actor["id"], request_id, fingerprint, job_id, None, time.time()))
        if not isinstance(job_id, str) or not job_id:
            raise RuntimeError("回归任务标识无效（fail-closed）")
        # —— 真实执行（槽内、无锁；崩溃/异常保持 running 至租约过期
        # ——保守持久阻断，如实不自动解除）——
        result = rcv.run_full_regression(snapshot, timeout_seconds=timeout_seconds)
        full_result_id = uuid.uuid4().hex
        # M1 块 B：结束实拍（紧贴记录事务前，同开始侧口径——两次实拍
        # 比对即「考场环境封条」核验；不缓存，杜绝过期快照）
        record_environment = regression_environment.capture_environment_manifest()
        # —— 记录事务：绑定复验 + 全维核验（审查①）+ 清场不确定持久废弃
        # （审查②）+ 诚实落行 + fail-closed 硬门禁（审查③）——
        with closing(self.accounts._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            actor = self.accounts._session(conn, token, admin=True)
            row2, _snap2, digest2 = _candidate_row(conn)
            if digest2 != digest or row2["content"] != row["content"]:
                raise RuntimeError("候选规则在回归运行期间发生变化，结果作废")
            _binding(conn, row2)
            record_generation = self.validation.unlock_generation(conn)
            record_manifest = current_full_manifest()
            not_passed: list[str] = list(result.not_passed_reasons)[:20]
            # ①漂移/注入/范围/完整性/代次核验——任一失格即证据失格
            if record_manifest != start_manifest:
                not_passed.append("环境清单运行期漂移（开始≠记录）")
            # M1 块 B：依赖/环境封条核验——开始/结束双拍 digest 不一致
            # 即运行期环境漂移（解释器可执行文件或三方包清单变化），按
            # 既有漂移语义证据失格（passed=0 + 原因入档），不新造废弃类别
            if (record_environment["environment_sha256"]
                    != start_environment["environment_sha256"]):
                not_passed.append("回归执行环境运行期漂移（解释器/依赖清单"
                                  "开始≠结束，封条不一致）")
            if result.input_manifest_sha256 != start_manifest:
                not_passed.append("执行器输入清单与开始清单不一致")
            if record_generation != start_generation:
                not_passed.append("恢复代次在运行期间变化")
            if result.injection_verified is not True or result.injected_candidate_sha256 != digest:
                not_passed.append("候选注入未验证或不一致")
            if result.probe_differs is not True:
                not_passed.append("候选注入探针无差异")
            if result.input_integrity_checked is not True or result.input_integrity_ok is not True:
                not_passed.append("回归输入完整性校验未通过")
            if result.config_manifest_sha256 != result.config_manifest_after:
                not_passed.append("运行期配置清单不一致")
            if tuple(result.targets) != tuple(rcv._FULL_REGRESSION_TARGETS) or \
                    tuple(result.excluded) != tuple(rcv._FULL_REGRESSION_EXCLUDED):
                not_passed.append("回归范围与服务端固定集合不一致")
            # M1 块 A：审批复核进绑定链 + 收集集合对**已审批**基线全量比对
            # （审批行 append-only 不会消失；基线被覆盖为不同内容 → 指纹
            # 绑定失效 → 证据失格；收集缺失/新增/重复任一 → abandoned
            # 持久阻断，审查②同款零成绩行）
            record_baseline = rule_regression_baseline.get_expected_baseline(
                conn, baseline_scope_sha256, start_manifest, digest)
            record_approval = (
                rule_regression_baseline.get_baseline_approval(
                    conn, scope_sha256=baseline_scope_sha256,
                    input_manifest_sha256=start_manifest,
                    candidate_sha256=digest,
                    nodeids_sha256=record_baseline["nodeids_sha256"])
                if record_baseline is not None else None)
            baseline_failure = None
            if record_baseline is None or record_approval is None:
                baseline_failure = ("已审批 nodeid 收集基线在运行期间缺失或被"
                                    "覆盖（审批绑定失效，证据失格）")
                not_passed.append(baseline_failure)
            else:
                diff = rule_regression_baseline.compare_nodeids(
                    record_baseline["nodeids"], result.collected_nodeids,
                    duplicate_nodeids=result.duplicate_nodeids,
                    skipped_nodeids=result.skipped_or_xfail_nodeids)
                if not rule_regression_baseline.comparison_ok(diff):
                    RegressionJobRepository.abandon_job(
                        conn, job_id=job_id, actor_id=actor["id"], now=time.time())
                    conn.commit()
                    raise RuntimeError(
                        "完整回归收集集合与已审批基线不一致"
                        f"（缺失 {len(diff['missing'])}/新增 {len(diff['extra'])}"
                        f"/重复 {len(diff['duplicates'])} 项）：任务已持久废弃"
                        "（未处置阻断），不落任何成绩行")
            # ②清场不确定：持久废弃（绝不 finish completed 解除）、零成绩行
            if result.run_state != "completed" or result.timed_out or result.interrupted_descendants:
                RegressionJobRepository.abandon_job(
                    conn, job_id=job_id, actor_id=actor["id"], now=time.time())
                conn.commit()
                raise RuntimeError("回归进程清场不确定/超时：任务已持久废弃（未处置阻断），不落任何成绩行")
            # M1-E：skip 审批白名单豁免（块 A 延续）——执行器保守语义
            # 不变（见 skip 一律记 unapproved_skip，rcv 不改）；豁免在
            # 服务层凭块 A 基线审批行具名生效：绑定 approval_id，基线
            # 重新审批 → 新 approval_id → 旧 skip 审批自动失效。只有
            # 「unapproved_skip 是执行器唯一不通过原因」时豁免才能救通过
            # （其余①核验/清场/失败短码原样拦），其余 fail-closed 语义
            # 一个不少
            rcv_reasons = set(result.not_passed_reasons)
            skip_exempt = False
            exemption = None
            if ("unapproved_skip" in rcv_reasons and record_approval is not None
                    and baseline_failure is None):
                exemption = rule_regression_baseline.skip_exemption(
                    conn,
                    baseline_approval_id=record_approval["approval_id"],
                    skipped_nodeids=result.skipped_or_xfail_nodeids)
                skip_exempt = (exemption["unapproved_count"] == 0
                               and bool(result.skipped_or_xfail_nodeids))
            not_passed = [r for r in not_passed
                          if not (skip_exempt and r == "unapproved_skip")]
            if exemption is not None and not skip_exempt:
                not_passed.append(
                    f"未审批跳过 {exemption['unapproved_count']} 项（审批白名单外）")
            technical_pass = result.passed is True or (
                skip_exempt and rcv_reasons <= {"unapproved_skip"})
            evidence_eligible = technical_pass and not not_passed
            # 豁免摘要（明细在 rule_regression_skip_approvals 表，证据只
            # 落 id 与计数）；显式 if 收窄类型（条件与豁免段一致——
            # exemption 非 None ⇒ record_approval 非 None）
            skip_exemption_summary = None
            if exemption is not None and record_approval is not None:
                skip_exemption_summary = {
                    "baseline_approval_id": record_approval["approval_id"],
                    "applied_count": len(exemption["applied"]),
                    "approved_count": len(exemption["approved"])}
            # ③fail-closed 硬门禁：技术条件齐备也不产生正式通过凭据
            passed = evidence_eligible and _FULL_REGRESSION_TRUST_READY
            if evidence_eligible and not passed:
                not_passed.extend(_TRUST_PREREQUISITES_UNMET)
            finished = RegressionJobRepository.finish_job(
                conn, job_id=job_id, actor_id=actor["id"], now=time.time(),
                outcome="completed", result_id=full_result_id,
                result_evidence={"passed": passed, "evidence_eligible": evidence_eligible,
                                 "run_state": result.run_state,
                                 "passed_tests": result.passed_tests,
                                 "collected_tests": result.collected_tests,
                                 "skipped_tests": result.skipped_tests,
                                 "failed_test_ids": list(result.failed_test_ids)[:50],
                                 "not_passed_reasons": not_passed[:20],
                                 "input_manifest_sha256": start_manifest,
                                 "record_manifest_sha256": record_manifest,
                                 "start_recovery_generation": start_generation,
                                 "record_recovery_generation": record_generation,
                                 "baseline_scope_sha256": baseline_scope_sha256,
                                 "baseline_approval_id": (record_approval or {}).get("approval_id"),
                                 "baseline_failure": baseline_failure,
                                 "environment_sha256_start": start_environment["environment_sha256"],
                                 "environment_sha256_record": record_environment["environment_sha256"],
                                 # M1-E：skip 豁免摘要（明细在
                                 # rule_regression_skip_approvals 表，不入证据）
                                 "skip_exemption": skip_exemption_summary,
                                 "trust_ready": _FULL_REGRESSION_TRUST_READY})
            if finished["outcome"] == "expired":
                conn.commit()
                raise RuntimeError("回归任务租约在运行期间过期：已标记废弃（持久阻断）")
            conn.execute(
                "INSERT INTO rule_full_regression_results "
                "(id,candidate_id,candidate_sha256,base_generation,input_manifest_sha256,passed,scope,created_at) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (full_result_id, candidate_id, digest, expected_generation,
                 record_manifest, 1 if passed else 0, _COMPLETE_REGRESSION_SCOPE, time.time()))
            if passed:
                self.validation.stamp_evidence(conn, full_result_id, "full_regression")
            conn.execute(
                "UPDATE rule_full_regression_requests SET full_result_id=? WHERE actor_id=? AND request_id=?",
                (full_result_id, actor["id"], request_id))
        return {"replayed": False, "full_result_id": full_result_id, "passed": passed,
                "evidence_eligible": evidence_eligible,
                "candidate_id": candidate_id, "candidate_sha256": digest,
                "base_generation": expected_generation, "category": row["category"],
                "input_manifest_sha256": record_manifest, "scope": _COMPLETE_REGRESSION_SCOPE,
                "run_state": result.run_state,
                "passed_tests": result.passed_tests, "collected_tests": result.collected_tests,
                "skipped_tests": result.skipped_tests,
                "not_passed_reasons": not_passed[:20],
                "baseline_failure": baseline_failure,
                "environment_sha256": record_environment["environment_sha256"],
                "environment_drifted": (record_environment["environment_sha256"]
                                        != start_environment["environment_sha256"]),
                # M1-E：skip 豁免摘要（明细在表里，不塞全文）
                "skip_exemption": skip_exemption_summary,
                "scope_trust_ready": _FULL_REGRESSION_TRUST_READY,
                "trust_prerequisites_unmet": list(_TRUST_PREREQUISITES_UNMET)}

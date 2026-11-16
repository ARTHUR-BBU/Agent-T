"""Admin-only candidate regression experiment wiring; experiment evidence only.

最小真实回归实验接线（基线 2c07562 后续块）：把已实现的持久实验任务
仓库、候选回归实验执行器与同库双向互斥接成一条受控生命周期。

诚实边界（逐条，不做冒充）：
- **仅管理员**可发起；开始与结束事务内各做一次会话认证（撤销的会话
  在结束重验被拒）；
- 成绩只写实验任务仓库自身的 result_evidence_json——**不写**
  `rule_full_regression_results`（独立审核裁定回退：实验成绩不进入
  正式成绩表——避免遮挡正式成绩、避免改变发布证据语义；发布查询
  保持**最新任意行原语义**，晚写入异常行会使发布拒绝而非被忽略；
  正式完整回归生产者仍未接入）——不产发布凭据、不接发布；本服务
  产物一律是「实验成绩」，不称为完整发布回归；
- 复用 `rule_job_mutex` 同库互斥：实验运行中/未处置 abandoned 自动
  阻断 validate/approve/publish（既有守卫消费），反向被金标 running
  或已落闸阻断（仓库 start 的金标联动）；
- 开始绑定：候选完整性 + 基线绑定（content/sha/generation 对照
  active version）+ 运行参数证据；结束严格复验同一绑定 + 会话重验 +
  恢复代次未变 + 租约（仓库 finish 契约内判过期）；
- **没有 failed 出路**：结束复验任何失败（撤权/漂移/代次变化/异常）→
  事务回滚、任务**保持 running**（直至租约过期被任意后续启动标记
  abandoned）——不存在「失败即放行」；
- 进程清理不确定/超时/中断（executor run_state != completed 或进程
  内不确定事件置位）→ finish 为 **abandoned**（持久阻断，提交不是
  处置；无自动处置，解除途径不存在）；
- 安全完成但测试失败（exit 非零/用例失败/完整性变化）→ completed +
  如实证据（passed=False + not_passed_reasons）——允许修复后重试，
  与清场类失败严格区分；本服务不把这些失败当作「通过」；
- 进程崩溃 → running 行留存 → 后续启动按租约过期标 abandoned（持久
  阻断链）；进程内不确定事件不跨重启，持久化由该链承担（如实）。
- **完整输入证据绑定（M1 第四块）**：开始前（**写锁外**——指纹计算
  遍历全仓耗时，不得占用 BEGIN IMMEDIATE 写锁）获取完整输入指纹
  `current_full_manifest()`（与发布校验同源函数；执行器经
  candidate_workspace 导入同一实现，生产中两者同指仓库根，指纹精确
  可比），绑定进任务 evidence；结束前（写锁外）重算，结束事务内纯
  比较：`结束指纹 == 开始指纹 == 执行器输入指纹` 且执行器完整性核
  验通过才可 completed——任一漂移/读取失败/不一致 → abandoned（不
  得标记成功）。
- **运行所用绑定核验（M1 输入闭环）**：结束事务内比对 ①执行器**自报
  注入候选摘要** == 数据库候选字节摘要（injection_verified——执行器
  报告一致性口径：自报发生在子进程 pytest.main 前，**不证明每个测试
  实际使用候选配置**）②执行器**报告的运行范围**（targets/excluded，
  入口快照的值：spec 序列化与报告同源）== 开始绑定的范围（开始绑定
  是另一次读取、按值比对）——任一不符 abandoned（不得标记成功）。
  绑定字段全部落在任务行（evidence_json/
  result_evidence_json，状态机触发器强制 running→终态两列不可变），
  审计者可脱离本服务复验；请求参数（candidate_id/timeout）无法影响
  任何绑定源。**结束事务失败（DB 故障/复验异常）任务可能保持
  running**（直至租约过期被标 abandoned——持久阻断链，如实）。
- **诚实声明（ABA/沙箱/凭据）**：前后摘要**无法证明中途 ABA**（改
  后还原不可检）；开始指纹是开始事务**前**的快照（与事务间存在窗口
  ）；指纹计算非沙箱、实验成绩非正式回归凭据；**正式回归不得使用本
  试验结果**；不接正式发布、不自动解锁。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from dataclasses import asdict
from typing import Any

from app.services import rule_candidate_validation
from app.services import rule_validation_service
from app.services.account_store import AccountStore
from app.services.rule_candidate_validation import (
    current_input_manifest,
    full_regression_scope_digest,
    run_full_regression,
)
from app.services.rule_job_mutex import regression_block_message, regression_block_state
from app.services.rule_regression_jobs import RegressionJobRepository
from app.services.rule_release import current_full_manifest
from app.services.rule_snapshot import RuleSnapshot

_LEASE_MARGIN_SECONDS = 900


class RegressionExperimentService:
    """管理员专用候选回归实验生命周期（无 HTTP 路由）。"""

    _SLOT = threading.BoundedSemaphore(1)

    def __init__(self, accounts: AccountStore) -> None:
        self.accounts = accounts

    @staticmethod
    def _now() -> float:
        return time.time()

    @staticmethod
    def _unlock_generation(conn: sqlite3.Connection) -> int:
        """恢复代次（unlock 行计数）。前置：`_verify_recovery_ledger`
        严格一致性核验（marker/成对账本/保护触发器，复用验证服务构造
        器同一检查——只核验不修复，损坏库 fail-closed，不在事务内重入
        构造器）。"""
        rule_validation_service._verify_recovery_ledger(conn)
        return conn.execute(
            "SELECT COUNT(*) FROM rule_validation_recovery_log "
            "WHERE action='unlock'").fetchone()[0]

    def _baseline(self, conn: sqlite3.Connection, category: str) -> tuple[bytes, int]:
        row = conn.execute(
            "SELECT v.content, v.sha256, a.generation FROM rule_active_versions a "
            "JOIN rule_versions v ON v.id=a.version_id "
            "WHERE a.category=? AND v.category=a.category", (category,)).fetchone()
        if row is None:
            raise ValueError("品类规则版本未初始化")
        raw = row["content"]
        if hashlib.sha256(raw).hexdigest() != row["sha256"]:
            raise ValueError("规则版本内容损坏")
        return raw, row["generation"]

    def _candidate(self, conn: sqlite3.Connection, candidate_id: str) -> sqlite3.Row:
        row = conn.execute(
            "SELECT * FROM rule_candidates WHERE id=?", (candidate_id,)).fetchone()
        if row is None:
            raise ValueError("候选规则不存在")
        if hashlib.sha256(row["content"]).hexdigest() != row["sha256"]:
            raise ValueError("候选规则内容损坏")
        return row

    def run_experiment(self, token: str, candidate_id: str, *,
                       timeout_seconds: int = 1800) -> dict[str, Any]:
        if (not isinstance(timeout_seconds, int) or isinstance(timeout_seconds, bool)
                or not 60 <= timeout_seconds <= 3600):
            raise ValueError("回归时限无效（60–3600 秒）")
        if not self._SLOT.acquire(blocking=False):
            raise RuntimeError("已有候选回归实验在运行，请稍后再试")
        job_id: str | None = None
        try:
            # 只读管理员身份预校验（独立审核修正）：耗时全仓指纹扫描前
            # 先做廉价只读校验——无效/无权身份不做秒级 IO；写事务内继续
            # 重验（防预校验与加锁之间的 TOCTOU）
            self.accounts.authenticate(token, admin=True)
            # —— 完整输入指纹（写锁外：耗时遍历不得占用 BEGIN IMMEDIATE
            # 写锁；位于 try/finally 内——读取抛错也保证槽位归还，不会
            # 泄漏槽造成后续永久拒绝）；计算失败干净中止，任务未创建、
            # 无阻断泄露 ——
            full_start_manifest = current_full_manifest()
            # —— 开始事务：管理员认证 + 绑定 + 互斥 + 任务创建 ——
            with closing(self.accounts._connect()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                actor = self.accounts._session(conn, token, admin=True)
                candidate = self._candidate(conn, candidate_id)
                digest = candidate["sha256"]  # 完整性已在 _candidate 核验
                baseline, generation = self._baseline(conn, candidate["category"])
                if baseline != candidate["baseline"] or generation != candidate["base_generation"]:
                    raise ValueError("规则基线已变化")
                snapshot = RuleSnapshot(candidate["category"], candidate["content"],
                                        digest[:12])
                now = self._now()
                RegressionJobRepository.ensure_repository(conn)
                block = regression_block_state(conn, now)
                if block is not None:
                    # 过期 abandoned 标记随本事务持久化（提交不是处置）——
                    # 先提交后拒绝，与 validate 同协议
                    conn.commit()
                    raise RuntimeError(regression_block_message(block))
                # 恢复代次绑定：**同一开始事务内先读取真实代次再创建任务**
                # （严格一致性核验在前——损坏账本 fail-closed，不自动修复）
                start_generation = self._unlock_generation(conn)
                run_params = {
                    "category": candidate["category"],
                    "candidate_sha256": digest,
                    "base_generation": generation,
                    "recovery_generation": start_generation,
                    "timeout_seconds": timeout_seconds,
                    "targets": list(rule_candidate_validation._FULL_REGRESSION_TARGETS),
                    "excluded": list(rule_candidate_validation._FULL_REGRESSION_EXCLUDED),
                    "start_input_manifest_sha256": current_input_manifest(snapshot),
                    "full_input_manifest_sha256": full_start_manifest,
                }
                # 范围冻结锚：开始绑定的范围摘要（审计者可由 run_params
                # 列表重算比对；结束事务与执行器报告的 scope_sha256 三方
                # 一致才可 completed）
                run_params["scope_sha256"] = full_regression_scope_digest(
                    run_params["targets"], run_params["excluded"])
                started = RegressionJobRepository.start_job(
                    conn, candidate_id=candidate_id, candidate_sha256=digest,
                    base_generation=generation,
                    recovery_generation=start_generation,
                    input_manifest_sha256=run_params["start_input_manifest_sha256"],
                    excluded=run_params["excluded"], evidence=run_params,
                    actor_id=actor["id"], now=now,
                    lease_seconds=timeout_seconds + _LEASE_MARGIN_SECONDS)
                if not started["started"]:
                    # 金标联动结果（金标清理/落闸已写入）：先提交后拒绝
                    conn.commit()
                    if started["outcome"] == "gold_expired_blocked":
                        raise RuntimeError("过期金标验证任务已清理并落闸，实验回归拒绝")
                    if started["outcome"] == "gold_control_blocked":
                        raise RuntimeError("金标安全闸已落，实验回归拒绝")
                    raise RuntimeError("实验回归启动被阻断")  # 防御（前置已查）
                job_id = started["job_id"]
            # 显式校验（pyright/独立审核）：开始事务必须产出合法 job_id
            # ——非法值 fail-closed 拒绝（异常收尾无 running 行可泄露），
            # 不忽略类型、不自动放行
            if not isinstance(job_id, str) or not job_id:
                raise RuntimeError("实验任务标识无效，实验回归拒绝（fail-closed）")
            # —— 真实执行（槽内、无锁；崩溃/异常即保持 running）——
            result = run_full_regression(snapshot, timeout_seconds=timeout_seconds)
            # —— 结束前重算完整输入指纹（写锁外；读取失败=不可核验）——
            full_end_manifest: str | None = None
            fingerprint_error: Exception | None = None
            try:
                full_end_manifest = current_full_manifest()
            except Exception as exc:  # 读取失败按不可核验处理（不标记成功）
                fingerprint_error = exc
            # —— 结束事务：严格复验 + 仓库契约收尾 ——
            with closing(self.accounts._connect()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                actor2 = self.accounts._session(conn, token, admin=True)
                if actor2["id"] != actor["id"]:
                    raise RuntimeError("实验发起账户已变化")
                candidate2 = self._candidate(conn, candidate_id)
                if candidate2["content"] != candidate["content"]:
                    raise ValueError("候选规则在实验期间已变化")
                baseline2, generation2 = self._baseline(conn, candidate["category"])
                if baseline2 != baseline or generation2 != generation:
                    raise ValueError("规则基线在实验期间已变化")
                if (result.category != candidate["category"]
                        or result.candidate_sha256 != digest):
                    raise ValueError("实验结果与候选规则不匹配")
                if self._unlock_generation(conn) != start_generation:
                    raise RuntimeError("实验运行期间发生过安全恢复，结果作废")
                job = conn.execute("SELECT status,recovery_generation,evidence_json FROM "
                                   "rule_regression_jobs WHERE id=?",
                                   (job_id,)).fetchone()
                if job is None or job["status"] != "running":
                    raise RuntimeError("实验任务状态已变化")
                if job["recovery_generation"] != start_generation:
                    raise RuntimeError("实验任务恢复代次绑定不一致")
                # 完整输入证据核验（结束事务内纯比较，计算已在锁外）：
                # 结束指纹 == 开始指纹 == 执行器输入指纹 + 执行器完整性
                # 通过——任一漂移/读取失败/不一致不得标记成功
                input_evidence_ok = (
                    fingerprint_error is None
                    and full_end_manifest == full_start_manifest
                    and result.input_manifest_sha256 == full_start_manifest
                    and bool(result.input_integrity_checked)
                    and bool(result.input_integrity_ok))
                # M1 运行所用绑定核验（结束事务内纯比较；绑定字段全部来自
                # 服务端 DB/常量/执行器自检，请求参数无法影响——不可由请
                # 求者伪造）：
                # ① 候选绑定：执行器**自报注入摘要**（子进程 pytest.main
                #    前写入）== 数据库候选摘要且注入自检通过——执行器报
                #    告一致性口径，不证明每个测试实际使用候选配置；
                # ② 范围绑定：执行器报告的运行范围（入口不可变快照）==
                #    开始事务绑定的范围（服务端常量，非请求参数）。
                bound = json.loads(job["evidence_json"])
                candidate_binding_ok = (
                    result.injected_candidate_sha256 == digest
                    and result.injection_verified is True)
                scope_binding_ok = (
                    result.targets == tuple(bound.get("targets") or ())
                    and result.excluded == tuple(bound.get("excluded") or ())
                    and result.scope_sha256 == bound.get("scope_sha256"))
                if result.run_state != "completed" or \
                        rule_candidate_validation.process_control_uncertain() \
                        or not input_evidence_ok \
                        or not candidate_binding_ok \
                        or not scope_binding_ok:
                    # 进程清理不确定/超时/中断/输入证据不可信/运行所用候选
                    # 或范围与绑定不符：受控废弃持久阻断（提交不是处置；
                    # 无自动处置，解除途径不存在）——finish_job 不接受
                    # abandoned，废弃走仓库唯一显式 abandon_job API（原
                    # 发起账户、不写处置字段）
                    finished = RegressionJobRepository.abandon_job(
                        conn, job_id=job_id, actor_id=actor["id"],
                        now=self._now())
                else:
                    # 安全完成（含测试失败）：completed + 如实证据；
                    # result_id 为实验成绩的本地不透明标识（成绩只存任务
                    # 仓库 result_evidence_json——不入正式成绩表）。
                    # **租约过期分支如实**：finish_job 返回 expired 时任务
                    # 已 abandoned，本分支不得写任何成绩/盖章（上方若曾
                    # 写入即阻断①；现成绩写入以 outcome=='completed' 为
                    # 唯一前提，结构性排除）。
                    result_id = uuid.uuid4().hex
                    finished = RegressionJobRepository.finish_job(
                        conn, job_id=job_id, actor_id=actor["id"],
                        now=self._now(), outcome="completed",
                        result_id=result_id,
                        result_evidence=asdict(result))
                self.accounts._audit(conn, actor["id"],
                                     "run_regression_experiment", candidate_id)
            if finished["outcome"] == "expired":
                raise RuntimeError("实验任务租约在运行期间过期：已标记废弃（持久阻断）")
            if finished["outcome"] == "abandoned":
                raise RuntimeError("实验回归进程清理不确定或输入证据核验未通过："
                                   "任务已标记废弃（持久阻断）")
            return {"job_id": job_id, "outcome": "completed", "passed": result.passed,
                    "run_state": result.run_state,
                    "not_passed_reasons": list(result.not_passed_reasons)}
        except Exception:
            # 崩溃/复验失败/撤权/漂移：**不做任何收尾写**——任务保持
            # running（持久阻断直至租约过期被标 abandoned）；执行器的
            # 进程内不确定事件已在其内置位（跨重启由租约链接管）。
            # 本服务不存在 failed 出路——不存在「失败即放行」。
            raise
        finally:
            self._SLOT.release()

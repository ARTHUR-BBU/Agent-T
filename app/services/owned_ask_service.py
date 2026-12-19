# -*- coding: utf-8 -*-
"""Owned 账户模式问答的存储/授权服务（阶段 0：无路由入口、无真实外发）。

职责与边界（boss 指令 + 五审修正）：
- **只做**：同库事务内的 session/owner/TTL 校验、item 资格与审查状态门、
  request_id 幂等/冲突/并发、对话上限与隔离、撤权/到期/未完成状态的
  如实追踪、读写线性化；
- **不做**：路由（CSRF 归未来 HTTP 层）、真实模型外发（responder 由
  调用方注入——responder 为**任意 callable，可联网与否由注入方负责**，
  本服务不声称技术禁网；外发授权/审计归未来外发层，须用户明确授权后
  另开块过审）、调用账本写入、旧共享 /ask 的任何触达。

存储：turn 平移共享语义存 **owner 行内** ``ask_thread.turns``（复用
``OwnedReviewStore.mutate`` 的 BEGIN IMMEDIATE + session + owner + TTL
纪律）——**零新 schema**。**坏数据 fail-closed（数据保全）**：行 JSON
损坏 / 快照非对象 / 对话结构异常（``ask_thread`` 已存在但非 dict、
``turns`` 非 list、turn 非对象、``state`` 缺失或未知、``request_id``
缺失/空/**重复**、``turn_no`` 无效/**不严格递增**（重复/逆序；允许
不连续）、``question``/``item_id``
缺失或空、**processing 轮 claim 三元缺失或空**）一律受控
**unavailable**（统一固定文案，不含敏感内容；T1/T2/读路径一致捕获）
——事务回滚、原始数据字节不变、responder 不被调用；仅**缺失或明确
None** 允许空初始化；绝不静默当空后覆盖历史，也不误判为 failed 后
重试。

读写线性化（可证边界）：
- **T1 预留事务**：状态门 + **基于最新行数据与最新账户 statuses 全量
  重走资格**（漂移 fail-closed）+ item 在场重验 + 保守清扫 + 幂等/冲突
  + 上限 + 追加/复活 processing turn；**在同一提交快照上构建实际传入
  responder 的有界上下文**并计算稳定指纹（``claim_hash``），随 turn 与
  注册表登记持久化；**线性化点 = T1 提交**；在途注册表于 T1 之前预登
  记（entry 含唯一 ``op``），**T1 提交成功后把真实 claim_hash 安全绑定
  到本次 op 的登记条目上**（op 比对守卫；T1 失败回滚由 finally 按 op
  清理）；
- responder 在**事务外**执行（不持锁），上下文即 T1 快照构建的同一
  对象（预检快照仅用于快速失败，绝不进入上下文）；
- **T2 写回事务**：会话/owner/TTL 重验（owned.mutate）+ **所有权重验**
  （turn 的 ``claim_instance/claim_op`` 匹配本次 op）+ **资格与上下文
  指纹重验**（写事务内基于最新数据与最新 statuses 重走资格门、按同一
  构造器重建上下文并比对指纹）——生成期间正文/条目 note/草稿内容/
  statuses/状态漂移 → 按不确定处理，拒绝把旧答案提交为成功；
  **线性化点 = T2 提交**。**只有实际写入并提交成功才向调用方返回
  completed/failed**；行删除/TTL/资格漂移/turn 消失/会话失效一律如实
  unresolved；
- **注册表释放纪律**：整个在途段包在 try/finally（覆盖 BaseException/
  事务失败），finally 只释放**本次 op 持有**的登记——成功/失败/异常/
  重放全部出口零泄漏；
- **未完成状态的保守策略（跨进程所有权未建立前）**：processing turn
  清扫仅以 turn 自身 ``claim_op`` 与注册表精确比对——非本实例在途的
  （他实例/未知归属/已死旧 claim）一律**保守保留 processing/unknown
  原样**，不推断进程死亡、不自动置败、不自动重试、不自动外发；同编号
  再到达诚实阻断（结果未确定）。崩溃/重启同理。可靠的跨进程所有权与
  清场机制建立前保持该口径（见开发后交接开放项）。

responder 结果处理（安全口径）：**失败一律统一安全文案**（「处理失败，
请重试」，responder 提供的 error/raw_text 原文一律不落档——原文可能含
密钥/内部堆栈）；**成功 error 为空**；answer 按 ``llm_ask.OUTPUT_FIELDS``
**真实契约**收窄：键必须全属七个契约字段（契约外字段整体拒绝、不静默
投影）、值必须为字符串、**超限拒绝不截断**（单值/总长上限——截断或
丢键=静默篡改法律建议）、全空拒绝而**任一契约字段非空即接受**（延续
共享 ask 语义，不擅自更严）；raw_text ≤8000。资格门与共享 llm_ask 一致：普通「通过/本类不适用」
条目不进模型（T1/T2 同门 fail closed），仅 需关注 / 有草稿的未找到 /
未争议观点。

隔离：turn 只存在于 owner 行内；跨账户（含管理员）读写经 owner 过滤
一律 not_found（不泄露存在性）。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from dataclasses import dataclass
from typing import Any, Callable

from app.services.account_store import AuthenticationError, AuthorizationError
from app.services.ai_findings import review_findings
from app.services.clause_index import build_clause_context
from app.services.evidence import derive_claims_view
from app.services import llm_ask, llm_remediate
from app.services.owned_review_store import OwnedReviewStore

MAX_TURNS = 50          # 与共享模式 routes._MAX_ASK_TURNS 对齐（追问上限）
_RAW_LIMIT = 8000       # 单轮 raw_text 截断（与共享 _archive_ask_turn 对齐）
_ANSWER_LIMIT = 8000    # 结构化 answer 序列化总长上限
_ANSWER_VALUE_LIMIT = 2000   # answer 单值上限（超限拒绝，不截断）
# answer 字段契约 = llm_ask.OUTPUT_FIELDS（7 个固定字段）——不接受任意键
_OUTPUT_FIELD_SET = frozenset(llm_ask.OUTPUT_FIELDS)
_FAILED_MESSAGE = "处理失败，请重试"   # 失败统一安全文案（唯一出口）
_UNAVAILABLE_MESSAGE = "账户问答暂不可用"   # 受控不可用统一文案（不含敏感内容）
_UNCONFIRMED_MESSAGE = "追问结果未确认（处理超时），请稍后在对话记录中查看"
# 发送前被拦截的原因 → 固定受控文案（responder 经 "blocked" 传入原因码）。
# 「处理失败，请重试」会诱导用户反复重试一件重试也没用的事，这两类
# 请求根本没有发出去，必须如实说明（前端接线实测发现）。
_BLOCKED_MESSAGES = {
    "not_enabled": "追问暂未开启，这次提问没有发送；请联系管理员开启后再试",
    "exhausted": "这份合同的追问额度已用尽，这次提问没有发送；请重新提交合同审查或联系管理员",
}
_TURN_STATES = ("processing", "success", "failed")   # 已知轮次状态白名单


def _thread_turns(data: Any) -> tuple[dict[str, Any], list[Any]]:
    """行内对话结构显式校验（**fail-closed，数据保全**）：
    - ``data`` 非 dict / ``ask_thread`` 已存在但非 dict / ``turns`` 非
      list → 抛 ``OwnedAskError("unavailable")``；
    - turn 逐条严格校验，命中即 unavailable（调用方事务回滚、原始数据
      字节不变、responder 不被调用、**不自动清除/不重试/不外发**）：
      turn 非对象；``state`` 缺失或未知（白名单外）；``request_id``
      缺失/空/超 128 字符/**重复**；``turn_no`` 缺失/非正整数（bool
      冒充也算无效）/**不严格递增**（重复或逆序一律无效——否则新增轮
      取 ``turns[-1]+1`` 会与历史撞号；允许不连续）；``question``/
      ``item_id`` 缺失或空；**processing 轮 claim 三元（instance/op/
      hash）缺失或空**——无法证明所有权安全，保守 unavailable（绝不
      静默当空后覆盖损坏历史/在途 processing，也不误判为 failed 后
      重试）；
    - 仅 ``ask_thread``/``turns`` **缺失或明确 None** 允许空初始化。"""
    if not isinstance(data, dict):
        raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE)
    raw_thread = data.get("ask_thread")
    thread: dict[str, Any]
    if raw_thread is None:
        thread = {"turns": []}
    elif isinstance(raw_thread, dict):
        thread = raw_thread
    else:
        raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE)
    raw_turns = thread.get("turns")
    if raw_turns is None:
        return thread, []
    if not isinstance(raw_turns, list):
        raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE)
    seen_requests: set[str] = set()
    last_turn_no: int | None = None
    for entry in raw_turns:
        if not isinstance(entry, dict):
            raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE)
        if entry.get("state") not in _TURN_STATES:
            raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE)
        request_id = entry.get("request_id")
        if (not isinstance(request_id, str) or not request_id
                or len(request_id) > 128):
            raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE)
        if request_id in seen_requests:
            raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE)
        seen_requests.add(request_id)
        turn_no = entry.get("turn_no")
        if (not isinstance(turn_no, int) or isinstance(turn_no, bool)
                or turn_no < 1):
            raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE)
        if last_turn_no is not None and turn_no <= last_turn_no:
            # 必须严格递增（允许不连续）：重复/逆序会让新增轮
            # turns[-1]+1 撞历史编号——入口阻断，不靠 T2 兜底
            raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE)
        last_turn_no = turn_no
        if not isinstance(entry.get("question"), str) or not entry["question"]:
            raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE)
        if not isinstance(entry.get("item_id"), str) or not entry["item_id"]:
            raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE)
        if entry["state"] == "processing":
            claims = (entry.get("claim_instance"), entry.get("claim_op"),
                      entry.get("claim_hash"))
            if not all(isinstance(claim, str) and claim for claim in claims):
                raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE)
    return thread, raw_turns


class OwnedAskError(Exception):
    """服务层受控错误；code 供未来路由映射 HTTP 状态（本层不发 HTTP）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code  # invalid | not_found | conflict | cap | unauthorized | unavailable


@dataclass(frozen=True)
class AskRequestContext:
    """responder 注入点收到的只读上下文（阶段 0 测试注入合成桩；生产
    路由未来注入真实外发层——注入方可联网，外发授权/审计归外发层，
    本服务不声称技术禁网）。"""

    review_id: str
    question: str
    item: dict[str, Any]
    contract_text: str
    policies: list
    clause_context: Any
    category: str
    stance: str
    history: list
    skip_status_gate: bool
    remediation_draft: dict


class _TurnGone(Exception):
    """T2 写回时 turn 不在/不再是 processing——不得覆盖，回滚收场。"""


class _ContextDrift(Exception):
    """T2 资格/上下文指纹重验失败（撤回、正文/note/草稿/statuses/状态
    漂移）——按不确定处理，拒绝把旧答案提交为成功。"""


class OwnedAskService:
    """同库事务问答存储/授权服务；responder 注入式。"""

    MAX_TURNS = MAX_TURNS

    def __init__(self, owned: OwnedReviewStore) -> None:
        self.owned = owned
        self.instance_id = uuid.uuid4().hex
        # key → {"op": 本次尝试唯一号, "instance": 实例, "claim_hash": 指纹}
        self._inflight: dict[tuple[str, str], dict[str, str]] = {}
        self._lock = threading.Lock()

    # ---------- 对外主流程 ----------

    def begin_ask(self, token: str, review_id: str, *, item_id: str,
                  question: str, request_id: str = "",
                  responder: Callable[[AskRequestContext], dict]) -> dict:
        """预留（T1）→ 事务外 responder → 写回（T2）。

        返回 status ∈ completed|failed|processing|replayed|unresolved；
        completed/failed 仅在 T2 实际写入并提交成功时出现。错误经
        OwnedAskError(code, message) 抛出。"""
        if not callable(responder):
            raise OwnedAskError("invalid", "回答器无效")
        rid_request = (request_id or "").strip() or uuid.uuid4().hex
        if len(rid_request) > 128:
            raise OwnedAskError("invalid", "请求编号无效")
        q_norm = (question or "").strip()
        if not q_norm:
            raise OwnedAskError("invalid", "问题不能为空")
        if len(q_norm) > llm_ask.MAX_QUESTION_CHARS:
            # 超长不截断、直接拒绝（长度限制须如实可见，不得静默砍尾）
            raise OwnedAskError("invalid", "问题超出长度限制，请精简后重试")
        try:
            snapshot = self.owned.get(token, review_id)
        except OwnedAskError:
            raise
        except (AuthenticationError, AuthorizationError) as exc:
            raise OwnedAskError("unauthorized", "会话已失效，请重新登录") from exc
        except Exception as exc:  # noqa: BLE001 — 坏 JSON/库错误统一映射，不泄漏敏感内容
            raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE) from exc
        if snapshot is None:
            raise OwnedAskError("not_found", "审查记录不存在或已过期")
        if not isinstance(snapshot, dict):
            # 合法 JSON 但非对象（如数组）：受控 unavailable，不当成可解析数据
            raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE)
        # 预检快照仅用于快速失败（UX）；T1 内基于最新数据全量重走资格
        try:
            self._resolve_item(snapshot, item_id, self._load_statuses(review_id))
        except OwnedAskError:
            raise
        except (AuthenticationError, AuthorizationError) as exc:
            raise OwnedAskError("unauthorized", "会话已失效，请重新登录") from exc
        except Exception as exc:  # noqa: BLE001 — 资格派生异常统一映射，不泄漏敏感内容
            raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE) from exc
        key = (review_id, rid_request)
        op = uuid.uuid4().hex
        with self._lock:
            if key in self._inflight:
                # 同实例同编号在途：诚实拒绝（不自动重试、不排队）
                raise OwnedAskError("conflict", "该请求编号正在处理中，请等待本轮完成")
            self._inflight[key] = {"op": op, "instance": self.instance_id,
                                   "claim_hash": ""}
        # 整个在途段（T1→responder→T2）共用一个 try/finally：任何出口
        # （含 BaseException/事务失败）都只释放本次 op 持有的登记
        try:
            outcome: dict[str, Any] = {}
            built: dict[str, Any] = {}

            def reserve(data: Any) -> None:
                # T1（同库事务）：结构守卫 + 状态门 + 最新数据/statuses 资格重走
                if not isinstance(data, dict):
                    # mutate 读出的合法 JSON 但非对象（如数组）：与读/T2 一致
                    raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE)
                if data.get("status") != "done":
                    raise OwnedAskError("conflict", "审查尚未完成，暂不能追问")
                fresh_statuses = self._load_statuses(review_id)
                item = self._resolve_item(data, item_id, fresh_statuses)
                item_id_eff = item.get("id") or item_id
                thread, turns = _thread_turns(data)
                self._sweep_turns(turns, review_id)
                existing = next((t for t in turns if isinstance(t, dict)
                                 and t.get("request_id") == rid_request), None)
                reviving = False
                revive_turn: dict[str, Any] | None = None
                if existing is not None:
                    if (existing.get("item_id") != item_id_eff
                            or existing.get("question") != q_norm):
                        raise OwnedAskError("conflict",
                                            "该请求编号已绑定其他提问，请修改问题后重新发送")
                    if existing.get("state") == "processing":
                        # 未完成且非本次在途（他实例/未知归属/旧 claim）：
                        # 结果未确定——诚实阻断（不自动重试、不重复外发）
                        raise OwnedAskError(
                            "conflict",
                            "上一次追问仍在处理或结果未确定（可能来自其他会话或进程），"
                            "请稍后查看对话记录；当前不能重复提交同一编号")
                    if existing.get("state") == "success" \
                            or existing.get("outcome") == "unconfirmed":
                        # 重放：无在途操作、无需建立 claim——T1 提交后直接
                        # 安全返回存档（不经过上下文/指纹构建分支）。
                        # 未确认结局同样只回放（codex 轮9：重复提交只回看
                        # 该次状态，不重发；确定失败才允许复活重试）
                        outcome.update(mode="replayed", turn=existing,
                                       item_id_eff=item_id_eff)
                        return
                    # 明确 failed（确定失败）的历史轮：用户主动重试 → 复活（不占新轮，
                    # 上限只约束新建）；与新建共同走下方的上下文/claim 重建
                    reviving = True
                    revive_turn = existing
                else:
                    if len(turns) >= MAX_TURNS:
                        raise OwnedAskError("cap",
                                            f"对话已达 {MAX_TURNS} 轮上限，本次审查的追问到此为止")
                # new/failed-retry 共同路径：在同一提交快照上重建最新受控
                # 上下文并计算指纹（正文/条目 note/草稿内容/立场/前情/
                # statuses 全部入指纹）——T2 按同一构造器重建比对
                context = self._build_context(data, item, q_norm, review_id,
                                              rid_request, fresh_statuses)
                claim_hash = self._context_fingerprint(context, fresh_statuses)
                if revive_turn is not None:
                    revive_turn.update(state="processing", created_at=time.time(),
                                       answer=None, raw_text=None, error=None,
                                       quote_verified=None, finished_at=None,
                                       claim_instance=self.instance_id,
                                       claim_op=op, claim_hash=claim_hash)
                    turn: dict[str, Any] = revive_turn
                else:
                    turn = {
                        "turn_no": (turns[-1].get("turn_no") or 0) + 1 if turns else 1,
                        "request_id": rid_request,
                        "item_id": item_id_eff,
                        "item_name": item.get("name") or "",
                        "state": "processing",
                        "question": q_norm,
                        "created_at": time.time(),
                        "answer": None, "raw_text": None, "error": None,
                        "quote_verified": None, "finished_at": None,
                        "claim_instance": self.instance_id,
                        "claim_op": op,
                        "claim_hash": claim_hash,
                    }
                    if item.get("status") == "未找到":
                        turn["source"] = "remediate"
                    if item.get("tag_source") == "ai_opinion":
                        turn["source"] = "opinion"
                    turns.append(turn)
                    thread["turns"] = turns
                    data["ask_thread"] = thread
                built["context"] = context
                built["claim_hash"] = claim_hash
                outcome.update(mode="retried" if reviving else "new", turn=turn,
                               item=item, item_id_eff=item_id_eff)

            try:
                data = self.owned.mutate(token, review_id, reserve)
            except OwnedAskError:
                raise
            except (AuthenticationError, AuthorizationError) as exc:
                raise OwnedAskError("unauthorized", "会话已失效，请重新登录") from exc
            except Exception as exc:  # noqa: BLE001 — T1 异常结构统一映射，不泄漏原数据
                raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE) from exc
            if data is None:
                raise OwnedAskError("not_found", "审查记录不存在或已过期")
            turn = outcome["turn"]
            if outcome["mode"] == "replayed":
                # 重放：无在途操作、无需 claim——先释放本次登记再安全返回
                # 存档（不经过上下文/指纹构建分支；否则同编号后续重放被永久拒）
                with self._lock:
                    self._inflight.pop(key, None)
                return {"status": "replayed", "deduped": True,
                        "turn_no": turn.get("turn_no"),
                        "item_id": outcome["item_id_eff"],
                        "item_name": turn.get("item_name") or "",
                        "answer": turn.get("answer"),
                        "raw_text": turn.get("raw_text"),
                        "error": turn.get("error"),
                        "quote_verified": turn.get("quote_verified"),
                        "unconfirmed": turn.get("outcome") == "unconfirmed",
                        "outcome": turn.get("outcome"),
                        "blocked_reason": turn.get("blocked_reason")}
            # T1 真实提交成功（new/retried 必有构建产物）：把本次 op 的登记
            # 条目安全绑定到真实指纹（op 比对守卫；条目只可能属于本次尝试）
            with self._lock:
                entry = self._inflight.get(key)
                if entry is not None and entry.get("op") == op:
                    entry["claim_hash"] = built["claim_hash"]

            # ---- responder 在事务外（不持锁）----
            # 上下文即 T1 同快照构建的对象；T2 按同一构造器重建并比对指纹
            context = built["context"]
            item = context.item
            item_id_eff = outcome["item_id_eff"]
            try:
                raw_result = responder(context)
            except Exception:
                # responder 自身异常兜底：外发闸的预留/收口在 responder 内部
                # 闭环，走到这里=预留前失败或收口后异常 → 按确定失败返回
                raw_result = {"ok": False}
            normalized = self._normalize_result(raw_result)
            written = self._finalize(token, review_id, rid_request,
                                     item_id_eff, op, q_norm, normalized)
            if written is not True:
                # 行删除/TTL 清理/上下文漂移/turn 消失/会话失效：不确定状态
                # ——如实 unresolved，绝不把旧答案提交为成功
                return {"status": "unresolved", "deduped": False,
                        "turn_no": turn.get("turn_no"),
                        "item_id": item_id_eff,
                        "item_name": item.get("name") or "",
                        "error": "追问结果未落档（会话失效或记录已变化），"
                                 "请稍后查看对话记录"}
            status = "completed" if normalized["state"] == "success" else "failed"
            # 结构化结局（仅未确认/未发送两类带；随轮次一起落档）
            flagged = {key: normalized[key] for key in ("outcome", "blocked_reason")
                       if key in normalized}
            return {"status": status, "deduped": False,
                    "turn_no": turn.get("turn_no"),
                    "item_id": item_id_eff,
                    "item_name": item.get("name") or "",
                    "answer": normalized.get("answer"),
                    "raw_text": normalized.get("raw_text"),
                    "error": normalized.get("error"),
                    "quote_verified": normalized.get("quote_verified"),
                    "unconfirmed": flagged.get("outcome") == "unconfirmed",
                    **flagged}
        finally:
            # 只释放本次 op 持有的登记（覆盖一切出口，含 BaseException）
            with self._lock:
                entry = self._inflight.get(key)
                if entry is not None and entry.get("op") == op:
                    self._inflight.pop(key, None)

    def get_conversation(self, token: str, review_id: str) -> list[dict]:
        """读取本人对话（同库事务：session/owner/TTL）+ 保守清扫。"""
        turns_out: list = []

        def read(data: Any) -> None:
            if not isinstance(data, dict):
                # 合法 JSON 但非对象：与 T1/T2 一致的受控 unavailable
                raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE)
            _, turns = _thread_turns(data)
            self._sweep_turns(turns, review_id)
            turns_out.extend(dict(t) for t in turns if isinstance(t, dict))

        try:
            data = self.owned.mutate(token, review_id, read)
        except OwnedAskError:
            raise  # 坏结构受控 unavailable（回滚、数据不变）原样上抛
        except (AuthenticationError, AuthorizationError) as exc:
            raise OwnedAskError("unauthorized", "会话已失效，请重新登录") from exc
        except Exception as exc:  # noqa: BLE001 — 读路径异常结构统一映射，不泄漏原数据
            raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE) from exc
        if data is None:
            raise OwnedAskError("not_found", "审查记录不存在或已过期")
        return turns_out

    # ---------- 内部 ----------

    def _build_context(self, data: dict[str, Any], item: dict[str, Any],
                       question: str, review_id: str, exclude_request: str,
                       statuses: dict[str, str]) -> AskRequestContext:
        """有界 responder 上下文构造器（T1 与 T2 共用同一实现）：T1 以
        提交快照构建并取指纹，T2 以最新数据重建并比对——任何入指纹字段
        的漂移（正文/条目 note/草稿内容/立场/前情/statuses）都会被判定。"""
        item_id_eff = item.get("id") or ""
        # _rem_entry 已显式收窄为 dict|None；`or {}` 保证后续 .get 永不踩
        # None（空 dict 为假值——`or` 换成等价空 dict，语义不变）
        rem_entry = self._rem_entry(data, item_id_eff) or {}
        remediated = (item.get("status") == "未找到"
                      and rem_entry.get("mode") == "draft")
        return AskRequestContext(
            review_id=review_id, question=question, item=dict(item),
            contract_text=data.get("text") or "",
            policies=list(data.get("policies") or []),
            clause_context=build_clause_context(
                data.get("text") or "", data.get("clause_index") or {},
                list(item.get("clause_ids") or []),
                primary_clause_id=item.get("primary_clause_id") or ""),
            category=data.get("category") or "procurement",
            stance=data.get("stance") or "neutral",
            history=self._history(data, exclude=exclude_request),
            skip_status_gate=remediated,
            remediation_draft=dict(rem_entry.get("draft") or {}) if remediated else {},
        )

    @staticmethod
    def _context_fingerprint(context: AskRequestContext,
                             statuses: dict[str, str]) -> str:
        """实际传入 responder 的有界上下文稳定指纹（含正文/条目 note/
        quote/条款上下文/草稿内容/立场/前情/statuses；sha256 截断）。"""
        payload = json.dumps({
            "question": context.question,
            "item": context.item,
            "contract_text": context.contract_text,
            "policies": context.policies,
            "clause_context": context.clause_context,
            "category": context.category,
            "stance": context.stance,
            "history": context.history,
            "skip_status_gate": context.skip_status_gate,
            "remediation_draft": context.remediation_draft,
            "statuses": sorted(statuses.items()),
        }, ensure_ascii=False, sort_keys=True, default=str)
        return "qh-" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _rem_entry(data: dict[str, Any], item_id: str) -> dict[str, Any] | None:
        raw_rems = data.get("remediations")
        rems: dict[str, Any] = raw_rems if isinstance(raw_rems, dict) else {}
        entry = rems.get(item_id) if item_id else None
        return entry if isinstance(entry, dict) else None

    def _sweep_turns(self, turns: list, review_id: str) -> None:
        """保守清扫（claim_op 精确比对，防「旧 claim 被新登记误判存活」）：
        - turn 的 ``claim_op`` 与注册表当前 op 一致且属本实例 → 在途，不触碰；
        - claim_instance 属本实例但 op 不一致/不在册 → 本实例已明确结束该
          操作未写回（撤权/写回失败/进程内中止）→ 如实置 failed；
        - 其他实例/未知归属 → **保留 processing/unknown 原样**（不跨进程
          推断；不自动置败、不自动重试、不自动外发）。"""
        now = time.time()
        for t in turns:
            if not isinstance(t, dict) or t.get("state") != "processing":
                continue
            entry = self._inflight.get((review_id, t.get("request_id") or ""))
            if (entry is not None and entry.get("op") == t.get("claim_op")
                    and t.get("claim_instance") == self.instance_id):
                continue  # 本实例在途：不触碰
            if t.get("claim_instance") != self.instance_id:
                continue  # 其他实例/未知归属：保守保留 processing/unknown
            t["state"] = "failed"
            t["error"] = "上次追问未完成，请重试"
            t["finished_at"] = now

    def _finalize(self, token: str, review_id: str, rid_request: str,
                  item_id: str, op: str, question: str,
                  normalized: dict[str, Any]) -> bool | None:
        """T2 写回：会话/owner/TTL 重验（owned.mutate）+ 所有权重验
        （claim_instance/claim_op == 本次 op）+ **资格与上下文指纹重验**
        （写事务内最新数据/statuses 重走资格门并按同一构造器重建上下文，
        claim_hash 与注册表/turn 三方一致）。返回 True = 实际写入并提交
        成功；False = 会话失效（turn 留待保守策略）；None = 行消失/turn
        消失/上下文漂移（不确定——绝不把旧答案提交为成功）。"""
        key = (review_id, rid_request)
        entry = self._inflight.get(key)
        if entry is None or entry.get("op") != op:
            return None

        def write(data: Any) -> None:
            if not isinstance(data, dict):
                # 合法 JSON 但非对象：与 T1/读路径一致的受控 unavailable
                raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE)
            if data.get("status") != "done":
                raise _ContextDrift()
            statuses = self._load_statuses(review_id)
            try:
                item = self._resolve_item(data, item_id, statuses)
            except OwnedAskError as exc:
                if exc.code in ("not_found", "conflict"):
                    raise _ContextDrift() from exc
                raise
            context = self._build_context(data, item, question, review_id,
                                          rid_request, statuses)
            fresh_hash = self._context_fingerprint(context, statuses)
            _, turns = _thread_turns(data)
            turn = next((t for t in turns if isinstance(t, dict)
                         and t.get("request_id") == rid_request), None)
            if turn is None or turn.get("state") != "processing":
                raise _TurnGone()
            if (turn.get("claim_instance") != self.instance_id
                    or turn.get("claim_op") != op):
                raise _TurnGone()  # 所有权不符：不得覆盖
            if (turn.get("claim_hash") != fresh_hash
                    or entry.get("claim_hash") != fresh_hash):
                raise _ContextDrift()  # 正文/note/草稿/statuses 等漂移
            turn.update(normalized)
            # 结局标记随新结局整体覆盖：此前被拦截留下的 not_sent/blocked_reason
            # 在这次真正成功后必须清除，否则历史仍显示「没有发送」（codex
            # 复核 ca7a49f）
            for flag in ("outcome", "blocked_reason"):
                if flag in normalized:
                    turn[flag] = normalized[flag]
                else:
                    turn.pop(flag, None)

        try:
            data = self.owned.mutate(token, review_id, write)
        except _ContextDrift:
            return None
        except _TurnGone:
            return None
        except OwnedAskError:
            raise  # 坏结构受控 unavailable：回滚、数据不变、不伪造成其他结局
        except (AuthenticationError, AuthorizationError):
            return False
        except Exception as exc:  # noqa: BLE001 — T2 异常结构统一映射，不泄漏原数据
            raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE) from exc
        if data is None:
            return None  # 行已被删除/TTL 清理：绝不谎报成功
        return True

    @staticmethod
    def _normalize_result(result: Any) -> dict[str, Any]:
        """responder 结果按 ``llm_ask.OUTPUT_FIELDS`` **真实契约**收窄 +
        统一安全文案：answer 键必须全属七个契约字段——**契约外字段整体
        拒绝**（不做静默投影/丢弃）；值必须为字符串（不静默 str 化法律
        内容）；**超限拒绝不截断**（单值 >_ANSWER_VALUE_LIMIT 或总长
        >_ANSWER_LIMIT——截断/丢键=静默篡改法律建议）；**全空拒绝、任一
        契约字段非空即接受**（延续共享 ``_parse_structured`` 语义——原
        产品允许「问题是啥」为空而其他字段有内容，不擅自更严）；失败
        一律「处理失败，请重试」
        （responder 提供的 error/raw_text 原文一律不落档——原文可能含
        密钥/内部堆栈）；成功 error 为空。"""
        if not isinstance(result, dict):
            result = {}
        ok = result.get("ok") is True
        raw_answer = result.get("answer")
        answer: dict[str, str] | None = None
        if ok:
            if not isinstance(raw_answer, dict) or not raw_answer:
                ok = False
            elif any(key not in _OUTPUT_FIELD_SET for key in raw_answer):
                ok = False  # 契约外字段：整体拒绝（不静默投影）
            else:
                cleaned: dict[str, str] = {}
                for field in llm_ask.OUTPUT_FIELDS:
                    value = raw_answer.get(field)
                    if value is None:
                        continue  # 缺省字段视同留空
                    if not isinstance(value, str):
                        ok = False  # 非字符串值：拒绝
                        break
                    if len(value) > _ANSWER_VALUE_LIMIT:
                        ok = False  # 单值超限：拒绝（不截断）
                        break
                    cleaned[field] = value
                if ok and not any(value.strip() for value in cleaned.values()):
                    ok = False  # 全空拒绝；任一契约字段非空即兼容共享语义
                if (ok and len(json.dumps(cleaned, ensure_ascii=False))
                        > _ANSWER_LIMIT):
                    ok = False  # 总长超限：拒绝
            if ok:
                answer = cleaned
        raw = result.get("raw_text")
        raw = raw[:_RAW_LIMIT] if isinstance(raw, str) else None
        if not ok and result.get("unconfirmed") is True:
            # 外发结果无法确认（超时/发送是否发生不明）：如实「未确认」受控文案，
            # 不用「处理失败，请重试」诱导重发（unknown 编号禁止重复外发）。
            # outcome 结构化落档：回看/前端据此识别，不必匹配文案
            return {"state": "failed", "answer": None, "raw_text": None,
                    "error": _UNCONFIRMED_MESSAGE, "quote_verified": None,
                    "finished_at": time.time(), "outcome": "unconfirmed"}
        blocked = result.get("blocked")
        if not ok and blocked in _BLOCKED_MESSAGES:
            # 发送前被拦截（额度未开启/已用尽）：请求没有发出，如实说明并
            # 同样不诱导重试；轮次仍落档（问题留在对话记录里，可换新编号再试）
            return {"state": "failed", "answer": None, "raw_text": None,
                    "error": _BLOCKED_MESSAGES[blocked], "quote_verified": None,
                    "finished_at": time.time(), "outcome": "not_sent",
                    "blocked_reason": blocked}
        if not ok and result.get("unusable") is True:
            # 模型没有按约定 JSON 结构回答（非 JSON 文本被兜底包装成回答，
            # codex 复核 ca7a49f 裁决：按结构校验失败处理）——如实「未获得
            # 有效回答」；调用已发生照常计额（settle 由 responder 按 ok=False 收口）
            return {"state": "failed", "answer": None, "raw_text": None,
                    "error": "未获得有效回答（模型没有按约定格式回答），请更换问法再试",
                    "quote_verified": None, "finished_at": time.time(),
                    "outcome": "unusable"}
        if not ok:
            # 失败统一安全文案：responder 的 error/raw_text 原文不落档
            return {"state": "failed", "answer": None, "raw_text": None,
                    "error": _FAILED_MESSAGE, "quote_verified": None,
                    "finished_at": time.time()}
        verified = result.get("quote_verified")
        verified = verified if type(verified) is bool else None
        return {"state": "success", "answer": answer, "raw_text": raw,
                "error": None, "quote_verified": verified,
                "finished_at": time.time()}

    @staticmethod
    def _history(data: dict[str, Any], *, exclude: str) -> list[dict[str, Any]]:
        _, turns = _thread_turns(data)
        history: list[dict[str, Any]] = []
        for t in turns:
            if (isinstance(t, dict) and t.get("state") == "success"
                    and t.get("request_id") != exclude
                    and isinstance(t.get("answer"), dict)):
                history.append({"item_name": t.get("item_name") or "",
                                "question": t.get("question") or "",
                                "answer": t["answer"]})
        return history[-10:]

    def _load_statuses(self, review_id: str) -> dict[str, str]:
        """资格辅助数据（ai_finding_status）：同账户库**只读已提交快照**
        （独立连接；主事务 BEGIN IMMEDIATE=RESERVED 不阻塞读者）；表缺失
        = 空（不触 STORE_DB_PATH 旧共享库）；库错误 fail-closed。"""
        try:
            with closing(self.owned.accounts._connect()) as conn:
                has = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' "
                    "AND name='ai_finding_status'").fetchone()
                if has is None:
                    return {}
                rows = conn.execute(
                    "SELECT finding_key, status FROM ai_finding_status "
                    "WHERE review_id=?", (review_id,)).fetchall()
                return {r[0]: r[1] for r in rows
                        if isinstance(r[0], str) and isinstance(r[1], str)}
        except sqlite3.Error as exc:
            raise OwnedAskError("unavailable", _UNAVAILABLE_MESSAGE) from exc

    @staticmethod
    def _resolve_item(snapshot: dict[str, Any], item_id: str,
                      statuses: dict[str, str]) -> dict[str, Any]:
        """item 资格门（与共享 /ask 同口径）。T1/T2 均基于**当刻最新数据
        与 statuses** 调用：未知条目/AI 发现撤回/**普通通过或本类不适用
        条目（仅 需关注 可问）**/未找到需先补写（负类目与专家类目拦截）/
        观点 disputed 一律受控拒绝。"""
        if not isinstance(item_id, str) or not item_id:
            raise OwnedAskError("not_found", "清单项不存在")
        items = [i for i in (snapshot.get("items") or []) if isinstance(i, dict)]
        item = next((i for i in items if i.get("id") == item_id), None)
        if item is None and item_id.startswith("opinion:"):
            view, _, _ = derive_claims_view(snapshot)
            key = item_id[len("opinion:"):]
            finding = next((f for f in (review_findings(view, statuses=statuses)
                                        .get("findings") or [])
                            if f.get("finding_key") == key and not f.get("fact_type")),
                           None)
            if finding and finding.get("status") != "disputed":
                item = {"id": item_id, "name": finding.get("title") or "AI 观点",
                        "status": "AI 观点", "tag_source": "ai_opinion",
                        "note": finding.get("comment") or "",
                        "quote": finding.get("quote") or "",
                        "clause_ids": [finding["clause_id"]] if finding.get("clause_id") else []}
        if item is None:
            raise OwnedAskError("not_found", "清单项不存在")
        if item.get("tag_source") == "ai_finding" and item.get("status") != "需关注":
            raise OwnedAskError("conflict", "该 AI 发现已争议撤回，暂不能追问（可恢复确认后再操作）")
        if (item.get("status") not in ("需关注", "未找到")
                and item.get("tag_source") != "ai_opinion"):
            # 与共享 llm_ask.ask_about_item 资格门一致：普通「通过/本类
            # 不适用」条目不进模型（T1/T2 同门 fail closed）
            raise OwnedAskError("conflict", "仅支持对「需关注」条目追问")
        if item.get("status") == "未找到":
            if (llm_remediate.is_negative_item(item)
                    or llm_remediate.needs_specialist(item, snapshot.get("text") or "")):
                raise OwnedAskError("conflict", "该条目需由专业人士核对，不能通过补写草稿追问")
            rems = snapshot.get("remediations") or {}
            rem = rems.get(item_id) if isinstance(rems, dict) else None
            if not (isinstance(rem, dict) and rem.get("mode") == "draft"):
                raise OwnedAskError("conflict", "「未找到」条目请先点「看看怎么补」生成补充参考，再继续讨论")
        return item

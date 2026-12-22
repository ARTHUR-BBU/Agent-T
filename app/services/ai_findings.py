# -*- coding: utf-8 -*-
"""B7-5a「AI 发现」流水线合并服务（spec-b75a-ai-findings.md）。

合并「AI 观察」（quality）与「需你确认」（verify 疑点）为统一发现清单：
- finding_key 结构化防撞号（codex #173 二轮：同标题「待核实」+空引句
  两条不同问题必须不同号——键纳入 source+问题正文+证据身份）
- 观察↔其派生问题合并为一条发现（共用核对证据/确认状态/物化检查项）
- 跨源标注：与规则需关注条目同主题默认标「关联规则：{条目名}」
  （同主题≠结论一致，不自动标「互相印证」）
- 确认（事实类）→ 物化为 AI 发现检查项（tag_source="ai_finding"），
  复用三卡/追问/报告明细全部既有机制；争议（反悔）→ 检查项停用
  （状态改「已争议撤回」，生成/追问/牵连入口资格自然失效）；再确认
  → 复活（状态机闭环）

纯读/纯状态表操作，零 LLM 调用。
"""
from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import tempfile
import time
from typing import Any, Optional

from app.services.verify import lock_for

_STATUS_DDL = (
    "CREATE TABLE IF NOT EXISTS ai_finding_status ("
    "review_id TEXT NOT NULL, finding_key TEXT NOT NULL,"
    "status TEXT NOT NULL, updated_at REAL NOT NULL,"
    "PRIMARY KEY (review_id, finding_key))"
)

_VALID_STATUS = ("viewed", "confirmed", "disputed")

_SEP = "\x1f"  # 键内分隔符：防字段拼接歧义（codex #173 二轮）


def _sha(s: str) -> str:
    return hashlib.sha1(s.encode("utf-8")).hexdigest()[:16]


def has_verified_quote(finding: dict[str, Any], row: dict[str, Any]) -> bool:
    text = str(row.get("text") or "")
    quote = re.sub(r"\s+", "", str(finding.get("quote") or ""))
    return bool(quote and quote in re.sub(r"\s+", "", text))


def has_verified_anchor(finding: dict[str, Any], row: dict[str, Any]) -> bool:
    """观点锚点须能在本合同中核对，不能仅凭模型给出的非空字符串。"""
    text = str(row.get("text") or "")
    if has_verified_quote(finding, row):
        return True
    cid = finding.get("clause_id")
    index = row.get("clause_index") or {}
    clauses = index.get("clauses") if isinstance(index, dict) else []
    for clause in clauses or []:
        if not isinstance(clause, dict) or clause.get("id") != cid or not cid:
            continue
        start, end = clause.get("start"), clause.get("end")
        if isinstance(start, int) and isinstance(end, int) and 0 <= start < end <= len(text):
            return True
    return False


def _obs_key(dim: str, title: str, clause_id: str, quote: str) -> str:
    """观察键：维度+标题+条款+引句 全部纳入（同标题不同条款=不同号）。"""
    return f"obs:{dim}:{_sha(_SEP.join((dim, title, clause_id or '', quote or '')))[:16]}"


def _ver_key(q: dict[str, Any]) -> str:
    """疑点键：有 claim_id 用之；无则 来源+完整问题正文+证据身份。
    现状代码会把多个不同问题统一命名「待核实」且引句为空——仅
    title+quote 必撞号（codex 二轮实锤），故纳入更多字段。"""
    claim = str(q.get("claim_id") or "")
    if claim:
        return f"ver:{claim}"
    src = str(q.get("source") or "")
    qtext = str(q.get("question") or "")
    clause_id = str(q.get("clause_id") or "")
    quote = str(q.get("quote") or "")
    return f"ver:{_sha(_SEP.join((src, qtext, clause_id, quote)))[:16]}"


def _db_path() -> str:
    """与审查单库同文件（impact.py/revision.py 同款 env 约定）。"""
    env = (os.getenv("STORE_DB_PATH") or "").strip()
    if env:
        return env
    return os.path.join(tempfile.gettempdir(), "agent-t-reviews.db")


def _q_db() -> sqlite3.Connection:
    """打开状态表连接（懒建表，随库走）。"""
    conn = sqlite3.connect(_db_path())
    conn.execute(_STATUS_DDL)
    return conn


def _statuses(review_id: str) -> dict[str, str]:
    conn = _q_db()
    try:
        rows = conn.execute(
            "SELECT finding_key, status FROM ai_finding_status"
            " WHERE review_id=?", (review_id,)).fetchall()
        return {r[0]: r[1] for r in rows}
    finally:
        conn.close()


def _save_status(review_id: str, key: str, status: str) -> None:
    conn = _q_db()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO ai_finding_status"
            " (review_id, finding_key, status, updated_at) VALUES (?,?,?,?)",
            (review_id, key, status, time.time()))
        conn.commit()
    finally:
        conn.close()


def _rule_labels(row: dict[str, Any]) -> list[tuple[str, str]]:
    """需关注或未找到的规则条目，供同主题提示与双向跳转。"""
    return [(str(i.get("name") or ""), str(i.get("id") or ""))
            for i in (row.get("items") or [])
            if isinstance(i, dict) and i.get("status") in ("需关注", "未找到") and i.get("name")]


def _rule_link(title: str, comment: str,
               rule_items: list[tuple[str, str]]) -> tuple[str, Optional[str]]:
    """同主题检测（简单包含口径）：规则名出现在发现标题/说明中 →
    「关联规则：{名}」+ 规则条目 id（前端可点跳转）；未命中不标注
    （同主题≠结论一致，不自动升级「互相印证」——codex 二轮）。"""
    text = title + _SEP + comment
    for name, iid in rule_items:
        if name and name in text:
            return f"关联规则：{name}", (iid or None)
    return "", None


def _human_state(
    q: Optional[dict[str, Any]], key: str,
    statuses: dict[str, str], default_state: str,
    fact_type: bool = True,
) -> tuple[str, Optional[str]]:
    """人的确认决定 与 核对进度 分离（codex 四轮 P1-1）。

    rechecked 只是核对进度（再核完成），不是人的新决定——决定优先级：
    ① question.decision.choice（决定记录权威）② question.status 直陈
    ③ rechecked → 状态表（统一入口每次拍板都落表）④ 默认态。

    观点类（fact_type=False）权威=状态表（codex 五轮 P2）：观点争议只是
    反馈、不产生 claim 决定记录，恢复已阅必须能盖过问题行旧态——否则
    「恢复已阅」落了表却被旧决定记录顶回去。"""
    if not isinstance(q, dict):
        return statuses.get(key) or default_state, None
    check = str(q.get("status") or "")
    if not fact_type:
        st = statuses.get(key)
        if st:
            return st, check or None
    d = q.get("decision")
    choice = str(d.get("choice") or "") if isinstance(d, dict) else ""
    if choice == "confirm":
        return "confirmed", check
    if choice == "dispute":
        return "disputed", check
    if check in ("confirmed", "disputed"):
        return check, check
    if check == "rechecked":
        return statuses.get(key) or "confirmed", check
    return statuses.get(key) or default_state, check


def review_findings(row: dict[str, Any], *,
                    statuses: Optional[dict[str, str]] = None) -> dict[str, Any]:
    """聚合统一发现清单（纯读）。row=审查单原始数据（含 quality/verify）。

    statuses（M2 账户模式导出口径）：调用方显式传入时**不触共享状态
    库**（``_statuses``/``_q_db`` 会打开并建表 ``STORE_DB_PATH`` 旧共享
    库——账户模式红线）；账户模式导出传入的是**已授权 owner 账户库内
    同一只读事务快照**的状态表（阶段 A 读得，见
    routes_local_owned_reviews._load_owned_finding_statuses），表不存在
    = 空表，如实口径而非降级。不传（默认 None）保持共享模式原行为
    （查状态库），既有调用零变化。

    返回 {"available", "findings": [{finding_key, source_type(observ|
    question|standalone), fact_type, dimension, title, comment, quote,
    clause_id, evidence, status, rule_link, materialized, item_id}]}"""
    review_id = str(row.get("id") or "")
    if statuses is None:
        statuses = _statuses(review_id)
    else:
        statuses = dict(statuses)
    rule_names = _rule_labels(row)
    observations = [(row.get("quality") or {}).get("observations") or []]
    obs_list = observations[0]
    questions = (row.get("verify") or {}).get("questions") or []

    items = row.get("items") or []
    item_by_finding: dict[str, dict[str, Any]] = {}
    for it in items:
        if isinstance(it, dict) and it.get("tag_source") == "ai_finding" \
                and it.get("finding_key"):
            item_by_finding[it["finding_key"]] = it

    findings: list[dict[str, Any]] = []
    used_question_ids: set[str] = set()

    def _qid(q: dict[str, Any]) -> str:
        return str(q.get("id") or "")

    # 派生配对用稳定身份（codex 三轮 P1-3）：核验问题从观察派生时固定带
    # source="quality_obs" + source_ref="obs:{下标}"（verify.py _add）——
    # 按下标配对，绝不按 title 配（同标题不同条款会配错对、串确认状态）
    def _obs_idx(q: dict[str, Any]) -> Optional[int]:
        if str(q.get("source") or "") != "quality_obs":
            return None
        ref = str(q.get("source_ref") or "")
        tail = ref[4:] if ref.startswith("obs:") else ""
        return int(tail) if tail.isdigit() else None

    derived_by_obs: dict[int, dict[str, Any]] = {}
    for q in questions:
        if isinstance(q, dict):
            idx = _obs_idx(q)
            if idx is not None:
                derived_by_obs[idx] = q

    # 观察类发现（与其派生问题按下标配对合并——codex 三轮 P1-3）
    for obs_i, obs in enumerate(obs_list):
        if not isinstance(obs, dict):
            continue
        dim = str(obs.get("dimension") or "")
        title = str(obs.get("title") or "").strip()
        comment = str(obs.get("comment") or "").strip()
        quote = str(obs.get("quote") or "").strip()
        clause_id = str(obs.get("clause_id") or "")
        key = _obs_key(dim, title, clause_id, quote)
        derived = derived_by_obs.get(obs_i)
        fact_type = dim != "impact"
        default_state = "pending" if fact_type else "viewed"
        obs_ev = obs.get("evidence")
        ev_obj = obs_ev if isinstance(obs_ev, dict) else None
        rule_label, rule_item_id = _rule_link(title, comment, rule_names)
        human, check = _human_state(derived, key, statuses, default_state,
                                    fact_type)
        entry: dict[str, Any] = {
            "finding_key": key,
            "source_type": "observ",
            "fact_type": fact_type,
            "dimension": dim,
            "title": title,
            "comment": comment,
            "quote": quote,
            "clause_id": clause_id,
            # 证据对象（随行物化，codex 四轮 P2-2）与核对状态串分开：
            # verification=核对结论字符串；evidence=EvidenceRef 对象
            "verification": None,
            "evidence": ev_obj,
            "status": human,
            "check_state": check,
            "question_id": None,
            "rule_link": rule_label,
            "rule_item_id": rule_item_id,
            "materialized": key in item_by_finding,
            "item_id": (item_by_finding.get(key) or {}).get("id"),
            "item_status": (item_by_finding.get(key) or {}).get("status"),
        }
        if derived is not None and isinstance(derived, dict):
            used_question_ids.add(_qid(derived))
            entry["source_type"] = "observ+question"
            entry["question_id"] = derived.get("id")
            entry["verification"] = str(derived.get("verification") or "") or None
            if ev_obj is None and isinstance(derived.get("evidence"), dict):
                entry["evidence"] = derived.get("evidence")
        if not fact_type:
            entry["anchor_verified"] = has_verified_anchor(entry, row)
        findings.append(entry)

    # 独立疑点（pack_verify 源，非观察派生）
    for q in questions:
        if not isinstance(q, dict) or _qid(q) in used_question_ids:
            continue
        key = _ver_key(q)
        q_ev = q.get("evidence")
        rule_label, rule_item_id = _rule_link(
            str(q.get("title") or ""), str(q.get("question") or ""), rule_names)
        human, check = _human_state(q, key, statuses, "pending")
        findings.append({
            "finding_key": key,
            "source_type": "standalone",
            "fact_type": True,  # 「请确认是否属实」= 事实类
            "dimension": "",
            "title": str(q.get("title") or "").strip(),
            "comment": str(q.get("question") or "").strip(),
            "quote": str(q.get("quote") or "").strip(),
            "clause_id": str(q.get("clause_id") or ""),
            "verification": str(q.get("verification") or "") or None,
            "evidence": q_ev if isinstance(q_ev, dict) else None,
            "status": human,
            "check_state": check,
            "question_id": q.get("id"),
            "rule_link": rule_label,
            "rule_item_id": rule_item_id,
            "materialized": key in item_by_finding,
            "item_id": (item_by_finding.get(key) or {}).get("id"),
            "item_status": (item_by_finding.get(key) or {}).get("status"),
        })

    # —— P0-2b 改档建议（盲测整改，老钱签认 2026-12-21）——
    # 受理异议的反证 present 时，向用户提交「升档建议」：模型提议、用户裁决、
    # 永不自动改档（异议层宪法同构）。四约束逐条落资格闸：
    # ①条目不设白名单（闸门在反证质量）；②方向单向=只受理 omission 升档，
    # false_positive（建议降档）连提都不许提；③反证与原摘句非同一处（条款
    # 归属判定——摘句真实指向错位是五批最高频病灶，字符串匹配挡不住）；
    # ④观察层降级即禁言（accepted 异议只可能产自异议层成功轮，失败轮整单
    # unavailable，结构上天然满足）+ 拒绝记忆（disputed 落状态表即不再弹出）。
    ce_gate_ledger: list[dict[str, str]] = []
    findings.extend(_ce_suggest_findings(row, statuses, item_by_finding,
                                         gate_ledger=ce_gate_ledger))

    # —— P1-1 补盲候选升格桥（盲测整改 PRD）——
    # 补盲候选（引句已过原文核验+证据票据在册）从只读卡升级为可确认发现：
    # 候选→用户确认→物化为【AI 发现】补充检查项（原条目档位不变，加法原则）。
    # 评分卡点名候选（named_by_scorecard）排前=高置信置顶提示。
    findings.extend(_blind_suggest_findings(row, statuses, item_by_finding))

    return {"available": True, "findings": findings,
            "ce_gate_ledger": ce_gate_ledger}


def _blind_suggest_findings(
    row: dict[str, Any],
    statuses: dict[str, str],
    item_by_finding: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """补盲候选 → 可确认发现（P1-1 升格桥）。候选在 blind_spot 生成侧已过
    两道闸（引句原文核验+禁语清洗），此处不再重复校验；disputed=不采纳
    落状态表（拒绝记忆同 P0-2b 口径）。"""
    out: list[dict[str, Any]] = []
    # codex P2 去重：候选已派生核验问题（questions source="blind" 且
    # source_ref=候选 id）时，该风险已由核验问题发现承载（含完整确认机制），
    # 不再重复产出第二张可操作卡——与观察↔派生问题按下标配对合并同哲学。
    blind_question_refs: set[str] = set()
    for q in (row.get("verify") or {}).get("questions") or []:
        if isinstance(q, dict) and str(q.get("source") or "") == "blind":
            blind_question_refs.add(str(q.get("source_ref") or ""))
    candidates = [c for c in (row.get("blind_candidates") or []) if isinstance(c, dict)]
    # 高置信（评分卡点名）置顶：PRD「默认置顶提示」
    candidates.sort(key=lambda c: (not bool(c.get("named_by_scorecard"))), )
    for cand in candidates:
        cid = str(cand.get("id") or "")
        quote = str(cand.get("quote") or "").strip()
        if not cid or not quote:
            continue
        if cid in blind_question_refs:
            continue  # 已派生核验问题的候选：由核验问题发现承载，不重复出卡
        key = f"bl:{_sha(_SEP.join((cid, quote, str((cand.get('evidence') or {}).get('evidence_id') or ''))))[:16]}"
        if statuses.get(key) == "disputed":
            continue  # 不采纳过的不再弹出（状态表留存审计）
        name = str(cand.get("name") or cid)
        named = bool(cand.get("named_by_scorecard"))
        note = str(cand.get("note") or "")
        out.append({
            "finding_key": key,
            "source_type": "blind_candidate",
            "fact_type": True,
            "dimension": "",
            "title": (f"{'【评分卡点名】' if named else ''}补盲候选：{name}"),
            "comment": (
                (f"{note} " if note else "")
                + "这是规则清单之外的模型候选发现：采纳后作为补充检查项列入清单；"
                  "原条目档位不变，是否采纳由您裁决。"),
            "quote": quote,
            "clause_id": str(cand.get("primary_clause_id") or ""),
            "verification": None,
            "evidence": cand.get("evidence") if isinstance(cand.get("evidence"), dict) else None,
            "status": statuses.get(key, "pending"),
            "check_state": None,
            "question_id": None,
            "rule_link": f"关联规则：{name}",
            "rule_item_id": cid or None,
            "materialized": key in item_by_finding,
            "item_id": (item_by_finding.get(key) or {}).get("id"),
            "item_status": (item_by_finding.get(key) or {}).get("status"),
        })
    return out


def _clauses_for_span(clause_index: Any, start: int, end: int) -> set[str]:
    """span 覆盖的条款 id 集合（坐标→条款归属，clause_index 结构唯一权威）。"""
    out: set[str] = set()
    clauses = (clause_index or {}).get("clauses") if isinstance(clause_index, dict) else None
    for c in clauses or []:
        if isinstance(c, dict) and isinstance(c.get("start"), int) and isinstance(c.get("end"), int):
            if c["start"] < end and start < c["end"]:  # 区间相交即归属
                out.add(str(c.get("id")))
    return out


def _ce_suggest_findings(
    row: dict[str, Any],
    statuses: dict[str, str],
    item_by_finding: dict[str, dict[str, Any]],
    gate_ledger: Optional[list[dict[str, str]]] = None,
) -> list[dict[str, Any]]:
    """受理异议反证 → 升档建议发现。资格闸见 review_findings 内注释；
    disputed（用户已驳回）落状态表即「拒绝记忆」，不再重复弹出。
    gate_ledger（P0-2b 复盘账）：每道资格闸拒收候选时落一条
    {item_id, gate, reason}——闸门留痕，复判时不再靠猜死因。"""
    text = str(row.get("text") or "")
    clause_index = row.get("clause_index") if isinstance(row.get("clause_index"), dict) else None

    def _drop(item_id: str, gate: str, reason: str) -> None:
        if gate_ledger is not None:
            gate_ledger.append({"item_id": item_id, "gate": gate, "reason": reason})

    # 约束④观察层降级即禁言（codex P2 实锤补闸）：质量层跑了但失败
    # （llm_error/parse_failed/error/budget_exceeded/incomplete_model_output）
    # → 禁止产出任何改档建议——异议腿成功不代表观察层健康，两腿独立降级。
    # quality 未跑（disabled/not_attempted/no key）不算降级：异议腿自跑自证。
    quality = row.get("quality")
    if isinstance(quality, dict) and quality.get("available") is False and \
            str(quality.get("reason") or "") in {
                "llm_error", "parse_failed", "error", "budget_exceeded",
                "incomplete_model_output"}:
        _drop("*", "quality_degraded", f"观察层降级禁言（{quality.get('reason')}）")
        return []
    item_quote_clause: dict[str, set[str]] = {}
    if clause_index and text:
        from app.services.clause_index import locate_quote_clauses
        for it in row.get("items") or []:
            if isinstance(it, dict) and it.get("id") and it.get("quote"):
                item_quote_clause[str(it["id"])] = set(
                    locate_quote_clauses(text, str(it["quote"]), clause_index))
    out: list[dict[str, Any]] = []
    for obj in (row.get("objections") or {}).get("objections") or []:
        if not isinstance(obj, dict):
            continue
        item_id = str(obj.get("item_id") or "")
        direction = str(obj.get("direction") or "")
        if obj.get("accepted") is not True or direction != "omission":
            continue  # 约束②：降档方向（false_positive）禁止产出建议
        if str(obj.get("counter_evidence_status") or "") != "present":
            continue  # 约束③闸门：反证未定位/声明无 → 不够格
        ref = obj.get("counter_evidence_ref")
        if not isinstance(ref, dict) or not str(ref.get("evidence_id") or ""):
            _drop(item_id, "ref_missing", "反证票据缺失（counter_evidence_ref 无 evidence_id）")
            continue  # 反证票据缺失 → 不够格
        start, end = ref.get("start"), ref.get("end")
        if not (type(start) is int and type(end) is int and 0 <= start < end <= len(text)):
            _drop(item_id, "coords_invalid", f"反证坐标无效 start={start!r} end={end!r} text_len={len(text)}")
            continue
        counter_clauses = _clauses_for_span(clause_index, start, end) if clause_index else set()
        original_clauses = item_quote_clause.get(item_id) or set()
        if clause_index and not original_clauses:
            # codex P2 补口：未找到条目的规则摘句为空 → 以异议自带 quote 的
            # 定位为「原结论位置」；两者都定位不到 = 无法验证非同一处 →
            # fail-closed 拒收（宁缺毋滥）
            obj_quote = str(obj.get("quote") or "").strip()
            if obj_quote:
                from app.services.clause_index import locate_quote_clauses
                original_clauses = set(locate_quote_clauses(text, obj_quote, clause_index))
        if clause_index and counter_clauses and original_clauses and \
                counter_clauses <= original_clauses:
            _drop(item_id, "same_clause",
                  f"反证与原摘句同条款（counter={sorted(counter_clauses)} original={sorted(original_clauses)}）")
            continue  # 约束③非同一处：反证与原摘句同条款 = 摘句指向错位嫌疑
        if clause_index and not (counter_clauses - original_clauses) and original_clauses:
            _drop(item_id, "no_independent_position",
                  f"反证无独立新位置（counter={sorted(counter_clauses)} original={sorted(original_clauses)}）")
            continue  # 反证全部落在原摘句条款内（无独立新位置）→ 同上拒收
        item = next((it for it in row.get("items") or []
                     if isinstance(it, dict) and str(it.get("id")) == item_id), {}) or {}
        item_name = str(item.get("name") or item_id)
        key = f"ce:{_sha(_SEP.join((item_id, direction, str(ref.get('evidence_id')))))[:16]}"
        if statuses.get(key) == "disputed":
            _drop(item_id, "disputed_remembered", "用户曾驳回（拒绝记忆，不再弹出）")
            continue  # 拒绝记忆：驳回过的不再弹出（审计留存状态表）
        located = sorted(counter_clauses)
        out.append({
            "finding_key": key,
            "source_type": "ce_suggest",
            "fact_type": True,
            "dimension": "",
            "title": f"改档建议：{item_name}（未找到 → 需关注）",
            "comment": (
                f"模型反证该事项已作约定：{(obj.get('counter_evidence') or '')[:120]}"
                f"（理由：{(obj.get('legal_reasoning') or '')[:160]}）。"
                "采纳后作为补充检查项列入清单；原条目档位不变，是否成立由您裁决。"),
            "quote": str(ref.get("quote") or obj.get("counter_evidence") or "").strip(),
            "clause_id": located[0] if len(located) == 1 else "",
            "verification": None,
            "evidence": {
                "evidence_id": str(ref.get("evidence_id")),
                "document_version": str(ref.get("document_version") or row.get("document_version") or ""),
                "quote": str(ref.get("quote") or ""),
                "start": start, "end": end,
                "verification": "verified", "parse_source": "objection",
            },
            "status": statuses.get(key, "pending"),
            "check_state": None,
            "question_id": None,
            "rule_link": f"关联规则：{item_name}",
            "rule_item_id": item_id or None,
            "materialized": key in item_by_finding,
            "item_id": (item_by_finding.get(key) or {}).get("id"),
            "item_status": (item_by_finding.get(key) or {}).get("status"),
        })
    return out


def materialize(
    *, finding_key: str, quote: str, clause_id: str,
    note: str, title: str, evidence: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """构造 AI 发现检查项（不落库，调用方经 store.update 追加）。

    evidence（codex 四轮 P2-2）：原发现的有效证据对象随行入项——读路径
    的主张标注/证据链按 item.evidence 派生，不随行则报告「无证据票据」、
    主张编号为空。"""
    item_id = "ai_" + _sha(finding_key)[:12]
    return {
        "id": item_id,
        "name": f"【AI 发现】{title}",
        "status": "需关注",
        "note": note,
        "quote": quote,
        "hits": [],
        "evidence": evidence if isinstance(evidence, dict) else None,
        "evidence_start": None,
        "evidence_end": None,
        "primary_clause_id": clause_id or None,
        "clause_ids": [clause_id] if clause_id else [],
        "tag_source": "ai_finding",
        "finding_key": finding_key,
    }


def set_status(store: Any, review_id: str, *, finding_key: str,
               status: str) -> dict[str, Any]:
    """状态入口（物化/停用/复活/留痕）。

    注意：带 question_id 的派生发现，其确认走 confirm 路由链
    （compose_decision 决定记录+Design B 校验，本函数不碰 verify），
    本函数只负责状态表与检查项物化——调用方先走确认链再调本函数。

    并发纪律（codex 五轮 P1）：与 confirm/recheck 同一把 review 锁——
    「读旧清单→改→整份写回」全程持锁，两条发现并发确认不再互相覆盖
    （后写覆盖先写会丢检查项）。"""
    if status not in _VALID_STATUS:
        return {"status": "error", "error": f"非法状态 {status!r}"}
    with lock_for(review_id):
        return set_status_locked(store, review_id, finding_key=finding_key,
                                 status=status)


def set_status_locked(store: Any, review_id: str, *, finding_key: str,
                      status: str) -> dict[str, Any]:
    """状态入口实作——调用方必须已持有该 review 的锁。

    B7-5a（codex 六轮 P1）：ai-finding 状态路由把「确认决定+状态保存+
    检查项更新」合成**一次**持锁时段时调用本函数——确认与争议两条请求
    交错时整体串行，不再出现「决定已争议、检查项仍有效」的中间态。"""
    row = store.get(review_id)
    if row is None:
        return {"status": "error", "error": "review_not_found"}
    # finding_key 口径与页面同源：统一在 derive_claims_view 归一化视图上
    # 解析（claim_id 是读路径派生属性——原行没有、归一后有；不归一则 GET
    # 下发的 ver:{claim_id} 键在这里会解析不到，codex 复批预堵）
    from app.services.evidence import derive_claims_view
    norm_row, _w, _cw = derive_claims_view(row)
    finding = next(
        (f for f in review_findings(norm_row).get("findings") or []
         if f["finding_key"] == finding_key), None)
    if finding is None:
        return {"status": "error", "error": "finding_not_found"}

    # spec §四.2：无原文引句且无坐标不可物化（清单条目必须有原文依据）——
    # 如实拒绝。B7-6b（老钱复议 1.1）：物化判据=**有无原文锚点**（引句/
    # 坐标），不是 fact_type——有引句的观点确认后同走物化通道（复用 B7-5a
    # 管线，零新机制）；无引句观点继续只存状态表（改写/物化锁死）
    _anchored = (bool(finding.get("quote") or finding.get("clause_id")) if finding["fact_type"]
                 else has_verified_anchor(finding, norm_row))
    if status == "confirmed" and not _anchored:
        return {"status": "error",
                "error": "该发现无原文引句与坐标，不能作为清单条目（无原文依据）"}
    # 统一落表（codex 四轮 P2-3）：观点类的已阅/争议同样持久化——此前只在
    # 事实类分支保存，观点争议刷新即回「已阅」
    _save_status(review_id, finding_key, status)

    items = list(row.get("items") or [])
    existing = next((i for i in items if isinstance(i, dict)
                     and i.get("finding_key") == finding_key
                     and i.get("tag_source") == "ai_finding"), None)
    item_id = (existing or {}).get("id")

    if status == "confirmed" and (finding["fact_type"] or _anchored):
        if existing is None:
            new_item = materialize(
                finding_key=finding_key,
                quote=(finding.get("quote") or "") if finding["fact_type"]
                or has_verified_quote(finding, norm_row) else "",
                evidence=finding.get("evidence"),
                clause_id=finding.get("clause_id") or "",
                note=finding.get("comment") or "",
                title=finding.get("title") or "")
            items.append(new_item)
            item_id = new_item["id"]
        else:
            # 复活（争议后再确认）
            existing["status"] = "需关注"
        store.update(review_id, items=items)
    elif status == "disputed" and existing is not None:
        # 反悔：物化项停用（资格判定走 status，历史留痕保留）
        existing["status"] = "已争议撤回"
        store.update(review_id, items=items)

    return {"status": "ok", "finding_status": status,
            "item_id": item_id, "materialized": item_id is not None}

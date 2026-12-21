# -*- coding: utf-8 -*-
"""P2-2 缺失条款专章（盲测整改 PRD，老钱签认 2026-12-22）。

品类必备条款清单（config `missing_clauses` 顶层键）缺失性检查：
- 每条对全文做字面关键词检索（复用 P0-1 兜底检索原语：occurrence 枚举+
  目录行排除 `_is_toc_line_occurrence`，单一实现防漂移）
- 检索命中 → 已写，不产生清单条目；命中词+行号记 debug 覆盖账（老钱签认
  ④：「误判已写」比「误报缺失」更难发现，没账就没法校准词组）
- 未命中 → 产生检查项：缺失=「未找到」（平台语义：需关注=写了但弱），
  tag_source="missing_clause"、law_ref 随行供政策摘句层；severity 字段
  保留为扣分权重档（归属表切闸时用），不充当显示档位
- 条件式红线（condition 判据注册名）：判据触发时升红线并携带触发原文
  （P2-03 整改：用户看到警报必须能核实依据；缺失性事实记判断范围不伪造摘句）。
  判据签认前不得启用（fail-closed：未注册判据=加载报错）
- keywords 纪律（老钱签认②）：每条至少一个 ≥4 字短语作主匹配词；二字/
  三字泛词只能作辅助词且须与主短语同段共现才计命中——裸名词会把真缺失
  误判"已写"；"A+B" 形态=两词同段全现才计"已写"（codex P1-01 整改：
  A+B 组成词不充当辅助词的搭配对象，辅助词不得自我共现）

纯函数零 LLM；失败矩阵见 _missing_clause_problems（fail-closed 与
signal_gate 同制度：结构坏=加载即报错）。
"""
from __future__ import annotations

import re
from typing import Any, Optional

from app.services.checklist import _is_toc_line_occurrence

STATUS_ATTENTION = "需关注"
STATUS_NOT_FOUND = "未找到"
STATUS_REDLINE = "红线"
STATUS_PASS = "通过"

# 条件式红线判据注册表（老钱签认草案 2026-12-22；判据=可执行负向共现规则。
# 未注册的 condition 名在加载期报错——签认前不得静默放行）
#
# P1-03 整改（codex 2026-12-22）：判据一律**段作用域**评估——正向词必须
# 落在真实条款段（目录行排除），反向词只在同段/邻段窗口内搜索，全文任意
# 位置的无关词不得相互干扰（反例：「乙方不承担水费」压掉空气质量红线、
# 「逾期支付违约金」抵消保密存续红线、「办公桌归乙方所有」误触发成果归属）。
# mode：
#   cooccur       = 同段内正向+反向共现 → 红线（免责型）
#   absent        = 段内正向在场且窗口内反向缺席 → 红线（无但书/无保留型）
#   count_events  = 责任事件计数：乙方担责事件 ≥3 且甲方担责事件 0 → 红线
#   count2_absent = 段内正向 ≥2 处且窗口内反向缺席 → 红线
_CONDITION_PREDICATES: dict[str, Any] = {
    # lease-mc-06：[空气质量|甲醛|隐蔽瑕疵] 与免责词**同段**共现 → 升红线
    "lease_air_quality_waiver": (
        (r"空气质量|甲醛|隐蔽瑕疵",),
        (r"不承担|免除|概不负责|由.{0,6}自行承担|与.{0,3}无关",),
        "cooccur",
    ),
    # proc-mc-01：段内拟制验收在场且窗口内无隐蔽瑕疵但书 → 升红线
    "proc_acceptance_deemed": (
        (r"视为验收合格|视为验收通过|视为认可",),
        (r"隐蔽瑕疵|内在质量|潜在缺陷",),
        "absent",
    ),
    # proc-mc-08（P1-04 重写）：先识别责任事件再判方向——「向甲方支付货款」
    # 是普通付款不是担责事件；「乙方违约向甲方支付违约金」才是乙方担责
    "proc_one_sided_liability": (
        # 乙方（供方/承包人/受托方）担责事件：乙方侧违约/赔偿表述
        (r"乙方违约", r"乙方应(?:当|须)?赔偿", r"向甲方支付.{0,12}违约金",
         r"由乙方(?:承担|支付).{0,8}违约", r"(?<!向)乙方支付的?违约金"),
        # 甲方（定作人/委托方/买方）担责事件
        (r"甲方违约", r"甲方应(?:当|须)?赔偿", r"向乙方支付.{0,12}违约金",
         r"由甲方(?:承担|支付).{0,8}违约", r"(?<!向)甲方支付的?违约金"),
        "count_events",
    ),
    # ts-mc-01：拟制验收同段 ≥2 处且窗口内无隐蔽瑕疵除外 → 升红线
    "ts_deemed_acceptance_double": (
        (r"视为验收合格|视为认可",),
        (r"隐蔽瑕疵",),
        "count2_absent",
    ),
    # ts-mc-02：段内成果权属默认归受托方且窗口内无甲方保留 → 升红线
    "ts_ip_defaults_to_contractor": (
        # P1-03C 整改：正向词须带成果语义限定——「办公桌归乙方所有」不是
        # 技术成果归属，裸「归乙方所有」会把动产物权误读成成果权属
        (r"(?:成果|技术|知识产权|交付物|源代码|文档|开发|委托开发|模型|数据)"
         r"[^。]{0,16}归(?:乙方|受托方)所有",
         r"归受托方所有",
         r"(?:成果|技术|知识产权|交付物|源代码|文档)[^。]{0,16}属于乙方",),
        (r"归甲方|归委托方|双方共有|甲方保留",),
        "absent",
    ),
    # ts-mc-04：保密段涉个人信息/重要数据且窗口内无终止后存续安排 → 升红线
    "ts_confidential_no_exit": (
        (r"个人信息|重要数据",),
        (r"合同终止后|终止后.{0,4}年|保密期限",),
        "absent",
    ),
}


def _strip_toc_lines(text: str) -> str:
    """剔除目录行后的有效正文（P1-02 整改：条件判据与 A+B 不得被目录
    行冒充——「隐蔽瑕疵 ........ 5」不是但书，「返还与销毁 ... 5」不是已写）。"""
    kept: list[str] = []
    offset = 0
    for line in text.split("\n"):
        start = offset
        stripped = line.strip()
        offset += len(line) + 1
        if not stripped:
            kept.append(line)
            continue
        lead = len(line) - len(line.lstrip())
        if _is_toc_line_occurrence(text, start + lead, start + lead + len(stripped)):
            continue
        kept.append(line)
    return "\n".join(kept)


def _clause_segments(text: str) -> list[tuple[int, int, str]]:
    """条款段切分（降级形态）：按条/款编号与换行分段，保留原文起止坐标
    （P2-01/P2-02 整改：证据坐标在段内换算，禁止全文 find 首现；分段覆盖
    阿拉伯数字编号「第1条」防跨条共现）。"""
    pattern = re.compile(
        r"\n+|(?=[一二三四五六七八九十]{1,3}、)"
        r"|(?=第[一二三四五六七八九十百0-9]{1,4}[条章])")
    segments: list[tuple[int, int, str]] = []
    pos = 0
    for m in pattern.finditer(text):
        if m.start() > pos:
            seg = text[pos:m.start()]
            if seg.strip():
                segments.append((pos, m.start(), seg))
        pos = m.end()
    if pos < len(text):
        seg = text[pos:]
        if seg.strip():
            segments.append((pos, len(text), seg))
    return segments


def _span_is_toc(text: str, start: int, end: int) -> bool:
    return _is_toc_line_occurrence(text, start, end)


def _find_in_seg(seg_text: str, seg_start: int, needle: str) -> Optional[int]:
    """段内查找 needle 的全文绝对坐标（跳过目录行形态）。"""
    idx = seg_text.find(needle)
    while idx >= 0:
        pos = seg_start + idx
        if not _span_is_toc(seg_text, idx, idx + len(needle)):
            return pos
        idx = seg_text.find(needle, idx + 1)
    return None


def _condition_result(name: str, text: str) -> Optional[dict[str, Any]]:
    """条件判据评估（P1-03/P2-03 整改）：段作用域+触发证据随行。

    返回 None=未触发；触发时 {"quote", "line", "reason"}——quote 为触发
    原文摘句（absent 型取正向词所在句，缺失性事实只记 reason 不伪造摘句）。
    """
    spec = _CONDITION_PREDICATES.get(name)
    if not spec:
        return None
    pos_pats, neg_pats, mode = spec
    pos_res = [re.compile(p) for p in pos_pats]
    neg_res = [re.compile(p) for p in neg_pats]
    effective = _strip_toc_lines(text)
    segments = _clause_segments(effective)

    def _seg_hit(seg_text: str, res: list[re.Pattern[str]]) -> Optional[re.Match[str]]:
        for r in res:
            m = r.search(seg_text)
            if m:
                return m
        return None

    def _window_has_neg(idx: int, segs: list[tuple[int, int, str]]) -> bool:
        """反向词窗口=命中段±1 邻段（但书/存续安排常与主条款相邻，
        全文任意位置的无关词不得抵消红线——P1-03 反例 B/C）。"""
        lo = max(0, idx - 1)
        hi = min(len(segs), idx + 2)
        window = "\n".join(segs[i][2] for i in range(lo, hi))
        return any(r.search(window) for r in neg_res)

    if mode == "cooccur":
        for _s, _e, seg_text in segments:
            pm = _seg_hit(seg_text, pos_res)
            if pm and any(r.search(seg_text) for r in neg_res):
                return {"quote": pm.group(0), "reason": "免责型措辞与主题同段共现"}
        return None
    if mode == "absent":
        for idx, (_s, _e, seg_text) in enumerate(segments):
            pm = _seg_hit(seg_text, pos_res)
            if pm and not _window_has_neg(idx, segments):
                return {"quote": pm.group(0),
                        "reason": "正向形态在场且邻段窗口无例外/但书安排"}
        return None
    if mode == "count2_absent":
        for idx, (_s, _e, seg_text) in enumerate(segments):
            hits = sum(len(r.findall(seg_text)) for r in pos_res)
            if hits >= 2 and not _window_has_neg(idx, segments):
                pm = _seg_hit(seg_text, pos_res)
                return {"quote": pm.group(0) if pm else "",
                        "reason": "同段拟制叠加且窗口无隐蔽瑕疵例外"}
        return None
    if mode == "count_events":
        # P1-04 重写：按签认的次数阈值计**事件数**（findall），方向词先过
        # 责任语义（违约金/赔偿）——普通付款「向甲方支付货款」不是担责事件
        party_b = _CONDITION_PREDICATES[name][0]
        party_a = _CONDITION_PREDICATES[name][1]
        b_count = sum(len(re.findall(p, effective)) for p in party_b)
        a_count = sum(len(re.findall(p, effective)) for p in party_a)
        if b_count >= 3 and a_count == 0:
            pm = re.search(party_b[0], effective)
            return {"quote": pm.group(0) if pm else "",
                    "reason": f"违约责任单向：乙方担责事件 {b_count} 处、甲方担责 0 处"}
        return None
    return None


def _condition_hits(name: str, text: str) -> bool:
    """兼容旧调用点的布尔封装（真正评估走 _condition_result）。"""
    return _condition_result(name, text) is not None


def _keyword_hit(text: str, keywords: list[str]) -> Optional[dict[str, Any]]:
    """主/辅双轨匹配（老钱签认②③+codex P1-01/P1-02/P2-01/P2-02 整改）：
    - ≥4 字短语任一命中（目录行排除）即"已写"
    - <4 字辅助词须与**主短语**同段共现（A+B 组成词不充当搭配对象——
      「质保金」不得与自己共现证明自己）
    - "A+B"=各组成词**同段全现**且逐一目录行排除；证据坐标在命中段内换算
    """
    and_groups = [[p.strip() for p in k.split("+") if p.strip()]
                  for k in keywords if "+" in k]
    and_groups = [g for g in and_groups if len(g) >= 2 and len(set(g)) == len(g)]
    phrases = [k for k in keywords if "+" not in k and len(k.strip()) >= 4]
    aux = [k for k in keywords if "+" not in k and len(k.strip()) < 4]
    segments = _clause_segments(text)
    for parts in and_groups:
        for seg_start, _seg_end, seg_text in segments:
            positions = [_find_in_seg(seg_text, seg_start, p) for p in parts]
            if all(p is not None for p in positions):
                pos = positions[0]
                assert pos is not None
                return {"keyword": "+".join(parts), "start": pos,
                        "end": pos + len(parts[0]), "cooccur": True}
    for kw in phrases:
        for m in re.finditer(re.escape(kw), text):
            if _is_toc_line_occurrence(text, m.start(), m.end()):
                continue
            return {"keyword": kw, "start": m.start(), "end": m.end(), "cooccur": False}
    if aux and phrases:
        for seg_start, _seg_end, seg_text in segments:
            has_phrase = any(p in seg_text for p in phrases)
            if not has_phrase:
                continue
            for kw in aux:
                pos = _find_in_seg(seg_text, seg_start, kw)
                if pos is not None:
                    return {"keyword": kw, "start": pos,
                            "end": pos + len(kw), "cooccur": True}
    return None


def run_missing_clauses(text: str, config: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """缺失性检查主入口。返回 (items, coverage_ledger)。

    items：仅未命中的条款（缺失=出项；命中=不出，走覆盖账）。
    coverage_ledger：命中 debug 账（keyword/行号/cooccur），不进正册。
    """
    items: list[dict[str, Any]] = []
    ledger: list[dict[str, Any]] = []
    for spec in config.get("missing_clauses") or []:
        if not isinstance(spec, dict):
            continue
        mc_id = str(spec.get("id") or "")
        name = str(spec.get("name") or mc_id)
        hit = _keyword_hit(text, [str(k) for k in spec.get("keywords") or []])
        condition = spec.get("condition")
        cond_res = _condition_result(str(condition), text) if condition else None
        if hit is not None:
            line_no = text.count("\n", 0, hit["start"]) + 1
            ledger.append({"id": mc_id, "keyword": hit["keyword"],
                           "line": line_no, "cooccur": hit["cooccur"]})
            # 条件式红线复核（老钱签认③）：关键词已写≠安全——免责型/无但书型
            # 判据恰恰需要"条款在场+坏形态措辞在场"才成立，命中分支漏检=红线漏报
            if cond_res is not None:
                items.append({
                    "id": mc_id,
                    "name": name,
                    "status": STATUS_REDLINE,
                    "note": f"条款已写（第{line_no}行附近命中「{hit['keyword']}」）"
                            f"但条件触发成立（{cond_res['reason']}），升红线待人工确认",
                    "quote": cond_res["quote"],
                    "hits": [],
                    "category_na": False,
                    "blank_flag": False,
                    "rule_id": None,
                    "rule_class": "existence",
                    "tag_source": "missing_clause",
                    "law_ref": str(spec.get("law_ref") or ""),
                })
            continue
        note = "无（原文无对应条款）"
        harm = str(spec.get("harm") or "")
        if harm:
            note += f"；缺失危害：{harm}"
        # 平台语义对齐（CI 小智娘误报预算抓出，2026-12-22）：缺失=「未找到」，
        # 「需关注」=写了但弱。底稿 severity 字段保留为扣分权重档（归属表
        # 切闸时用），不充当显示档位——否则无聊合同上 mc 全体冒充加严项，
        # 击穿「正常合同 ≤3 需关注」误报预算不变式
        status = STATUS_NOT_FOUND
        quote = ""
        if condition:
            if cond_res is not None:
                status = STATUS_REDLINE
                quote = cond_res["quote"]
                note += f"（条件触发成立：{cond_res['reason']}，升红线待人工确认）"
            else:
                # P2-04 整改：说明与实际状态一致（未找到≠按需关注提示）
                note += "（未发现对应条款，未触发红线条件）"
        items.append({
            "id": mc_id,
            "name": name,
            "status": status,
            "note": note,
            "quote": quote,
            "hits": [],
            "category_na": False,
            "blank_flag": False,
            "rule_id": None,
            "rule_class": "existence",
            "tag_source": "missing_clause",
            "law_ref": str(spec.get("law_ref") or ""),
        })
    return items, ledger

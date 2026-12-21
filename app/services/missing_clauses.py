# -*- coding: utf-8 -*-
"""P2-2 缺失条款专章（盲测整改 PRD，老钱签认 2026-12-22）。

品类必备条款清单（config `missing_clauses` 顶层键）缺失性检查：
- 每条对全文做字面关键词检索（复用 P0-1 兜底检索原语：occurrence 枚举+
  目录行排除 `_is_toc_line_occurrence`，单一实现防漂移）
- 检索命中 → 已写，不产生清单条目；命中词+行号记 debug 覆盖账（老钱签认
  ④：「误判已写」比「误报缺失」更难发现，没账就没法校准词组）
- 未命中 → 产生检查项：status=severity（需关注|红线）、note=「无（原文无
  对应条款）」+harm、tag_source="missing_clause"、law_ref 随行供政策摘句层
- 条件式红线（condition 判据注册名）：默认按 severity=需关注 出项；判据
  命中时升红线。判据签认前不得启用（fail-closed：未注册判据=加载报错）
- keywords 纪律（老钱签认②）：每条至少一个 ≥4 字短语作主匹配词；二字/
  三字泛词只能作辅助词且须同段共现才计命中——裸名词会把真缺失误判"已写"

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
_CONDITION_PREDICATES: dict[str, Any] = {
    # (正向词, 反向词, mode)：mode="cooccur"=正向与反向同现即红线（免责型）；
    # mode="absent"=正向在场且反向缺席即红线（无但书/无保留型）
    # lease-mc-06：[空气质量|甲醛|隐蔽瑕疵] 与负向免责词共现 → 升红线
    "lease_air_quality_waiver": (
        re.compile(r"空气质量|甲醛|隐蔽瑕疵"),
        re.compile(r"不承担|免除|概不负责|由.{0,6}自行承担|与.{0,3}无关"),
        "cooccur",
    ),
    # procurement-1：全文拟制验收且全文无隐蔽瑕疵但书 → 升红线
    "proc_acceptance_deemed": (
        re.compile(r"视为验收合格|视为验收通过|视为认可"),
        re.compile(r"隐蔽瑕疵|内在质量|潜在缺陷"),
        "absent",
    ),
    # procurement-8：违约责任单向（向甲方类≥3 且向乙方类 0）→ 升红线
    "proc_one_sided_liability": (
        re.compile(r"向甲方支付|甲方违约|甲方应赔偿"),
        re.compile(r"向乙方支付|乙方违约|乙方应赔偿"),
        "count",
    ),
    # ts-1：拟制验收 ≥2 处且无隐蔽瑕疵除外 → 升红线
    "ts_deemed_acceptance_double": (
        re.compile(r"视为验收合格|视为认可"),
        re.compile(r"隐蔽瑕疵"),
        "count2_absent",
    ),
    # ts-2：成果权属默认归受托方且无甲方保留 → 升红线
    "ts_ip_defaults_to_contractor": (
        re.compile(r"归乙方所有|归受托方所有|属于乙方"),
        re.compile(r"归甲方|归委托方|双方共有|甲方保留"),
        "absent",
    ),
    # ts-4：保密段涉个人信息/重要数据且无终止后安排 → 升红线
    "ts_confidential_no_exit": (
        re.compile(r"个人信息|重要数据"),
        re.compile(r"合同终止后|终止后.{0,4}年|违约金"),
        "absent",
    ),
}


def _condition_hits(name: str, text: str) -> bool:
    spec = _CONDITION_PREDICATES.get(name)
    if not spec:
        return False
    pos_re, neg_re, mode = spec
    if mode == "cooccur":
        return bool(pos_re.search(text)) and bool(neg_re.search(text))
    if mode == "count":
        return len(pos_re.findall(text)) >= 3 and not neg_re.search(text)
    if mode == "count2_absent":
        return len(pos_re.findall(text)) >= 2 and not neg_re.search(text)
    return bool(pos_re.search(text)) and not neg_re.search(text)


def _clause_segments(text: str) -> list[str]:
    """条款段切分（降级形态）：按条/款编号与换行分段。"""
    parts = re.split(r"\n+|(?=[一二三四五六七八九十]{1,3}、)|(?=第[一二三四五六七八九十百]{1,3}[条章])", text)
    return [p for p in parts if p and p.strip()]


def _keyword_hit(text: str, keywords: list[str]) -> Optional[dict[str, Any]]:
    """主/辅双轨匹配（老钱签认②）：≥4 字短语任一命中即"已写"；<4 字泛词
    须与任一 ≥4 字短语同段共现才计命中；"A+B" 形态=两词同段全现才计"已写"
    （老钱签认③：nda-4 返还+销毁、proc-3 质保金+比例/返还）。返回首个命中证据或 None。"""
    and_groups = [[p.strip() for p in k.split("+") if p.strip()]
                  for k in keywords if "+" in k]
    and_groups = [g for g in and_groups if g]
    phrases = [k for k in keywords if "+" not in k and len(k) >= 4]
    aux = [k for k in keywords if "+" not in k and len(k) < 4]
    partners = phrases + [p for g in and_groups for p in g]
    for parts in and_groups:
        for seg in _clause_segments(text):
            if all(p in seg for p in parts):
                pos = text.find(parts[0])
                if pos >= 0:
                    return {"keyword": "+".join(parts), "start": pos,
                            "end": pos + len(parts[0]), "cooccur": True}
    for kw in phrases:
        for m in re.finditer(re.escape(kw), text):
            if _is_toc_line_occurrence(text, m.start(), m.end()):
                continue
            return {"keyword": kw, "start": m.start(), "end": m.end(), "cooccur": False}
    if aux:
        segments = _clause_segments(text)
        offset = 0
        for seg in segments:
            start = text.find(seg, offset)
            if start < 0:
                continue
            offset = start + len(seg)
            for kw in aux:
                if kw in seg and any(p in seg for p in partners):
                    pos = text.find(kw, start)
                    if pos >= 0 and not _is_toc_line_occurrence(text, pos, pos + len(kw)):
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
        if hit is not None:
            line_no = text.count("\n", 0, hit["start"]) + 1
            ledger.append({"id": mc_id, "keyword": hit["keyword"],
                           "line": line_no, "cooccur": hit["cooccur"]})
            # 条件式红线复核（老钱签认③）：关键词已写≠安全——免责型/无但书型
            # 判据恰恰需要"条款在场+坏形态措辞在场"才成立，命中分支漏检=红线漏报
            condition = spec.get("condition")
            if condition and _condition_hits(str(condition), text):
                items.append({
                    "id": mc_id,
                    "name": name,
                    "status": STATUS_REDLINE,
                    "note": f"条款已写（第{line_no}行附近命中「{hit['keyword']}」）"
                            "但条件触发成立（免责/无但书坏形态），升红线待人工确认",
                    "quote": "",
                    "hits": [],
                    "category_na": False,
                    "blank_flag": False,
                    "rule_id": None,
                    "rule_class": "existence",
                    "tag_source": "missing_clause",
                    "law_ref": str(spec.get("law_ref") or ""),
                })
            continue
        condition = spec.get("condition")
        note = "无（原文无对应条款）"
        harm = str(spec.get("harm") or "")
        if harm:
            note += f"；缺失危害：{harm}"
        # 平台语义对齐（CI 小智娘误报预算抓出，2026-12-22）：缺失=「未找到」，
        # 「需关注」=写了但弱。底稿 severity 字段保留为扣分权重档（归属表
        # 切闸时用），不充当显示档位——否则无聊合同上 mc 全体冒充加严项，
        # 击穿「正常合同 ≤3 需关注」误报预算不变式
        status = STATUS_NOT_FOUND
        if condition:
            if _condition_hits(str(condition), text):
                status = STATUS_REDLINE
                note += "（条件触发成立，升红线待人工确认）"
            else:
                note += "（条件未触发，按需关注提示）"
        items.append({
            "id": mc_id,
            "name": name,
            "status": status,
            "note": note,
            "quote": "",
            "hits": [],
            "category_na": False,
            "blank_flag": False,
            "rule_id": None,
            "rule_class": "existence",
            "tag_source": "missing_clause",
            "law_ref": str(spec.get("law_ref") or ""),
        })
    return items, ledger

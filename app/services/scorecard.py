"""M3.5 model scorecard (百分制评分卡).

Iron rules (docs/m3.5-legal-scorecard-opinion.md):
- Score is advisory only; NEVER mutates rule statuses. 金标只认规则档.
- Caps & deduction floors enforced HERE in code post-processing —
  never trusted to the model (第三节.4 / 第五节).
- Forbidden phrases (config/scorecard_forbidden.yaml) scrubbed;
  repeat hit → degrade to score-only.
- No key / no rule results → unavailable with explicit reason.
"""
from __future__ import annotations

import json
import logging
import math
import re
from pathlib import Path
from typing import Any, Optional

import yaml

from app.services.checklist import (
    STATUS_ATTENTION,
    STATUS_NA,
    STATUS_NOT_FOUND,
    STATUS_PASS,
    load_checklist,
)

logger = logging.getLogger(__name__)

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"
FORBIDDEN_PATH = CONFIG_DIR / "scorecard_forbidden.yaml"

# 展示档位（纯参考，非规则状态；文案九哥定稿 2026-09-05）
TIERS = [
    # 90+ 档措辞不盖章、不省略人工动作（肉饼审查 P2-1：与 A 类禁语同向的表述系统自己也不许用；
    # 外部审计：「基本没毛病」对关键词初筛系统仍偏强，降调）
    {"min": 90, "label": "未见实质风险", "hint": "这版没发现实质风险，逐条结果请照常过一遍"},
    {"min": 70, "label": "有几处要留心", "hint": "多是能补正的地方，谈一谈再签更稳"},
    {"min": 50, "label": "有实质风险", "hint": "核心条款有硬伤，先改完再谈签的事"},
    {"min": 0, "label": "风险很大", "hint": "多处理念都偏了，先缓一缓（找人看看再定）"},
]

# 硬性封顶（老钱意见书第三节）
CAP_ANY_ATTENTION = 89
CAP_CORE_ATTENTION = 74  # B/D 段存在需关注
CORE_SEGMENTS = {"B", "D"}
# 扣分下限：段内每个「需关注」扣 ≥ 段权重40%；「未找到」扣 ≥ 60%
DEDUCTION_ATTENTION = 0.4
DEDUCTION_NOT_FOUND = 0.6
# T2 mc 逐条档位段内封顶（归属表终签 2026-12-23 工程观察③+法务意见）：
# 段内 mc 扣分合计不超过段权重的 60%——防 lease D 段 4 条中 3 条未找到即
# 段分清零（「段内叠加清零无护栏」确诊面）。regular 条目扣分不受此封顶。
MC_SEGMENT_DEDUCTION_CAP = 0.6


def segment_floor(weight: int, statuses: Any,
                  mc_statuses: Any = None) -> int:
    """分段扣分上限地板（唯一权威实现）。

    postprocess（常规评分）与 objection_recheck（T1b 复核降档后分段整体
    重算）共用本函数——杜绝双实现漂移（三轮审计 G 单实现防漂移同款纪律）。
    费率：需关注 0.4×权重 / 未找到 0.6×权重（口径备案见 postprocess 内
    注释）；浮点累加后统一 round，floor = max(0, weight - 扣分)。

    mc_statuses（T2 归属表逐条档位，缺省 None=既有行为零变化）：mc 条目
    的 (status, coef) 列表——coef=归属表逐条档位（0.6 重档/0.4 轻档，
    配置 score_weight 照录）；三态裁决：切闸只作用「未找到」态（mc 需
    关注态维持现行 DEDUCTION_ATTENTION，不按重档费率）；红线态不入本表
    （不双罚，工程观察②）。mc 扣分合计受 MC_SEGMENT_DEDUCTION_CAP 封顶。
    """
    deduction = 0.0
    for st in statuses:
        if st == STATUS_ATTENTION:
            deduction += DEDUCTION_ATTENTION * weight
        elif st == STATUS_NOT_FOUND:
            deduction += DEDUCTION_NOT_FOUND * weight
    if mc_statuses:
        mc_ded = 0.0
        for st, coef in mc_statuses:
            if st == STATUS_NOT_FOUND:
                # 三态裁决：切闸只作用「未找到」态——逐条档位费率在此生效
                mc_ded += float(coef) * weight
            elif st == STATUS_ATTENTION:
                # mc 需关注态维持现行轻费率（不按重档 coef）
                mc_ded += DEDUCTION_ATTENTION * weight
            # 红线态不入表（红线不双罚，工程观察②）
        deduction += min(mc_ded, MC_SEGMENT_DEDUCTION_CAP * weight)
    return max(0, int(round(weight - deduction)))

# 评分提示词的单次文本上限。2026-09-07 线上事故：12000 字 + 评分指令让 glm-5.2
# 生成超 240s（同步上传被拖死）。压到 6000 后评分延迟回到 ~30-60s 量级；
# 规则引擎不受此限（checklist 全文扫描，截断只影响参考层评分提示词）。
# 截断策略（外部审计修正）：**头 + 尾**——主体信息集中在头部，签字/印章/落款
# 常在尾部，只取头部会漏掉签署区信号。总预算仍为 MAX_CONTRACT_CHARS。
# 待法务老钱追认：评分是纯参考层，头尾采样足够定调
# 阶段 1.2：超过上限的合同不再整体截断——走分段阅读（model_review map-reduce），
# 每个阅读块仍受本常量约束（延迟教训直接复用）；_clip_for_scoring 保留为
# 追问（/api/ask）与分段回退路径的共用截断。
MAX_CONTRACT_CHARS = 6000
_TAIL_CHARS = 1000
_CLIP_MARKER = "\n…(中段截断)…\n"

# D 类反向必备项：免责句（九哥定稿 2026-09-05）
DISCLAIMER = "以上都是机器给的参考意见，签之前建议找懂行的人再看一眼。"

_forbidden_cache: Optional[dict[str, list[str]]] = None


def load_scorecard_config(category: str, *, configuration: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read `scorecard:` block (segments/weights) from the category checklist YAML."""
    cfg = configuration if configuration is not None else load_checklist(category)
    sc = cfg.get("scorecard") or {}
    segments = [
        {
            "key": s.get("key", ""),
            "name": s.get("name", s.get("key", "")),
            "weight": int(s.get("weight", 0)),
            "na": bool(s.get("na", False)),
        }
        for s in sc.get("segments", [])
    ]
    return {"segments": segments}


def load_forbidden() -> dict[str, list[str]]:
    global _forbidden_cache
    if _forbidden_cache is None:
        try:
            with FORBIDDEN_PATH.open("r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
            _forbidden_cache = {
                k: [str(w) for w in v]
                for k, v in (data.get("forbidden") or {}).items()
                if isinstance(v, list)
            }
        except OSError:
            logger.warning("scorecard_forbidden.yaml missing; no forbidden list")
            _forbidden_cache = {}
    return _forbidden_cache


def check_forbidden(text: str) -> list[str]:
    """Return forbidden phrases found in text (A/C classes matter most).

    否定感知（小智娘租赁测试 P2）：命中词紧邻前缀是否定时不算违规——
    「并不能说明这份合同无效」是对风险的正当提示，不能被清洗成【已过滤】
    反向洗掉审查话术。子串命中 + 前缀非否定才记违规。
    """
    if not text:
        return []
    hits: list[str] = []
    for _cat, words in load_forbidden().items():
        for w in words:
            if w in text and w not in hits and not _negated_at(text, w):
                hits.append(w)
    return hits


# 命中词前 6 字窗口含这些否定表述时，视为对禁语的否定引用而非违规。
# 注意：「没有」「不是」不收——它们过短且「没有问题」本身是禁语，会互相干扰漏检。
_NEGATION_PREFIXES = (
    "不能", "不会", "无法", "并非", "并不是", "不存在", "不构成", "不代表",
    "不等于", "未见", "未必", "未发现", "未出现", "不属", "并非没有", "并无",
)


def _negated_at(text: str, word: str) -> bool:
    """词在文中的每次出现，只要存在非否定上下文的实例即算真命中。

    否定词允许与命中词间隔少量修饰（「并不能说明…无效」），取命中词前 6 字窗口。
    """
    start = 0
    while True:
        idx = text.find(word, start)
        if idx < 0:
            return True  # 所有出现都被否定前缀覆盖
        window = text[max(0, idx - 6):idx]
        if not any(p in window for p in _NEGATION_PREFIXES):
            return False
        start = idx + 1


def scrub_forbidden(text: str) -> str:
    """Last-resort scrub: replace forbidden phrases with a filter marker."""
    if not text:
        return text
    out = text
    for w in check_forbidden(out):
        out = out.replace(w, "【已过滤】")
    return re.sub(r"(【已过滤】)+", "【已过滤】", out)


def has_rule_results(items: Optional[list[dict[str, Any]]]) -> bool:
    """评分出入门禁：有规则结果才出分."""
    return bool(items)


def tier_of(total: int) -> dict[str, Any]:
    for t in TIERS:
        if total >= t["min"]:
            return {"label": t["label"], "hint": t["hint"]}
    return {"label": TIERS[-1]["label"], "hint": TIERS[-1]["hint"]}


# 观察素材进入 reduce prompt 前的尺寸护栏（防素材自身膨胀拖垮汇总轮延迟）
_OBS_COMMENT_MAX = 200
_OBS_CAND_NOTE_MAX = 100
_OBS_CAND_QUOTE_MAX = 150
_OBS_MAX_ENTRIES = 40


def format_observations(observations: list[dict[str, Any]]) -> str:
    """把各片段观察聚合成 reduce prompt 的素材块；进门先过禁语清洗（防禁语
    经素材回流放大重试）。"""
    lines: list[str] = []
    for i, obs in enumerate(observations[:_OBS_MAX_ENTRIES], start=1):
        comment = scrub_forbidden(str(obs.get("comment") or ""))[:_OBS_COMMENT_MAX]
        seg = str(obs.get("segment") or "")
        entry = f"【片段 {i}】{('[' + seg + '] ') if seg else ''}{comment}".rstrip()
        gap_ids = obs.get("gap_item_ids")
        if isinstance(gap_ids, list) and gap_ids:
            entry += "\n  点名缺口：" + "、".join(str(g) for g in gap_ids[:10])
        cands = obs.get("candidates")
        if isinstance(cands, list):
            for c in cands[:5]:
                if not isinstance(c, dict):
                    continue
                note = scrub_forbidden(str(c.get("note") or ""))[:_OBS_CAND_NOTE_MAX]
                # quote 同过禁语清洗（门禁 P3-1：禁语不得借 quote 字段回流 reduce prompt）
                quote = scrub_forbidden(str(c.get("quote") or ""))[:_OBS_CAND_QUOTE_MAX]
                entry += f"\n  候选：{c.get('item_id', '')}｜{c.get('name', '')}｜{note}｜原文：{quote}"
        lines.append(entry)
    return "\n".join(lines)


# ---------- parsing & post-processing ----------

def _as_text(value: Any) -> str:
    """Coerce model field to plain text; lists/objects must not reach .strip()."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    if isinstance(value, list):
        parts = [_as_text(x) for x in value]
        return " ".join(p for p in parts if p)
    if isinstance(value, dict):
        return ""
    return str(value)


def _scorecard_shape_ok(sc: Any) -> bool:
    """Strict nested shape: segments must be a list of objects when present."""
    if not isinstance(sc, dict):
        return False
    if "segments" in sc and not isinstance(sc.get("segments"), list):
        return False
    for s in sc.get("segments") or []:
        if not isinstance(s, dict):
            return False
    if "summary" in sc and sc.get("summary") is not None and not isinstance(
        sc.get("summary"), (str, int, float)
    ):
        # list/object summary is recoverable via _as_text but marks incomplete
        if not isinstance(sc.get("summary"), (str, int, float, bool)):
            return False
    return True



def _get_scorecard(obj: dict[str, Any]) -> Any:
    """兼容模型输出的键名大小写（ScoreCard / Scorecard 等）."""
    if "scorecard" in obj:
        return obj["scorecard"]
    for k, v in obj.items():
        if isinstance(k, str) and k.lower() == "scorecard":
            return v
    return None


def _loads_lenient(text: str) -> Optional[Any]:
    """严格解析优先；失败做一次字符串感知尾逗号修复重试（C4 诊断批次：
    flash scorecard payload 间歇性带尾逗号 → parse_failed 4/10、补盲候选
    5/10 卷整层消失——评分+补盲共享本解析入口，语法容错直接救两腿）。
    只放宽语法层（引号外、后随 }/] 的逗号）：结构与字段校验一律不变。"""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    try:
        return json.loads(_strip_trailing_commas(text))
    except json.JSONDecodeError:
        return None


def _strip_trailing_commas(text: str) -> str:
    """字符串感知：只删引号外、后随 }/] 的逗号；引号内 `,}` 原样保留
    （objection._strip_trailing_commas 同款实现，两处不许漂移——改一处必查另一处）。"""
    out: list[str] = []
    i, n = 0, len(text)
    in_str = escape = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "}]":
                i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def parse_model_payload(raw: str) -> Optional[dict[str, Any]]:
    """Parse the combined {scorecard, candidates} payload. None on failure."""
    if not raw:
        return None
    text = raw.strip()
    fence = re.match(r"^```(?:json)?\s*([\s\S]*?)\s*```$", text)
    if fence:
        text = fence.group(1).strip()

    def _accept(o: Any) -> Optional[dict[str, Any]]:
        if isinstance(o, dict):
            sc = _get_scorecard(o)
            if isinstance(sc, dict):
                o["scorecard"] = sc  # 归一化为小写键，下游 postprocess 统一读取
                o["_shape_ok"] = _scorecard_shape_ok(sc)
                return o
        return None

    try:
        obj = json.loads(text)
        accepted = _accept(obj)
        if accepted is not None:
            return accepted
    except json.JSONDecodeError:
        pass
    # C4 诊断：尾逗号修复重试（语法层；结构校验不变）
    repaired = _loads_lenient(text)
    if repaired is not None:
        accepted = _accept(repaired)
        if accepted is not None:
            return accepted
    m = re.search(r"\{[\s\S]*\}", text)
    if m:
        try:
            obj = json.loads(m.group(0))
            accepted = _accept(obj)
            if accepted is not None:
                return accepted
        except json.JSONDecodeError:
            obj = _loads_lenient(m.group(0))
            if obj is not None:
                accepted = _accept(obj)
                if accepted is not None:
                    return accepted
    return None


def postprocess(
    payload: dict[str, Any],
    items: list[dict[str, Any]],
    segments: list[dict[str, Any]],
) -> dict[str, Any]:
    """Code-enforced consistency: floors, caps, total recompute, scrubbing.

    The model's numbers are treated as an upper bound only — never trusted.
    """
    if not segments:
        # 旧品类缺 scorecard: 块：不出假分（否则恒 0 分 +「风险很大」误导用户）
        return unavailable("no_scorecard_config")

    sc = payload.get("scorecard") or {}
    if not isinstance(sc, dict):
        sc = {}
    raw_segments = sc.get("segments")
    if not isinstance(raw_segments, list):
        raw_segments = []
    model_segments = {
        str(s.get("key")): s for s in raw_segments if isinstance(s, dict)
    }
    shape_ok = bool(payload.get("_shape_ok", _scorecard_shape_ok(sc)))

    # items by segment (from checklist YAML `segment` field)
    seg_of_item = {str(it.get("id")): str(it.get("segment") or "") for it in items}
    status_of_item = {str(it.get("id")): it.get("status") for it in items}
    item_by_id = {str(it.get("id")): it for it in items}  # T2 mc 分流用
    name_of_item = {str(it.get("id")): it.get("name") for it in items}

    any_attention = False
    core_attention = False
    out_segments: list[dict[str, Any]] = []
    caps_applied: list[str] = []
    all_attention_names: list[str] = []
    # 「未找到」比「需关注」更重，同触发封顶（肉饼审查 P2-1：否则带未找到的合同可能比带需关注的分还高）
    all_hard_names: list[str] = []

    for seg in segments:
        key = str(seg["key"])
        weight = int(seg["weight"])
        if seg.get("na") or weight <= 0:
            out_segments.append(
                {
                    "key": key,
                    "name": seg["name"],
                    "weight": 0,
                    "score": 0,
                    "comment": "本类不适用",
                    "na": True,
                }
            )
            continue

        model_seg = model_segments.get(key) or {}
        if "score" not in model_seg:
            # 沉默≠满分：模型漏报分段按 0 计（肉饼审计：不得向上偏置）
            score = 0
        else:
            try:
                raw_score = float(model_seg["score"])
                if not math.isfinite(raw_score):
                    score = 0
                    shape_ok = False
                else:
                    score = int(round(raw_score))
            except (TypeError, ValueError, OverflowError):
                # 非数值/Infinity 与缺失同责：按 0 计（沉默≠满分，乱答也不给满分）
                score = 0
                shape_ok = False
            score = max(0, min(weight, score))

        # 扣分下限（不依赖模型自觉）
        seg_items = [iid for iid, sk in seg_of_item.items() if sk == key]
        seg_attention_names: list[str] = []
        seg_hard_names: list[str] = []
        seg_statuses: list[Any] = []
        seg_mc_statuses: list[tuple[Any, float]] = []  # T2 归属表逐条档位
        for iid in seg_items:
            st = status_of_item.get(iid)
            it_full = item_by_id.get(iid) or {}
            if it_full.get("tag_source") == "missing_clause":
                # mc 条目：score_weight 照录档位（0.6/0.4；缺省=现行 0.6 兜底
                # ——切闸只作用未找到态，需关注走 DEDUCTION_ATTENTION）
                # #228 follow-up：注记档（none）不入 mc 评分表——防御性对齐
                # _scoring_items（上游已滤，此路径本应不可达；原 none→0.6
                # 兜底与池排除语义相抵，留之即留隐患）
                sw = it_full.get("score_weight")
                if sw == "none":
                    continue  # 不入 regular 列表也不入 mc 表（注记档零评分面）
                try:
                    coef = float(sw) if sw is not None else DEDUCTION_NOT_FOUND
                except (TypeError, ValueError):
                    coef = DEDUCTION_NOT_FOUND
                seg_mc_statuses.append((st, coef))
                continue  # 不入 regular 列表（避免双计）
            seg_statuses.append(st)
            if st == STATUS_ATTENTION:
                # 口径备案（肉饼租赁审计 P2，2026-09-06）：missing_as=需关注 的
                # 加严显示档走本 0.4 扣分档，比默认「未找到」的 0.6 反而轻——
                # 显示档位与扣分强度耦合倒挂是既有设计，若要归一需法务拍板后统一调整
                seg_attention_names.append(str(name_of_item.get(iid) or iid))
                seg_hard_names.append(str(name_of_item.get(iid) or iid))
            elif st == STATUS_NOT_FOUND:
                seg_hard_names.append(str(name_of_item.get(iid) or iid))
        # 地板算术走 segment_floor（唯一权威实现，T1b 复核重算同源调用，
        # 防双实现漂移）；本循环只收点名名单
        # 地板算术带 mc 逐条档位+段内 60% 封顶（归属表工程观察③）
        floor = segment_floor(weight, seg_statuses, seg_mc_statuses or None)
        score = min(score, floor)

        comment = _as_text(model_segments.get(key, {}).get("comment"))
        if seg_hard_names and not comment:
            comment = "存在需关注/未找到项：" + "、".join(seg_hard_names)
        comment = scrub_forbidden(comment)

        # P2-3 双向立场对照（D/E 段观察素材）：方向必须是三值枚举，impact
        # 过 scrub+截长；neutral 或残缺（有方向无内容）一律不下发——宁缺勿错，
        # 不给用户看半截对照（铁律 3：素材不改档位，残缺素材更危险）
        raw_seg = model_segments.get(key, {})
        bias_dir = _as_text(raw_seg.get("bias_direction")).strip()
        if bias_dir not in ("pro_a", "pro_b", "neutral"):
            bias_dir = ""
        bias_a = scrub_forbidden(_as_text(raw_seg.get("bias_impact_a"))).strip()[:80]
        bias_b = scrub_forbidden(_as_text(raw_seg.get("bias_impact_b"))).strip()[:80]
        if bias_dir == "neutral":
            bias_a = bias_b = ""
        elif bias_dir:
            if not (bias_a or bias_b):
                bias_dir, bias_a, bias_b = "", "", ""  # 方向性失衡必须有内容支撑
        else:
            bias_a = bias_b = ""  # 方向无效/缺省 → 任何 bias 内容都不下发

        raw_named = raw_seg.get("named_items")
        if not isinstance(raw_named, list):
            raw_named = []  # codex P2：真值标量（如非空字符串）会被逐字符迭代
        model_named = [str(x) for x in raw_named
                       if isinstance(x, (str, int)) and str(x)]
        out_seg = {
            "key": key,
            "name": seg["name"],
            "weight": weight,
            "score": score,
            "comment": comment,
            "na": False,
            # P1-4 结构化点名透传——模型确实提供该字段才透传（缺省=旧口径
            # 回退，不能无条件注入空字段，否则校验误入结构化模式全降级）
            "bias_direction": bias_dir or None,
            "bias_impact_a": bias_a,
            "bias_impact_b": bias_b,
        }
        if model_named or "named_items" in raw_seg:
            out_seg["named_items"] = model_named
        out_segments.append(out_seg)

        if seg_hard_names:
            any_attention = True
            all_attention_names.extend(seg_attention_names)
            all_hard_names.extend(seg_hard_names)
            if key in CORE_SEGMENTS:
                core_attention = True

    total = sum(s["score"] for s in out_segments)

    # 硬性封顶（代码强制）；封顶消息点名全部硬伤条款（九哥定稿【XX】【YY】；P2-2：不只列核心段）
    cap: Optional[int] = None
    if any_attention:
        cap = CAP_ANY_ATTENTION
    if core_attention:
        cap = min(cap or 100, CAP_CORE_ATTENTION)
    if cap is not None and total > cap:
        total = cap
        name_block = "".join(f"【{n}】" for n in all_hard_names)
        caps_applied.append(
            f"因存在{name_block}需关注/未找到项，总分已按上限 {cap} 封顶（失分不能互相抵扣）"
        )

    summary = scrub_forbidden(_as_text(sc.get("summary"))).strip()
    if not summary:
        summary = f"规则结果汇总评分 {total} 分。"

    out = {
        "available": True,
        "reason": None,
        "total": total,
        "tier": tier_of(total),
        "summary": summary,
        "segments": out_segments,
        "caps_applied": caps_applied,
        "disclaimer": DISCLAIMER,
        "advisory_only": True,
    }
    if not shape_ok:
        # 模型字段类型/形状异常：受控降级为仅分数，标 incomplete，不抛、不抹规则结果
        out = degrade_to_score_only(out)
        out["incomplete"] = True
        out["reason"] = "incomplete_model_output"
    return out


def naming_complete(final: dict[str, Any], items: list[dict[str, Any]],
                    include_missing_clauses: bool = False) -> bool:
    """评语点名完整性校验（P1-4 结构化优先）：模型在 segments[].named_items
    字段逐段列报非通过条目 id——按字段核对（漏列=不完整）；字段未提供时
    回退自由文本字符串匹配（旧口径）。不完整 → 降级为仅展示分数（第五节.c).

    include_missing_clauses（扣分切闸 §四）：mc 注记计入点名义务——切闸
    开启时 mc 条目已进评分输入；默认 False=过渡期口径。"""
    reported = _named_items_from_segments(final)
    blob = final.get("summary") or ""
    for s in final.get("segments") or []:
        blob += str(s.get("comment") or "")
    for it in items:
        if it.get("status") in (STATUS_PASS, STATUS_NA):
            continue
        if it.get("tag_source") == "missing_clause" and not include_missing_clauses:
            continue
        iid = str(it.get("id") or "")
        if reported is not None:
            if iid and iid not in reported:
                return False
            continue
        name = str(it.get("name") or "")
        if name and name not in blob:
            return False
    return True


def _named_items_from_segments(final: dict[str, Any]) -> Optional[set[str]]:
    """收集模型 named_items 字段（P1-4 结构化点名）。任一段提供该字段即
    视为结构化模式（返回并集，可能为空集=模型自报无条目）；全部缺失=
    None（旧口径回退）。"""
    reported: set[str] = set()
    seen = False
    for s in final.get("segments") or []:
        if isinstance(s, dict) and "named_items" in s:
            seen = True
            v = s.get("named_items")
            if isinstance(v, list):
                reported.update(str(x) for x in v if x)
    return reported if seen else None


def degrade_to_score_only(final: dict[str, Any]) -> dict[str, Any]:
    """Drop comments/summary, keep numbers + disclaimer (repeat forbidden hit)."""
    out = dict(final)
    for s in out.get("segments") or []:
        if isinstance(s, dict):
            s["comment"] = ""
            # P2-3：bias 双向对照同为 LLM 文本，禁语重复触发降级时一并清空
            s["bias_direction"] = None
            s["bias_impact_a"] = ""
            s["bias_impact_b"] = ""
    out["summary"] = f"规则结果汇总评分 {out.get('total', 0)} 分。"
    out["degraded"] = True
    return out


def unavailable(reason: str) -> dict[str, Any]:
    """Explicit unavailable payload — UI must show 未开通, never fake numbers."""
    return {
        "available": False,
        "reason": reason,
        "total": None,
        "tier": None,
        "summary": "",
        "segments": [],
        "caps_applied": [],
        "disclaimer": DISCLAIMER,
        "advisory_only": True,
    }


# ---------- 兼容 re-export（外部审计二轮 PR-E 分层）：提示词/切块实现在 ----------
# scorecard_prompts.py，既有 import 路径（scorecard.build_* / clip_*）不变。
from app.services.scorecard_prompts import (  # noqa: E402,F401,F811
    MAX_CONTRACT_CHARS,
    _clip_for_scoring,
    build_map_system_prompt,
    build_map_user_prompt,
    build_reduce_user_prompt,
    build_review_chunks,
    build_review_plan,
    coverage_from_plan,
    build_system_prompt,
    build_user_prompt,
    clip_contract_text,
    parse_map_payload,
)

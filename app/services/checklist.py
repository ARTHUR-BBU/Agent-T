"""Rules-first checklist engine driven by YAML configs.

Supports structured rule matching (any_of / all_of / none_of / pattern)
so synonym and paraphrase groups stay deterministic without an LLM.
F-1/F-2 第一批（设计稿 v1.9.2，2026-10-07）：新增预注册匹配器注册表
（YAML 只能引用注册名，禁止动态导入）与 hit_alternatives 逐 occurrence
判定结构（否定上下文 + 对等豁免链 + occurrence 锚定 + 窗口化搜索）。
"""
from __future__ import annotations

import functools
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

import yaml

logger = logging.getLogger(__name__)

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"

STATUS_PASS = "通过"
STATUS_ATTENTION = "需关注"
STATUS_NOT_FOUND = "未找到"
STATUS_NA = "本类不适用"


# ============================================================
# 预注册匹配器注册表（设计稿 v1.9.2 §三④b）
# YAML 只能引用此注册表中预注册的名字（`matcher: procurement_term`），
# 禁止从配置动态导入模块/函数路径；未知名字在 load_checklist 阶段
# fail-fast 报错（错误信息含配置文件/检查项/matcher 名）。
# ============================================================


@dataclass(frozen=True)
class MatchResult:
    """匹配器命中对象（五字段，一次匹配多处复用：状态/quote/hits/全文兜底）。

    blank_flag（可选第六字段，P2 期限锚定新增，默认 False 向后兼容）：
    有实质期限命中但另有独立空白占位条款——通过 + 非阻断旗标（老钱裁定）。
    blank_spans（可选第七字段，卡B层1 codex P2 修复新增，默认空向后兼容）：
    聚合命中伴随的独立空白条款坐标 (start, end, quote) 列表——聚合 hit_type
    （anchored 等）不再吞并独立留白事实，事实侦查层按此恢复空白事实坐标
    （判定本体不变，纯附加信息）。"""

    matched: bool
    start: int | None
    end: int | None
    evidence: str
    hit_type: str
    blank_flag: bool = False
    blank_spans: tuple[tuple[int, int, str], ...] = ()


_MATCHERS: dict[str, Callable[[str], MatchResult]] = {}


def _register_matcher(name: str) -> Callable[[Callable[[str], MatchResult]], Callable[[str], MatchResult]]:
    def deco(fn: Callable[[str], MatchResult]) -> Callable[[str], MatchResult]:
        _MATCHERS[name] = fn
        return fn
    return deco


# ---- procurement_term：采购期限两步判定（金标 v2，原型 v1.9.2 移植） ----
# 词表单一权威 = tools/m65/f12_regex_prototype.py（原型为设计期演示入口，
# 施工后正式测试调用本生产匹配器；两处口径以本文件为准，原型表迁移对齐）
# T1a 词表扩容（老钱终判 P1-1，2026-12-23 意见书）：补等价期限标签——
#   有效期至（数据卷第十八条「有效期至＿年＿月＿日止」）、托管期（能源卷 2.6
#   「能源托管期为：」）、起始日期/完成日期（政采卷「合同履行」填写栏）——
#   四个词均为原文逐字验证过的留白/锚定期限标签，只进标签族不进白名单尾缀表
_PROC_TERM_COMPOUNDS = r"(?:合同期限|履行期限|履行期|交付期限|供货服务期|供货期|服务期|租赁期限|租期|工期|委托期限|有效期至|托管期|起始日期|完成日期)"
_PROC_NUMBER = r"(?:\d+|[零〇一二两三四五六七八九十百千万]+)"
_PROC_BASELINE = (
    _PROC_NUMBER + r"(?:日内|天内|个工作日内)"
    r"[^。，；,;\n\r]{0,20}(?:完成交付|完成送货|完成安装|完成验收|交付|送货|到场|送装|到货)"
)
# label 捕获组（外审 P2 #94 销项②）：锚定窗口从标签本体起算——_HEAD 前缀
# 里的「2026年版」等不得为空白标签背书实质证据
_PROC_LABELED = re.compile(r"(?:^|[。；，,;\n\r])[^。，；,;\n\r]{0,12}(?P<label>" + _PROC_TERM_COMPOUNDS + r")")
_PROC_NAME_SPAN = re.compile(r"[一-龥]{0,4}期限")

# ---- P2 期限实质锚定（老钱裁定 2026-10-08 + 签字 2026-10-09，spec-p2-term-anchoring.md）----
# 窗口：标签命中点起跨换行取至句号/分号，上限 60 字（mandate 日期区间在标签下一行）
_ANCHOR_WINDOW = 60
_ANCHOR_SEP = "。；"  # 窗口终止符（老钱：跨换行取至句号/分号——日期区间常在标签下一行；60 字截断兜底）
# E1 数字时长：含中文数字（老钱裁定原文词表）
_ANCHOR_E1 = re.compile(r"[\d零〇一二两三四五六七八九十百]+(?:年|个月|天|日|个工作日|小时|周)")
# E2 真实数字日期：日期表达含至少一个阿拉伯数字
_ANCHOR_E2 = re.compile(r"\d+\s*(?:年|月|日)")
# E3 起止双锚：自/从…起 与 至/止 同现
_ANCHOR_E3_FROM = re.compile(r"(?:自|从)[^。；\n\r]{0,20}(?:之日)?起")
_ANCHOR_E3_TO = re.compile(r"(?:至|止)")
# 占位证据（出现即 E1–E3 失效，除非另有无占位的 E1）：
# 下划线或连续空白（含全角空格）紧邻时间单位；单空格不算（「在 3 日内支付」不受误伤）
_PLACEHOLDER = re.compile(r"(?:[＿_]|[ 　]{2,})\s*(?:年|月|日|天|时|周)")
# 待定词（X1，仅 E1–E3 全不中时判定）
_PENDING_WORDS = re.compile(r"另行协商|另行约定|协商确定|待定|另行确定|届时(?:另行)?(?:约定|确定|商定)")
# 担保/保函头部排除门（T1a）：标签前 12 字内出现担保/保函/保险/质保/保修类
# 名词 = 该「有效期至/工期」等标签说的是从属担保文件的存续期，
# 不是主合同期限（T1a 加「有效期至」标签时补的防误命中门，防「保函有效期
# 至2027年」把主合同期限洗成通过）
_NON_TERM_HEAD = re.compile(r"保函|担保|保险|质保|保修|保证金|保证")
# 叙述形态排除门（老钱补裁 2026-10-10）：标签后 0 字符间隙紧接「内/期间/中」类
# 后缀 = 时间背景状语（「合同履行期内」「履行期间内」），不是期限条款标题——
# 该 occurrence 不参与四分类（等同无此标签），其后的其他动作日期不得替空白
# 期限栏背书。0 间隙是防误杀关键：「履行期限：…6个月内完成交付」的「：」隔断，
# 不受排除。
_NARRATIVE_SUFFIX = re.compile(r"(?:期间|之内|以内|间内|[内间]|中(?!标|心|期|断|途))")


def _clause_window(text: str, start: int) -> str:
    """标签命中点起的锚定窗口：跨换行取至句号/分号，上限 60 字符。
    起点跳过前导分隔符（_PROC_LABELED 的 _HEAD 含前导「。」等，不跳会空窗）。"""
    i = start
    while i < len(text) and text[i] in _ANCHOR_SEP:
        i += 1
    for j in range(i, min(len(text), i + _ANCHOR_WINDOW + 1)):
        if text[j] in _ANCHOR_SEP:
            return text[i:j]
    return text[i:i + _ANCHOR_WINDOW]


def _classify_label_clause(window: str) -> str:
    """单个标签条款分类：anchored / pending / blank（老钱裁定 §三）。"""
    has_placeholder = bool(_PLACEHOLDER.search(window))
    # E3 起止双锚（无占位证据才成立）
    e3 = (bool(_ANCHOR_E3_FROM.search(window)) and bool(_ANCHOR_E3_TO.search(window))
          and not has_placeholder)
    # E1 数字时长：有占位时仅当存在「不含占位段」的 E1 命中段
    e1 = False
    for m in _ANCHOR_E1.finditer(window):
        seg_start = m.start()
        if not _PLACEHOLDER.search(window[max(0, seg_start - 6):m.end()]):
            e1 = True
            break
    if e1 or (not has_placeholder and _ANCHOR_E2.search(window)) or e3:
        return "anchored"
    if _PENDING_WORDS.search(window):
        return "pending"
    return "blank"
_PROC_NAME_LIST = ("合同期限", "履行期限", "履行期", "交付期限", "供货服务期", "供货期",
                   "服务期", "租赁期限", "租期", "工期", "委托期限")
_CLAUSE_SEPS = "。；，,;\n\r"


def _clause_of(text: str, start: int, end: int) -> str:
    lo = max((text.rfind(ch, 0, start) for ch in _CLAUSE_SEPS), default=-1)
    his = [text.find(ch, end) for ch in _CLAUSE_SEPS]
    his = [h for h in his if h != -1]
    hi = min(his) if his else len(text)
    return text[lo + 1:hi]


# ---- one_sided_penalty：单向违约罚则判定（B2 验收单 §6 技术特有） ----
# 跨文本 existence 判定（正则 unless 窗口做不了的全文 AND/OR）：
#   服务提供方逾期罚则在场 ∧ 付款方对等逾期付款责任不在场 → 命中（one_sided）
# 角色词族（外审 P1 #107：技术服务合同常用委托方/受托方、服务方/客户方，
# 不止甲乙方）；对等责任精确=「逾期付款/支付」的责任——无关责任（如逾期
# 提供资料）不构成对等豁免
_RE_OSP_B = re.compile(
    r"(?:乙方|受托方|服务方|开发方|承包方|供方)[^。\n\r]{0,20}逾期[^。\n\r]{0,25}"
    r"(?:违约金|罚金|按[^。\n\r]{0,8}支付)")
_RE_OSP_A = re.compile(
    r"(?:甲方|委托方|客户方|定作方|需方|发包方)[^。\n\r]{0,25}(?:逾期|迟延)"
    r"[^。\n\r]{0,15}(?:付款|支付)[^。\n\r]{0,10}(?:违约|责任|违约金|罚|赔偿)")


@_register_matcher("one_sided_penalty")
def _match_one_sided_penalty(text: str) -> MatchResult:
    """单向违约罚则（B2 技术服务验收单 §6）：只罚服务方逾期、付款方逾期付款
    无对等责任 → 对等性缺失，需关注；付款方对等责任在场 → 不命中（对等）。"""
    mb = _RE_OSP_B.search(text)
    if not mb or _RE_OSP_A.search(text):
        return MatchResult(False, 0, 0, "", "none")
    quote = text[max(0, mb.start() - 10):mb.end() + 10]
    return MatchResult(True, mb.start(), mb.end(), quote, "one_sided")


@_register_matcher("procurement_term")
def _match_procurement_term(text: str) -> MatchResult:
    """P2 期限四分类（老钱裁定+签字，spec-p2-term-anchoring.md v1.1）：

    逐标签条款分类（anchored/pending/blank）+ 无标签数字链路（存量原样保留，
    汇总视同 anchored），按老钱签字优先级汇总：
      任一 pending → pending（最高优先）；
      任一 anchored/unlabeled_numeric → anchored（blank_flag=另有独立空白条款）；
      仅 blank → blank（未找到+旗标）；
      全无 → none。
    """
    classified: list[tuple[str, int, int, str]] = []  # (分类, start, end, 引句)
    for m in _PROC_LABELED.finditer(text):
        # 叙述形态排除门（老钱补裁）：标签后 0 间隙紧接「内/期间/中」= 时间背景
        # 状语，跳过该 occurrence 继续扫（红线：finditer 逐条扫，排除后不得终止，
        # 否则叙述句在前、真条款在后的合同会新增漏报）
        if _NARRATIVE_SUFFIX.match(text[m.end():m.end() + 4]):
            continue
        # 担保/保函头部排除门（T1a）：标签前 12 字内出现保函/担保/保险/质保类
        # 名词 = 从属担保文件的存续期（「保函有效期至…」「担保有效期自…」），
        # 不得替主合同期限背书，跳过该 occurrence 继续扫
        if _NON_TERM_HEAD.search(text[max(0, m.start("label") - 12):m.start("label")]):
            continue
        # 窗口从标签本体起（外审 P2 #94 销项②：_HEAD 前缀日期不得背书空白标签）
        window = _clause_window(text, m.start("label"))
        cls = _classify_label_clause(window)
        quote = window[:40]
        classified.append((cls, m.start("label"), m.start("label") + len(window), quote))
    has_unlabeled: tuple[int, int, str] | None = None
    for m2 in re.finditer(_PROC_BASELINE, text):
        clause = _clause_of(text, m2.start(), m2.end())
        bad_head = any(not any(name.endswith(w) for w in _PROC_NAME_LIST)
                       for name in _PROC_NAME_SPAN.findall(clause))
        if not bad_head:
            has_unlabeled = (m2.start(), m2.end(), m2.group())
            break
    pending = [c for c in classified if c[0] == "pending"]
    anchored = [c for c in classified if c[0] == "anchored"]
    blanks = [c for c in classified if c[0] == "blank"]
    if pending:
        cls, s, e, q = pending[0]
        return MatchResult(True, s, e, q, "pending")
    if anchored or has_unlabeled:
        blank_spans = tuple((s, e, q) for _c, s, e, q in blanks)
        if anchored:
            _, s, e, q = anchored[0]
            return MatchResult(True, s, e, q, "anchored", blank_flag=bool(blanks),
                               blank_spans=blank_spans)
        # 无标签数字链路：hit_type 保留原身份（存量行为，老钱签字前置条件）；
        # 坐标用链路命中本身（_match 消费要求坐标非空）
        us, ue, uq = has_unlabeled  # type: ignore[misc]
        return MatchResult(True, us, ue, uq, "unlabeled_numeric",
                           blank_flag=bool(blanks), blank_spans=blank_spans)
    if blanks:
        cls, s, e, q = blanks[0]
        return MatchResult(True, s, e, q, "blank")
    return MatchResult(False, None, None, "", "none")


# ---- hit_alternatives：逐 occurrence 判定（breach 对等豁免门，金标 v2） ----
# 单一权威表在 YAML hit_alternatives 三元组；编译产物缓存于模块级 lru_cache
@functools.lru_cache(maxsize=32)
def _compile_hit_alts(key: tuple[tuple[str, str, bool], ...]
                      ) -> tuple[re.Pattern[str], list[bool], re.Pattern[str]]:
    """从 (pattern, start_token, neg_sensitive) 三元组编译：
    主命中正则（逐 alt 捕获组，neg 敏感 alt 焊否定前缀兜底 lookbehind）、
    否定敏感旗标表、禁行起点表。"""
    hit_alts: list[str] = []
    neg_flags: list[bool] = []
    starts: list[str] = []
    for pat, start_token, neg_sensitive in key:
        neg_flags.append(neg_sensitive)
        starts.append(start_token)
        # 否定判定单一权威=运行期 _contextual_negated（懂双重否定「不得不」不构成
        # 保护）；此处不得再焊编译期否定 lookbehind——它不认双重否定，会把该触发
        # 的命中整段吞掉（hit=None 连运行期判定的机会都没有）
        hit_alts.append(f"({pat})")
    # 旗标与旧 any_of 编译对齐（IGNORECASE|DOTALL）——默认行为不变红线：
    # 差一个 DOTALL，`免除.{0,8}违约` 的跨句命中（four_risk「完全免除。\n三、违约约定」）
    # 就会消失，breach 被 pass 词表接走 → 漏报回退
    hit_re = re.compile("|".join(hit_alts), flags=re.IGNORECASE | re.DOTALL)
    start_re = re.compile(r"(?:" + "|".join(dict.fromkeys(starts)) + r")",
                          flags=re.IGNORECASE)
    return hit_re, neg_flags, start_re


def _contextual_negated(text: str, start: int) -> bool:
    """occurrence 前方 6 字符否定判定：不|未 + 连接字符（能可予应急再得当为会）
    或 并未/不视为；双重否定（不得不…）不构成否定。"""
    prefix = text[max(0, start - 6):start]
    if re.search(r"(?:不|未)[能可予应急再得当为会]*$", prefix):
        return False if re.search(r"(?:不|未)[能可予应急再得当为]*(?:不|未)[能可予应急再得当为]*$", prefix) else True
    return prefix.endswith(("并未", "不视为"))


def _first_unprotected_hit_alt(text: str, rule: dict[str, Any]) -> Optional[dict[str, Any]]:
    """hit_alternatives 逐 occurrence 判定（对等豁免门）：
    否定上下文（仅 neg_sensitive）→ 对等豁免链（量词→禁行→免责事由→禁行→命中，
    链必须覆盖本次命中区间=occurrence 锚定；同句硬边界=。\n\r；分号不断链）；
    豁免搜索窗口化 unless_window（默认 320）。返回首个无保护命中或 None。"""
    alts = tuple((a.get("pattern") or "", a.get("start_token") or "",
                  bool(a.get("neg_sensitive"))) for a in rule.get("hit_alternatives") or [])
    if not alts:
        return None
    hit_re, neg_flags, start_re = _compile_hit_alts(alts)
    chain = re.compile(
        r"(?:任何一方|双方均?|各自|彼此|遇有不可抗力的一方)"
        + r"(?:(?!" + start_re.pattern + r")[^。\n\r]){0,150}"
        + r"(?:不可抗力|情势变更|政府行为|自然灾害|疫情)"
        + r"(?:(?!" + start_re.pattern + r")[^。\n\r]){0,80}"
        + r"(?:" + "|".join(f"({a.get('pattern') or ''})" for a in rule.get("hit_alternatives") or []) + r")",
        flags=re.IGNORECASE | re.DOTALL)
    window = int(rule.get("unless_window") or 320)
    for m in hit_re.finditer(text):
        s, e = m.span()
        alt_idx = (m.lastindex or 1) - 1
        if neg_flags[alt_idx] and _contextual_negated(text, s):
            continue
        w0 = max(0, s - window - 20)
        w1 = min(len(text), e + window + 20)
        # finditer 带 pos/endpos 时 match.span() 已是全文绝对索引，
        # 不得再叠 w0（叠了=窗口化一深就永不锚定，豁免门整体失效）
        anchored = any(mm.start() <= s and mm.end() >= e
                       for mm in chain.finditer(text, w0, w1))
        # unless 显式保护（文本级，如「免责事由但迟延履行…不免除」的句内否定变体）
        lo, hi = max(0, s - int(rule.get("unless_window") or 60)), min(len(text), e + 20)
        if rule.get("unless") and _negative_evidence(text[lo:hi], rule):
            continue
        if not anchored:
            return {"start": s, "end": e, "text": m.group(0),
                    "pattern": "hit_alternatives", "hit_type": "unprotected"}
    return None


def _run_matcher(text: str, rule: dict[str, Any]) -> MatchResult:
    """按规则引用的注册名执行匹配器；未知名字 fail-closed 抛错
    （load_checklist 校验链已在配置加载阶段拦截，此处为直调防御路径）。"""
    name = str(rule["matcher"])
    fn = _MATCHERS.get(name)
    if fn is None:
        raise ValueError(f"未知匹配器 matcher={name!r}（可用：{sorted(_MATCHERS)}）")
    return fn(text)


def list_categories(include_hidden: bool = False) -> list[dict[str, Any]]:
    cats = []
    for path in sorted(CONFIG_DIR.glob("checklist_*.yaml")):
        data = _load_yaml(path)
        expected_id = path.stem.removeprefix("checklist_")
        category_id = data.get("category", expected_id)
        if (not isinstance(category_id, str) or category_id != expected_id
                or not re.fullmatch(r"[a-z0-9_]+", category_id)):
            raise ValueError(f"invalid checklist category in {path}")
        # 功能开关（B2 v1.1.1 外审复批）：hidden 品类对用户不可见——
        # 「先盖好房子再开门」，半成品不接真实合同；引擎测试入口照常
        # （load_checklist 不受影响）。B2-2 金标锁定后移除 hidden 开放。
        if data.get("hidden") and not include_hidden:
            continue
        cats.append(
            {
                "id": category_id,
                "label": data.get("label", path.stem),
                # 阶段 1.3：立场元数据透传（前端 segmented 数据源；缺失时
                # 上层 stance.get_stances 会回默认，这里原样透出）
                "stances": data.get("stances") or {},
            }
        )
    return cats


def load_checklist(category: str) -> dict[str, Any]:
    path = CONFIG_DIR / f"checklist_{category}.yaml"
    if not path.exists():
        # fallback to procurement（老钱预审金标附警告：静默兜底是「服务合同按
        # 采购硬审」事故的结构性温床——保留兼容但必须留痕，上游 precheck
        # 生效路径上未知品类已显式走 category_confirm，不再落到这里）
        logger.warning("checklist fallback: unknown category=%s -> procurement", category)
        path = CONFIG_DIR / "checklist_procurement.yaml"
        if not path.exists():
            raise FileNotFoundError(f"No checklist config for category={category}")
    cfg = _load_yaml(path)
    # 读时校验与启动/CI 同源（外部审计二轮 PR-D 合一）：完整品类校验
    _validate_category_config(category, cfg)
    _validate_matchers(path, cfg)
    return cfg


def _validate_matchers(path: Path, cfg: dict[str, Any]) -> None:
    """matcher 引用校验（设计稿 v1.9.2：未知匹配器必须在加载配置阶段
    明确报错，错误信息含配置文件/检查项/matcher 名；禁止静默不匹配）。"""
    bad: list[str] = []
    for item in cfg.get("items", []):
        iid = str(item.get("id") or "?")
        for phase in ("need_attention", "pass"):
            for n, rule in enumerate((item.get("rules") or {}).get(phase) or []):
                if isinstance(rule, dict) and "matcher" in rule and rule["matcher"] not in _MATCHERS:
                    bad.append(f"{path}/{iid}#{phase}[{n}] matcher={rule['matcher']!r}")
                # require_hit_type 必须是非空字符串列表（P2 期限锚定；写错类型
                # 会让过滤静默失明——匹配上了却被当不合格丢弃）
                if isinstance(rule, dict) and "require_hit_type" in rule:
                    rht = rule["require_hit_type"]
                    if not (isinstance(rht, list) and rht
                            and all(isinstance(x, str) for x in rht)):
                        bad.append(f"{path}/{iid}#{phase}[{n}] require_hit_type "
                                   f"必须为非空字符串列表")
                # hit_alternatives 三元组缺一不可（fail-closed：缺 start_token
                # 会让豁免链禁行段失明；缺 neg_sensitive 会让否定判定口径漂移）
                if isinstance(rule, dict) and "hit_alternatives" in rule:
                    for k, alt in enumerate(rule.get("hit_alternatives") or []):
                        if not (alt.get("pattern") and alt.get("start_token")
                                and isinstance(alt.get("neg_sensitive"), bool)):
                            bad.append(f"{path}/{iid}#{phase}[{n}].hit_alternatives[{k}] "
                                       f"缺 pattern/start_token/neg_sensitive 之一")
                # blank_flag_pattern 必须是合法正则（A2 空壳保密标签：写错正则若
                # 静默失效，「栏目留白」旗标就永远不亮——用户看不到该知道的空白）
                if isinstance(rule, dict) and "blank_flag_pattern" in rule:
                    bfp = rule["blank_flag_pattern"]
                    if not isinstance(bfp, str) or not bfp:
                        bad.append(f"{path}/{iid}#{phase}[{n}] blank_flag_pattern "
                                   f"必须为非空正则字符串")
                    else:
                        try:
                            re.compile(bfp)
                        except re.error:
                            bad.append(f"{path}/{iid}#{phase}[{n}] blank_flag_pattern "
                                       f"非法正则: {bfp!r}")
    if bad:
        raise ValueError(
            "配置错误（fail-closed）：匹配器/hit_alternatives 三元组结构非法\n" + "\n".join(bad))


def _signal_gate_problems(category: str, item_id: str, gate: Any) -> list[str]:
    """signal_gate 配置校验（租赁保密回填特化二，Codex P1 fail-closed 方向）：

    未配置 signal_gate 的既有 item 保持原行为不变（代码路径天然隔离）；
    **已配置但词族为空、格式非法或正则无法编译的，load/启动/CI 必报错**——
    靠信号门防封顶冤案的检查项，配置坏了还静默放行 = 门失效。"""
    where = f"{category}/{item_id} signal_gate"
    if not isinstance(gate, dict):
        return [f"{where} 必须为 patterns/na_note 结构，实际 {type(gate).__name__}"]
    patterns = gate.get("patterns")
    if not isinstance(patterns, list) or not patterns:
        return [f"{where}.patterns 必须为非空词族列表"]
    out: list[str] = []
    for k, pat in enumerate(patterns):
        if not isinstance(pat, str) or not pat:
            out.append(f"{where}.patterns[{k}] 必须为非空字符串")
            continue
        try:
            re.compile(pat, flags=re.IGNORECASE | re.DOTALL)
        except re.error as exc:
            out.append(f"{where}.patterns[{k}] 非法正则 {pat!r}: {exc}")
    if "na_note" in gate and not isinstance(gate["na_note"], str):
        out.append(f"{where}.na_note 必须为字符串")
    return out


def _signal_present(text: str, gate: dict[str, Any]) -> bool:
    """signal_gate 词族任一命中即有信号（词族非空+可编译已由 load 期校验
    保证，此处不再兜底吞错——坏配置到达运行期即抛，绝不静默判 na）。"""
    return any(_match(text, pat) for pat in gate.get("patterns") or [])


def _validate_segment_mapping(cfg: dict[str, Any], category: str) -> None:
    """配置校验（遗留项⑤ + 老钱 L-1 加严 + 小智娘 P2-2）：声明了 scorecard 块时——

    1. 分段 key 不得重复（重复分段 postprocess 会把 total 相加出 >100 的荒谬分）；
    2. 每个 item 必须有 segment 且指向存在的分段 key——缺失、None、0、"" 等
       falsy 值同责 fail-fast（静默退出评分会让扣分下限/封顶/补点名全部漏掉该项）。

    没有 scorecard 块的旧品类配置跳过校验（评分未开通是合法态）。
    """
    segments = (cfg.get("scorecard") or {}).get("segments") or []
    if not segments:
        return
    keys = [str(s.get("key")) for s in segments if s.get("key")]
    dupes = sorted({k for k in keys if keys.count(k) > 1})
    if dupes:
        raise ValueError(f"品类 {category} 配置错误：评分卡分段 key 重复 {dupes}（重复分段会导致总分异常）")
    valid = sorted(set(keys))
    bad = sorted(
        {
            repr(i.get("segment"))
            for i in cfg.get("items", [])
            # 缺失/None/falsy（0、false、""）同责：静默退出评分是漏封顶通道（老钱 L-1）；
            # 数字 key 保留 str 强转语义（YAML 两侧一致归一，小智娘测试钉死）
            if i.get("segment") is None or str(i.get("segment")) not in valid
        }
    )
    if bad:
        raise ValueError(
            f"品类 {category} 配置错误：item.segment 缺失或引用了不存在的评分卡分段 {bad}（可用分段：{valid}）"
        )


def run_checklist(text: str, category: str = "procurement", *,
                  configuration: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = configuration if configuration is not None else load_checklist(category)
    items_out: list[dict[str, Any]] = []
    for item in cfg.get("items", []):
        if item.get("enabled", True) is not False:
            items_out.append(_eval_item(text, item))
    # P2-2 缺失条款专章（老钱签认 2026-12-22）：必备条款缺失性检查，未命中
    # 出项（severity 随签认口径）、命中记 debug 覆盖账（不进正册）。懒导入防
    # 循环（missing_clauses 复用本模块检索原语）。
    ledger: list[dict[str, Any]] = []
    if cfg.get("missing_clauses"):
        from app.services.missing_clauses import run_missing_clauses
        mc_items, ledger = run_missing_clauses(text, cfg)
        from app.services.evidence import attach_evidence_to_item
        for it in mc_items:
            q = it.get("quote")
            # P1-N01 整改：证据坐标与判断同源——引擎已带 evidence_start/end，
            # 下游禁止 text.find 重定位（同名前安全词会把用户带到假位置）
            if not q or "evidence_start" not in it:
                continue
            pos, end = it["evidence_start"], it["evidence_end"]
            # mc 红线触发原文同样挂宽窗三件套（凡有 quote 必带 quote_context/quote_hit）
            it.update(_quote_context_fields(text, {"start": pos, "end": end}))
            # A11 整改：挂正式证据票据（坐标直传）——下游归一化/报告按坐标
            # 走 verified，不再按 quote 首现重定位（重复前缀会回跳错误位置）
            attach_evidence_to_item(it, text=text, parse_source="rules")
        items_out.extend(mc_items)
    return {
        "category": cfg.get("category", category),
        "category_label": cfg.get("label", category),
        "policies": cfg.get("policies", []),
        "items": items_out,
        "missing_clause_ledger": ledger,
        # 语义闸审计计数（宁放行勿误杀——low_conf 放行决策必须留痕可复盘）
        "semantic_gate_ledger": [
            {"id": i["id"], "verdict": i.get("semantic_gate"),
             "evidence": i.get("hits") or []}
            for i in items_out if i.get("semantic_gate")
        ],
    }


def validate_checklist_configs() -> None:
    """启动/CI 校验（外部审计批2-④；二轮 PR-D 合一）：全部品类走同一套
    完整校验（segment 映射 + 规则正则 + item id，即 _validate_category_config）
    ——不再「load 时查一半、启动时查另一半」。配置坏了宁可起不来，
    也不要悄悄降级漏审。"""
    problems: list[str] = []
    # include_hidden=True（外审 P2 #107）：hidden 品类同样必须过启动校验——
    # 否则坏正则/重复 id 会潜伏到品类开放那天才爆
    for cat_info in list_categories(include_hidden=True):
        category = cat_info["id"]
        cfg = _load_yaml(CONFIG_DIR / f"checklist_{category}.yaml")
        try:
            _validate_category_config(category, cfg)
        except ValueError as exc:
            problems.append(str(exc))
    if problems:
        raise ValueError(
            "checklist 配置校验失败（fail-closed）：\n- " + "\n- ".join(problems)
        )


def _contains_hardline(value: Any) -> bool:
    if isinstance(value, dict):
        return str(value.get("class") or "").strip().lower() == "hardline" or any(
            _contains_hardline(child) for child in value.values()
        )
    return isinstance(value, list) and any(_contains_hardline(child) for child in value)


def _validate_category_config(category: str, cfg: dict[str, Any]) -> None:
    """单品类完整校验（外部审计二轮 PR-D 合一入口）：

    1. item id 非空且不重复；2. 规则正则全部可编译（含 unless/none_of）；
    3. segment 映射（_validate_segment_mapping：分段 key 不重复、item.segment
    指向存在分段）。load_checklist 读时与 validate_checklist_configs
    启动/CI 同源，规则写坏在任何入口都 fail-closed。"""
    problems: list[str] = []
    seen_ids: set[str] = set()
    disabled_segments: set[str] = set()
    enabled_segments: set[str] = set()
    for item in cfg.get("items", []):
        iid = str(item.get("id") or "")
        enabled = item.get("enabled", True)
        if not isinstance(enabled, bool):
            problems.append(f"{category}/{iid}: enabled 必须为布尔值")
        elif not enabled:
            if _contains_hardline(item):
                problems.append(f"{category}/{iid}: 硬性规则不能停用")
            disabled_segments.add(str(item.get("segment") or ""))
        elif not item.get("na") and not item.get("signal_gate"):
            enabled_segments.add(str(item.get("segment") or ""))
        if not iid:
            problems.append(f"{category}: 存在无 id 的 item")
            continue
        if iid in seen_ids:
            problems.append(f"{category}: item id 重复 {iid}")
        seen_ids.add(iid)
        if "signal_gate" in item:
            problems.extend(_signal_gate_problems(category, iid, item["signal_gate"]))
        if "existence_fallback" in item:
            problems.extend(_existence_fallback_problems(category, iid, item["existence_fallback"]))
        for phase in ("need_attention", "pass"):
            for rule in (item.get("rules") or {}).get(phase) or []:
                problems.extend(_regex_problems(category, iid, rule))
    if (cfg.get("scorecard") or {}).get("segments"):
        empty_segments = (disabled_segments - enabled_segments) - {""}
        if empty_segments:
            problems.append(f"{category}: 评分分段必须保留至少一项始终参与检查的项目 {sorted(empty_segments)}")
    if problems:
        raise ValueError("\n".join(problems))
    if "missing_clauses" in cfg:
        problems.extend(_missing_clause_problems(category, cfg["missing_clauses"],
                                                 rule_ids=seen_ids))
        problems.extend(_missing_clause_segment_problems(category, cfg["missing_clauses"], cfg))
        if problems:
            raise ValueError("\n".join(problems))
    _validate_segment_mapping(cfg, category)
    _validate_rule_classes(category, cfg)


def _missing_clause_problems(category: str, specs: Any, rule_ids: Optional[set[str]] = None) -> list[str]:
    """missing_clauses fail-closed 校验（P2-2，与 signal_gate 同制度）：
    结构/枚举/keywords 纪律/condition 注册名核对 + codex P2-05 整改
    （非法元素、畸形 A+B、跨集合 ID 冲突在加载期拒绝）。"""
    from app.services.missing_clauses import _CONDITION_PREDICATES, _mc_hit_forbidden
    problems: list[str] = []
    if not isinstance(specs, list) or not specs:
        return [f"{category}: missing_clauses 必须为非空数组"]
    seen: set[str] = set()
    for spec in specs:
        if not isinstance(spec, dict):
            problems.append(f"{category}: missing_clauses 含非对象条目")
            continue
        # P2-05 复验整改：先验原始类型再清理——str 强转会掩盖 name:123 类错误
        raw_id = spec.get("id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            problems.append(f"{category}: missing_clauses 存在无 id/非字符串/空白 id 条目")
            continue
        mc_id = raw_id
        if mc_id in seen:
            problems.append(f"{category}/{mc_id}: missing_clauses id 重复")
        seen.add(mc_id)
        if rule_ids and mc_id in rule_ids:
            problems.append(f"{category}/{mc_id}: mc id 与普通规则 id 冲突（同 id 后写覆盖先写）")
        raw_name = spec.get("name")
        if not isinstance(raw_name, str) or not raw_name.strip():
            problems.append(f"{category}/{mc_id}: name 必须为非空字符串")
        if str(spec.get("severity") or "") not in ("需关注", "红线"):
            problems.append(f"{category}/{mc_id}: severity 必须为 需关注|红线")
        keywords = spec.get("keywords")
        if not isinstance(keywords, list) or not keywords:
            problems.append(f"{category}/{mc_id}: keywords 必须为非空字符串数组")
            continue
        valid_ands: list[list[str]] = []
        for k in keywords:
            if not isinstance(k, str) or not k.strip():
                problems.append(f"{category}/{mc_id}: keywords 含空/非字符串元素")
                continue
            if "+" in k:
                # B02 整改：raw 拆分逐成员校验——空白/填充成员（「A+ +B」）
                # 与前后导 +、连续 ++ 一律拒绝（空成员是配置错误不是宽容对象）
                raw_parts = k.split("+")
                if (k.startswith("+") or k.endswith("+") or "++" in k
                        or any(not pr.strip() or pr != pr.strip() for pr in raw_parts)):
                    problems.append(f"{category}/{mc_id}: A+B 组合 {k!r} 含空/含空白成员（拒绝）")
                    continue
                parts = [p.strip() for p in raw_parts if p.strip()]
                if len(parts) < 2 or len(set(parts)) != len(parts):
                    problems.append(
                        f"{category}/{mc_id}: A+B 组合 {k!r} 非法（须 ≥2 个互不相同的非空组成词）")
                else:
                    valid_ands.append(parts)
                continue
            if len(k.strip()) < 4:
                continue  # 辅助词单独不构成主匹配
        has_phrase = any(
            isinstance(k, str) and "+" not in k and len(k.strip()) >= 4 for k in keywords)
        if not has_phrase and not valid_ands:
            problems.append(f"{category}/{mc_id}: keywords 至少一个 ≥4 字主短语或合法 A+B 组合"
                            "（裸泛词会把真缺失误判已写，老钱签认②）")
        condition = spec.get("condition")
        if condition is not None:
            name = str(condition)
            if name not in _CONDITION_PREDICATES:
                problems.append(f"{category}/{mc_id}: condition 判据 {name!r} 未注册（签认前不得启用）")
        # mc 复核兜底词表（老钱 mc 复核通道签认 2026-12-24）：可选位，留空
        # =复核走次通道诚实 maintained；有则验结构（keywords 非空数组+成员
        # ≥4 字主短语或合法 A+B，裸泛词拒绝——同 mc keywords 纪律防「洗真
        # 缺失」反向事故，词表内容老钱底稿工程照录禁增删）
        mc_fb = spec.get("existence_fallback")
        if mc_fb is not None:
            if not isinstance(mc_fb, dict):
                problems.append(f"{category}/{mc_id}: existence_fallback 必须为对象（keywords）")
            else:
                fb_kws = mc_fb.get("keywords")
                # bare 档校验独立于 keywords 分支（#222 codex P2 修复：bare
                # 单词表也必须全量过检——此前嵌在 keywords 非空分支下，
                # bare-only 配置的非法成员/禁收词全部漏检）。老钦定 2026-12-24：
                # 法理分类标记的同位词清单（签认裸收待遇，豁免字数纪律——
                # 证据能力与字数无关）。
                bare_kws = mc_fb.get("bare")
                if bare_kws is not None:
                    if not isinstance(bare_kws, list) or not bare_kws:
                        problems.append(
                            f"{category}/{mc_id}: existence_fallback.bare 必须为非空数组（老钱标记同位词）")
                    else:
                        for bw in bare_kws:
                            if not isinstance(bw, str) or not bw.strip():
                                problems.append(
                                    f"{category}/{mc_id}: existence_fallback.bare 含空/非字符串成员: {bw!r}")
                            elif isinstance(bw, str) and _mc_hit_forbidden(bw.strip()):
                                problems.append(
                                    f"{category}/{mc_id}: existence_fallback.bare 含禁收词（定金前缀/保证金裸词，老钱红线）: {bw!r}")
                has_bare = isinstance(bare_kws, list) and bool(bare_kws)
                if not isinstance(fb_kws, list) or not fb_kws:
                    # bare 档单词表合法（老钱标记同位词裸收，2026-12-24）
                    if not has_bare:
                        problems.append(f"{category}/{mc_id}: existence_fallback.keywords 必须为非空数组（或配 bare 同位词清单）")
                else:
                    # 长度纪律对齐 _keyword_hit 主辅双轨语义（只对 keywords 里
                    # 无分类标记的工程词生效——bare 清单词=老钱标记同位词豁免；
                    # <4 字裸词须与 ≥4 字主短语同表（辅轨共现），纯短词表=拒）
                    has_main_phrase = any(
                        isinstance(k, str) and "+" not in k and len(k.strip()) >= 4
                        for k in fb_kws)
                    for kw in fb_kws:
                        if not isinstance(kw, str) or not kw.strip():
                            problems.append(
                                f"{category}/{mc_id}: existence_fallback.keywords 含空/非字符串成员: {kw!r}")
                        elif ("+" not in kw and len(kw.strip()) < 4
                              and not has_main_phrase):
                            problems.append(
                                f"{category}/{mc_id}: existence_fallback.keywords 短词（<4 字）必须与 ≥4 字主短语同表（辅轨共现语义）: {kw!r}")
                        # 引擎侧禁令双保险之加载层（老钱红线）：定金词首前缀/
                        # 保证金裸词在配置加载期即拒绝——词表扩容禁令自动生效
                        # 不靠人记（与复核引擎 objection_recheck 同源共用
                        # missing_clauses._mc_hit_forbidden）
                        elif isinstance(kw, str) and _mc_hit_forbidden(kw.strip()):
                            problems.append(
                                f"{category}/{mc_id}: existence_fallback.keywords 含禁收词（定金前缀/保证金裸词，老钱红线）: {kw!r}")
    return problems


def _missing_clause_segment_problems(category: str, specs: Any, cfg: dict) -> list[str]:
    """mc segment 归属校验（老钱 38 条映射底稿 2026-12-22）：每条必须带
    segment 且落在本品类评分卡段位枚举内——归属是法务语义判断，段位枚举
    外的落点=扣分切闸后错段扣分，加载期即拦。"""
    segments = {str(s.get("key")) for s in (cfg.get("scorecard") or {}).get("segments") or []
                if isinstance(s, dict) and s.get("key")}
    problems: list[str] = []
    if not segments:
        return [f"{category}: scorecard segments 缺失，无法核对 mc segment 归属"]
    if not isinstance(specs, list):
        return problems
    for spec in specs:
        if not isinstance(spec, dict):
            continue
        mc_id = str(spec.get("id") or "")
        seg = spec.get("segment")
        if seg is None:
            problems.append(f"{category}/{mc_id}: 缺 segment 归属（老钱映射底稿）")
        elif str(seg) not in segments:
            problems.append(f"{category}/{mc_id}: segment {seg!r} 不在本品类段位枚举 {sorted(segments)}")
    return problems


def _existence_fallback_problems(category: str, iid: str, spec: Any) -> list[str]:
    """existence_fallback 字段 fail-closed 校验（P0-1）：结构/类型/规模坏
    一律加载即报错——坏词表静默失效=兜底形同虚设（与 signal_gate 同制度）。"""
    problems: list[str] = []
    if not isinstance(spec, dict):
        return [f"{category}/{iid}: existence_fallback 必须为对象（keywords/note）"]
    keywords = spec.get("keywords")
    if not isinstance(keywords, list) or not keywords:
        return [f"{category}/{iid}: existence_fallback.keywords 必须为非空字符串数组"]
    if len(keywords) > 32:
        problems.append(f"{category}/{iid}: existence_fallback.keywords 超上限（≤32）")
    for kw in keywords:
        token = str(kw or "").strip()
        if not token:
            problems.append(f"{category}/{iid}: existence_fallback.keywords 含空关键词")
        elif len(token) > 64:
            problems.append(f"{category}/{iid}: existence_fallback 关键词超长（>64）: {token[:20]}…")
    note = spec.get("note")
    if note is not None and (not isinstance(note, str) or len(note) > 200):
        problems.append(f"{category}/{iid}: existence_fallback.note 必须为 ≤200 字符字符串")
    return problems


def _validate_rule_classes(category: str, cfg: dict[str, Any]) -> None:
    """三分法 class 校验（外审批 2，老钱裁定书第六节红线）：

    显式标注的 class 只允许 hardline/existence/heuristic；拼错（如 hardlin）
    **启动/加载即失败**，绝不静默回落 heuristic——那是「铁律线被拼错成启发式、
    AI 获得异议资格」的制度性漏洞。未标注仍是合法默认 heuristic（裁定书口径）。"""
    bad: list[str] = []

    def _check(owner: str, raw: Any) -> None:
        if raw is None:
            return
        val = str(raw).strip().lower()
        if val not in _VALID_RULE_CLASSES:
            bad.append(f"{category}/{owner}: class={raw!r} 非法（允许：{sorted(_VALID_RULE_CLASSES)}）")

    for item in cfg.get("items", []):
        iid = str(item.get("id") or "?")
        _check(f"{iid}(item)", item.get("class"))
        for phase in ("need_attention", "pass"):
            for n, rule in enumerate((item.get("rules") or {}).get(phase) or []):
                _check(f"{iid}#{phase}[{n}]", rule.get("class") if isinstance(rule, dict) else None)
    if bad:
        raise ValueError("品类 class 配置错误（fail-closed，修订须走裁定书第六节通道）：\n" + "\n".join(bad))


def _regex_problems(category: str, item_id: str, rule: dict[str, Any]) -> list[str]:
    """收集单条规则里所有正则的编译错误（含 unless/none_of 子规则）。"""
    out: list[str] = []
    specs: list[tuple[str, Any]] = [
        ("pattern", rule.get("pattern")),
        ("any_of", rule.get("any_of")),
        ("all_of", rule.get("all_of")),
        ("unless", rule.get("unless")),
        ("none_of", rule.get("none_of")),
    ]
    for field, spec in specs:
        for pat in _patterns_from_spec(spec):
            try:
                re.compile(pat, flags=re.IGNORECASE | re.DOTALL)
            except re.error as exc:
                out.append(f"{category}/{item_id} rules.{field} 非法正则 {pat!r}: {exc}")
    return out


def _load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"checklist root must be a mapping: {path}")
    return data


_VALID_RULE_CLASSES = {"hardline", "existence", "heuristic"}


def _rule_class(rule: dict[str, Any], item: dict[str, Any]) -> str:
    """三分法类别（路线图宪章，异议层受理分流依据）。
    优先级与裁定书（docs/stage3-class-opinion.md 第三节）对齐：
    命中规则自带 class（规则级）> 簇级 class（经 item 透传）> 默认 heuristic（未标注）。
    「未标注 → 默认 heuristic」是裁定书合法语义，保留；「非法显式值静默回落」
    旧兜底已删（三轮审计 G：与 fail-closed 制度不一致）——非法值由
    load_checklist 校验链拦截，直调防御路径下透传原值，消费端永不送审。"""
    raw = str(rule.get("class") or item.get("class") or "").strip().lower()
    # 未标注（falsy）= 合法默认；非法显式值透传（消费端 _eligible_direction 不送审）
    return raw if raw else "heuristic"


def _eval_item(text: str, item: dict[str, Any]) -> dict[str, Any]:
    base = {
        "id": item["id"],
        "name": item["name"],
        # M3.5 评分卡分段（scorecard.py 按 segment 归项扣分/封顶）
        "segment": item.get("segment", ""),
        "note": "",
        "quote": "",
        "hits": [],
        "category_na": False,
        # P2 期限锚定：空白占位非阻断旗标（未找到分支可覆写为 True）
        "blank_flag": False,
    }

    if item.get("na"):
        return {
            **base,
            "status": STATUS_NA,
            "note": item.get("na_reason", "本类不适用"),
            "category_na": True,
        }

    # signal_gate（租赁保密回填特化二，设计稿 v0.1 §1.2）：item 级信号门——
    # 词族全文零命中 → 直接判「本类不适用」（防封顶冤案：压根没有保密栏目
    # 的合同不该被「未找到」扣分）；有命中 → 走正常四态判定。引擎通用支持
    # （YAML 声明词族，无品类专用分支，将来其他 item 可复用）；未配置
    # signal_gate 的既有 item 完全不进此路径（原行为不变——fail-closed 方向
    # 由 load/启动校验保证：已配置但词族坏 = 加载即报错，不静默放行）。
    gate = item.get("signal_gate")
    if isinstance(gate, dict) and not _signal_present(text, gate):
        return {
            **base,
            "status": STATUS_NA,
            "note": str(gate.get("na_note") or "本类不适用"),
            "category_na": True,
        }

    rules = item.get("rules") or {}
    # 完备型检查项开关（小智娘租赁终验 P2，2026-09-06）：subject 类 unless 是
    # 「命中词附近有没有补全信息」的邻近判定，补全信息（法定代表人/信用代码）
    # 常落在签署页（>60 字外）。开启后，unless 窗口未放行时先查 pass 词表全文——
    # 命中即通过，不再按「未见补全」定需关注（避免 note 与事实相反）。
    pass_fulltext_fallback = bool(item.get("pass_fulltext_fallback"))

    # 1) need_attention first (highest priority)
    # MatchEvidence（外部审计二轮 P1-1）：一次扫描同时定档位与证据坐标，
    # quote/条款归属均从同一 occurrence 派生——旧实现判定与摘句各自重扫，
    # 「风险在第二处、摘句引第一处」的结论-证据错位即源于此
    for n, rule in enumerate(rules.get("need_attention") or []):
        evidence = _first_unprotected_occurrence(text, rule)
        if evidence:
            if pass_fulltext_fallback and _pass_matches(rules, text):
                break  # 补全信息在全文存在：完备型误报，交由 pass 定「通过」
            return {
                **base,
                "status": STATUS_ATTENTION,
                "note": rule.get("note", "需关注"),
                "quote": _quote_from_evidence(text, evidence),
                **_quote_context_fields(text, evidence),
                "hits": _hits_for_rule(text, rule, evidence),
                "evidence_start": evidence["start"],
                "evidence_end": evidence["end"],
                # 阶段 3 异议层地基（阶段 0 P3 承诺）：簇 id + 三分法类别透传
                "rule_id": f"{item['id']}#r{n}",
                "rule_class": _rule_class(rule, item),
            }

    # 2) pass
    for n, rule in enumerate(rules.get("pass") or []):
        evidence = _first_unprotected_occurrence(text, rule)
        if evidence:
            return {
                **base,
                "status": STATUS_PASS,
                "note": rule.get("note", "条款基本可接受"),
                "quote": _quote_from_evidence(text, evidence),
                **_quote_context_fields(text, evidence),
                "hits": _hits_for_rule(text, rule, evidence),
                "evidence_start": evidence["start"],
                "evidence_end": evidence["end"],
                # P2 期限锚定：有实质期限但另有独立空白条款 → 非阻断旗标透传
                "blank_flag": bool(evidence.get("blank_flag")),
                "rule_id": f"{item['id']}#p{n}",
                "rule_class": _rule_class(rule, item),
            }

    # 3) not found / missing
    # 语义（老钱意见书 L-2，2026-09-06）：rules.not_found 块是文档性配置，不参与判定——
    # 「未找到」的真实触发条件是 need_attention 与 pass 词表均未命中。
    # 因此 pass 词表必须足够宽（覆盖合同高频必备词），否则正常合同会被误判
    # 「未找到」并触发 89 封顶；missing_as 决定缺项档位（默认「未找到」，可设「需关注」加严）。
    missing_as = item.get("missing_as", STATUS_NOT_FOUND)
    missing_note = item.get("missing_note", "未在合同中找到相关约定")
    note = missing_note if missing_as == STATUS_ATTENTION else "未在合同中找到相关约定"
    blank_flag = False
    # P2 期限锚定：blank 分类旗标（老钱裁定：空白占位→旗标，note 带引句；
    # regex 纯本地微开销，非「四处复用」红线路径——未找到是独立判定分支）。
    # T1a 注：blank→需关注 的升档走 YAML 侧 need_attention 规则
    # （require_hit_type: [blank]，采购 term 已配； tisvc schedule 金标锁定
    # 维持 blank=未找到+旗标原样，等老钱签认后再解锁），引擎不做全局映射
    for rule in rules.get("pass") or []:
        if "matcher" in rule:
            res = _run_matcher(text, rule)
            if res.matched and res.hit_type == "blank":
                blank_flag = True
                note = (f"检测到期限条款但内容留白，可能为未填写模板（引句："
                        f"{(res.evidence or '')[:40]}）")
                break
        # A2 空壳保密标签（老钱裁定 2026-10-09 + 用户红线）：规则级
        # blank_flag_pattern——判定为未找到且全文命中「栏目存在但内容空白」形态时，
        # 打非阻断旗标提示用户「这一栏是空的」。旗标≠风险警报（不判需关注、
        # 不进封顶口径）；note 固定文案由 YAML blank_flag_note 提供。
        elif "blank_flag_pattern" in rule:
            try:
                if re.search(rule["blank_flag_pattern"], text):
                    blank_flag = True
                    note = str(rule.get("blank_flag_note") or note)
            except re.error:
                pass  # load 期已 fail-closed，此处兜底不旗标
    # P0-1 存在性兜底（盲测整改 PRD，2026-12-21）：词表全未命中、即将判
    # 「未找到」时，若 item 配了 existence_fallback 兜底词表，先全文检索——
    # 命中即升「需关注」交人工复核（命中≠实质存在，只升档不通过，fail-safe）。
    # 仅默认未找到落点触发（missing_as=需关注 的条目行为零变化）；未配置
    # 字段的存量 item 零变化（盲测病灶：违约/解除/签署在原文俱在仍判未找到）。
    if missing_as == STATUS_NOT_FOUND:
        fallback = _existence_fallback_evidence(text, item.get("existence_fallback"))
        # 语义闸 L1（件二 spec v1.0）已并入 _existence_fallback_evidence 枚举：
        # reject（目录/空白占位）只跳过该命中、继续搜后续 occurrence 与关键词
        # （#196 codex P2：拒首个即弃全局会把真证据一并丢弃）；返回的 fallback
        # 必然带 gate 判定（pass/low_conf），low_conf 放行+标记（宁放行勿误杀）
        gate = (fallback or {}).get("gate")
        if fallback is not None:
            note = str((item.get("existence_fallback") or {}).get("note")
                       or f"词表未命中，但全文检索到「{fallback['text']}」，请人工复核该事项是否已有约定")
            if gate and gate["verdict"] == "low_conf":
                note += "（语义闸提示：命中呈标题形态，请重点核对）"
            return {
                **base,
                "status": STATUS_ATTENTION,
                "note": note,
                "quote": _quote_from_evidence(text, fallback),
                **_quote_context_fields(text, fallback),
                "hits": [str(fallback["text"])],
                "evidence_start": fallback["start"],
                "evidence_end": fallback["end"],
                "blank_flag": blank_flag,
                # 语义闸降置信标记（审计计数走 semantic_gate_ledger）
                "semantic_gate": gate["verdict"] if gate else None,
                # rule_id 保持 None：不带具体命中规则（与未找到同口径）；existence
                # 类 + 需关注 + 无 rule_id 仍走 omission 异议资格（受理矩阵不变）
                "rule_id": None,
                "rule_class": _rule_class({}, item),
            }
    return {
        **base,
        "status": missing_as,
        "note": note,
        "quote": "",
        "hits": [],
        "blank_flag": blank_flag,
        # 未找到=「有没有写 X」未命中：item 级类别（existence 判定的落点）
        "rule_id": None,
        "rule_class": _rule_class({}, item),
    }


def _existence_fallback_evidence(
    text: str, spec: Any,
    toc_ranges: Optional[list[tuple[int, int]]] = None,
) -> Optional[dict[str, Any]]:
    """P0-1 存在性兜底检索（盲测整改 PRD，2026-12-21）：item 级
    `existence_fallback: {keywords: [...], note?}`——词表判定全未命中、
    即将落「未找到」前，对全文做一次字面关键词检索；命中即禁止「未找到」，
    升「需关注」交人工复核。命中≠条款实质存在（关键词可能出现在无关句），
    所以只升档不通过——fail-safe 方向。

    语义闸 L1（件二）在枚举内逐 occurrence 应用（#196 codex P2 整改）：
    reject（目录区间/紧邻空白占位）只跳过该命中、继续搜后续 occurrence 与
    关键词，全部被拒才落 None；首个过闸命中连同 gate 判定一并返回
    （dict 多带 "gate" 键），None=未命中或命中全被拒。
    目录行不算证据（P2-1 审计整改：与 _first_unprotected_occurrence 同款
    TOC skip，continue 不 break）；大小写不敏感在原文上匹配（不用 lower()
    切片——İ 等字符 lower 后长度漂移会错位坐标）。"""
    if not isinstance(spec, dict):
        return None
    keywords = spec.get("keywords")
    if not isinstance(keywords, list):
        return None
    from app.services.missing_clauses import _toc_ranges
    from app.services.semantic_gate import gate_fallback_evidence
    if toc_ranges is None:
        toc_ranges = _toc_ranges(text)  # 全文只圈一次，逐 occurrence 复用
    for kw in keywords:
        token = str(kw or "").strip()
        if not token:
            continue
        try:
            pattern = re.compile(re.escape(token), flags=re.IGNORECASE)
        except re.error:
            continue
        for m in pattern.finditer(text):
            if _is_toc_line_occurrence(text, m.start(), m.end()):
                continue
            ev = {"start": m.start(), "end": m.end(), "text": token}
            gate = gate_fallback_evidence(text, ev, toc_ranges=toc_ranges)
            if gate["verdict"] == "reject":
                continue  # 该命中不算，继续搜
            ev["gate"] = gate
            return ev
    return None


_UNLESS_WINDOW = 60


# 目录行排除（盲测整改 P0-3，2026-12-21）：命中所在行是「标题……页码」形态的
# 目录条目时，该 occurrence 不作为证据（目录行不是条款正文——盲测五批实证
# 「目录行当知产/签署证据」）。窄口径=行尾点线（……/.../···）+页码，且行长
# ≤80：普通条款正文不以点线结尾，不受影响。先例=叙述形态排除门（_NARRATIVE_
# SUFFIX）的逐 occurrence skip 模式——调用方必须 continue 而非 break。
_TOC_PAGE_LINE = re.compile(r"(?:\.{2,}|…+|·{2,}|．{2,})\s*\d{1,3}\s*$")


def _is_toc_line_occurrence(text: str, start: int, end: int) -> bool:
    line_start = text.rfind("\n", 0, start) + 1
    nl = text.find("\n", end)
    line_end = len(text) if nl == -1 else nl
    line = text[line_start:line_end]
    if len(line) > 80:
        return False
    return bool(_TOC_PAGE_LINE.search(line))


def _pass_matches(rules: dict[str, Any], text: str) -> bool:
    """pass 词表全文域匹配（供 pass_fulltext_fallback 完备型兜底用）。"""
    for rule in rules.get("pass") or []:
        if _rule_matches(text, rule):
            return True
    return False


def _first_unprotected_occurrence(text: str, rule: dict[str, Any]) -> Optional[dict[str, Any]]:
    """一次命中只产出一份证据（MatchEvidence，外部审计二轮 P1-1）。

    返回首个「邻近无保护」的风险 occurrence：{"start","end","text","pattern"}；
    规则不成立（未命中 / all_of 缺 conjunct / 全部命中受保护 / 非法正则）返回
    None。status、quote、primary_clause 全部从这一份坐标派生——旧行为是
    判定、摘句、命中各自重扫，「结论正确、证据错误」（风险在第二处、摘句
    引第一处）的结构性根因即此。

    unless/none_of 只与命中邻近的局部窗口（±60 字符）内生效（承批2 逐
    occurrence 判定）：无 unless/none_of 的规则任何命中即证据（首个命中，
    与历史行为一致）。all_of 先做全 conjunct 命中前置校验（对齐原
    _rule_matches 的 AND 语义），证据取首个无保护的 conjunct occurrence。
    非法正则视为无命中留痕（外部审计批3：启动校验已保证运行期不可达）。

    F-1/F-2 第一批新增两类规则体（设计稿 v1.9.2）：
    - matcher：预注册匹配器一次匹配返回 MatchResult，状态/证据/引用全部
      从同一份结果派生（四处复用，不重扫）；
    - hit_alternatives：逐 occurrence 判定（否定上下文→对等豁免链锚定），
      evidence 携带 hit_type（unprotected）供引用层区分来源。
    """
    if "matcher" in rule:
        res = _run_matcher(text, rule)
        if not res.matched or res.start is None or res.end is None:
            return None
        # P2 期限锚定：require_hit_type 过滤（缺省=任意 matched，向后兼容）
        require = rule.get("require_hit_type")
        if require and res.hit_type not in require:
            return None
        return {"start": res.start, "end": res.end, "text": res.evidence,
                "pattern": f"matcher:{rule['matcher']}", "hit_type": res.hit_type,
                # 非阻断空白旗标（P2）：pass 分支透传到 item 结果
                "blank_flag": res.blank_flag}
    if "hit_alternatives" in rule:
        return _first_unprotected_hit_alt(text, rule)
    top = {k: rule[k] for k in ("pattern", "any_of", "all_of") if k in rule}
    if "all_of" in rule:
        pats = _patterns_from_spec(top)
        if not pats or not all(_match(text, p) for p in pats):
            return None
    for pattern in _patterns_from_spec(top):
        try:
            matches = re.finditer(pattern, text, flags=re.IGNORECASE | re.DOTALL)
        except re.error:
            logging.getLogger(__name__).warning(
                "Invalid regex treated as no-match in evidence scan: %r", pattern
            )
            continue
        for m in matches:
            if _is_toc_line_occurrence(text, m.start(), m.end()):
                continue  # 目录行不算证据（P0-3）；同一 pattern 后续 occurrence 照常评估
            lo = max(0, m.start() - _UNLESS_WINDOW)
            hi = min(len(text), m.end() + _UNLESS_WINDOW)
            if not _negative_evidence(text[lo:hi], rule):
                return {
                    "start": m.start(),
                    "end": m.end(),
                    "text": m.group(0),
                    "pattern": pattern,
                }
    return None


def _quote_from_evidence(text: str, evidence: dict[str, Any], window: int = 40) -> str:
    """摘句从证据坐标切窗（替代旧 re.search 重扫首处）。"""
    start = max(0, evidence["start"] - window)
    end = min(len(text), evidence["end"] + window)
    snippet = text[start:end].replace("\n", " ").strip()
    if start > 0:
        snippet = "…" + snippet
    if end < len(text):
        snippet = snippet + "…"
    return snippet


def _quote_context_fields(text: str, evidence: dict[str, Any], window: int = 160) -> dict[str, Any]:
    """宽窗上下文+命中段（老板反馈 2026-12-19：40 窗摘句读不懂上下文，要求
    多呈现原文并用加粗/下划线/颜色区分问题部分）。仅展示用附加字段——
    `quote` 仍为 40 窗（Word 报告确定性契约不动）；换行平化为空格是 1:1
    替换不位移偏移量；offset 相对 `quote_context` 串首（含前缀省略号时 +1
    已计入）。前端拿 offset+len 高亮，不用 indexOf 猜。"""
    start = max(0, evidence["start"] - window)
    end = min(len(text), evidence["end"] + window)
    flat = text[start:end].replace("\n", " ")
    hit_flat = text[evidence["start"]:evidence["end"]].replace("\n", " ")
    prefix = "…" if start > 0 else ""
    ctx = prefix + flat + ("…" if end < len(text) else "")
    hit_offset = (evidence["start"] - start)  # 不含前缀的字符偏移
    hit = hit_flat.strip()
    if not hit:
        return {}
    # strip 砍掉的前导空白必须同步前移 offset（审计 P2-1）：锚点类正则
    # （(?:^|[。；，,;\n\r])）命中行首条款时证据段以 \n+缩进开头，不前移
    # 则前端守卫判否 → 静默丢高亮
    hit_offset += len(hit_flat) - len(hit_flat.lstrip())
    # JS String.slice 按 UTF-16 码元计数、Python len 按码点计数——命中前含
    # 非 BMP 字符（emoji 等）时两者错位（codex 机器人评审 P2，守卫只安全
    # 回退不标错）。offset 直接以 UTF-16 码元数给出（含前缀省略号），前端
    # slice 恒精确。
    hit_offset = len((prefix + flat[:hit_offset]).encode("utf-16-le")) // 2
    return {"quote_context": ctx, "quote_hit": hit, "quote_hit_offset": hit_offset}


def _patterns_from_spec(spec: Any) -> list[str]:
    """Normalize a match spec into a list of regex/literal patterns.

    Accepted forms:
      - "pattern"
      - ["p1", "p2"]
      - {"pattern": "..."}
      - {"any_of": [...]}
      - {"all_of": [...]}  (returned as-is for caller; see _rule_matches)
    """
    if spec is None or spec == "":
        return []
    if isinstance(spec, str):
        return [spec]
    if isinstance(spec, list):
        out: list[str] = []
        for item in spec:
            out.extend(_patterns_from_spec(item))
        return out
    if isinstance(spec, dict):
        if "any_of" in spec:
            return _patterns_from_spec(spec["any_of"])
        if "pattern" in spec:
            return _patterns_from_spec(spec["pattern"])
        if "all_of" in spec:
            return _patterns_from_spec(spec["all_of"])
    return []


def _rule_matches(text: str, rule: dict[str, Any]) -> bool:
    """Positive match: matcher / pattern / any_of (OR) / all_of (AND) / hit_alternatives."""
    if "matcher" in rule:
        res = _run_matcher(text, rule)
        if not res.matched:
            return False
        require = rule.get("require_hit_type")
        return not require or res.hit_type in require
    if "hit_alternatives" in rule:
        return _first_unprotected_hit_alt(text, rule) is not None
    if "all_of" in rule:
        pats = _patterns_from_spec(rule["all_of"])
        return bool(pats) and all(_match(text, p) for p in pats)
    if "any_of" in rule:
        pats = _patterns_from_spec(rule["any_of"])
        return any(_match(text, p) for p in pats)
    if "pattern" in rule:
        return _match(text, rule.get("pattern", ""))
    # bare string list not expected at top level
    return False


def _negative_evidence(text: str, rule: dict[str, Any]) -> bool:
    """True if negative evidence blocks the rule (unless / none_of).

    - unless: string | list | {any_of|pattern|all_of} — if it matches, block
    - none_of: list of patterns — if ANY matches, block (same as unless any_of)
    """
    unless = rule.get("unless")
    if unless is not None:
        if isinstance(unless, dict):
            if _rule_matches(text, unless):
                return True
        else:
            for p in _patterns_from_spec(unless):
                if _match(text, p):
                    return True

    none_of = rule.get("none_of")
    if none_of is not None:
        for p in _patterns_from_spec(none_of):
            if _match(text, p):
                return True
    return False


def _match(text: str, pattern: str) -> bool:
    if not pattern:
        return False
    try:
        return re.search(pattern, text, flags=re.IGNORECASE | re.DOTALL) is not None
    except re.error:
        return pattern in text



def _hits_for_rule(text: str, rule: dict[str, Any], evidence: dict[str, Any]) -> list[str]:
    """命中列表：matcher/hit_alternatives 路径复用证据对象（一次匹配多处复用，
    不重扫——外审 v1.9.2「匹配一次，多处复用」）；其余路径维持原提取。"""
    if evidence.get("hit_type"):
        frag = (evidence.get("text") or "")[:40].strip()
        return [f"{frag}({evidence['hit_type']})"] if frag else []
    return _extract_hits_from_rule(text, rule)


def _extract_hits_from_rule(text: str, rule: dict[str, Any]) -> list[str]:
    """Return matched substrings from the contract for positive rule patterns."""
    # matcher / hit_alternatives：复用判定入口的结果（一次匹配多处复用，不重扫）
    if "matcher" in rule:
        res = _run_matcher(text, rule)
        if not res.matched:
            return []
        require = rule.get("require_hit_type")
        if require and res.hit_type not in require:
            return []
        return [f"{res.evidence[:40]}({res.hit_type})"]
    if "hit_alternatives" in rule:
        ev = _first_unprotected_hit_alt(text, rule)
        return ([f"{(ev['text'] or '')[:40]}({ev.get('hit_type', 'unprotected')})"]
                if ev else [])
    candidates: list[str] = []
    if "all_of" in rule:
        candidates = _patterns_from_spec(rule["all_of"])
    elif "any_of" in rule:
        candidates = _patterns_from_spec(rule["any_of"])
    elif "pattern" in rule:
        candidates = [rule.get("pattern", "")]
    hits: list[str] = []
    seen: set[str] = set()
    for pat in candidates:
        if not pat:
            continue
        try:
            for m in re.finditer(pat, text, flags=re.IGNORECASE | re.DOTALL):
                frag = (m.group(0) or "").strip()
                if not frag or frag in seen:
                    continue
                if len(frag) > 40:
                    frag = frag[:40].strip()
                seen.add(frag)
                hits.append(frag)
        except re.error:
            if pat in text and pat not in seen:
                seen.add(pat)
                hits.append(pat)
    hits.sort(key=len, reverse=True)
    return hits




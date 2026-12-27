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
- 条件式红线（condition 判据注册名）：判据触发时升红线并携带**与判断同源**
  的原文坐标（codex 复验 P1-N01 整改：判断与证据定位用同一份坐标，下游
  禁止 text.find 重定位）；缺失性事实只记 reason 不伪造摘句。
  判据签认前不得启用（fail-closed：未注册判据=加载报错）
- keywords 纪律（老钱签认②③+codex P1-01 整改）：≥4 字短语主轨；<4 字辅助
  词只与主短语同段共现（A+B 组成词不充当搭配对象）；"A+B"=各组成词同段
  全现且逐一目录排除

目录识别口径（codex 复验 P1-02 整改）：**先按完整原文行圈定目录范围，
再做条款分段与一切匹配**——分段会把「第一条 返还与销毁（见第二条）...5」
的页码切走，先分段后判目录=目录前半段漏拦。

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

# 条件式红线判据注册表（老钱签认草案 2026-12-22）。
# mode：
#   cooccur       = 同段内正向+反向共现 → 红线（免责型）
#   absent        = 段内正向在场且窗口内反向缺席 → 红线（无但书/无保留型）
#   count_events  = 责任事件句级计数：乙方担责句 ≥3 且甲方担责句 0 → 红线
#   count2_absent = 段内正向 ≥2 处且窗口内反向缺席 → 红线
#
# codex 复验 P1-03 整改口径：反向保护词必须带**业务语义锚**——保密存续的
# 存续安排须修饰保密义务本体，相邻段「合同终止后退还设备」的时间词不得
# 抵消风险；成果归属正向词须带成果语义（「办公桌/设备归受托方所有」不算）。
_CONDITION_PREDICATES: dict[str, Any] = {
    "lease_air_quality_waiver": (
        (r"空气质量|甲醛|隐蔽瑕疵",),
        (r"不承担|免除|概不负责|由.{0,6}自行承担|与.{0,3}无关",),
        "cooccur",
    ),
    "proc_acceptance_deemed": (
        # T1c 红线对位（老钱终判 P2-2）：「视为认可」裸词不再触发——施工卷
        # 「视为认可…变更估价申请」是审批默示认可（保护承包人对抗发包人
        # 怠于核价，民法典施工合同默认安排），对象≠验收拟制；正向词必须
        # 锚定验收/质量语义，「视为认可」单独出现不构成拟制验收形态
        (r"视为验收合格|视为验收通过",
         # codex 迟到 P2 双修（追认制）：①懒惰量词 {0,16}? 取最近「视为认可」
         # ——贪婪会把相邻双拟制吃成一个 match（count2 漏数）；②命名组 trig
         # 锚定触发坐标（分号句界下 quote/但书扫描取真触发句而非前缀句）；
         # ③lookahead 形式不吞后文，多处「视为认可」独立计数
         r"(?:验收|质量|检验|竣工|交付)[^。]{0,16}?(?P<trig>视为认可)",
         r"视为认可(?=[^。]{0,20}(?:验收|合格|质量))"),
        # A05 整改：但书必须带防护动词（除外/异议/提出）——「隐蔽瑕疵概不
        # 负责」是排除责任不是但书保护，不得抵消拟制验收红线
        (r"(?:隐蔽瑕疵|内在质量|潜在缺陷)[^。]{0,24}(?:除外|异议|另行提出|不视为验收|提出)"
         r"|对(?:隐蔽瑕疵|内在质量|潜在缺陷)[^。]{0,24}(?:应|可|须)[^。]{0,16}提出",),
        "absent",
    ),
    # proc-mc-08：责任事件句级识别（句内多表达式只计一次）；方向词先过
    # 责任语义（违约金/赔偿），普通付款「向甲方支付货款」不是担责事件；
    # (?<!向) 防受偿方（向甲方支付违约金里的「甲方支付违约金」尾巴）误判
    "proc_one_sided_liability": (
        (r"乙方违约", r"乙方应(?:当|须)?赔偿", r"向甲方支付.{0,12}?违约金",
         r"由乙方(?:承担|支付).{0,8}?违约", r"(?<!向)乙方支付的?违约金"),
        (r"甲方违约", r"甲方应(?:当|须)?赔偿", r"向乙方支付.{0,12}?违约金",
         r"由甲方(?:承担|支付).{0,8}?违约", r"(?<!向)甲方支付的?违约金"),
        "count_events",
    ),
    "ts_deemed_acceptance_double": (
        # T1c 同口径收紧：技服卷拟制叠加计数同样锚定验收语义
        # （codex P2 双修同款：懒惰窗口+命名组+lookahead）
        (r"视为验收合格",
         r"(?:验收|质量|检验|竣工|交付)[^。]{0,16}?(?P<trig>视为认可)",
         r"视为认可(?=[^。]{0,20}(?:验收|合格|质量))"),
        (r"隐蔽瑕疵",),
        "count2_absent",
    ),
    "ts_ip_defaults_to_contractor": (
        # A03/A04 整改：正向词收紧成果物件语义（「技术部」的"技术"不是成果；
        # 「办公桌/设备」等动产归受托方不是成果权属）；反向词同样限定
        # ——「办公桌归甲方」不得抵消「技术成果归受托方」的红线
        (r"(?:技术成果|研究成果|工作成果|知识产权|交付物|源代码|技术文档"
         r"|开发成果|模型|数据)[^。]{0,12}归(?:乙方|受托方)所有",
         r"技术成果[^。]{0,8}归受托方",),
        (r"(?:技术成果|研究成果|工作成果|知识产权|交付物|源代码|技术文档"
         r"|开发成果)[^。]{0,8}归(?:甲方|委托方)",
         r"技术成果[^。]{0,8}归甲方",
         r"双方共有|甲方保留",),
        "absent",
    ),
    "ts_confidential_no_exit": (
        (r"个人信息|重要数据",),
        # P1-N02 整改：存续安排须锚定保密义务本体——「保密义务永久有效」是
        # 有效存续表达；裸「合同终止后」「违约金」及相邻段「合同终止后退还
        # 设备」不得抵消红线
        # A14 整改：存续保护句不得含失效反转（「保密义务终止后立即失效」是
        # 风险形态不是保护）；「保密义务永久存续/永久有效」均为有效存续
        (r"保密(?:义务|条款|责任)[^。]{0,16}(?:终止后|存续|持续有效|永久有效|不失效)",
         r"(?:合同终止后|终止后)[^。]{0,16}保密(?:义务|条款|责任)?(?:仍|应|继续|存续)",
         r"保密期限[^。]{0,12}(?:年|长期|永久|终止后)",),
        "absent",
    ),
}


def _toc_ranges(text: str) -> list[tuple[int, int]]:
    """先于分段圈定目录行范围（原文绝对坐标）——一切匹配路径共用。"""
    ranges: list[tuple[int, int]] = []
    offset = 0
    for line in text.split("\n"):
        start = offset
        stripped = line.strip()
        offset += len(line) + 1
        if not stripped:
            continue
        lead = len(line) - len(line.lstrip())
        s, e = start + lead, start + lead + len(stripped)
        if _is_toc_line_occurrence(text, s, e):
            ranges.append((s, e))
        elif len(stripped) > 80 and re.search(r"[.…·]{3,}\s*\d{1,4}\s*$", stripped):
            # A01 整改：超长目录行（>80 字符点线引导+页码结尾）——窄口径
            # 点线判据可能因行长截断漏拦，这里补一条形态启发
            ranges.append((s, e))
    return ranges


def _in_toc(ranges: list[tuple[int, int]], pos: int) -> bool:
    return any(a <= pos < b for a, b in ranges)


def _clause_segments(text: str) -> list[tuple[int, int, str]]:
    """条款段切分（降级形态，保留原文起止坐标）：条/款编号（含阿拉伯数字
    「第1条」）、中文序号、层级编号（行首 1.1/1.2）、括号序号（一）（2）。"""
    pattern = re.compile(
        r"\n+"
        r"|(?=[一二三四五六七八九十]{1,3}、)"
        r"|(?=第[一二三四五六七八九十百0-9]{1,4}[条章])"
        r"|(?:(?<=\n)|(?<=[。；]))\s*(?=\d{1,2}\.\d{1,2}[\s　])"
        r"|(?=[（(][一二三四五六七八九十0-9]{1,3}[)）])")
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


# A06/A07 整改：免责/失效反转守卫——含这些词的句不是担责事件、不是保护句
_NEGATION_GUARD = re.compile(r"不承担|免除|免责|无需(?:承担|赔偿)|概不负责"
                             r"|立即失效|不再存续|失效")


def _sentence_at(text: str, pos: int) -> tuple[int, int, str]:
    """pos 所在句（按。！？；切句）的原文区间与文本——责任事件与触发摘句
    以句为单位（同一句内多个表达式只计一个事件，codex 复验 P1-04）。"""
    start = max(text.rfind("。", 0, pos), text.rfind("！", 0, pos),
                text.rfind("？", 0, pos), text.rfind("；", 0, pos),
                text.rfind("\n", 0, pos)) + 1
    ends = [i for i in (text.find(c, pos) for c in "。！？；\n") if i >= 0]
    end = min(ends) + 1 if ends else len(text)
    return start, end, text[start:end]


def _iter_non_toc_matches(seg_text: str, seg_start: int, r: "re.Pattern[str]",
                          ranges: list[tuple[int, int]]):
    for m in r.finditer(seg_text):
        abs_pos = seg_start + m.start()
        if not _in_toc(ranges, abs_pos):
            yield m, abs_pos


def _condition_result(name: str, text: str,
                      toc_ranges: Optional[list[tuple[int, int]]] = None) -> Optional[dict[str, Any]]:
    """条件判据评估（段作用域+目录排除+证据同源坐标）。

    返回 None=未触发；触发时 {quote, start, end, reason}——start/end 为
    触发原文在**原文**中的绝对坐标（与判断同一份坐标，下游禁止重定位）；
    quote 为触发句摘句（体现正向词与坏形态的实际关系）。
    """
    spec = _CONDITION_PREDICATES.get(name)
    if not spec:
        return None
    pos_pats, neg_pats, mode = spec
    pos_res = [re.compile(p) for p in pos_pats]
    neg_res = [re.compile(p) for p in neg_pats]
    ranges = toc_ranges if toc_ranges is not None else _toc_ranges(text)
    segments = _clause_segments(text)

    def _first_match(seg_text: str, seg_start: int,
                     res: list[re.Pattern[str]],
                     guard: bool = False) -> Optional[tuple[re.Match, int]]:
        """guard=True 时跳过含免责/失效守卫词的句（A06/A07/A14：免责不是
        担责、失效不是存续、概不负责不是但书）。"""
        for r in res:
            for m, abs_pos in _iter_non_toc_matches(seg_text, seg_start, r, ranges):
                if guard:
                    _s, _e, sent = _sentence_at(text, abs_pos)
                    if _NEGATION_GUARD.search(sent):
                        continue
                if m.groupdict().get("trig"):
                    # codex P2-2：命名组锚定——证据坐标取「视为认可」本词起点
                    # （窗口前缀可能落在分号前句，_sentence_at 句界会取错句）
                    abs_pos = abs_pos + m.start("trig")
                return m, abs_pos
        return None

    def _seg_has(seg_text: str, seg_start: int, res: list[re.Pattern[str]]) -> bool:
        return _first_match(seg_text, seg_start, res) is not None

    def _window_absent(idx: int, pos_word: str = "") -> bool:
        """反向保护扫描（A12 整改：改**全篇**——反向词已带业务语义锚+
        免责/失效守卫，锚定后全篇扫描不会受无关条款干扰，而隔段保护
        （「本条适用于双方。保密义务永久有效。」）±1 窗口会漏认）。
        A12 四轮整改：保护句显式限定**其他保密对象**（如「商业秘密的保密
        义务永久有效」）时不得抵消个人信息类失效风险——保护对象须与
        触发对象一致或为无对象限定的总括义务。"""
        # A12 六轮整改：逐匹配审查（不得只看段内首个保护——总括保护句与
        # 对象限定保护句同段时，首个命中是对象限定句，总括句被漏看）
        for seg_start, _e, seg_text in segments:
            for r in neg_res:
                for m, abs_pos in _iter_non_toc_matches(seg_text, seg_start, r, ranges):
                    _s, _e2, prot_sent = _sentence_at(text, abs_pos)
                    if _NEGATION_GUARD.search(prot_sent):
                        continue  # 失效/免责反转：保护句本体失效不是保护
                    if pos_word:
                        other = re.search(r"商业秘密|技术秘密|客户名单|经营信息",
                                          prot_sent)
                        if other and pos_word not in prot_sent:
                            continue  # 对象错位：别处对象的保护不覆盖本对象
                    return False  # 存在一个有效保护匹配即不缺席
        return True

    def _m_of(hit: tuple[re.Match, int]) -> str:
        try:
            return hit[0].group(0)
        except (IndexError, AttributeError):
            return ""

    def _quote_of(abs_pos: int, fallback: str) -> dict[str, Any]:
        # A11 整改：strip 后坐标同步收缩——摘句必须与 text[start:end] 逐字
        # 一致（含缩进场景），下游归一化切片比对才能 verified 不重定位
        s, e, raw = _sentence_at(text, abs_pos)
        lead = len(raw) - len(raw.lstrip())
        trail = len(raw) - len(raw.rstrip())
        s2, e2 = s + lead, e - trail
        sent = text[s2:e2]
        # A10 整改：长句围绕触发位置截取（前 40 后 80），摘句与坐标同步——
        # 不得退化为裸关键词摘句（无依据显示已核验=消耗信任）
        if len(sent) > 120:
            off = max(abs_pos, s2) - s2
            cs = max(0, off - 40)
            ce = min(len(sent), off + 80)
            q = sent[cs:ce]
            return {"quote": ("…" if cs > 0 else "") + q
                    + ("…" if ce < len(sent) else ""),
                    "start": s2 + cs, "end": s2 + ce}
        if not sent:
            return {"quote": fallback, "start": abs_pos,
                    "end": abs_pos + len(fallback)}
        return {"quote": sent, "start": s2, "end": e2}

    if mode == "cooccur":
        # A02/A09 整改：主题词与免责词必须**同句**（同段跨句的无关免责
        # 「乙方不承担水费」不得触发空气质量红线）；主题词逐匹配迭代
        # （首个主题句无免责时继续查后续主题句——同段前安全后免责要抓到）；
        # 证据取免责句本体
        for seg_start, _e, seg_text in segments:
            for r in pos_res:
                for _m, pos_abs in _iter_non_toc_matches(seg_text, seg_start, r, ranges):
                    ps, _pe, psent = _sentence_at(text, pos_abs)
                    for nr in neg_res:
                        nm = nr.search(psent)
                        if nm:
                            neg_abs = ps + nm.start()
                            out = _quote_of(neg_abs, nm.group(0))
                            out["reason"] = "免责型措辞与主题同句共现"
                            return out
        return None
    if mode == "absent":
        for idx, (seg_start, _e, seg_text) in enumerate(segments):
            hit = _first_match(seg_text, seg_start, pos_res)
            if hit and _window_absent(idx, pos_word=_m_of(hit)):
                _m, abs_pos = hit
                out = _quote_of(abs_pos, _m.group(0))
                # T1c 句内但书扫描（老钱终判 75 卷）：触发论证必须提及句内
                # 自带但书——「全篇无例外」与句内但书直接相抵=论证不完整
                _s, _e2, trig_sent = _sentence_at(text, abs_pos)
                caveat = re.search(r"但[^。]{0,60}(?:除外|不视为|另行提出|可以提出|有权提出)"
                                   r"|除[^。]{0,30}外", trig_sent)
                out["reason"] = ("正向形态在场且全篇无对象一致的例外/存续安排"
                                 + (f"；触发句含句内但书（{caveat.group(0)}），该但书仅限其文义范围"
                                    "，不构成全篇例外" if caveat else ""))
                return out
        return None
    if mode == "count2_absent":
        for idx, (seg_start, _e, seg_text) in enumerate(segments):
            n = sum(1 for r in pos_res
                    for _m, _p in _iter_non_toc_matches(seg_text, seg_start, r, ranges))
            if n >= 2 and _window_absent(idx):
                hit = _first_match(seg_text, seg_start, pos_res)
                _m, abs_pos = hit if hit else (None, -1)
                out = _quote_of(abs_pos, _m.group(0) if _m else "")
                out["reason"] = "同段拟制叠加且窗口无隐蔽瑕疵例外"
                return out
        return None
    if mode == "count_events":
        # P1-04+复验整改：句级事件计数——同一句内命中多个表达式只计一次
        # （「乙方违约向甲方支付违约金」=1 个事件不是 2 个）
        b_sents: dict[tuple[int, int], int] = {}  # 句区间 -> 实际命中坐标
        a_sents: dict[tuple[int, int], str] = {}
        for seg_start, _e, seg_text in segments:
            for r in pos_res:
                for m, abs_pos in _iter_non_toc_matches(seg_text, seg_start, r, ranges):
                    s, e, sent = _sentence_at(text, abs_pos)
                    if _NEGATION_GUARD.search(sent):
                        continue  # A06：免责句不是担责事件
                    b_sents[(s, e)] = abs_pos
        for r in neg_res:
            for seg_start, _e, seg_text in segments:
                for _m, abs_pos in _iter_non_toc_matches(seg_text, seg_start, r, ranges):
                    s, e, sent = _sentence_at(text, abs_pos)
                    if _NEGATION_GUARD.search(sent):
                        continue  # A07：甲方免责不得抵消乙方单向担责
                    a_sents[(s, e)] = sent
        if len(b_sents) >= 3 and not a_sents:
            # A10 四轮整改：直接用正则实际命中的 abs_pos（覆盖全部触发写法
            # ——写死「乙方违约」二次 find 会让其他表达退回句首）
            (_s, _e), trigger_abs = sorted(b_sents.items())[0]
            out = _quote_of(trigger_abs, "")
            out["reason"] = f"违约责任单向：乙方担责事件 {len(b_sents)} 处、甲方担责 0 处"
            return out
        return None
    return None


def _condition_hits(name: str, text: str) -> bool:
    """兼容旧调用点的布尔封装（真正评估走 _condition_result）。"""
    return _condition_result(name, text) is not None


# mc 命中词禁令（老钱批注增量建议落成引擎侧机制：未来词表扩容禁令自动生效
# 不靠人记；加载层 _missing_clause_problems 与复核引擎 objection_recheck 双
# 保险共用本函数）——「定金」永不作任何 mc 条目命中词或词首前缀（586-588
# 定金罚则独立担保制度，收了会洗掉真缺失；匹配语义=整词/词首前缀
# startswith，批注③明令不得子串匹配）；「保证金」裸词泛禁（履约/投标/
# 定金全沾，词表必须前缀限定为「质量保证金」等严格同义，共现组内锚定
# 形态放行）。
_MC_FORBIDDEN_TOKENS = ("定金",)
_MC_FORBIDDEN_BARE = ("保证金",)
_MC_BARE_ALLOWED_PREFIX = ("质量保证金", "工程质量保证金", "履约保证金",
                           "投标保证金", "缺陷责任期保证金")

# mc 复核否定守卫（老钱 F2/F4 口径 2026-12-25 三纪律）：命中词紧邻否定
# 前缀=明确排除（「约定不设质保金」是明示弃权，词表命中在此是反证据，
# 纠回即误纠）。纪律①否定前缀闭集枚举（禁开放式否定识别）；纪律②否定
# 前缀必须紧邻词条 ≤4 字（禁同段否定——「不设其他担保，但设置质保金」
# 真在场被同段误杀是漏报面，比漏检否定更危险）；纪律③双重否定接受漏检
# （误降半档终点需关注被兜底，可接受留痕）。
_MC_NEGATION_PREFIX = ("不设", "不收取", "无需", "不得设", "未设", "无", "不另行")


def _negation_excluded(text: str, start: int) -> bool:
    """命中词紧邻否定前缀检测：闭集前缀出现在命中起点前，且前缀尾距命中
    起点 ≤4 字（紧邻纪律②）。True=明确排除，不构成在场证据。"""
    window = text[max(0, start - 12):start]
    for pfx in _MC_NEGATION_PREFIX:
        idx = window.rfind(pfx)
        if idx >= 0 and (len(window) - (idx + len(pfx))) <= 4:
            return True
    return False


def _mc_hit_forbidden(keyword: str) -> bool:
    """mc 命中词禁令校验：True=禁收词。

    匹配语义（老钱 2026-12-24 追认批注③，回字确认）：
    - 「定金」按**整词或词首前缀**匹配（startswith），不得子串匹配——
      否则未来「约定金额/规定金额/预定金额」类词会被「定金」子串误拦；
    - 「保证金」裸词泛禁，但两类放行：①严格同义前缀形态（质量保证金/
      履约保证金等）；②共现组内锚定形态（「租赁期满退还+保证金」，
      lease-mc-04 老钱批注同位词+共现款）——按「+」拆件逐段判定，裸词
      泛禁只打未锚定形态（「留置保证金」「保证金退还」等仍禁）。"""
    parts = [p.strip() for p in keyword.split("+") if p.strip()] or [keyword]
    if any(p.startswith(tok) for p in parts for tok in _MC_FORBIDDEN_TOKENS):
        return True
    for p in parts:
        if any(bare in p for bare in _MC_FORBIDDEN_BARE):
            if p.startswith(_MC_BARE_ALLOWED_PREFIX):
                continue
            if p == "保证金" and len(parts) >= 2:
                continue  # 共现锚定形态（A+B 语法，B=保证金 有 A 语境限定）
            return True
    return False


def _bare_hit(text: str, words: list[str],
              toc_ranges: Optional[list[tuple[int, int]]] = None) -> Optional[dict[str, Any]]:
    """同位词裸收命中（老钱法理分类标记：bare 档=同位词，签认裸收待遇，
    不受 _keyword_hit ≥4 字主短语启发约束——2026-12-24 实产探针 A 判例：
    「质保金」3 字同位词被字数启发降辅轨=签认语义被静默降级）。

    语义=逐词子串检索（与 _keyword_hit 短语轨同口径）+目录行排除；
    返回 {keyword,start,end}（cooccur 恒缺省=同位裸收），无命中 None。"""
    ranges = toc_ranges if toc_ranges is not None else _toc_ranges(text)
    for kw in words:
        kw = str(kw).strip()
        if not kw:
            continue
        idx = text.find(kw)
        while idx >= 0:
            if not _in_toc(ranges, idx):
                return {"keyword": kw, "start": idx, "end": idx + len(kw)}
            idx = text.find(kw, idx + 1)
    return None


def _keyword_hit(text: str, keywords: list[str],
                 toc_ranges: Optional[list[tuple[int, int]]] = None) -> Optional[dict[str, Any]]:
    """主/辅双轨匹配（老钱签认②③+codex P1-01/P2-01 整改）。"""
    ranges = toc_ranges if toc_ranges is not None else _toc_ranges(text)
    and_groups = [[p.strip() for p in k.split("+") if p.strip()]
                  for k in keywords if "+" in k]
    and_groups = [g for g in and_groups if len(g) >= 2 and len(set(g)) == len(g)]
    phrases = [k for k in keywords if "+" not in k and len(k.strip()) >= 4]
    aux = [k for k in keywords if "+" not in k and len(k.strip()) < 4]
    segments = _clause_segments(text)

    def _find_not_toc(seg_text: str, seg_start: int, needle: str) -> Optional[int]:
        idx = seg_text.find(needle)
        while idx >= 0:
            pos = seg_start + idx
            if not _in_toc(ranges, pos):
                return pos
            idx = seg_text.find(needle, idx + 1)
        return None

    for parts in and_groups:
        for seg_start, _seg_end, seg_text in segments:
            positions = [_find_not_toc(seg_text, seg_start, p) for p in parts]
            if all(p is not None for p in positions):
                pos = positions[0]
                assert pos is not None
                return {"keyword": "+".join(parts), "start": pos,
                        "end": pos + len(parts[0]), "cooccur": True}
    for kw in phrases:
        idx = text.find(kw)
        while idx >= 0:
            if not _in_toc(ranges, idx):
                return {"keyword": kw, "start": idx, "end": idx + len(kw),
                        "cooccur": False}
            idx = text.find(kw, idx + 1)
    if aux and phrases:
        for seg_start, _seg_end, seg_text in segments:
            if not any(p in seg_text for p in phrases):
                continue
            for kw in aux:
                pos = _find_not_toc(seg_text, seg_start, kw)
                if pos is not None:
                    return {"keyword": kw, "start": pos,
                            "end": pos + len(kw), "cooccur": True}
    return None


def run_missing_clauses(text: str, config: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """缺失性检查主入口。返回 (items, coverage_ledger)。"""
    items: list[dict[str, Any]] = []
    ledger: list[dict[str, Any]] = []
    toc_ranges = _toc_ranges(text)
    for spec in config.get("missing_clauses") or []:
        if not isinstance(spec, dict):
            continue
        mc_id = str(spec.get("id") or "")
        name = str(spec.get("name") or mc_id)
        hit = _keyword_hit(text, [str(k) for k in spec.get("keywords") or []], toc_ranges)
        condition = spec.get("condition")
        cond_res = _condition_result(str(condition), text, toc_ranges) if condition else None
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
                    "evidence_start": cond_res["start"],
                    "evidence_end": cond_res["end"],
                    "hits": [],
                    "category_na": False,
                    "blank_flag": False,
                    "rule_id": None,
                    "rule_class": "existence",
                    "segment": str(spec.get("segment") or ""),
                    "tag_source": "missing_clause",
                    "law_ref": str(spec.get("law_ref") or ""),
                })
            continue
        note = "无（原文无对应条款）"
        harm = str(spec.get("harm") or "")
        if harm:
            note += f"；缺失危害：{harm}"
        # 平台语义对齐（CI 小智娘误报预算抓出，2026-12-22）：缺失=「未找到」，
        # 「需关注」=写了但弱。severity 字段保留为扣分权重档，不充当显示档位
        status = STATUS_NOT_FOUND
        quote = ""
        if condition:
            if cond_res is not None:
                status = STATUS_REDLINE
                quote = cond_res["quote"]
                note += f"（条件触发成立：{cond_res['reason']}，升红线待人工确认）"
                # P2-3 双向立场对照（规则层确定性模板）：单向责任/免责型红线
                # 的受影响方向是判据已知的，对照按方向出两行（模型不自由发挥）
                if mc_id.endswith("proc-mc-08") or "one_sided" in str(condition):
                    note += "；【若你是甲方】握单向追责权（对方担责你方免责）——" \
                            "【若你是乙方】按单向条款担责且无对等豁免"
                elif mc_id.endswith("lease-mc-06") or "waiver" in str(condition):
                    note += "；【若你是乙方】质量免责后瑕疵损失自担——" \
                            "【若你是甲方】免责条款降低你的售后风险敞口"
                else:
                    note += "；【若你是甲方】【若你是乙方】该失衡对双方影响请对照条款原文裁决"
            else:
                note += "（未发现对应条款，未触发红线条件）"
        item = {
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
            "segment": str(spec.get("segment") or ""),
            "tag_source": "missing_clause",
            "law_ref": str(spec.get("law_ref") or ""),
        }
        # T2 归属表逐条档位（老钱终签 2026-12-23）：score_weight 照录出条
        # （0.6/0.4/none）——评分切闸面消费；红线态不扣分（三态裁决+工程
        # 观察②），故仅未找到态携带，红线出条不带
        if status == STATUS_NOT_FOUND and spec.get("score_weight") is not None:
            item["score_weight"] = str(spec.get("score_weight"))
        if cond_res is not None:
            item["evidence_start"] = cond_res["start"]
            item["evidence_end"] = cond_res["end"]
        items.append(item)
    return items, ledger

"""API request/response schemas."""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


# B7-5a：AI 发现物化项 tag_source="ai_finding"；反悔停用 status="已争议撤回"
# （历史留痕档位——报告不计风险，生成/选定/牵连/追问入口资格判据失效）
Status = Literal["通过", "需关注", "未找到", "本类不适用", "已争议撤回", "红线"]  # P2-2：条件式红线升档态
TagSource = Literal["rule", "blind", "ai_finding", "missing_clause"]  # P2-2：缺条款注记
CompletionStage = Literal["rules_complete", "ai_partial", "quality_complete", "fully_complete"]


class EvidenceRefInfo(BaseModel):
    """证据引用（代码名 EvidenceRef）；界面勿渲染英文学名。"""

    evidence_id: str = ""  # 宪法证据法批：稳定 ID（同发现跨层一致，可引用可去重）
    document_version: str = ""
    quote: str = ""
    start: Optional[int] = None
    end: Optional[int] = None
    clause_id: Optional[str] = None
    verification: str = "unverified"  # verified|unverified|ambiguous|missing
    parse_source: str = "rules"  # rules|blind|quality|ask|fact


class EvidenceEdgeInfo(BaseModel):
    """主张→证据引用边（批 2b-②）：带关系类型，服务端结构派生。"""

    evidence_id: str  # 非空且形状合法（不合格票不进 refs）
    relation: Literal["primary", "supports", "rebuts", "context", "counter"]


class ClaimMigrationWarningInfo(BaseModel):
    """主张侧迁移警告（批 2b-②）：响应派生诊断，绝不写回 store（§1.4）。"""

    where: str
    reason: str  # legacy_scope | ...
    detail: str = ""


class BrokenRefInfo(BaseModel):
    """归一化异常记录（批 2a 审计修订一：改写前捕获，报警器不先擦报警记录）。"""

    where: str  # 容器[下标].evidence，仅调试辅助，不作身份
    old_evidence_id: str
    new_evidence_id: str = ""
    reason: str  # unqualified_id | id_recomputed | downgraded_unlocatable | unqualified_id_at_registry | malformed_id | quote_missing


class EvidenceRegistryInfo(BaseModel):
    """证据登记簿概览（批 2a）：纯读路径派生视图，每次响应即时重建。

    文档作用域账目；occurrence（出现次数）与 unique（唯一张数）分开计数
    ——同票多层各计一次出现，unique 按 evidence_id 去重（空 ID 各计一张）。
    multi_source_unique 只统计现有 ID 的精确一致性，不宣称语义级同证据
    合并（语义级复用是批 2b 服务端 span 规范化）。
    """

    registry_version: int = 1
    rebuilt_at: str = ""
    occurrence_total: int = 0
    unique_total: int = 0
    qualified_occurrence_total: int = 0
    qualified_unique_total: int = 0
    multi_source_unique: int = 0
    broken_ref_count: int = 0
    broken_refs: list[BrokenRefInfo] = Field(default_factory=list)


class ChecklistItemResult(BaseModel):
    id: str
    name: str
    status: Status
    note: str = ""
    quote: str = ""
    hits: list[str] = Field(default_factory=list)
    category_na: bool = False
    tag_source: Optional[TagSource] = None
    needs_confirm: bool = False
    # 阶段 1.1：命中所在条款（clause_index 的 id，如 c05）；未定位到为空
    clause_ids: list[str] = Field(default_factory=list)
    # 外部审计二轮 P1-1：MatchEvidence（规则命中证据坐标）所在条款——
    # 真正触发风险的条款，Ask 上下文第一顺位；旧记录为空
    primary_clause_id: Optional[str] = None
    # 阶段 3 异议层地基（阶段 0 P3 承诺兑现）：命中簇 id + 三分法类别
    # （hardline=永不受理异议 / existence=只收漏报 / heuristic=可收误报；
    # 未标默认 heuristic）。旧记录为 None。
    rule_id: Optional[str] = None
    # 三轮审计 G：校验链拦截非法显式值后，防御路径下原值透传仅供诊断；
    # 消费端（异议层 _eligible_direction）对非法类别永不送审
    rule_class: Optional[Literal["hardline", "existence", "heuristic"]] = None
    claim_id: str = ""  # 批 2b-②：主张编号（无合格主证据为空，不入身份）
    claim_content_hash: str = ""  # 内容指纹（说明文字漂移检测）
    evidence_refs: list[EvidenceEdgeInfo] = Field(default_factory=list)
    evidence: Optional[EvidenceRefInfo] = None
    # P2 期限锚定（老钱裁定）：非阻断空白旗标——有实质期限但另有独立空白
    # 占位条款时为 True（前端提示「检测到期限条款但时长留白」）；默认 False
    blank_flag: bool = False
    # T1b 异议采纳后档位联动（老钱 B+A 裁决）A 呈现标注：引擎独立复核的
    # 依据与留痕（程序透明≠结论放行）。全部可选——旧记录/未触发条目无键
    recheck_attempted: bool = False  # 引擎复核已尝试（含不通过留痕）
    recheck_result: Optional[Literal["downgraded", "maintained"]] = None
    recheck_by: Optional[Literal["objection_trigger"]] = None
    recheck_basis: str = ""  # 复核依据（命中词+原文摘句 / 不通过原因）
    recheck_original_status: Optional[Status] = None  # 降档条目的原档留痕
    recheck_original_note: str = ""  # 降档前旧风险 note 留痕（展示一致性）


class BlindCandidate(BaseModel):
    id: str
    name: str
    status: Status = "需关注"
    note: str = ""
    quote: str = ""
    hits: list[str] = Field(default_factory=list)
    tag_source: Literal["blind"] = "blind"
    needs_confirm: bool = True
    named_by_scorecard: bool = False
    clause_ids: list[str] = Field(default_factory=list)
    primary_clause_id: Optional[str] = None
    claim_id: str = ""  # 批 2b-②：主张编号（无合格主证据为空，不入身份）
    claim_content_hash: str = ""  # 内容指纹（说明文字漂移检测）
    evidence_refs: list[EvidenceEdgeInfo] = Field(default_factory=list)
    evidence: Optional[EvidenceRefInfo] = None


class ClauseInfo(BaseModel):
    """条款索引单条元数据（阶段 1.1）：坐标锚定服务端存档全文，正文不下发。"""

    id: str
    heading: str
    start: int
    end: int
    chars: int = 0


class ClauseIndexInfo(BaseModel):
    strategy: Literal["numbered", "paragraph"] = "paragraph"
    count: int = 0
    clauses: list[ClauseInfo] = Field(default_factory=list)


class ScoreSegment(BaseModel):
    key: str
    name: str
    weight: int = 0
    score: int = 0
    comment: str = ""
    na: bool = False
    # P2-3 双向立场对照（失衡段 D/E 观察素材，铁律 3：不改档位不替用户下结论；
    # 向后兼容：旧数据缺省 None/空串不报错）
    bias_direction: Optional[Literal["pro_a", "pro_b", "neutral"]] = None
    bias_impact_a: str = ""
    bias_impact_b: str = ""


class ScorecardInfo(BaseModel):
    """M3.5 模型评分卡 — advisory only，永不改规则档位。"""

    available: bool = False
    reason: Optional[str] = None
    total: Optional[int] = None
    tier: Optional[dict[str, Any]] = None
    summary: str = ""
    segments: list[ScoreSegment] = Field(default_factory=list)
    caps_applied: list[str] = Field(default_factory=list)
    disclaimer: str = ""
    advisory_only: bool = True
    degraded: bool = False
    # 外部审计二轮：长合同分段阅读覆盖明示 {chunks_total, chunks_reviewed, limited}
    coverage: Optional[dict[str, Any]] = None


class PrecheckInfo(BaseModel):
    """LLM 预审结果（分类≠裁判：永不改档位，仅路由与提示）。"""

    performed: bool = False
    detected_type: str = ""
    confidence: str = "low"
    summary: str = ""
    suspect: bool = False  # low 置信度但倾向与所选不一致 → 非阻断「品类存疑」
    # 阶段 1.3 分支 C：中性立场 + 检出对方视角起草 → 非阻断「立场知情」提示
    stance_notice: bool = False
    # 提示文案由服务端单一来源（stance.counterparty_view_notice）生成下发
    stance_notice_text: str = ""
    # 宪法 P0-D2：头尾采样覆盖账目（统一 Coverage schema，规范 23 节）
    coverage: Optional[dict[str, Any]] = None


class QualityObservation(BaseModel):
    """质量层单条观察（阶段 2.1）：铁律 5——带原文引用+待人工确认。"""

    dimension: str  # completeness / consistency / impact
    title: str = ""
    quote: str = ""
    clause_id: Optional[str] = None
    clause_ambiguous: bool = False  # 摘句跨多条款，位置不唯一
    comment: str = ""
    needs_confirm: bool = True  # 代码强制 True（模型无权声明免确认）
    claim_id: str = ""  # 批 2b-②：主张编号（无合格主证据为空，不入身份）
    claim_content_hash: str = ""  # 内容指纹（说明文字漂移检测）
    evidence_refs: list[EvidenceEdgeInfo] = Field(default_factory=list)
    evidence: Optional[EvidenceRefInfo] = None


class FactMaterial(BaseModel):
    """事实材料：可核对事实（主体/金额/日期等）+ 证据引用。"""

    kind: str = ""
    label: str = ""
    value: str = ""
    evidence: Optional[EvidenceRefInfo] = None


class QualityInfo(BaseModel):
    """AI 质量分析（阶段 2.1）：参谋不是裁判——不计分、不改档位。"""

    available: bool = False
    # disabled / no_llm_key / llm_error / parse_failed / budget_exceeded /
    # error / not_attempted（前端对不可用整卡静默隐藏）
    reason: Optional[str] = None
    observations: list[QualityObservation] = Field(default_factory=list)
    disclaimer: str = ""
    dropped_count: int = 0
    coverage: Optional[dict[str, Any]] = None
    facts: list[FactMaterial] = Field(default_factory=list)
    pending_questions: list[str] = Field(default_factory=list)




class DecisionInfo(BaseModel):
    """人工决定记录（批 2c 轻量版，当前状态级）。

    store 内 decision = 11 键（decision_id..decided_at，见 2c 专项稿 §2.0）；
    API 层 DecisionInfo = 13 键 = 11 + 派生 consistency/consistency_reasons
    （两派生键只在响应层组装，永不写回 store）。
    """

    decision_id: str
    decision_type: str  # human_confirm | human_dispute | objection_adopt
    actor: str = "user"
    authority: str = "human"
    claim_id: str
    claim_content_hash: str
    evidence_ids: list[str] = Field(default_factory=list)
    choice: str  # confirm | dispute | adopted
    human_note: str = ""
    revised_quote: str = ""
    decided_at: str
    consistency: str = "consistent"  # consistent | degraded（读路径派生）
    consistency_reasons: list[str] = Field(default_factory=list)  # claim_drift/evidence_broken 固定排序


class ConfirmQuestionInfo(BaseModel):
    """A6 待人工确认问题（有界主动核验）。"""

    id: str
    source: str = ""
    source_ref: str = ""
    question: str = ""
    title: str = ""
    clause_id: Optional[str] = None
    quote: str = ""
    claim_id: str = ""  # 批 2b-②：主张编号（无合格主证据为空，不入身份）
    claim_content_hash: str = ""  # 内容指纹（说明文字漂移检测）
    evidence_refs: list[EvidenceEdgeInfo] = Field(default_factory=list)
    evidence: Optional[EvidenceRefInfo] = None
    decision: Optional[DecisionInfo] = None  # 批 2c：人工决定（旧档案 None；防剥字显式声明）
    verification: str = "unverified"
    fact_ok: Optional[bool] = None
    status: str = "pending"  # pending|confirmed|disputed|rechecked
    human_choice: Optional[str] = None
    human_note: str = ""
    revised_quote: str = ""
    recheck_count: int = 0
    last_recheck: Optional[dict[str, Any]] = None
    triage: str = "must_human"  # must_human|machine_ok|machine_silent
    triage_reason: str = ""
    triage_rule: str = ""


class VerifyBudgetInfo(BaseModel):
    rounds_remaining: int = 0
    clause_fetches_remaining: int = 0
    questions_total: int = 0
    questions_pending: int = 0
    max_questions: int = 8
    max_recheck_per_question: int = 2


class VerifyInfo(BaseModel):
    """A6 有界主动核验状态：疑点→取证→核对→问人→再核。"""

    available: bool = False
    reason: Optional[str] = None
    rounds_used: int = 0
    max_rounds: int = 3
    clause_fetches_used: int = 0
    max_clause_fetches: int = 24
    max_questions: int = 8
    max_recheck_per_question: int = 2
    questions: list[ConfirmQuestionInfo] = Field(default_factory=list)
    disclaimer: str = ""
    document_version: str = ""
    triage_log: list[dict[str, Any]] = Field(default_factory=list)
    budget: Optional[VerifyBudgetInfo] = None


class ConfirmRequest(BaseModel):
    question_id: str
    choice: Literal["confirm", "dispute"]
    human_note: str = ""
    revised_quote: str = ""


class ConfirmResponse(BaseModel):
    ok: bool
    verify: Optional[VerifyInfo] = None
    error: Optional[str] = None


class ReverifyRequest(BaseModel):
    question_id: str


class AiFindingStatusRequest(BaseModel):
    """B7-5a 统一发现状态提交。"""
    finding_key: str
    status: Literal["viewed", "confirmed", "disputed"]


class AiFindingStatusResponse(BaseModel):
    ok: bool
    error: Optional[str] = None
    finding_status: Optional[str] = None
    item_id: Optional[str] = None
    materialized: Optional[bool] = None


class ReverifyResponse(BaseModel):
    ok: bool
    verify: Optional[VerifyInfo] = None
    error: Optional[str] = None
    # Design B 明示：本响应不含规则档位变更
    rule_statuses_unchanged: bool = True


class Objection(BaseModel):
    """异议候选（阶段 3）：铁律 3——永不改当次档位；采纳产物=规则变更提案。"""

    item_id: str
    rule_id: Optional[str] = None
    rule_class: str = "heuristic"
    direction: str  # false_positive / omission
    quote: str = ""
    counter_evidence: str = ""
    legal_reasoning: str = ""
    stance_check: str = ""
    proposal: str = ""
    accepted: bool = False
    reject_reason: Optional[str] = None
    clause_id: Optional[str] = None
    clause_ambiguous: bool = False
    # 宪法证据法批：受理异议的服务端票据（span 命中位置+版本+parse_source=objection）
    # ——此前 objections 是六层里唯一裸字符串引用的一层（审计 B1-4）
    claim_id: str = ""  # 批 2b-②：主张编号（无合格主证据为空，不入身份）
    claim_content_hash: str = ""  # 内容指纹（说明文字漂移检测）
    evidence_refs: list[EvidenceEdgeInfo] = Field(default_factory=list)
    evidence: Optional[EvidenceRefInfo] = None
    decision: Optional[DecisionInfo] = None  # 批 2c：采纳决定（旧档案 None；防剥字显式声明）
    # 2b-③：反证四态（absent/present/missing；未受理=空串）+ 反证票据
    # （present 时非空；不显式声明会被 pydantic 静默剥掉——批 1 教训）
    counter_evidence_status: str = ""
    counter_evidence_ref: Optional[EvidenceRefInfo] = None
    # 批 2b-②：rebuts fail-closed 契约（审计阻塞三——目标无合格主证据不生成边）
    rebuts_status: Literal["present", "missing", "not_applicable"] = "not_applicable"
    rebuts_reason: str = ""  # missing 时 = target_no_valid_evidence
    adopted: bool = False
    needs_confirm: bool = True


class ObjectionInfo(BaseModel):
    available: bool = False
    reason: Optional[str] = None
    objections: list[Objection] = Field(default_factory=list)
    rejected_count: int = 0
    disclaimer: str = "异议只是候选线索，不改变逐条核查结论；是否成立由人工与规则修订决定。"
    coverage: Optional[dict[str, Any]] = None  # 外审批 2+三轮审计 D：candidate 维（eligible/sent/reviewed/candidate_limited）+ body 维（body_*/clauses_*/body_limited）


class RuleProvenanceInfo(BaseModel):
    source: Literal["local_file"]
    category: str
    content_sha256: str


class TrialRuleProvenanceInfo(BaseModel):
    source: Literal["database_test"]
    category: str
    content_sha256: str
    version_id: str
    generation: int


class ReviewSummary(BaseModel):
    id: str
    filename: str
    category: str
    category_label: str
    rule_provenance: Optional[RuleProvenanceInfo | TrialRuleProvenanceInfo] = None
    status: Literal["pending", "processing", "done", "error"] = "pending"
    # 阶段 0.2：进度段位 triage/scanning/scoring/done/error；旧记录为 None
    # （status 仍是唯一终态权威，前端对 None 退化单行文案）
    stage: Optional[str] = None
    items: list[ChecklistItemResult] = Field(default_factory=list)
    scorecard: ScorecardInfo = Field(default_factory=ScorecardInfo)
    blind_candidates: list[BlindCandidate] = Field(default_factory=list)
    blind_skipped_messages: list[str] = Field(default_factory=list)
    blind_skipped_reason: Optional[str] = None
    blind_enabled: bool = False
    error: Optional[str] = None
    text_preview: str = ""
    ask_available: bool = False
    precheck: Optional[PrecheckInfo] = None
    # 阶段 1.1：条款索引元数据（旧记录为 None；不含正文，全文不下发）
    clause_index: Optional[ClauseIndexInfo] = None
    # 阶段 1.3：立场声明（元数据；declaration 由服务端单一来源生成，
    # 前端与 docx 只渲染不拼接）
    stance: str = "neutral"
    stance_label: str = ""
    stance_declaration: str = ""
    # 阶段 2.1 质量层（旧记录为 None；不可用时 available=False 前端静默隐藏）
    quality: Optional[QualityInfo] = None
    # 阶段 3 异议层（旧记录为 None；不可用整卡静默隐藏）
    objections: Optional[ObjectionInfo] = None
    # 架构 batch3 / A5：规则完成 / AI 部分完成 / 全部完成（旧记录 None）
    completion: Optional[CompletionStage] = None
    document_version: str = ""
    # 2b-③（§3.6）：追问涉及证据计数（合格票口径；明细永不下发，不回放旧对话）
    ask_evidence_count: int = 0
    # 顶层事实材料镜像（与 quality.facts 同源；质量关闭时仍可有确定性抽取）
    facts: list[FactMaterial] = Field(default_factory=list)
    # A6 有界主动核验（旧记录 None；前端「需你确认」）
    verify: Optional[VerifyInfo] = None
    # B7-5a 统一「AI 发现」清单（观察+疑点合并；旧记录/异常路径形状不变，
    # available=False 前端静默隐藏）
    ai_findings: Optional[dict[str, Any]] = None
    # B7-6 对话工作台：共享对话流（持久化；旧记录/异常路径为 None）
    ask_thread: Optional[dict[str, Any]] = None
    # B7-6c：补写建议随单存取（item_id → {mode, elsewhere, draft, adopted,...}）
    remediations: Optional[dict[str, Any]] = None
    # 证据法批 2a：证据登记簿概览（纯读路径派生视图，每次响应即时重建；
    # 旧记录/异常路径为 None，前端零感知）
    evidence_registry: Optional[EvidenceRegistryInfo] = None
    # 批 2b-②：主张侧迁移警告（响应派生诊断——legacy_scope 等，绝不写回 store）
    claim_migration_warnings: list[ClaimMigrationWarningInfo] = Field(default_factory=list)
    # 导出范围说明（九哥：报告只含本次读到并展示的内容…；
    # B7-5a 起含 AI 发现与确认记录，原「不含 AI 观察及追问」作废）
    export_scope_note: str = (
        "报告只含本次读到并展示的内容；未读部分不写入结论"
        "（含规则核查、AI 发现与确认记录、参考评分与补盲）"
    )


class UploadResponse(BaseModel):
    """向后兼容：常规路径 review_id 必有值；category_confirm 分支为 None。"""

    review_id: Optional[str] = None
    message: str = "uploaded"
    status: Literal["uploaded", "category_confirm"] = "uploaded"
    precheck: Optional[PrecheckInfo] = None
    suggested_category: Optional[str] = None
    confirmation_token: Optional[str] = None
    # 阶段 1.3：元素含 stances 嵌套 dict（立场元数据随品类透传）
    supported_categories: list[dict[str, Any]] = Field(default_factory=list)


class AskRequest(BaseModel):
    review_id: str
    item_id: str
    question: str
    # B7-6 对话工作台：客户端幂等键（断线重发沿用同一值；空=服务端代生成）
    request_id: str = ""


class AskResponse(BaseModel):
    ok: bool
    item_id: str
    item_name: str
    answer: Optional[dict[str, Any]] = None
    raw_text: Optional[str] = None
    error: Optional[str] = None
    quote_verified: Optional[bool] = None
    evidence: Optional[EvidenceRefInfo] = None
    # B7-6：本轮对话序号；deduped=True=同 request_id 命中已有轮次（未再调模型）
    turn_no: Optional[int] = None
    deduped: bool = False


# ---- B7-6c「看看怎么补」（老钱裁定：示范文本，中性，不改档位） ----

class RemediateRequest(BaseModel):
    """无请求体也合法（预留扩展位）；条目从路径参数解析。"""
    pass


class RemediateEditRequest(BaseModel):
    clause_draft: str = Field(min_length=1, max_length=6000)
    expected_draft: str = Field(max_length=6000)


class RemediateResponse(BaseModel):
    ok: bool
    item_id: str
    item_name: str
    # guidance=负清单类目（零模型，行动指引）；elsewhere=写在别处；
    # draft=确缺失已出草稿；error=失败（error 字段给原因）
    mode: Literal["guidance", "elsewhere", "draft", "error"] = "error"
    guidance: Optional[str] = None
    elsewhere: Optional[dict[str, Any]] = None
    draft: Optional[dict[str, Any]] = None
    quote_verified: Optional[bool] = None
    adopted: bool = False
    user_edited: bool = False
    error: Optional[str] = None


class RemediateAdoptResponse(BaseModel):
    ok: bool
    item_id: str
    adopted: bool = False
    error: Optional[str] = None


class RemediateContextResponse(BaseModel):
    status: Literal["verified", "ambiguous", "missing"]
    heading: str = ""
    before: str = ""
    match: str = ""
    after: str = ""
    truncated: bool = False

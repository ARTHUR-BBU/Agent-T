# 层 2 模型判定输出 Schema 草案（v0.3，2026-12-27，测试线文审通过+五处澄清已落；送 codex/bbu 并审+老钱签）

> 流程：测试线再审一轮→并发 codex+bbu→硬护栏枚举与降级枚举两处老钱签（按本版送签）→过审才落 S2。
> v0.1→v0.2 改动：①硬约束 2 改照老钱第 5 件（可持异议带四要件）②硬约束 3 收缩到签认原文（偏保守铁律一条硬拦，其余转要求包+计数器拆分）③主判定/异议复核两路输入口径写清 ④rule_status 可空 ⑤事实-档位相容约束 ⑥引文逐字校验 ⑦severity_hint 改「需关注|红线」⑧降级标来源与回退+老板须知 ⑨run_meta 追溯元数据。

## 输入口径（两路分清）

- **主判定输入**（本 Schema 的调用）：层 1 事实清单（七形态）+ **规则档位与规则原文要求包**（老板原则 3「模型在规则基础之上思考、补充、判定」——模型在规则结果之上判，规则档位与要求包必须给到）+ 用户补充要求原文。
- **异议复核输入**（独立卡，本卡不做）：按老钱 4-①，只喂事实+原文 span，**不带程序结论**——该口径不适用于主判定。

## 字段产出方（澄清 1：模型可声称的字段只有一小撮）

- **模型产出**（进入 Schema 校验的输入）：`model_status`、`model_reason`、`hardline_dispute`（如持异议）、`evidence_span`（相容约束要求时）、`user_req_tagged`、`extra_findings`、`user_requirements_conclusion`、`segments[*].score/comment`、`tier`、`reference_score`。
- **程序回填（模型即使产出也忽略）**：`fact`、`rule_status`、`hardline_hit`、`consistent`、`tier_source`、`counters`、`run_meta`——程序按层 1 清单与校验结果填，模型声称 `hardline_hit=false` 无效（防绕过硬护栏）。
- 「模型输出 Schema」与「落库记录 Schema」据此分层：模型只产上列前者；落库=模型产出+程序回填合并体。

## 顶层结构（落库记录形态）

```json
{
  "run_meta": {
    "run_id": "…", "model": "…", "prompt_version": "…",
    "rule_version_hash": "…", "stance": "…", "schema_version": "0.3", "batch_id": "…"   // 稳定性同卷 3 次用 batch_id 对齐（run_id 每次不同）
  },
  "items": [
    {
      "item_id": "lease-mc-04",
      "fact": { "kind": "hit|absent|exempted_hit|superseded_hit|blank|condition_hit|keyword_hit", "span": [s,e], "quote": "…", "locator": "…", "note": "…" },
      "rule_status": "通过|需关注|未找到|本类不适用|null",   // null=注记档条目引擎不出项（v0.2 新增）
      "model_status": "通过|需关注|未找到|本类不适用",
      "model_reason": "…",
      "consistent": true,
      "hardline_hit": false,
      "hardline_dispute": null,        // 见硬约束 2：模型对硬红线持异议时的四要件
      "user_req_tagged": false
    }
  ],
  "extra_findings": [
    { "quote": "…", "span": [s,e], "reason": "…", "severity_hint": "需关注|红线" }  // 红线=模型认为达硬红线级别但清单没有的发现
  ],
  "user_requirements_conclusion": {
    "requirements_text": "…", "answer_given": true,
    "conclusions": [ { "text": "…", "source_item_ids": ["…"]或"span": [s,e], "tag": "应补充要求" } ]   // 每条至少带 source_item_ids 或原文 span 之一（可追溯）
  },
  "segments": { "A": {"score": 10, "comment": "…"}, "B": {"score": 0, "comment": "…"} },
  "total": 0,                        // = 七段分之和（Schema 断言）
  "reference_score": 0,              // = total（单一数源）
  "tier": "未见实质风险|有几处要留心|有实质风险|风险很大",
  "tier_source": "model|rule_fallback",   // v0.2：降级时 rule_fallback，条目档位回退规则档位并整体标 degraded
  "degraded": false,
  "degrade_reason": null,
  "counters": {
    "schema_rejected_retry": 0,
    "tier_score_mismatch_blocked": 0,
    "hardline_disputed": 0,                 // v0.2：模型对硬红线持异议次数
    "hardline_dispute_uncategorized": 0,    // v0.2：异议归不进三类的（标人工看）
    "cap_semantics_violation_clean": 0,     // v0.2：有需关注/未找到却给干净总评（要求包违反计数）
    "cap_semantics_violation_core": 0,      // v0.2：核心块有问题却落前两档
    "quote_mismatch_rejected": 0            // v0.2：引文与原文逐字不符被拒
  }
}
```

## Schema 层硬约束（校验失败→定向重问一次→仍败降级）

0. **items 全集覆盖（澄清 2）**：`items[*].item_id` 集合与层 1 清单条目集合**严格相等**（不缺不多），缺条或多条 Schema 拒绝。

1. **枚举**：条目档位与四档总评两套枚举分开定义；`severity_hint` 仅「需关注|红线」。
2. **硬护栏（照老钱第 5 件，v0.2 改）**：`hardline_hit=true` ⇒ `model_status` 默认须为「需关注」；模型可持异议判「通过」，但**必须**带 `hardline_dispute`{quote, span, category∈{否定句, 例外约定, 等价合规写法, 未归类}, reason}——缺任一项 Schema 拒绝；category=「未归类」时 `hardline_dispute_uncategorized++` 并标人工看；**命中本身永远置顶显示不删**（呈现层义务，Schema 保证字段不被丢弃）。
3. **偏保守铁律（收缩到签认原文，v0.2 改）**：仅两条硬拦——①任一硬红线置顶显示 ②模型判定未执行（降级）⇒ `tier ≠ "未见实质风险"`。「有需关注/未找到不能算干净」「违约或核心块有问题不得落前两档」是老钱第 3 件：**移入提示词要求包作显式要求**，违反走 `cap_semantics_violation_clean/core` 计数器单列报（不做硬拦，否则违反不可见、计数器恒空）。
4. **事实-档位相容（v0.2 新增）**：`fact.kind ∈ {hit, condition_hit, exempted_hit, superseded_hit}` ⇒ `model_status ≠ "未找到"`（superseded_hit 也是风险形态在场）；`fact.kind="absent"` 且 `model_status="需关注"` ⇒ 必须附模型自found 证据 span（独立字段 `evidence_span`，不复用 dispute 形态——语义不同：一是反证、一是自found 证据），否则拒绝——不许模型不凭原文改档。
5. **引文可核（v0.2 新增）**：items 与 extra_findings 凡带 quote+span，程序校验与合同原文**逐字相符**，不符即拒+`quote_mismatch_rejected++`（老板不变铁律：每条结论可追溯原文或规则依据）。
6. **自洽**：`total == sum(segments.score)`；`tier` 落在 `reference_score` 区间（90/70/50，照现行 tier_of 口径，写进给模型的分数要求；**请老钱确认一次**）；违者重问或降级+计数。
7. **降级（老钱第 8 件）**：`degraded=true` ⇒ `tier_source="rule_fallback"`、条目档位整体回退规则档位、`total/reference_score` 置 null 不展示、保留临时总评且 ≠「未见实质风险」（规则折算若折出「未见实质风险」，临时总评取「有几处要留心」）、文案「规则折算·临时·模型未执行」、Word 同标；降级粒度=**整次一级**（无部分降级——要么整卷模型判定有效，要么整卷回退，避免半模型半规则的杂交卷）。**老板须知（写进决策清单）**：一份完全干净、只是模型没跑成的合同，也会显示「有几处要留心（临时）」——老钱裁定，偏保守。
8. **留白（条件 10）**：`fact.kind="blank"` ⇒ `model_status` **须为「需关注」**（老钱第 10 件统一算需关注，不只是禁「通过」）。`keyword_hit` 允许判「未找到」（词在场、义务不在）。
9. **补充要求**：输入必含 `user_requirements` 原文（含「无」归一化形态）；「无」态 `conclusions=[]` 且无 `user_req_tagged=true`。
10. **过渡期并存**：S2 开关关闭期间用户面走现行「段评语扫描」（#241 已落的 collect_marked_conclusions 形态），两套并存到 S3 切换为止——`user_req_tagged` 结构化打标由层 3 前端与 Word 在切换后消费。

## 提示词要求包（对应关系登记，进 S2 提示词模块）

等价写法组+na 映射（1-①）、none 缺失属常态（1-②）、同一事实不重复计（2）、**两道硬上限语义转显式要求+两档违反计数（3-①②，v0.2 移入）**、四档尺子（受损更重方/钱上硬伤成片=风险很大/合同有效不是降档理由）、留白判定口径（10）、分数区间要求（90/70/50）；**呼应硬约束 3**：有硬红线命中置顶时，参考分不得给到 90 及以上（否则与区间自洽约束互相顶牛、白白触发重问）。

## counters 全集（对照 26 行表统计口径）

schema_rejected_retry / tier_score_mismatch_blocked / hardline_disputed / hardline_dispute_uncategorized / cap_semantics_violation_clean / cap_semantics_violation_core / quote_mismatch_rejected —— 盲评单列报：金标为需关注的硬红线被异议掉次数（=0 断言）+ 上列各计数。

## 待审点（v0.2 剩余）

1. 相容约束 4 的 `evidence_span` 字段形态（独立字段 vs 复用 dispute 形态）。
2. `extra_findings.severity_hint` 两档定义（需关注|红线）——请老钱看红线档是否够用。
3. 降级整次一级（无部分降级）是否符合老钱第 8 件预期。
4. 90/70/50 区间线请老钱确认一次（随硬护栏枚举一起签）。

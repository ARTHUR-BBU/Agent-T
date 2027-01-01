# 层 2 模型判定输出 Schema 草案（v0.16，2027-01-01）

> 变更记录：v0.7→v0.8（退回补齐）→v0.9（三轮四条+六条外审）→**v0.10**（老钱追加裁定：期限 hit+blank 分列映射/硬护栏按 rule_class=hardline 写法判/层 1 事实须带 rule_class/consistent+consistent_mapped 双轨；v0.9 退回四条部分落）。→v0.11（漏落四件补齐）。→**v0.12**（老钱补裁三窄口径：降级红线显示改「需关注·红线」加重标不折四档/新增硬约束 12——rule_status=红线禁判通过与本类不适用+判未找到须带 evidence_span+lease-mc-02 盲评单列+是否列第 30 条待老板定/「验收拟制」误例更正）。JSON schema_version 0.12。→**v0.14**（bbu 转述「老田本人最新产品指示」待老板确认期间，硬约束 12 改为「待老板定：暂以提示词显式要求+盲评单列观察，不作 Schema 硬拒」；其余等老板确认后再动）。JSON schema_version 0.14。→**v0.15**（老板 2027-01-01 确认「最终通过不通过让用户自己辨、自己确认」——范式改版：程序不再替用户否决模型意见；硬约束 2/3a 的「否则拒」改质量要求+待用户确认标记；新增用户决策字段与并列呈现要求；硬约束 12 同口径定稿）。JSON schema_version 0.15。→**v0.16**（项目经理定法+老钱 15:00 重看后处置：①硬约束 2 缺四要件=程序回填 dispute_incomplete+固定句+hardline_dispute_incomplete 计数；「模型判本类不适用」不再拒=hardline_na_by_model+固定句 ②3a 计数器改名 upgrade_evidence_missing+回填标记+固定句+盲评头号指标 ③引文不符=重问一次修不了不拒条目回填 quote_mismatch 交用户 ④范式节补两条呈现保证 ⑤硬约束 12 补红线判定与 harm 文案原样呈现 ⑥写明老板令=程序不替用户裁≠模型可以不说依据）。JSON schema_version 0.16。


> v0.5→v0.6：①期限聚合匹配器订正——匹配器名 procurement_term，采购与技术服务两品类期限条共用（proc:208/ts:119），非采购独有；按品类留白来源数=租赁 1/保密协议 1/采购 2（保密要求栏+期限）/技术服务 2（保密四栏+期限）②「测试线 19:1x 回源」改日期口径（该次回源无逐秒实测，发现时间在测试线 2026-12-27 19:16:43 的 date 之后）。

> v0.4→v0.5：①留白来源清单补技术服务（四品类保密栏+期限聚合占位，匹配器采购/技术服务两品类共用）②硬约束 5 的 rule_status 口径改照引擎现状（通过或未找到+非阻断旗标，非需关注）+rule_status 映射方案三选一送老钱裁③写明老钱第 10 件空白范本栏目（价款/标的/签署与印章）与现行 blank 范围的差④交叉引用号修正+示例 total 修正+可空标注。

> 流程：老钱 v0.3 签认=不能原样落码+4 必改+若干其次项（laoqian-layer2-schema-signing.md）→本版逐条落→测试线送老钱二轮签→codex/bbu 并审（PR #242 同步更新）→过审落 S2。

## 输入口径（bbu 外审第 5 条，恢复节）

主判定输入=层 1 事实清单+规则档位与规则原文要求包+用户补充要求原文+**合同原文（全文，长文可定位回取——模型按 span/条目定位取读，不整卷塞提示词）**。

## 并列与用户裁决范式（v0.15，老板 2027-01-01 指令落地）

- 规则意见与模型意见**各自带依据、同一审查字段并列**（items 的 rule_status+model_status+各自 quote/span 并存即数据基础）。
- 不一致条目：`pending_user_confirm=true`，呈现进「待用户确认」分组（置顶于普通条目）。
- 用户裁决写 `user_decision`，**连同双方原判与证据留痕**——任何一方原始字段不因裁决被改写；裁决后呈现按用户选择归类，历史可回放。
- **呈现保证两条**：①两边的判定都显示并标明谁判的（规则意见/模型意见）；②两边的依据都能点进原文——规则的 note 与引句、模型的理由与引文。
- **程序对事实错误的处置**：重问一次让模型修正事实错误（引文逐字不符、结构非法）；修不了则标记交用户（quote_mismatch=true 等），**不丢条目、不整卷降级**。意见分歧一律交用户，程序不站队。
- **口径区分（老钱语）**：老板令是「程序不替用户裁」，**不是「模型可以不说依据」**——依据要求保留，缺依据的后果是标记待确认与质量计数，不是程序否决。

## 字段产出方（模型可声称的字段只有一小撮）

- **模型产出**：`model_status`、`model_reason`、`overall_reason`（v0.4 新增）、`hardline_dispute`、`upgrade_evidence`（见硬约束 3a）、`user_req_tagged`、`extra_findings`、`user_requirements_conclusion`、`segments[*].score/comment`、`tier`、`reference_score`。
- **程序回填（模型即使产出也忽略）**：`facts`（数组）、`rule_status`、`hardline_hit`、`consistent`、`tier_source`、`counters`、`run_meta`——防模型自称 `hardline_hit=false` 绕过硬护栏。
- 「模型输出 Schema」与「落库记录 Schema」分层；落库=两者合并体。

## 顶层结构（落库记录形态）

```json
{
  "run_meta": { "run_id": "…", "batch_id": "…", "model": "…", "prompt_version": "…",
                "rule_version_hash": "…", "stance": "…", "schema_version": "0.16" },
  "items": [
    { "item_id": "lease-mc-04",
      "facts": [ /* 同一条目可有多事实（codex P2：采购期限条 hit+blank 并存是主干实态，fact_inventory.py:137-144 依次追加）；
                    相容约束与留白约束对数组内**每个事实**生效：任一在场形态事实⇒禁判未找到；任一 blank 事实⇒触发留白映射；absent+判需关注⇒evidence_span */ 
                { "kind": "…", "span": [s,e], "quote": "…", "locator": "…", "note": "…" } ],
      "rule_status": "通过|需关注|未找到|红线|本类不适用|null",   // 「红线」=引擎条件式红线 STATUS_REDLINE（missing_clauses.py:508，层 1 存 engine_status）；null=引擎未出项（fact_inventory.py:316），层 1 以 absent/keyword 形态补事实
      "rule_status_mapped": null,       // 方案 B 留痕（记法定一）：非 blank 条目恒 null；blank 条目=「需关注」——单一字段记法
      "model_status": "通过|需关注|未找到|本类不适用",
      "model_reason": "…",
      "consistent": true,               // 按引擎**原值** rule_status 算（老钱裁定：你的建议被采纳）
      "consistent_mapped": null,        // v0.10 新增：对映射后值算；盲评两数都报，原值不一致率中「其中留白映射 N 条」单列，不抬高模型不一致率
      "pending_user_confirm": false,    // v0.15 新增（程序派生）：consistent=false 或存在 hardline_dispute 或 rule_status=红线时=true——条目进「待用户确认」列，呈现置顶分组
      "user_decision": null,            // v0.15 新增：用户裁决（null=未裁；取值=条目档位枚举或「维持规则」「采信模型」）——用户选择连同双方原判与证据留痕，不改写任何一方原始字段
      "hardline_hit": false,            // 程序回填，取值定义见「hardline_hit 取值」节
      "hardline_dispute": null,         // 四要件（quote/span/category/reason）
      "upgrade_evidence": null,         // 硬约束 3a：非硬红线的规则需关注被改判「通过」时应带 {quote, span}
      "dispute_incomplete": null,       // v0.16（程序回填）：持异议但四要件不全时 true
      "upgrade_evidence_missing": null, // v0.16（程序回填）：改判通过但未引原文时 true（硬约束 3a）
      "quote_mismatch": null,           // v0.16（程序回填）：引文不符重问一次后仍未修正时 true
      "evidence_span": null,           // 硬约束 4 独立字段（不复用 upgrade_evidence——反证与自found 证据语义不同）：absent 判需关注时必带
      "user_req_tagged": false }
  ],
  "extra_findings": [ { "quote": "…", "span": [s,e], "reason": "…", "severity_hint": "需关注|红线" } ],
  "user_requirements_conclusion": {
    "requirements_text": "…", "answer_given": true,
    "unanswered_note": null,            // v0.4 新增：降级时=「模型未执行，补充要求未作答」（写死，不得静默不得显示成「无」）
    "conclusions": [ { "text": "…", "source_item_ids": ["…"]或"span": [s,e], "tag": "应补充要求" } ] },
  "segments": { "A": {"score": "<模型段分>", "comment": "<…>"}, "B": {"score": "<模型段分>", "comment": "<…>"} },   // 示例只留字段名，不暗示具体分值
  "total": "<程序求和=七段分之和>",       // 方向明写「分越高越安全」
  "reference_score": "<=total，整数>",  // **降级时置 null（可空）**
  "tier": "未见实质风险|有几处要留心|有实质风险|风险很大",
  "overall_reason": "…",              // 顶层逐卷一份（老钱二轮）；硬红线命中必须提到；tier_source=rule_fallback 时程序回填固定句「规则折算·模型未执行；硬红线命中 N 处置顶，未获模型复核」，不得为空
  "tier_source": "model|rule_fallback",
  "degraded": false, "degrade_reason": null,
  "counters": { "schema_rejected_retry": 0, "tier_score_mismatch_blocked": 0,
                "retier_blocked_rescored": 0,       // v0.4：重问时改的是档位还是数字，留痕
                "hardline_disputed": 0, "hardline_dispute_uncategorized": 0,
                "rule_attention_upgraded": 0,       // 非硬红线规则需关注带证据改判成功次数（v0.7 拆分）
                "upgrade_evidence_missing": 0,  // 缺证据次数（v0.16 由「缺失即拒」改为「标记交用户」）
                "hardline_dispute_incomplete": 0,  // 持异议但四要件不全次数
                "hardline_na_by_model": 0,  // 模型对硬红线命中判「本类不适用」次数
                "quote_mismatch_unresolved": 0,  // 引文不符重问一次后仍未修正的条目数
                "cap_semantics_violation_clean": 0, "cap_semantics_violation_core": 0,
                "quote_mismatch_rejected": 0,   // 仅记重问前首次不符次数（触发重问的事件数）；与 quote_mismatch_unresolved（重问后仍未修正）配套，两键并存口径以此注为准
                "blank_segment_full_score_violation": 0 }   // 要求包显式要求「留白条目所在段不得给满分」的违反计数
}
```

## hardline_hit 取值（七形态定义，v0.4 新增节）

| fact.kind | hardline_hit（程序） | 说明 |
|---|---|---|
| hit / condition_hit | **命中写法的 rule_class=hardline 时 true**（与 superseded_hit 行同口径：按写法不按条目；老板口径=19 条目 29 条具体写法，配置 class: hardline 计数 9+5+5+10=29；条目内普通写法命中不算硬红线置顶） | 主事实在场 |
| keyword_hit | false | 词形在场未触发条件红线，不属硬红线命中 |
| absent | false | 缺失类 |
| blank | false（关键留白另行按条目档位约束） | 留白不是硬红线命中 |
| exempted_hit | **false（v0.4 定死）** | 引擎已判豁免（T1c 修掉的误报家族），再置顶=把修掉的误报又钉回去 |
| superseded_hit | **命中写法的 rule_class=hardline 时 true**（与 hit 同口径，按写法不按条目——老钱追加裁定更正） | 完备型兜底下风险形态在场（present=True）；算风险形态在场（定义：风险形态原文在场，补全信息由后出条款提供） |

**实例（老钱追加裁定，判据落地样例）**：采购 payment 条目里背靠背三条写法是 class: hardline（配置 133/140/147 行），签约即付、免质保、一次性付清三条是 heuristic（164/173/184 行）——按条目判会把「签约即付被模型改判通过」误记成异议硬红线，污染「=0」断言；按写法判则不会。

**层 1 事实须带 rule_class（进正文）**：层 1 事实结构加 `rule_class` 字段（程序回填，取自配置条目 class），hit/condition_hit/superseded_hit 均携带——Schema 按 rule_class=hardline 判 hardline_hit；**已并入 S1 施工单**（测试断言 rule_class 在场且与配置一致）。

**多命中记录（v0.13 前置，测试线 2026-12-27 复核发现的设计缺口）**：引擎在需关注规则里按顺序取首个命中——同一条目普通写法排在硬红线写法前面、两种都写了时，只记首中会漏掉全部硬红线事实（29 条中 6 条受影响，真实样本 3 份复现）。处置：**层 1 对同一常规条目记录需关注规则里每一条无保护命中**，各带 rule_class 与坐标，引擎首中标主事实；不改引擎判定只补事实面（已并入 S1）。hardline_hit 判定据此按「facts 数组中存在 rule_class=hardline 的命中事实」——首中非硬红线不再等于硬护栏缺席。转老钱知悉：其「按写法判没有反例」的结论建立在首中即硬红线的前提上，此前提不成立，本条补齐。

**七形态定义（整理给老钱，源=fact_inventory.py docstring）**：hit=引擎命中主事实（坐标同源）；exempted_hit=unless/否定上下文/豁免链保护的命中；superseded_hit=完备型兜底（pass_fulltext_fallback）下风险形态在场但补全信息全文命中；blank=条款在场内容留白；condition_hit=mc 条件式红线触发；keyword_hit=mc 词表命中（词形在场未触发条件）；absent=未命中。本类不适用不出条目。

## Schema 层硬约束（失败→定向重问一次→仍败降级）

0. **items 全集且唯一**：item_id 集合与层 1 清单严格相等（不缺不多）**且无重复 id**，任一违反拒。
1. **枚举**：两套档位枚举分开；severity_hint 仅「需关注|红线」；分数整数。
2. **硬护栏（硬红线；v0.16 按项目经理定法补细）**：`hardline_hit=true` ⇒ `model_status` 默认「需关注」；模型可持异议判「通过」，应带四要件 `hardline_dispute`{quote,span,category∈{否定句,例外约定,等价合规写法,未归类},reason}——**四要件是可追溯质量要求，缺项不再由 Schema 拒**（程序不替用户否决模型意见）。
   - 缺任一项：程序回填 `dispute_incomplete=true`+计 `hardline_dispute_incomplete`+`pending_user_confirm=true`，呈现固定句「模型持异议但未给出完整依据（引文/分类缺一），请用户自行核对原文」
   - category=「未归类」：`hardline_dispute_uncategorized++` 并标人工看
   - **模型判「本类不适用」也不再拒**：走同一标记路径（`pending_user_confirm=true`），呈现固定句「规则命中硬红线，模型判本类不适用，两边意见相反，请用户核对」，计 `hardline_na_by_model`
   - 命中永远置顶不删（老板 12-27 已认阀门不变）。**总评理由必须提到**：任一 `hardline_hit=true` ⇒ 顶层字段 `overall_reason` 非空且须写明该存疑（老钱第 5 件条件②落点）。
3. **偏保守铁律（仅两条硬拦，签认版）**：①任一硬红线置顶显示 ②模型判定未执行 ⇒ `tier≠"未见实质风险"`。依据只引老钱第 3 件「不作硬门禁，但必须看得见」（v0.3 括注非其话，删除）。
3a. **非硬红线规则需关注改判通过应带证据（v0.16 按定法改）**：`rule_status="需关注"` 且 `hardline_hit=false` 且 `model_status="通过"` ⇒ 应带 `upgrade_evidence`{quote, span} 且逐字校验；带证据改判成功计 `rule_attention_upgraded`；缺证据⇒程序回填 `upgrade_evidence_missing=true`+`pending_user_confirm=true` 交用户裁决+计 `upgrade_evidence_missing`，呈现固定句「模型改判通过但未引用合同原文，请用户自行核对规则所指条款」。**盲评单列「改判通过缺引文数」——老钱要求作为模型质量头号指标。**
4. **事实-档位相容（对 facts 数组每项生效）**：`kind∈{hit,condition_hit,exempted_hit,superseded_hit}` ⇒ 禁「未找到」；`kind="absent"` 判「需关注」⇒ 必带独立 `evidence_span`；`keyword_hit` 允许「未找到」（词在义务不在）。
5. **留白（条件 10 含例外；v0.5 口径照引擎现状改+方案送裁）**：`kind="blank"` ⇒ 默认「需关注」，**非关键留白例外**（老钱原话「编号、联系人算通过」）——关键/非关键定死在**规则层**，模型无杠杆。
   - **rule_status 现状口径（测试线 2026-12-27 回源）**：现行引擎对留白给「通过或未找到+非阻断旗标」，checklist.py:948-950「旗标≠风险警报（不判需关注、不进封顶口径）」、procurement yaml:312「未找到+blank_flag 旗标（不是风险警报）」——v0.4 写「blank 条目 rule_status 须为需关注」与引擎现状不符，撤回。rule_status 是程序回填，照现状就是通过或未找到。
   - **留白档位映射——老钱二轮已裁=方案 B，附四附加条件（定稿）**：
     - B 本体（老钱追加裁定 v0.10 修订）：**按事实判、按条目聚合**——含 blank 事实的条目映射档位=「需关注」，条目内其他事实原样保留；纯 blank 条目用固定句「骨架在场、内容空白、签署前须填写」；「已写明期限+另有空白占位」的条目两个事实分列（hit 在前标「已写明」、blank 在后标「另有留白」，各自带 quote/span），model_reason 与用户面必须先说已写明、再说另有空白
     - rule_status_mapped 三态：纯 blank→「需关注」；hit+blank 并存→「需关注」（引擎原值是通过）；无 blank→null
     - 条件 1 映射留痕：落库同时记引擎原值 rule_status 与映射后值（单一字段 `rule_status_mapped`，v0.10 定稿）
     - 条件 2 只改档位不进封顶不改分数
     - 条件 3 要求包两句：留白统一按需关注呈现+固定句；「留白条目所在段不得给满分」=显式要求（非硬拦），违反进计数器 `blank_segment_full_score_violation` 单列报
     - 条件 4 技术服务期限留白按 B 映射=解锁 2026-10-16 锁定——**动之前把那张样卷摆给老钱看（已列 S2 施工单 Pass List）**
     - 盲评对照表技术服务期限留白行标「层 2 映射·引擎原值未找到·待老钱看样卷」
     - 现状档位并存事实（测试线补全，老钱记测试线的账）：采购期限留白自 T1a（12-23）起已是需关注（proc yaml:216-219 need_attention require_hit_type:["blank"]）；技术服务期限与四品类保密栏=未找到+旗标；有实质期限但另有空白占位=通过+旗标
     - 方案 A（改规则层）不进 S2，独立规则变更卡挂账走规则准入，老钱看过样卷再定
   - **范围差写明（澄清 3）**：老钱第 10 件点名的空白范本栏目是价款、标的、签署与印章；现行引擎 blank 来源=四品类保密栏（lease:438/nda:126/proc:344/ts:446）+期限聚合匹配器空白占位（procurement_term，采购 proc:208 与技术服务 ts:119 两品类期限条共用）——价款/标的/签署栏留白**不出 blank**，只会出「未找到」。两套范围的对应关系在层 2 要求包里写明，避免模型按第 10 件想象留白面。
   - 固定句「骨架在场、内容空白、签署前须填写」进要求包。
6. **引文可核（v0.9 收窄）**：逐字校验**只对模型产出的 quote**（extra_findings、hardline_dispute、upgrade_evidence、user_requirements_conclusion.span 引文）——程序回填的 fact.quote 不是逐字（checklist.py:1143 前后 40 字+换行转空格+省略号），对它校验会错拒且重问修不了；程序回填侧另行保存精确切片与坐标备核。**处置（v0.16 项目经理定法）**：第一次不符重问一次让模型修正引文；重问后仍不符——**不拒条目、不整卷降级**：条目照常输出，程序回填 `quote_mismatch=true`，呈现固定句「模型所引原文与合同不符，请用户核对」，计 `quote_mismatch_unresolved` 单列报。
7. **自洽**：total=程序求和；tier 落 reference_score 区间（90/70/50 整数，老钱签认线不改不加档；贴线值按贴线处理不当整档漏判）；不符重问时**先确认档位再改数字**（`retier_blocked_rescored` 留痕改的是哪个，防止重问把档位往下压）。
8. **降级（老钱第 8 件全款）**：折算映射冻结带版本（非退役公式分；两道上限在折算里必须硬——模型不在只剩它挡）；整卷回退（无部分降级），先重试失败批再整卷降级，降级率按原因单列报；`tier_source="rule_fallback"`、条目档位回退规则档位、total/reference_score 置 null；临时总评≠「未见实质风险」（折算若折出未见实质风险，临时总评取「有几处要留心」）；`user_requirements_conclusion.answer_given=false`+`unanswered_note="模型未执行，补充要求未作答"`（不得静默不得显示成「无」）；**`extra_findings` 置空**（v0.4 新增写死）；随标文案区分「规则折算未发现需关注项」vs「发现 N 处」——用户动作是重跑不是去找条款；**overall_reason（顶层字段）程序回填固定句，不得为空**。
   - **降级回退显示口径（v0.12 按老钱补裁改）**：rule_status=「红线」的条目 → 降级显示**「需关注」+「红线」加重标**（不显示「未找到」——未 found 是往轻折，红线是已经出事的信号；rule_status 字段仍存「红线」，只在呈现层映射；用户面保留「红线」一词作为需关注之上的加重标，不折进四档）；rule_status=null（引擎未出项）的条目 → 按层 1 事实形态回退：absent/keyword_hit→「未找到」，命中形态→「需关注」。
   - **rule_status=红线 与 hardline_hit 的关系**：条件式红线不一定都属 29 条写法——hardline_hit 一律以命中写法的 `rule_class=hardline` 判定（层 1 事实携带该字段），落码只在这一处判，不在 rule_status 与 hardline_hit 两处各判。
9. **「无」补充要求态**：conclusions=[] 且无 user_req_tagged=true。
10. **额外发现红线档（老钱条件）**：severity_hint=「红线」⇒ quote/span/reason 强制缺一即拒；呈现置顶标「AI 额外发现」（呈现层义务）；任一红线 ⇒ `tier≠"未见实质风险"`（Schema 硬拦——自洽约束，只往保守压，防自相矛盾，不防漏报）；不算进 29 条、不进「被异议=0」分母；「只列风险不列提示性备注」进要求包（否则备注挤进需关注）；**观察项**：红线标滥观察——盲评单列「无红线级风险样卷上红线条数」，金标外红线按第 7 件②送老钱裁；第三档等盲评分布再定。
11. **过渡期并存**：S2 关时用户面走现行段评语扫描（#241 形态），并存到 S3；**层 2 视图切换前不对用户展示，只用于盲评与内部对照**。
12. **缺失类红线（v0.14 改：待老板定，暂不作 Schema 硬拒）**：老钱 v0.12 衣裁的约束原文存档——`rule_status=「红线」` 条目（不论 hardline_hit）`model_status` 不得为「通过」和「本类不适用」，只能「需关注」或「未找到」（判未找到须带 evidence_span）；不要求四要件、不进「=0」分母、不强制总评提及；现状仅 lease-mc-02。**bbu 2026-12-27 20:01 转述「老田本人最新产品指示」（最终通过与否让用户自己辨），该指示待核期间本条暂不作 Schema 硬拒**：以提示词显式要求（红线条目不得轻判通过+理由须引原文）+盲评单列观察（「lease-mc-02 改判未找到次数」+「红线条目被改判通过次数」）落实现。老板已确认指令原文（2027-01-01「是我指令」），本条按 v0.15 范式定稿：红线条目**不作 Schema 硬拒**——提示词显式要求保留；规则意见（红线）与模型意见同字段并列、各带依据；不一致⇒`pending_user_confirm=true` 交用户裁决；`model_status` 改判时引文不符按硬约束 6 处置（重问一次→标记交用户）。**引擎的红线判定和 harm 文案原样呈现，不因模型改判而隐藏**（老钱撤 12-27 裁定，原文留档）。是否列硬护栏第 30 条仍待老板定。

## 提示词要求包

> **落码登记（卡 B 层 2-S2）**：要求包全部入 `app/prompts/model_judgment.py`
> （`_REQUIREMENT_PACK`+`_IRON_RULES`+`TIER_RULER`；PROMPT_VERSION=源码哈希，
> retry 指令在 `build_retry_system_prompt`，改动即改版本）。固定句常量在
> `app/services/model_judgment.py`（FIXED_* 一组，呈现层 S3 消费）。判定开关
> `MODEL_JUDGMENT_ENABLED` 默认关、生产不置位。

等价写法组+na 映射（1-①）；none 缺失属常态（1-②）；同一事实不重复计（2）；两道上限语义转显式要求+clean/core 计数（3-①②，程序算/按首次输出/核心块按固定条目清单/本类不适用剔除——老钱四条口径）；**四档尺子原话**：「倾斜成片**且有一处**钱上的硬伤……**或者有效力层面硬伤**的，是风险很大」（v0.4 修正缩写错误，成片修饰倾斜）；**方向明写「分越高越安全」**；「只列风险不列备注」；分数区间 90/70/50+硬红线置顶时参考分不得 ≥90；
- 留白三句（老钱二轮条件 3+第 6 条，进提示词模块的清单项）：
  - 「留白统一按需关注呈现，固定句『骨架在场、内容空白、签署前须填写』」
  - 「留白条目所在段不得给满分」（显式要求非硬拦，违反计 blank_segment_full_score_violation）
  - 「absent 判需关注时，若原文显示该栏为空白占位（有标题无内容），model_reason 须用固定句『骨架在场、内容空白、签署前须填写』」
  - 「同一检查项既有已写明内容又有空白占位时，解释须按『已写明 X；另有 Y 栏空白，签署前须填写或删除』句式，不得只说留白」（老钱追加裁定）

## 盲评断言（老钱四条件全落）

「金标为需关注的硬红线被异议掉次数=0」：分子含未归类异议；报数带分母（**金标硬红线写法数×跑的次数**——按写法数不按条目数）+注明 N=3 小样本「全零≠证明不会发生」；非 0 即不通过修了重跑不许平均掉；上线后按 hardline_disputed 抽样定期送老钱。**另单列：「lease-mc-02 改判未找到次数」送老钱看（硬约束 12 配套）。**

## 回查答复（老钱两问）

1. **T1c「6 类误报形态」回查**：T1c 记录（PR #215+其测试文件）显示的是 **6 处实例、同一形态**——施工卷「视为认可…变更估价申请/材料/试车」审批默示认可被验收拟制判据误挂红线，修法=正向词锚定+句内但书论证。**不存在第 4-6 类的清单**。建议：卡 B 文字更正为「T1c 修复的误报实例 6 处（同一形态）」；误报形态编目维持 3 类（否定句/例外约定/等价合规写法）+未归类兜底。此句错在卡 B 初稿（算工程账，不算老钱账）。
2. **superseded_hit 是否算风险形态在场**：算（见 hardline_hit 取值节定义——present=True，风险形态原文在场，补全信息由后出条款提供）。
3. **留白范围回查（引擎实际出 blank 的范围，主干 8007e6b；v0.5 补全）**：五个配置来源——**四品类保密栏 blank_flag_pattern**（checklist_lease.yaml:438 保密条、checklist_nda.yaml:126 保密范围条、checklist_procurement.yaml:344 保密要求条、checklist_technical_service.yaml:446 保密内容/涉密人员范围/保密期限/泄密责任四栏）+**期限聚合匹配器空白占位**（匹配器 procurement_term：checklist_procurement.yaml:208 采购期限条、checklist_technical_service.yaml:119 技术服务期限条共用——非采购独有；按品类留白来源数：租赁 1、保密协议 1、采购 2、技术服务 2）。**无编号/联系人类留白来源，签章栏不在扫描范围**（引擎不扫签署区，老钱「签署=签章栏不含签署日期」的理解与现状一致，且现状根本不出此类 blank）——老钱倾向的「规则层定死关键项」与现状天然一致：现有 blank 来源全是关键栏目。

## 老钱签认轨迹（二轮条件已落 v0.7-v0.8；三轮随手改四条已落 v0.9；追加裁定已落本版）

硬约束 2（含 overall_reason 落点）/3（铁律版）/3a（新增）/5（例外+范围回查）/8（降级全款）/10（红线待遇+观察项）/盲评四条件/hardline_hit 取值表/superseded_hit 答复/T1c 回查结论。

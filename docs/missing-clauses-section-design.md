# 独立缺失条款章节设计稿 v0.1（显性呈现+扣分切闸；老钱三答口径 2026-12-22）

> 口径依据：①过渡期 mc 出项不参与评分卡扣分（已追认）②显示形态=独立
> 「缺失条款」章节为主+各评分段内只透缺失计数 ③归属表终签已生效（38 条
> segment 落 yaml），切闸即自动计分+翻转逐字验尸门禁。

## 一、后端（_ai_view / 详情下发）

1. 新派生键 `missing_clauses_section`：从 items 过滤 tag_source=="missing_clause"
   按 segment 分组（A-G 段名映射品类评分段 name），每组含条目列表
   （id/name/status/note/quote/evidence/law_ref）
2. 段内计数随 scorecard segments 下发：`mc_count_by_segment: {A: 0, B: 2, ...}`
   （老钱形态③：各段只透计数不混排）
3. API schema：新增 `MissingClausesSection`（只读展示，无操作位——mc 不开
   追问/修订，资格规则不因新章节扩大）

## 二、前端（owned_workspace.js）

1. 详情页规则清单后新增「缺失条款清单」卡片组：按段分组折叠，段头显
   「程序与形式段：缺失 2 项」；条目卡展示 name/note/law_ref，红线项红色
   徽标（第五态样式已就绪）
2. 汇总横幅不动（mc 已计入未找到态统计）
3. 章节标题：「签署前补齐清单」（老钱：直接对接本职用途=逐条销号）

## 三、Word 报告（三端一致）

1. 新章节「X、缺失条款清单（签署前补齐）」置于需关注汇总表后
2. 表列：段位/条目/档位/缺失危害/法律依据；红线项档位列原样「红线」
3. 结论段补一行：缺失条款 N 项（其中红线 M 项）

## 四、扣分切闸（归属表生效后的第二步）

1. cfg 新增 `missing_clauses_scoring: false`（默认）——切闸 = 老钱终签后翻 true
2. scorecard.postprocess：flag on 时 mc 条目按 segment 计入扣分
   （severity 映射：需关注=DEDUCTION_ATTENTION 档、红线=DEDUCTION_NOT_FOUND 档，
   沿用既有口径；naming_complete 点名 mc 条目一并启用）
3. 切闸前置门禁（老钱追认口径）：33/17 卷翻转逐字验尸+老钱追认后重冻
4. mc-snapshot（17 卷 ID+状态独立基线）已在册，切闸时按快照验尸

## 五、不做的事

- mc 条目不开追问/修订/采纳操作（宪法：模型提议、用户裁决、永不自动改档）
- 不把 mc 混入各段评分段展示（老钱形态③否决了混排）
- 不动异议资格矩阵

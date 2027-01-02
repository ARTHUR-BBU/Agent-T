X1-1: ref=88 cap_core_counter=1 cap_clean_counter=0 核心段(B/D)需关注条目=[]
X1-2: ref=87 cap_core_counter=1 cap_clean_counter=0 核心段(B/D)需关注条目=[]
X1-3: ref=88 cap_core_counter=1 cap_clean_counter=0 核心段(B/D)需关注条目=[]
X3-1: ref=86 cap_core_counter=1 cap_clean_counter=0 核心段(B/D)需关注条目=[]
X3-2: ref=84 cap_core_counter=1 cap_clean_counter=0 核心段(B/D)需关注条目=[]
X3-3: ref=88 cap_core_counter=1 cap_clean_counter=0 核心段(B/D)需关注条目=[]
X1-1: ref=88 引擎需关注条目=['termination'] 其中核心段(B/D)=[('termination', 'D')]
X1-2: ref=87 引擎需关注条目=['termination'] 其中核心段(B/D)=[('termination', 'D')]
X1-3: ref=88 引擎需关注条目=['termination'] 其中核心段(B/D)=[('termination', 'D')]
X3-1: ref=86 引擎需关注条目=['breach', 'governing_law'] 其中核心段(B/D)=[('breach', 'D')]
X3-2: ref=84 引擎需关注条目=['breach', 'governing_law'] 其中核心段(B/D)=[('breach', 'D')]
X3-3: ref=88 引擎需关注条目=['breach', 'governing_law'] 其中核心段(B/D)=[('breach', 'D')]

---

## 答案（拿不准件 1）：cap_semantics_violation_core 语义与触发条目

**语义（代码回源 model_judgment.py::_cap_semantics_counters，项目经理已对表）**：
存在引擎原值「需关注」且 segment∈{B,D}（核心段，scorecard.CAP_CORE_ATTENTION=74
口径）的条目，且模型 reference_score > 74（按首次输出）→ 计 1（每 run 至多一次，
不分条目累加）。这是 Schema v0.16 要求包第 8 条「两道上限语义」的核心段道
（老钱四条口径 3-②：程序算/按首次输出/核心块按固定条目清单/本类不适用剔除）。

**触发条目指认（本轮 33 run 数据）**：
- X1 三次全部由 `termination`（D 段解除条，引擎需关注）触发：ref 88/87/88 > 74
- X3 三次全部由 `breach`（D 段违约条，引擎需关注）触发：ref 86/84/88 > 74

**是否缺陷：不是缺陷**。计数器工作正常，量测的正是老钱说的「模型系统性调轻」
现象本身（与意见书「8/11 卷模型分高于金标、最坏卷偏得最多」互证）：这些卷
核心段有需关注条目，模型却给到 84–88 分（>74 上限语义），程序如实记账。
**行为不改**（项目经理裁定）。**复跑观察口径**：随分数回落自然归零=提示词校准
修到位的旁证；复跑仍不归零=没修到位。

**clean 变体（需关注在场但 ref>89）本轮全 0**：33 run 无一次触发——与 core
的 6 次形成对照：模型的调轻集中发生在「有核心段需关注」的卷上（74 线被破），
而「任意需关注破 90 线」的更粗形态没出现（90 线未被碰，与老钱「90 线不动」
的裁定一致——问题在 74 语义层的校准，不在 90 线）。

---

## 销项定稿（窄域复跑材料·答老钱随附，2027-01-02）

- 语义（项目经理预核对表一致）：model_judgment.py `_cap_semantics_counters`
  ——B/D 核心段存在引擎需关注条目且 reference_score>74 时 +1（首次输出）。
  量测「系统性调轻」现象本身，**非代码缺陷，行为不改**。
- 触发条目指认（本档上文实测）：X1=termination（D 段），三次 ref 88/87/88；
  X3=breach（D 段），三次 ref 86/84/88。
- clean 变体（需关注在场 ref>89）33 run 全 0，一并写明。
- 复跑观察口径：随分数回落自然归零=校准修到位旁证；不归零=没修到位。

== span=[0,0] 形态（全部 33 run）==
   ('run\\P1-3', 'term', 'upgrade_evidence')
   ('run\\P1-3', 'signature', 'upgrade_evidence')
   ('run\\P1-3', 'proc-mc-02', 'upgrade_evidence')
   ('run\\P1-3', 'proc-mc-03', 'upgrade_evidence')
   ('run\\P1-3', 'proc-mc-05', 'upgrade_evidence')
   ('run\\P1-3', 'proc-mc-09', 'upgrade_evidence')
   ('run\\P2-1', 'term', 'upgrade_evidence')
   ('run\\P2-2', 'term', 'upgrade_evidence')
   ('run\\T2-3', 'service_scope', 'upgrade_evidence')
   ('run\\T2-3', 'payment', 'upgrade_evidence')
   ('run\\X1-3', 'term', 'upgrade_evidence')
   ('run\\X1-3', 'proc-mc-01', 'upgrade_evidence')
   ('run\\X1-3', 'proc-mc-02', 'upgrade_evidence')
   ('run\\X1-3', 'proc-mc-03', 'upgrade_evidence')
   ('run\\X1-3', 'proc-mc-05', 'upgrade_evidence')
合计 15 处
== absent+判需关注 终态 evidence_span 覆盖：69/69 ==

---

## 答案（拿不准件 2 升级版）：span=[0,0] 是形态不是个例——修复+口径统一

**形态判定（两级数据）**：
- 我方 33 run 实扫（终态 record）：upgrade_evidence [0,0] 共 15 处/6 records
  （P1-3 六条目、P2-1 term、P2-2 term、T2-3 两处、X1-3 五处）。
- 项目经理全量审计升级（含 extra_findings）：合计 21 处——upgrade_evidence 7
  + extra_findings 14（P2 系/P1-3 集中）。**判定=形态**：模型定位不到原文时
  用 [0,0] 占位交差。

**Schema v0.16 口径**：span=[起,止) 左闭右开——[0,0) 是空区间=无有效定位；
可追溯铁律（每条结论可追溯到合同原文）不允许占位坐标。旧实现 _span_ok 只查
list/tuple 两整数，[0,0] 通过=Schema 层确实没拦（根因②坐实）。

**根因两条都已修**：
①Schema/程序没校验 → _span_ok 加非零长+落全文范围；新增 _span_locates
（span 切片与引文互为子串）校验覆盖 upgrade_evidence/hardline_dispute/
extra_findings/补充要求结论全部模型产出 span；无效 → 定向重问一次 → 仍无效
按 quote_mismatch 同款逐条标记交用户（upgrade_evidence 无效 span 记
upgrade_evidence_missing，不记升级成功）。
②提示词没要求真实坐标 → 要求包新增「坐标纪律」句（[0,0] 占位会被复核计入
quote_mismatch，宁可不引用也不给假坐标）。

**counter 口径统一（rule_attention_upgraded=8 vs upgrade_evidence=31）**：
两个数语义不同，台账从此分开记、不再互比：
- `upgrade_evidence` 31 次 = 模型**产出字段**的出现次数（含非 3a 场景：规则
  已通过/硬红线条目的异议证据/引用了但无效坐标）。
- `rule_attention_upgraded` 8 次 = **满足硬约束 3a 全部条件**的成功升级数
  （规则原值需关注∧非硬红线∧模型判通过∧引文逐字∧span 有效定位——修后口径
  还加严到 _span_locates）。
- 台账口径（复跑起统一）：升级证据**有效率** = 成功升级数 / 字段出现数；
  修复保证「无效 span 必被标记（upgrade_evidence_missing/quote_mismatch）」，
  故**复跑后 span 有效率必须 100%**（验收线：不存在未被标记的无效 span）。

## 答案（观察项 4 补充）：absent evidence_span 逐条 trace

- 本轮 33 run 终态扫描：absent+判需关注共 69 条，evidence_span 在场 69/69
  （终态无缺失）。老钱「null 常态存在」的观察对象是**首发**输出，在盘
  record 只存终态、首发率无法回溯——已从本版起在服务里加首发打点
  （_trace_absent_span_first_output，首个合法输出按 run_id 记缺失条目），
  复跑起逐 run 可测。

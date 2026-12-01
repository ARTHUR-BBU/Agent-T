# 开发前交接：完整回归探针与范围设计（不写入可发布证据）

日期：2026-11-15　执行：Claude Code　测试执行：Codex（本会话不运行命令）
前置更正：发布侧已有 `RuleReleaseService`（publish/rollback/三证验章/
`rule_full_regression_results` 表/`rule_release_events` 账本）与
`routes_local_rule_management.py` 三端点（admin+双开关门）——**不重建**。
真正断点：**完整回归无真实执行者**（`rule_release.py:221-222` 原文如实
声明，publish 因无行可查事实性关闭）。

## 本轮范围（小范围实证与设计，明确不做的）

**做**：①探针 A——证明至少一个真实规则行为随候选变化；②探针 B——
静态普查注入覆盖不了的套件；③固定回归集合/可接受跳过/中断占位的
**设计**（纸面，不实现）。
**不做**：不运行任何全量回归、不 INSERT `rule_full_regression_results`、
不改 publish/证据路径/schema、不实现执行器（下一批，凭本轮实证定参数）。

## 探针 A 设计（tests/test_full_regression_probe.py）

机制与金标 runner 同构：独立子进程把 `checklist.CONFIG_DIR` 指向临时
目录（复制全部现存品类配置）→ 调 `run_checklist`（走 `load_checklist`
完整校验链——候选影响真实规则行为的同一入口）→ 输出各检查项判定。
A 版=基线原样；B 版=基线+新增一个 existence 类字面探针检查项
（segment 取基线已有分段，同款提交约束，须过 load 期校验）。探针词
取自真实 fixture `fixtures/procurement_sample.txt` 的连续中文段
（保证字面必然命中）。三重断言：①A 无探针项、B 有（注入进真实引擎）；
②B 探针项「通过」且 quote 非空（真实命中坐标，非收集级假象）；
③A/B 其余检查项判定逐项一致（单检查项注入不扰动既有判定）。
子进程 env 白名单无模型密钥、临时 STORE_DB_PATH、finally kill+wait。
**结论边界（独立审核修正后）**：探针 A 只证明受控独立进程里
procurement 的一次真实 run_checklist 随候选变化，不推广到全部测试/
子进程，也不等于真实生产执行器的行为证明；探针 B 清单只是逐用例
核实线索，不证明注入不生效/行为不变。隔离边界如实：白名单只排除
常见环境凭据类变量，APPDATA 放行的 user site 启动钩子/项目代码/
网络访问不构成凭据或外发绝对隔离，诊断输出可能含本机路径——不
声称零风险。

## 探针 B 设计

进程内静态扫描 `tests/*.py` 含 `CONFIG_DIR` 字符串的文件（排除探针
自身），打印清单。**定位=需要逐用例核实的线索**，不证明注入不生效
或行为不变：字符串命中可能只是打印（如 test_candidate_workspace）、
或先复制配置再继承（如 test_rule_drafts）；子串扫描也必有遗漏（间接
引用、fixture 传参等）。已知 codex rg 证实 test_audit2_batch2.py、
test_rule_versions.py、test_rule_snapshot.py 等在案——清单非空只
说明「值得逐用例核实」；逐用例语义裁定交 codex。

## 完整回归范围设计（纸面，交 codex 评审后下一批实现）

1. **固定回归集合（提案）**：`tests/` 全集，排除：live/precheck 专项
   （CLAUDE.md 口径：test_precheck_corpus.py、test_objection_live_corpus.py）、
   浏览器 E2E（pw_browser，待 codex 定 marker）、本探针文件自身。
2. **可接受跳过清单**：现有 **34 skips** 是基线事实（绑定旧版特定
   平台测试）——**不设零 skip 门禁**（否则永远拦截）。设计：通过判据
   = exit 0 + 全 passed + `skipped ⊆ 白名单`，且白名单校验**不止名称
   集合**：须同时核①收集总数、②必跑用例清单、③逐项 skip 原因、
   ④xfail/xpass（意外 xpass 视为失败）、⑤插件加载面；skipped ids
   逐项记入结果行 scope 侧账。
3. **候选如何影响全量**：与金标同款临时 CONFIG_DIR 整目录替换——
   本轮实证**仅覆盖受控独立进程里一次 run_checklist**（探针 A）；
   CONFIG_DIR 字符串命中清单只是逐用例核实的**线索**（命中≠注入
   不生效，扫描有遗漏）——**不能断言全套测试均使用候选**，也不因
   清单断言任何套件「不敏感」；全量套件的候选敏感度=逐用例核实项
   （codex 裁定后写进固定回归集合口径）。
4. **中断持久化占位（设计，未实现）**：分钟级全量回归现无 job 行——
   进程中断零持久痕迹，进程内槽位随之消失，**不能以内存槽宣称
   fail-closed**。设计：新增 `rule_full_regression_jobs`（同款 jobs
   语义：running+租约→完成/失败置 result_id；租约过期→触发时同事务
   原子置 abandoned+落闸），跨进程互斥靠持久占位行+租约，内存槽只作
   同进程快路径。落闸复用既有 `require_validation_ready` 口径还是
   独立控制行=下一批决策点。**本轮零实现**。

## 边界（如实）

- 探针不写入任何可发布证据：不触 `rule_full_regression_results`、
  `rule_release_events`、`rule_evidence_generations`、发布/回滚服务
- 探针词命中依赖 fixture 内容为中文连续段；不满足则 pytest.skip 如实
  跳过，不伪造命中
- 探针 B 为粗粒度引用扫描（含 CONFIG_DIR 即入清单），语义分类
  （"该套件验证规则引擎本身 vs. 读配置"）交 codex rg 逐文件裁定
- 全部合成/临时数据；管理员自审已获用户确认（维持）；不改生产路径、
  不运行命令、不提交推送部署

## 请 codex 执行

`python -X utf8 -m pytest -q tests/test_full_regression_probe.py` +
ruff + pyright（新文件应 0 错）。复核点：①探针 A 三重断言通过；
②探针 B 清单与 rg 结果一致；③探针文件无生产表写入；④本文件设计
四点（范围/跳过/注入边界/中断占位）的决策意见。

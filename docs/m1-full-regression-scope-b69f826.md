# M1 真实完整回归范围定义（只读盘点 + 提案，交 Codex 审查后施工）

日期：2026-11-15　基线：`b69f826`　执行：Claude Code
（**只读阶段**：未改代码、未运行命令、未写正式成绩、未部署推送。
**v2 更正（2026-11-15，依 Codex rg 实测）**：①跳过来源清单原「四
类」不全，已按 rg 实测扩充（见第二节），事实/推断分离标注；②金标
套件「能证明候选生效」降级为「引擎入口真实，**对任意候选的敏感性
未经真实 A/B 反例证明**」（见第一节）；③`fixtures-real` 目录与
m65 脚本**存在≠有权读取/执行**：未经用户明确授权不读取真实合同文
本、不跑真实素材，仅记录待授权（见第一节标注）；④只读纪律：本
文档系上轮只读指令下违规创建的产物，经裁定保留——此后只读阶段一
律不创建/修改任何文件，交付物须待明确授权或转入施工阶段再落盘。
诚实声明（维持）：本会话无目录枚举/命令工具，测试文件清单来自**已
读文件+交叉引用追踪**（CI workflow、conftest、探针 B、`_SUITES`、
既有交接），**可能不全**——施工前须以 `pytest --collect-only` 实
测清单与本提案对照复核；旧「34 skipped」数字未实证来源，本文不适
用该假设。）

## 一、套件盘点（按候选生效证明力分组）

### A 组：候选生效证据层（敏感性须以真实 A/B 反例逐套件建立，不得由引擎入口推断）

| 套件 | 机制（事实） | 证明力（事实+推断分离） |
|---|---|---|
| 金标 4 套件（`test_procurement_gold.py`/`test_lease_gold.py`/`test_nda_gold.py`/`test_tisvc_gold.py`） | 真实 fixture 文本 → `run_checklist`（进程内真实引擎）→ 逐项断言（漏报/误报都算失败；lease 另含评分封顶）【事实】 | 引擎入口真实【事实】；**「对任意候选敏感」是推断，未经反例证明**——须逐套件以真实 A/B 反例建立（已知行为变化候选 vs 基线的判定差异必须反映在断言结果上）；无反例证据的套件不得计入候选生效证据层 |
| m65 17 份真实合同门禁（`tools/m65/regression_batch1.py`，CI required） **⛔ 待授权** | 机制描述仅来自**脚本阅读**（manifest 固定盘点+文件哈希+施工前快照 diff+零回退红线+授权白名单正反向断言）；**语料文本未读取** | 机制上是最强 A/B 负对照范本【脚本结构事实】；**未经用户明确授权前不读取真实合同文本、不跑真实素材——待授权记录**，授权前不得纳入任何必跑集合或证据 |
| 租赁保密回填（`test_lease_confidentiality_backfill.py`） **待裁定** | 33 份语料冻结基线零翻转 + 15 份回放卷白名单【脚本结构事实】；语料为 `fixtures/replay/` 仓库内合成回放卷 | 同 m65 模式的 pytest 内嵌版；敏感性同样须 A/B 反例建立 |
| 注入探针 A（`test_full_regression_probe.py::test_probe_candidate_changes_real_rule_behavior`） | 临时 CONFIG_DIR 注入 → 受控子进程真实 `run_checklist`：A/B 判定对照 | **已实证**（探针自带 A/B 反例：B 新项通过+引句命中+其余项零扰动）——单点链路，不推广 |

### B 组：候选敏感但证明力待逐用例裁定（探针 B 线索）

- `test_rule_drafts.py`：本地草稿包经**临时目录**校验（草稿校验链=
  候选过引擎的变体），并断言 `load_checklist` 最终不变（隔离性）；
  对候选生效的证明力=草稿链路本身，非生产配置。
- `test_candidate_workspace.py`：工作区副本+子进程读注入候选+源不变
  （隔离性证明，非行为证明；探针 B 注：仅打印 CONFIG_DIR——以实际
  断言为准，已读确认其子进程确实加载注入规则）。

### C 组：基础设施回归（候选无关——失败说明平台/服务坏了，不证明候选生效）

- 全部服务/API/仓库/守卫/互斥/实验接线测试（本会话各块交付的测试
  文件）；`test_local_rule_release_api`、账户、诊断、迁移等。
- E2E 浏览器（`test_frontend_e2e.py`）：playwright+Chromium 拉起无
  Key uvicorn 子进程——**无 Key 缺省态**渲染/导出/导航，不校验规则
  判定细节 → **不证明候选生效**（平台回归价值）。

### D 组：排除类（不得进必跑集合）

- live 层：`test_precheck_corpus.py`/`test_objection_live_corpus.py`
  （`@pytest.mark.live_llm`，真实 LLM Key；CI 显式排除+空 Key env 防
  泄入）；其 mock 层（`test_precheck_corpus_mock.py`）属 LLM 观察层
  ——证明对象是 LLM 分类，不是规则候选。
- `test_full_regression_probe.py`：自证工具（文件自身注明不属固定回
  归集合）。

## 二、pytest 插件/标记与跳过原因（v2 按 Codex rg 实测更正）

- **标记**：唯一注册 marker `live_llm`（无 Key 自动 skip；验收专项
  跑，不进 CI 门禁）。
- **跳过来源（rg 实测事实，原「四类」清单不全已废弃）**——`pytest
  .skip` / `pytest.mark.skipif` / `importorskip` 至少命中：
  1. `test_full_regression_executor.py`：平台（非 Windows）与符号链
     接权限分支；
  2. `test_gate_lock.py`、`test_regression_process.py`：平台分支
     （Windows 专用组件在非 Windows 跳过）；
  3. `test_rule_candidate_validation.py`：平台/环境分支；
  4. `test_rule_job_mutex.py`：竞速用例平台分支；
  5. `test_rule_validation_gate_wiring.py`：试验开关分支；
  6. `test_remediation_live.py`：live/凭据分支；
  7. 多个浏览器文件：playwright importorskip；
  8. live corpus 两模块：无 Key 整模块 skip；
  9. 探针 A 内前提失效分支（fixture 无中文探针词）。
  （逐文件的精确行级清单以施工时 `--collect-only`/rg 输出为准——
  上列来自 Codex rg 实测的文件级事实，本文未逐行复核。）
- **conftest autouse 行为开关**（非 skip 但影响语义）：PRECHECK/
  QUALITY/OBJECTIONS 层默认关闭、限频关闭、STORE_DB_PATH 隔离——
  全套测试运行在「LLM 观察层关闭」形态。
- **「34 skipped」**：来源未实证（历史口径），本文不作任何假设；
  施工后以 Recorder 结构化输出枚举 skip 明细。

## 三、配置替换/子进程访问分类（谁在换配置、谁在子进程跑）

| 路径 | 配置替换方式 | 子进程 |
|---|---|---|
| 金标 runner | 临时 CONFIG_DIR（全品类复制+候选注入） | 是（受控 job object） |
| 回归实验执行器 | 全仓工作区副本+候选覆写 | 是 |
| 探针 A | 临时 CONFIG_DIR | 是 |
| m65 / lease-conf | **不替换**（进程内真实引擎直跑生产配置） | 否 |
| drafts | env 指向独立 drafts 校验目录 | 否 |
| E2E | 不替换（子进程起服务） | 是 |
| conftest | STORE_DB_PATH 隔离（不替换规则配置） | 否 |

## 四、机器可验证固定必跑集合（提案，交 Codex 审查）

### 4.1 集合构成（三层）

- **必跑核心（候选生效证据层）**：
  1. 金标 4 套件（runner 注入候选后必须全过；**敏感性待 A/B 反例逐
     套件建立**）；
  2. m65 17 份零回退门禁 **⛔ 待用户授权**（机制机器可验证；授权前
     不读取真实合同文本、不跑真实素材）；
  3. lease-conf 33 份冻结基线 + 回放卷白名单（敏感性同待 A/B 反例）；
  4. 探针 A 式 A/B 注入对照（见 4.3）。
- **辅助层（平台回归，单列不计入候选证据）**：基础设施 pytest 全
  集 + E2E 浏览器（有 playwright 时）——失败阻断发布流程但不作为
  「候选生效」证据。
- **明确排除**：live_llm 两模块、探针文件自身、（E2E 归辅助层）。

### 4.2 收集/跳过/xfail/xpass 规则（机器可验证）

1. **固定 node id 清单**：必跑核心以 `pytest --collect-only -q` 产
   出 node id 清单，清单文件+内容哈希纳入集合定义指纹并绑定任务
   evidence；清单变化必须显式改集合定义（同 m65 EXPECTED_CONTRACTS
   模式：防「悄悄少了测试也全绿」）；
2. **skip=非通过**：必跑核心内任何 skip（importorskip/前提失效/
   mark.skip）都使该次运行**不得记 completed**（skip 不是通过——现
   行执行器 Recorder 已把 skipped 单列且「全跳过/无通过不 passed」
   ，需收紧为「核心集合零 skip 容忍」）；
3. **xfail/xpass 口径**：核心集合内不允许 xfail 标注（预期失败=不
   属于必跑）；xpass（严格 xfail 失败）记非通过；Recorder 已能区分
   四态——规则落地为「四态之外任何 collected 未报告=失败」（现执行
   器已有 `tests_failed_or_unreported`）；
4. **环境前置即失败**：playwright 缺失等 importorskip 只允许发生在
   辅助层；核心集合依赖缺缺失 → 直接非通过（不得静默缩集）。

### 4.3 真实 A/B 负对照与输入指纹绑定（提案）

- **负对照（推广 m65 模式到候选维度）**：每次实验除「候选后必跑核
  心全过」外，同时跑**基线负对照**：同一固定语料在**基线配置**下的
  判定快照 vs **候选配置**下判定 diff → diff 必须落在「该候选声明的
  变更范围」内（候选提交时声明+哈希绑定），白名单外翻转=非通过——
  这把「候选改了什么」从口头声明变成机器核验（探针 A 的单点版 →
  全语料版）；
- **输入指纹绑定**：任务 evidence 已绑定开始/结束 full manifest（M1
  第四块）——追加绑定：①必跑集合 node id 清单哈希；②语料/基线文件
  哈希集合（m65 快照已有 per-file sha256）；③候选声明 diff 白名单
  哈希；④Recorder 四态计数。结束事务核验全链一致，不一致不得
  completed（沿用 M1 第四块门槛语义）。

### 4.4 执行形态建议（供裁定）

- m65 门禁保持独立脚本（退出码即门禁）或包一层 pytest 包装测试
  （`tests/test_m65_gate.py` 直调 `run_regression()` 断言退出码 0）
  ——两者机器可验证度相同，裁定取其一；
- 必跑核心的执行入口沿用回归实验执行器（真实子进程+工作区副本+注
  入校验），targets 从「tests/ 全集」改为「4.1 必跑核心清单」。

## 五、留给 Codex 的裁定问题

1. 必跑核心清单的最终圈定（本盘点可能不全——须以 `pytest
   --collect-only` 实测对照）；C 组是否单列辅助层（建议是）；
2. m65 门禁的执行形态（独立脚本 vs pytest 包装）与**真实语料授权**
   （授权前仅记录待授权）；
3. 基线负对照的实施点：每次实验都跑基线对照（成本×2）vs 仅候选声
   明 diff 范围核验（便宜但弱）——或 m65 快照机制已足够（基线=快
   照）；
4. 核心集合「零 skip 容忍」是否豁免个别环境性 skip（建议：不豁免
   ，环境缺失=非通过）；
5. E2E 归辅助层后，其失败是否阻断实验 completed（建议：阻断流程、
   不计入候选证据）。

## 六、最小自动化收集方案（提案；不修改生产代码，施工由 Codex 执行）

目标：用 `pytest --collect-only` 在**合成临时库 + 无密钥环境**下生
成**可审查的测试清单**（node id + 逐文件收集状态），仅作范围审查依
据，**不写任何正式发布记录/成绩**。

1. **环境（全部合成/无密钥）**：
   - `STORE_DB_PATH` 指向临时目录（conftest 已自带隔离；双保险显式
     设临时路径）；
   - 密钥类 env 全空串（同 CI 口径：DEEPSEEK/ZHIPU/GLM/XAI/GROK=
     ""，PRECHECK_LIVE=""）——live 层按其门控自动 skip/排除；
   - `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`（收集期不加载第三方插件，
     插件面最小化）；
   - 不安装 playwright 时浏览器文件在收集期以 importorskip 呈现
     skip——这正是要枚举的事实（也可分两次收集：装机/未装机，对照
     跳过差异）。
2. **命令（由 Codex 执行，本会话不运行）**：
   `python -X utf8 -m pytest --collect-only -q -p no:cacheprovider`
   输出重定向到临时文件；另跑一次带 `-W error::pytest.PytestUnknown
   MarkWarning`?（可选，裁定）。
3. **产物（仅审查清单）**：①node id 全清单（含 collected/deskip
   状态）；②收集错误/skip 汇总（逐文件）；③清单文件 sha256。三者
   写入**临时审查文件**交人工/Codex 比对本提案 A-D 分组——**不是**
   固定必跑集合的最终定义，更不是发布记录；
4. **核对动作**：清单与本提案分组逐文件对照 → 差异（遗漏/多计）
   回填本文档 → 圈定后的必跑核心清单再走授权/施工流程；
5. **边界**：--collect-only 仍会**导入**测试模块（importorskip 的
   模块级 skip 在此呈现）；不执行任何测试体；不触碰生产表
   （STORE_DB_PATH 隔离+只读收集）；本会话不运行该命令。

# 开发后交接：完整回归探针与范围设计（不写入可发布证据）

日期：2026-11-15　执行：Claude Code　测试执行：Codex（本会话不运行
命令；探针最终状态**已由 codex 实测**：2 passed in 2.91s、ruff/pyright
0——实测与修复历史见下）

## ✅ 第四轮实测与独立审核结论修正（2026-11-15）

**实测结果（codex）**：环境修复后探针 **2 passed**，ruff、pyright 均
**0 错**；**说明性修改（五点结论修正）后 codex 复测：probe
2 passed in 2.91s，ruff、pyright 0**——本轮全部改动已实测通过。
（首次失败与三轮修复历史见下方修订记录，原样保留。）

五点结论修正（原文错误处一并撤回）：

1. **探针 B 降级为「线索」**：CONFIG_DIR 字符串命中只是**需要逐用例
   核实的线索**，不证明注入不生效/行为不变——codex 指正实例：
   test_candidate_workspace 仅打印 CONFIG_DIR；test_rule_drafts 先
   复制配置目录（可能继承注入）。且子串扫描必有遗漏（间接引用、
   fixture 传参等不入清单）。探针 docstring 与输出措辞已改，逐用例
   语义裁定归 codex。
2. **探针 A 结论收窄**：仅证明**受控独立进程里 procurement 的一次
   真实 run_checklist** 随候选变化——不推广到全部测试/子进程，也不
   构成真实生产执行器（全量套件）的行为证明。docstring 已改。
3. **撤回对金标 runner 的 yaml 推断（前轮结论有误）**：金标 runner
   在进程内用 `site.getusersitepackages()` 取 user site 路径并拼入
   PYTHONPATH（`rule_candidate_validation.py:167-168`），**不依赖
   APPDATA 做 user site 发现**——不能由探针的 APPDATA 问题推测金标
   缺 yaml。金标在当前机器的可达性**未实测**，如实挂账。
4. **隔离边界如实化**：环境白名单只排除常见**环境凭据类**变量；
   APPDATA 放行的 user site 启动钩子、项目代码、网络访问不构成凭据
   /外发绝对隔离；失败诊断输出可能含本机路径——**不声称零风险**。
   探针 docstring 已改。
5. **34 skips 白名单设计加严**：现有 34 skips 绑定旧版特定平台测试；
   未来白名单**不能按名称集合单独验**，须同时校验：收集总数、必跑
   用例清单、逐项 skip 原因、xfail/xpass（意外 xpass 即失败）、插件
   加载面。已同步开发前交接设计节。

## 修订记录（codex 实测 1 failed / 1 passed 后，2026-11-15）

实测如实记录：探针 B 通过；探针 A 的**第一个子进程（config-a 基线版）
exit 1**，当时 stdout/stderr 均 DEVNULL，错误被吞无法定位。已修两点：

1. **ruff F401**：删除未使用导入 `time`。
2. **失败诊断**：子进程 stdout/stderr 改落临时日志文件；非零退出时
   pytest.fail 附两份日志的**限长尾部（各 ≤600 字符）**+ 配置目录标签
   （config-a/config-b），不再只见 exit code（与 gate_lock R10 同款
   口径；内容为合成路径下的探针脚本 traceback，无敏感信息）。

### 第三轮复测：APPDATA 白名单修正（codex 实测定位）

三测仍 1 failed / 1 passed——第二轮只撤了 `PYTHONNOUSERSITE`，但
codex 实测定位：**yaml 位于
`C:\Users\LENOVO\AppData\Roaming\Python\Python314\site-packages`，
Windows 上 Python 定位 user site 依赖 `%APPDATA%`，而探针环境白名单
不含 APPDATA** → 子进程仍找不到 user site。已修：`_ENV_KEYS` 追加
`APPDATA`（不传模型密钥；与接线测试白名单 APPDATA/LOCALAPPDATA/
USERPROFILE 口径一致）。PYTHONUTF8 / 临时 STORE_DB_PATH / 密钥隔离
保持不变。

**第二、三轮合并教训（供完整回归执行器环境策略决策）**：
- 子进程依赖可达性 = `PYTHONNOUSERSITE` 设置 × user site 定位链
  （Windows 上需要 APPDATA）两个环节，任一断即 ModuleNotFoundError；
  环境白名单的每一项删减都要用「子进程真实 import 链」验证，不能凭
  「金标这么写所以照抄」
- ~~金标 runner 疑点（白名单缺 APPDATA 应同炸）~~ **已撤回**（第四轮
  修正 #3）：金标在进程内经 `site.getusersitepackages()` 直取路径拼
  PYTHONPATH，不依赖 APPDATA 发现 user site；其当前机器可达性未实测，
  如实挂账、不作推断

**⚠️ 依赖非隔离风险注记（如实，交 codex 评审）**：
- 不设 PYTHONNOUSERSITE = 子进程可导入 user site 包——**依赖环境不再
  与主进程隔离**：user site 里被改/被投毒的包会影响探针（及任何沿用
  同策略的子进程）结果；本探针只读判定、无密钥，风险可接受，但
  **完整回归执行器（下一批）必须显式决策**：要么 venv/固定 site 路径
  真隔离，要么接受 user site 并把实际依赖清单写入结果行（manifest
  已含 `importlib.metadata.distributions()` 全量包清单，可作账）。
- **金标 runner 疑点**：`rule_candidate_validation.py:169-170` 同样设
  `PYTHONNOUSERSITE=1`——本机 yaml 在 user site 时它也应同炸；而金标
  此前实测通过，说明其通过时的 Python 环境 yaml 在系统 site（或另机/
  另 env）。**请 codex 核实金标 runner 在当前机器是否能复跑通过**；
  若不能，完整回归执行器的环境策略要连金标一起定，不能只修探针。
- API 密钥隔离**未放松**：env 白名单不变，密钥类变量不进子进程。

**契约核对（对照 checklist.py 原文，本轮已读）**：
- 签名：`run_checklist(text, category="procurement", *, configuration=None)`
  （checklist.py:457）——探针位置参数调用 ✓
- 返回：`{"category","category_label","policies","items"}`（:464-469）
  ——探针读 `result["items"]` ✓
- item schema：`_eval_item` base dict（:613-625）保证 na/需关注/通过/
  未找到全部分支返回项均含 `id`/`status`/`quote`（:627-737）——探针
  消费三键 ✓。注入方式与金标 runner 子进程同构（`from app.services
  import checklist; checklist.CONFIG_DIR = ...` 先打补丁再调用）✓

**exit 1 根因（已定位，如上）**：PYTHONNOUSERSITE=1 致 user site 的
PyYAML 不可达——非候选构造、非 fixture 编码问题（第一轮嫌疑排除）。
config-a 是仓库配置逐字节复制 + 金标同款注入方式，与既证事实一致。

## 交付内容（仅 1 个新文件，零既有代码改动）

### `tests/test_full_regression_probe.py`（2 个探针用例）

1. **探针 A：`test_probe_candidate_changes_real_rule_behavior`**
   （真实子进程，只读实证）：
   - 构造两个临时 CONFIG_DIR（复制全部现存品类配置）：A=procurement
     基线原样；B=基线+新增 existence 类探针检查项（id=`probe_injection`，
     segment 取基线已有分段，单一字面 pass 规则=从真实 fixture
     `fixtures/procurement_sample.txt` 提取的连续中文段 `re.escape` 后
     作 pattern——保证必然命中；配置须过 `load_checklist` 完整校验链）
   - 子进程（env 白名单无模型密钥、临时 STORE_DB_PATH）：
     `checklist.CONFIG_DIR = 临时目录` → `run_checklist(text,
     "procurement")`——**候选影响真实规则行为的同一入口**（走
     load_checklist 校验链，非直传 configuration 的旁路）
   - 三重断言：①A 无探针项、B 有（候选进入真实引擎）；②B 探针项
     判定「通过」且 quote 非空（真实命中坐标）；③A/B 其余检查项
     判定逐项一致（单检查项注入不扰动既有判定）
   - 清理：finally kill+wait；探针词前提不满足时如实 pytest.skip
2. **探针 B：`test_probe_config_dir_override_inventory`**（进程内静态
   扫描）：列出 `tests/*.py` 中含 `CONFIG_DIR` 的文件与行号（排除探针
   自身），断言清单非空（与 codex rg 已证实的
   test_audit2_batch2.py / test_rule_versions.py / test_rule_snapshot.py
   等在案事实互证），print 清单供交接引用；**不运行那些测试**、不改
   任何文件

**未触碰**（红线兑现）：`rule_full_regression_results`、
`rule_release_events`、`rule_evidence_generations`、publish/rollback、
任何 schema——探针零生产表写入、零既有代码改动。

## 设计结论（纸面，交 codex 评审；开发前交接 §完整回归范围设计）

- **固定回归集合（提案）**：tests/ 全集 − live/precheck 专项 −
  浏览器 E2E（marker 待 codex 定）− 本探针文件
- **可接受跳过**：34 skips 是基线事实（绑定旧版特定平台测试），
  **不设零 skip 门禁**；通过判据 = exit 0 + 全 passed + skipped ⊆
  白名单，且白名单校验**不止名称集合**：须同时核收集总数、必跑用例
  清单、逐项 skip 原因、xfail/xpass（意外 xpass 视为失败）、插件加载
  面；skipped ids 逐项记入结果行
- **注入覆盖边界（本轮实证对象，措辞按第四轮修正收窄）**：经 checklist
  服务读配置的路径受注入覆盖——目前仅在**受控独立进程里 procurement
  的一次 run_checklist** 实证（探针 A）；探针 B 清单只是逐用例核实
  线索（命中≠注入不生效：test_candidate_workspace 仅打印、
  test_rule_drafts 复制后可能继承；扫描有遗漏）——**不能断言全套
  测试均使用候选**，也不因清单断言任何套件「不敏感」；全量套件的
  候选敏感度=逐用例核实项（codex 裁定）
- **中断持久化占位（设计未实现）**：内存槽不能跨进程/扛崩溃宣称
  fail-closed；下一批提案 `rule_full_regression_jobs`（running+租约→
  完成/失败；租约过期→原子 abandoned+落闸），内存槽降级为同进程
  快路径；落闸口径（复用 require_validation_ready vs 独立控制行）
  为决策点

## 边界（如实，第四轮后更新）

- **已实测**（codex）：探针 2 passed in 2.91s + ruff/pyright 0——含
  环境修复版与说明性修改版两轮；首次失败与三轮修复历史见上方修订
  记录，原样保留
- 探针 B 是粗粒度引用扫描（文件含 CONFIG_DIR 即入清单），语义分类
  交 codex；探针 A 的「其余检查项判定一致」断言若因基线配置自身
  顺序差异失败，请回传完整 diff（不静默放行）
- 未验证：全量真实耗时、跳过白名单内容、jobs 表设计、金标 runner
  当前机器可达性——均为下一批凭本轮实证定参的前置
- 全程合成/临时数据；不提交、不推送、不部署

## 请 codex 后续审核（探针已收官，无需复跑）

1. 复核第四轮五点修正已如实落进探针说明与两份交接
2. 逐用例核实 CONFIG_DIR 线索清单（候选敏感/不敏感/需另行注入），
   并补扫描遗漏（间接引用、fixture 传参）
3. 对开发前交接四点设计给决策意见（范围、跳过白名单五要素、注入
   边界口径、中断占位表设计），确认后下一批施工完整回归执行器

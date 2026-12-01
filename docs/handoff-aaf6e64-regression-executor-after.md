# 开发后交接：候选规则回归实验执行器（独立小步，不写库不打开发布）

日期：2026-11-15　基线：`aaf6e64`　执行：Claude Code　测试执行：Codex
（本会话不运行命令；最终实测以「最终验收记录」为准）

## ✅ 最终验收记录（拆分后代码版本，2026-11-15）

- **资源/链接 3 测试**（`_bounded_config_manifest` 单元 + 运行后超量 +
  运行后符号链接）实测 **2 passed / 1 skipped / 74.78s**：符号链接用例
  因当前 Windows 无创建链接权限跳过——**链接拒绝路径未验证**；大文件
  拒绝已独立通过。
- **最终 ruff + pyright 0 错**。
- **版本归属（不冒称）**：拆分前代码实测 8 passed / 2 skipped /
  298.22s；「16 passed / 1 skipped」属更早代码版本（旧金标组合）——
  两者均**不是**拆分后代码的最终全量数字；拆分后仅上述 3 测试实测，
  其余用例未在该版本整体重跑。
- **未验证（如实，均为后续步骤）**：完整候选回归接线（落库+盖章+
  发布入口）、真实进程树异常、持久恢复（jobs/租约/落闸）、正式发布、
  全量回归。

## ⚠️ 第五轮修订（复测 7 passed 1 skipped 164.40s + 安全复核资源缺口，2026-11-15）

复测如实记录：基线修复后专项 **7 passed / 1 skipped / 164.40s**，
ruff + pyright **0 错**。独立安全复核资源缺口两点，修复（仅新执行器，
金标 `_config_manifest` 语义隔离不动）：

### 复测后测试拆分（实测数字按版本如实归属，见顶部最终验收记录）

独立审查指正：运行后超量与符号链接原为同一用例，链接权限缺失会整例
skip、连带掩盖大文件拒绝路径。已拆为两个互不影响独立用例：
- `test_executor_post_run_oversize_rejected`（仅 9MB 超量文件，不涉及
  链接权限——大文件校验必被执行）
- `test_executor_post_run_symlink_rejected`（仅符号链接；权限缺失时
  **仅本用例**如实 skip）

生产代码零改动，纯测试拆分。**注意**：此前记录的「拆分后 8 passed /
2 skipped / 298.22s」实为**拆分前代码**的组合数字（版本归属错误已更
正）；拆分后仅 3 个资源/链接测试实测（2 passed / 1 skipped / 74.78s，
见顶部最终验收记录），其余用例未在拆分后版本整体重跑，不冒称最终
全量。

1. **基线快照流式有界复制**：原实现每文件 `read_bytes()` 整体入内存
   后才查累计上限——改为**先按声明大小预检累计上限，拷贝中逐块复核**
   （单大文件不整体入内存）；快照后与工作区配置做有界指纹一致性核验
   （旧 `_config_entries_manifest` 双路径校验随之移除）。
2. **运行后有界指纹**：`initial_config`/`final_config`/基线复验全部
   改用新 `_bounded_config_manifest`（执行器专用，与金标语义隔离）：
   只取 checklist_*.yaml **普通文件**、拒符号链接/junction/非普通
   文件、文件数与累计大小有界、流式哈希、读取量与声明不符按中途变化
   拒绝——子进程改写副本 YAML（链接/超量）不再能爆内存或把副本外
   内容读进判定，拒绝时如实记新原因 `config_read_resource_limit`
   （final_config 置空、不通过）。**边界如实写入 scope 与 docstring**：
   前后哈希一致不证明运行中途文件未被改动，也不构成沙箱；硬链接别名
   与普通文件无法区分（内容仍被指纹绑定、超量仍被拒）。

### 补充测试

- `_bounded_config_manifest` 单元：单大文件（声明即拒）/累计超量/
  文件数超限/同名目录非普通文件拒/正常目录指纹稳定
- 端到端：stub 子进程运行后向副本写 9MB YAML + 符号链接（无权限时
  如实 skip）→ `config_read_resource_limit`、final_config 置空、
  不通过

## ⚠️ 第四轮修订（复测 16 passed 1 skipped 320.77s + 双审三点，2026-11-15；该数字属**当时代码版本**，非最终全量——见顶部最终验收记录）

复测如实记录：执行器与金标域测试 **16 passed / 1 skipped**（320.77s，
含多次全仓指纹扫描的如实耗时）、ruff 通过、pyright 1 error。三点修复：

1. **pyright 1 error**：测试故意传 str 给 `timeout_seconds` 验证运行期
   拒绝——已加精准静态豁免 `# type: ignore[arg-type]`（带目的注释）。
2. **基线与输入快照严格绑定**：基线快照不再经 `checklist.CONFIG_DIR`
   回读真实工作树（不受控链接风险）——改为**在写入候选之前**，从已
   校验的同一工作区配置（副本 manifest 原语已拒链接）安全复制，限制
   文件数（32）/字节（8MB）并 manifest 核验；测试在 stub 内直接证明
   绑定：基线快照不含探针项、工作区副本含、两者检查项集合恰差探针项。
3. **异常现场定位标识（如实记为未完成，不泄露路径）**：结果新增
   `run_state` 字段——安全完成=`completed`；超时/未知清场=
   `incomplete_preserved`（现场保留、未读取核验）；原因与 ids 均为
   符号/相对标识，不含文件系统路径。测试两路断言。

## ⚠️ 第三轮修订（复测 7 passed 1 skipped + 双独立审核四点，2026-11-15）

复测如实记录：**7 passed / 1 skipped**（非 Windows 拒绝用例在 Windows
上按 skipif 跳过）、ruff 通过。双审四点全部修复：

1. **基线快照入受控临时目录**：子进程基线对照参数不再指向真实工作树
   `source/config`——改为临时目录内 `config-baseline` 快照（仅复制
   基线 checklist yaml），staging 后 manifest 核验、运行后复验，漂移
   记 `baseline_snapshot_changed` 原因；超时路径不读取（见 #2）。
   测试在超时 stub 内断言基线参数不在真实工作树下且含基线配置。
2. **脏路径不读取**：超时/后代未清场/清理不确定时**不读取**
   result/meta/config——直接构造非通过结果（timed_out/
   exit_code_unknown/no_tests_collected/candidate_injection_unverified，
   `config_manifest_after=""`、完整性未核验），现场由 cleanup_safe
   保留；**安全完成路径元数据加大小上限**（新 `_read_bounded_meta`，
   超限/损坏按缺失处理如实入 injection_unverified）。测试直接证明：
   stub 预写合法 meta/result，超时路径未读取（collected==0、注入未验
   证才成立）。
3. **金标读取契约严格还原**：`_read_structured_result` 恢复为独立
   原实现（不接受 xpass 等新标签，行为与历史逐字一致）；执行器解析
   器 `_read_structured_outcomes` 按自身规则独立允许 xpass——两者
   不再共享实现，杜绝金标语义被连带改变。
4. **校验次序修正**：纯参数校验（时限/品类）先于平台拒绝——非
   Windows 上参数错误也先得 ValueError，平台错误仅对合法参数抛出。

## ⚠️ 第二轮修订（专项实测 + 独立双审五点，2026-11-15）

实测如实记录：**4 failed / 1 passed**——根因：`_read_structured_result`
按金标契约返回 **list**，执行器却按 dict 调 `.items()` 报错。独立双审
另发现五点结构性问题，全部修复：

1. **独立结构化映射读取，金标契约不破坏**：新增
   `_read_structured_outcomes(path)`（同一校验口径，返回
   collected/nodeid→结果映射/failed ids；额外允许 "xpass" 标签——金标
   Recorder 不产生该标签，`_read_structured_result` 改为其薄包装，
   签名与行为不变）。
2. **隔离工作区副本（复用 candidate_workspace）**：不再直接跑真实
   `_ROOT` 测试集——按 `prepare_candidate_workspace` 同一复制/校验
   序列（复用其 `_full_manifest_paths/_full_manifest_at/_bounded_digest/
   CandidateWorkspace.verify_integrity` 原语；副本同口径排除
   `.env/.env.*`、`.pyc`、链接），子进程 **cwd/sys.path/CONFIG_DIR 全部
   指向副本**，不回原配置、不读敏感文件。**未直接用其上下文管理器**
   （如实说明）：其 `TemporaryDirectory` 无法在超时/未知清场时保留
   现场，与本批「不删除可能仍在使用的副本」要求冲突——原语级复用 +
   `_gold_temporary_directory` 的 `cleanup_safe` 语义组合实现。
   **不声称网络/依赖沙箱**：外发与依赖边界未证明，scope 文案如实。
3. **非 Windows 明确拒绝**：执行器开头 `RuntimeError("…仅支持
   Windows（非 Windows 清场语义未实现，明确拒绝）")`；原先"直接
   subprocess 超时无法保证清场"的非 Windows 分支整体删除。
4. **超时/未知清场保留现场**：`cleanup_safe=False` → 临时目录（含
   工作区副本）不删除；完整性校验（verify_integrity）只在进程控制
   干净时执行，超时路径 `input_integrity_checked=False` 如实标注。
5. **skip/xfail/xpass 区分 + 全跳过不通过**：执行器 Recorder 分别
   标注 `skipped/xfail/xpass`（wasxfail+passed=xpass）；结果字段
   `skipped_tests/xfail_tests/xpass_tests` 分立，skipped_test_ids 带
   `::标签` 后缀；判据新增 `all_skipped_no_passing_tests`（通过数+
   xpass <1 一律不 passed）；基线 skips 仍不拦截但**任何 skip 不作为
   发布通过依据**写入 scope。**禁止称完整发布回归**：scope/注释/文档
   全部改为「候选规则回归实验执行」。
6. **输入指纹改为工作区完整性校验**：不再用
   `current_full_manifest()` 前后对比（双扫昂贵且与副本机制重复）——
   staging 时源/副本指纹三方一致（同 prepare_candidate_workspace），
   运行后 `workspace.verify_integrity()`（干净路径）检源/副本/候选
   字节漂移 → `input_manifest_changed`；字段改为
   `input_integrity_checked/ok`。

## 交付内容（1 个既有文件追加 + 1 个新测试文件 + 本文档）

### 1. `app/services/rule_candidate_validation.py`（追加，金标路径零改动）

- **`run_full_regression(candidate, *, timeout_seconds=1800)`**：
  Windows 专用（非 Windows 明确拒绝）；隔离工作区副本（见修订 #2）；
  注入校验（副本内候选文件 sha256 + `load_checklist` 完整校验链 +
  基线/候选行为对照只记录不判分）；范围=工作区内 `tests/` 减固定排除
  （live/precheck 两文件 + 探针），排除清单随结果返回；
  `_read_structured_outcomes` 映射读取；通过判据=无超时/清场中断 +
  exit 0 + collected>0 + 失败数 0 + **至少 1 个通过** + 完整性校验
  通过 + 配置目录前后一致 + 注入校验通过；任何不满足 →
  `not_passed_reasons` 逐条列明；`FullRegressionResult`（含
  xfail/xpass 分立字段、integrity 字段；scope 如实文案）。
  **零生产表写入、零发布入口。**
- 施工中自纠两处：注入元数据/完整性校验必须在临时目录上下文内
  （cleanup 后即删）；超时路径不核验完整性（保留现场不误报）。

### 2. `tests/test_full_regression_executor.py`（8 个用例，迷你套件真实子进程）

1. 正向：隔离副本内真实链路（候选经 `load_checklist` 进入实际被测
   路径）+ skip/xfail/xpass=0 区分 + 注入校验 + 完整性通过 + scope
   含「不构成完整发布回归」「不产出发布凭据」【Windows】
2. 失败如实记录（不伪造通过）【Windows】
3. **全跳过 → `all_skipped_no_passing_tests`，不 passed**【Windows】
4. **xfail=1/xpass=1 分立计数**（不混 plain skip）【Windows】
5. **完整性漂移**（patch verify_integrity 抛漂移错）→
   `input_manifest_changed`【Windows】
6. 参数校验（0/59/3601/True/"120"）
7. **非 Windows 明确拒绝**（RuntimeError「仅支持 Windows」）
8. 超时：不确定事件置位 + timed_out/exit_code_unknown/
   candidate_injection_unverified + integrity 未核验（保留现场）+
   finally 清理事件【Windows】

## 边界（如实，按 Codex 实测节点更新）

- **实测节点（Codex）**：专项执行器/金标域套件多轮实测（最新拆分后：
  资源/链接 3 测试 2 passed / 1 skipped / 74.78s，ruff + pyright 0；
  版本归属详见顶部最终验收记录）。拆分后代码**仅 3 个资源/链接测试
  实测**，其余用例未在该版本整体重跑——不冒称最终全量。
- 工作区副本 staging 与完整性校验含多次全仓指纹扫描（≤512MB 上限），
  实测单用例数十秒量级；指纹缓存为可能的下轮优化（需审核）。
- 首次真实全量跑未做；范围中浏览器 E2E 能否运行未实测（
  PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 与 conftest fixture 交互）——
  只影响收集/失败记录，不声称未验证范围。
- **CONFIG_DIR 自行改写的用例**：字符串命中只是**逐用例待核实的
  线索**，不据此断言任何用例"对候选不敏感"或"行为不变"——逐用例
  语义裁定仍待 codex 完成；副本内 conftest 行为未逐一核实。
- **明确未做（另步设计审核）**：结果写入 `rule_full_regression_results`
  + 盖章、发布入口接线、持久 jobs/租约/落闸、权限面、结果与发布表
  scope 字面（`complete_candidate_regression`）映射。
- 全程合成/临时数据；不提交、不推送、不部署。

## 剩余未验证项（Codex 已完成实测，无需复跑已测节点）

1. 拆分后代码的其余用例整体重跑（当前仅 3 个资源/链接测试在该版本
   实测）
2. 符号链接拒绝路径（当前 Windows 无创建链接权限，未验证）
3. 首次真实全量跑（真实耗时/浏览器 E2E 行为）
4. CONFIG_DIR 线索清单逐用例裁定 + 扫描遗漏补全
5. 「下一步」设计审核：落库+盖章、发布接线、持久 jobs/租约/落闸、
   权限面、结果与发布表 scope 字面（`complete_candidate_regression`）
   映射

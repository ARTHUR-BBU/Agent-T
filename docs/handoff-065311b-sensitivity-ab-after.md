# 开发后交接：M1 回归范围块——候选敏感性 A/B 负对照实证

日期：2026-11-15　基线：`065311b`　执行：Claude Code　测试执行：Codex
（本会话不运行命令——以下为代码层描述，**未经实跑**）

## ✅ 最终验证（Codex 复测，如实口径）

- **专项**：`tests/test_candidate_sensitivity_ab.py` **7 passed in
  103.83s**（4 参数化 A/B + 3 单元负例）；**Ruff 0 / Pyright 0**；
- **独立审核核实**：四个品类的基线引擎状态与目标金标 ID **匹配**
  （payment/early_termination/confidentiality_scope/subject 逐一核
  对通过）；**无新确定性阻断**；
- **边界（持续有效）**：敏感性实证仅覆盖 **4 个特定删除样例**
  （payment/early_termination/confidentiality_scope/subject 的移除
  型破坏）——**不能推广到任意候选或完整回归**（其他类型候选的敏感
  性未证明，加项型 B' 未做，留待裁定）；未观测网络与文件沙箱（环境
  白名单非沙箱，不声称绝无网络/密钥访问）；正式回归不得使用本试验
  结果；
- **历史失败保留如实**（首轮 4 passed/113.64s 假阳性阻断；第二轮
  3 passed 4 failed 移除型断言语义错误——均已在对应轮次如实记录并
  修复）；进度表未改写（待真实验收）。

## ⚠️ 第三轮修订（加强后实测 3 passed 4 failed：移除型断言语义错误）

4 条参数化用例全部 KeyError：预核 ① 对**移除型**破坏断言
`engine_items[item_id] != baseline_status`——目标项被移除后**不在**
判定清单，取值即 KeyError（独立审核临时真实引擎确认：4 品类损坏配
置均可加载且目标确实缺失——行为差异是「缺失」而非「状态翻转」）。
已修（验收不弱化，语义按移除型纠正）：

1. **预核 ① 拆为基线/破坏两跑**：a) 基线字节走同一合成引擎单跑——
   目标项**在场**且判定==预期基线状态（夹具/读数前提如实核实，不符
   即前提失效报错）；b) 破坏字节单跑——断言目标项 `item_id not in
   engine_broken`（行为差异=关键项缺失）；
2. **B 腿严格验证维持不变**：金标真实运行后仍按第二轮口径核验
   （`exit_code==1` + `collected>0` + `failed_test_ids` 含目标 ID
   （tisvc 前缀）+ `process_control=="windows_job"` +
   `process_control_uncertain() is False`）；
3. **ruff F401**：移除未使用的 `tempfile` 导入（配置目录一律走
   pytest `tmp_path`）。
4. 预期复测（Windows）：**7 passed**（4 参数化 + 3 单元负例）。

## ⚠️ 第二轮修订（首测 4 passed/113.64s + 独立审核假阳性阻断）

## ⚠️ 第二轮修订（首测 4 passed/113.64s + 独立审核假阳性阻断）

独立审核假阳性阻断全部修复（B 腿证据口径重写 + 沙箱措辞收窄）：

1. **旧 `exit_code != 0` 是假阳性**：None（超时/清场未知）、导入/收
   集错误、中断都会判成立。改为**精确失败签名**——新增可单测的
   `_assert_rule_sensitivity(result, *, expected_failed_test,
   uncertain)`：``exit_code == 1``（精确）+ ``collected_tests > 0``
   + ``failed_test_ids`` 包含**预先核实的目标金标测试 ID**（tisvc 参
   数化用前缀匹配）+ ``uncertain is False``。
2. **目标测试 ID 预先核实**（逐套件读过）：procurement=
   `test_procurement_gold_attention_items` / lease=
   `test_early_termination_binding_gold` / nda=
   `test_public_template_passes_where_appropriate` / tisvc=
   `test_gold_matrix_locked`（前缀）。
3. **损坏配置可加载 + 目标项确实变化的前置证明**：合成引擎单跑
   （独立子进程，临时 CONFIG_DIR 注入破坏后字节 → `load_checklist`
   完整校验链 + `run_checklist` 对该品类 fixture 判定）——目标项判
   定 ≠ 基线判定才继续金标 B 腿；加载失败=环境错误，不进入证据。
4. **清场受控核验**：``process_control == "windows_job"`` +
   ``process_control_uncertain() is False``；**非 Windows 整体
   skipif**（legacy_subprocess 不证明进程树清场——写明而非静默）。
5. **单元负例 3 条**（合成 GoldCheckResult）：timeout/清场未知拒、
   导入/收集错误拒（exit 2/零收集/失败清单不含目标）、参数化前缀形
   态接受——环境错误不充当规则敏感性证据。
6. **沙箱口径收窄**：docstring/交接删除「不访问…网络」类绝对化表
   述——环境白名单仅排除常见凭据类变量，**不是**网络/文件系统沙箱，
   不声称绝无网络/密钥访问。

### 预期复测

Windows：**7 passed**（4 参数化 + 3 单元负例）；非 Windows：4 条
skip + 3 passed。ruff/pyright 0。

## 首轮交付（历史记录）

## 交付内容（1 新测试文件；零生产改动、零脚手架扩张）

`tests/test_candidate_sensitivity_ab.py`（4 条参数化用例=4 品类，每
条 A/B 两腿共 8 次受控子进程金标运行）：

- **A 对照**：基线配置（未改字节）→ 真实金标入口 `run_gold_checks`
  （validate 同款路径）→ `passed=True` + `candidate_sha256==基线`
  （入口工作正常）；
- **B 负对照**：候选字节 = 基线 yaml **移除该品类金标断言依赖的关键
  检查项** → 同一入口**必须拒绝**：`passed=False` + `exit_code≠0` +
  `candidate_sha256==破坏后字节`（同路径字节绑定实证）——敏感性为
  **实证**，不由引擎入口推断。

关键项选取（逐套件读过，确定性断言）：procurement=payment（MUST_
ATTENTION 需关注）/ lease=early_termination（绑定断言 需关注 ≤74）/
nda=confidentiality_scope（public 模板必通过 + 候选形态 ids 前缀断
言）/ technical_service=subject（65 格矩阵全行 需关注）。

## 语义与边界（如实）

- **不假设所有候选都影响固定文本**：B 是工程化构造的必敏感候选；敏
  感性结论仅覆盖「破坏关键项类候选会被金标拒绝」这一实证事实；
- 全部仓库内合成 fixture 与规则配置；不访问真实合同/密钥/网络；不
  生产正式成绩；不接发布；**正式回归不得使用本试验结果**；
- **平台口径（写明而非静默）**：金标入口跨平台（非 Windows 走
  legacy_subprocess，`process_control` 字段如实区分）——本测试无需
  平台跳过；Windows-only 的完整回归执行器不在本块使用；
- 运行预算：8 次子进程运行，单次 timeout 300s（预计总时长数分钟）；
- 移除关键项即「破坏关键规则」：结构上 yaml 链路可加载（同探针 A
  实证的合法变更形态），行为上金标套件对该项有确定性断言。

## 请 codex 执行与审核

1. `python -X utf8 -m pytest -q tests/test_candidate_sensitivity_ab.py`
   + ruff + pyright（0 基线）；预计数分钟（8 次子进程）；
2. 复核：A 腿基线通过（门禁入口健康）；B 腿四品类全部拒绝（敏感实
   证）；candidate_sha256 双向绑定（基线/破坏后字节对应各自运行）；
   关键项选取与各金标套件断言的对应关系（逐套件抽查）；
3. 裁定：本文件是否纳入「必跑核心」候选证据层（范围文档 4.1 待定
   项），以及是否需要为四品类各补「加项型」B'（当前仅移除型，如实）。

# 开发后交接：M1 回归范围块——离线测试清单分析工具

日期：2026-11-15　基线：`b69f826`　执行：Claude Code　测试执行：Codex
（本会话不运行命令——以下为代码层描述，**未经实跑**）

## ✅ 最终验证（Codex 复测，如实口径）

- **专项**：`tests/test_list_analysis.py` **13 passed in 1.92s**；
  **Ruff 0 / Pyright 0**；
- **独立真实 pytest 临时样本复核**：带 -rs 与不带 -rs 两种形态下
  `completeness` 均= **unknown**；带 -rs 时工具正确识别 module skip
  ——与第四轮诚实语义一致；
- **未发现新确定性阻断**；
- **边界（持续有效）**：该工具**仅解析文本**——不能证明未显示的
  skip，**不能作为回归/发布凭据**；**真实完整回归未验收**；
- 历史失败记录保留如实（首轮 9 passed + pyright 1 错；第二轮真实形
  状阻断重写；第三轮 pyright 负向标记；第四轮完整性无条件 unknown
  ——均已在对应轮次如实记录并修复）；进度表未改写（待真实验收）。

## ⚠️ 第四轮修订（独立复核定稿：完整性无条件不可证）

独立复核真实合成复现：**1 正常测试 + 1 模块级 skip，`--collect-only
-q -rs` 退出 0**（输出含 SKIPPED），但旧工具仍报
`collection_complete=True`/`completeness=proven_complete`；且**不加
-rs 时 pytest 甚至不显示模块 skip、退出仍 0**——「文本+退出码」不能
证明收集完整。已修（诚实语义收窄）：

1. **删除一切自动完整性结论**：``collection_complete`` 字段删除；
   ``completeness`` **无条件 ``unknown``**（compare 返回常量+docstring
   声明）——完整性证明只有将来接入可信结构化报告或预期模块清单才可
   能实现，**当前不实现虚假证明**；
2. **事实字段分别提供**：``exit_success``（退出码==0 的观测事实，
   ≠完整）、``collection_errors_seen``/``module_skips_seen``（**已
   见**计数——未见不证明不存在）、``duplicates``/``unrecognized_
   total``/``node_sets_equal``——全部为观测事实，裁决属审查人；
3. **新增真实形状回归 2 例**：skip+exit0（SKIPPED 可见、计数如实、
   completeness=unknown）；无 -rs（skip 不显示、module_skips_seen=
   0 只是观测事实、completeness 仍 unknown）；既有用例同步收窄
   （空集+退出 5 亦 unknown）；
4. 模块 docstring/指纹声明同步收窄。

## ⚠️ 第三轮小修（复测 12 passed/ruff 0/pyright 剩 1 错）

## ⚠️ 第三轮小修（复测 12 passed/ruff 0/pyright 剩 1 错）

`test_file_input_requires_absolute_existing_path` 的负向用例（故意传
str 给 Path 参数）加精准 `# pyright: ignore[reportArgumentType]` 显
式标记——运行时 fail-fast 断言保留，pyright 清零。

## ⚠️ 第二轮修订（首测 9 passed/ruff 0/pyright 1 错 + 独立复核真实形状阻断）

独立复核以临时合成正常/模块级 pytest.skip/语法错误跑真实
`pytest --collect-only -q -rs`（退出码 2）实测输出形状，旧解析器三处
阻断全部修复（解析器重写）：

1. **真实形状识别**：
   - 收集错误标题为**下划线包围**且可在**行中**的
     ``ERROR collecting <path>``（旧 startswith 前缀匹配漏检）→
     改为「行内包含 + 提取路径 + 剥离下划线」→ unproven
     (collection_error)；
   - 模块级 skip 为 ``SKIPPED [n] <path>:<line>: <reason>``（旧完全
     未识别）→ 解析 [n]/行号剥离 → unproven (module_skip)；
   - **先判错误/skip，再判节点**（顺序修正——错误/skip 行可能含 ::
     混淆）。
2. **节点整行语法受限**：仅「``.py`` 结尾路径 + ``::``」行视为节点
   （真实 node id 形态）；任意含 ``::`` 的杂行 → unrecognized（不误
   当节点）。
3. **退出码显式输入 + fail-closed**：``analyze_collect_text(text, *,
   exit_code)`` 无默认值（缺失=TypeError）；bool/非整数/未知取值
   （已知仅 0/2/5）一律 ListAnalysisError；``exit_code != 0`` →
   ``collection_complete=False``。
4. **字段更名 + completeness 独立报告**：``equal`` → ``node_sets_
   equal``（仅表示节点集合相同）；新增 ``completeness``
   （``proven_complete``/``unproven``）——**节点集合相同不等于收集
   完整**（集合相等 + 退出码 2 → unproven，用例固化）；指纹 docstring
   同步声明「只覆盖节点集合，不证明收集完整或行为」。
5. **pyright 113 行**：预期错误类型用例改用 ``Any`` 形参注入（无需
   type: ignore 豁免）。
6. 测试重写为**真实 pytest 输出形状**合成文本（12 用例）：下划线包
   围错误标题、SKIPPED [n] 形态、伪节点行（非 .py 路径含 ::）→
   unrecognized、退出码三态 fail-closed、集合相等但 completeness=
   unproven 的固化用例；重复/坏数据安全处理维持。

## 首轮交付（历史记录）

## 交付内容（1 新独立模块 + 1 测试文件；零挂接、零生产改动）

### `app/services/collect_list_analysis.py`（新；命名不以 test_ 开头，
防 `pytest <dir>` 误收集；不被任何生产模块导入）

- `analyze_collect_text(text)`：逐行解析离线收集文本——
  `ERROR collecting <path>` / `SKIPPED collecting <path>` → `unproven`
  （**显式未证明范围**，排序去重）；含 `::` 行 → node 计数（去重排
  序 + **重复准确报告**）；汇总/分隔线白名单忽略；其余非空行 →
  `unrecognized`（限长 200/限量 50，**total 如实**，不静默丢弃）；
- `compare_to_expected(analysis, expected)`：缺失/新增**准确列表**+
  equal 布尔；expected 非法条目（无 `::`/非字符串）fail-fast；
- `list_fingerprint(nodes)`：去重排序后 sha256（顺序无关）；
- `analyze_collect_file(path)`：绝对路径 + 存在 + ≤10MB 校验；utf-8
  errors=replace（异常内容进 unrecognized）；**无环境变量回退**。

### 红线落实（docstring 内置）

清单**不是测试执行结果**（不证明通过/失败/行为）；不运行 pytest、
不触网、不读写数据库、不访问真实合同/密钥；比较只报差异不做裁决。

### `tests/test_list_analysis.py`（9 用例，全合成输入）

基本解析（去重排序/参数化 node id 含空格/重复报告）、收集错误与模
块级 skip → unproven、缺失/新增准确报告、非法 expected 拒、异常内
容如实上报（不静默丢弃）、unrecognized 限量但总量如实、指纹顺序无
关/集合敏感、文件输入路径校验（相对/缺失拒；临时合成文件读通）、
空输入与非文本拒。

## 边界（如实）

- 解析器对真实 `--collect-only` 输出的兼容性以合成用例+Codex 实测
  核对为准（本会话未运行 pytest）；
- 工具零挂接：不被任何生产模块导入（如需逆向守卫固化，留 Codex 裁
  定，本块不加）；
- 本会话不运行命令；交 Codex 实测。

## 请 codex 执行与审核

1. `python -X utf8 -m pytest -q tests/test_list_analysis.py` + ruff +
   pyright（app 含新模块应 0 错）；
2. 复核：解析器形态与真实 `--collect-only -q` 输出的一致性（可用一
   次真实收集文本粘进合成用例核对，或裁定补用例）；unproven「显式
   未证明范围」语义；红线（无网络/无库/无 pytest 运行）；
3. 裁定：是否为该工具加「零生产调用」逆向守卫（模式同实验服务）。

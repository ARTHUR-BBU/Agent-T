# 开发前交接：M1 回归范围块——离线测试清单分析工具

日期：2026-11-15　基线：`b69f826`　执行：Claude Code
（本会话不运行命令、不提交；本块不接正式发布、不修改生产代码——新
增独立模块为工具本体）

## 目标（boss 指令拆解）

`pytest --collect-only` 仍会导入测试模块，**不能声称不碰生产数据或
不外发**——故先建一个**可审查的独立清单分析工具**（不接正式发布）：

- 输入：调用方**明确指定**的离线 pytest 收集文本或合成清单文件（绝
  对路径，无环境变量回退）；
- 只做**解析/校验/统计**：固定 node ID 去重排序、识别收集错误/模块
  级 skip 的显式未证明范围、哈希与预期集合比较、缺失/新增准确报告；
- 红线：清单**不是测试执行结果**（不证明任何通过/失败/行为）；不
  运行 pytest、不触网、不读写数据库、不读取真实合同/密钥。

## 现状核实（已读）

- 收集文本形态（`--collect-only -q`）：node id 行含 `::`；模块级错
  误/跳过呈 `ERROR collecting <path>` / 收集期 Skipped；汇总行
  「N tests collected in …」；traceback 明细行会落入杂项。
- `candidate_workspace._full_manifest_at` 同源事实沿用 M1 第四块。
- 守卫面：新模块不导入 rule_regression_jobs/experiment → 不触及正
  向白名单/逆向守卫。
- 命名规避：模块**不以 `test_` 开头**（防 `pytest <dir>` 误收集），
  定名 `app/services/collect_list_analysis.py`（零挂接：无路由、无
  服务依赖、不被任何生产模块导入）。

## 设计

`app/services/collect_list_analysis.py`：

- `analyze_collect_text(text)`：逐行解析——`ERROR collecting <path>`
  → unproven(collection_error)；`SKIPPED collecting <path>` →
  unproven(module_skip)；含 `::` 行 → node 计数（去重排序+重复显式
  报告）；汇总/分隔线忽略；其余非空行 → unrecognized（限长限量如
  实上报，不静默丢弃）；
- `compare_to_expected(analysis, expected)`：缺失/新增**准确列表** +
  equal 布尔；expected 须为含 `::` 的 node id 列表（否则 fail-fast
  ValueError）；
- `list_fingerprint(nodes)`：去重排序后 sha256（顺序无关）；
- `analyze_collect_file(path)`：绝对路径+存在+≤10MB 校验后读文本
  解析（utf-8，errors=replace，异常内容进 unrecognized）。

## 测试计划（`tests/test_list_analysis.py`，全合成输入）

基本解析/重复/收集错误/模块级 skip/缺失新增准确报告/异常内容（杂
行+非法 expected）/指纹（顺序无关、异集合异指纹）/文件输入（相对路
径拒、缺失拒、临时合成文件读通）。零生产数据、零网络、零 pytest 运
行。

## 边界（如实）

- 清单非执行结果；解析器对真实 `--collect-only` 输出的兼容性以合成
  用例+Codex 实测核对为准（本会话不运行）；
- 工具零挂接：不被任何生产模块导入（可由既有逆向守卫模式后续核验
  ，本块不加新守卫——避免范围膨胀，留 Codex 裁定）。

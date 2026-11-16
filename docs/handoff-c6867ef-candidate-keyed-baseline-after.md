# 开发后交接：M1 基线按候选身份键控（闭合「不同候选共用基线」缺口）

日期：2026-11-17　基线：`c6867ef`　执行：Claude Code（含实跑）

## 交付内容（2 服务文件 + 3 测试文件）

1. **`app/services/rule_regression_baseline.py`**：
   - 基线键扩为**三元组** (scope_sha256, input_manifest_sha256,
     **candidate_sha256**)；收集落档表同步加 candidate_sha256 列（落
     档行自描述候选身份，审计可脱离任务行核对）；
   - `freeze_expected_nodeids`/`get_expected_baseline`/`get_expected_
     nodeids`/`record_collected_nodeids` 均要求候选摘要（**无缺省入口
     ——不存在绕过逐候选冻结的调用形态**；`_validate_keys` 非法/缺省
     拒绝）；
   - docstring 键值口径重写：三元组锚定「该输入环境下、该候选字节」
     的必跑集合；不同候选不共用基线——候选会改变收集集合也必须逐一
     冻结才能开跑；若候选不影响收集，逐候选冻结为**安全方向的冗余**
     （如实记录）；工作树指纹与候选摘要语义不同（环境状态 vs 候选字
     节），列名区分；
   - **存量库 fail-closed**：结构较初版加列——旧 schema 库在
     `ensure_tables` 逐字比对处 RuntimeError（需离线核查），任何写入
     前拒绝，旧行原样保留（不自动升级、不删除不改写；离线重建/再冻
     结流程挂账）；迁移参考 DDL 同源自动更新。
2. **`app/services/rule_regression_experiment.py`**：开始门以三元组查
   基线——候选摘要来自**事务内已核验的候选行**（`_candidate` 内容哈
   希校验），**键查得即证明「冻结的候选字节 == 本次实验候选字节」**
   （可验证输入绑定）；基线清单摘要继续绑任务证据；结束事务以**同三
   元组**重查+摘要复核（错候选/中途覆盖/损坏/缺失 → abandoned 持久
   阻断）；完成落档带候选摘要。docstring 同步。
3. **`tests/test_rule_regression_baseline.py`**（+3 用例 → 23）：
   - 冻结/读取往返扩展：同环境两候选**独立两行互不影响**、错候选查
     得 None、非法候选摘要拒绝；
   - `test_wrong_candidate_baseline_abandons`（服务级）：运行中正确候
     选行被删、只留另一候选基线 → 结束重查 None → abandoned + 零落
     档；
   - `test_legacy_baseline_schema_fails_closed`：初版两列键 schema +
     存量行 → ensure_tables 拒绝（任何写入前），**旧行原样**（字节级
     断言）。
4. **`tests/test_account_review_migration.py`**：保留数据用例升级为三
   元组（候选键列随迁移保留、副本核验）；**新增
   `test_migration_rejects_legacy_baseline_schema`**：旧 schema 源库
   → 迁移「结构不受支持」拒绝、目标不产生、**源库字节原样**、存量行
   原样。
5. **`tests/test_rule_regression_experiment.py`**：夹具/真实链冻结调
   用适配三元组（夹具用真实候选内容摘要）。

## 实测结果（Claude 实跑，合成隔离数据）

| 命令 | 退出码 | 结果 |
|---|---|---|
| `pytest tests/test_rule_regression_baseline.py tests/test_account_review_migration.py -q` | **0** | **43 passed（113.52s）** |
| 五专项合并 `-q` | **0** | **77 passed（269.04s）** 零回归 |
| `python -m ruff check app tests` | **0** | All checks passed |
| `python -m pyright`（5 个触碰文件） | **0** | 0 errors |
| `git diff --check` | **0** | 仅 LF/CRLF 信息性提示 |

## 边界（如实）

- **逐候选冻结的内容来源仍是维护函数直连**（来源审批未实现，挂账）
  ——键控闭合解决的是「不同候选共用基线」的结构缺口，**不解决冻结内
  容的可信生成**；只能称实验对照清单，不得称可信正式基线；
- 旧 schema 存量库**无自动升级路径**：实验在该库上拒绝（任务零产生）
  ，旧行保留；**旧结构迁移必须另行设计**（独立块，挂账——本块只有
  fail-closed 拒绝，没有任何升级/转换代码）；
- **存量存在与否未经盘点**（更正：此前「无生产存量」说法未经盘点证
  实，已删除）——不能断言旧结构库不存在；任何旧结构库在本块运行时
  与迁移路径均被拒绝且数据不被触碰（独立复核已实证，见下）；
- **独立复核记录（Codex，2026-11-17）**：用真实 `c6867ef` 旧代码创建
  两张旧表及历史行 → 新版运行时与迁移均拒绝；源库 SHA256 不变、无目
  标产生（独立测试退出 0）——与本块合成用例
  （`test_legacy_baseline_schema_fails_closed` /
  `test_migration_rejects_legacy_baseline_schema`）结论一致；
- 摘要只检偶然损坏不防恶意改库、库外锚定挂账、ABA/逐项 skip 原因比
  对挂账——均沿 fix2/fix3 口径；
- **不写正式成绩表、不接发布、不改发布/安全闸**；交付计划 M1 条目不
  划掉。

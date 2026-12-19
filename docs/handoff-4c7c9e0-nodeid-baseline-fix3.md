# 修复轮③交接：独立审核剩余 64KB 边界（展示明细有界化）

日期：2026-11-17　基线：`4c7c9e0`（组件仍在工作树未提交）　执行：Claude Code（含实跑）

## 核实与修复

**确认**：`asdict(result)` 虽已摘除三份完整 nodeid 列表，仍原样含
`skipped_test_ids`（50 条上限 × 每条约 2048 字符 ≈ 103KB）与
`failed_test_ids`（20 条 × 256 ≈ 5.3KB，临界）——`finish_job` 的
`_bounded_json`（`_JSON_MAX_BYTES = 65536`）超限抛 ValueError → 整事
务回滚 → 任务滞留 running。真实大套件/长参数化 nodeid 必触发。

**修复（`bounded_display_prefix`，`rule_regression_baseline`）**：
- 任务行展示明细按**序列化字节预算**（4KB/份，64KB 行内保守预算）保
  留**完整项前缀**——不截断单项、中间不跳项，预算耗尽即停；
- 全量完整性经 `count` + `sequence_digest`（保留顺序与重复）+ 
  `truncated` 标记锚定入行：`failed_test_ids_count/_sha256/_truncated`
  与 `skipped_test_ids_count/_sha256/_truncated` 六个新字段；
- **真实失败语义不删**：`not_passed_reasons`、各结果计数、
  `passed`、全集合摘要（`collected_scope_sha256`）与 skip/xfail 全集
  合摘要/计数均如实入行；有界化只作用于展示前缀；
- 服务 docstring 同步更新口径。

## 测试（3 条新增，全部合成隔离数据）

1. **纯函数直测**：预算内全保留；耗尽即停；前缀项均为完整项（不截
   断单项/不跳项）；全量计数/摘要/截断标记如实；空列表/全量摘要。
2. **真实子进程 + 长参数化 nodeid**（mini 仓：55 条 ~1400 字符参数化
   skip + 长 xfail + 长 xpass（xfail 标记）+ 长 failed）：执行器如实
   上报——skipped_tests=55、skipped_test_ids 50 上限截断且每项完整
   （>1400 字符）、skipped_or_xfail_nodeids 全集合 56 条不截断、
   failed 明细如实、unapproved_skip/tests_failed_or_unreported 语义
   不变、run_state completed、全集合摘要锚定。
3. **服务收尾负例→正例**：50 条 ×~1450 skipped_test_ids + 20 条
   failed_test_ids（用例前提断言：原样 asdict >64KB）→ **completed
   正常收尾**（passed=False 如实，非回滚 running）、任务行 <64KB、
   六个有界字段落行（计数=全量、摘要=全量序列摘要、truncated=True、
   前缀项完整）、完整收集集合持久落档。

## 实测结果（Claude 实跑，隔离临时库合成数据）

| 命令 | 退出码 | 结果 |
|---|---|---|
| `pytest tests/test_rule_regression_baseline.py -q` | **0** | **20 passed（54.38s）** |
| 五专项合并 `-q` | **0** | **74 passed（247.99s）** 零回归 |
| `python -m ruff check app tests` | **0** | All checks passed（首轮 F541 无占位符 f-string，--fix 后通过） |
| `python -m pyright`（3 个本轮触碰文件） | **0** | 0 errors |
| `git diff --check` | **0** | 仅 LF/CRLF 信息性提示 |

## 边界（如实）

- 展示前缀的全量列表**不落任何持久表**（failed/skipped 明细仅有计数
  +摘要锚定；skipped/xfail 全集合另有 `skipped_or_xfail_nodeids` 摘要
  +计数）——脱离任务行后无法重算全量明细本身，只能核对其完整性；
  明细级全量落档仍挂账；
- `bounded_display_prefix` 的预算是保守值（4KB/份）；单项超预算的异
  常输入会被跳过（前缀可能为空、truncated=True）——执行器读取层已
  把单项界在 ~2054 字节，该分支正常不会触发；
- 其余边界沿 fix/fix2 两轮：审批流程挂账、摘要只检偶然损坏不防恶意
  改库、候选影响收集集合的键设计缺口挂账、组件实验性质、不写正式成
  绩、不接发布。

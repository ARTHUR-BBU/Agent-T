# 开发后交接：A 两小修 + 施工卡B（恢复代次链接线）——codex 四轮复测全绿收官

日期：2026-11-15　基线：`7490240`（本批未提交、未推送）　执行：Claude Code
测试执行：Codex 独立实跑

## ✅ 最终测试结果（codex 独立实跑，替换此前"未运行"表述）

- `tests/test_rule_recovery_generation.py + test_rule_recovery_ledger.py +
  test_rule_review_ledger.py` → **42 passed** in 60.69s
- `tests/test_rule_validation_service.py + test_rule_release.py +
  tests/test_account_review_migration.py` → **50 passed** in 154.53s
- 本轮改动 Python 及测试 **Ruff 通过**；独立审核：**无明显代次门禁绕过**

### 修复迭代记录（均已修改后通过）

| 轮次 | 结果 | 根因与修复 |
|---|---|---|
| 首测 | 6 failed / 16 passed | 测试夹具缺 `rule_validation_recovery_log`/`rule_full_regression_results`，上游先构造验证/发布服务建全账本域 |
| 二测 | 1 failed / 28 passed | get() 恢复前已 approve 应显示「已审核」；Ruff F841 未使用变量 |
| 三测 | 2 failed / 40 passed | 非 versioned approve 的盖章条件与构造条件不一致（`decision=="approve"` vs `versioned and approve`）→ 对齐 |
| 终测 | 42 + 50 passed，Ruff 通过 | — |

## 本批最终内容

### 生产改动（4 文件）

1. `rule_validation_service.py`：恢复账本两表+启用标记（fail-closed 四态一致性、
   缺**原有**触发器/标记行/未知触发器一律拒绝、不自动修复损坏库）；
   `stamp_evidence`/`evidence_stamp`/`unlock_generation`；validate() 开始绑定
   代次、完成比对（期间恢复→结果作废+任务 failed）→结果落库盖 'validation' 章
2. `rule_review_ledger.py`：versioned+approve 同事务盖章+核验金标章代次（恢复后
   旧金标不能配新审核）；**reject 不构造账本、不盖章不查章**（账本损坏仍可退回）；
   get() 过期如实展示、approved 纳章、外部计算后二次读取复查代次
3. `rule_release.py`：发布代次核验——代次 0 放行未盖章存量证据；代次>0 时金标/
   审核/完整回归按 (id,kind) 验章=当前代次；完整回归无真实生产者 → 恢复后发布
   **事实性关闭（如实约束，未伪造）**
4. `account_review_migration.py`：迁移纳入账本域检查——两表缺一、标记与账本
   不一致、标记行缺失、账本脱离验证三表 → 一律拒绝迁移

### 关键设计裁定记录

- **自动补装撤销**（codex 二轮）：被删触发器与旧版不可区分，补装会掩盖保护
  丢失；缺触发器=损坏，fail-closed。**三轮后 7490240 建库 DDL 与当前完全一致，
  该版本库直接启动、代次与数据保留，无需迁移**（注释已纠正）
- **no_replace 触发器撤下**（codex 三轮）：会使 7490240 合法库无法启动，妨碍
  本机演示；直接 SQL REPLACE 防护**未解决，如实记档**（见边界）
- 测试错误构造修正：wrong_kind 章改为构造性写入（evidence_id 是主键，重复
  插入必被拦）；夹具补建账本域与完整回归表

### 测试改动（2 文件）

- `test_rule_recovery_generation.py`（16 项）：代次0放行、恢复后旧证据拒绝、
  恢复后重测重审盖章、二次恢复作废、验证期间代次变化作废、错类型章、
  发布卡在完整回归、审核盖章回滚、get() 三态、风险闸下退回、盖章失败退回、
  账本损坏退回
- `test_rule_recovery_ledger.py`（19 项）：建表/追加式/约束、7490240 兼容+
  代次保留、损坏布局拒绝、未知触发器拒绝、标记重复主键拦截、构造失败回滚、
  旧库升级逐字节契约、迁移两路径

## 尚未完成/边界（如实挂账）

1. **全量回归未重跑**（本批仅针对性套件；rule 域其余套件与全量待跑）
2. **真实完整候选回归无生产者**：`rule_full_regression_results` 无真实生产
   写入路径，恢复后发布事实性关闭；演示如实标注「未完成」
3. **真实多进程恢复未验收**：施工卡C（离线恢复工具+双进程/强杀/租约演练）
   未实现；「期间代次变化」当前为防御性校验
4. **数据库管理权限 REPLACE 防护边界**：标记表仅 no_update/no_delete 保护；
   直接 SQL 的 INSERT OR REPLACE（recursive_triggers=OFF 下隐式删除绕过
   DELETE 触发器）不在普通应用权限防护范围，**未解决，如实记档**
5. **账本结构损坏时**：后端退回报审可用（已测试），但**页面列表/详情可能
   报错**（get() 在 versioned 路径仍构造验证服务，损坏库会抛错）——前端
   表现未验证，待演示前核查
6. 工具链漂移：pyright 1.1.414 / Python 3.14.2 存量 13 错（@3af1403 干净
   worktree 对照确认与本批无关），按 codex 指示只记录不固定版本
7. Linux / 部署未验证；本批未提交未推送（按指示）

相关：`docs/handoff-20261115-generation-b-before.md`（开发前设计与测试计划）

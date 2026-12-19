# 开发前交接：离线风险闸**只读诊断**（安全恢复 v4 第一小块）

日期：2026-11-15　基线：`64aecbf`（真实浏览器演示 7 passed 已固定提交，未推送）
执行：Claude Code　测试执行：Codex（本会话无法运行命令）

## 现有代码审读结论（与本块相关）

- 闸的持久状态 = `rule_validation_control` 行（blocked/reason/updated_at/
  last_job_id/recovery_generation 语义经施工卡 A/B）；账本域 =
  `rule_validation_recovery_log` + `rule_evidence_generations` + 启用标记表 +
  8 支预期触发器（`_RECOVERY_EXPECTED_TRIGGERS`）；事故 job = `last_job_id`
  对应 `rule_validation_jobs` 行；guard `validation_state(conn)` 已有
  ready/blocked/unknown 判定语义（两表全缺=ready、缺一=blocked）。
- 全新裸库缺 `rule_active_versions` 等表时 `read_trial_versions` 503——
  说明"裸库/半结构"是真实可达状态，诊断必须如实分级报告而非假定齐全。
- 现无任何只读诊断入口；安全恢复 v4 的解锁/迁移均未实现。

## 本块范围（只读诊断，明确不做的事）

**做**：新模块 `app/services/rule_validation_diagnosis.py`，函数
`diagnose_gate(db_path) -> dict`（JSON 可序列化）：
- `db_path` **必显式传入**（必选参数、须绝对路径）——不读 `ACCOUNT_DB_PATH`
  等任何环境变量做回退；库不存在/是目录/非文件 → 直接拒绝
- sqlite **只读**（`mode=ro` + `PRAGMA query_only=ON` + `trusted_schema=OFF`），
  绝不建库、绝不写库；不经 `AccountStore` 构造器（其会建表）
- 报告：结构完备性（验证三表/账本三件/标记行/预期触发器缺失/未知触发器）、
  闸状态（blocked/reason/updated_at/last_job_id + guard 语义 verdict）、
  事故 job（last_job_id 解析：状态/时间/租约是否过期/候选与操作者 id）、
  running 任务（上限 50，含租约过期标记）、各状态 job 计数、恢复代次与
  盖章计数、integrity quick_check 结果
- **固定边界文案**（每份报告必带）：只读不构成进程清场证明；TEMP 工作区
  未核验；不构成可安全解锁依据（解锁受控流程未实现）；服务进程内存标志
  不可见
**不做**：解锁、删除/清理、迁移、重启机器、访问真实数据库；不输出
token/合同内容/密钥（不读 `account_sessions`，不读候选 content/baseline
字节）；不声称进程清场或可安全解锁。

（R7 修订：原「绝不创建或变更目标文件」表述收紧——mode=ro/query_only
不保证 WAL 附属文件（-wal/-shm）不动，实现与文档改为「主库文件不写入；
WAL 附属文件可能创建或更新」，并附 WAL 实测；详见 after 文档。）

## 测试计划（新文件 tests/test_rule_validation_diagnosis.py，合成库）

数据库不存在（拒绝且**不创建文件**）/相对路径/目录；空库（无表）；坏结构
（无关表库 + 非SQLite 文件）；锁定（blocked=1 后报告）；正在运行（触发器
约束下恰一条 running + 租约过期标记）；事故 job 解析；账本代次计数；
**两次诊断目标文件字节不变**；**正确区分显式路径与 ACCOUNT_DB_PATH**
（环境变量指向另一库不影响诊断结果）；输出不含 token。

## 不破坏既有功能

纯新增模块，不 import 触发建表的构造器路径（只 import 触发器期望表等
常量与 guard 函数）；既有测试不受影响。

## 边界（如实）

本块**未实现**恢复/解锁、正式发布、完整回归生产者；诊断对"进程与工作区
现场"无法核验（固定边界文案）；本会话未运行任何命令，全部未经实跑。

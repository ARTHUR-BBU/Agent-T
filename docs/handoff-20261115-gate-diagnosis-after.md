# 开发后交接：离线风险闸**只读诊断**（安全恢复 v4 第一小块）——✅ 收口

日期：2026-11-15　基线：`64aecbf`　执行：Claude Code　测试执行：Codex 独立实跑

## ✅ 最终测试结果（codex 实跑）

`tests/test_rule_validation_diagnosis.py` → **17 passed in 13.40s，退出码 0**；
**Ruff 通过**；含 **WAL 持写连接验证**（打开中的写连接 + 未 checkpoint 的
最新提交值，诊断可见且主库 SHA256 不变）。

### 纠正过程（如实记录）

| 轮次 | 结果 | 定位的问题与修复 |
|---|---|---|
| 初次实跑 | 7 failed / 3 passed | row_factory 缺失；测试插入缺合法候选外键、completed 直插被触发器阻止（改合法 running→abandoned 过渡）；guard/总体判定拆分；reason 白名单；WAL 表述收紧 |
| 修后复跑 | 1 failed / 12 passed | `_job_brief` 缺 `exists: True`——契约对齐（查到/挂空两形态统一） |
| 安全复审 | 四点收口 | 账本全缺=unknown 绝不 ready；缺列统一安全查询；触发器仅名称核验；WAL 测试强化（打开写连接+主库 SHA） |
| 安全复核 | 两点收口 | marker 缺列走 `_safe` 统一 unknown；失败报告统一 overall/guard_state unknown |
| **最终** | **17 passed** | Ruff 通过；含 WAL 持写连接验证 |

## 交付内容（纯新增 2 文件，无既有代码改动）

### 1. `app/services/rule_validation_diagnosis.py`：`diagnose_gate(db_path) -> dict`

- **显式路径**：必选参数、须绝对路径；不读 `ACCOUNT_DB_PATH` 等任何环境
  变量做回退；不存在 → 拒绝且不创建文件；目录/非文件 → 拒绝
- **只读**：`mode=ro` + `query_only` + `trusted_schema=OFF` + 只读事务；
  不经 `AccountStore` 等会建表的构造器；**主库文件不写入**（快照哈希测试
  锁定）；WAL 附属文件（-wal/-shm）可能创建或更新——**如实限定，不用
  immutable=1**（会忽略 WAL 读到过期内容）
- **报告**：`guard_state`（guard 原样）与 `overall`（诊断总体）分离；
  结构完备性（含 damage/query issues 清单）；闸状态（reason 白名单回显，
  未知原因不回显原文）；事故 job（查到=`exists:true`+完整字段；挂空=
  `exists:false`+「无法核验」注记）；running（上限 50+截断标注+租约过期
  标记）；四状态计数；恢复代次/盖章计数/标记时间；integrity quick_check
- **失败统一口径**：连接失败、非 SQLite、缺列——`overall`/`guard_state`
  一律 `unknown`，错误只含异常类名，不含底层明细
- **固定边界文案**（每份报告必带）：只读≠进程清场证明；TEMP 未核验；
  不构成可安全解锁依据（受控流程未实现）；内存标志不可见；WAL 附属文件
  限定；触发器仅名称核验不构成防护已验证
- **不输出** token/合同内容/密钥：不读 `account_sessions`，不读候选
  content/baseline 字节；错误信息只含异常类名

### 2. `tests/test_rule_validation_diagnosis.py`（17 项）

拒绝三态且不创建文件；非 SQLite 文件（统一 unknown + 无底层明细）；空/
无关库 unknown；部分表 invalid；**恢复账本全缺 unknown 待确认**；**缺列
安全 unknown**；**marker 缺列安全 unknown**；锁定（已知/未知原因两态，
未知不回显）；唯一 running；合法过渡事故 job；挂空无法核验；主库字节
不变；**WAL 持写连接最新值可见 + 主库 SHA 不变**；显式路径与
ACCOUNT_DB_PATH 区分；无 token 泄漏。

### 总体判定最终语义（汇总）

| 场景 | guard_state | overall |
|---|---|---|
| 三表齐 + 账本齐 + 无异常 | ready/blocked/running | 同 guard |
| 验证三表缺一 | 照报 | invalid |
| 恢复账本部分缺失/标记行缺失/触发器异常 | 照报 | invalid |
| 验证三表齐但恢复账本全缺 | 照报（可能 ready） | **unknown（待确认）** |
| 验证域全缺（空/无关库） | 照报（可能 ready） | **unknown（待确认）** |
| 缺列等无法解读 | unknown | **unknown** |
| integrity 非 ok / 非 SQLite / 连接失败 | unknown | invalid / **unknown（不可读）** |

### 与既有约定的一致性

- 触发器/表期望与 guard 判定从 `rule_validation_service`/`rule_validation_guard`
  导入——诊断口径同一来源，不另立判定
- 只读连接绕过一切构造器（无建表副作用）；不改任何生产文件与安全边界

### 安全收口记录（codex 独立安全复审，全部落实）

1. 三表齐但恢复账本全缺 → unknown 绝不 ready（无法区分未初始化旧库与
   账本整体丢失，待确认）；guard 原样照报
2. 缺列/无法解读统一 `_safe` 安全查询 → unknown，与损坏（invalid）分开；
   连接失败统一字段口径
3. 触发器仅名称核验声明（内容未验证，不构成防护已验证）
4. WAL 测试强化：持写连接 + 未 checkpoint 最新值可见 + 主库 SHA 不变

## 本步**未实现**（如实保留）

- **恢复/解锁**：受控离线恢复流程与解锁能力未实现——本诊断**不构成可
  安全解锁的依据**（每份报告固定声明）
- **正式发布**：未实现（完整回归生产者缺失，发布事实性关闭）
- **CLI**：无命令行入口（本阶段仅服务函数 `diagnose_gate`，调用方显式传路径）
- **进程清场**：事故进程/子进程是否退出**无法核验**；TEMP 工作区未核验
  ——固定边界文案声明
- **WAL sidecar 限制**：只读模式下 `-wal`/`-shm` 附属文件仍可能被创建或
  更新（主库文件不写入；已实测并如实声明）
- Linux / 部署 / 真实数据库未验证；工具链漂移 13 错挂账在案（与本批无关）

## 状态

诊断专项收口：**17 passed**（codex 实跑）、Ruff 通过、安全复审四点+复核
两点全部落实。本批代码未提交（等老板/codex 指示提交），未推送、未部署。
下一小块（按安全恢复 v4 顺序）待 codex/老板指示后另行开工。

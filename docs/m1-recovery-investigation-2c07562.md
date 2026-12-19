# M1 恢复设计前置查证（只读）与最小受控恢复方案

> ## ⛔ Codex 裁定否决（2026-11-15，效力高于本文任何「方案」章节）
>
> 本文第三节 3.2/3.3 中凡以「**恢复代次推进**」或「**管理员风险接受
> （residual_risk_accepted）**」**替代旧现场清场证明**的方案（含工
> 具 A 的解锁路径、3.3-1 的「代次推进=策略性失效化」、3.3-4 的风险
> 接受轨迹）已被 **Codex 明确否决**：两者都**不能证明残留进程已结
> 束**。**裁定：无法核验的场景继续阻断；不做处置/解锁工具**（工具
> A/B 均不实施）。本文档保留仅作查证事实（第一、二节）与审核记录，
> 第三节的对应内容**不得作为下一步方案**引用或实施。

日期：2026-11-15　基线：`2c07562`　执行：Claude Code
（本阶段**只读查证**：未改任何现有文件、未运行命令、未部署推送；
本文档为唯一产物，交 Codex 审核后再议实现块）

## 一、已核实的事实（逐条注明出处）

### 1. 实验回归异常任务的持久阻断机制（已实现）

- 回归任务行状态机：`running → abandoned/failed/completed`（触发器
  `regression_job_transition` 强制；`rule_regression_jobs.py`
  `_TRIGGER_DEFINITIONS`）。
- 持久阻断链：过期 running → 置 abandoned（`start_job`/`expire_stale_
  jobs`/mutex `regression_block_state` 同事务标记）；**disposition IS
  NULL 的 abandoned 行**对双侧持续阻断——`start_job`、validate 启动、
  审核 approve 守卫、发布 publish 守卫（M1 第二块）全部拒之门外。
- **处置通道已在 DB 层备好但无写入方**：`disposition/disposed_at/
  disposed_by` 三列存在，`regression_job_transition` 触发器强制
  「abandoned 行处置须三字段齐备才放行、running→终态处置字段强制为
  空」；模块**刻意不提供任何 disposition 写入方法**
  （`rule_regression_jobs.py` 模块 docstring 明示；源码守卫测试断言
  不存在 dispose/resolve 方法、源码无 "SET disposition"）。
- completed 须非空终态证据（`finish_job` 严格契约）；append-only 触
  发器禁 UPDATE/DELETE/REPLACE。

### 2. 验证安全闸与只读诊断实际支持的词表/类型（已实现）

- 闸控制行：`rule_validation_control(id=1, blocked∈{0,1}, reason,
  updated_at, last_job_id)`；在线复位触发器拦 `blocked 1→0`；缺行防
  删除触发器。
- 生产代码写入的 reason 恰三种：`expired_job`（金标租约过期，validate
  启动/收尾/异常收尾 + mutex 金标过期清理）、`uncertain_process`
  （进程控制不确定）、`控制行缺失，防御阻断，需离线核查`（构造器防
  御插入）；加上空串共 4 种。
- `rule_validation_diagnosis._KNOWN_REASONS` 与上述完全一致
  （`{"", "uncertain_process", "expired_job",
  "控制行缺失，防御阻断，需离线核查"}`）——未知 reason 不回显原文。
- 诊断报告结构（`diagnose_gate`，mode=ro + query_only +
  trusted_schema=OFF）：structure（三表/账本完整性/触发器名核验/
  damage_issues/query_issues）、gate.control（reason_known 回显）、
  incident_job（按 last_job_id 反查金标行，含 lease_expired 按**诊断
  时刻墙钟**判定）、running_jobs（上限 50）、job_counts、recovery
  （unlock_generation/evidence_stamp_count/marker_initialized_at）、
  六条固定边界文案。只读，要求显式绝对路径，不回显 token。
- 金标 job 类型：running/completed/failed/abandoned；诊断的
  incident/running 简报**只覆盖金标任务表**——回归仓库表不在诊断范
  围（回归侧现状由 `migration_inspection` 计数：running/pending 两
  列）。

### 3. Windows 进程树与临时目录现场（部分可实现关联，无持久标识）

- 子进程控制：`regression_process.run_process_tree`——Windows Job
  Object（KILL_ON_JOB_CLOSE），超时/存活后代检测
  （`timed_out`/`interrupted_descendants`），TerminateJobObject + 有
  界等待，句柄随返回关闭。
- 工作区：`tempfile.mkdtemp(prefix="agent-t-rule-check-")`（用户
  TEMP 下）；Windows 路径默认 `cleanup_safe=False`（现场保留），仅
  确认无存活后代后才安全删除；超时/后代未清场 →
  `_PROCESS_CONTROL_UNCERTAIN` 置位 → 后续金标/回归执行直接拒绝。
- **关键缺口（不可靠关联的证据面）**：
  - 不确定事件是**进程内 `threading.Event`，不持久化**——服务重启后
    自动清零，但残留目录仍在；
  - 任何任务行/结果行**都不记录**工作区路径、PID、进程启动时间、机
    器标识（GoldCheckResult 只有 `process_control="windows_job"` 这
    类枚举）；残留 temp 目录只能靠**名称前缀 + 文件系统时间戳**与
    任务时间窗**启发式**对上，不构成证明；
  - Job Object 句柄随当次运行结束销毁——对**历史**崩溃进程的子孙存
    活与否，事后无任何可查证据。

### 4. 用户账户与权限面（已实现）

- 角色：`user`/`admin` 两级（`account_users.role` CHECK）；bootstrap
  为离线可信操作；`set_active` 可禁用账户；`change_password` 撤销该
  用户全部会话；登录限速/锁定/全局尝试预算齐备。
- 权限分布：validate=提交者或 admin（`_candidate`）；review approve/
  reject、publish、rollback=admin；`_session` 在每个写事务入口重验
  （M1 已实证撤销会话在写事务内被拒）。
- 审计：`account_audit` 追加表（validate/publish/rollback 已写）；
  **恢复域（unlock）无生产写入路径 → 也无对应审计**。

### 5. 恢复代次与旧证据（机制已实现；解锁行无生产写入方）

- 代次 = `rule_validation_recovery_log` 中 `action='unlock'` 行数
  （`unlock_generation`）；追加式触发器（禁 UPDATE/DELETE/REPLACE）
  + 写锁串行保证单调。
- 证据盖章：金标结果、审核行随事务 `stamp_evidence`（代次 0 不盖章
  =未盖章存量即当时证据；代次 >0 必须当代章）。
- 消费方：validate 完成事务核对「运行期间代次未变」；review approve
  核金标当代章；publish 核金标/审核/完整回归三章皆当代；诊断回显
  代次。
- **关键缺口**：`rule_validation_recovery_log` 的 INSERT 在全部生产
  模块中**不存在**（validation/release/ledger/store 均无）——解锁只
  能以人工 SQL 进行，不受权限、词表、实体身份、审计约束；
  `db_file_identity` 列（NOT NULL）存在但从未被生产代码写入。
- 完整回归证据：`rule_full_regression_results` 无生产写入路径（发布
  事实关闭）；候选回归执行器 `run_full_regression`（真实子进程、隔
  离工作区、如实 run_state/injection/完整性）**已实现但未接任何生
  产调用方**——其结果 dataclass 不落库。

### 6. 跨进程闸锁与崩溃/锁超时（已实现，默认关闭）

- `gate_lock.acquire_gate_lock`：以库文件实体（卷序列号+文件索引）
  为锁域；持锁句柄不含 FILE_SHARE_DELETE（库不可删/换）；取锁后复
  核身份；可信 profile 目录（不读 env）；有界超时 → `GateLockBusy`
  ；进程被杀 → OS 关句柄自动释放（无陈锁）。validate 经
  `RULE_VALIDATION_GATE_LOCK=1` 启用（默认关闭=原行为）。
- 崩溃面：validator 进程崩溃 → 金标 job 保持 running 至租约（600s）
  过期 → 下次启动/诊断按过期处理（落闸 `expired_job`+abandoned）；
  同进程异常收尾：unsafe → `uncertain_process` 落闸；普通异常 →
  failed（不落闸）。SQLite busy 超时 10s；`_VALIDATION_SLOTS` 进程
  内单槽。

### 7. 跨金标与回归的互斥（已实现，前两块成果）

- 同库同事务双向互斥（validate 启动 ↔ 回归 start）；执行守卫
  （review approve / publish）fail-closed 查金标闸 + 回归 running/
  未处置 abandoned；双进程竞速、撤权重验、幂等重放口径均已实测。

## 二、不能证明的前提（逐条，重点对照）

| # | 命题 | 结论 | 依据/缺口 |
|---|---|---|---|
| 1 | 「旧进程已随重启消失」（重启证据） | **不能证明** | 无任何持久化的 PID/机器/启动期标识；进程内不确定事件重启即清零 |
| 2 | 「恢复操作发生在同一台机器、同一个库上」（同库/同机身份） | **部分可实现** | gate_lock 可即时取得库文件实体标识；但历史任务/证据行均未记录实体标识（`db_file_identity` 列从未被写入）→ **首次恢复无历史基准可比对** |
| 3 | 「旧进程与子进程已退出」 | **不能证明** | Job Object 只覆盖当次运行树且随返回销毁；诊断边界第 1 条明示 |
| 4 | 「异常现场（残留工作区）属于某次具体任务」 | **不能证明** | 工作区路径/PID 未持久化；仅前缀+时间戳启发式 |
| 5 | 「新测试通过 ⇒ 旧现场安全」 | **不成立（设计上已防）** | `uncertain_process` 落闸 + 代次推进使旧证据降权正是为此；但解锁行无生产写入方 → 恢复动作本身当前不受控 |
| 6 | 「无权不得开闸」 | **机制已备、写入方缺失** | 权限面/审计齐备，但解锁只能人工 SQL，绕过全部权限与审计 |

**结论（⛔ Codex 裁定修订）**：~~恢复安全性的可证明内核 = 「代次推
进使旧证据失效 + 受控的解锁/处置写入 + 只读诊断佐证」~~——该框架
**已被否决**：代次推进与风险接受**都不能证明残留进程结束**。最终
结论：**无法核验的场景继续阻断**；不做处置/解锁工具；「进程清场证
明」在现有技术条件下**不存在**，任何设计不得宣称或以替代物冒充。

## 三、最小受控恢复与真实回归接线方案（区分已实现/需新增/仍不能证明）

> **⛔ 否决标注**：本节 3.2 工具 A/B（受控解锁写入器、回归处置写入
> 器）及 3.3 的「代次推进/风险接受」策略**已被 Codex 否决**——不能
> 替代旧现场清场证明；无法核验的场景**继续阻断**，处置/解锁工具**不
> 做**。3.2/3.3 仅作历史记录，**不得作为下一步方案**。3.1（已实现
> 机制清单）与 3.4（否决项）仍然有效；真实回归实验接线已按 boss
> 另行指令在 M1 第三块以受限形态实现（见
> `handoff-2c07562-regression-experiment-after.md`）。

### 3.1 已实现、只差接线消费的部分（不新造机制）

1. 只读诊断（reason 白名单/incident/计数/边界文案）——恢复工具的
   **前置只读步骤**；
2. 恢复代次机制（解锁行单调计数 + 三处证据盖章 + 审核/发布当代章核
   验）——解锁行一旦受控写入，全部下游消费**即刻生效，零改动**；
3. 回归处置通道（三字段触发器契约）——处置写入器按通道契约写即可，
   阻断解除由既有守卫自动生效；
4. gate_lock 实体锁（恢复工具取锁复用，身份复核免费获得）；
5. 追加审计 `account_audit` + recovery_log 自带 append-only 触发器
   （「事务提交前触发器与审计」已就位）。

### 3.2 最小新增（⛔ 工具 A/B 已被 Codex 否决，不实施；仅作历史记录）

**工具 A：受控解锁写入器（金标闸）** ⛔ 已否决——不能证明残留进程
结束；无法核验继续阻断，不做解锁工具
- 形态：离线管理命令（无 HTTP 路由），显式绝对库路径 + admin 凭据；
- 前置（硬性，全部 fail-closed）：① `diagnose_gate` 已执行且
  overall ∉ unknown/invalid 不可解锁（结构损坏只能离线处置库文件，
  工具拒绝）；② 金标无 running 行（含租约内）；③ 回归侧无 running/
  未处置 abandoned（否则先处置回归，见工具 B）；④ 持 gate_lock（实
  体域）并取当次实体标识；
- 动作（单 BEGIN IMMEDIATE 事务）：INSERT recovery_log(action=
  'unlock', actor_id=管理员, incident_reason∈受控词表, last_job_id=
  诊断 incident, evidence_json=诊断报告关键哈希, db_file_identity=
  当次实体串) + account_audit；不 UPDATE control（闸复位本身即是
  「解锁」——现状 control blocked 由谁复位？**需新增**：解锁事务内
  同时把 control 置回 0（触发器拦 UPDATE 1→0——**需按现有恢复协议
  以标记行/专用通道放行**，此处为最小新增点之一，须 Codex 一起审定
  触发器放行机制：如恢复事务内 DROP 触发器为手工离线动作、或新增
  「仅解锁事务可复位」的受控 UPDATE 通道触发器——两案并陈，不在本
  文档拍板）；
- 权限：仅 admin；`rejected_attempt` 词表动作可记录被拒尝试（词表已
  有该动作，写入器同步提供）。

**工具 B：回归处置写入器（仓库唯一 disposition 方法）** ⛔ 已否决
——不做处置工具；abandoned 未处置持续阻断为最终语义
- 仅处置 `abandoned AND disposition IS NULL` 行：disposition ∈ 受控
  词表（如 `offline_reviewed`）+ disposed_at + disposed_by=管理员
  id，同事务写 audit；引用诊断证据（pending 行 id 清单 + 诊断哈希
  入 evidence 侧记录）；
- **不删除行、不改其他列**（触发器强制）；处置后回归侧阻断解除；
  金标闸解锁仍须工具 A；
- 与 mutex 互斥兼容：处置在 BEGIN IMMEDIATE 事务内，天然与
  validate/start/守卫串行化。

**工具 C（接线）：真实回归成绩生产者（发布仍保持关闭）**
- 将已实现的 `run_full_regression` 接到回归仓库生命周期：
  `start_job`（evidence_json=运行参数/目标清单摘要）→ 执行器（超时
  /不确定路径 → `finish_job(abandoned)`，现场保留语义不变）→ 安全
  完成 → `finish_job(completed, result_id=None?, result_evidence_
  json=FullRegressionResult dict)`——**注意**：仓库 finish 契约要求
  completed 必须携带非空 result_evidence_json 且（金标域）result_id
  绑定；回归仓库的 result_id 语义（当前 always None + completed 允
  许）需在实现块核对 schema 后定稿；
- 权限：提交者或 admin 发起；执行占 `_VALIDATION_SLOTS` 同类进程内
  槽位；成绩写入仓库表 = **实验成绩**；`rule_full_regression_results`
  的生产写入仍不存在——**发布保持事实关闭，本方案不打开**；
- 该接线是「真实回归接线」的最小可验收形态：真实子进程、真实固定
  集合、如实 run_state，成绩可在诊断/巡检中审计。

### 3.3 仍不能证明、以策略代替证明的部分（⛔ 本节整体已被 Codex 否决——「策略代替证明」不成立：无法核验 = 继续阻断，不做解锁/处置）

1. **重启/旧进程/子进程清场不可核实** → ~~不做「确认安全」式解锁；
   解锁的本质 = **代次推进**……~~ **⛔ 已否决**：代次推进不能证明残
   留进程结束——不可核验场景**继续阻断**，不以此作为解锁依据；
2. **残留工作区** → ~~工具只读列出~~（附属于已否决的恢复工具；仅
   「只读列出、不删除、不关联」的口径仍有效）；
3. **首次恢复无身份基准** → ~~解锁行记录 db_file_identity~~（附属于
   已否决的解锁写入器；实体标识技术事实本身仍有效，见第二节 #2）；
4. **人为签字边界** → ~~residual_risk_accepted 风险接受轨迹~~
   **⛔ 已否决**：风险接受不能替代清场证明，不作为解锁前置或替代
   方案。

### 3.4 明确不做（本方案否决项）

- 不做「以一次新测试通过解锁」的捷径（违反 3.3-1）；
- 不给 HTTP 路由开解锁/处置入口（离线命令形态）；
- 不自动删除任何任务行/工作区/审计；
- 不在本块实现任何代码（先审方案）。

## 四、测试与验收口径（⛔ 预定的解锁/处置工具测试随工具否决作废）

- ~~解锁/处置工具测试~~：工具 A/B 已否决，不实施、不测试；
- 仍然有效的口径：验收只证明**机制行为**，**不声称**验证过任何真实
  事故现场；「不能以新测试通过证明旧现场安全」维持；
- 崩溃/超时路径：现有 uncertain 落闸/租约过期→abandoned 语义已由
  M1 第三块实验接线测试覆盖（`tests/test_rule_regression_experiment
  .py`），不新造清场声明。

## 五、给 Codex 的审核问题（⛔ 已被裁定关闭）

1. ~~工具 A 闸复位触发器放行机制~~（**随工具 A 否决而关闭**——不做
   解锁工具）；
2. 工具 C 的 completed 证据契约——**已按 M1 第三块受限实现**
   （result_id=实验成绩本地不透明标识；正式回归不得使用本试验结果）；
3. ~~residual_risk_accepted 前置~~（**已否决**：风险接受不能替代清
   场证明）；
4. ~~处置词表与撤销语义~~（**随工具 B 否决而关闭**——abandoned 未
   处置持续阻断为最终语义）。

# 开发后交接：M1 首块——金标验证与实验回归的同库双向互斥

日期：2026-11-15　基线：`4b25d53`　执行：Claude Code　测试执行：Codex
（本会话不运行命令——以下为代码层描述，**未经实跑**）

## ⚠️ 第七轮修订（独立复审：落闸 reason 复用诊断词表已知值）

复审发现：mutex 把金标过期 reason 写成 `gold_expired_job`，但
`rule_validation_diagnosis._KNOWN_REASONS` 未收录该值——诊断会把
已落闸原因回显为「未知原因，未回显」，诊断价值受损。修复（复用
优先，避免拓展现有恢复协议）：

1. **`rule_job_mutex.gold_block_state_and_cleanup` 落闸 reason 改为
   既有已知值 `expired_job`**（语义同为「验证任务过期」，与 validate
   自身过期清理写入的 reason 一致）——诊断 `reason_known=True`，
   原因可正常回显。**告警 kind `gold_expired_job_abandoned` 与仓库
   outcome `gold_expired_blocked`/`gold_control_blocked` 原样保留**
   （通知/结果通道不受诊断词表约束）。
2. **新增端到端测试** `test_gold_expired_gate_diagnosed_with_known_
   reason`（mutex 文件）：真实账户库播种过期金标 running 行（金标
   表 actor/candidate 外键强制——用管理员真实 user id 与真实候选）
   → 回归 start 同事务清理+落闸 → `diagnose_gate` 只读诊断断言
   reason='expired_job'、reason_known=True、last_job_id=金标 id、
   事故 job 简报 exists=True/status=abandoned；**未认证读法限制
   原样保留**：相对路径 ValueError 拒绝、read_only 标志、边界文案、
   报告不含 token。夹具补 `db_path`（诊断要求显式绝对路径）。
3. **测试 reason 断言同步**（4 处）：mutex 直调字段核验、金标过期
   清理路径 control 三字段、历史落闸模拟 seed 与第二连接核验——
   全部改为 `expired_job`；模拟历史落闸也用真实可产生的值（旧值已
   不可能再写入）。
4. **最终实测状态（Codex 复测，如实口径）**：
   - M1 专项两文件（`test_rule_job_mutex.py` + `test_rule_regression_
     jobs.py`，含本轮新增诊断端到端用例）：**36 passed in 37.80s**；
   - 相关 7 文件 **Ruff 0 / Pyright 0**；
   - 旧迁移与金标回归套件 47 passed in 261.09s——系本轮诊断兼容
     修改**之前**的实测，修改后尚未重跑，不得据此宣称已重验；
   - **未验收清单**：完整业务互斥（审核/发布守卫不含本互斥，仍只查
     金标闸）、真实完整回归、审核发布守卫接线——均未验收；进度表
     未改写（待真实验收）。

## ⚠️ 第六轮修订（实测两套 33 passed 2 failed + pyright 4 错）

ruff 0。三处修复（**守卫不删、断言零放宽、不改被测代码**）：

1. **守卫 `test_no_app_module_imports_repository`**：原断言禁止 app
   包内**所有**模块导入实验仓库——M1 起 `rule_validation_service`
   获准接入（validate 启动事务的互斥检查），守卫改为**精确白名单
   唯一接入点**：白名单模块的导入必须有且仅有已知的一处
   from-import（RegressionJobRepository），且**白名单自身核验**——
   接入点漂移（导入被移除/改名/换模块/多处导入）立即报错，不留
   空挂白名单；路由/发布/审核等其他模块继续全量 AST 扫描、一律
   禁止导入（防意外接线）。
2. **`test_gold_control_blocked_blocks_regression_with_retry`**：
   `_seed_gold(status="abandoned")` 直插非 running 行被
   `validation_job_valid_insert` 状态机触发器拒绝（该触发器只放行
   running 且 result_id 为空的新行）。修 `_seed_gold`：**先插
   running，再按真实状态机合法转移**（UPDATE 仅改 status，其余
   字段原样通过 `validation_job_transition`）——不卸触发器、不绕
   状态机；测试的落闸保持与第二连接验证逻辑原样不动。
3. **`test_mutex_gold_expired_cleanup_direct`（206-215 行 pyright
   4 错）**：`gold_block_state_and_cleanup` 返回类型为
   `dict[str, Any] | None`——索引（206/207/210）与遍历（215）前缺
   Optional 收窄。已补 `assert blocked is not None` /
   `assert again is not None`（测试自身先收窄，不弱化任何断言）。
4. 预期复测：两文件全绿（35 passed）、ruff 0、pyright tests 0 错。

## ⚠️ 第五轮修订（实测两套 13 passed 1 failed：夹具非幂等）

`tests/test_rule_regression_jobs.py::
test_second_initialization_on_committed_db` 失败：该测试对**同一库
文件**二次调用 `_repo` 夹具，夹具对闸控制行 id=1 **无条件 INSERT**——
第二次撞 `rule_validation_control` 主键（UNIQUE constraint failed）。
已修（不改被测代码，仅夹具幂等化）：

1. **INSERT OR IGNORE 补初始行**：仅当控制行缺失时插入
   `(1,0,'',0,NULL)`；已存在的控制行**原样保留**——含 blocked=1
   落闸状态不得被夹具重置（先如实核对表结构：
   `rule_validation_control(id CHECK(id=1), blocked IN (0,1),
   reason, updated_at, last_job_id)`，列清单与既有 INSERT 一致）。
2. 建库脚本 `_VALIDATION_SCHEMA_SQL` 全部 IF NOT EXISTS，二次执行
   本就幂等，不动。
3. 预期复测：两文件全绿（该夹具被全文件共享，此修复同时消除其他
   二次 `_repo` 调用路径的同类隐患）。

## ⚠️ 第四轮修订（实测 15 passed 1 failed：标记行反例的结构重建）

`test_migration_rejects_corrupt_regression_repository[delete-marker-row]`
预期「标记行缺失」拒绝，实测 `_check_schema` 先拒绝**缺失触发器**——
构造损坏时 DROP 了标记表保护触发器却没原样重建，损坏混杂了两种，
测不到目标拒绝路径。已修（断言零放宽，反例构造更精确）：

1. **只制造一种损坏**：分支内先从 `sqlite_master` 读出
   `regression_job_marker_no_delete` 的原文 SQL（并断言存在——
   fixture 缺触发器时明确报错而非静默走偏）；DROP 触发器 → 删除
   标记行 → **按原文逐字重建**触发器 → 重建后回读 `sqlite_master`
   确认非空且规范化文本与原文一致（确认成功才继续迁移断言）。
   sqlite 存储的触发器 sql 已剥离 IF NOT EXISTS，按原文重建后存储
   形式应与原文一致。
2. **REPLACE 探针 INSERT 列数修正**（同文件自查发现）：守卫测试的
   REPLACE 探针此前 13 值对 12 列（同类列数错）→ 改为显式 12 项
   3 占位符版本。
3. 预期复测：`pytest -x` 该文件 **16 passed 0 failed**。

## ⚠️ 第三轮修订（移植轮实测 SyntaxError + 安全复核三点）

实测如实记录：收集即 **SyntaxError**（mutex 模块第 34 行函数
docstring 重复三引号——编辑残留旧片段，应用导入失败、ruff 连带
110 项语法错）——已删除残留片段并逐行复查该函数全文。安全复核三点
修复：

1. **control_blocked 结果形状**：mutex 新返回的 control_blocked 无
   job_id/alerts 键，而仓库 start 对非 running 一律取这两个键 →
   KeyError——仓库按 kind 分支，control_blocked 返回独立 outcome
   `gold_control_blocked`（不含 job 引用）；测试加键缺失防回归断言。
2. **mutex 直调行为测试补全**：闸落但仍有过期 running 行时先返回
   control_blocked（**键集合精确断言** `== {"kind": "control_blocked"}`）；
   闸控制行缺失 → RuntimeError（缺行不得视为安全）。
3. **create_migrated_copy 补仓库校验与迁移正反例**：仓库两表成对
   （恰缺其一拒）/初始化标记行缺失拒/存在运行中回归任务拒——坏库
   不得复制并报告成功；**未处置 abandoned 随副本完整保留**（迁移
   不等于处置）；测试重构为共享装配 helper + 正例（pending=1 巡检、
   副本保全）+ 反例参数化三路（断言拒绝且**不产出目标目录**）。

### 独立安全复核三处确定性测试前置问题修正（同轮追加）

1. **mutex 直调 running 分支前置矛盾**：闸已落后改回 running 仍断言
   running——control_blocked 判定先于 running，断言必然失败且不符安
   全语义。已修：running 分支改用**独立干净库**构造（闸未落），并
   断言 running 分支不落闸；原库维持 control_blocked 断言。
2. **已初始化账户库重复 bootstrap_admin**（必抛「账户系统已初始化」）
   ——改为管理员复用建**无权普通用户**：create_user → 临时密码登录
   → change_password 获正常登录态 → 对管理员候选 validate 触发
   `AuthorizationError`（权限分支精确断言，先于回归状态处理）。
3. **迁移 running 反例 sha 为单字符**：先触发 64 位列 CHECK，测不到
   迁移拒绝路径——改为合规摘要**参数绑定**传入（SQL 内 'a'*64 是
   算术表达式会得 0，同样触发 CHECK——已避开），并精确断言迁移拒绝
   原因为「存在进行中的实验回归任务」。

### 复测追加修正（pytest -x 4 passed 1 failed：no such trigger）

`test_mutex_gold_expired_cleanup_direct` 删标记行前置步骤
`DROP TRIGGER validation_control_no_delete` 报 no such trigger——简化
fixture 从未创建该触发器。已修：fixture **补齐真实 schema 的两个控制
行防护触发器**（no_delete + no_online_reset，逐字镜像金标 DDL），
缺行 fail-closed 用例按原断言先卸触发器再删行——安全断言零放宽。
running 分支独立干净库维持不变。

### 竞速复测追加（7 passed 1 failed：改密撤销旧会话）

最新 `pytest -x`：**7 passed**（含真实双进程互斥用例——site 路径补强
生效）/**1 failed**：`test_validate_wrong_user_cannot_mutate_regression`
改密后沿用旧 token——账户 API 语义核对（`account_store.change_password`
更新口令后 `DELETE FROM account_sessions WHERE user_id=?` **撤销该用户
全部旧会话**，并把 `must_change_password` 复位）——已修：改密后重新
login（新口令）取得新 session，再以管理员候选精确断言
`AuthorizationError`（无权普通用户先于回归状态处理）。

### 竞速用例诊断与环境补强（复测 60 秒未就绪；不预断根因）

`test_real_cross_process_bidirectional_mutex` 双子进程 60 秒未就绪且
stdout/stderr 全 DEVNULL 无法定位——已修：
1. **有限诊断捕获**：两子进程 stdout/stderr 各落临时日志文件（父进程
   句柄即关），启动期任一子进程退出且未产出结果文件 → **立即**
   pytest.fail 报退出码 + 限长（600 字符）stderr/stdout 尾部，不再空
   等 60 秒；放行后的等待期同样即报；就绪超时也附两份尾部。
2. **环境补强（候选缓解，不预断根因）**：子进程 env 此前只有
   `PYTHONPATH=<root>` 且 `PYTHONNOUSERSITE=1`——本机 PyYAML 位于
   user site 时 `import yaml` 可能失败（与既往金标 runner 同症状）。
   已按既有 gold runner 同口径显式把 `site.getusersitepackages()` 与
   purelib/platlib 拼入 PYTHONPATH（凭据白名单保持不变）。若复测仍
   未就绪，日志尾部将给出确定根因，再针对性修复。

## ⚠️ 第二轮修订（首轮 pytest -x 4 passed 1 failed + 双审阻断五点）

## ⚠️ 第二轮修订（首轮 pytest -x 4 passed 1 failed + 双审阻断五点）

首轮实测如实记录：`pytest -x` **4 passed / 1 failed**（mutex 直调用例
自建 gold 表缺 started_at，ORDER BY 报错）+ ruff F401（测试误导入
RegressionJobBusy）。独立双审五点阻断全部修复：

1. **回归 start 纳入金标闸状态（双审①）**：原实现只查 gold running
   不查 `rule_validation_control`——旧金标超时落闸后会放行。已修：
   mutex 金标侧前置 fail-closed（任务表/闸表缺失、控制行缺失一律
   RuntimeError，**缺表缺行不得视为安全**）+ `control_blocked` 阻断
   返回（闸未离线恢复前不放行）；测试：落闸后回归阻断、第二连接
   提交可见且重试仍阻断、缺行/缺表 fail-closed。
2. **validate 鉴权重排（双审②）**：会话/候选权限重验（_candidate）
   **先于**仓库迁移与回归状态处理——撤销/无权用户不得触发迁移或
   过期标记。测试：无效令牌/非提交者调用后回归行**保持 running**、
   仓库表未被创建。
3. **迁移工具纳入回归仓库（双审③）**：`migration_inspection` 的
   `_ACCOUNT_TABLES` 加入两仓库表并报告 running/pending 计数；
   `account_review_migration` 的可信参考脚本增加仓库成对建库
   （ensure 同口径），迁移校验增加成对/标记行/运行中拒绝三路；
   **新增端到端测试**：初始化 → 巡检报告 pending=1 → 迁移副本完整
   保留 pending 行（disposition 仍空——迁移不等于处置）。
4. **仓库测试夹具换真实金标 schema（双审④）**：`_repo` 导入
   `_VALIDATION_SCHEMA_SQL` 逐字建库 + 闸控制行（外键强制关闭：
   合成 actor/candidate 不建主档），**缺表不再被当作安全**；mutex
   直调用例表结构补 started_at（mutex 按其排序）。
5. **竞速模板修正（双审⑤）**：回归模板 JSON 大括号转义（原样未转义
   无法 format）；屏障/清理维持。**时序确定性**：金标合成 runner 等
   待回归方尝试落盘后才完成（消除假互斥）。

**边界声明（双审要求，如实）**：审核/发布门
（`require_validation_ready`）当前只校验金标闸，**不含本互斥**——
运行中的回归任务不阻断审核/发布。**禁止宣称已完成全流程互斥或
发布安全**；接线属 M1 后续块。进度表未改写（待真实验收）。

## 首轮交付（历史记录）

## 交付内容（1 新模块 + 2 既有文件小改 + 2 测试文件）

### 1. `app/services/rule_job_mutex.py`（纯新增）

双向互斥 helper（纯 SQL，只操作调用方显式事务连接；无服务依赖、
无环；不产成绩、不接发布）：
- `regression_block_state(conn, now)`（供 validate 调）：running 未过期
  → 阻断；running 过期 → **同事务置 abandoned** 并返回标记（调用方
  提交后才报拒绝）；存在未处置 abandoned → 持续阻断（处置工具未
  实现）
- `gold_block_state_and_cleanup(conn, now)`（供回归仓库 start 调）：
  running 未过期 → 阻断（回归侧 busy，无写入）；running 过期 →
  **镜像 validate 自身语义**同事务清理：金标行 abandoned + control
  原子落闸（reason='gold_expired_job'，已阻断时保留原字段）
- **control 契约**：last_job_id 恒为**金标 id**（回归 id 绝不入
  control——审查④）

### 2. `rule_validation_service.py`（小改：仅 validate 启动事务 + 2 imports）

- 启动事务内、金标 job 创建前：`RegressionJobRepository.
  ensure_repository(conn)`（旧库幂等迁移建库；恰缺其一/标记行缺/
  定义篡改 fail-closed，不补装）+ `regression_block_state`；
- 被回归侧阻断时**不创建金标 job**，事务提交（过期 abandoned 标记
  持久化）**后才报拒绝**（三种文案：进行中/已标记废弃/未处置须离线
  处置）——满足「标记先提交再拒绝」，测试含「异常抛出后 abandoned
  行已持久」的直接证明
- DDL 零改动（历史文本契约不动）；过期/落闸/完成/异常收尾原有逻辑
  原样（body 整体缩进进 `if regression_block is None:` 分支）

### 3. `rule_regression_jobs.py`（小改：start 尾部联动）

- 自有检查后调 `gold_block_state_and_cleanup`：未过期金标运行中 →
  `RegressionJobBusy`（无写入）；过期金标 → 清理+落闸已写入，按仓库
  「标记写入后只返回」协议返回 `started=False,
  outcome="gold_expired_blocked"`（含 gold_job_id 与 alerts）——
  调用方提交后处置，不创建回归任务
- 仓库**不写** `rule_validation_control`/`rule_validation_jobs`
  （金标域 SQL 全部经 mutex 实现）；源码守卫测试相应收紧（新增禁引
  `rule_validation_control`/`rule_validation_jobs`）

### 4. 测试（`test_rule_regression_jobs.py` +2、新 `test_rule_job_mutex.py`）

- **仓库金标联动**：未过期金标 → busy、金标行不触碰、无回归行；
  过期金标 → 清理后 control 字段核验（blocked=1/reason/
  last_job_id=金标 id）+ 回归行不创建
- **validate 进程内集成**：回归 running → 拒绝+金标 job 未创建；
  回归过期 → 抛「已标记废弃」且 **abandoned 行已随提交持久化**（先
  提交后拒绝的直接证明）+ control 未被回归路径触碰（blocked=0）；
  未处置 abandoned → 持续阻断；旧库迁移（无仓库表的纯金标库 →
  validate 幂等建库后正常完成，无阻断行）
- **mutex 直调**：过期金标清理字段核验；未过期 running 阻断
- **真实并发跨进程（双向屏障）**：金标子进程（合成 runner，子进程内
  打补丁）与回归子进程（start_job）同库竞速 → 互斥不变量「金标成功
  ⇔ 回归未启动；回归启动 ⇔ 金标被拒」（不同时成立、必居其一）；
  败者得到 busy/gold_error+回归文案；屏障 ready→go 两级；等待有界、
  finally kill+wait；环境白名单无密钥【Windows 实测】
  **时序确定性补强**：金标合成 runner 等待回归方尝试落盘（out 文件
  出现）后才完成——否则金标合成 runner 瞬时完成会让迟到的回归侧
  误启动、制造假互斥（设计阶段已识别并消除）

## 边界（如实）

- **未经实跑**：请 Codex 执行 `python -X utf8 -m pytest -q
  tests/test_rule_regression_jobs.py tests/test_rule_job_mutex.py` +
  ruff + pyright（mutex/改动文件应 0 错）+ 既有 wiring/仓库套件回归
  （金标路径 diff 应仅为启动事务前置检查与 body 缩进）
- 竞速用例的胜负不确定（先到先得），断言的是互斥**不变量**而非固定
  胜者；金标子进程含账户登录（scrypt）+ 竞速，预计数十秒
- **跨金标互斥已达成**（本块目标），但：过期回归标记仍无处置消费方
  （处置工具未实现，双侧持续阻断维持）；不产发布成绩、不接发布；
  跨进程不阻止协议外旧版进程
- 全程合成/临时库；不访问真实合同/密钥；不提交、不推送、不部署

## 请 codex 执行与审核

1. 两个测试文件 + ruff + pyright + 既有套件回归（validate 行为 diff
   仅启动事务前置检查与顺序调整）
2. 复核：同事务互斥（检查与创建同一 BEGIN IMMEDIATE）；提交后拒绝
   （过期标记持久化证明）；control 只含金标 id、回归 id 绝不入
   control；旧库迁移 fail-closed（ensure 幂等/恰缺其一/标记行缺失/
   定义篡改）；迁移工具纳入仓库（结构+成对+pending 保全）；竞速
   不变量；鉴权先于状态处理
3. 对 M1 下一块（持久任务与安全闸事故诊断接线）的设计意见

**声明重申**：本步未接审核/发布门守卫（仅查金标闸）——**不宣称全
流程互斥或发布安全**；进度表 M1 第 1 项待真实验收后再划。

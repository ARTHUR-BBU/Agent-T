# 开发前交接：M1 首块——金标验证与实验回归的同库双向互斥

日期：2026-11-15　基线：`4b25d53`　执行：Claude Code　测试执行：Codex
（本会话不运行命令；对应进度表 M1 第 1 项「接通金标与完整回归的同库
跨进程互斥；双向并发真实进程验证」）

## 只读审查结论（相关 schema/初始化/迁移现状）

- **金标任务**：`rule_validation_jobs`（running→completed/failed/
  abandoned，租约 lease_until，唯一运行索引），启动在 validate 的
  BEGIN IMMEDIATE 事务内（`rule_validation_service.py:361-377`）；
  过期→abandoned + `rule_validation_control` 落闸（reason='expired_job'，
  last_job_id=金标 id）；闸被 `require_validation_ready`（审核/发布）
  与 validate 自身消费
- **回归任务仓库**：`rule_regression_jobs`（`4b25d53` 已验收）——
  `ensure_repository` 成对校验+精确定义比对（旧库幂等建库=迁移路径；
  恰缺其一/标记行缺/定义篡改 fail-closed 不补装）；start 的过期语义
  =仅标 abandoned+阻断，**提交不是处置**（disposition 通道保留给
  未来离线工具）；只接受 `row_factory=sqlite3.Row` + 显式事务
- **契约红线确认**：`rule_validation_jobs`/`_VALIDATION_SCHEMA_SQL`/
  `_RECOVERY_SCHEMA_SQL`/`rule_full_regression_results` 本块零 DDL
  改动（历史文本契约不触碰）；control 写入仅出现在金标域过期清理，
  **last_job_id 恒为金标 id**（回归 id 绝不入 control）

## 设计（最小接线，同事务原子）

新模块 `app/services/rule_job_mutex.py`（纯 SQL helper，只操作调用方
传入的事务连接，无服务依赖、无环）：

- `regression_block_state(conn, now)`：回归侧状态（供 validate 调）——
  running 未过期 → `{"kind":"running"}`；running 过期 → **同事务置
  abandoned** 并返回 `{"kind":"expired_abandoned",...}`（调用方提交后
  才报拒绝）；存在未处置 abandoned（disposition IS NULL）→
  `{"kind":"undisposed_abandoned","job_ids"}`（持续阻断，处置工具未
  实现）；否则 None
- `gold_block_state_and_cleanup(conn, now)`：金标侧状态（供回归仓库
  start 调）——running 未过期 → `{"kind":"running"}`（回归侧 busy）；
  running 过期 → **镜像 validate 自身语义**同事务清理：金标行置
  abandoned + control 落闸（reason='gold_expired_job'，
  last_job_id=金标 id）→ 返回 `{"kind":"expired_cleaned",...}`
  （回归仓库按其「标记写入后只返回」协议返回阻断，调用方提交后处置）

**接入点**：
1. `RuleValidationService.validate`：启动事务内、金标 job 创建前调
   `ensure_repository`（旧库幂等迁移建库；标记缺失/定义篡改由既有
   fail-closed 保护）+ `regression_block_state`；被阻断时**不创建金标
   job**，事务提交（过期 abandoned 标记持久化）**后**才报拒绝
   （running/expired/undisposed 三种文案区分）
2. `RegressionJobRepository.start_job`：自有检查后调
   `gold_block_state_and_cleanup`；未过期金标运行中 → busy（无写入，
   正常 raise）；过期金标 → 清理+落闸已写入，按仓库既有「标记后只
   返回」协议返回 `started=False, outcome="gold_expired_blocked"`
   （调用方提交后处置），**不创建回归任务**

**互斥语义表**（双方任意组合，同一 BEGIN IMMEDIATE 内检查+创建）：

| 回归侧 \ 金标侧 | 无未完成任务 | running 未过期 | running 过期 |
|---|---|---|---|
| 无未完成任务 | 双方可各自启动 | 回归 busy | 回归：清理+落闸+阻断（提交后） |
| running | 金标阻断（提交后拒绝；无写入时直接拒） | 先到先得（跨进程由 IMMEDIATE 串行） | 同左（回归先占） |
| 过期 running | 金标：标 abandoned+拒绝（提交后） | 回归 busy | 先到者处理各自域 |
| 未处置 abandoned | 金标阻断（持续） | 回归 busy | 回归阻断 |

## 测试计划

- **单元（mutex + 仓库 + validate 进程内，合成临时库）**：四象限互斥、
  过期标记「先提交后拒绝」（异常抛出后断言 abandoned 行已持久）、
  control 落闸字段核验（blocked/reason/last_job_id=金标 id）、回归 id
  不入 control、旧库迁移（ensure 幂等建库）、仓库表恰缺其一时 validate
  fail-closed
- **真实并发跨进程**：双向屏障（两子进程各自 ready→父进程 go）；
  A=金标 validate（合成 runner，子进程内打补丁）、B=回归
  `start_job`；断言互斥不变量「金标成功 ⇔ 回归未启动；回归启动 ⇔
  金标被拒」，败者 outcome 为 busy/阻断；超时与 finally kill+wait；
  环境白名单无密钥
- **权限/回滚回归**：既有 15+18 用例套件不回退（金标路径 diff 仅
  validate 启动事务前置检查；仓库 diff 仅 start 尾部联动）；仓库
  actor 绑定/终态契约用例维持

## 双审修订指引（首轮审查后，以此为准；详见开发后交接第二轮）

- 回归 start 前置**金标闸状态检查**：control 缺行/表缺失 fail-closed、
  control_blocked 阻断（旧金标超时落闸后不得放行）
- validate 的**会话/候选权限重验先于**仓库迁移与回归状态处理
- migration_inspection / account_review_migration 纳入回归仓库
  （可信 DDL/成对/标记行/运行中拒绝/pending 数据保全），测试
  「初始化→迁移保留 pending」
- 仓库测试夹具用**真实金标 schema**，缺表 fail-closed 不视为安全
- 其余（同事务互斥、提交后拒绝、control 只认金标 id、竞速不变量）
  维持开发前设计

## 边界（如实）

- 回归仓库从「零挂接」演进为「金标联动」：源码守卫测试同步更新
  （禁符号清单改为发布/服务层符号；`rule_validation_jobs`/control
  的直接 SQL 属本块设计范围）——守卫演进在交接中留痕
- 跨进程仍不阻止「不认识本协议的旧版进程」（闸锁/协议外进程边界
  维持）；本块不产正式成绩、不接发布、不实现处置工具
- 金标过期由回归侧触发清理时 control reason='gold_expired_job'，
  离线核查流程与既有过期一致

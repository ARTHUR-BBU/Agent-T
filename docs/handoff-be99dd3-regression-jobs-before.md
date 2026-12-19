# 开发前交接：实验性持久回归任务仓库（独立小块，零挂接）

日期：2026-11-15　基线：`be99dd3`　执行：Claude Code　测试执行：Codex
（本会话不运行命令）

## 审查结论为什么收窄成这个块

独立安全审查否决了直接接发布的原设计，六点全部采纳为约束：
①事务内写标记后 raise 会回滚——过期/落闸类标记必须**提交后**才能告警；
②两张任务表各自唯一索引不构成金标/全量互斥，默认关闭的门锁不能作为
依据——互斥须共享数据库事务，**本块不做、如实挂账**；③CREATE IF NOT
EXISTS 区分不了"表被删"与"旧库升级"——需**初始化标记+成对校验**；
④control.last_job_id 现诊断只认金标——本块**不写 control、不冒充**；
⑤evidence_json 开始时未知，终态证据独立列严格绑定；过期不证明旧进程
结束（abandoned 只是"租约到点"，进程状态未知，如实声明）；⑥现阶段
**严禁**写 `complete_candidate_regression` 正式成绩、禁接正式发布。

## 本块交付物（唯一）

新模块 `app/services/rule_regression_jobs.py`：`RegressionJobRepository`
——实验性持久回归任务仓库。**零挂接**：不进任何 API/路由、不被
validate/publish/review 引用、不写 `rule_validation_control`、不写
`rule_full_regression_results`、不产生任何发布凭据。只操作**调用方
传入的明确 SQLite 连接**（要求已开启显式事务，`in_transaction` 检查），
模块自身绝不 commit/rollback；合成临时库测试直连 sqlite3。

## 事务与一致性协议（模块契约）

1. **任务/标记成对校验**（镜像恢复账本 marker/ledger 模式）：
   - 两表都不在 → 按**全新库**同事务建表+5 触发器+唯一索引+标记行
     （**诚实边界**：jobs+marker+标记行被有权限者整体删除时，结构与
     全新库无法区分，按新库重建——与恢复账本同款边界，逐字声明）
   - 恰好在其一 → **fail-closed**（表单独丢失/半建，需离线核查）
   - 都在 → 标记行必须存在；5 个期望触发器逐一核对（`tbl_name` 一致），
     本仓库域内**未知触发器**一律拒绝；缺任何 → fail-closed **不自动
     补装**（镜像"自动补装会掩盖保护丢失"口径）；唯一运行索引缺失
     同样 fail-closed
2. **状态转移约束**（触发器层）：只能从 `running` 迁出至
   `completed/failed/abandoned`；绑定列（id/候选/哈希/基线代次/恢复
   代次/输入指纹/固定集合/actor/started_at/lease_until/开始 evidence）
   不可变；`completed ⇒ result_id 与 result_evidence_json 非空`
   （终态证据独立列，开始时未知）；`failed/abandoned ⇒ 两者必须为空`
   ；DELETE/REPLACE 拒绝
3. **过期持久标记 + 提交后告警协议**：过期行一律 UPDATE 为
   `abandoned`（持久标记，随调用方事务提交），告警信息**只随返回值**
   带回（`expire_alerts`）——调用方必须在**提交成功后**才消费告警
   （落闸/日志/通知属未来接线层，本块不做）。
   **二轮双审修订（以此为准，详见开发后交接第二轮）**：start 发现
   过期只标 abandoned 并**返回阻断（不创建新任务）**；入参/JSON/
   时间/长度在修改前验证；事务边界如实化（不承诺「绝不抛」，回滚
   时标记随之回滚）；结构校验升级为定义级（索引/触发器 SQL 片段
   核对）+ marker REPLACE 防护 + 显式类型约束。
4. start 时遇过期 running 行：先 abandoned（持久标记）再启动新任务；
   遇未过期 running 行 → `RegressionJobBusy`；唯一索引并发冲突转译
   busy

## 明确边界（本块不做，如实）

- **尚未跨金标互斥**：唯一索引只约束本表；金标 jobs 另表，两者可同时
  运行——共享数据库事务互斥属接线步
- **尚未正式落闸**：不写 `rule_validation_control`；`expire_alerts`
  的消费方不存在
- **全表含标记被删无法区分旧库**（见协议 1）
- abandoned **不证明旧进程结束**——仅租约到点的持久标记
- 不做业务绑定校验（候选存在性/审核 approve 链/幂等 request_id——
  属接线步）；无审计写入（合成库无账户表）
- 不写 `complete_candidate_regression` 成绩；不接发布；不挂 API

## 测试计划（合成临时库，sqlite3 直连）

全新建库幂等与对象齐备；成对校验四路 fail-closed（丢 jobs 表/丢
marker 表/删标记行/删触发器）+ 未知触发器拒绝 + 索引缺失拒绝；非事务
连接拒绝；start 正常/重复 busy/过期 abandoned+alerts；finish
completed（终态证据严格）/failed/异 actor 拒/租约过期 abandoned 不写
result/绑定列 UPDATE 被触发器拒/completed 缺终态证据被拒；DELETE/
REPLACE 拒；marker 触发器拒。全部显式 BEGIN IMMEDIATE + 临时库。

# 开发前交接：gate_lock 接入 RuleValidationService.validate 可行性审查与实施

日期：2026-11-15　基线：`9bbccea`（闸锁组件 13 passed 已固定提交，未推送）
执行：Claude Code　测试执行：Codex（本会话无法运行命令）

## 可行性审查（已读 validate() 全流程）

`validate()` 结构：槽位（进程内信号量）→ 启动事务（BEGIN IMMEDIATE）→
金标 runner（真实子进程，分钟级）→ 收尾事务 → 异常收尾事务 → finally 归还
槽位。

**可行性结论：可以安全实现**，依据：
- 闸锁是**文件字节锁**（锁文件上 msvcrt），与 SQLite 锁不同体系——同一
  库上「闸锁句柄 + SQLite 连接」共存已在 R9 实测（持禁止删除句柄时
  sqlite 读写提交正常，DELETE/WAL 两模式）
- 无嵌套死锁：全程只获取**一把**闸锁（无锁嵌套）；金标 runner 子进程
  默认不继承句柄（Popen close_fds）；维护循环/其他流程不取闸锁
- 失败路径全覆盖：取锁失败（busy/平台/资源）→ job 未创建、槽位正常
  归还、异常原样上抛；持锁后任何异常 → 异常收尾事务（仍在锁内）→
  finally 释放锁与槽位

## 设计（显式默认关闭的本机试验开关）

- 开关：环境变量 `RULE_VALIDATION_GATE_LOCK=1`；**缺失/其他值 = 原行为
  零变化**（含 Linux 默认兼容）
- 开启时：validate 在槽位之后、启动事务之前取闸锁（域 = 账户库实体，
  超时固定 10 秒），**贯穿启动事务、runner、收尾事务与异常收尾**，最后
  在槽位归还前释放——互斥覆盖到闸状态完全落定
- 失败语义：`GateLockBusy`（另一遵守协议的进程持锁）→ validate 抛出
  （路由层映射 409），job 不创建；非 Windows 开启 →
  `GateLockPlatformUnsupported` 明确拒绝；资源失败 → RuntimeError——
  均不改变现有业务行为（默认关闭时这些代码路径根本不执行）
- **不声称**：阻止旧版/未参与进程；闸锁不构成清场或可解锁依据
- **不解锁、不接恢复工具**；超时固定 10 秒不另加配置面

## 测试计划（新文件 tests/test_rule_validation_gate_wiring.py）

进程内（合成 runner，快速）：默认路径不取锁；开启后持锁中 validate 被
拒（GateLockBusy）且 job 未创建、槽位不泄漏；runner 异常后锁释放 +
job failed；平台拒绝显式；不同库域分离（锁 A 库不影响 B 库 validate）。
**真实独立进程同库竞争**：两子进程真实 validate 同一候选（真实金标）→
恰好一成一 busy（busy 者无 job）；结束后父进程可获取闸锁（正常释放）。
全程合成数据、临时库。

## 边界（如实）

不声称阻止旧版/未参与进程；不构成清场/可解锁依据；真实竞争用例依赖
金标实际耗时 > 10 秒（历史观测成立，若未来金标快于 10 秒该用例需重排）；
本会话未运行任何命令，全部未经实跑。

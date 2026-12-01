# 开发前交接：M1 第三块——最小真实回归实验接线

日期：2026-11-15　基线：`2c07562`　执行：Claude Code
（本会话不运行命令——以下为现状引用与设计，**未经实跑**）

## 目标（boss 指令拆解）

把三个已实现组件接成一条**受控实验生命周期**：持久实验任务仓库
（`rule_regression_jobs`）+ 真实候选回归执行器（`run_full_regression`
）+ 同库互斥（`rule_job_mutex`）。约束：

- 管理员事务内认证（开始与结束各重验）；候选/基线/恢复代次绑定；
- 任何进程清理不确定、崩溃、超时 → 持久保留 running/abandoned 阻断
  ，**不能失败即放行**；
- 不自动处置、不写 `rule_full_regression_results`、不产发布凭据、不
  接发布；
- 前置查证见 `docs/m1-recovery-investigation-2c07562.md`（处置/解锁
  工具已被否决——无法核验的旧现场继续阻断）。

## 现状引用（均已通读）

- `RegressionJobRepository`：start/finish 严格契约（completed 必须携
  带 result_id+非空 result_evidence_json；failed 不得携带；expired→
  abandoned+alerts；actor 绑定；显式事务+Row）；lease 上限 21600s；
  唯一 running 部分索引；append-only 触发器。
- `run_full_regression`：真实子进程+隔离工作区副本+注入校验+完整性
  核验；`run_state∈{completed, incomplete_preserved}`；超时/中断/异
  常 → 进程内不确定事件 + 现场保留；**不写任何表**（dataclass 返回
  ）；仅 Windows；timeout 60–3600s。
- `rule_job_mutex.regression_block_state`：running/过期→abandoned/
  未处置三态阻断（同事务标记、提交后拒绝协议）。
- `RuleVersionStore`：`rule_versions` 追加-only；`rule_active_versions`
  触发器允许且只允许 generation=OLD+1 的 UPDATE（漂移测试可廉价构
  造）；`initialize` 要求内容与当前文件一致（测试用真实 procurement
  品类）。
- 候选行：append-only；测试可直插（FK 需真实 admin user id）。
- 金标 validate 与 approve/publish 守卫已消费回归阻断（前两块成果）
  ——实验运行期间自动互斥，无需新守卫。

## 设计要点

新模块 `app/services/rule_regression_experiment.py`（服务类
`RegressionExperimentService`，无 HTTP 路由）：

1. **开始事务**（BEGIN IMMEDIATE）：`_session(admin=True)` → 候选完
   整性 → 基线绑定（content/sha/generation 对照 active version）→
   `ensure_repository` + `regression_block_state`（阻断→先提交后拒
   绝，与 validate 同协议）→ `start_job`（evidence=运行参数；lease=
   timeout+900s；金标联动 busy/落闸按仓库协议处理）→ 读恢复代次
   （账本缺失 fail-closed）。
2. **真实执行**：`run_full_regression(snapshot, timeout_seconds)`；
   进程内单槽信号量。
3. **结束事务严格复验**：会话重验 → 候选/基线不变 → 结果与候选绑定
   （category/sha）→ 恢复代次未变 → 仓库 finish 契约（租约过期由
   finish 判定→abandoned）：
   - `run_state != completed` 或进程不确定 → **abandoned**（持久阻
     断，提交不是处置）；
   - 安全完成（含测试失败）→ **completed**+如实证据（passed/
     not_passed_reasons 全量入 result_evidence_json）——安全完成的
     失败允许重试，与清场类失败严格区分（docstring 如实声明）；
4. **没有 failed 出路**：结束复验任何失败（撤权/漂移/代次变化/异常
   ）→ 事务回滚、任务**保持 running**（直至租约过期被标 abandoned
   ）——不存在「失败即放行」；
5. 崩溃（进程级）→ running 留存 → 后续启动按租约过期标 abandoned
   （持久阻断链）。

## 测试计划（`tests/test_rule_regression_experiment.py`，临时库）

夹具：真实 procurement 品类版本 + 直插候选（基线+注释变体，FK 用真
实 admin id）+ 金标基础设施初始化。执行器默认以**桩**替换（确定性、
秒级），另有 1 条**真实执行器链路**用例：monkeypatch 执行器 `_ROOT`
为迷你合成仓（拷贝真实 app/config + 单个必过 mini 测试），清单/注
入/完整性走全真实路径。用例：启动（含非管理员拒绝+证据绑定）/成功
（真实链路）/非零（安全完成如实记录）/过期（确定性假时钟→abandoned
持久阻断）/崩溃（uncertain 事件→running 保持→租约过期→abandoned→
持续阻断）/撤权（运行中撤销会话→结束重验拒绝→running 保持）/漂移
（基线代次中途 +1→结束复验拒绝→running 保持）/不确定（incomplete_
preserved→abandoned 持久阻断→重试持续被拒）。

## 边界（如实）

- 实验成绩=实验任务仓库内证据；发布链与正式完整回归表不动；
- 无处置工具——abandoned 阻断无解除途径（刻意）；
- 进程内不确定事件跨重启消失——持久化由租约→abandoned 链承担；
- 本会话不运行命令，交 Codex 实测。

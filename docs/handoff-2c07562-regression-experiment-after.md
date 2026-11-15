# 开发后交接：M1 第三块——最小真实回归实验接线

日期：2026-11-15　基线：`2c07562`　执行：Claude Code　测试执行：Codex
（本会话不运行命令——以下为代码层描述，**未经实跑**）

## ✅ 实测与第五轮守卫更新（如实口径）

- **实验接线专项**：`tests/test_rule_regression_experiment.py`
  **11 passed in 44.06s**、Ruff 0、Pyright 0；
- **任务仓库套件（AST 白名单更新后）**：`test_rule_regression_jobs
  .py` **24 passed in 5.09s**；相关 **Ruff 0 / Pyright 0**；
- 此前关联组合（44 passed 1 failed）的唯一失败为守卫白名单**尚未更
  新**所致（非功能缺陷，第五轮已修）——**不能据此称最终组合全绿**
  （白名单更新后的关联组合未整体重跑）。第五轮修改：
  1. **正向白名单精确扩展至四个受控接入点**（validate / 审核守卫 /
     发布守卫 / **实验接线服务**——本次明确授权），核验收紧为「接入
     点集合精确相等 + 每处恰一个 from-import」；API、路由、发布路径
     等其他模块继续全量 AST 禁止导入（守卫未删、未放宽）；
  2. **新增逆向守卫** `test_no_app_module_imports_experiment_service`
     ：app 包内**任何模块不得导入实验服务**——服务当前仅测试调用，
     无 HTTP 路由、无发布/API 接线；任何生产接入属未来独立审核范
     围，出现导入即报错；
  3. **守卫盲区加固**（两个 AST 守卫同步）：`from app.services import
     <模块>` 形式的包路径导入此前不被尾部匹配捕获——已补「包路径
     （app/app.services）+ 导入名」匹配分支，两种导入形式均落守卫。

### 独立终审与边界（如实，勿称全量完成）

- 独立审核**未发现新确定性阻断**；但**开始记录的金标 manifest 与执
  行器完整 manifest 不同**——任务开始到落库的完整输入一致性**未证
  明**（口径声明见第三轮；正式回归不得使用本试验结果）；
- **真实全量回归、正式发布、受控恢复、网络隔离均未验收**；
- 全量回归未跑；进度表未改写（待真实验收）。

## ⚠️ 第四轮修订（复测 10 passed 1 failed + pyright 2 错）

1. **真实链路迷你仓缺 pyproject.toml**：`_manifest` 无条件读取清单
   的一次完整核对（rule_candidate_validation `_manifest`）——必读项
   = app/**/*.py、config/**/*.yaml、**pyproject.toml**、可选配置文
   件（存在才读）、套件文件、tests/conftest.py、tests/helpers.py、
   声明 fixtures；上轮已补 suite/conftest/helpers/fixtures，本轮补
   最后缺项 **pyproject.toml**（合成最小内容，**不含 pytest 配置节
   **——避免改变子进程 rootdir/配置发现）。至此清单必需项全部齐备。
2. **pyright job_id str|None（196/202）**：开始事务后新增显式校验
   ——`job_id` 非 str 或空 → RuntimeError fail-closed 拒绝（此时任
   务未创建，无 running 行可泄露），不忽略类型、不自动放行。
3. 预期复测：experiment 专项 **11 passed 0 failed**、pyright 0。

## ⚠️ 第三轮修订（复测 9 passed 2 failed + 独立审核口径声明）

1. **真实链路用例 FileNotFoundError**：迷你合成仓缺真实 gold 清单
   读取所需文件（`current_input_manifest → _manifest` 读取套件文件/
   conftest/helpers/fixtures）。已修：`real_chain_env` 以**合成文件**
   补齐 `fixtures/procurement_sample.txt`、`tests/test_procurement_
   gold.py`（套件桩）、`tests/conftest.py`、`tests/helpers.py`——
   **不改生产清单/生产 fixture**；套件桩仅入清单哈希，子进程实际只
   运行 mini 目标（targets 已收窄），空 conftest 不影响收集。
2. **abandon 契约用例 KeyError**：`started["job_id"]` 直接取键——此
   时库内已有未处置 abandoned 行会令 start_job 返回
   `abandoned_pending_disposal`（无 job_id 键）。已修：契约直调重排
   到服务不确定路径**之前**（干净库：先核验闸未落/无未处置行/时钟
   合法 → 启动 → `assert started["started"] is True`（阻断原因随断
   言输出）→ 三态契约核验 → **回滚不留痕**）；之后服务路径产生
   abandoned → 最后断言持续阻断。
3. **ruff F401**（binding 用例残留的未使用 `RegressionExperimentSer
   vice` 导入）——已删。
4. **输入清单口径如实声明**（独立审核）：开始事务记录的
   start_input_manifest_sha256 为**金标口径**清单；执行器结果内含
   **完整回归口径**清单——两口径不同、采样时点不同，**不声称任务开
   始到落库全程输入一致**；服务 docstring 与本交接均如实声明，
   **正式回归不得使用本试验结果**。预期复测：guard/experiment 专项
   **11 passed 0 failed**。

## ⚠️ 第二轮修订（首轮实测 8 failed + 独立审核三点阻断）

首轮实测如实记录：**8 failed**（夹具缺 `RuleVersionStore.initialize`
真实基线 → 全部用例 `_baseline` 抛「品类规则版本未初始化」；ruff
F401 `RuleVersionStore` 未使用）。三点阻断全部修复：

1. **finish_job 不接受 abandoned**（`outcome` 白名单 completed/failed
   之外一律 ValueError）——新增仓库唯一显式废弃 API
   `RegressionJobRepository.abandon_job`（受约束：显式事务+Row；仅原
   发起账户；仅 running 行〔含租约已过〕；**不写处置三字段**；
   running→abandoned 由状态机触发器放行；标记写入后自身不再抛业务
   异常）。实验服务的「不确定/超时」路径改走 abandon_job——abandoned
   持久阻断即时生效，其他连接的 validate/approve/publish/start 持续
   被拒（既有守卫消费）。
2. **start_job 的 recovery_generation 写死 0**——开始事务内**先读取
   真实恢复代次再创建任务**（`recovery_generation=start_generation`
   绑定入库；evidence 同步记录）；结束复验同时核对「当前 unlock 计
   数 == 开始代次」与「任务行存储的 recovery_generation == 开始代
   次」。
3. **_unlock_generation 仅 count**——验证服务构造器内的恢复账本严
   格一致性检查（成对账本/标记行/保护触发器齐全/未知触发器）提取为
   模块函数 `_verify_recovery_ledger(conn)`（**只核验不自动修复**）
   ，构造器与实验服务共用（实验在事务内直接调用，**不重入构造器**
   ）；损坏账本 → 实验开始 fail-closed 拒绝、零任务行产生。

### 测试补充（真实初始化 + 管理员权限正确）

- 夹具补 `RuleVersionStore.initialize`（真实 procurement 品类文件一
  致性校验；管理员令牌）；
- 新增：**非零代次绑定**（预置 1 条 unlock 行 → 任务行
  recovery_generation=1、evidence 记录；运行中再推进 → 结束复验拒
  绝、保持 running）；**损坏账本 fail-closed**（卸 recovery 触发器
  →「恢复账本触发器缺失」拒绝、零任务行）；**abandon_job 契约**
  （服务不确定路径废弃 + 直调三态：非原发起账户拒/正确废弃放行/
  非 running 拒；处置字段零写入；未处置持续阻断后续实验）。
- unlock 行为测试专用直插（append-only 触发器只禁
  UPDATE/DELETE/REPLACE；生产解锁写入器属被否决的恢复工具，不存在
  ——如实）。

## 首轮交付（历史记录）

## 交付内容（1 新服务模块 + 1 新测试文件；前置查证文档见
`docs/m1-recovery-investigation-2c07562.md`，开发前交接
`docs/handoff-2c07562-regression-experiment-before.md`）

### 1. `app/services/rule_regression_experiment.py`（新，无 HTTP 路由）

`RegressionExperimentService.run_experiment(token, candidate_id, *,
timeout_seconds=1800)`——把已实现的三组件接成受控生命周期：

- **开始事务**（BEGIN IMMEDIATE）：`_session(admin=True)` 事务内认证
  → 候选完整性（sha256 内容核验）→ 基线绑定（content/sha/generation
  对照 active version）→ `ensure_repository` + `regression_block_
  state`（阻断 → **先提交后拒绝**，与 validate 同协议）→ 仓库
  `start_job`（evidence=运行参数证据；lease=timeout+900s；金标联动
  busy 直接拒绝、金标过期清理/落闸 → **先提交后拒绝**）→ 读恢复代
  次（账本缺失 fail-closed）。
- **真实执行**：进程内单槽信号量；`run_full_regression`（真实子进程
  +隔离工作区+注入/完整性核验；timeout 60–3600s）。
- **结束事务严格复验**：会话重验 → 发起者一致 → 候选/基线不变 →
  结果与候选绑定（category/sha）→ 恢复代次未变 → 任务仍 running →
  仓库 finish 契约（租约过期由 finish 判定 → abandoned）。
- **没有 failed 出路**（核心安全语义）：结束复验任何失败（撤权/漂移
  /代次变化/结果不匹配/异常）→ 事务回滚、任务**保持 running**（直
  至租约过期被标 abandoned）——不存在「失败即放行」；进程崩溃 →
  running 留存 → 后续启动按租约过期标 abandoned（持久阻断链）。
- 进程清理不确定/超时/中断（`run_state != "completed"` 或进程内不
  确定事件）→ finish 为 **abandoned**（持久阻断；无自动处置，解除
  途径不存在）。
- 安全完成但测试失败（exit 非零/用例失败）→ **completed** + 如实证
  据（passed=False + not_passed_reasons 全量）——允许修复后重试，与
  清场类失败严格区分（docstring 如实声明，请 Codex 复核此决策）。
- 边界：成绩只写实验任务仓库 result_evidence_json（result_id 为本
  地不透明标识）；**不写 `rule_full_regression_results`、不产发布凭
  据、不接发布**；不自动处置。

### 2. `tests/test_rule_regression_experiment.py`（8 用例，临时合成库）

夹具：真实 procurement 品类版本（initialize 校验真实文件）+ 直插候
选（基线+注释变体；FK 真实 admin id）+ 金标基础设施。执行器默认以
确定性桩替换；用例：

1. **启动**：非管理员 AuthorizationError 零写入；管理员运行 →
   completed，evidence_json（参数绑定）+ result_evidence_json（注入
   /完整性）+ result_id + 审计行逐项核验；
2. **成功（真实执行器链路）**：迷你合成仓（拷贝真实 app/config，排
   除缓存与 .env*；清单/注入/完整性/子进程链路全真实）→ passed=
   True、exit_code=0、injection_verified、完整性通过；
3. **非零**：安全完成失败 → completed + passed=False + 原因入证据
   （如实记录，允许重试）；
4. **不确定**：incomplete_preserved → RuntimeError（持久阻断）+
   abandoned/disposition NULL → 重试「未处置」持续被拒；
5. **过期**：确定性假时钟（`_now` 注入）→ finish 判租约过期 →
   abandoned 持久阻断 → 重试持续被拒；
6. **崩溃**：执行器置 uncertain 事件并抛出 → **保持 running**（崩
   溃不收尾）→ 租约过期标记 abandoned → 持续阻断（测试内 clear 事
   件=模拟服务重启，持久化由租约链承担，docstring 如实）；
7. **撤权**：运行中撤销管理员会话（桩内确定性撤销）→ 结束重验
   AuthenticationError → **保持 running**（不放行）；
8. **漂移**：基线代次中途 +1（触发器允许的真实推进形态）→ 结束复
   验 ValueError → **保持 running**。

## 边界（如实）

- 实验成绩 ≠ 发布证据：正式完整回归表与发布链零触碰，发布保持事实
  关闭；
- abandoned 无解除途径（处置工具被否决——无法核验的旧现场继续阻断
  ），持续阻断是刻意语义；
- 进程内不确定事件不跨重启；跨重启持久化由「租约过期→abandoned」
  链承担（已测）；
- 本会话不运行命令；全部交 Codex 独立实测。

## 请 codex 执行与审核

1. `python -X utf8 -m pytest -q tests/test_rule_regression_experiment
   .py tests/test_rule_regression_jobs.py tests/test_rule_job_mutex.py
   tests/test_rule_guard_wiring.py` + ruff + pyright（0 基线）；真实
   链路用例含真实子进程与工作区拷贝，预计数十秒；
2. 复核：开始/结束两次事务内认证与绑定复验；「没有 failed 出路」的
   语义（崩溃/撤权/漂移→running 保持）；清场类失败（abandoned）与
   安全完成失败（completed+如实证据）的区分是否可接受；互斥复用
   （无新守卫代码）；发布链零触碰；
3. 对实验成绩未来接发布前的证据契约意见（本期不实现）。

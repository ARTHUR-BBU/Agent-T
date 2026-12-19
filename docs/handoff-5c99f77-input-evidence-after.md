# 开发后交接：M1 第四块——实验回归输入证据补缺（启动→落库完整输入绑定）

日期：2026-11-15　基线：`5c99f77`　执行：Claude Code　测试执行：Codex
（本会话不运行命令——以下为代码层描述，**未经实跑**）

## ✅ 最终验证（Codex 复测，如实口径）

- **专项**：`tests/test_rule_regression_experiment.py` **17 passed in
  57.81s**；相关 **Ruff 0 / Pyright 0**；
- **独立只读复核**：本次**槽释放与鉴权改动无新明确阻断**；
- **边界（持续有效）**：完整指纹仍存在**事务外窗口/ABA**（前后摘要
  无法证明中途改后还原）；指纹非沙箱、实验成绩**不构成正式发布证据
  **；正式回归不得使用本试验结果；
- **全量回归未跑**；
- 历史失败记录保留如实（第二轮前 8 failed、第三轮 9 passed 2
  failed、第四轮 10 passed 1 failed——均已在对应轮次如实记录并修
  复）；进度表未改写（待真实验收）。

## ⚠️ 第二轮修订（专项 15 passed 53.24s + 独立审核槽位泄漏阻断）

专项首轮 **15 passed / 53.24s、Ruff 0、Pyright 0**。独立审核确定性阻
断：`run_experiment` 取得 `_SLOT` 后、`current_full_manifest()` 位于
try/finally **外**——读取抛错会**泄漏槽**（信号量不归还），后续实验
被永久拒绝。已修：

1. **指纹读取移入 try/finally 范围**：读取抛错 → finally 归还槽位
   → 后续启动不被永久拒绝（干净中止语义不变：任务未创建、零阻断泄
   露）；
2. **只读管理员身份预校验**（耗时全仓扫描前）：
   `accounts.authenticate(token, admin=True)`（只读 BEGIN 事务、廉价
   ）——无效/无权身份不做秒级 IO；**写事务内继续重验**（既有 `_se
   ssion(admin=True)` 不动，防预校验与加锁之间的 TOCTOU）；
3. 新增测试 2 条：**开始指纹读取失败→槽位归还→恢复后再次可启动**
   （首次 OSError、零任务行、第二次运行完成、指纹调用计数 3）；**
   无效身份跳过耗时扫描**（非管理员/无效令牌在指纹函数调用前被拒，
   计数 0、零任务行）。
4. 实验边界维持：失败无虚假成功；不接发布、不自动解锁；正式回归不
   得使用本试验结果。预期复测：**17 passed**、ruff/pyright 0。

## 交付内容（服务模块改造 + 测试更新/新增 4；前置核实与设计见
`docs/handoff-5c99f77-input-evidence-before.md`）

### 核实结论（支撑本次接线的事实）

- `candidate_workspace._full_manifest_at/_full_manifest_paths` **直接
  自 rule_release 导入**（同一函数、同一 20k 文件/512MB 限额）——执
  行器的输入指纹与 `rule_release.current_full_manifest()` **同源可比
  **；生产中执行器 source（`rule_candidate_validation._ROOT`）与
  `rule_release._ROOT` 同指仓库根。

### `rule_regression_experiment.py`（最小可审查修改）

1. **开始前（写锁外）**：`full_start = current_full_manifest()`——指
   纹计算遍历全仓（秒级耗时），**不放入 BEGIN IMMEDIATE 写锁**（避
   免阻塞全部守卫/验证路径）；计算失败（链接/超限）→ 干净中止，任
   务未创建、无阻断泄露；
2. **绑定**：`run_params["full_input_manifest_sha256"] = full_start`
   随任务 evidence 持久化；开始事务内其他绑定/互斥/代次逻辑不变；
3. **结束前（写锁外）重算** `full_end`；读取失败 → `fingerprint_error`
   记为不可核验；
4. **结束事务内纯比较**（锁内无耗时计算）：completed 门槛新增——
   `full_end == full_start` **且** `result.input_manifest_sha256 ==
   full_start` **且** 执行器 `input_integrity_checked/input_integrity
   _ok` 为真；任一漂移/读取失败/不一致 → **abandon_job 持久废弃**
   （不得标记成功）；进程不确定路径原样（abandoned/running 持续阻
   断）；废弃文案更新为「进程清理不确定或输入证据核验未通过」。
5. **诚实声明（docstring 内置）**：前后摘要**无法证明中途 ABA**（改
   后还原不可检）；开始指纹是开始事务**前**的快照（与事务间存在窗
   口）；指纹非沙箱、实验成绩非正式回归凭据；**正式回归不得使用本
   试验结果**；不接正式发布、不自动解锁。

### 测试（`tests/test_rule_regression_experiment.py`，12 用例）

- 夹具统一补完整指纹常量桩（"f"*64；真实链路夹具覆写为迷你仓真实
  指纹——`rule_release._ROOT` 与执行器 `_ROOT` 同根同函数，三方指纹
  真实相等）；`_fake_result` 增加 input_manifest/integrity_ok 参数；
- 新增 4 用例：**开始→执行漂移**（执行器清单≠开始指纹→abandoned）/
  **执行→结束漂移**（结束重算≠开始→abandoned）/**完整性失败**→
  abandoned/**结束指纹读取失败**→abandoned；绑定断言（evidence 含
  full manifest）；既有 8 用例语义不变（启动含绑定断言；撤权/漂移/
  崩溃/过期保持 running/abandoned 原语义）。

## 边界（如实）

- ABA 不可证；前后摘要不构成沙箱；实验成绩非正式回归凭据；发布链
  零触碰；不自动解锁；abandoned 无解除途径（刻意）；
- 本会话不运行命令；全部交 Codex 独立实测。

## 请 codex 执行与审核

1. `python -X utf8 -m pytest -q tests/test_rule_regression_experiment
   .py tests/test_rule_regression_jobs.py tests/test_rule_job_mutex.py
   tests/test_rule_guard_wiring.py` + ruff + pyright（0 基线）；
2. 复核：指纹计算均在写锁外；结束事务内为纯比较；三类漂移/读取失
   败一律不得 completed；真实链路三方指纹相等的依据（同函数同限
   额同根）；ABA/快照窗口的诚实声明；发布链零触碰；
3. 对「指纹与发布 `current_full_manifest` 同源」是否足以支撑未来正
   式回归证据契约的意见（本期不实现）。

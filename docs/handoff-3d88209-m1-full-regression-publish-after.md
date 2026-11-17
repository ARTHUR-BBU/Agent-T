# 开发后交接：M1 完整回归生产者（独立安全审查四项阻断修复版）

> **复核轮三（Hermes 交接审核遗留意见两项 P0，2026-11-17，未提交待复核）**：
> **任务一：请求表运行时结构校验 fail-closed**——成立：原 `CREATE
> TABLE IF NOT EXISTS` 对已存在同名损坏表静默放行（审核员内存库复现
> 退出 0）。已修复：`create_reference_objects` **先查后建**——已存在同
> 名表必须与单一权威 `_REQUESTS_DDL` 的存储形态（`_CANONICAL_STORED_
> SQL`：剥 IF NOT EXISTS+空白归一+小写——`sqlite_master.sql` 不含
> IF NOT EXISTS，与 `rule_regression_jobs._norm_sql` 同款既有教训）逐
> 字比对，不符即 ValueError 拒绝（缺列/伪列/缺主键/sql 为 NULL 均拦
> 截），**先于任何写入**（损坏库字节不变），严禁补空表/删表重建。
> **负例×3**（缺列/伪列/缺主键）+ 损坏库字节不变 + 表原样保留断言；
> **正例**：canonical 同构库幂等放行（正常旧库兼容）；迁移套件 23
> passed 不回归。
> **任务二：旧执行器测试期望与现行策略同步**——成立（`4c7c9e0` 一律
> 拒绝 skip/xfail，`be99dd3` 期望未同步）：正向迷你套件移除 skip 样例
> （2 测试全绿：collected=2/passed=2/skipped=0）；`all_skipped` 用例补
> `unapproved_skip`+`skipped_or_xfail_nodeids` 入账断言钉死现行策略；
> 未放宽执行器、未用 skip 掩盖。
> 开发中修正（如实）：①严格校验首版把自家 canonical 表也拒——
> `sqlite_master` 存储文本不含 IF NOT EXISTS，比对基准改用剥除形态；
> ②测试侧 DDL 字符串手术裁剪出错——改手写三变体。
> **实测门禁（全部实跑；解释器 C:/Python314/python.exe——本轮 PATH 前
> 置了 Hermes venv python（无 pytest），如实换用既有系统解释器）**：
> ①链路专项 **5 passed（120.11s）**；②迁移套件 **23 passed（84.42s）**
> ；③执行器套件 **9 passed / 2 skipped（141.91s）**（skip 为非 Windows
> 既有关卡——**既有失败已修复，本轮零失败**）；④ruff **All checks
> passed**；⑤pyright 触碰 3 文件：服务/路由侧 0 错误；两测试文件各报
> 1 个 `reportMissingImports(pytest)`——**stash 实证 HEAD 同样报错**
> （PATH 切换前同文件为 0 错误，pytest 9.0.2 实际可导入）：环境噪声非
> 本轮引入，如实记录不掩盖；⑥`git diff --check` 0。

> **复核轮二（修复中间版再审查两项确定阻断，2026-11-17）**：
> ①**请求占位残留**——成立：占位 INSERT 先于 start_job，未启动路径
> （gold_control/expired/abandoned pending/Busy）提交后残留 job_id=
> NULL 占位 → 同号永远误报「进行中」。已修复：**仅启动成功才持久请求
> 绑定**（占位 INSERT 移至 start_job 成功之后、同事务携带 job_id）；
> 未启动路径按仓库协议提交安全闸/过期标记（持久）且**零占位**；Busy
> 异常路径事务回滚无残留。**负例实证**：R1 清场不确定→持久废弃；R2
> 被 abandoned 未处置闸拒（409）→ R2 零占位（R1 绑定保留）→ 离线处
> 置替身解除 → R2 同号重试成功落绑定；废弃标记跨尝试持久断言。
> ②**新表未入迁移/巡检**——成立：`rule_full_regression_requests` 不在
> `_ACCOUNT_TABLES`/迁移参考 DDL → 旧迁移 fail-closed 拒绝一切含此表
> 库。已纳入：巡检注册表 + 迁移参考脚本（`_REQUESTS_DDL` 单一权威，
> 运行时建库与参考库逐字同源；`create_reference_objects` 用 `execute`
> 而非 `executescript`——后者隐式 COMMIT 破坏参考脚本显式事务，开发中
> 实测修正）。**真实迁移保留数据测试**（两行含 job/full_result 绑定随
> 迁移保留）+ **伪列变体 fail-closed**（拒绝、源字节不变、无目标）。
> **fail-closed 正式硬关闭保留不变**（`_FULL_REGRESSION_TRUST_READY=
> False`）。
> 复核后实测：链路专项 **4 passed（124.86s）**；迁移套件 **23 passed**
> ；合并（链路+M1 矩阵+规则 API+迁移+account_store）**48 passed
> （296.36s）** 零回归；ruff/pyright/git diff --check 0。

日期：2026-11-17　基线：`3d88209`　执行：Claude Code（全部实跑）

> **安全审查修复轮（demo_review 四项确定风险，逐项核实成立并集中修复）**：
> ①**漂移/绑定核验缺失**——成立：原版仅记录清单不比对。已补记录事务
> 全维核验（任一失格即证据失格 passed=0 + 原因入档）：开始/记录环境清
> 单相等、执行器输入清单==开始清单、恢复代次运行期不变、注入
> （injection_verified ∧ injected==candidate ∧ probe_differs）、范围
> targets/excluded 与服务端常量逐值相等、输入完整性、配置清单一致；
> ②**清场不确定仍 finish completed**——成立：run_state≠completed/
> timed_out/interrupted_descendants → `abandon_job` **持久废弃**（未处
> 置阻断，绝不 finish completed 解除）+ **零成绩行** + 后续启动被未处
> 置 abandoned 阻断（负例实证）；③**信任前提不足即 fail-closed**——
> 成立：代码级硬门禁 `_FULL_REGRESSION_TRUST_READY=False`（前置清单：
> 审批制 nodeid 基线/依赖文件绑定/独立验收——未实现），技术条件全绿也
> **不写 passed=1**；发布门禁（只认最新行 passed=1）原样不动 → 发布
> 保持事实性关闭；前置实现并验收后由代码改动开启，届时全部核验原样生
> 效——**硬门禁是代码不是文档**；④**request_id 只校验未绑定**——成立
> （原版仅 _arguments 格式校验，无幂等）。已正确实现：新表
> `rule_full_regression_requests` PRIMARY KEY(actor_id,request_id)+
> fingerprint——同号同参=幂等回放（返回既有 full_result_id，零重复运
> 行/零新增行）；同号异参=422「已用于不同操作」；运行中同号=409。

## 修复后交付形态

- 服务 `rule_full_regression_service.py`（重写）：开始事务（绑定核验+
  同号去重+互斥登记）→槽内真实执行器→记录事务（绑定复验+全维核验+
  清场不确定持久废弃+诚实落行+硬门禁）；
- 端点 POST `/candidates/{id}/full-regression`（发布域同闸不变）；
- **发布门禁零改动**；既有真实发布成功路径此前不存在（生产表无生产者
  ），本块未撤回任何已开放入口——首轮施工版未提交，正式入口即以
  fail-closed 形态首次落地；
- 测试 `tests/test_m1_full_regression_publish_chain.py`（3 用例）：
  ①主链路 fail-closed（真实子进程迷你套件全绿→passed=false+trust 前
  置明示→审核照常→**发布 422**→零事件/代次不变）；②漂移/代次变化/
  未知清场三负例；③同号回放/同号异参/非管理员/绑定失效/试验关闭。

## 开发中修正（如实）

① `monkeypatch.undo()` 连带撤销夹具补丁致发布域 404——改独立
`context()`；② 未知清场零行断言需对比运行前后行数（前序负例的诚实
failed 行存在）；③ `ensure_repository` 要求 Row factory+显式事务（沿
仓库契约）。

## 实测结果（Claude 实跑，合成隔离库，真实子进程受控迷你套件）

| 命令 | 退出码 | 结果 |
|---|---|---|
| 链路专项（修复版） | **0** | **3 passed（93.03s）** |
| + M1 矩阵 + 规则 API 两专项 | **0** | **11 passed（139.70s）** 零回归 |
| `ruff check app tests` / `pyright`（触碰 3 文件） / `git diff --check` | **0 / 0 / 0** | 全过 |

## 已知预存失败（stash 实证，非本块引入，未越界修复）

`tests/test_full_regression_executor.py::test_executor_runs_real_child_
records_honestly` 在 HEAD 即失败：策略提交 `4c7c9e0`（skip/xfail 一律
拒绝）未同步旧执行器测试期望（`be99dd3`）。本块迷你套件无 skip 不受
影响。

## 边界（如实）

- **fail-closed 是当前交付形态**：生产者恒不产生 passed=1——真实全量
  回归的正式通过在本块**不可能**（硬门禁），前置实现+验收后方可开启；
- 受控迷你套件证明接线与核验逻辑；不声称真实全量集合已跑/网络与依赖
  沙箱/注入 ABA 已覆盖（沿执行器 docstring）；
- 幂等回放仅返回既有 full_result_id 摘要——审计面（谁在何时回放）未
  单独落账，挂账；
- 金标为离线替身；同步端点长阻塞挂账；M1 闭环验收未宣布。

# 开发后交接：旧版（c6867ef）两列表基线库的离线升级组件

> **修复轮④（独立复核口径更正 + 补独立用例，2026-11-17，Claude 实跑
> ）**：上一落闸用例的「未处置」拒绝来自 abandoned 任务**先行阻断**
> （regression_block_state 先查任务侧），不能单独证明 blocked=1 控制
> 闸——已如实更正该用例口径（保留其任务侧保留价值，docstring 声明）
> 并补其四元组含 **updated_at** 对照。新增独立用例
> `test_upgrade_preserves_blocked_control_gate_alone`：**无任何任务
> 行**（回归任务表零行/验证任务表零行）的合成旧库仅持久落闸 → 真实
> 升级后：①控制行**四元组（含 updated_at）**源与副本相等；②控制闸
> 原语 `gold_block_state_and_cleanup` 在副本与源连接均返回
> control_blocked（源侧只读证明锁定升级前已存在）；③真实实验入口在
> 升级副本上被**控制闸**拒绝（「金标安全闸已落」文案——任务侧文案不
> 出现；副本先逐候选重建冻结使清单门放行，控制闸为唯一阻断源）。
> 调试如实：闸原语 fail-closed 要求任务表存在（补零行仓库表）；清单
> 门先于控制闸（冻结后放行）。升级专项 **10 passed**，六专项合并
> **87 passed / 353.53s**。
>
> **口径更正（独立复核②，同日）**：新用例 docstring 曾误称「源与副
> 本均跑真实实验入口」——实际**源仅验证闸原语（只读）**、**仅升级副
> 本**跑真实实验入口（源为初版结构，重建冻结属升级行为，不在源上
> 跑）；docstring 与行内注释已改准。

> **落闸端到端专项（独立复核要求，2026-11-17，Claude 实跑）**：此前
> 升级测试仅断言安全闸控制行**原值相等**，未覆盖 blocked=1 实际锁定
> 形态。新增 `test_upgrade_preserves_blocked_gate_and_old_jobs`：真实
> 账户库先**持久落闸**（blocked=1 + reason='expired_job' + updated_at
> + last_job_id 指向真实任务行，写法同金标过期路径的受保护 UPDATE）
> + 未处置 abandoned 旧任务（仓库 start/abandon 真实 API）+ 初版基线
> 表 → 离线升级后断言：**源与副本均保持锁定**（blocked/reason/
> last_job_id 三元组相等）；副本防复位触发器有效（1→0 复位与
> DELETE 均拒绝）；旧任务原样（status=abandoned/disposition=NULL）
> ；`foreign_key_check` 干净；两域结构核验通过；**运行时在源与副本
> 上都被闸拒绝**（未处置 abandoned 持续阻断，真实服务路径）。升级专
> 项 **9 passed**，六专项合并 **86 passed / 383.10s**。

> **修复轮③（独立复核实证阻断，2026-11-17，Claude 核实修复）**：基
> 础设施核验此前必集只有 account_users+验证三表——真实库 DROP
> account_sessions 后仍被接受（复核以合成隔离库调用真实函数退出 0）
> 。现按 **AccountStore bootstrap 实际必备基础表集合**强制：users/
> **sessions**/login_attempts/login_budget/audit + 验证三表——缺一即
> 拒绝（fail-closed，缺表逐表列入拒绝消息）；假结构/安全闸触发器缺
> 失或被改由同源逐字比对拒绝（沿修复轮②）；**可选业务表保持可选**
> （存在则须逐字匹配，缺失不拒绝）。新增负例：真实库 DROP
> account_sessions → 拒绝且源字节不变、无目标；对照用例证明完整真
> 实库不被误伤。升级专项 **8 passed**，六专项合并 **85 passed /
> 331.81s**。

> **修复轮②（独立审核确定阻断，2026-11-17，Claude 核实修复）**：基
> 础设施核验此前仅查 `account_users`/`control` 表名与控制行 id=1——
> 伪库（`CREATE TABLE account_users(x)` 等）曾通过 fresh。现改为**同
> 源严格结构核验**：升级流程内生成与运行时建库同源的可信参考库，复
> 用通用迁移 `_check_schema` 的逐字比较逻辑（排除基线域四表——其结
> 构由本模块初版/当前校验负责）：账户表假列/缺表、验证控制/任务/结
> 果**三表不完整**、安全闸触发器缺失或被改——一律 fail-closed（源字
> 节不变、无目标）。新增负例：审核方伪库原样复现（假三表齐备到达逐
> 字比对被拒）+ 真实账户库缺验证结果表被拒。升级专项 **7 passed**，
> 六专项合并 **84 passed / 320.47s**。

> **修复轮（独立审核四项阻断，2026-11-17，Claude 逐条核实修复）**：
> ①归档基线表（复合主键）此前无覆盖拒绝——UPDATE/DELETE 触发器在默
> 认 recursive_triggers=0 下挡不住 INSERT OR REPLACE，已加 **BEFORE
> INSERT 同键存在性触发器**（基线归档=复合键、收集归档=result_id，
> 共七件），默认连接与**迁移后副本**均测；②引号表名问题在上一版开
> 发中已改显式建表规避——本轮补双保险：升级输出断言归档表存储 SQL
> **无引号字符** + 「真实升级后再通用迁移」用例保持通过；③归档表存
> 在而当前表缺失（结构不完整/已升级形态）此前误判 fresh——现**拒绝
> （不重复升级）**，源不变；④完全空 SQLite 文件此前报 fresh 成功——
> 现要求**账户/验证基础设施+安全闸控制行**核验（空文件/新库拒绝，
> 初始化请用运行时）；fresh 模式语义改为「真实账户库从未有初版基线
> 表，仅初始化空基线表（非结构升级）」并在报告 `mode_description`
> 明示。四项均以隔离合成库调用真实函数复现并修复（独立审计复现口径
> 一致）。新增用例后升级专项 **6 passed**，六专项合并 **83 passed /
> 304.93s**。

日期：2026-11-17　基线：`2e16f34`　执行：Claude Code（含实跑）

## 交付内容（1 新维护模块 + 2 迁移文件接线 + 1 新测试文件）

1. **`app/services/rule_regression_baseline_upgrade.py`（新，实验维护
   组件，无 HTTP 路由）**：`create_baseline_keyed_copy(source_copy,
   target_dir, *, isolation_confirmed)`。
   - **源零写入**：源副本加写锁（BEGIN IMMEDIATE 阻并发写；锁本身不
     写）+ 只读快照进临时目录 → 全部修改发生在临时输出文件单一事务
     内 → 成功才经 `_publish_directory` 原子发布全新目标目录（目标已
     存在拒绝）；任何失败 → 临时文件丢弃、无目标、源字节不变（用例
     逐字节数字断言）；`isolation_confirmed` 为操作者断言（如实声明）；
   - **不猜测归属**：旧冻结/落档行不含候选身份——逐行摘要核验后**
     原样归档**到 `*_legacy_v1` 表（显式建归档表 + INSERT SELECT 逐
     行复制 + DROP 旧表——**刻意不用 ALTER RENAME**：其存带引号表
     名，与迁移参考库逐字比对不符，实测发现后改为显式复制）；新结构
     表**从空开始**——升级不制造任何可发布证据；
   - **保留全部其余内容**：输出从源整库快照起步，仅动两张基线表；账
     户/审计/安全闸控制行/验证历史/任务行全部原样（用例断言）；完成后
     `ensure_tables` 严格核验 + integrity/foreign_key 检查 + 归档行数
     一致 + 新表空断言；
   - **结构 fail-closed**：两表恰为初版 DDL（已是新结构→「无需升级」
     拒绝；恰缺其一/未知结构→拒绝）；触发器恰为初版五件；行损坏→拒
     绝；归档表配防篡改触发器（UPDATE/DELETE/同 result_id 覆盖拒绝）；
   - **重建路径明确**：升级后的库实验拒绝（无冻结基线），重建 = 逐候
     选 `freeze_expected_nodeids` 重新冻结（实验对照口径，来源审批挂
     账）；输出报告携带 `rebuild_required=True` 与 `limitations` 说明。
2. **通用迁移协同**：`migration_inspection._ACCOUNT_TABLES` 纳入归档
   两表；`account_review_migration._REFERENCE_SCRIPT`（子进程内）导入
   并调用升级模块 `create_archive_reference_objects`（归档对象纳入参
   考库）+ 归档两表成对检查——升级后的库仍可走通用迁移（用例闭环）。
3. **`tests/test_rule_regression_baseline_upgrade.py`（新，5 用例）**：
   升级归档主路径（归档逐字/触发器生效/其余内容原样/源字节不变/结构
   核验通过）；fresh 路径（无初版表→仅建空新表）；失败安全性四连
   （单表/损坏行/已是新结构/断言缺失——源字节不变+无目标）；端到端
   （升级→实验拒绝→逐候选重建→同候选实验完成+落档自描述候选）；
   升级库→通用迁移成功（归档行保留）。

## 实测结果（Claude 实跑，合成隔离临时数据）

| 命令 | 退出码 | 结果 |
|---|---|---|
| `pytest tests/test_rule_regression_baseline_upgrade.py -q` | **0** | **5 passed（12.30s）** |
| 六专项合并 `-q` | **0** | **82 passed（337.51s）** 零回归 |
| `python -m ruff check app tests` | **0** | All checks passed |
| `python -m pyright`（6 个触碰文件） | **0** | 0 errors |
| `git diff --check` | **0** | 仅 LF/CRLF 信息性提示 |

开发中修正（如实）：①初版用 ALTER RENAME 归档——sqlite_master 存带
引号表名致通用迁移结构比对拒绝，实测发现后改为显式建表+复制+DROP；
②fresh 路径归档核验未加守卫（查不存在的归档表），补守卫；③端到端
用例 scope 常量未收窄致重建腿三元组不匹配，补 monkeypatch。

## 边界（如实）

- `isolation_confirmed` 是操作者断言，组件无法证明副本非生产库；快照
  非跨库原子（建议停服拷贝后再升级）；**存量存在与否未经盘点**；
- 升级动作**无审计行/审批流**（离线维护组件无账户会话；归档表+输出
  报告即证据，挂账）；摘要核验只检偶然损坏不防恶意改库（沿基线模块
  口径）；归档表触发器同样可被离线卸除；
- 归档行的候选归属**永不自动授予**——重建必须逐候选显式重新冻结（来
  源审批挂账）；升级不产任何可发布证据；
- 实验组件边界不变：不写正式成绩表、不接发布、不改发布/安全闸；交
  付计划 M1 条目不划掉。

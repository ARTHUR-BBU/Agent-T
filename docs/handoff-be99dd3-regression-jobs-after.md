# 开发后交接：实验性持久回归任务仓库（独立小块，零挂接）

日期：2026-11-15　基线：`be99dd3`　执行：Claude Code　测试执行：Codex
（本会话不运行命令；最终实测以「最终验收记录」为准）

## ✅ 最终验收记录（Codex 实测，2026-11-15）

- 三个契约补丁后，Codex 实测 `tests/test_rule_regression_jobs.py` →
  **18 passed in 4.97s**；**ruff 与 pyright 均 0**。先前各轮失败记录
  （8/3、9/3、2/11、9/6、13/2、14/1）原样保留于修订历史，不删除。
- **独立审核结论**：本机实验仓库范围内**无新确定性阻断**。
- **未完成（如实，均为后续接线步）**：真实跨进程互斥（含与金标的
  共享事务互斥）、正式落闸（expire_alerts 消费方/safety control 接线）、
  权限面、受控恢复（disposition 处置工具）。
- **未做全量回归**：仓库模块为纯新增零挂接，现有 rule 域套件未因本
  块重跑（无引用路径变更），不冒称全量通过。

## ✅ 契约补丁记录（七版实测 15 passed、ruff/pyright 0 之后）

独立复核通过后补三个契约并经最终实测：

1. **completed 终态证据须为非空对象**：`finish_job` 原实现接受空
   dict（`'{}'` 长 2 通过上限校验）与文案「非空终态证据」矛盾——已
   改为「非 result_id / 非 dict / 空 dict」一律拒绝（文案契约保持）；
   测试断言拒绝后任务保持 running。
2. **row_factory 显式契约**：方法按名取列（row["字段"]），默认 tuple
   连接不受支持——新增统一前置校验 `_require_conn`（写方法：事务 +
   Row）/`_require_row_factory`（只读方法：仅 Row），fail-fast；
   模块协议新增第 0 条；测试：默认 tuple 连接的写/只读方法均拒绝。
3. **零挂接反向 AST 导入检查**：原字符串守卫只扫本模块，不能证明
   其他 app 模块未导入——新增 AST 检查：遍历 app 包全部 .py，
   任何 `import`/`from-import` 指向 `rule_regression_jobs` 即失败。
   **边界如实**：覆盖静态导入；动态导入（importlib/字符串拼接）不在
   AST 覆盖范围（零挂接原则下亦无理由使用），交 codex 交叉验证。
   原字符串守卫保留（当前版本实测通过）。

## ⚠️ 第七轮修订（六版复测 13 passed 2 failed，纯测试修正）

## ⚠️ 第七轮修订（六版复测 13 passed 2 failed，纯测试修正）

复测如实记录：**13 passed / 2 failed**、ruff/pyright 0——模块语义全部
通过，2 个失败均为测试自身笔误。修复（仅改测试）：

1. **`test_start_validates_before_any_write`**：bad 字典可能含
   now/lease_seconds 键而调用处又传同名关键字 → TypeError。改为先
   合并全量默认字典再逐键覆盖，调用处只传 `**bad`。
2. **`test_expire_stale_jobs_single_running_row`**：completed 直插行
   `result_evidence_json` 列出现两次且值错位（json 值落到 status 列
   → CHECK failed）→ 列与值一一匹配重写（该列只在 actor_id 前出现
   一次，14 列 9 占位符逐一核对）。
   **第八轮再修（Codex 指令：逐个数）**：第 486 行 VALUES 仍 15 项
   10 占位符对 14 列——已删多余占位符（9 ?对 9 参数）；同查
   DELETE/REPLACE 探针 INSERT 13 值对 12 列——已改显式 12 项 3 占位
   符。全文件 INSERT 已逐个核对（j 行 14/7、k 行 14/9、REPLACE 探针
   12/3、大写行 13/5、marker 2/2、控制行 5/5）。
   **再次复测 14 passed / 1 failed**：上述 VALUES 仍多一个占位符
   （15 项对 14 列）——已逐个数修正为 14 项 9 占位符（与参数个数
   一致），占位符与字面量位置逐一核对（col11='completed'，占位符
   对应 col1/2/3/6/9/10/12/13/14）。

## ⚠️ 第六轮修订（五版实测 2 passed 13 failed：合法 autoindex 被误判）

## ⚠️ 第六轮修订（五版实测 2 passed 13 failed：合法 autoindex 被误判）

实测如实记录：**2 passed / 13 failed**、ruff/pyright 0。核心根因：
`sqlite_autoindex_rule_regression_jobs_1` 在 sqlite_master 中 **sql 为
NULL**，参考采集的 `sql IS NOT NULL` 过滤把它漏掉 → 实库遇到合法
autoindex 即报「未知索引」→ 每个已有库上的第二次 ensure 级联失败。
修复（按双审指令，不依赖 sqlite_master 非空 SQL）：

1. **索引采集改用 PRAGMA**：新增 `_index_profile(conn, table)`——
   `index_list` + `index_xinfo` 精确采集每表**全部**索引的
   （unique, origin, partial, 列结构按 seqno 的 (cid, name, desc,
   collate, key)）；表达式索引 name 为 NULL、cid 为负，两侧口径一致
   可精确比对。
2. **参考库与实库同 PRAGMA 对比**：canonical 新增
   `index_profiles`（每表全部索引画像）；ensure 逐表画像**精确等值**
   （名称集合差 → 集合不一致；属性/列结构差 → 属性或列结构不符）。
3. **用户索引保留精确 SQL 比对**：one_running 的 sqlite_master SQL
   （非空）仍与参考逐字比对（保大小写）；未知/缺失/定义不符三路
   不变；显式断言 one_running = UNIQUE + origin=c + partial=1。
4. **测试同步**：⑥ 同名非唯一索引 → 「索引定义不符」；⑨ 缺索引 →
   「索引缺失」；⑩ 大写伪造 → 「索引定义不符」（保大小写比对）；
   新增断言：主键 autoindex 存在不误报、清理后 start 因未处置
   abandoned 持续阻断。

## ⚠️ 第五轮修订（四版实测 9 passed 6 failed + pyright 1 + 安全复核，2026-11-15）

## ⚠️ 第五轮修订（四版实测 9 passed 6 failed + pyright 1 + 安全复核，2026-11-15）

实测如实记录：**9 passed / 6 failed**、ruff 0、pyright 1 error。逐项修复：

1. **ensure 合法已存在路径漏 `return {"created": False}`**（pyright 1
   error 同根因：落空返回 None 与声明不符；六个失败多为该级联）——已补回。
2. **`_norm_sql` 取消全量 lower（安全复核）**：全量 lower 会把
   `WHERE status='RUNNING'` 错认成 `status='running'`——改为**仅折叠
   空白、保留字符串大小写**，与同一 SQLite 参考库 sqlite_master 保留
   原大小写的 SQL 逐字比对；新增伪造用例：大写状态伪造索引
   （`WHERE status='RUNNING'`）与大写状态行（status='RUNNING' 直接插
   行被表 CHECK 拒）均如实拒绝。
3. **比对范围扩大到表定义与全部索引对象**：两张表的定义 SQL 也与参考
   库逐字比对；索引集合与参考库**完全一致**（含合法 autoindex——
   缺失/未知/定义不符三路分别报错），不再只看单一名与子串。
4. **index 属性映射与参考库完全比对**：`PRAGMA index_list` 的
   （unique, origin, partial）映射按表与参考库整体相等校验，另显式
   断言 one_running = UNIQUE + origin=c + partial=1。
5. **三个用例修复**：坏参 dict 重复 now 键（TypeError 非 ValueError）
   移除；bulk 直插 15 列仅 13 值补齐参数；finish 校验顺序调整——
   completed 先判「携带齐全」（文案契约）再做格式校验，异常文案与
   测试预期一致。

## ⚠️ 第四轮修订（三版实测 2 passed 11 failed 核心回归 + 安全复核两点）

## ⚠️ 第四轮修订（三版实测 2 passed 11 failed 核心回归 + 安全复核两点）

实测如实记录：**2 passed / 11 failed**、ruff/pyright 0。核心根因：
**sqlite_master 会移除 CREATE TRIGGER/INDEX 的 IF NOT EXISTS**，而我
方「与原始可信定义逐字比较」的基准错位——合法库第二次初始化即报
定义不符。修复与安全收口：

1. **比较基准改为 SQLite 实际规范形式（不削弱为子串）**：新增
   `_canonical_objects()`——同一份可信 DDL 在**临时内存库实际执行**，
   读回 sqlite_master 存储的真实规范形式（含其移除 IF NOT EXISTS 后
   的文本）并按模块缓存；触发器/索引逐一与该基准**精确全等比较** +
   核对所属表。
2. **index 属性精确校验**：不只看定义文本——`PRAGMA index_list` 校验
   `one_running_regression` 必须 unique=1、partial=1、origin='c'
   （CREATE 语句产生），属性不符即 fail-closed。
3. **合法 autoindex 识别**：SQLite 为 TEXT 主键生成的
   `sqlite_autoindex_*` 不再误报未知索引（新增断言）。
4. **running→终态处置字段强制为空（双审安全修正）**：此前
   running→abandoned/completed 可同事务预填 disposition/disposed_at/
   disposed_by 绕过持续阻断——transition 触发器现在强制所有
   running→终态转移的处置字段为 NULL（直接 SQL 绕过测试：两种预填
   均被拒）；abandoned 的处置通道保留给**未来离线工具**：disposition/
   disposed_at/disposed_by 三字段齐备才放行、缺一即拒（通道契约测试
   含正常放行与部分字段拒绝）。离线恢复工具仍未实现（如实边界）。
5. **补测**：IF NOT EXISTS 剥离后的二次初始化（提交库新连接 ensure
   通过）；autoindex 非未知断言；处置字段预填绕过两路 + 通道契约。

## ⚠️ 第三轮修订（复测 9 passed 3 failed + 双审安全核心修正，2026-11-15）

## ⚠️ 第三轮修订（复测 9 passed 3 failed + 双审安全核心修正，2026-11-15）

复测如实记录：**9 passed / 3 failed**、ruff/pyright 0。三个失败修复：
①`test_start_validates_before_any_write` 一条坏参 dict 重复传 now
（TypeError 而非 ValueError）→ 移除重复键；②bulk 用例直插多个
running 行违反唯一运行索引 → 重写为单过期行 + completed 行（schema
保证同一时刻至多一个 running，多行批量场景结构性不可能）；③finish
负例走 helper 被默认参数覆盖 → 负例全部改直调模块。双审安全核心修正：

1. **提交不是处置（语义重写）**：此前「abandoned 提交后即可再次
   start」把提交当处置、提供了无依据的自动解除——已删除。现在：
   未处置 abandoned 行（disposition IS NULL）**持续阻断 start**
   （跨连接、跨任意时间重试一致）；新增 `abandoned_pending_disposal`
   阻断结果列出全部未处置 job；`list_pending_disposal` 只读清单供
   未来离线工具审阅；**模块没有任何写入 disposition 的方法**（恢复
   途径不存在于本模块），测试含「无解除方法 + 源码无 disposition
   写入」守卫；transition 触发器开放 abandoned→abandoned 的**仅
   disposition 三字段**变更通道（绑定/结果列仍不可变），供未来处置
   工具使用——处置工具本身仍未实现。
2. **结构校验升级为可信完整定义逐字比对**：此前 SQL 子串匹配可被
   「候选列唯一索引」「WHEN 0 触发器」冒充——现在每个触发器/唯一
   索引与**可信完整定义**规范化逐字比对 + 核对所属表；本仓库域
   **未知索引**也拒绝（新增两路冒充测试：WHEN 0 触发器、伪造候选列
   索引均被拒）。

## ⚠️ 第二轮修订（实测 8 passed 3 failed + pyright 14 + 双审安全阻断，2026-11-15）

## ⚠️ 第二轮修订（实测 8 passed 3 failed + pyright 14 + 双审安全阻断，2026-11-15）

实测如实记录：**8 passed / 3 failed**（①pair_checks 临时库父目录不存在
——`_repo` 路径拼接错误，已修为显式库文件路径；②bulk 用例期望旧行仍
running 与 start 自动过期实现冲突——实现语义本就被本轮否决，随语义
重写一并修复；③failed 用例 helper 默认注入终态证据错传——helper 改为
仅 completed 注入）、ruff 0、pyright 测试 **14 个 OptionalSubscript**
（get_job/get_running 可空返回直接下标——补 `is not None` 断言消除）。
独立双审安全阻断修复：

1. **过期阻断语义（重写）**：start 发现过期 running 行——**仅置
   abandoned 并返回阻断（started=False / outcome=expired_blocked），
   不再创建新任务**；旧行为（标记后继续 json/insert，后续异常回滚
   标记且旧进程可能存活时启动新任务）已删除。调用方须完成持久处置
   （提交后库内状态=abandoned 且无 running，即仓库层处置完成信号）
   才能再次启动；旧进程可能仍在运行——abandoned 非清场证明，写入
   docstring 与测试。
2. **入参验证先于一切修改**：类型/有限时间（NaN/inf 拒）/长度上限/
   JSON 序列化上限（64KB）全部在写库前逐一拒绝——测试断言失败后
   任务行数为 0。
3. **事务边界如实化**：删除「绝不抛」表述——如实为「标记写入后本
   方法自身不再抛业务异常；调用方回滚/连接失败时标记随之回滚，模块
   不承诺跨回滚存活」。
4. **结构校验升级为定义级**：唯一部分索引与 6 个触发器逐一核对
   **规范化 SQL 定义片段**（不只看名字）——同名非唯一索引替换、触发
   器文案篡改均被拒（新测试）；marker 增加 no_replace 触发器
   （INSERT OR REPLACE 防护，新测试）。
5. **显式类型约束**：jobs 表 CHECK（id 32 位文本、代次 typeof=integer、
   时间 typeof=real 且 ≥0、各文本长度上限、JSON 列 2–64KB）；模块侧
   now/lease 有限数值校验并 float 归一（int 绑定不再是 real 的隐患
   消除）。
6. **新测试**：两连接校验「阻断状态提交可见」（第二连接见 abandoned、
   无 running、处置后重试成功）；入参前置验证零写入；定义篡改两路。

边界维持：无业务接线、无正式落闸（expire_alerts 仍无消费方）、不生成
发布证据、跨金标互斥仍挂账、abandoned 非清场证明——均如实未变。

## 首轮交付（历史记录）

## 交付内容（1 个新模块 + 1 个新测试文件 + 前后交接）

### 1. `app/services/rule_regression_jobs.py`（纯新增，零既有文件改动）

`RegressionJobRepository`——实验性持久回归任务仓库，**零挂接**：不被
任何 API/验证/发布/审核流程引用；不写任何安全闸表、不写正式回归结果
表、不产生发布凭据。**只操作调用方传入的明确 SQLite 连接**（要求
`in_transaction`，否则拒绝；模块自身绝不 commit/rollback）。

**任务/标记成对校验**（解决「CREATE IF NOT EXISTS 区分不了表被删与
旧库升级」）：
- 两表恰缺其一 → fail-closed「结构不完整，需离线核查」
- 都在 → 标记行必须存在；5 个期望触发器逐一核对（含 `tbl_name`）；
  本仓库域**未知触发器**拒绝；缺触发器/缺唯一运行索引 fail-closed
  **不自动补装**（自动补装会掩盖保护丢失）
- 都不在 → 全新库同事务建库（逐条 execute，不用 executescript——
  其隐式提交会拆散调用方事务）
- **诚实边界（docstring 逐字）**：jobs+marker+标记行被有权限者整体
  删除时，结构与全新库无法区分，按新库重建（与恢复账本同款离线处置
  边界）

**状态转移约束**（触发器层）：只能从 running 迁出至
completed/failed/abandoned；绑定列（id/候选/哈希/基线代次/恢复代次/
输入指纹/固定集合/actor/started_at/lease_until/开始 evidence）不可变；
completed ⇒ result_id 与 `result_evidence_json`（**终态证据独立列**，
开始时未知、终态严格绑定）均非空；failed/abandoned ⇒ 两者必须为空；
DELETE/REPLACE 拒绝；marker 表 no_update/no_delete；部分唯一索引
`one_running_regression`（全局单运行）。

**过期持久标记 + 提交后告警协议**（回应审查①）：
- start 遇过期 running 行 → 同事务置 abandoned（持久标记），告警只
  放进返回值 `expire_alerts`，**标记写入后只返回、绝不抛**（不会回滚
  掉标记）；未过期 running → `RegressionJobBusy`；并发撞唯一索引 →
  转译 busy
- finish 遇租约已过 → abandoned + outcome="expired" + alerts，**不写
  终态**（过期不证明旧进程结束，只是租约到点）；completed 强制携带
  result_id + 非空终态证据，failed 强制两者为空，异 actor 拒绝
- `expire_stale_jobs` 批量清理同样只返回告警
- **告警消费方不存在**：落闸/日志/通知属未来接线层，调用方必须在
  **提交成功后**才消费 alerts——协议写死在模块 docstring

### 2. `tests/test_rule_regression_jobs.py`（10 个用例，合成临时库）

1. 建库幂等 + 对象/触发器/索引/标记行齐备
2. 成对校验六路 fail-closed：恰缺 jobs 表 / 恰缺 marker 表 / 删标记
   行 / 删 transition 触发器（**并断言未自动补装**）/ 未知触发器 /
   缺唯一索引
3. 非事务连接一律拒绝
4. start→finish(completed) 全链：终态证据独立列入库、绑定字段一致、
   绑定列/租约 UPDATE 被触发器拒
5. 未过期 running → busy（不产生第二行）
6. start 内过期协议：abandoned + alerts 逐字段断言 + 新任务正常启动
7. 批量过期清理：只动过期行、未过期不动、逐行告警
8. finish 租约过期：abandoned、不写终态
9. 终态严格矩阵：异 actor 拒 / failed 带结果拒 / completed 缺证据拒
   （两种）/ 非 running 再终态模块拒 + 绕过模块 UPDATE 触发器拒
10. DELETE/REPLACE/标记触发器拒绝；**零挂接源码守卫**：模块源码不得
    出现 `complete_candidate_regression`/`rule_validation_control`/
    `rule_full_regression_results`/`require_validation_ready`/
    `RuleReleaseService`/`RuleValidationService`/`arm_control`/
    `APIRouter`/`publish` 任一符号

## 明确边界（未完成项，如实——不冒充收口）

- **尚未跨金标互斥**：唯一运行索引只约束本表；金标任务另表，两者可
  同时运行。共享数据库事务互斥属接线步（审查②），本块未实现
- **尚未正式落闸**：不写 `rule_validation_control`；`expire_alerts`
  无消费方——过期后未处理的状态只存在于本仓库行内
- **全表含标记被删无法区分旧库**（协议内逐字声明）
- `abandoned` 不证明旧进程结束
- 不做业务绑定校验（候选存在性/审核链/request_id 幂等）；无审计写入
- **不写 `complete_candidate_regression` 范围正式成绩、禁接正式发布**
  （审查⑥）；零挂接由测试 10 的源码守卫断言
- 接线时的已知设计前提（供下轮参考）：正式接线须实现审查②的共享
  事务互斥、④的 control 诊断区分（不得把回归任务 id 冒充金标 job）、
  ⑤的终态绑定对接执行器 result、⑥保持关闭

## 剩余事项（已实测，无需复跑；仅剩接线步审核与实现）

仓库模块实验范围已实测收口（18 passed、ruff/pyright 0、独立审核无新
确定性阻断）。**剩余均为接线步工作，尚未实现**：

1. **真实跨进程互斥**：与金标任务的共享数据库事务互斥（本块唯一
   运行索引只约束本表，跨表互斥挂账）
2. **正式落闸**：`expire_alerts` 消费方与 safety control 接线（当前
   告警无消费方；`control.last_job_id` 诊断须区分金标/回归任务，不得
   冒充）
3. **权限面**：发起/完成的管理员门（复用 `_release_accounts` 口径）
   与审计写入
4. **受控恢复**：disposition 处置工具（模块已保留通道与触发器契约，
   工具本身未实现；abandoned 非清场证明边界维持）
5. **发布保持关闭**：`complete_candidate_regression` 正式成绩与发布
   入口接线属更后续步骤，须另行设计审核
6. **终态绑定**：执行器 result 与仓库行 result_evidence_json 的对接
   （执行器 result 字段 → 证据 JSON 的映射规格）

## 请 codex 审核（不再复跑已测节点）

对上述接线步逐项给设计意见（尤其共享事务互斥与 control 诊断区分的
具体方案），确认后按块施工；如对仓库模块契约本身有进一步修改意见，
随下一块一并提出。

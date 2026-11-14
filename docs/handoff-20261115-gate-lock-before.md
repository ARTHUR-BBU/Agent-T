# 开发前交接：最小跨进程协调组件（安全恢复 v4 基础）

日期：2026-11-15　基线：`d2ec754`（只读诊断 17 passed 已固定提交，未推送）
执行：Claude Code　测试执行：Codex（本会话无法运行命令）

## R11 追加（codex 指出：SQLite 兼容验证覆盖不足）

现有 DELETE/WAL 写入用例**先等持锁进程退出**再验证——未证明「另一真实
进程**持续持锁**时」SQLite 读写提交兼容。补针对性用例
`test_sqlite_rw_commit_while_another_real_process_holds_lock`：
- 进程 A 经**文件握手**（held 信号）真实持锁并**持续持有**（轮询 release
  信号文件，收到才退出）；进程 B 在 A 持锁期间连接同一合成库完成
  写+提交+读（DELETE/WAL 参数化）
- 严格验证：**每个断言阶段检查 A 存活**（`proc.poll() is None`）且冲突
  获取仍被拒——B 的 SQLite 写事务已提交结束，busy 只能来自协调锁，
  **区分 SQLite 写锁与协调锁**
- 失败清理：finally 写释放信号 → wait(10s) → 兜底强杀——回收 A 及全部
  子进程；仅临时库
本阶段只改测试与前后交接：不改业务逻辑、不接入业务、不执行恢复、
不碰真实库密钥。

## 现有实现审读（真实流程与 Windows 部分）

- **现有协调 = 每事务 SQLite 写锁**：`validate()/initialize()/publish()` 等
  各自在 `BEGIN IMMEDIATE` 内串行化，事务结束即释放——**没有任何跨事务、
  跨进程的命名互斥**；维护循环（owned_review_maintenance）与服务实例之间
  也仅靠 SQLite 锁。
- **Windows 真实进程先例**：`regression_process.py` 用 Job Object 管金标
  进程树（Windows 专用，非 Windows 直接抛错）——本组件沿用该平台边界。
- `local_access.py` 是 HTTP 回环守卫，与进程协调无关；无可复用原语。

## 本块范围（最小跨进程协调组件）

新模块 `app/services/gate_lock.py`：
- `acquire_gate_lock(db_path, *, timeout_seconds=10.0)` 上下文管理器 +
  `GateLockBusy` 异常
- **锁域 = 同一 ACCOUNT_DB_PATH 实体**：以 `CreateFileW`+`GetFileInformation
  ByHandle` 取（卷序列号, 文件索引）实体标识，派生锁文件名（当前用户 TEMP
  下）；不同路径字符串指向同一物理文件 → 同一锁域
- **Windows 互斥**：`msvcrt.locking` 锁锁文件首字节（`LK_NBLCK` 非阻塞
  轮询 + 有界超时）；**异常释放**：句柄随进程消亡由 OS 关闭——持锁进程
  被强杀后锁自动可用（无陈锁问题）；上下文退出显式解锁
- **诚实边界**（模块说明 + 返回元数据固定携带）：锁只协调**遵守本协议**
  的程序；旧版本服务/不认识锁的程序/其他主机**不受控**；锁不构成进程
  清场证明，**不构成可安全解锁依据**
- 非 Windows：RuntimeError（与 regression_process 同款平台边界）

**不做**：不实现/不暴露解锁流程；不接入选定业务路径（纯新增，普通单进程
启动**零变化**——接线属后续独立评审步骤）；不改真实数据库；不动安全闸
语义；锁文件只作字节锁（不写内容、不删除文件——避免删除竞态）。

## 测试计划（新文件 tests/test_gate_lock.py，合成库 + 真实子进程）

1. 同实体互斥：真实子进程持锁 → 本进程获取被拒（有界超时）
2. **异常释放**：强杀持锁子进程 → 锁立即再可得（OS 自动释放）
3. 路径别名同域：`.\` 相对/带点形式与直接路径互斥
4. 不同库不同域：两库同时持锁
5. 超时有界：timeout_seconds 被尊重
6. 上下文异常释放：with 体抛错后立即可再获取
7. 边界元数据存在

## 边界（如实）

不实现解锁/恢复；接线未做（未来验证与离线恢复共用，接线另行评审）；
本会话无法运行命令——全部未经实跑；多进程测试依赖 Windows 文件锁语义。

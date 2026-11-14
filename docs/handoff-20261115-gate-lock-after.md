# 开发后交接：最小跨进程协调组件（安全恢复 v4 基础）

日期：2026-11-15　基线：`d2ec754`　执行：Claude Code　测试执行：Codex
（本会话 Bash 禁用，未运行任何命令/测试——以下为代码层描述，未经实跑）
修订：R8 按 codex 实跑（7 passed 但 Ruff 2 错）与独立安全审核四点重写；
R9 按 codex 复跑（9 passed）后的独立安全复核三点收口；R10 按 codex 真
Windows 实跑（10 failed / 1 passed）修正 FOLDERID_Profile GUID 错误并补
子进程失败诊断；R11 补并发持锁 SQLite 兼容用例（见下），codex 实跑
**13 passed in 22.48s，Ruff 通过**；独立审核确认新测试确实在另一进程
持锁时完成 SQLite DELETE/WAL 读写，且确认**未参与协调者仍可正常写入**
（组件只约束遵守协议的进程，**不能、也不声称阻止全部写入**）；仅修
清理健壮性一处（R12：释放信号写入失败不再掩盖原异常/跳过回收）。

## ✅ 最终测试结果（codex 真 Windows 实跑，R10 修正版）

`tests/test_gate_lock.py` → **11 passed in 20.13s，退出码 0**；独立安全
复核**未发现确定的本机阻断**。

### 测试演变（如实记录）

| 轮次 | 结果 | 说明 |
|---|---|---|
| 初版（R7） | 7 passed | TEMP 依赖锁域、取锁泄漏、无替换保护、Linux 导入失败等问题当时未暴露 |
| R8 修订版 | Ruff 2 错（未入跑） | ctypes 重复导入 |
| R9 修订版实跑 | 10 failed / 1 passed | FOLDERID_Profile GUID 写错 → SHGetKnownFolderPath 全部失败 |
| R10 修正版 | **11 passed** | GUID 按官方值纠正 + 子进程 stderr 诊断 |

### 测试范围与不证明事项（如实声明）

- **部分不证明**：他进程持锁时本进程**读写提交**兼容已被 R11 用例证明
  （DELETE/WAL 两模式）；但「本进程**开启写事务期间**他进程抢锁/冲突获取」
  等更复杂交织仍**未证明**（留待接线后按真实流程设计）
- **锁尚未接业务**：validate/initialize/publish/维护循环/启动流程零变化；
  接线属后续独立评审
- **不控制**：旧版本服务、不认识本锁的程序、其他主机、跨用户场景
- **不代表可解锁**：解锁受控流程未实现；持锁不构成进程清场证明
- **Linux 未验证**：真实 Linux 未验收（组件 Windows 专用，非 Windows
  调用时抛明确平台异常；测试模块非 Windows 整体跳过）

## R12 清理健壮性修正（codex 实跑 13 passed 后唯一小问题）

`test_sqlite_rw_commit_while_another_real_process_holds_lock` 的 finally：
`release.write_text` 自身失败会让 wait/kill 被跳过、并**掩盖原测试异常**
——已改为信号写入包 try/except（失败走兜底强杀路径），`proc.wait` +
`kill` 兜底无条件执行。

## R10 修正（codex 真 Windows 实跑 10 failed / 1 passed 后）

1. **FOLDERID_Profile GUID 纠正**：此前误写 0x491E922F… 导致
   SHGetKnownFolderPath 全部失败 → 10 failed。已改为 Microsoft Learn
   knownfolderid 官方值 **{5E6C858F-0E22-4760-9AFE-EA3317B67173}**
   （Data1=0x5E6C858F, Data2=0x0E22, Data3=0x4760, Data4=9A FE EA 33 17 B6
   71 73），并对 ctypes GUID 内存布局（DWORD/USHORT/USHORT/8字节，小端
   字段原样排列）做了注释级核对——布局本身正确，错在 GUID 值。
2. **子进程失败诊断**：持锁子进程 stderr 从 DEVNULL 改落临时日志文件，
   提前退出时 pytest.fail 附 stderr 尾部（≤600 字符）——不再只见 code 1；
   内容为合成路径下的脚本诊断，无敏感信息。
3. 其余实现（锁目录令牌 API、句柄穿透持锁期、复核身份、延迟导入）经
   核对符合既定目标，未改动。

## R11 补测（codex 指出：SQLite 兼容验证覆盖不足）

新增 `test_sqlite_rw_commit_while_another_real_process_holds_lock`
（DELETE/WAL 参数化，共 2 项）：
- 进程 A 文件握手真实持锁并**持续持有**（轮询 release 信号文件才退出）；
  进程 B 在 A 持锁期间连接同一合成库完成写+提交+读
- 严格验证：每阶段断言 A 存活（`proc.poll() is None`）；B 的写事务提交
  结束后冲突获取仍被拒——**busy 来自协调锁而非 B 的 SQLite 锁**（两类
  锁可区分）
- 失败清理：finally 写释放信号 → wait(10s) → 兜底强杀；只用临时库
**范围声明更新**：此前「不证明他进程持锁时 SQLite 兼容」一项**已被本
用例覆盖**（他进程持锁 + 本进程读写提交）；仍不证明：本进程**开启写
事务期间**他进程抢锁等更复杂交织。

## R9 安全复核收口（codex 9 passed 后三点）

1. **锁目录改用用户令牌 API**：`expanduser("~")` 在 Windows 可被
   `USERPROFILE` 环境变量控制——改为 `SHGetKnownFolderPath(FOLDERID_Profile)`
   从 **Windows 当前用户令牌**取可信 profile（不读任何环境变量）；API
   失败/目录异常一律 fail-closed。新增测试：子进程 **USERPROFILE 与
   TEMP/TMP 全部改写**仍互斥（锁域不分裂）。
2. **持锁期间 sqlite 正常 IO 验证**：持禁止删除句柄时 sqlite 正常读、写、
   提交——**DELETE 与 WAL 两种日志模式分别参数化验证**（删除保护不破坏
   正常业务 IO）。
3. **硬链接测试清理顺序**：持删除保护句柄的子进程未退出时 unlink 硬链接
   会被 OS 拒绝——所有失败路径先 `terminate/wait` 后清理，保证不残留
   进程、不残留链接。
4. 边界文案同步：锁目录来源改为「Windows 用户令牌取得可信 profile（不读
   环境变量）」。

## R8 修正明细（codex 实跑 + 独立安全审核四点）

1. **取锁泄漏**：原实现返回 CM 前已持锁——调用方未 enter 即永久泄漏。
   改为 `@contextmanager` 生成器：**进入时才获取**，获取前后任何失败都
   关闭 fd/句柄；调用方不进入 = 什么都没发生。
2. **锁目录不依赖 TEMP**：改固定同用户目录 `%USERPROFILE%\.agent-t-gate-locks`
   ——不同进程 TEMP/TMP 不同**不再分裂锁域**；目录缺失则创建，符号链接/
   创建失败 fail-closed 拒绝。新增测试：持锁子进程与主进程 TEMP 不同仍互斥。
3. **文件替换竞态**：原实现取身份后即关库句柄——取锁期间文件可被替换
   造成锁域漂移。改为**无 FILE_SHARE_DELETE 的目标库句柄穿透整个持锁期**
   （持锁期间删除/替换被 OS 拒绝），且**加锁后重开句柄复核身份**，不一致
   fail-closed。新增测试：持锁期间 `os.replace` 被拒、原文件在；持锁期
   结束后替换恢复可用。
4. **平台导入**：`msvcrt`/ctypes 延迟导入——Linux 导入本模块不再
   ModuleNotFoundError（不破坏测试收集）；调用时抛明确平台异常
   `GateLockPlatformUnsupported`；测试模块 `pytestmark` 非 Windows 跳过；
   **真实 Linux 未验收继续挂账**。
5. **Ruff 2 错**：ctypes 重复未使用导入已清（全部收敛到 `_ctypes_kernel`）。
6. 新增测试：TEMP 不同互斥、持锁期替换被拒+结束后恢复，共 9 项。

## 覆盖的测试（11 项，合成库 + 真实子进程持锁脚本）

1. 同实体互斥（真实子进程持锁 → 本进程 GateLockBusy；退出后可得）
2. 强杀自动释放（kill 后秒级可得，无陈锁）
3. 硬链接别名同域（清理先终止子进程，R9 修订）
4. 不同库不同域
5. 超时窗口有界
6. 上下文异常释放 + 边界元数据断言
7. 非法路径/超时参数拒绝
8. **USERPROFILE+TEMP 全改写仍互斥**（R9 新增）
9. **持锁期 sqlite 读写提交正常——DELETE/WAL 两模式**（R9 新增）
10. **持锁期删除/替换被拒 + 结束后恢复**（R8 新增）

## 诚实边界（维持并强化）

- 锁只协调遵守本协议的程序；旧版本服务、不认识本锁的程序、其他主机
  **不受控**；仅保证支持的 Windows 本地文件场景
- 持锁不构成进程清场证明；不构成可安全解锁的依据（解锁受控流程未实现）
- 锁文件在当前用户固定目录；跨用户场景不在锁域内

## 与既有约定的一致性（维持）

- 未实现/未暴露任何解锁；账户与规则安全闸语义原样；**零业务路径接入**
  （普通单进程启动零变化，接线属后续独立评审）
- 不做机器重启；不改真实数据库

## 本步未实现（如实）

- 解锁/恢复流程本身；接线；旧版进程/跨主机控制；真实 Linux 验收
- 本会话无法运行任何命令——**全部未经实跑**，请 codex 独立执行：
  `python -X utf8 -m pytest -q tests/test_gate_lock.py` + Ruff + pyright
  （新文件应 0 错；漂移 13 错挂账在案）。复核点：①非 Windows 收集不报错；
  ②不同 TEMP 两进程互斥；③持锁期替换被拒+结束后恢复；④强杀自动释放；
  ⑤未 enter 不持锁（无泄漏）；⑥启动零变化


## 新增文件（纯新增 2 个，无既有代码改动）

### 1. `app/services/gate_lock.py`

- `acquire_gate_lock(db_path, *, timeout_seconds=10.0, poll_interval=0.05)`
  上下文管理器；有界超时内未获得 → `GateLockBusy`
- **锁域 = 库文件实体**：`CreateFileW`+`GetFileInformationByHandle` 取
  （卷序列号, 文件索引）→ 派生锁文件名（当前用户 TEMP）；不同路径字符串
  指向同一物理文件（含硬链接）→ 同一锁域；不同库 → 不同锁域
- **Windows 互斥**：锁文件首字节 `msvcrt.locking`（`LK_NBLCK` 轮询 +
  有界超时；超时参数校验 0<t≤600）
- **异常释放**：①上下文 finally 显式 unlock 字节区间 + 关句柄；②with 体
  异常照常释放；③**持锁进程被强杀 → OS 关句柄自动释放**（无陈锁问题）
- **锁文件语义**：0 字节占位、不写内容、**不删除**（删除会引入释放竞态）
- **平台**：Windows 专用（非 Windows 构造即抛 RuntimeError，与
  `regression_process` 同款边界）
- **不接入任何现有业务路径**——validate/initialize/publish/维护循环/
  启动流程零变化；普通单进程启动**无阻断回归**（纯新增模块，接线属
  后续独立评审步骤）

### 2. `tests/test_gate_lock.py`（7 项，合成库 + 真实子进程持锁脚本）

1. **同实体互斥**：真实子进程持锁 → 本进程 `GateLockBusy`（有界超时）；
   子进程退出后立即可获取
2. **强杀自动释放**：强杀持锁子进程 → 秒级再可得（OS 关句柄，无陈锁）
3. **路径别名同域**：硬链接（不同路径、同一物理文件实体）互斥
4. **不同库不同域**：两库同时持锁互不阻塞
5. **超时有界**：timeout_seconds 被尊重（0.5s 实测窗口）
6. **上下文异常释放**：with 体抛错后立即可再获取；边界元数据断言
   （不认识本锁的程序不受控 / 不构成可安全解锁）
7. **非法路径/超时参数拒绝**

### 诚实边界（模块说明 + 每个锁对象自带 boundaries 元数据）

- 锁只协调**遵守本协议**（app.services.gate_lock）的程序；旧版本服务、
  不认识本锁的程序、其他主机**不受控**
- 持锁**不构成**进程清场证明；**不构成**可安全解锁的依据（解锁受控流程
  未实现）
- 锁文件在当前用户 TEMP——跨用户场景不在锁域内

## 与既有约定的一致性

- 未实现/未暴露任何解锁；账户与规则安全闸语义原样（validate/审核/发布/
  风险闸零改动）
- 平台边界与 `regression_process` 同款；不做机器重启；不改真实数据库

## 本步**未实现**（如实）

- 解锁/恢复流程本身（本组件只是未来**可选用**的协调原语）；接线到
  validate/离线恢复（属后续独立评审）；旧版进程/跨主机控制（明确不受控）
- 本会话无法运行任何命令——**全部未经实跑**，请 codex 独立执行：
  `python -X utf8 -m pytest -q tests/test_gate_lock.py` + Ruff + pyright
  （新文件应 0 错；漂移 13 错挂账在案）。多进程用例依赖 Windows 文件锁；
  持锁窗口 3 秒、强杀用例 kill 后 5 秒内应可得
- 复核点：①真实子进程互斥；②强杀自动释放；③硬链接同域；④超时窗口；
  ⑤零业务路径接入（启动零变化）

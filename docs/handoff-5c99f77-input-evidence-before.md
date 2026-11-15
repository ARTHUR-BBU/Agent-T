# 开发前交接：M1 第四块——实验回归输入证据补缺（启动→落库完整输入绑定）

日期：2026-11-15　基线：`5c99f77`　执行：Claude Code
（本会话不运行命令——以下为现状核实与设计，**未经实跑**）

## 缺口（独立审核确认）

实验服务开始事务记录的 `start_input_manifest_sha256` 为**金标口径**
清单（`current_input_manifest`：app/config/套件/fixtures 子集）；
执行器返回的是**完整回归口径**清单（`_full_manifest_at`：app/
config/tests 全集+根文件）。两口径不同、采样时点不同——「任务开始
到成绩落库的完整输入一致」未证明。

## 现状核实（已通读）

- **`rule_release.current_full_manifest`**：`_full_manifest_at(_ROOT,
  max_files=20_000, max_bytes=512MB)`——与发布校验同源；含环境载荷
  （python/依赖包清单）。
- **`candidate_workspace`**：`_full_manifest_at/_full_manifest_paths`
  **直接自 rule_release 导入**（同一函数、同一限额）——执行器的
  source 快照与发布口径**逐字可比**。
- **`run_full_regression`**：`input_manifest = _full_manifest_at
  (source)`（运行前）；复制前后一致性检查；结束后
  `workspace.verify_integrity()` 重算 **source 与 workspace 双方**
  指纹（`input_integrity_ok`）。生产中执行器 source
  （`rule_candidate_validation._ROOT`）与 `rule_release._ROOT` 同指
  仓库根——执行器指纹与 `current_full_manifest()` 可精确比较。
- **事务位置**：服务开始/结束均为 BEGIN IMMEDIATE 写事务；完整指纹
  计算遍历全仓（秒级耗时）——**不得放入写锁**（会阻塞全部守卫/验
  证路径）。

## 设计（最小可审查）

1. **开始前（写锁外）**：`full_start = current_full_manifest()`——
   计算失败（链接/超限）→ 干净中止，不创建任务（无阻断泄露）；
2. **绑定**：`run_params["full_input_manifest_sha256"] = full_start`
   随任务行 evidence 持久化（开始事务内不变）；
3. **结束前（写锁外）重算**：`full_end = current_full_manifest()`；
   读取失败 → 记为不可核验；
4. **结束事务内纯比较**（不在锁内计算）：全部门槛通过才 completed
   ——`full_end == full_start` 且 `result.input_manifest_sha256 ==
   full_start` 且 `input_integrity_checked/integrity_ok` 为真；
   任一漂移/读取失败/不一致 → **abandon_job 持久废弃**（不得标记成
   功）；进程不确定路径不变（abandoned/running 持续阻断）；
5. **诚实声明**：前后摘要**无法证明中途 ABA**（改后还原不可检）；
   指纹非沙箱、非正式回归凭据；开始指纹是开始事务前的快照（与事务
   间存在窗口）；不接正式发布、不自动解锁。

## 测试计划（更新既有 8+3 用例 + 新增 4）

- 夹具统一补 `current_full_manifest` 常量桩（"f"*64）；桩结果清单
  同步；真实链路夹具把 `rule_release._ROOT` 指向迷你仓（执行器与服
  务同根、同函数 → 指纹真实相等）；
- 新增：开始→执行漂移（执行器清单不一致→abandoned）/结束前重算漂
  移（两次调用值不同→abandoned）/完整性失败→abandoned/结束指纹读
  取失败→abandoned；绑定断言（evidence 含 full manifest）；
- 既有用例（撤权/漂移/崩溃/过期/不确定/非零/启动）在新门槛下语义
  不变。

## 边界（如实）

- ABA 不可证；指纹非沙箱/非正式回归凭据；发布链零触碰；不自动解锁；
- 本会话不运行命令，交 Codex 实测。

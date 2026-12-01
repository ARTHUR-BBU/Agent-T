# 开发前交接：候选全量回归执行器（独立小步，不写库不打开发布）

日期：2026-11-15　基线：`aaf6e64`　执行：Claude Code　测试执行：Codex
（本会话不运行命令）

## 范围（本步做什么/坚决不做什么）

**做**：在 `app/services/rule_candidate_validation.py` 内新增独立执行器
`run_full_regression(candidate, *, timeout_seconds)`——以**真实候选字节**
经临时配置目录注入，在受控子进程里运行固定回归集合，返回如实的结果
dataclass。附针对性测试（合成迷你套件 + 真实子进程）。
**不做（红线）**：不 INSERT `rule_full_regression_results`、不碰
`RuleReleaseService`、不打开发布入口、不改金标 `run_gold_checks` 行为、
不动 schema；长跑中断的持久任务（jobs 表/租约/落闸）、权限、代次、
发布接线**另行设计审核**（探针交接已挂设计）。

## 设计（复用优先，不重复实现）

- **进程控制**：复用 `run_process_tree`（Windows Job Object）与
  `_gold_temporary_directory`（不确定时保留现场）、
  `_read_structured_result`、`process_control_uncertain` fail-closed
  事件——与金标 runner 完全同构；子进程 env 与金标同款
  （PYTHONNOUSERSITE=1 + `site.getusersitepackages()` 拼 PYTHONPATH，
  不依赖 APPDATA；env 白名单无模型密钥）
- **注入**：临时目录复制全部现存 `checklist_*.yaml`，用候选字节覆盖
  本品类文件；子进程先打 `checklist.CONFIG_DIR` 补丁再跑 pytest
  （金标同款）。**注入校验**：子进程计算注入文件 sha256 回传 +
  `load_checklist(category)` 强制走完整校验链；另做基线/候选行为对照
  （探针同款 run_checklist 双跑，differs 只记录不判分）
- **范围（固定选择，如实声明）**：`tests/` 全集减固定排除=
  live/precheck 专项两文件（需真实密钥）+ 本探针文件（非回归物）。
  浏览器 E2E 是否可运行取决于环境（PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
  与 conftest 自带 fixture 的交互未实测）——**结果如实记录收集/跳过/
  失败，不声称未验证范围**。目标路径为模块常量（测试可注入迷你套件）
- **输入指纹**：复用 `rule_release.current_full_manifest()`（发布侧
  用的同一指纹，惰性导入避免循环依赖）运行前/后各算一次，前后不一致
  = 运行期源码/配置变化 → 不通过；临时配置目录指纹同款前后校验
- **通过判据（skip 不拦截）**：exit_code==0 且 collected>0 且
  失败数=0（passed+skipped=collected 口径，34 条基线 skips 如实记录
  不算失败）且两个指纹前后一致且注入校验通过且无超时/清场中断；
  任何不满足 → `not_passed_reasons` 逐条列明
- **结果形态**：新 `FullRegressionResult` dataclass（不动
  `GoldCheckResult`，避免扰动金标 result_json schema）；scope 文案
  如实："不构成发布凭据，不声称完整法律适用性覆盖，不声称所有用例
  对候选敏感"
- **测试**（`tests/test_full_regression_executor.py`，合成迷你套件 +
  真实子进程，秒级）：①正向：注入命中（迷你套件断言
  `load_checklist` 读到探针检查项=候选进入实际被测路径）+skip/收集
  如实记录；②失败记录：候选缺失套件→如实 failed ids+不通过；
  ③指纹变化→不通过；④参数校验；⑤超时→不确定事件置位+如实记录
  （Windows 专用，finally 清理事件）

## 边界（如实）

- 全量真实耗时未实测（timeout 默认 1800s，上限沿用
  `run_process_tree` 的 3600s）；首次真实全量跑由 codex 定参
- 执行器返回值是**本步唯一产物**；「写入结果表+盖章」「发布接线」
  「持久 jobs」均不在本步——结果 dataclass 与发布表 scope 字面
  （`complete_candidate_regression`）的映射属下一步，需 codex 审核
- 全程合成/临时数据；不运行命令、不提交推送部署、不碰真实库密钥

## 修订指引（独立双审后，设计以下列为准，详见开发后交接第二轮修订）

- 测试集不在真实 `_ROOT` 运行：改在 **candidate_workspace 同口径隔离
  副本**内（cwd/sys.path/CONFIG_DIR 指副本，.env 同口径排除）；不
  声称网络/依赖沙箱
- 非 Windows **明确拒绝**（原"subprocess 直跑"分支删除）
- 超时/未知清场**不删除可能仍在使用的副本**（cleanup_safe 保留现场；
  未直接用 prepare_candidate_workspace 上下文管理器——其无法保留
  现场，原语级复用，详见开发后交接）
- skip/xfail/xpass 分立计数；**全跳过/无通过一律不 passed**；任何
  skip 不作为发布通过依据；结果不称完整发布回归
- 输入指纹改为工作区完整性校验（verify_integrity），不再双扫
  current_full_manifest
- 结构化读取走独立映射版 `_read_structured_outcomes`，金标
  `_read_structured_result` 契约不变

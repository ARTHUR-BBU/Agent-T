# 开发前交接：M1 回归范围块——候选敏感性 A/B 负对照实证（四品类金标入口）

日期：2026-11-15　基线：`065311b`　执行：Claude Code
（本会话不运行命令、不提交；仅新增一个测试文件——复用现有金标入口，
不扩张生产发布入口）

## 目标（boss 指令拆解）

补候选敏感性实证、避免无限搭脚手架：在隔离合成测试内，对已有 4 品
类真实引擎及**各自金标入口**（`run_gold_checks`=validate 同款路径）
设计最小 A/B 负对照，实证：①候选字节变化确实影响同一被测路径；②
故意破坏关键规则时相应门禁拒绝。不假设所有候选都影响固定文本。

## 现状核实（只读已读：4 份金标套件 + 金标 runner）

- `run_gold_checks`：临时 CONFIG_DIR 注入候选 → 受控子进程跑该品类
  金标 pytest 套件 → `passed` 严格判定（exit 0+全过+零 skip+前后指
  纹一致）；`candidate_sha256` 绑定注入字节——**跨平台**（非
  Windows 走 legacy_subprocess，`process_control` 字段如实区分）；
  Windows-only 的完整回归执行器不在本块使用 → **无需平台跳过**
  （如实写明）。
- 各品类金标套件的确定性断言项（逐套件读过，作为"关键规则"选取依
  据）：
  - procurement：`payment` ∈ MUST_ATTENTION（必须需关注）；
  - lease：`early_termination` 绑定断言（lease_early_term.txt 必须
    需关注 ≤74；良性合同必须通过）；
  - nda：`confidentiality_scope`（public 模板必须**通过**；且候选
    形态下 ids 前缀断言仍在）；
  - technical_service：`subject`（65 格金标矩阵全行 需关注）。

## 设计（最小 A/B，两腿全走真实金标入口）

每品类一条参数化用例：
- **A 对照**：基线配置（未改）→ `run_gold_checks` → `passed=True`、
  `candidate_sha256==基线`（门禁入口工作正常）；
- **B 负对照**：候选字节 = 基线 yaml **移除该关键检查项**（故意破坏
  关键规则；结构合法可加载，同探针 A 的 yaml 链路）→ 同一入口 →
  **必须拒绝**：`passed=False` + `exit_code≠0` + `candidate_sha256==
  破坏后字节`（同路径字节绑定实证）。
- 不假设所有候选都影响固定文本：B 是**工程化构造**的必敏感候选；其
  他候选的敏感性不做假设。

## 边界（如实）

- 全部合成/仓库内 fixture 与规则配置，不访问真实合同/密钥/网络；不
  生产正式成绩；不接发布；成绩为实验证据；
- 无新脚手架：直接复用 `run_gold_checks`（唯一新文件=本测试）；
- 运行预算：8 次子进程金标运行（4 品类×A/B），timeout 300s/次；
- 本会话不运行命令，交 Codex 真实实跑并独立审核。

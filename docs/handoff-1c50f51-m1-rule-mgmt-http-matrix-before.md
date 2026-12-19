# 开发前交接：M1 规则管理 HTTP 权限与发布边界矩阵

日期：2026-11-17　基线：`1c50f51`　执行：Claude Code

## 任务（boss 指令要点）

读取 M2 矩阵明确未覆盖的规则管理端点与现有测试；完整试验模式/隔离临
时库/有效 CSRF/普通账户与管理员；建立最小有效负向矩阵及本人成功正控
；确认普通账户不能审批/发布/回滚、管理员可审核自己候选（用户已授权
）；在现有未完成正式回归时不能误报发布成功；发现真实权限缺陷先修复
。禁真实合同/模型/外发；不提交推送部署，交 Codex 独立审核。

## 端点权限盘点（routes_local_rule_management.py 全读）

| 端点 | 闸 |
|---|---|
| release-history / publish / rollback | `_release_accounts`：RULE_RELEASE_LOCAL_TRIAL=1 ∧ `owned_review_maintenance.enabled()`（五开关）→ **admin=True**（404/403/401 分层） |
| initialize / initializable-categories | **admin=True** |
| review | 路由仅 CSRF+认证；**服务层 `_session(admin=True)`**（`rule_review_ledger.py:181`）——普通账户 403 |
| validate | 路由 CSRF+认证；提交者与管理员可测（既有测试实证 user validate 200） |
| versions / candidates / candidates{id} | 认证即可读；候选按提交者分域（user 仅本人，admin 全量） |
| submit | 认证即可提交（候选绑定 submitted_by） |

**发布边界（rule_release.py:170-260）**：admin 会话 → validation ready
→ 无回归阻断 → 候选/代次绑定 → 金标证据 → review approve →
**完整回归结果行**（scope=complete_candidate_regression + passed +
full manifest）——**该结果表当前无生产者**（模块 docstring 如实声明：
完整回归生产者未接入，发布对真实完整回归保持事实性关闭）→ 伪造
full_result_id 必 422。

## 既有覆盖盘点（不重复造轮子）

`test_local_rule_management_api.py`：user initialize/review 403、候选
分域/翻页、伪造 submitted_by 422、admin 审核 alice 候选全链路（金标
runner+manifest monkeypatch 离线模式）、发布试验门 404/403。
`test_local_rule_release_api.py`：user publish/rollback/history 403、
trial 关闭 404、缺完整回归 422、合成完整回归行→发布 200+幂等回放、
回滚 200/幂等。

## 确定缺口（本轮矩阵补齐）

1. **撤权/受限会话维度**在 rules 端点零覆盖（M2 矩阵指出的未覆盖维度）；
2. **管理员审核自己候选正控**（用户已授权）无测——现有审核均为
   admin 审核 alice 的候选；
3. **「未完成正式回归不误报发布成功」**的状态不变式未断言（422 之外
   须证：发布事件零写入、active 代次不变）；
4. 普通账户审批/发布/回滚 403 分散在两文件，矩阵面未成文。

## 设计（最小；金标 runner+manifest monkeypatch 离线模式沿既有口径）

新 `tests/test_m1_rule_mgmt_http_matrix.py`：①普通账户管理/发布/回滚
负向（含 trial 关闭 404 与 CSRF 缺失 403）+管理员 release-history 200
正控；②撤权/受限会话×rules 端点矩阵（401/403 分层；第二管理员停用避
开最后管理员保护）；③管理员自审全链路正控（提交→自测→自审→已审核）
+发布伪造 full_result_id 422 + **DB 直查零发布事件/代次不变**；④提交
者本人正控（list/detail/validate）+跨户 403。发现真实权限缺陷则先修
复；预期零改动（闸已齐），如实报告。

## 验证计划

新专项 + 既有规则面专项回归（rule_management_api/rule_release_api）+
ruff/pyright/git diff --check。不提交推送部署。

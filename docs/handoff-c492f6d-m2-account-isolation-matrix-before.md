# 开发前交接：M2 账户与合同隔离——双账户交叉访问/撤权负向矩阵

日期：2026-11-17　基线：`c492f6d`　执行：Claude Code

## 任务（boss 指令要点）

优先收口**真实可用入口**而非仅增加实验脚手架：盘点账户模式注册端点及
实际读写调用；建立双账户交叉访问/撤权负向矩阵；对确定的最小权限缺口
实现修复和有意义的端到端测试。隔离临时库+合成合同；禁真实模型外发/
真实合同/部署推送；若现有端点全覆盖，完成可审阅覆盖矩阵及实跑测试，
**不虚报全面隔离**。

## 端点盘点（账户模式真实 HTTP 面）

| 路由 | 读写 | 归属/权限机制 |
|---|---|---|
| `/local-accounts/*`（login/session/logout/users/active/role/password/reset） | 混合 | `_guard`（开关+回环）+ CSRF + `_session`（active=1/过期/临时密码门禁，`admin=True` 角色位）；改密/重置/撤权/改角色**删目标用户全部会话**（`account_store.py:335,360,392`） |
| `/local-accounts/contracts`（list/detail/export） | 读 | `_open_owned_read`：开关→回环→独立库→`_session`（active/TTL/受限密码拒绝）→CSRF→**`owner_user_id=actor` 强制过滤**（管理员同样仅本人，`routes_local_owned_reviews.py:70,79,169`） |
| `/local-accounts/contracts/upload` | 写 | 环境四开关→`_authenticate`（CSRF+authenticate，**撤权/受限会话在任务创建前拒绝**）→任务绑定 owner+票据 |
| `/local-accounts/rules/*` | 混合 | 初始化/发布/回滚等强制 `admin=True`；候选按提交者/管理员分域 |

## 既有覆盖（实测盘点，不重复造轮子）

撤权：API 级 set_active→会话 401（`test_local_accounts_api.py`）、导出屏障
七态（revoked/logout/改密/过期/删除/变更，`test_local_owned_export.py`）、
E2E 撤权回登录（`test_owned_workspace_e2e.py:638`）、旧 cookie 401。归属：
导出 admin/user 交叉 404、E2E 他人不可见、上传票据跨户 403。临时密码：
store 级生命周期（`test_account_password_lifecycle.py`）。

## 确定缺口（本轮矩阵补齐）

1. **矩阵不成文**：上述覆盖分散在多文件，无可审阅的「端点 × 负向类」
   全景——补 `docs/m2-account-isolation-matrix.md`；
2. **上传入口撤权/受限负向未测**：deactivated/临时密码会话 POST
   upload 应在任务创建前 401/403（上传路由需 `OWNED_LLM_EXECUTION=1`
   进程级环境——沿 `test_owned_upload_integration.py` 子进程模式，
   负向行不创建任务、无模型调用）；
3. **密码重置撤权在合同读路径的 HTTP 负向未测**：admin 重置→旧会话
   401→临时密码登录成功但受限（must_change_password）→ list/detail/
   export 全 403「请先修改临时密码」→ 改密后恢复——store 级有测，
   HTTP 面无；
4. **错误 admin_password 重置不得撤权**（错误凭据重试不应影响目标会话）
   未测。

## 设计（最小修复优先，预计无需改应用代码）

新 `tests/test_m2_account_isolation_matrix.py`（合成隔离库，无真实模型）：
①进程内 TestClient 矩阵（归属/CSRF/撤权/重置/角色五组，含「重激活后旧
cookie 仍 401」「管理员对自己行 200（404 非全局拒绝）」「错误
admin_password 不撤权」）；②子进程上传入口负向（deactivated 401/受限
403/无 CSRF 403，断言零任务产生）。若全部通过=现有端点矩阵全覆盖，
**如实记录**：本矩阵覆盖账户模式已注册端点的负向授权面；「全面隔离」
不声称（共享 API 面旧页、网络层、并发竞态不在本矩阵）。

## 验证计划

新专项 + 既有账户面专项回归（accounts_api/export/owned_reviews_api）+
ruff/pyright/git diff --check。不提交推送部署，交 Codex 安全复核。

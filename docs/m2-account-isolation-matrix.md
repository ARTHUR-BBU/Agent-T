# M2 账户与合同隔离覆盖矩阵（可审阅）

日期：2026-11-17　基线：`c492f6d`　执行：Claude Code（全部实跑）
测试：`tests/test_m2_account_isolation_matrix.py`（首轮 5 passed；修复轮
后实测见文末）

**范围限定（独立审核④收窄，如实）**：本矩阵覆盖**账户与合同已测
REST 端点子集**（accounts 管理 + contracts list/detail/export +
upload 入口闸）——**不是全端点全景**：进程内夹具未启用完整五开关
（`enabled()` 另需 `CONTRACT_ACCOUNT_UPLOAD_TRIAL`/`RULE_EXECUTION_
DB_TRIAL`/store 账户模式；工作台 UI 形态由导航/演示 E2E 覆盖）；
**规则管理 12 端点未逐端点纳入矩阵**（清单见下节）；账户 create/
logout/capability 等由既有专项覆盖、本矩阵未重复。

## 端点盘点（账户模式注册路由；grep 全量核对，无其他合同读入口）

| 文件 | 端点 | 读写 | 本矩阵覆盖 |
|---|---|---|---|
| `routes_local_accounts.py` | capability / login / session / logout / users(GET,POST) / users{id}/active / users{id}/role / password / users{id}/password | 混合 | 部分（见未覆盖清单） |
| `routes_local_owned_reviews.py` | contracts(list) / contracts{id} / contracts{id}/export | 读 | ✓ 全覆盖 |
| `routes_local_owned_upload.py` | contracts/upload | 写 | ✓ 入口闸负向 |
| `routes_local_rule_management.py` | rules 12 端点（见下） | 混合 | ✗ 未纳入 |

## 未覆盖端点清单（独立审核⑤；角色位强制同源 `_session(admin=True)`）

**rules（12，全部未进矩阵）**：GET /release-history；POST
/candidates/{id}/publish；POST /rollback；GET /initializable-categories；
POST /initialize；GET /versions；POST+GET /candidates；GET
/candidates/{id}；POST /candidates/{id}/validate；GET
/candidates/{id}/validations；POST /candidates/{id}/review。
发布/回滚/候选验证另有专项（`test_local_rule_release_api.py` 等），
但撤权/受限会话/双账户交叉维度未逐端点断言。

**accounts（4，由既有专项覆盖、矩阵未重复）**：GET /capability（五开
关工作台形态——导航 E2E 断言字段，负向矩阵未测）；POST /logout（既有
API 专项：撤销+审计）；POST /users 建户（既有 API 专项：CSRF/角色/
重名）；POST /users{id}/role（矩阵仅 user 越权负例；admin 合法改角色
的会话撤销语义 store 级有测、HTTP 面未单独断言）。

## 矩阵（✓=实跑通过；测试行号见测试文件）

| 端点 × 负向类 | 归属（他人行） | 缺/错 CSRF | 撤权（停用） | 受限会话（临时密码） | 角色越权（user→admin 端点） |
|---|---|---|---|---|---|
| contracts list | ✓ 不含他人行（id+文件名双口径） | ✓ 403 | ✓ 401 | ✓ 403 请先修改临时密码 | — |
| contracts{id} detail | ✓ 双向 404（本人 200 正控） | ✓ 403 | ✓ 401 | ✓ 403 | — |
| contracts{id}/export | ✓ **双向** 404（**双向本人 200 正控**——审核③补对称） | ✓ 403 | ✓ 401 | ✓ 403 | — |
| contracts/upload | 任务绑定 owner+票据（既有上传票据跨户 403 覆盖） | ✓ 403 | ✓ 401（子进程） | ✓ 403（子进程） | — |
| users GET（管理员列表） | — | ✓（既有+矩阵） | — | — | ✓ 403 |
| users{id}/active | — | 既有覆盖 | ✓（撤权本体；最后一名管理员 403） | — | ✓ 403 |
| users{id}/password | — | 既有覆盖 | — | — | ✓ 403 |
| session | — | — | ✓ 401 | ✓ 登录成功但受限 | — |
| login | — | — | ✓ 401（停用账户拒登录） | ✓ 200+must_change_password | — |

## 交叉撤权语义（本轮新增断言）

- 停用 → 会话**删除**：重激活后旧 cookie **仍 401**（非状态恢复即用），重登录才恢复；
- 密码重置 → 目标全部会话删除：**错误 admin_password 重置不撤权**（先证后撤）；
- 最后一名管理员不可停用/**降权**（两者均 403——独立复核补本人有效
  CSRF 变普通角色负例；管理员自身会话不受影响、角色仍 admin 正控）；
- 上传入口负向在**任务创建前**拒绝：零孤儿任务、零账本记录（子进程实跑断言）。

## 既有专项引用（不重复造轮子）

- 导出屏障七态（撤权/登出/改密在导出构建中触发→401 等）：
  `test_local_owned_export.py:290-385`；
- 上传票据绑定跨户 403、旧共享 API 面 404：
  `test_owned_upload_integration.py`；
- E2E 撤权回登录、他人不可见（浏览器面）：
  `test_owned_workspace_e2e.py:638,668`；
- 临时密码 store 级生命周期：`test_account_password_lifecycle.py`。

## 边界（如实，不虚报全面隔离）

本矩阵覆盖**账户与合同已测 REST 端点子集的负向授权面**（真实 HTTP 面，
合成隔离库）。**不在本矩阵范围**：规则管理 12 端点与 accounts 4 端点
（清单见上节）；共享 API 面旧页（五开关不全时的行为——导航 E2E 覆
盖）；网络层隔离（回环限定由 `require_loopback` 用例覆盖，非网络隔离
证明）；并发竞态（导出屏障专项部分覆盖）；密码策略强度、暴力破解全谱
（登录限流既有专项）。

## 修复轮（独立审核五项，2026-11-17）

- ①/② 核对最终代码**已满足**（无需改动）：受限行两处（进程内
  `test_password_reset_revocation_matrix.py:234`、子进程脚本）均为**重
  置后临时密码重新 login 取得新 token/CSRF** 再测 403；零任务断言前已
  预建 `OwnedReviewJobs`+`OwnedLLMLedger`（脚本内 jobs/ledger 构造行）；
- ③ **已修复**：导出交叉补**双向**负例（alice→admin 404）与**双向本
  人 200 正控**；
- ④ **已收窄**：范围声明改为「账户与合同已测 REST 端点子集」，删
  「全部注册路由/全景」表述，注明进程内未启用完整五开关；
- ⑤ **已补**：未覆盖端点清单（rules 12 + accounts 4，含各自既有覆盖
  出处）。

## 复核轮二（2026-11-17）

- **最后管理员降权负例**——初审文案误报成立：原仅测**自停用**，未测
  role 变更。已补：最后管理员**本人有效 CSRF** `POST /users/{id}/role
  {"role":"user"}` → 403；正控=会话仍 200 且 `user.role=="admin"`；
- **「无真实外发」收窄**：测试声明改为「**测试路径未触发模型调用**
  （负向行在任务创建前被拒）；**未验证整个进程网络隔离**」。

## 实测回填

修复轮后矩阵专项 **5 passed（29.32s）**；复核轮二后实测见交接回填；
ruff/pyright/git diff --check 全 0。


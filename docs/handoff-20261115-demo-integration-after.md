# 开发后交接：真实浏览器本机演示集成测试

日期：2026-11-15　基线：`8ab4cd9`　执行：Claude Code　测试执行：Codex
（本会话 Bash 禁用，未运行任何命令/测试——以下为代码层描述，未经实跑）
修订：R3 按 codex 首跑失败（1 failed / strict mode）与独立审核六点修正；
R4 按 codex 真实浏览器复测发现的**产品缺陷**（初始化品类死锁）做最小
产品修复；R5 按 codex 复测通过（1 passed / 34.51s）后的独立审核加固
（前端旧状态防护 + 真实试验模式 API 负向）；R6 按 codex 实跑发现的
测试语法错误与独立审核两点前端竞态修正。

## R6 修正（codex 实跑 + 独立审核）

1. **测试语法错误**：`test_local_rule_management_api.py:171` 的
   `assert categories2 := ...` 为非法语法（pytest 无法收集、ruff 失败）
   → 拆成赋值 + 断言。
2. **失败与空清单区分**（`rules_review.js`）：原实现清单请求失败进 catch
   提示「加载失败」后，又因 categories 为空落入 else 被覆盖成「清单为空」
   ——已加 `loadFailed` 标志：失败保持禁用并报「加载失败」；**合法空清单**
   才报「清单为空」；两者不得互相覆盖。
3. **重开竞态**（`rules_review.js`）：同一管理员关闭后立即重开对话框时，
   旧清单请求晚到仅查用户和 open 会污染新一轮并提前启用——已加**每次打开
   独立序号 `catalogSeq`**：`openRules` 取号、响应校验序号；**关闭对话框、
   重开、切换账号**均使序号失效（close 事件与 syncAccount 各自递增）。
   与既有 detailSeq/listSeq 同一模式。
4. **测试**：新增
   `test_late_stale_catalog_response_does_not_pollute_new_round`——明确构造
   「旧响应**晚于**新请求到达」：第一轮挂起 → 关闭重开（新一轮挂起）→
   先答复旧请求（迟到）→ 断言新一轮无旧选项、保持禁用、按钮禁用 →
   再答复新请求 → 正常启用显示新一轮清单。

## R6 复测修正（codex 实跑 4 failed / 2 passed / 1 teardown error 后）

1. **API 试验模式测试 503**：全新裸库缺 `rule_active_versions` 表时
   `/api/categories` 原样 503（`no such table`）——**生产门禁不放松**，按
   codex 处方改为测试前置**仅建立 `RuleVersionStore` 空表结构、不初始化
   任何基线**，得「空试验版本」语义（200+空列表）后照旧断言全链门禁。
2. **option 等待**：`option` 元素不可见，`locator.wait_for` 默认 `visible`
   必超时——全部改为 `wait_for(state="attached")` 或 DOM count 断言。
3. **失败用例 console 错误**：500 响应会在浏览器 console 产生预期内的资源
   加载错误，`desktop_page` 夹具 teardown「全部 console error 为空」断言
   误报（即 1 teardown error）——该用例改用**自有 page + 自行收集**：
   只过滤含 `initializable-categories` 的预期资源错误，其余任何错误
   （真实 JS 错误、其他资源错误）仍一律断言失败——不掩盖真实问题。
4. **晚到响应测试重写**：原回调对第二轮自动 fulfill 又手动 fulfill（打架）
   ——改为**两轮都挂起、测试按序手动放行**（先重开确立顺序 → 旧答复 →
   断言不污染 → 新答复 → 断言启用）；并复核全部新用例的页面语义。

## R6 二轮复测修正（codex 实跑 2 failed / 4 passed 后）

1. **试验模式 503 语义按实断言**：`read_trial_versions` 对**零基线**空表
   抛 ValueError → `/api/categories` 原样 **503**「请先初始化试验规则
   基线」——测试改为断言真实门禁次序：未初始化时管理员与普通账户均 503
   （=拒绝审查，门禁不放松、不伪造空列表）；普通账户尝试清单/初始化被拒
   后仍 503；管理员经可信清单端点初始化后才 200 并出现 procurement。
2. **console 过滤精确化**：500 资源错误的 console 文本是通用句「Failed to
   load resource: the server responded with a status of 500 (Internal
   Server Error)」（不含 URL），按 `initializable-categories` 过滤匹配不到
   ——改为按该**预期固定错误文本**过滤：其余任何 JS/资源错误仍一律断言
   失败，并断言预期错误确实出现过。

## R5 修复与测试（codex 复测通过后的独立审核）

**前端旧状态防护**（`app/static/rules_review.js`）：
- `openRules()` 管理员打开时**立即清空并禁用**初始化下拉与提交按钮——
  新请求结束前旧选项/旧按钮不可操作
- 成功：当前账户与对话框仍匹配且有有效品类才启用；空清单 → 提示
  「暂无可初始化的合同类型…」；失败 → 提示「初始化品类清单加载失败，
  请重新打开规则管理重试。」且保持禁用
- 账号/对话切换：既有 user/dialog 守卫 + syncAccount 关对话框，迟到的
  旧答复不恢复状态（新增测试断言）
- 初始化提交：空值（清单未加载完成）不发起请求

**真实试验模式 API 负向**（`test_local_rule_management_api.py` 新增
`test_real_trial_mode_gate_before_and_after_initialize`）：RULE_EXECUTION_DB_TRIAL=1
+ 空库 → 初始化前 `/api/categories` 无该品类（`rule_source=database_test`
且空）→ 普通账户不能调管理员清单端点、不能初始化 → 管理员经可信清单
端点初始化 → **该品类此后才出现**（门禁次序正确，不放松任何门槛）。

**前端新测试**（`test_rule_review_frontend.py`）：
- `test_init_categories_delayed_failure_and_recovery`：加载期间下拉清空+
  禁用、按钮禁用；失败给可理解提示并保持禁用；重开恢复启用
- `test_account_switch_closes_dialog_without_stale_init_state`：请求挂起时
  切换账号 → 对话框关闭；迟到的旧答复不恢复旧状态；新用户重开初始化
  表单隐藏

## ✅ codex 最终测试结果（R4+R5+R6 全部修复后）

初始化清单 **2 项 API**、页面状态+竞态 **4 项**、真实账户模式浏览器演示
**1 项**，共 **7 passed in 47.29s**；Ruff 通过，`node --check` 通过；
独立审核**未发现正常演示阻断或权限绕过**。

### 纠正过程（如实记录）

| 轮次 | 结果 | 定位的问题与修复 |
|---|---|---|
| 首跑 | 1 failed | 建户断言裸 `get_by_text` 同时匹配 strong/option（strict mode）→ 容器限定 |
| R4 前复测 | 初始化下拉 30 秒超时 | **产品缺陷**：试验模式新库 `/api/categories` 为空，初始化下拉死锁 → 新增可信清单端点（R4） |
| R5 后一轮 | 4 failed + 1 teardown error | API 试验模式空表 503 语义按实断言（裸库缺表=503 拒绝，生产门禁不放松）；option 等待改 `attached`；500 响应 console 错误改自有页面+过滤；晚到响应测试改双挂起按序放行 |
| R6 一轮复测 | 2 failed | 503 语义仍错（零基线=503 拒绝审查，不是 200 空列表）→ 按实断言门禁次序；console 过滤文本按实测通用句精确匹配 |
| **最终** | **7 passed** | Ruff/node --check 通过；无演示阻断、无权限绕过 |

### 测试范围与不证明事项（如实声明）

- 完整浏览器测试从 **`/account-management` 直接进入**——**不证明** owned
  工作区首页导航路径（首页登录另有既有用例）
- **不证明全面账户隔离**：capability `protects_contracts=false`（合同接口
  尚未按账户隔离，页面自带警示）
- **不证明真实网络无外发**：服务环境为白名单无密钥，但"无真实外发"需
  网络观测实证，尚未执行
- **不证明正式发布可用**：完整候选回归**无真实生产者**，发布事实性关闭
  （测试断言的是"发布被拒"，不是"发布可用"）
- 真实金标耗时未单独标定（120s 超时上限内通过）；Linux/部署未验证

## R4 产品修复（初始化品类死锁）与测试

**根因**：试验模式下 `/api/categories` 按数据库试验版本过滤，新库为空；
`rules_review.js openRules()` 却用它填管理员初始化下拉 → 死锁。

**修复**（涉及 2 个生产文件）：
1. `app/api/routes_local_rule_management.py` 新增
   `GET /local-accounts/rules/initializable-categories`：仅管理员会话
   （`authenticate(admin=True)`）；返回可信文件清单 `list_categories()` 的
   `{id,label}`；与 `/initialize` 同源校验，只含公开品类信息，无敏感外发；
   **不改变合同实际审查可用类别的试验版本门禁**（`/api/categories` 行为
   原样）
2. `app/static/rules_review.js openRules()`：管理员初始化下拉改用新端点；
   非管理员跳过该请求；其余（versions/candidates/release）不变

**测试改动（3 个文件）**：
- `tests/test_local_rule_management_api.py` 新增
  `test_initializable_categories_empty_db_permissions_invalid_type_and_refresh`：
  空库有值（== 文件清单）／未登录+普通用户无权限／非法类型 422／初始化后
  versions 刷新且清单不变
- `tests/test_rule_review_frontend.py` 新增两则：管理员初始化下拉来自
  可信清单端点（/api/categories 返回空仍出现 lease 选项）；普通用户初始化
  表单隐藏且不请求清单端点
- `tests/test_local_demo_integration.py`：初始化前等待下拉就绪并显式断言
  非空（真实服务+真实端点，空库→有值的完整闭环）

## R3 修正明细（codex 首跑 + 独立审核六点，维持）

## R3 修正明细（codex 首跑 + 独立审核）

1. **strict mode 修复**：建户断言改为容器限定
   `#account-users` 内 `get_by_text("演示用户")`（裸 get_by_text 同时匹配
   列表 strong 与重置下拉 option）
2. **改密流程**：codex 实测确认 accounts.js 改密成功后**自动清除会话、
   退出按钮隐藏**——改为等待 `#account-login-form` 回来后**直接重登**，
   不点击已隐藏的退出按钮；改密成功以 `/password` 接口响应为准（不依赖
   前端文案），生效由新密码重登验证
3. **urllib 加 Origin**：POST 登录与发布必须带 `Origin: <base_url>` 才过
   local_access 回环校验（codex 实测）；cookie + CSRF 全程保留；发布拒绝
   断言收紧为**具体的完整回归缺失**：`422` + 报文含「完整回归」，而非泛 403
4. **PYTHONPATH 说明**：白名单刻意不含 PYTHONPATH（避免透传）。服务依赖
   须装在 sys.executable 的 site-packages；app 包经工作目录（仓库根）导入——
   与既有 `test_real_browser_uses_database_rule_snapshot` 同款白名单且该用例
   已验证可行。若某机器依赖依赖 PYTHONPATH 才可见，需显式把它加进
   `_SERVER_ENV_ALLOWLIST`（已写入模块说明）
5. **测试进程环境限定**：pytest 进程**不得预设**
   `OWNED_LLM_EXECUTION`/`ACCOUNT_DB_PATH`——离线引导在本进程执行，模块级
   常量导入时读取，预设会触发路径一致性校验失败；服务子进程环境由白名单
   独立构造，不受测试进程影响（已写入模块说明）
6. **声明边界收紧**：本测试从 `/account-management` 直接进入，**不声称
   已验证 owned 首页导航与跨用户可见性**（首页登录由既有
   owned_workspace_frontend 用例覆盖；跨用户可见性未在本测试范围）

## 覆盖的演示链路（维持）

账户模式五开关全开 + 独立临时双库 → 离线引导管理员 → 管理员建普通用户
（临时密码）→ 初始化试用基线 → 普通用户首登改密（接口断言）→ 重登 →
提交候选（虚构正反例+确认勾选）→ 管理员队列恰好 1 行（等待避免竞态）→
详情含提交人展示名 → **真实品类金标**（120s 超时上限，等待 180s）→
具名审核通过 → 「人工审核已记录，尚未发布」→ 发布不可用双重断言
（UI 无发布按钮 + 明示文案；API 422 具体缺失）→ capability
`protects_contracts: false`。

## 安全边界（维持）

服务子进程环境白名单构造 + `API_KEY`/`BASIC_AUTH` 字样断言；finally 嵌套
清理（浏览器上下文 → terminate → wait → kill）；全程合成数据；不伪造
完整回归；"无真实外发"结论仍需网络观测验证。

## 待 codex 复跑

`python -X utf8 -m pytest -q tests/test_local_demo_integration.py`
（playwright+chromium；串行）。重点复核：①建户断言不再 strict mode 冲突；
②改密自动清会话后直接重登走通；③urllib 带 Origin 后登录/发布链路通过；
④发布 422 具体报文；⑤白名单环境服务正常启动（依赖可见性按第 4 条说明）。

## 边界（如实）

本会话无法运行任何测试；金标真实耗时未验证；首页导航/跨用户可见性不在
本测试声称范围；"无外发"未证实；未提交未推送。

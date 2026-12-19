# 开发前交接：真实浏览器本机演示集成测试（账户模式全开）

日期：2026-11-15　基线：`8ab4cd9`　执行：Claude Code　测试执行：Codex（本会话
无法运行命令）

## R4 追加（codex 真实浏览器复测发现的产品缺陷：初始化品类死锁）

**根因（已按代码核实）**：试验模式（`RULE_EXECUTION_DB_TRIAL=1`）下
`/api/categories` 经 `_trial_categories(versions)` 按**数据库试验版本**过滤——
全新库尚无版本时为空；而 `rules_review.js openRules()` 用它填管理员
「初始化基线」下拉 → 构成「先有基线才能初始化基线」死锁（复测在
`#rule-review-init-category` 30 秒超时）。

**最小产品修复**（不绕过试验版本门禁）：
- 服务端新增受限端点 `GET /api/local-accounts/rules/initializable-categories`：
  仅管理员会话；返回**可信本机规则文件清单**（`list_categories()`，与
  `/initialize` 同源校验）；只含公开品类 id/label，无敏感数据
- 前端 `openRules()`：管理员改用该端点填初始化下拉；**非管理员不再请求**
  （原先对所有角色都拉 /api/categories）；合同实际审查的可用品类仍走
  `/api/categories` 试验门禁，不变
- `/initialize` 服务端校验不变（不在文件清单的品类一律拒绝）——前端来源
  修复不构成绕过

**测试**：API 新增空库有值/无权限（未登录+普通用户）/非法类型/初始化后
刷新四断言；前端新增两则（清单来源切换+普通用户不请求）；集成测试加
下拉就绪等待与显式非空断言。

## 现状核查（已读实现）

- 现有 `tests/test_rule_review_frontend.py::test_real_local_candidate_gold_and_named_self_review`
  是真实服务子进程 + 真实浏览器 + **真实金标**（180s 等待）的最佳范式，但：
  ①只传了 `ACCOUNT_LOCAL_ENABLED/ACCOUNT_DB_PATH/STORE_DB_PATH`，未开
  `OWNED_LLM_EXECUTION` 与四 TRIAL（即 codex 冒烟指出的"未开启账户模式"）；
  ②只有管理员自审（`管理员自审`），无普通用户提候选→管理员审的链路；
  ③env 用 `os.environ` 黑名单剔除 5 个 Key——不够严。
- 真实服务+浏览器范式可复用：`tests/test_frontend_e2e` 的 `pw_browser`/
  `_free_port`、uvicorn 子进程 + `/health` 轮询、finally terminate/kill。
- 页面链路（已读 index.html / owned_workspace.html / accounts.js）：
  `/`（owned 登录）→ 头部「账户与规则管理」→ `/account-management`
  （index.html：账户与规则审核对话框都在此页；规则入口只在管理页）。

## 新测试设计（新文件 tests/test_local_demo_integration.py，一项大集成）

环境（服务子进程，**白名单构造**而非黑名单）：
- 仅传 PATH/SYSTEMROOT/WINDIR/COMSPEC/PATHEXT/TEMP/TMP/APPDATA/
  LOCALAPPDATA/USERPROFILE + PYTHONIOENCODING——模型密钥与 BASIC_AUTH 等
  天然不在；另加断言 env 中无 `API_KEY`/`BASIC_AUTH` 字样
- 开：ACCOUNT_LOCAL_ENABLED、OWNED_LLM_EXECUTION=1、四 TRIAL、
  RULE_RELEASE_LOCAL_TRIAL=1、ACCOUNT_DB_PATH/STORE_DB_PATH（临时独立库）、
  PRECHECK_ENABLED/CATEGORY_SUGGEST_ENABLED=false（无密钥无外发路径）

流程（真实浏览器）：
1. 测试进程离线引导管理员（AccountStore.bootstrap_admin，库先于服务存在）
2. `/` owned 登录页管理员登录 → 「账户与规则管理」→ 管理页
3. 账户管理试用 → 创建普通用户（临时密码）
4. 规则审核试用 → 初始化试用基线（采购）→ 管理员退出
5. 普通用户登录（临时密码）→ 强制改密 → 退出重登（新密码）
6. 规则审核试用 → 提交候选（虚构正反例 + 示例确认勾选）
7. 退出 → 管理员登录 → 队列看到普通用户候选 → 详情 → **运行真实金标**
   （等待上限 180s，沿用现有范式）→ 具名审核通过 → 状态「已审核」
8. 发布不可用断言：UI 回滚区明示"完整候选回归尚未接通，不能在此发布新
  规则"且无发布按钮；API 层以真实 candidate/validation/review id + 伪造
  full_result_id POST publish → 拒绝（不伪造完整回归）
9. capability 断言 `protects_contracts=false`（不误称全面隔离）

清理：finally 关浏览器上下文 → terminate → wait → kill（嵌套 try/finally，
沿用现有范式）。

## 边界（如实）

真实金标产生真实子进程（默认 120s 超时上限）；"无真实外发"仍需 codex
网络观测验证，本测试只保证服务环境白名单无密钥；本会话无法运行任何
命令，测试未经实跑；不改生产代码与安全边界。

# 开发前交接：M0 本机演示主线——首页→账户工作台入口与导航（施工卡）

日期：2026-11-16　基线：`87e4573`　执行：Claude Code
（本会话不运行命令、不部署；合成材料）

## 只读判定（实现依据，file:line 见对话记录）

1. **首页入口已真实具备**：`app/main.py:244-249`——在演示全环境
   （``owned_review_maintenance.enabled()``＝ACCOUNT_MODE/LOCAL_ENABLED/
   UPLOAD/READ/RULE 五开关全 1，owned_review_maintenance.py:22-26）下
   ``GET /`` 直接服务 ``owned_workspace.html``（工作台本体，含登录
   表单）；**不做导航代码臆造改动**（boss 条件分支）。
2. **完整导航链路存在但从未被测试证明**（交付计划风险 2）：
   工作台头部「账户与规则管理」（owned_workspace.html:9）→
   ``/account-management``（index.html）→ 抽屉「账户管理试用」
   （accounts.js:144，/capability available 时显示）→ 登录恢复会话后
   「规则审核试用」显示（rules_review.js:32-35）。
3. **M0 清单②的字面缺口**：工作台提示句（owned_workspace.html:13）
   未含「正式发布尚不可用 / 合同账户隔离与真实网络外发尚未完整验证」
   的完整清晰提示（发布提示只在规则审核对话框内）——补一句文案（零
   逻辑改动）。

## 交付物（计划）

1. ``owned_workspace.html`` 提示句补清晰提示（一行文案，无逻辑）；
2. ``docs/local-demo-script-20261116.md``：演示操作说明（启动环境/
   五开关/账号步骤/导航路径/回退操作/三处清晰提示位置/已知边界）；
3. ``tests/test_local_demo_navigation_e2e.py``：可重复浏览器导航测试
   （复用 owned_workspace_e2e 的种子+uvicorn+Playwright 骨架，纯导航
   无业务流；结构化诊断先行，失败输出 console/响应/日志）；
4. 本文件 + 开发后交接；交付计划 M0 条目状态由用户验收后更新。

## 边界（如实）

不运行命令（Codex 实跑）；不接真实模型/网络外发；不部署；不改规则
发布门禁；合成材料；Playwright/Chromium 未安装则整文件 skip（沿既有
E2E 先例）。

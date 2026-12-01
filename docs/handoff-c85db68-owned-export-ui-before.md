# 开发前交接：M2 续块——owned 工作台接入本人报告 DOCX 下载

日期：2026-11-16　基线：`c85db68`　执行：Claude Code
（本会话不运行命令；先只读核查，后最小改动接入；服务端安全边界零改动）

## 现状核实（只读已读：工作台/导出 API/相邻测试）

1. **工作台**（`app/static/owned_workspace.html` + `owned_workspace.js`）：
   - 结构：登录表单 → 工作区（上传表单 + 详情区 `#detail`）+ 左栏历史
     `#history`（`.owned-history-item` 按钮流）；消息单通道
     `#message`（role=status）；会话广播 `BroadcastChannel`；
   - `request()` 帮助函数已实现会话纪律：快照+epoch 双守卫（会话切换
     即 stale 丢弃）、CSRF 头、401/403「请求验证失败」→ 登出提示；
     **但它只解析 JSON**——导出是二进制响应，必须专用路径；
   - `clearPrivate()` 是登出/换会话统一清场点（generation++ 等）——
     导出的 Blob URL/在途状态必须挂进同一清场；
   - 第 13 行公告明确写着「导出、问答和修改建议尚未接入账户模式」
     ——接入后须把「导出」从该清单移除（其余保持，不超前宣称）；
2. **导出 API**（前块已交付并实测）：`GET /api/local-accounts/contracts/
   {id}/export`——仅 owner+TTL、三阶段、阶段 C 快照重验；成功=200
   docx（PK 容器、`Content-Type: application/vnd.openxmlformats-
   officedocument.wordprocessingml.document`、Content-Disposition
   ASCII 兜底 `report.docx` + RFC5987 中文名）；401/403/404/409/503
   detail 为中文短句；错误响应零合同数据；
3. **相邻测试**：`test_local_owned_export.py`（API 全矩阵 33 例）+
   `test_local_owned_reviews_api.py`（TestClient `client=` loopback 口径）
   + `test_frontend_e2e.py`（Playwright 基建可复用：uvicorn 子进程 +
   端口重试、`_new_page` 的 pageerror/console-error teardown 守卫、
   `expect_download` + save_as + PK 魔数断言、**故意打失败响应用例须用
   裸 page**（404/401 的 console error 会误触 js_errors 门禁））。

## 设计（最小改动：HTML +1 按钮、JS +1 专用函数、CSS 零改动）

- **入口**：详情区 `#detail-precheck` 之下加 `#export-report` 按钮
  （`owned-actions` 容器复用既有 class）——**仅 `status==="done"` 展示
  且可用**；processing/error 行不渲染按钮（未完成不可用即不可点）；
- **专用 `exportReport()`**（复用 `request()` 的纪律但不走它的 JSON
  解析）：
  - 会话快照+epoch 守卫同源；await 后先判 stale 再判状态码；
  - 401 / 403「请求验证失败」→ 与 `request()` 同口径登出+提示；
  - 404 → 「该审查记录不存在或已过期」；409/503/500 → 透传 detail；
  - **杜绝 HTML/JSON 误存为 DOCX**：`Content-Type` 精确等于 docx 媒体
    类型 **且** 前 2 字节为 `PK` 魔数，任一不符 → 放弃保存并明确提示；
  - Blob URL 及时释放：新导出开始、`clearPrivate()`、下载触发后短延时
    三处收口；
  - **禁重复请求**：在途标记 + 按钮 disabled 双守卫（同步双击只发一次）；
  - 文件名取 RFC5987 `filename*=UTF-8''` 解码，失败兜底「审查报告.docx」；
- **不开放旧共享路由**：仅调用 owned 导出端点；服务端零改动；
- **不伪称其他功能**：公告仅把「导出」移出未接入清单，问答/修改建议
  维持原文。

## E2E（真实浏览器，Playwright + Chromium，全程合成数据）

新文件 `tests/test_owned_workspace_e2e.py`：真实账户模式 uvicorn 子进程
（OWNED_LLM_EXECUTION=1 + 四试验开关 + 独立临时库，**启动前**种子进程
建库：bootstrap 管理员 + alice/bob 两账户 + alice 的 done/processing 行
+ bob 的 done 行）：
1. 本人导出成功：alice 登录 → 历史只见自己两行 → 打开 done 行 → 按钮可用
   → 点击 → 下载文件名 `.docx`、PK 魔数、内容非空；revokeObjectURL 间谍
   断言释放；请求计数=1；
2. 未完成不可用：打开 processing 行 → 按钮不可见；
3. 在途禁重复：路由桩延迟+计数，同步双击只发一次；
4. 撤权反馈：管理员停用 alice → 点击导出 → 「会话已失效」提示 + 回登录
   表单（裸 page，401 console error 不误触门禁）；
5. 他人数据不可见：bob 登录 → 历史无 alice 文件名/行 id。

## 边界（如实）

- 本会话不运行命令——E2E 未经实跑，交 Codex 执行；临时数据全合成，
  不调用真实模型/网络；不改进度表；不提交不部署。

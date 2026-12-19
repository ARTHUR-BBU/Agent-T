# 开发前交接：M2 账户模式本人报告导出（仅本人，管理员不得越权）

日期：2026-11-16　基线：`5bcd31e`　执行：Claude Code
（本会话不运行命令、不提交；只读核查已完成，改动 = 1 个既有路由文件扩展
+ 1 个新测试文件——不打开旧共享路由，不改弱任何既有保护）

## 只读核查结论（本轮已读代码，全部为事实）

1. **owned 读防护链完整且可复用**（`app/api/routes_local_owned_reviews.py`
   `_read`）：`CONTRACT_ACCOUNT_READ_TRIAL=1` 门控 → `_guard`
   （`ACCOUNT_LOCAL_ENABLED=1` + require_loopback + 账户库独立于审查/草稿
   库）→ cookie 会话（`AccountStore._session`：TTL 8h/active/受限密码）→
   CSRF hmac 比对 → 只读事务（mode=ro/query_only/trusted_schema=OFF/
   BEGIN）→ 查询强制 `owner_user_id=actor` + TTL cutoff 过滤。
2. **报告流水线可安全复用**：
   - `derive_claims_view(row)`（evidence.py）是**纯行内派生**（normalize →
     annotate → decision consistency），对缺失容器全部 `.get() or []`
     防御，不依赖共享库；
   - `report.build_report_docx(view, warnings)` 纯格式化，无 LLM 无库依赖；
   - 唯一共享依赖 = 共享报告端点的
     `impact_service.revision_report_section(store, review_id)`——账户模式
     store 为 forbidden stub（访问即 RuntimeError），**必须省略**。
3. **owned 行数据形态**：`OwnedReviewJobs`/`OwnedReviewWorker` 提交的
   done 行携带 `_RESULT_KEYS` 全集（items/scorecard/text/quality/
   objections/verify/facts/completion/text_preview/rule_pack/…），与共享
   pipeline 同构；owned 模式**不产生**修订/追问/补写数据。
4. **旧共享 API 封闭已存在**：`AccountModeBoundaryMiddleware`
   （OWNED_LLM_EXECUTION=1 时旧 /api 合同路由 404，仅留 local-accounts 与
   三个 public 端点）；`OwnedReviewNoStoreMiddleware` 对
   `/api/local-accounts/contracts/*` 强制 `Cache-Control: no-store`。
5. **挂载点**：`routes.py` 末尾 `router.include_router(_local_owned_reviews_router)`
   （1463 行），总前缀 `/api` → 导出 URL =
   `GET /api/local-accounts/contracts/{review_id}/export`。

## 设计（最小改动）

- **复用** `_read` 的防护口径，提取 `_open_owned_read(request)` 帮助函数
  （逐字同口径，返回只读连接+actor+TTL cutoff）；
- **新端点** `GET /{review_id}/export`：
  - 事务内 `owner_user_id=? AND created_at>=cutoff` 双重过滤 → 管理员
    越权与不存在一律 404（不泄露存在性）；**管理员只能导出自己的审查**；
  - `derive_claims_view` + ai_finding_records/opinions +
    remediation_records/ask_thread_section（行内有才渲染，同共享流程注入
    语义）→ `build_report_docx` → docx；
  - **修订章节如实缺省**：依赖共享修订库（账户模式 fail-closed 禁用），
    owned 行不带修订数据——整节不渲染，不伪造空节；`export_scope_note`
    明示「账户模式试验暂不含修订历史章节」；
  - 输出 `Cache-Control: no-store`（端点自设 + NoStore 中间件兜底双层）；
  - Content-Disposition：ASCII 兜底 `report.docx` + RFC5987 中文文件名；
  - 异常口径：会话/授权 → 401/403；库/数据错误 → 503；未完成/失败行
    → 409；python-docx 缺失 → 503；其余异常 500 + 服务端日志（细节不回传）；
- **完整性行为**：报告基于该行**全部字段**构建，非摘要裁剪视图；不以
  简化内容伪称完整报告。

## 边界（如实）

- 本会话不运行命令；代码与测试**未经实跑**，真实执行与独立审核交 Codex；
- 合成临时 SQLite 账户库 + 仓库内字符串，不访问真实合同文本/密钥；
- 沙箱口径收窄：环境白名单/loopback 守卫**不是**网络或文件系统沙箱，
  不声称「绝无网络/密钥访问」；
- 测试采用 httpx ASGITransport 以 loopback 对端直连 ASGI app，与生产走
  同一条防护链（loopback → cookie → CSRF → owner+TTL）；
- 账户模式部署态（OWNED_LLM_EXECUTION=1）整体仍属试验门控，不在本块
  扩大开放。

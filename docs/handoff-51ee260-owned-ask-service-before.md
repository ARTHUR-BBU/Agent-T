# 开发前交接：M2 账户模式问答——存储/授权服务（阶段 0：无路由、无外发）

日期：2026-11-16　基线：`51ee260`　执行：Claude Code
（本会话不运行命令；上一轮只读调查结论见对话记录，本文件为实施依据）

## 范围裁定（boss 指令拆解）

- **做**：独立账户模式问答的**存储/授权服务**——同库事务内的
  session/owner/TTL 校验、item 资格与审查状态门、request_id 幂等/冲突/
  并发、对话上限与隔离、撤权/到期/崩溃未完成状态的如实追踪、读写
  线性化设计；测试注入**合成 responder**（明确标注合成，不做真实模型
  观感）；合成双用户/管理员越权/失效会话/并发/失败/重启测试。
- **不做**：无路由入口（CSRF 归未来 HTTP 层）；无真实外发（不触
  llm_ask 的模型路径、不写调用账本、不建 owned 任务行）；不打开旧共享
  `/ask`；不改安全策略；不改 UI。
- **外发边界（明示）**：真实模型外发属**需用户明确授权**的部分——本块
  只交付 responder 注入点，生产路由未来注入真实 responder 前必须另开
  块过审（含密钥口径/预算/开关设计）。

## 只读调查结论（实现依据）

1. 旧 `/ask` 在账户模式被 AccountModeBoundary 404 封闭；共享 store 为
   forbidden stub 二重 fail-closed——**不复用、不打开**；
2. `llm_client.chat_completion` 已有 owned 分支（需 job 上下文）、
   `OwnedLLMLedger._NODES` 已含 `"ask"`、`NODE_MAX_OUTPUT_TOKENS["ask"]=
   8000` 已登记——**外发骨架已预埋但缺授权形态**（done 审查无法复用
   owned_review_jobs 的 authorize_outbound：要求 status=running+lease+
   review data.status=="processing"），留待授权块设计；
3. turn 存储平移共享语义：**行内 `ask_thread.turns`**（owned 行 data 内，
   复用 `OwnedReviewStore.mutate` 的 BEGIN IMMEDIATE + session + owner +
   TTL 纪律）——**零新 schema**，无迁移/旧库问题；行数据损坏由
   json.loads 异常 fail-closed（映射 unavailable）。

## 设计（读写线性化）

- **T1 预留事务**（`owned.mutate`）：状态门（done）+ item 在场重验 +
  失效清扫（processing 且不在在途注册表 → 如实置 failed「上次追问未
  完成，请重试」）+ 幂等（同 request_id：异问/异条目 → conflict；
  processing → dedupe；success → 存档重放；failed → 复活重试）+ 50 轮
  上限 + 追加 processing turn。**线性化点 = T1 提交**；
- **responder 在事务外**执行（不持锁），入参为 T1 后最新提交快照的
  只读上下文（question/item/contract_text/policies/clause_context/
  category/stance/history≤10）；服务自身零网络；
- **T2 写回事务**（`owned.mutate`）：会话/owner/TTL 重验 + turn 归属
  （request_id）+ 在途注册表校验（不在 → 不覆盖）+ 状态必须仍
  processing；**线性化点 = T2 提交**。撤权/会话失效 → T2 拒绝 → turn
  留 processing → 下次读/重启由清扫如实置 failed（不伪造完成）；
- **崩溃/重启**：在途注册表为进程内存——重启即空，孤儿 processing
  turn 由首次读/下次 begin 的清扫如实置 failed；单进程假设如实声明；
- **并发**：同 request_id 第二次 begin 命中注册表+processing → dedupe
  不再调 responder；responder 结果经 `_normalize_result` 严格类型收窄
  （ok/answer dict/raw_text≤8000/error/quote_verified，多余键丢弃，
  异常 → 通用失败文案不泄漏内部细节）；
- **隔离**：turn 只存在于 owner 行内；bob（管理员）对 alice 行 begin/
  读 → owner 过滤 → not_found（不泄露存在性）；无主内容跨账户零暴露。

## 交付物（计划）

1. `app/services/owned_ask_service.py`：`OwnedAskService`（begin_ask /
   get_conversation / invalidate 语义）+ `OwnedAskError`（code:
   invalid/not_found/conflict/cap/unauthorized/unavailable）+
   `AskRequestContext`（responder 注入点）；
2. `tests/test_owned_ask_service.py`：合成 responder + 双用户/管理员
   越权/失效会话/并发（阻塞 responder + 线程）/失败/崩溃重启/TTL/上限/
   资格门/隔离全套；
3. 本文件 + 开发后交接。

## 边界（如实）

不运行命令（Codex 实跑）；不访问真实合同/密钥；不调模型/网络；
不提交推送部署；未改进度表。

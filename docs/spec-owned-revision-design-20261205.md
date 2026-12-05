# 设计稿：账户工作台修改建议（revision）账户化

> 状态：**D1–D4 已裁决（codex 2026-12-05），按裁决口径修订后可开工**
> 依据：《Agent-T-账户工作台完整功能补救任务书-20261204.md》§「对话追问与修改建议」；复核轮 9 边界（原子预算 / 过期回看 404 / 超时 unknown 如实未确认）+ codex 追加两约束（事务边界 / 双版别绑定）

## 1. 目标与范围

账户用户在工作台内对「需关注」且有原文引句的检查项：生成三版改写（保守/平衡/进取）、回看历史草稿、选定一版、查看连带影响分析、导出 Word 含修订快照。全程账户隔离边界内，不触旧共享库。

不做：审查主路径自动生成（沿用共享版「用户逐项点按触发」）；跨合同草稿复用。

## 2. 现状盘点（为什么不能直接复用）

| 现有件 | 位置 | 连接目标 | 账户化判断 |
|---|---|---|---|
| `revision.generate_revision` | app/services/revision.py | `_db_path()` → STORE_DB_PATH 旧共享库 | 生成逻辑/提示词/解析可复用，**存储连接不可**（红线） |
| `revision_budget` 表 | revision.py | 同上 | 账户库同 schema 复刻 |
| `revision_drafts` 表 | revision.py | 同上 | 账户库同 schema 复刻 |
| `impact_reports` + `selected_drafts` | impact.py | 同上 | 账户库同 schema 复刻；**需加 owner/document_version 列** |
| `owned_review_store._RELATED_TABLES` | owned_review_store.py | — | 四张表已登记（迁移/建表底座现成） |
| `impact_service.revision_report_section` | 导出链 | — | 导出挂点现成，账户版需接账户库读口 |

生成内核（提示词组装、DeepSeek 单通道、`_parse_versions` 结构解析、禁词扫描）走纯函数注入，零改动复用；**只有持久化与授权层重写为账户版**。

## 3. 存储方案

新建 `app/services/owned_revision_store.py`，连接方式与 `OwnedAskAttempts` 同款（显式 `accounts._connect()`，所有行带 `owner_user_id`）：

1. `revision_drafts`：schema 复刻 + `owner_user_id` 列。
2. `revision_budget`：schema 复刻 + `owner_user_id`；额度键从 `review_id` 升级为 `(owner_user_id, review_id)`。
3. `impact_reports`：schema 复刻 + `owner_user_id` + `document_version` 列（见 §5-f）。
4. `selected_drafts`：schema 复刻 + `owner_user_id`。

过期清理：不另起钩子，沿用账户库既有 TTL 清扫（`review_store.ttl_seconds` 口径），审查单过期则四表关联行同事务删除——与 `PURGE_HOOKS` 机制对齐，但只对账户库生效。

## 4. 端点（沿用 ask 路由形态，全部走 `_guard`+CSRF+写级 Origin）

| 端点 | 方法 | 说明 |
|---|---|---|
| `/contracts/{rid}/items/{iid}/revision` | POST | 生成三版草稿；body 带 `request_id`（幂等） |
| `/contracts/{rid}/items/{iid}/revision` | GET | 回看该检查项历史草稿（含生成状态/未确认文案） |
| `/contracts/{rid}/items/{iid}/revision/select` | POST | 选定一版（`draft_id`+stance），写 selected_drafts |
| `/contracts/{rid}/items/{iid}/impact` | POST | **显式触发**影响分析（D4：先选定版别，用户再点「分析影响」；body 带 `request_id` 幂等） |
| `/contracts/{rid}/items/{iid}/impact` | GET | 影响报告回看（按版别过滤渲染，刷新只读） |

错误映射沿用 ask：`OwnedAskError`（not_found/unavailable/conflict/budget_exceeded）→ HTTP 码，`str(exc)` 不裸抛。

## 5. 边界模板逐项（每条配反例测试）

**a. 短事务边界（§6.5 约束 1）**：模型调用**不放数据库事务内**——调用前**短事务**①校验（会话/有效期/可改写判据）并原子预留额度；拿到结果后另起**短事务**②核验会话、有效期和选定状态，再落库。两段事务间不持锁等模型；迟到回调（撤权/登出后）在事务②被拒，不能改写。反例：撤权后伪造回调断言拒绝；分析期间过期断言事务②拒绝落库。

**b. TTL 截断**：生成/回看/选定全部按 `review_store.ttl_seconds` 算 cutoff，落库前按当前时刻重算。过期合同四端点一律 404，不漏草稿。反例：代理时钟跨过期点（只挂写口模块命名空间），处理期间过期的草稿不得回看。

**c. Design B 档位校验**：草稿 items 不动，结构过 `_parse_versions` 后按现有档位对照核验，解析失败走 degraded 落档（不裸用 LLM 自由文本）。

**d. 原子预算预留（轮 9 组 1 边界 + D2/D3 裁决）**：`reserve_with_budget` 同款——额度检查与占用登记同一 `BEGIN IMMEDIATE` 写事务，并发两请求串行化，**一个额度只被一个请求占用**；额度计数全结局（success/failed/pending/**unknown**——已发出或可能已发出的调用一律占，codex D3）SQL 全量 COUNT。
环境变量 `OWNED_REVISION_BUDGET`（每合同上限）与 `OWNED_IMPACT_BUDGET`（影响分析）**各自默认 0**（codex D2：显式配置才放行对应模型调用）；已有草案回看不受额度限制。

**e. 超时/异常语义（轮 9 组 3 边界 + D3 裁决修订）**：~~原提案「failed 可重试」~~ **已被 D3 推翻**：模型调用已发出或可能已发出（合同片段可能已送达供应商并计费）→ 超时/异常一律落 `unknown`，与 ask 同款：

- 异常/超时 → `mark_unknown` → 同编号只回看状态、如实显示「结果未确认」，禁止重发；
- unknown **占额度**（含换编号——额度检查全结局 COUNT，ask 侧已按 codex 阻塞 1 修复，revision 同口径）；
- 只有**确认发送前被拦截**的请求（预算 0/耗尽/会话失效/可改写判据拒绝）不扣额度；
- 用户回看端点对 unknown/failed 行如实显示，不冒充成功。

反例：chat 层注入超时（保留调用层自身异常处理）→ 断言零草稿落库+账本严格 unknown+同编号重发零二次调用+回看如实未确认。

**f. 版别四元组绑定（轮 8 指示 + §6.5 约束 2）**：`impact_reports` 账户行绑定 `(owner, review, item, draft, document_version)` 五元组；**分析和导出同时绑定合同正文版别与用户选定的草案版别**——生成与影响分析时读取审查单当前 `document_version` 写入行，同一草案的稳妥/平衡/进取三版逐版区分（选定、影响分析、导出都以「版」为单位）。**模型分析期间换版别 → 旧结果不挂新版本**：读侧按行内 `document_version` 与审查单当前版别比对——一致才标「现行」；不一致渲染为「历史记录（版别不一致）」，不冒充当前版别的结论。选定（selected_drafts）同样绑定版别，换版别后已选定记录降级为历史显示、需用户重新确认。

**g. 导出正文核对（python-docx 三方一致）**：账户版导出纳入 `revision_report_section`（修订快照：选定草稿三版文案+影响分析+决定状态字面「已确认/已争议撤回」）。反例：python-docx 解析导出文件，行级断言与 API 读口、账户库状态表三方一致。

**h. 结构校验**：草稿 JSON 过 Schema（沿用 `_parse_versions` 结构判据），payload 禁裸 `json.loads` 后直用。

**i. CSRF/Origin**：POST 写级 Origin 校验 + CSRF 比对，与 ask 同款。反例：evil Origin → 403 零调用。

**j. 授权撤销**：call-time 会话复核（预留事务内 `_session`）；settle 被拒 → pending 留待收口，不推断结局。

## 6. 决策点（**已裁决，codex 2026-12-05**）

- **D1 存储**：独立使用账户库里的四类表（草案/选定/影响报告/额度各司其职）。复用已有权限校验和原子预留逻辑；已有账户库用迁移测试验证兼容。
- **D2 默认额度**：修改建议和影响分析**各自默认 0**，显式配置后才允许对应的模型调用；已有草案可继续回看。
- **D3 失败计额**：**已发出或可能已发出的调用占额度**——确认发送前就被拦截的请求不扣；没拿到草案时模型仍可能已收到合同片段并计费。超时记「结果未确认」，同编号只回看状态（不重发）。修订：revision 的异常语义与 ask 对齐（放弃本稿 §5-e 原「failed 可重试」提案）。
- **D4 影响分析**：保留两个动作——先选定版别，用户再点「分析影响」。首版同步请求执行分析，沿用现有交互，刷新只读（参考 `routes_revision.py` 参考版接口）。

## 6.5 codex 追加关键约束（实施前必读）

1. **模型调用放数据库事务外**：调用前**短事务**校验并预留（会话/有效期/可改写判据+原子额度预留）；拿到结果后另起**短事务**核验会话、有效期和选定状态，再落库。全程不持长事务等模型（对齐 ask responder「事务外执行」形态）。
2. **合同正文版本与草案版别分别绑定**：impact_reports 行同时登记生成时的 `document_version`（合同正文版别）与草案自身版别；同一草案的稳妥/平衡/进取三版**逐版区分**（选定、影响分析、导出都以「版」为单位）。
3. **分析期间换版**：旧结果不能挂到新版——读侧按行内登记版别与审查单当前版别比对，一致才标「现行」，否则「历史记录（版别不一致）」。
4. **Word 发送前复核**：导出前用同一份修订快照（选定版草案+影响分析+决定状态）重核，python-docx 三方一致。

## 7. 测试计划摘要

- 预算：并发双预留只成功一个（等价串行序列）；额度耗尽零调用零登记。
- 超时：chat 层注入超时（保留调用层自身异常处理）→ 零草稿 → 账本严格 **unknown**（非 failed，D3：已发出或可能已发出即占额度）→ 回看如实「未确认」→ 同编号重发零二次调用。
- TTL：代理时钟跨过期点，四端点全 404。
- 版别：生成后改 document_version → 读口标「历史（版别不一致）」不冒充现行。
- 导出：python-docx 解析钉决定状态字面。
- 隔离：B 账号读/选/看 A 的草稿与影响报告全 404。
- 撤权：调用前撤权 401 零调用；回调迟到拒绝改写。

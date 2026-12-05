# 设计稿：账户工作台修改建议（revision）账户化

> 状态：草稿，待 codex 复核后才实施（codex 复核轮 8 指示：设计稿并行推进，三条轮 9 边界一并纳入）
> 依据：《Agent-T-账户工作台完整功能补救任务书-20261204.md》§「对话追问与修改建议」；复核轮 9 三处边界（原子预算 / 过期回看 404 / 超时 unknown 如实未确认）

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
| `/contracts/{rid}/items/{iid}/impact` | GET | 影响报告回看（按版别过滤渲染） |

错误映射沿用 ask：`OwnedAskError`（not_found/unavailable/conflict/budget_exceeded）→ HTTP 码，`str(exc)` 不裸抛。

## 5. 边界模板逐项（每条配反例测试）

**a. 同事务授权闸**：生成调用与草稿落库同一写事务，事务内 `_session(token)` 复核——迟到回调（撤权/登出后）不能改写。反例：撤权后伪造回调断言拒绝。

**b. TTL 截断**：生成/回看/选定全部按 `review_store.ttl_seconds` 算 cutoff，落库前按当前时刻重算。过期合同四端点一律 404，不漏草稿。反例：代理时钟跨过期点（只挂写口模块命名空间），处理期间过期的草稿不得回看。

**c. Design B 档位校验**：草稿 items 不动，结构过 `_parse_versions` 后按现有档位对照核验，解析失败走 degraded 落档（不裸用 LLM 自由文本）。

**d. 原子预算预留（轮 9 组 1 边界）**：`reserve_with_budget` 同款——额度检查与占用登记同一 `BEGIN IMMEDIATE` 写事务，并发两请求串行化，**一个额度只被一个请求占用**；额度计数全结局（success/failed/pending）SQL 全量 COUNT。
环境变量 `OWNED_REVISION_BUDGET`（每合同上限），默认沿用 `revision_limit_from_env()` 现行值语义；0=禁止生成（与 ask 默认 0 不同，见决策点 D2）。

**e. 超时/异常语义（轮 9 组 3 边界）**：与 ask 的差异点在于 **revision 无外发副作用**——草稿只在模型响应成功解析后落库，异常=没有任何用户可见产物产生。因此：

- 异常 → 账本记 `failed`（不是 ask 的 `unknown`：没有「是否已送达」的不确定性，不存在重复外发风险）；
- 同 `request_id` 重发 → 幂等返回上次结果（failed 如实回放「生成失败，请重试」），**允许换新 request_id 重试**（额度按 D3 裁决口径）；
- 用户回看端点对 failed 行如实显示失败原因，不冒充成功。

反例：chat_fn 注入超时 → 断言零草稿落库+回看如实 failed+同编号重发回放不二次调用。

**f. 版别四元组绑定（轮 8 指示）**：`impact_reports` 账户行绑定 `(owner, review, item, draft, document_version)` 五元组；生成与影响分析时读取审查单当前 `document_version` 写入行。**模型分析期间换版别 → 旧结果不挂新版本**：读侧按行内 `document_version` 与审查单当前版别比对——一致才标「现行」；不一致渲染为「历史记录（版别不一致）」，不冒充当前版别的结论。选定（selected_drafts）同样绑定版别，换版别后已选定记录降级为历史显示、需用户重新确认。

**g. 导出正文核对（python-docx 三方一致）**：账户版导出纳入 `revision_report_section`（修订快照：选定草稿三版文案+影响分析+决定状态字面「已确认/已争议撤回」）。反例：python-docx 解析导出文件，行级断言与 API 读口、账户库状态表三方一致。

**h. 结构校验**：草稿 JSON 过 Schema（沿用 `_parse_versions` 结构判据），payload 禁裸 `json.loads` 后直用。

**i. CSRF/Origin**：POST 写级 Origin 校验 + CSRF 比对，与 ask 同款。反例：evil Origin → 403 零调用。

**j. 授权撤销**：call-time 会话复核（预留事务内 `_session`）；settle 被拒 → pending 留待收口，不推断结局。

## 6. 决策点（请 codex 裁决后再实施）

- **D1 额度表复用 vs 新表**：账户库复刻 `revision_budget`+`owner_user_id`（本稿方案），还是复用 `OwnedAskAttempts` 账本加 `kind` 列统一两通道？前者隔离清晰，后者一张账本管全部模型外发（含将来 remediate）。倾向前者（表职责单一，账本混用会让 ask 的 unknown 语义污染 revision）。
- **D2 默认额度**：ask 默认 0（禁止外发）；revision 生成同样花钱，默认 0 还默认放开？倾向默认 0 与 ask 对齐，显式配置才放开。
- **D3 失败是否占额度**：共享版先扣后不退（失败也烧额度）。账户版提案：**仅 success 占额度**，failed/超时不占（无外发副作用，用户重试不被锁死）；总成本上限由每合同 success 上限兜底。若 codex 认为须防「故意失败刷调用」，可改为 failed 占额但独立重试通道上限。
- **D4 影响报告生成时机**：选定后同步生成（共享版现状）还是异步任务？账户版无后台队列底座，倾向选定后同步生成+预算小（影响分析单次调用）。

## 7. 测试计划摘要

- 预算：并发双预留只成功一个（等价串行序列）；额度耗尽零调用零登记。
- 超时：注入异常 → 零草稿 → 回看 failed 如实 → 同编号重放零二次调用。
- TTL：代理时钟跨过期点，四端点全 404。
- 版别：生成后改 document_version → 读口标「历史（版别不一致）」不冒充现行。
- 导出：python-docx 解析钉决定状态字面。
- 隔离：B 账号读/选/看 A 的草稿与影响报告全 404。
- 撤权：调用前撤权 401 零调用；回调迟到拒绝改写。

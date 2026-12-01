# 开发后交接：M2 账户模式问答——存储/授权服务（阶段 0 · 无路由无外发）

> **第十五版（最终验收记录，2026-11-16）**：Codex 真实运行
> `tests/test_owned_ask_service.py` **37 passed in 301.38s**，
> **Ruff/Pyright 0**；独立安全只读复核本机实验范围**无新确定性阻断**。
> 本块（阶段 0 存储/授权服务）至此验收通过；历史失败记录全部保留。
> **边界须如实声明**：仍无用户路由入口、无真实模型外发授权/预算/账本、
> 跨进程未知 processing 无自动恢复（保守保留原样）、注入 responder
> 并非网络沙箱（可联网与否由注入方负责）——**不得称真实 AI 问答完成
> 或产品验收**。详见文末「最终验收记录」节。

> **第十四版（业务复核②：非空语义对齐共享产品，2026-11-16）**：定向
> 4 用例 **4 passed 67.38s**；ruff F841（`test_answer_output_fields_
> contract` 声明未用的 `calls`）已移除。独立业务复核确定性问题：
> 十三版要求「问题是啥」非空，**比既有产品更严**——共享
> `llm_ask._parse_structured` 允许「问题是啥」为空而其他 OUTPUT_FIELDS
> 有内容；本轮目标是延续原产品语义而非擅自收紧。本版改为：**全空
> 拒绝、任一契约字段非空即接受**（未知键/错误类型/超长拒绝不截断、
> 资格阻断全部保留不变）；补「仅建议怎么改有内容」兼容用例（逐字
> 保真断言）。预期复测 **37 passed** + ruff/pyright 0（未经实跑）。
> 历史档案全部保留。

> **第十三版（业务复核：OUTPUT_FIELDS 真实契约 + 资格门对齐，2026-11-16）**：
> 复测 `pytest -x` **28 passed 1 failed + ruff/pyright 0**——失败为测试
> 自身缺陷（`test_turns_none_allowed_but_wrong_type_fail_closed` 正例已
> 消耗 calls，负例断言零调用未清零；已修 `calls.clear()`，非服务缺陷）。
> 独立业务复核 2 个确定性问题，本版修复：① `_normalize_result` 原接受
> 任意键/空值、超 2000 截断/超 12 键丢弃仍 success——**静默篡改法律
> 建议**；现按 ``llm_ask.OUTPUT_FIELDS`` 真实契约收窄：键全属七契约
> 字段（契约外整体拒绝）、值必须字符串、「问题是啥」必要非空、单值/
> 总长**超限拒绝不截断**；② `_resolve_item` 对普通「通过/本类不适用」
> 仍放行 responder——与共享 llm_ask「仅 需关注（补写/观点例外）」不
> 一致；现 T1/T2 同门 fail closed + 零调用。合成桩改为契约形状回答；
> 补未知字段/全空/缺必要字段/非字符串/单值超限/总长超限/完整保真/
> 资格门零调用测试；预期复测 **37 passed** + ruff/pyright 0（未经实跑）。
> 历史档案全部保留。

> **第十二版（安全审③：turn_no 严格递增，2026-11-16）**：十一版后
> Codex 定向复测损坏历史 3 用例 **3 passed 26.70s + ruff/pyright 0**
> （定向子集，全量未跑）；独立安全复核再发现确定性阻断：
> `_thread_turns` 只查 turn_no 正且不重复、**不查顺序**——历史
> [2,1] 时新增轮取 `turns[-1]+1` 得 2，T1 写入重复编号**并已调用
> responder**，T2 才拒绝（违背「入口阻断、零 responder」）。本版修复：
> 历史 turn_no 必须严格递增（允许不连续；重复/逆序 → unavailable、
> 原文保留、零 responder）；新轮编号因此必然取自已验证的最大尾值。
> 补真实库逆序/中途回落/不连续递增用例 + 旧 processing 缺 claim 兼容
> 边界确认用例；预期复测 **37 passed** + ruff/pyright 0（未经实跑）。
> 不删改历史、不自动重试，历史档案全部保留。

> **第十一版（安全审②：身份/唯一性严格校验 + 非对象快照一致捕获，
> 2026-11-16）**：十版后独立安全审发现 2 个确定性损坏数据阻断，
> Codex 为节省时间主动中止未完成专项（**不得称全绿**）：
> ① `_thread_turns` 仅校验 state——processing 轮缺/空 request_id、
> 重复 request_id、无效 turn_no、缺 claim 仍当合法，新请求可再次调用
> responder；② 合法非对象 JSON `[]` 在读路径 `_thread_turns(data).get`
> 裸抛 AttributeError 未映射 unavailable。本版修复（见「安全审②」节）：
> turn 逐条严格校验（身份/唯一性/turn_no/question/item_id；
> **processing 缺 claim 三元 → 保守 unavailable，不自动清除/重试**）；
> T1/T2/读路径一致的非对象守卫 + broad except 统一映射（不泄漏原数据）。
> 补真实库字节对照、responder 未调用、跨请求重复/空 ID、合法旧数据
> 兼容等测试；预期复测 **35 passed** + ruff/pyright 0（未经实跑）。
> 历史档案全部保留，未删任何失败记录、未新增恢复方案。

> **第十版（安全复核：坏结构 fail-closed 与数据保全，2026-11-16）**：
> 独立安全复核发现数据保全阻断——九版 `_thread_turns` 把**已存在但
> 类型异常**的 ask_thread/turns 静默当空，新提问会覆盖损坏历史/在途
> processing；Codex 主动中止复测（**专项不构成全绿**）。本版改为
> fail-closed（见「安全复核」节）：仅缺失/明确 None 允许空初始化，
> 已存在但类型异常/turn 非对象/未知状态一律受控 unavailable，事务
> 回滚原始数据字节不变、不调 responder、不误判 failed 后重试；
> get 损坏 JSON/非 dict 快照/资格派生异常统一映射不含敏感内容的
> unavailable。九版 3 个坏结构测试被语义相反的新测试替换并补字节
> 对照等共 5 项；预期复测 **32 passed** + ruff/pyright 0（未经实跑，
> 以下为代码层描述）。历史档案全部保留。

> **第九版（pyright 收窄，2026-11-16）**：八版复测 **27 passed
> 286.16s + ruff 0**；pyright 15 errors（184、221、247、329–331、394、
> 447–448、519–521，均 dict/list 可为 None）。本版按真实数据语义显式
> 收窄（见「pyright 收窄」节）：无全文件 ignore、无坏数据当成功；补
> 3 个坏结构真实数据库测试，预期复测 **30 passed** + ruff 0 + pyright
> 0。历史失败档案全部保留。

日期：2026-11-16　基线：`51ee260`　执行：Claude Code　测试执行：Codex
（本会话不运行命令——以下为代码层描述，**未经实跑**）

## 交付内容（2 新文件；零路由、零外发、零 schema 变更）

1. **`app/services/owned_ask_service.py`**：`OwnedAskService`（begin_ask /
   get_conversation）+ `OwnedAskError`（code: invalid/not_found/conflict/
   cap/unauthorized/unavailable）+ `AskRequestContext`（**responder 注入
   点**——生产路由未来注入真实外发层前须另开块过审）。要点：
   - **零新 schema**：turn 平移共享语义存 owner 行内 `ask_thread.turns`，
     全部读写复用 `OwnedReviewStore.mutate` 的 BEGIN IMMEDIATE +
     session + owner + TTL 纪律——无迁移/旧库问题；行损坏经 json 异常
     fail-closed（unavailable）；`ai_finding_status` 表缺失 = 空状态
     （不触 STORE_DB_PATH 旧共享库），库错误 fail-closed；
   - **线性化（docstring 明文）**：T1 预留事务（状态门+item 在场重验+
     失效清扫+幂等/冲突+50 轮上限+追加 processing turn，线性化点=T1
     提交）→ responder **事务外**执行（入参=T1 后最新快照只读上下文，
     服务自身零网络/零账本）→ T2 写回事务（重验+request_id 归属+在途
     注册表校验+仍 processing，线性化点=T2 提交）；撤权 → T2 拒绝 →
     turn 留 processing → 清扫如实置 failed（不伪造完成）；崩溃/重启 =
     进程内注册表清空 → 首次读/下次 begin 清扫孤儿 processing turn
     （「上次追问未完成，请重试」）——单进程假设如实声明；
   - **幂等/冲突**：同 request_id 异问/异条目 → conflict；processing →
     dedupe（不二次调 responder）；success → 存档重放（不自动重放外发）；
     failed → 复活重试（用户发起的新调用）；并发二次到达（注册表）→
     dedupe；
   - **资格门（与共享 /ask 同口径）**：done 才可问；AI 发现撤回拒；
     「未找到」负类目/专家类目拒、无补写草稿拒、有草稿放行
     （source=remediate）；观点条目 disputed 拒/未争议放行
     （source=opinion，statuses 取自账户库）；
   - **responder 结果严格收窄**（ok/answer dict/raw_text≤8000/error/
     quote_verified，多余键丢弃；responder 异常 → 通用「处理失败，请
     重试」，内部细节不泄漏）；**未完成状态如实**（unresolved + turn
     待清扫，不伪造完成）。
2. **`tests/test_owned_ask_service.py`（15 用例）**：合成双/三用户
   （alice user + bob admin + dana user，独立账户防撤权污染）+
   - 基本完成 + responder 契约（question/item/contract_text/category/
     stance）+ 历史前情喂给下一轮；
   - 幂等重放（responder 只调一次=不自动重放外发）、异问冲突、
     **线程真并发**去重（阻塞 responder + Event 放行）、失败轮复活重试；
   - 50 轮上限（第 51 问零费用不调 responder）；状态门（processing/
     error 拒）；资格门（未知条目/AI 撤回/未找到无草稿拒·有草稿放行/
     观点 disputed 拒·未争议放行）；
   - 隔离/越权：管理员对他人行读写均 not_found（不泄露存在性）、
     dana 与 alice 行互不可见、失效会话 unauthorized、TTL 过期 not_found；
   - 撤权在途：登出后写回被拒 → unresolved → 重新登录读取时清扫如实
     置 failed「上次追问未完成，请重试」（answer 不得写回）；
   - 崩溃重启：新服务实例（注册表空）清扫孤儿 processing turn → 同
     request_id 重试复活成功；
   - responder 异常 → 通用失败文案（断言内部异常细节不入库存）；
   - 合成桩回答一律带「合成应答桩（stub，非模型）」标记——不做真实
     模型观感。

## 本块明确未做（不弱化、不超前）

- **无路由入口**：CSRF/限频/试验开关/HTTP 状态映射全部归未来路由块
  （服务只收会话 token；测试文件 docstring 已注明路由块须补的测试面）；
- **无真实外发**：responder 是唯一出口且由调用方注入；生产接线（授权
  形态设计——done 审查无法复用 owned_review_jobs 的
  authorize_outbound〔要求 running+lease+processing〕，候选：扩展任务
  状态机或新 grants 表）+ 服务端代持密钥口径 + 每账户 ask 预算 +
  用户显式开关——**须用户明确授权后另开块 + Codex 安全审核**；
- 未打开旧共享 `/ask`；未触共享 store；未改 UI；未改安全策略。

## 请 Codex 执行与审核

1. `python -X utf8 -m pytest -q tests/test_owned_ask_service.py`
   + ruff + pyright（0 基线）；预期 **15 passed**；
2. 重点复核：
   - 线性化口径：T1/T2 均为 owned.mutate 同库事务；撤权在途的「turn 留
     processing → 清扫如实置 failed」链路（撤权用例三段断言）；
   - 并发用例的确定性（阻塞 responder + entered/release 双 Event）；
   - 无外发证明：全套用例无网络调用、无 owned_llm_attempts 行、无
     owned_review_jobs 行（可查库佐证）；
   - 合成桩无真实模型观感（标记断言）；
3. 已知风险点：`llm_ask.MAX_QUESTION_CHARS` 常量导入（纯常量、无网络
   行为）；`ai_findings._obs_key` 私有函数被测试引用（同源取键）；多进
   程部署下注册表假设不成立（账户模式为单机单进程，如实声明）。

## 边界（如实）

## 边界（如实）

本会话不运行命令；未访问真实合同/密钥、未调模型/网络；不提交推送
部署；未改进度表；历史失败档案见相关交接（owned 导出 UI 块最终版）。

## 复测阻断修复（第八版）

1. **NameError/F821（实测 -x 第 1 用例根因）**：T2 提交后的
   unresolved/completed/failed 三个返回引用了未定义的 `item` → NameError
   （且发生在 turn 已写成功之后）。修复：responder 段先取
   `context = built["context"]`、`item = context.item`、
   `item_id_eff = outcome["item_id_eff"]`——首次 completed/failed/
   unresolved 返回全部使用可靠的当前 context 字段。
2. **replayed 分支在 claim 建立前安全返回**：reserve 的 success 重放
   分支只登记 mode/item_id_eff 并提前 return；post-mutate 先处理
   replayed（释放本次登记后返回存档），**不触 `built["claim_hash"]`**
   ——消除重放路径 KeyError。
3. **failed 重试与新建共同重建（四审 P1② 彻底修复）**：retried 不再
   「先提交 processing 后抛 KeyError」——与 new 走**共同路径**：资格
   重走后，在同一提交快照上重建受控上下文与 claim_hash，复活行**同事务
   清除旧 answer/error 并重盖 claim_instance/claim_op/claim_hash**；
   上限只约束新建（复活不占新轮）。事务失败 → finally 释放登记（op
   守卫）、turn 回滚（不留 processing 错误状态）；后续失败 → unresolved，
   不伪成功。
4. **新增真实数据库测试**：失败→复活重试→重放全链（每出口注册表零
   泄漏、responder 计数 1+1+0）；BaseException（KeyboardInterrupt）在途
   → 异常向上传播不被吞 + finally 清理 + 保守清扫如实 failed；原有
   completed/replay/unresolved/撤权清扫用例保留。

## 最终验收记录（第十五版 · 2026-11-16）

**验收结果（Codex 真实运行）**：

- `pytest tests/test_owned_ask_service.py` → **37 passed in 301.38s**；
- `ruff check app tests` → **0**；`pyright app` → **0**；
- 独立安全只读复核：本机实验范围（合成数据、无路由、无外发）**无新
  确定性阻断**。

**验收范围与边界（如实，防误读）**：

1. 验收对象仅为**阶段 0 问答存储/授权服务**（`owned_ask_service` +
   合成 responder 注入测试）——**无用户路由入口**（CSRF/HTTP 层归未来
   路由块），用户尚不能从产品发起问答；
2. **无真实模型外发授权**：生产 responder 注入前必须另开块过审（密钥
   口径/预算/开关/调用账本均未设计）；注入 responder 为任意 callable，
   **并非网络沙箱**，可联网与否由注入方负责，本服务不声称技术禁网；
3. **跨进程未知 processing 无自动恢复**：他实例/未知归属的在途轮一律
   保守保留 processing/unknown 原样（不推断死亡、不自动置败、不自动
   重试、不自动外发）——可靠的跨进程所有权机制建立前维持该口径；
4. **不得称「真实 AI 问答完成」或产品验收**——本验收 = 本机实验代码
   的存储/授权行为与安全口径达标；真实端到端（真实模型、真实合同、
   多账户正式环境）与全量回归均未验证。

**此前失败与修复历史全部保留**（见下列各版记录）：七版 13 passed
8 failed → 八版复测 -x 阻断 → 十版静默当空数据保全阻断 → 十版后专项
中止（身份校验缺陷 + 非对象快照裸抛）→ 十一版 2 阻断 → 十二版
turn_no 顺序阻断 → 十三版复测 1 failed（测试缺陷）→ 十三版业务复核
（契约过严回调）——均已修复并纳入本轮 37 passed。

## 业务复核②：非空语义对齐共享产品（第十四版）

1. **F841**：`test_answer_output_fields_contract` 声明未用的 `calls`
   （该测试用独立 responder，不经 `_synthetic_responder` 记账）——已
   移除声明。
2. **非空语义回调（如实记录）**：十三版把「问题是啥」设为必要非空，
   但共享 `llm_ask._parse_structured` 的原产品语义是——解析成功即按
   OUTPUT_FIELDS 投影，「问题是啥」为空而其他字段有内容**照常接受**
   （空值兜底文案只在解析失败的回退分支出现）。owned 不应比原产品
   更严：改为**全空拒绝、任一契约字段非空即接受**（`any(v.strip())`）；
   未知键/错误类型/单值或总长超限拒绝不截断/资格门阻断——全部不变。
3. **兼容用例**：`test_answer_output_fields_contract` 的「缺必要字段
   拒绝」用例替换为「仅建议怎么改有内容 → completed 且逐字保真」
   （不补写兜底文案——兜底属共享 `_scrub_answer_dict` 后处理，owned
   阶段 0 不复刻，只做契约收窄）；docstring 同步注明语义来源。

## 业务复核：OUTPUT_FIELDS 真实契约 + 资格门对齐（第十三版）

1. **测试缺陷修复（复测 1 failed 根因）**：
   `test_turns_none_allowed_but_wrong_type_fail_closed` 的 turns=None
   正例已完成一次调用，后续负例 `assert calls == []` 未清零——负例前
   `calls.clear()`（保留「零调用」断言语义，不放宽）。
2. **`_normalize_result` 对齐 ``llm_ask.OUTPUT_FIELDS`` 真实契约**
   （原问题：任意键/空值接受、超 2000 截断、超 12 键丢弃仍 success
   ——静默篡改法律建议）：
   - answer 键**必须全部属于**七契约字段（风险等级/这条在查啥/原文在
     哪/问题是啥/建议怎么改/改写稿/还想问）——契约外字段**整体拒绝**
     （不做静默投影/丢弃）；
   - 值必须为字符串（非字符串拒绝，不静默 str 化法律内容）；
   - **超限拒绝不截断**：单值 >2000 或总长 >8000 → failed（截断/丢键
     即静默篡改；`_ANSWER_KEY_LIMIT/_ANSWER_KEY_CHARS` 契约化后删除）；
   - 「问题是啥」必要非空（与共享 `_scrub_answer_dict` 同口径）；
   - 失败统一安全文案、原文不落档；raw_text ≤8000 截断保留（存储
     上界，已在文档声明，非法律内容篡改）。
3. **资格门对齐共享 llm_ask**：`_resolve_item` 新增——`status` 不属
   （需关注/未找到）且非 ai_opinion → conflict「仅支持对需关注条目追
   问」：普通「通过/本类不适用」条目不进模型；T1/T2 同门（T2 冲突映
   射 _ContextDrift → unresolved，不伪成功）。补写（未找到+草稿）与
   观点（ai_opinion）例外保持不变。
4. **测试**：合成桩改为契约形状回答（带「合成应答桩」标记）；新增
   `test_answer_output_fields_contract`（未知字段/全空/缺必要字段/
   非字符串值/单值超限/总长超限/失败原文不落档/完整契约逐字保真落档
   八段）；`test_status_and_item_gates` 补 passed_item/na_item 两类
   conflict + **零调用断言**（夹具新增两个普通条目）；注入式「合法旧
   数据」轮保留任意旧 answer 形状（读取路径兼容，不经 `_normalize_result`）。

## 安全审③：turn_no 严格递增（第十二版）

阻断（`_thread_turns` 不查顺序）：历史 `[2,1]` 时 reserve 新增轮取
`turns[-1]+1` 得 2 → 与历史撞号；旧逻辑 T1 追加写入**并已调用
responder**，靠 T2 检查兜底拒绝——违背入口阻断原则（responder 已被
无谓调用一次）。修复：turn 逐条校验时记录 `last_turn_no`，要求
**严格递增（允许不连续）**——重复或逆序（`turn_no <= last_turn_no`）
一律 unavailable（事务回滚、原文保留、零 responder）。由此
`turns[-1]+1` 的新增编号必然大于全部历史编号，T1 写入不可能撞号
（T2 校验退化为纵深防御）。合法旧数据兼容口径不变：不连续递增
（如 [1,5,9]）合法；编号语义 = 追加顺序的严格单调标记。

新增测试（真实临时库）：
- `test_turn_no_order_fail_closed_and_gaps_allowed`：逆序 [2,1] 与
  中途回落 [1,3,2] → 读取与追问 unavailable + 原文字节保留 +
  responder 零调用；不连续递增 [1,5,9] 合法兼容，新轮 turn_no=10
  完成（不撞历史）；
- `test_processing_claim_boundary_blocking`：**旧 processing 缺 claim
  的兼容边界确认**——success/failed 轮无 claim 合法兼容（读取照常、
  新追问照常完成），同一历史追加无 claim 的 processing 轮 → 读取与
  追问保守 unavailable（不自动清除/不重试/不外发）、原文保留、
  responder 零调用；
- 复用 `_turn_fixture` 夹具（success/failed 合法形态不含 claim 字段，
  与兼容口径一致）。

## 安全审②：身份/唯一性严格校验 + 非对象快照一致捕获（第十一版）

阻断①（`_thread_turns` 只看 state，身份/唯一性缺陷可致 responder 重复
调用）：turn 逐条严格校验，命中即 unavailable（事务回滚、字节不变、
responder 零调用、不自动清除/重试/外发）：
- `request_id` 缺失/空/超 128 字符/**重复**（全列表唯一性）；
- `turn_no` 缺失/非正整数（bool 冒充也算无效）/**重复**；
- `question`/`item_id` 缺失或空（与输入校验同口径）；
- **processing 轮 claim 三元（claim_instance/claim_op/claim_hash）缺失
  或空或非字符串 → 保守 unavailable**——无法证明所有权安全，不自动
  清除、不判 failed、不重试；
- **合法旧数据兼容**：success/failed 轮不强制 claim（历史审计标记，
  早期合法数据可无），state/request_id/turn_no/question/item_id 齐全
  即原样兼容；他实例 processing（claim 完整）仍保守保留。

阻断②（合法非对象 JSON `[]` 在读路径裸抛 AttributeError）：
- `_thread_turns` 入口 `isinstance(data, dict)` 守卫；
- **T1 reserve / T2 write / 读回调三处一致**的非对象守卫（mutate 读出
  合法 JSON 但非 dict → 受控 unavailable）；
- **T1/T2/读路径异常处理统一 broad except → 固定文案 unavailable**
  （替换原 sqlite/ValueError/TypeError 有限元组；AttributeError 等
  一切异常结构不再裸抛、不泄漏原数据；KeyboardInterrupt 等
  BaseException 仍向上传播不吞）。`_finalize` 的 broad except 同样
  上抛 unavailable（回滚、turn 留 processing 不判 failed）。

新增/扩展测试（真实临时库，before/after `data` 字段字节对照 + responder
零调用逐用例断言）：
- `test_processing_turn_identity_fields_fail_closed`：11 种坏身份轮
  （request_id 缺失/空/None、claim 三元各类缺失空、turn_no 0/字符串/
  bool、item_id 空、question 缺失）→ 读取与追问 unavailable + 字节不变；
- `test_duplicate_request_id_or_turn_no_fail_closed`：跨请求重复
  request_id / 重复 turn_no → unavailable + 字节不变（不静默去重）；
- `test_legacy_valid_turns_remain_compatible`：合法旧数据（完整
  success/failed/他实例 processing claim 三元轮）原样兼容读取、他实例
  在途保守保留、新追问照常完成（turn_no=4）且旧成功轮喂入历史；
- `test_corrupt_row_json_and_non_dict_snapshot_map_unavailable` 扩展：
  `[]` 与合法 JSON 字符串形态在 **读取路径** 也受控 unavailable（回归
  阻断②原崩溃点），数据不变。

## 安全复核：坏结构 fail-closed 与数据保全（第十版）

安全复核阻断（九版语义缺陷）：`_thread_turns` 对**已存在但类型异常**
的对话结构静默当空 → 新提问在空对话假设下追加 turn 并归一落档，
**覆盖损坏的真实历史/在途 processing**。修复口径（数据保全优先）：

1. **`_thread_turns` 校验语义反转**：仅 `ask_thread` **缺失或明确
   None**、`turns` **缺失或明确 None** 允许空初始化；已存在但类型异常
   （thread 非 dict / turns 非 list）→ 抛
   `OwnedAskError("unavailable")`；turns 内 **turn 非对象** 或
   **`state` 缺失/未知**（白名单 processing/success/failed 之外）→
   同样 unavailable。调用方（T1 reserve / get_conversation 读回调 /
   T2 write / _history）经 `owned.mutate` 回滚——**原始数据字节不变、
   responder 不被调用**；清扫在结构校验**之后**执行 → 坏数据不会被
   误判为 failed 后重试，只会如实停在 processing/unknown 等修复；
2. **统一 unavailable 映射**：`owned.get` 的坏 JSON（json 异常）与
   库错误 → 固定文案 unavailable（broad except，不含敏感内容）；
   **合法 JSON 但非对象**的快照（如 `[]`）→ 显式 unavailable（不当成
   可解析数据）；`_resolve_item` 预检中资格派生的非受控异常 → 同一
   固定文案 unavailable。新增 `_UNAVAILABLE_MESSAGE` 常量统一文案；
   get_conversation/_finalize 显式 `except OwnedAskError: raise`（坏
   结构受控错误原样上抛，不伪造成其他结局）；
3. **T2 在途遇坏结构**：write 回调内 `_thread_turns`（经 _history/
   _build_context）抛 unavailable → 事务回滚、responder 结果丢弃、
   向调用方如实报 unavailable；turn 留 processing（不判 failed）。

测试（九版 3 个坏结构用例删除，代之以 5 个语义相反用例）：
- `test_corrupt_ask_thread_fail_closed_and_bytes_preserved`：读取与
  追问均 unavailable + **真实库 before/after `data` 字段字节对照一致**
  + responder 零调用 + 登记零泄漏；
- `test_turns_none_allowed_but_wrong_type_fail_closed`：turns=None 允许
  空初始化（追问照常）；turns=字符串/dict/数字 → unavailable + 字节
  不变；
- `test_garbage_or_unknown_state_turns_fail_closed`：turn 非对象 /
  state 未知 / state=None / state 键缺失 → unavailable + 字节不变；
- `test_corrupt_row_json_and_non_dict_snapshot_map_unavailable`：坏
  JSON 行与非对象快照 → unavailable、responder 零调用、数据不变；
- `test_resolve_item_unexpected_error_maps_unavailable`：资格派生
  非受控异常（注入 RuntimeError 带疑似密钥文本）→ 固定文案 unavailable
  且**敏感内容不外泄**、turn 不落档。

## pyright 收窄（第九版）

八版实测 27 passed / ruff 0；pyright 对 `owned_ask_service.py` 报
15 errors（均为 dict/list 可为 None）。逐点显式收窄（不 ignore、不把
坏数据当成功）：

1. **新模块级助手 `_thread_turns(data)`**：行内对话结构显式收窄——
   `ask_thread` 非 dict → 空 thread、`turns` 非 list → 空列表（清晰
   初始化、不抛）；返回值保证非 None 且带显式标注；turns 与行数据共享
   同一列表对象（清扫原位生效；新建路径经 `thread["turns"]=turns` 把
   坏结构**归一落档**）。替换 reserve / get_conversation.read /
   _finalize.write / _history 四处同型弱类型三元（对应报错 184、247、
   329–331、447–448、519–521）；
2. **failed 重试复活路径显式化（221）**：`reviving` 旁引入
   `revive_turn: dict | None`，守卫后再 `update`——不依赖分析器对
   `existing` 跨分支收窄的推断，行为不变（同事务清旧值+重盖 claim）；
3. **`_rem_entry` 显式返回标注 `dict | None` + 局部 `rems` 显式初始化
   （394）**；`_build_context` 内 `or {}` 兜底（空 dict 为假值——换成
   等价空 dict，`remediated` 语义逐位不变）；
4. **`_history` 返回标注 `list[dict[str, Any]]`、局部显式初始化**。

新增 3 个坏结构真实数据库测试（直改行 JSON，不走服务写入路径）：
- `test_corrupt_ask_thread_non_dict_normalized_on_new_turn`：
  ask_thread=字符串 → 读取按空对话、追问照常完成、落档归一 dict+list；
- `test_corrupt_turns_non_list_treated_empty_and_normalized`：turns =
  None/字符串/dict 三种坏形 → 读取与追问均按空对话（turn_no 从 1 起）、
  新建后归一 list；
- `test_garbage_turn_entries_skipped_in_read_and_history`：turns 混入
  非 dict 垃圾项 → 读取只返回合法轮、历史上下文只收合法 success 轮
  （垃圾不进 responder）、追问照常完成。

## 五审 P1 修复（第七版）

**根因①（双审确定性确认）：T1 预登记的 `claim_hash` 初始化为空串却
从未写真实值 → T2 三方比对必失败 → 全部正常请求 unresolved（15 failed
的主因）。修复**：T1 真实提交成功后，把本次 op 的登记条目安全绑定到
真实指纹（op 比对守卫；T1 失败回滚由 finally 按 op 清理）——**不由
测试侧补值**。同时 T2 除注册表比对外的持久化依据仍然成立（turn 内
claim_hash 为 T1 提交快照的真实指纹）。

**根因②（资格指纹不完整）**：旧指纹仅含 item_id/status/tag_source/
rem_mode/statuses——缺实际 responder 输入的合同正文、条目名称/note/
quote/条款上下文/草稿内容/立场/前情。修复：新增
`_build_context`/`_context_fingerprint`——**T1 在同一提交快照上构建
实际传入 responder 的有界上下文并计算指纹**（question/item 全量/
contract_text/policies/clause_context/category/stance/history/
skip_status_gate/remediation_draft/statuses 全部入指纹），turn 与注册
表登记同一指纹；**T2 写事务内按同一构造器重建上下文并比对**——漂移
fail-closed。新增两个「不改状态的内容漂移」用例：正文漂移、草稿内容
漂移 → 均 unresolved + turn 不写答案 + 清扫如实 failed。

**根因③（responder error 原文泄漏）**：失败现**统一安全文案**「处理
失败，请重试」（responder 的 error/raw_text 原文一律不落档——原文可能
含密钥/内部堆栈；新增带疑似密钥/堆栈的用例断言零落档）；**成功 error
为空**；answer 白名单收窄（字符串键值对、键 ≤64 字符、键数 ≤12、单值
≤2000、总长 ≤8000，非字符串值丢弃；无效/空/超长 → 失败统一文案）。

**附项**：
- Ruff F841（rem_entry 未用）已随重构消除；
- opinion 夹具 StopIteration 根因：`review_findings` 的观点条目 =
  fact_type False = impact 维度——夹具观察维度改为 impact（真实创建
  合法观点），finding_key 继续经服务同款派生函数取得（严格对照根因，
  未放宽断言）；
- Pyright 因 Ruff 中止未出报告：本版已修 F841，残余项请随复跑输出
  逐条报回再修。

### 请 Codex 复跑（第七版）

1. `python -X utf8 -m pytest -q tests/test_owned_ask_service.py`
   + ruff + pyright（预期 0；残余逐条报回）；预期 **25 passed**；
2. 重点复核：正常完成路径（claim_hash 绑定修复后不再误 unresolved）；
   正文漂移/草稿漂移两用例的指纹灵敏度（可临时绕过比对做反向验证）；
   失败文案统一（带疑似密钥/堆栈原文的用例零落档）；pyright 残余按
   输出迭代。

## 四审 P1 修复（第六版，生产 `owned_ask_service.py` 重写）

**P1① 注册表纪律（泄漏/误判存活）**：
- 在途段（T1→responder→T2）整体包进 try/**finally**，任何出口（含
  BaseException/事务失败）都只释放**本次 op 持有**的登记——正常完成后
  同 request 不再永久 conflict、零内存累积（重放路径回归用例验证）；
- 登记条目含 `op`/`instance`/`claim_hash`；turn 内嵌 `claim_op`——清扫
  以 **claim_op 精确比对**（防「旧 claim 被新登记误判存活」）；
- **保守清扫策略（四审核定）**：不能用实例内存推断其他进程已死——
  非本实例在途的 processing turn（他实例/未知归属/已死旧 claim）一律
  **保守保留 processing/unknown 原样**，不自动置败/重试/外发；同编号
  再到达诚实阻断「结果未确定」（失败轮复活仅限明确 failed 状态）。

**P1② failed 重试修复**：reserve 全分支统一 `outcome["item"]`（消除
KeyError）；复活**同事务清除旧 answer/error 并刷新所有权与资格绑定**
（claim_op/claim_hash 重盖）；上下文绑定一律取自 T1 后最新数据。

**P1③ T2 所有权+资格重验**：写事务内校验 `claim_instance/claim_op`
匹配本次 op、基于**最新数据与最新 statuses 重走资格门**（drift →
`_QualificationDrift`）+ `claim_hash` 一致比对——生成期间撤回/草稿消失/
状态改变/内容漂移 → **unresolved（按不确定拒绝成功）**，turn 不写答案；
本实例保守清扫后如实 failed（用例覆盖）。

**P1④ responder 结果白名单**：answer 仅字符串键值对（键 ≤64 字符、
键数 ≤12、单值 ≤2000、总长 ≤8000，非字符串值丢弃）；raw_text ≤8000；
error ≤500；无效/空/超长 → 固定文案「回答内容无效，请重试」；responder
异常 → 固定「处理失败，请重试」——内部细节零泄漏、大小有界。

**附项（逐条查明，非改断言）**：
- remediate 门夹具与真实语义冲突的根因：`is_negative_item = id ∈
  _NEGATIVE_IDS 或 id ∉ _GENERAL_IDS`——「arbitration」必为负类目。夹具
  改用 `breach`（一般类目+草稿→放行）与 `signature`（负类目+草稿→仍拒，
  证明门序）；测试内直接读源常量口径并注明；
- opinion 不存在：finding_key 改经**服务同款派生函数**
  （derive_claims_view + review_findings）取得（夹具保证条目真实存在，
  不再用私有 `_obs_key` 预算）；
- 撤权 processing 预期：对照保守阻断新语义——撤权在途 T2 会话失效 →
  unresolved → 重登后本实例清扫如实 failed（不伪造完成）——与需求
  「如实可追踪、不自动重试」一致，用例保留并加注；
- **pyright 17 项**：registry/entry 显式类型、Optional 收窄与守卫、
  测试负向入参 `# type: ignore[arg-type]`——**无法本地验证，残余项请
  按 pyright 输出逐条报回再修**；
- 语义改动的明确项：并发重复编号=诚实 conflict（原去重返回废弃）；
  失败轮复活仅限明确 failed；漂移 disputed = not_found（共享口径）。

## 请 Codex 复跑（第六版）

1. `python -X utf8 -m pytest -q tests/test_owned_ask_service.py`
   + node --check（不适用）+ ruff + pyright（预期 0；残余逐条报回）；
   预期 **21 passed**；
2. 重点复核：
   - 注册表零泄漏：成功/失败/重放/异常四出口后 `_inflight` 均空
     （重放回归用例含二次重放与库断言）；
   - claim_op 比对正确性：他实例 processing 保留、本实例死操作清扫、
     复活重盖（三向用例）；T2 drift 用例（statuses 在 responder 期间
     落库 disputed → unresolved）；
   - 白名单收窄：非字符串丢弃/单值截断/键数上限/总长拒/错误截断
     （逐项断言）；
   - remediate 门：signature（负类目+草稿）拒、breach（一般+草稿）放；
3. 已知风险点：T2 内 statuses 二读（RESERVED 不阻塞读者的 SQLite 回滚
   日志语义）；阻塞桩 10s 超时余量；pyright 残余需按输出迭代。

## 三审 P1 修复（第五版）

**首轮 8 failed 的契约统一**：
- begin 返回 `status` 统一为 completed|failed|processing|replayed|
  unresolved（completed 仅在 T2 实际写入并提交成功时出现）；
- 观点 disputed 门改为与共享 /ask 一致的 not_found（未晋级为可追问
  条目）；error 行（通常无 items 清单）按条目存在性走 not_found；
- 清扫改直接赋值 error（原 setdefault 对模板内置的 error=None 无效）；
- 环境夹具启用 dana_id（F841）。

**P1① 跨进程保守策略（`invalidate` 窗口与实例隔离）**：
- 在途注册表于 **T1 之前**登记（消除「T1 提交→登记」窗口内的重复
  外发竞态；T1 失败/冲突回滚时移除）；并发重复编号在入口诚实拒绝；
- turn 内新增 `claim_instance`（服务实例 UUID）与 `claim_hash`（资格
  版本指纹）所有权/审计标记；
- **保守清扫策略**：仅「claim_instance == 本实例 且 不在注册表」的
  processing turn 如实置 failed（本实例已明确结束未写回）；**其他实例/
  未知归属一律保留 processing 原样**——不跨进程推断、不自动置败、
  不自动重试、不自动外发；同编号再到达诚实阻断（「结果未确定」）；
  两个实例并发用例 + 本实例死操作清扫用例覆盖；
- 开放项（如实）：可靠的跨进程所有权与清场机制建立前，崩溃/其他实例
  的 processing turn 保持 processing/unknown 原样可追踪。

**P1② _finalize 诚实返回**：返回 True 仅当实际写入并提交成功；
_TurnGone/行删除（mutate None）/会话失效分别返回 None/False/False——
begin 一律映射 **unresolved**（不返回答案、不谎报成功）；新增行删除
在途用例（DELETE 后写回 → unresolved + 读取 not_found）。

**P1③ 资格漂移 fail-closed**：T1 内基于**最新行数据 + 最新账户
statuses**（独立只读连接读已提交快照，RESERVED 锁不阻塞读者）全量重走
资格（`_resolve_item` 同一函数）；漂移 → conflict、responder 不调用、
turn 回滚不落档（statuses 漂移注入用例确定性覆盖）；responder 上下文
一律取自 T1 后最新提交数据，`claim_hash` 绑定资格版本。

**附带项**：
- 超长问题**直接拒绝**（不截断；边界长度不截断用例）；
- 补写草稿/`skip_status_gate` 进入 responder 上下文（对齐共享
  llm_ask 参数；测试断言）；
- 无效/空/超长 answer 不得以成功落档（通用文案「回答内容无效，请
  重试」；answer 序列化长度上限 8000；raw_text ≤8000）；
- **措辞修正**：删除「本服务自身零网络」类绝对化表述——服务代码路径
  不含网络调用，但 responder 为任意 callable（可联网与否由注入方
  负责）；测试不再断言「技术禁网」，改为库级断言（无账本行/任务行）
  与调用计数；
- 预检与 T1 之间的处理：预检仅快速失败（UX 口径），T1 全量重走为权威。

## 请 Codex 复跑（第五版）

1. `python -X utf8 -m pytest -q tests/test_owned_ask_service.py`
   + ruff + pyright（0 基线）；预期 **21 passed**；
2. 重点复核：漂移注入用例（`_load_statuses` 第一次空/第二次 disputed）
   是否真证 T1 重走资格；两实例用例的保守保留与诚实阻断；行删除用例
   的 unresolved；finally 注册表释放的完备性（含 replayed 路径——本版
   修复的泄漏）；
3. 已知风险点：statuses 二读依赖「RESERVED 锁不阻塞读者」（SQLite 回滚
   日志语义）；阻塞桩在 CI 慢机上的 10s 超时余量。

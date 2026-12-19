# 开发后交接：M2 问答专属持久 attempt/调用账本（仅本地实验地基）

> **第四版（表述修正 + 跨进程专项测试，2026-11-16）**：修正账本
> 「无合同内容」的**绝对表述**——准确口径：**仅无专用合同原文字段**；
> request_id/指纹等**值必须由可信上游约束，尚不能保证不含敏感信息**
> （模块/迁移注释/测试/本文档四处同步）。新增**真实双进程竞争专项
> 测试**（同库两独立解释器进程抢同一 request_id，无网络）：恰一次
> reserved、其余 inflight、库内 pending 恰一行。预期复测 **20 passed**
> + Ruff/Pyright 0（未经实跑）。未验证边界见文末开放项。

> **第三版（实测失败+复核修复，2026-11-16）**：独立审核实测发现
> 迁移测试 **1 failed**（`account_review_migration.py` 的 `_ask_marker`
> 用字符串键读取，但 `_open()` 未设 row_factory（默认 tuple）→ 索引
> 安全修复）；Codex 因明确失败**主动中止整组——勿称重跑全绿**。
> 本版修复：① marker 检查改索引取列（沿源库其余检查同一口径）；②
> 迁移 target 按**目录发布**语义修正测试（按真实 ``_DATABASE_FILENAME``
> 打开 + summary 契约断言）；③ 保全测试弃用裸 DELETE（foreign_keys=OFF
> 证明力不足），改走 **OwnedReviewStore 真实 TTL 清理路径**
> （owned.get 命中过期 → _remove_expired）+ 新增**列集固定断言**
> （不扩大保留合同内容，用户隐私）；④ Pyright tests 2 错误精准豁免
> （call-arg/arg-type 负向测试）；⑤ 语义澄清：ttl 本层无法强制同源
> ——真实接线必须用同源 ReviewStore.ttl_seconds 并验证一致，模块头
> **显著标记不得真实外发**；存储声明修正——request_id/指纹调用方可
> 携原文，**不能声称绝不存合同内容**，生产接线须服务端随机 ID +
> 服务端摘要。预期复测 **19 passed** + Ruff/Pyright 0（未经实跑）。
> 第二版及首测档案保留。

> **第二版（接线阻断六项修复，2026-11-16）**：首测 **15 passed
> 111.32s + Ruff/Pyright 0**；双独立审核发现 6 项正式接线阻断，全部
> 修复（见「六项阻断修复」节）：① 指纹绑定覆盖全部历史（failed 换
> 指纹 → conflict）；② ttl_seconds 必填显式同源（禁默认 0 绕过过期）；
> ③ 账本**去除 reviews 外键**——合同 TTL 删除后无合同内容账本证据
> 安全保留（不假装持久、不擅自删历史）；④ 两表登记
> migration_inspection/_ACCOUNT_TABLES + 参考脚本 + 成对/标记校验 +
> 真实迁移保留/损坏拒绝测试；⑤ ``real_outbound_permitted`` 更名
> ``outbound_budget_configured`` 并明示**不授权真实调用**；⑥ 维护参数
> 拒绝 NaN/inf，收口公平窗口**明示未完成、不得上线**。预期复测
> **19 passed** + Ruff/Pyright 0（未经实跑）。首测档案保留。

日期：2026-11-16　基线：`87e4573`　执行：Claude Code　测试执行：Codex
（本会话不运行命令——以下为代码层描述，**未经实跑**）

## 表述修正 + 跨进程专项测试（第四版）

1. **绝对表述修正（四处同步）**：模块 docstring「证据保全」段、
   ``migration_inspection`` 注释、保全测试 docstring/断言、本文档
   第二版节——统一改为准确口径：账本**仅无专用合同原文字段**；
   request_id/指纹等**值由调用方传入，必须由可信上游约束，尚不能
   保证不含敏感信息**（生产接线：服务端生成随机 ID + 服务端摘要）。
2. **真实双进程竞争专项测试**
   ``test_two_real_processes_no_duplicate_pending``（无网络、无模型）：
   同一账户库、两个**独立解释器进程**（``-I -B`` 隔离 + sys.path 注入，
   独立连接/独立内存域）经共同起跑时刻竞争同一 request_id——恰一次
   ``reserved``、其余 ``inflight``、库内 pending 恰一行。跨进程不重复
   预留的保证 = BEGIN IMMEDIATE 串行化 + pending 唯一部分索引（线程
   测试无法证明进程边界，本测试补上）。

## 实测失败与语义澄清修复（第三版）

1. **迁移 marker 检查 tuple 缺陷（实测 1 failed 根因）**：`_open()`
   不设 row_factory → `_ask_marker["attempts_sql"]` 字符串键访问崩溃；
   改按索引取列（与源库其余检查同一口径，附注释防回归）。
2. **迁移 target 目录契约**：`_publish_directory` 发布的是**目录**；
   测试按 `summary["database_filename"]` → `target/<目录>/<文件>` 两级
   真实路径打开，并断言目录/文件存在与 summary 契约。
3. **保全测试改走真实清理路径**：裸 `DELETE FROM reviews` 在
   foreign_keys=OFF 下证明力不足——改为回拨 created_at 后经
   `OwnedReviewStore.get` 命中过期触发 `_remove_expired`（production
   口径）删除合同，再断言在途/已结算账本行保留；新增 `PRAGMA
   table_info` **列集固定断言**——账本列集为纯元数据，不扩大保留
   合同内容（用户隐私边界写进测试）。
4. **Pyright tests 2 错误**：故意缺参/错误类型的负向测试加精准豁免
   （`# type: ignore[call-arg]` / `[arg-type]`，仅两行）。
5. **TTL 同源语义（如实）**：`ttl_seconds` 必填但**本层无法阻止调用方
   传 0 或不同值**——模块头与 init 注释显著声明：真实接线必须使用与
   OwnedReviewStore 同源的 ``ReviewStore.ttl_seconds`` 并在接线层验证
   一致；模块头**显著标记「不得真实外发」**（无网络能力 + 预算默认
   拒绝 + 未知收口/预算扣减/坏时间公平未完成）。
6. **存储声明修正（如实）**：账本不设提示词/回答列，但 request_id/
   指纹由调用方提供、可携带任意字符串——**撤回「绝不存合同内容」的
   说法**；生产接线必须服务端生成随机 request_id、指纹固定为服务端
   计算的摘要（reserve docstring 同步声明）。

## 六项阻断修复（第二版）

1. **指纹绑定覆盖全部历史（①）**：reserve 对同 (review_id,
   request_id) 的**所有**旧行先比对指纹——任何结局（含 failed）指纹
   不一致 → conflict；failed 同指纹仍可主动重试。测试
   ``test_reserve_fingerprint_binding_covers_failed_history``。
2. **TTL 必须显式同源（②）**：``ttl_seconds`` 改为**必填**关键字参数
   （无默认——缺参 TypeError；负数/NaN/inf/非数 RuntimeError），必须
   传入与 OwnedReviewStore 同源的过期口径值；0 = 显式声明不限。
   测试 ``test_ttl_seconds_must_be_explicit_and_finite``（过期测试
   首版已有：回拨 25h → not_found）。
3. **证据保全（③）**：attempts 表**去除 reviews 外键**（改为普通列 +
   (review_id, request_id) 普通索引）——合同 TTL 删除（隐私目标）时
   账本行**安全保留**（编号/指纹/结局/用量；**仅无专用合同原文字段**，
   字段值须可信上游约束），review_id 降级为历史引用；结算/读取对已删
   合同如实 not_found；维护收口仍可进行；owner 外键保留（当前无用户
   删除路径；未来引入须同步设计账本处置）。测试
   ``test_contract_deletion_preserves_content_free_ledger``
   （在途+已结算清理边界：**不删历史**、删合同不删证据）。
4. **迁移登记（④）**：两表进入 ``migration_inspection._ACCOUNT_TABLES``
   + 检查报告如实输出账本行数/在途数；``account_review_migration``
   参考脚本经新助手 ``OwnedAskAttempts.create_reference_objects(conn)``
   创建逐字同源结构（参考账户库无 reviews 表，运行时完整校验不适用）；
   ``create_migrated_copy`` 新增成对/标记校验（表/标记恰缺其一、标记
   行缺失、标记与当前结构不一致 → 拒绝迁移）。测试
   ``test_real_migration_preserves_attempts_and_rejects_corruption``：
   真实迁移完整保留 pending/unknown/结算行（工具哈希核对）+ 标记篡改/
   引用违例两种部分损坏拒绝。
5. **授权语义澄清（⑤）**：``real_outbound_permitted`` 更名
   ``outbound_budget_configured``——只表示「已显式配置非零额度」，
   **不授权任何真实调用**（扣减/校验/网络层归未来接线；本模块无网络
   能力）；docstring 明示指纹当前无可信上游绑定、不构成授权或预算
   证明；模块头不再出现任何「允许外发」表述。
6. **维护参数与公平（⑥）**：reconcile 的 ``older_than``/``now`` 拒绝
   NaN/inf（``math.isfinite``）；docstring 与模块头**明示**：收口公平
   窗口（坏记录损伤优先/持续积压公平）未完成，**本工具不得上线**，
   仅限本地实验。

## 交付内容（2 新文件；零路由、零网络/模型调用、零旧共享库触达）

1. **`app/services/owned_ask_attempts.py`**：`OwnedAskAttempts` 账本 +
   `OwnedAskLedgerError` + 预算默认拒绝闸。要点：
   - **零新共享依赖**：表建在 ``ACCOUNT_DB_PATH``（账户库），经
     ``AccountStore._connect`` + BEGIN IMMEDIATE，与既有 owned 模块同
     事务域；STORE_DB_PATH 旧共享库零触达；账本**不存问题原文/回答/
     凭据/供应商错误正文**（只存元数据）；
   - **原子绑定**：reserve 一次事务内 session 验证 → review
     存在+归属+行内 id+TTL 重验 → 同 (review_id, request_id) 先查后
     插 → pending 行含 owner/session_hash/request_id/**内容指纹**
     （调用方传入，形态校验 ``[A-Za-z0-9_-]{8,128}``——未来由问答服务
     供 claim_hash 类指纹，零循环依赖）；随机 ``secrets.token_urlsafe(32)``
     attempt secret **仅存 sha256 哈希**，明文只在预留返回值出现一次；
   - **并发不重复预留**：BEGIN IMMEDIATE 串行化 + 先查后插 +
     ``UNIQUE INDEX ... WHERE outcome='pending'`` 部分唯一索引兜底
     （IntegrityError → conflict）；同请求同指纹并发第二到达者得
     ``inflight``（不返回 secret）；
   - **unknown 双通道，禁止自动重发**：``mark_unknown``（持有者声明
     超时/异常后 fate 不明）与 ``reconcile``（维护收口，阈值 ≥600s
     且须大于最长可能发送时长；坏时间行 typeof/±9e307 一并入选——沿
     OwnedLLMLedger 教训）；unknown 旧行使新预留 **conflict**（诚实
     阻断）；``success`` 旧行 conflict；``failed`` 旧行保留审计、允许
     用户主动新预留（用户主动重试≠自动重发）；
   - **结算严格受限**：仅 ``pending`` → ``success|failed`` 两个终点；
     仅持有 secret（hmac 比对）+ 同 session_hash 者可结算；撤权/换
     会话/TTL 过期 → 拒绝且**行保持 pending** 留待收口——不推断发送
     是否发生（语义对齐 owned_llm_attempts 的 pending/unknown 口径）；
     用量字段与 OwnedLLMLedger 同限（int 0..1e8）；
   - **成对 marker fail-closed**：``owned_ask_schema_markers`` 标记行
     存 attempts DDL 与唯一索引 DDL——表/标记任一半缺失、DDL 或标记
     内容被篡改、列集不符、索引缺失、``foreign_key_check`` 违例 →
     init RuntimeError（``data_integrity_check=False`` 仅为维护恢复
     通道，结构校验不放宽）；**两者皆无 = 旧库/全新库 → 成对创建**
     （升级路径，幂等）；
   - **预算默认拒绝闸**：``OWNED_ASK_OUTBOUND_BUDGET`` 未设置 → 0、
     ``real_outbound_permitted()=False``（**默认不得真实外发**）；非法
     配置（空串/非整数/负数）→ RuntimeError fail-fast（沿
     ``MAX_ASK_EVIDENCE_ENTRIES`` 先例）；**额度策略由用户决定，本块
     不做决策、不触发外发、不构成授权暗示**。
2. **`tests/test_owned_ask_attempts.py`（12 用例）**：合成临时库——
   - 原子绑定 + secret 仅存哈希（64 hex、≠明文）+ 同请求重复 reserve
     得 inflight；
   - 指纹不一致 conflict / 指纹形态 invalid；success/unknown 旧行
     conflict、failed 旧行审计保留 + 主动重试新预留；
   - **真线程屏障并发**同请求恰一次 reserved + 其余 inflight + 库内
     pending 恰一行；
   - 结算严格性（invalid 终点/重复结算 conflict/用量落库）；错
     secret → unauthorized 且行保持 pending；跨 owner → not_found
     （不泄露存在性）；
   - 撤权（logout）后结算被拒 → pending 留存；TTL 过期（回拨 25h）
     → not_found；
   - mark_unknown 严格性（已收口/已结算/错凭证均拒）；reconcile（回
     拨 created_at 定向过期、阈值/limit 校验、新鲜行不受影响、已收口
     行不可再动）；崩溃 secret 丢失 → 收口 unknown → 同请求再预留
     conflict（无自动重发路径）+ unknown 无用量；
   - 结构完整性四连：标记行缺失/标记篡改/列集篡改/索引缺失/FK 违例
     → fail-closed；``data_integrity_check=False`` 维护通道可进入；
     全删重建（旧库形态边界）；旧库升级 + 二次 init 幂等；
   - 预算默认拒绝（未配置/0/7/四种非法配置）；审计视图（无 secret
     明文或哈希泄漏、limit 校验）。

## 设计取舍与如实边界

- **不伪造旧任务/不改审查状态**：done 合同问答不走
  ``owned_review_jobs``（authorize_outbound 要求 processing+lease）；
  本账本是独立专属链，冻结 reviews 数据；
- **全删边界（不可消除）**：有权者把表与标记一起删除 → 库退化为
  「旧库」形态被成对重建——系统无法区分「被有权者删除」与「从未
  存在」；审计连续性不对抗库所有者（模块 docstring 与测试
  ``test_struct_missing_or_tampered_fail_closed`` 末段均固化该口径）；
- **reconcile 不做公平窗口**：与 OwnedLLM_ledger 的三路公平不同，本
  账本收口按 created_at 全序 + limit（如实声明：实验范围无公平诉求，
  语义只有 unknown 一种、无饿死损害面）；
- **同 session 才可结算是有意收紧**：换会话视为撤权变体 → 拒结算 →
  unknown；代价是用户重登录后旧 attempt 无法结算（如实、宁严勿宽）。

## 开放项（需用户明确授权/另开块）

- 预算策略本体（额度多少、按什么周期清零）——须用户显式配置
  ``OWNED_ASK_OUTBOUND_BUDGET`` 之外的真实策略设计；
- 真实外发接线（transport/密钥口径/route 层）——本账本只是地基；
- 与 ``owned_ask_service`` 的指纹供给对接（claim_hash → reserve，
  可信上游绑定）；
- **reconcile 公平窗口未完成**（明示不得上线）；
- **request_id/指纹值的可信上游约束未实现**——当前调用方可传任意
  字符串，账本层不能保证不含敏感信息（须未来接线层强制服务端生成）；
- **迁移工具不支持账户模式统一库**（account==review 同文件被
  samefile 检查拒绝；统一库迁移属独立块——本次登记使账本两表进入
  参考结构与校验口径，为该块铺路）。

## 边界（如实）

本会话不运行命令（Codex 实跑）；未访问真实合同/密钥；未调模型/网络；
不提交推送部署；未改进度表；本块无任何真实外发行为或授权暗示。

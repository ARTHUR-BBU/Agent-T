# 开发前交接：M2 问答专属持久 attempt/调用账本（仅本地实验地基）

日期：2026-11-16　基线：`87e4573`　执行：Claude Code
（本会话不运行命令；只读勘察结论见对话记录与本文件）

## 范围裁定（boss 指令拆解）

- **做**：仅本地实验的**问答专属**持久 attempt/调用账本——同
  ``ACCOUNT_DB_PATH``、BEGIN IMMEDIATE 原子绑定
  owner/review/session/request_id+内容指纹；随机 attempt secret **仅存
  哈希**；并发同请求不重复预留；发送前仅模拟 pending；超时/崩溃/发送
  是否发生不明 → 持久 **unknown** 且**禁止自动重发**；撤权与 TTL 每次
  调用重验；完成/失败状态严格受限；成对 marker fail-closed；合成临时
  库全套测试（多连接并发/崩溃 unknown/撤权过期/重复冲突/结构缺失/旧库
  升级）。
- **不做**：默认**无路由、无网络/模型调用**、不写旧共享库
  （STORE_DB_PATH 旧库零触达）；账本不存问题原文/回答/凭据/供应商错误
  正文；**预算策略不做决策**——额度须用户显式配置，未配置默认**不得
  真实外发**；本块不触发外发、不暗示已授权。

## 只读勘察结论（实现依据，file:line 见对话记录）

1. ``authorize_outbound``（owned_review_jobs.py:146-155）要求 job
   running+lease+**review processing** → **done 合同不可复用也不可
   伪造**（改审查状态即破坏审查语义，禁止）；
2. ``owned_llm_attempts.job_id`` FK CASCADE 绑死任务表 → 账本行无法
   脱离任务存在 → **问答需要专属账本**；
3. ``_NODES`` 已含 ``"ask"``（owned_llm_ledger.py:23）——词汇预埋，
   授权链不通；unknown/pending 语义（pending=授权尝试非已发送证明、
   reconcile 不推断是否发送）为本块的**语义蓝本**；
4. 账本收口经验直接沿用：坏时间行显式识别（typeof/±9e307）、
   SAVEPOINT 隔离教训、结构 DDL 精确比对 + ``foreign_key_check`` +
   ``data_integrity_check`` 维护通道（owned_review_jobs.py:72-97）；
5. 预算现状：仅合同级补写预算（remediation_budget.py:16-17），**账号
   级机制不存在**——本块只留默认拒绝闸（未配置=0=不得外发），不做
   策略决定。

## 设计（要点）

- 表 ``owned_ask_attempts``（reviews/account_users FK CASCADE）+
  **成对 marker** ``owned_ask_schema_markers``（存 attempts DDL 与
  pending 唯一索引 DDL）：任一半缺失/篡改 → init RuntimeError
  fail-closed；两者皆无 = 旧库/全新库 → 成对创建（升级路径）；
  ``UNIQUE INDEX ... WHERE outcome='pending'`` 防同请求重复在途
  （纵深防御，主保障是 BEGIN IMMEDIATE 串行化 + 先查后插）；
- outcome 白名单：pending/success/failed/unknown（**无 auto-retry
  状态**）；仅 pending 可结算、仅持有 secret 者可结算、同 session
  才可结算（撤权/换会话 → 拒绝 → pending 留存 → reconcile 收口
  unknown）；``mark_unknown``（持有者声明）与 ``reconcile``
  （维护收口，阈值 ≥600s 且须大于最长可能发送时长；坏时间行一并
  入选）两条 unknown 通道，均**不推断发送是否发生**；
- ``failed`` 旧行保留（审计），允许用户新预留（用户主动重试≠自动
  重发）；``success``/``unknown`` 旧行 → reserve conflict（与 ask
  服务「诚实阻断」同口径）；
- 指纹由调用方传入（问答服务未来供其 claim_hash 类指纹），账本只
  校验形态（``[A-Za-z0-9_-]{8,128}``），**不依赖 owned_ask_service
  （零循环依赖）**；
- **如实边界（不可消除）**：有权者把表与标记一起删除 → 库退化为
  「旧库」形态被重新创建——系统无法区分「被有权者删除」与「从未
  存在」；审计连续性不对抗库所有者（docstring 与开发后交接均声明）。

## 交付物（计划）

1. ``app/services/owned_ask_attempts.py``：``OwnedAskAttempts``
   （reserve/settle/mark_unknown/reconcile/get_attempts）+
   ``OwnedAskLedgerError`` + 预算默认拒绝闸
   （``configured_ask_outbound_budget``/``real_outbound_permitted``，
   env ``OWNED_ASK_OUTBOUND_BUDGET``，未设置=0=禁止；非法 fail-fast）；
2. ``tests/test_owned_ask_attempts.py``：合成临时库全路径
   （并发预留/结算严格性/错 secret/撤权/过期/崩溃 unknown/重复冲突/
   结构缺失篡改/旧库升级/预算默认拒绝/owner 隔离审计）；
3. 本文件 + 开发后交接。

## 边界（如实）

不运行命令（Codex 实跑）；不访问真实合同/密钥；不调模型/网络；
不提交推送部署；未改进度表；本块无任何真实外发行为或授权暗示。

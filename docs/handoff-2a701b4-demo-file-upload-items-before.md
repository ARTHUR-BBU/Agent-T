# 开发前交接：M0 演示文件上传分支 + #items 审查条目具体标记（合法确定合成响应）

日期：2026-11-17　基线：`2a701b4`　执行：Claude Code

## 任务（boss 指令要点）

基于现有隔离浏览器演示测试补**真实文件上传分支**（内存/临时虚构合同）；
用**合法确定的合成响应**验证审查条目 `#items` 中可见的具体标记；保留既
有进程内模型替身、有效 CSRF/跨账户 404；绝不真实外发或用真实合同。先查
现有 mock 格式与测试复用；若无法安全保证替身则只诊断并报告，不制造通过。

## 核对结论（现有 mock 格式与复用面）

| 现状 | 结论 |
|---|---|
| 替身格式 | `tests/test_local_demo_main_path_e2e.py` 的 `_FAKE_RESPONDER_WRAPPER`：`owned_llm_transport.httpx.Client` 进程内替换 + 合成密钥 + 命中计数文件；当前合成响应 `{}`（评分卡解析失败→重试→不可用） |
| `#items` 数据源 | `owned_workspace.js` 渲染 `/local-accounts/contracts/{id}` 的 `items`（`name/status/note/quote`；状态字面量 通过/需关注/未找到/本类不适用，`app/services/checklist.py:24-27`）——**纯规则执行产物**；模型只产 scorecard（`model_review.py` "Never mutates rule item statuses"） |
| 合法响应判据 | `scorecard.parse_model_payload`（scorecard 键+形状）→ `check_forbidden`（禁语即重试/降级）→ `postprocess`（代码强制扣分下限/封顶）→ `naming_complete`（评语须点名全部非通过项，漏则降级） |
| 文件上传分支 | 上传端点已支持 multipart `file`（`routes_local_owned_upload.py`，后缀白名单含 `.txt`）；UI `#file` input；**无 E2E 覆盖**（历史 handoff 如实挂账项） |

## 设计（最小，确定性优先）

1. **确定性虚构合同**（临时 `.txt` 文件，合成数据）：逐条对齐
   `config/checklist_procurement.yaml` 规则——12 项中 11 项确定性「通过」
   （法定代表人/型号/交付期限：…十日内完成交付/违约金/保密义务/知识产权/
   仲裁/可以解除/验收标准/适用中华人民共和国法律/法定代表人：张演示（盖章）），
   1 项确定性「需关注」：`payment` 首位 hardline 规则 `背靠背`（法释
   〔2024〕11号 note 原文），刻意避开其余全部 need_attention 触发词与豁免词。
2. **合法确定合成响应**：替身响应升级为**合法评分卡 JSON**（summary 点名
   「价款与支付」满足 naming_complete；无禁语；分段分值交由代码强制口径）
   ——预期确定性输出：scorecard available=true、total=89（C 段扣分下限
   8 分 + 任一需关注 89 封顶，caps_applied 点名【价款与支付】）；质量/异
   议层对同一载荷软降级（不影响 done/规则条目，如实记边界）。
3. **新用例**（文件上传分支）：`set_input_files("#file")` → 当次
   `/contracts/upload` expect_response → 详情轮询完成 → **详情标题=上传
   文件名**（区别粘贴分支的服务端命名）→ `#items` DOM 可见标记断言
   （价款与支付行=需关注+法释〔2024〕11号+背靠背；违约责任行=通过；12 行）
   + API 同源核对（items/scorecard）+ 替身命中计数**上传前后严格增加**
   （计数文件为 module 级——仅 ≥1 会沿用量，独立复核口径）+ 账本全部
   success（含 model_review）+ 管理员带令牌跨账户详情精确 404（沿既有
   口径）。保留原粘贴链路用例与全部既有断言。
4. **边界**：合成结果不是真实 AI；无网络隔离声明；文件分支仅 `.txt`
   （pdf/docx 解析不在本块）；M0 清单不划掉。

## 验证计划

模块三用例（主路径+粘贴上传+文件上传）+ 四演示专项合并回归；ruff /
pyright / git diff --check。不部署推送提交，交 Codex 审核。

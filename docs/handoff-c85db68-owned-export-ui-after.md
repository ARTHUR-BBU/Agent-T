# 开发后交接：M2 续块——owned 工作台报告下载（Codex UI 双审 · 最终版）

日期：2026-11-16　基线：`c85db68`　执行：Claude Code　实测/双审/终审：Codex

## ✅ 最终实测（Codex 真实执行，如实口径）

- **`tests/test_owned_workspace_e2e.py` 12 passed in 58.49s**；
- **node --check、Ruff、Pyright 均 0**；
- **独立安全终审：未发现新的确定性阻断**。

## ✅ 已验证能力（实证口径）

1. **仅本人导出 + 管理员不得越权**（历史 API 块 33 用例 + 本块 UI 复验）；
2. **竞态纪律（`invalidateExport` + AbortController + 快照复核）**：
   - 切合同/登出/新审查 → 旧操作锁立即释放、旧「正在生成」提示清除、
     新合同按钮立即可用、立即可导出；
   - **正文挂起屏障（实例方法覆写）**：A/B 双请求分别等待 app **真实
     调用** `res.arrayBuffer()`/`res.json()` 的精确信号（`__entered`）——
     非 ReadableStream pull 近似；释放 A 后 B 仍锁、双击不增请求、旧
     finally 不解新锁、最后释放 B 才下载（单 Blob URL）；
   - 迟到正文/迟到 401 无副作用丢弃：不下载、不建 URL、不清新会话、
     不落旧提示；
3. **内容与安全**：下载文件以 python-docx 解析——含本人唯一哨兵与
   文件名、不含他人/第二份合同哨兵；DOCX 媒体类型 + PK 魔数双校验
   （杜绝 HTML/JSON 误存）；非法 RFC5987 文件名 → 兜底安全文件名；
   Blob URL 三处收口释放（新导出/清场/下载后定时器），间谍断言；
   CSRF/owner 过滤/no-store/旧共享路由封闭全程未弱化；
4. **撤权/会话失效**：停用账户后点导出 → 401 → 「会话已失效，请重新
   登录。」+ 回登录表单；他人数据（文件名/哨兵/行 id）不可见。

## ⚠️ 如实边界（终审确认，不超前宣称）

- **受控 Promise 只证明「迟到响应被丢弃」的客户端纪律，不能单独证明
  真实网络层的 Abort 已成功**（受控路径不经过真实 socket 中止；真实
  abort 行为属浏览器实现，本套测试未直接观测）；
- **真实完整账户隔离未验**：本块实测基于种子合成的双/三账户临时库，
  与生产账户体系的完整隔离性（跨库、迁移、并发账户规模）未在本块
  验证；
- **全量回归未跑**：本块实测范围为 owned 工作台 E2E 12 用例（及历史
  API 块），全套测试与正式完整回归未执行；
- **正式上线未验**：未接发布凭据、未产正式成绩、未部署；
- UI 仅接入**导出**：问答、修改建议仍未接入账户模式（公告原文保留）；
- 账户模式导出**暂不含修订历史章节**（fail-closed 缺省并明示）；
- 进度表（`docs/local-delivery-plan-20261115.md`）待真实验收，未改。

## 历史失败档案（如实保留）

| 轮次 | 结果 | 根因 |
|---|---|---|
| UI 首测 | 1 passed / 4 failed | `RULE_EXECUTION_DB_TRIAL=1` 使 /api/categories 走库内规则版本，种子库无基线 → 503 |
| 二轮复测 | 9 passed / 3 failed | 撤权用例永久停用 alice，正文挂起用例复用 alice 预登录必 401（换独立账户 dana 修复） |
| 三审修正 | — | ReadableStream 预 pull 不能证明 UI 真调 arrayBuffer/json → 改实例方法覆写精确信号 |
| **最终** | **12 passed in 58.49s** | node/ruff/pyright 0；安全终审无新确定性阻断 |

（更早：owned 导出 API 块历史 17 failed / 25 passed-2 failed / 31
passed-1 failed，见 `docs/handoff-5bcd31e-owned-export-after.md`。）

## 交付总账（本 UI 块）

- `app/static/owned_workspace.html`：详情区导出入口 + 公告「导出」移出
  未接入清单（其余功能原文保留）；
- `app/static/owned_workspace.js`：`exportReport()`（会话快照+epoch+
  selection+review+操作序号五重捕获、每次 await 后复核、AbortController、
  DOCX+PK 双校验、安全文件名、Blob URL 三收口、在途双守卫禁重复）+
  `invalidateExport()` 三入口（登出/切合同/新审查：序号失效+abort+解锁+
  清提示）+ finally 只清自己的锁并按当前状态恢复按钮；
- `tests/test_owned_workspace_e2e.py`：12 用例（真实账户模式 uvicorn
  子进程 + 启动前种子〔含试验规则基线官方初始化〕+ 环境白名单〔非沙箱
  如实口径〕+ 结构化诊断〔console error 源位置/非 2xx URL/uvicorn 日志
  尾〕+ python-docx 内容哨兵 + 受控方法覆写屏障）。

## 边界（如实）

全程合成临时数据，不访问真实合同/密钥/网络；loopback 与环境白名单仅
卫生措施、**非网络/文件系统沙箱**；后续接线（页面之外的入口）、全量
回归、正式发布均须另开新块过审；本文件为最终交接。

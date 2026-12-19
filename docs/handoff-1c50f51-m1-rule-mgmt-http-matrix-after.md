# 开发后交接：M1 规则管理 HTTP 权限与发布边界矩阵完成

> **复核轮二（独立复核假阳性一项，2026-11-17）**：
> **受限会话循环仅断 403 会与角色位 403 混淆**——成立：管理员端点
> （initialize/review/publish/rollback/release-history/initializable-
> categories）即使临时密码门禁失效，普通角色 403 仍绿。处置：**先探
> 针核实全部 12 端点真实响应**（9 个非发布端点 detail=「请先修改临时
> 密码」；发布域 3 端点在试验开启+enabled 置位下同 detail——探针如实
> 记录 trial 关闭时为 404「规则发布试验未开启」），再收紧为逐端点断言
> `detail == "请先修改临时密码"`，**未放宽为任意 403**。
> 复核后实测：矩阵专项 **4 passed（29.94s）**；ruff/pyright/git diff
> --check 0。

> **复核轮（并行独立审核两项，2026-11-17）**：
> ①**撤权/受限会话覆盖面**——成立：原仅 6+4 端点却未限定表述。已补齐
> 为**全部 12 端点**会话维度（versions/candidates 列表/详情/validations
> /validate/review/submit/initialize/initializable-categories/publish/
> rollback/release-history——发布域三端点在试验开启+enabled 置位下测，
> 避免 404 掩盖会话层语义）：停用全 401、受限全 403；覆盖声明与实现
> 对齐；
> ②**自审具名落账**——成立：原仅断言 200/approve。已补：响应
> `reviewer_id==admin_id` + `self_review is True`；DB
> `rule_candidate_reviews` 行 `(reviewer_id, self_review)==(admin_id,1)`
> ；详情 API 回读同断言。审计口径如实：review 域**无独立
> account_audit 写入**——具名落账即 review 行本身（已断言），不存在
> 的审计记录不假称已核。
> 复核后实测：矩阵专项 **4 passed（28.65s）**；合并既有规则面 **8
> passed（54.79s）** 零回归；ruff/pyright/git diff --check 0。

日期：2026-11-17　基线：`1c50f51`　执行：Claude Code（全部实跑）

## 交付内容（`tests/test_m1_rule_mgmt_http_matrix.py`，4 用例）

1. **普通账户管理/发布域负向矩阵**：initialize / initializable-categ
   ories / review / publish / rollback / release-history 全 403（有效
   CSRF——排除令牌缺失假拒绝）；**发布试验关闭 → 404**（先证再开试验
   测角色位，开发中修正：trial 关闭时断 403 是错的）；管理员
   release-history 200 正控（403 来自角色而非端点缺失）；CSRF 缺失
   写端点 403（管理员会话同样要求）；
2. **撤权/受限会话 × rules 端点**（复核①补齐为**全部 12 端点**会话维
   度）：停用普通用户 → 12 端点全 401；停用第二管理员（避开最后管理
   员保护）→ 发布域 401；临时密码受限会话（独立第三用户——开发中修
   正：停用账户无法重登录取受限会话）→ 12 端点全 403「请先修改临时
   密码」；
3. **管理员自审正控 + 发布不变式**（用户已授权自审；复核②补具名落账
   断言）：管理员提交自己候选（绑定本人）→ 自测通过 → **自审 approve
   ** → 响应/DB 行/详情三处具名（reviewer_id=本人 + self_review）；发
   布
   伪造 full_result_id（**完整回归结果表当前无生产者**——模块如实声
   明，发布事实性关闭）→ **422「完整回归」**，且 **DB 直查状态不变
   式**：rule_release_events 零行、rule_active_versions 代次仍 1、
   rule_versions 仅基线一行、versions API generation=1——**不误报发
   布成功**实证；
4. **提交者本人正控 + 跨户拒绝**：甲提交→列表含己方→详情待测试→自
   测 200 passed；乙列表不含/详情 403；管理员列表可见全量（分域正控）。

**应用代码零改动**：四组矩阵全部按既有闸预期通过——如实报告：本轮盘
点未发现规则管理 HTTP 面的真实权限缺陷（发布/回滚/历史=五开关+管理员
双闸；审核服务层 admin=True；初始化 admin=True；候选按提交者分域）。

## 开发中修正（如实）

① 发布域试验关闭时状态码是 404 非 403——断言分层改为「trial 关闭
404 → trial 开启+enabled 置位 403」；② 受限会话行不能用已停用用户
（停用账户无法重登录）——改独立第三用户 mcarol；③ 开发进程内无法满
足 `enabled()` 的导入期 env 读取——沿 `test_local_rule_release_api.py`
既有 monkeypatch 模式并在 docstring 如实标注。

## 实测结果（Claude 实跑，合成隔离临时库，金标离线替身，无真实模型/外发）

| 命令 | 退出码 | 结果 |
|---|---|---|
| `pytest tests/test_m1_rule_mgmt_http_matrix.py -v`（首轮） | **0** | **4 passed（37.57s）**（首跑 2 failed 为上述①②修正点） |
| 矩阵专项（复核轮后） | **0** | **4 passed（28.65s）** |
| 矩阵专项（复核轮二后） | **0** | **4 passed（29.94s）**（detail 精确断言生效） |
| + 既有规则面专项（复核轮后合并） | **0** | **8 passed（54.79s）** 零回归 |
| + 既有规则面专项 + M2 矩阵（首轮） | **0** | 合并 **13 passed（83.22s）** 零回归 |
| `ruff check app tests` / `pyright`（新文件） / `git diff --check` | **0 / 0 / 0** | 全过（含复核轮后复跑） |

## 边界（如实）

- 本矩阵覆盖 rules 端点的**权限/撤权/受限/发布边界**维度；发布**成功
  路径**（合成完整回归行→发布 200+幂等）由既有
  `test_local_rule_release_api.py` 覆盖，本矩阵不重复；
- 金标测试为 monkeypatch 替身（离线）——真实金标测试进程的运行行为由
  gold/回归专项覆盖，不在本矩阵；
- 「正式回归未完成」以「完整回归结果行缺失」实证——运行中回归任务的
  阻断语义（regression_block）由 rule_release/guard 专项覆盖；
- 回滚成功路径由既有专项覆盖（本矩阵含 user rollback 403 负例）；
- M1「规则管理本机闭环」整体验收不在本块宣布。

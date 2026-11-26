# Codex 全面只读审计归档（2026-11-26）

> 用途：留档。审计对象为提交 `384392e` 时的仓库；审计方 Codex（gpt-6.1-terra），只读，未运行任何测试。
> 审计方自报这是「按风险优先级的部分静态检查」，不是逐行全覆盖——未查范围以其自述为准，**不得据此推断为安全**。
> 每条结论都由 Hermes 对实物逐条核实后才采信，处置见 `launch-account-tunnel-20261126.md` 第七节；核实时的原始记录附在报告之后。

---

# 全面代码审计结论（Agent-T，HEAD 384392e）

## 一句话结论

**阻断上线。** 当前发现上传文档的压缩后大小有限制，但解析后的内存和计算量缺少相应边界；在 1.6G 服务器上，单份特殊构造的文档就可能影响整个服务。此外，**按 Docker 桥接网络加端口映射部署时，回环访问检查可能拒绝经 SSH 隧道来的正常请求**，需要按实际网络配置确认。

这次是**部分静态审计，不足以证明整个仓库安全**。尤其是所有路由的逐条越权核对、全部前端 HTML 拼接、规则并发边界及审查内核尚未完成逐行覆盖。因此，即使修复下列问题，也不能仅凭本报告直接放行。

## 阻断（上线前必须修或确认）

### B1｜文档解析缺少解压后资源上限

**位置：**[routes_local_owned_upload.py](/F:/合同审查agent/Agent-T/app/api/routes_local_owned_upload.py:123)、[extract.py](/F:/合同审查agent/Agent-T/app/services/extract.py:147)、[owned_review_precheck.py](/F:/合同审查agent/Agent-T/app/services/owned_review_precheck.py:121)

**证据【读代码核实】：**

```python
if total > 10 * 1024 * 1024:
    raise HTTPException(413, "文件超过 10MB 上限")
```

```python
doc = Document(io.BytesIO(raw))
```

```python
for page in reader.pages:
    t = page.extract_text() or ""
```

上传入口限制的是**原始上传字节**。DOCX 本身是压缩包，代码在交给 `python-docx` 前没有看到对解压总量、单个条目大小或压缩比的检查；PDF 解析也没有看到页数、解析后文本量或进程内存上限。预审阶段即会调用解析。

**影响【推断，未验证】：**小于 10MB 的高压缩比 DOCX 或复杂 PDF 仍可能在解析时消耗大量内存或 CPU，导致服务卡住或被系统杀死。已有并发槽位只能限制同时处理的数量，不能限制单个文件的峰值；实际触发门槛和峰值尚未测量。

**修法：**对 DOCX 在解析前检查压缩包条目及解压总量；对 PDF 和提取结果设定页数、文本量等业务上限。将解析放入可限制内存、CPU 和时间的隔离进程，并明确超限后的任务失败状态。

**核实方式：**修复后在与目标服务器相同的内存限制下，用正常文档、超高压缩比 DOCX、复杂 PDF 和并发上传分别验证：超限任务被拒绝或终止，其他用户仍可访问，任务不会被记为成功。

### B2｜Docker 网络与“容器内直连回环”可能不兼容

**位置：**[local_access.py](/F:/合同审查agent/Agent-T/app/api/local_access.py:10)、[main.py](/F:/合同审查agent/Agent-T/app/main.py:130)、[Dockerfile.server](/F:/合同审查agent/Agent-T/Dockerfile.server:35)

**证据【读代码核实】：**

```python
peer = ipaddress.ip_address(request.client.host if request.client else "")
...
if not peer.is_loopback:
    raise HTTPException(403, ...)
```

```dockerfile
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
```

账户模式中间件对请求调用 `require_loopback`，检查的是**应用看到的连接对端地址**，而不仅是宿主机端口是否绑定 `127.0.0.1`。

**影响【推断，未验证】：**若使用常见 Docker 桥接网络和宿主机端口映射，容器看到的对端地址可能是桥接网关而非回环地址，从而返回 403；具体取决于服务器的 Docker 网络及转发方式。SSH 隧道保证的是用户到宿主机的访问方式，不能单独证明容器看到的对端一定是回环地址。

**修法：**先确定实际部署网络。若确为桥接端口映射，应设计并审查适合该拓扑的可信入口和来源边界；不能简单删除回环检查或信任任意转发头。

**核实方式：**在实际 Docker 网络、`127.0.0.1` 端口绑定和 SSH 隧道配置下，检查登录、上传和规则接口的真实响应及应用看到的对端地址，同时验证非授权网络路径仍被拒绝。**本次未运行容器，不能断言当前部署一定失败。**

## 重要（建议上线后一周内修）

### I1｜LLM 非 JSON 回答会被包装为成功结果

**位置：**[llm_ask.py](/F:/合同审查agent/Agent-T/app/services/llm_ask.py:696)、[llm_ask.py](/F:/合同审查agent/Agent-T/app/services/llm_ask.py:477)

**证据【读代码核实】：**

```python
obj = json.loads(text)
if isinstance(obj, dict):
    return {k: _coerce_ask_field(obj.get(k, "")) for k in OUTPUT_FIELDS}
```

解析失败后，代码把原始输出放入“问题是啥”，调用方最终返回：

```python
return {
    "ok": True,
    "answer": parsed,
```

**影响：**不能说 LLM 输出“一律经过 `api/schemas.py` 的 Schema 校验”。该路径有字段强制转换、敏感表述清理和证据核验，但非 JSON 输出仍会进入成功响应。用户可能看见格式异常或不完整的回答，调用方也无法仅凭 `ok` 判断模型是否遵守输出格式。

**修法：**为该回答定义明确的成功、格式异常和降级状态；将结构校验结果传给调用方，避免把不可解析输出与结构合格输出混为一谈。

**核实方式：**构造非 JSON、字段缺失、错误类型和正常输出，分别检查接口状态、前端提示和证据标记。

## 一般

### G1｜规则回归文档与当前实现相矛盾

**位置：**[rule_full_regression_service.py](/F:/合同审查agent/Agent-T/app/services/rule_full_regression_service.py:14)、[rule_full_regression_service.py](/F:/合同审查agent/Agent-T/app/services/rule_full_regression_service.py:55)、[rule_release.py](/F:/合同审查agent/Agent-T/app/services/rule_release.py:243)

**证据【读代码核实】：**

```python
# 文档称：
_FULL_REGRESSION_TRUST_READY=False
```

但当前实际常量为：

```python
_FULL_REGRESSION_TRUST_READY = True
```

同一服务也存在向正式回归结果表写入的代码；`rule_release.py` 附近注释仍称该表没有生产者。

**影响：**维护者和审计员可能误判发布功能处于关闭状态，也可能误解现在依赖哪些前置验证。本次检查中就曾出现这种初步误判，随后已根据实际常量和写入代码纠正。

**修法：**同步模块说明和发布链注释，保留历史决策时明确标注日期及已失效状态。

**核实方式：**逐项对照当前常量、正式结果写入和发布读取条件，检查文档描述一致。

### G2｜新增前端测试存在短时间轮询窗口

**位置：**[test_owned_workspace_frontend.py](/F:/合同审查agent/Agent-T/tests/test_owned_workspace_frontend.py:108)

**证据【读代码核实】：**

```python
for _ in range(100):
    if held_probes:
        break
    page.locator("#login button").is_disabled()
    page.wait_for_timeout(10)
```

**影响【推断，未验证】：**该测试使用有限次数的短轮询，在极慢或繁忙环境下可能因时序而失败；本次未运行测试，不能断言它已经不稳定。测试的核心断言较具体：检查密码保留、实际登录请求体、成功后和登出后清空；广播测试也检查清空结果。

**修法：**优先使用与请求已被拦截直接关联的同步机制或明确超时等待，并保留当前请求体断言。

**核实方式：**在允许执行测试的后续阶段，重复运行并在慢速环境下检查稳定性。

## 建议

### S1｜固定镜像及构建工具，减少重建漂移

**位置：**[Dockerfile.server](/F:/合同审查agent/Agent-T/Dockerfile.server:8)

**证据【读代码核实】：**

```dockerfile
FROM python:3.12-slim
```

```dockerfile
apt-get install -y --no-install-recommends catdoc
```

```dockerfile
pip install ... --upgrade pip
```

**影响：**Python 依赖文件中的条目使用精确版本，但基础镜像标签、系统包和升级后的 pip 未固定到不可变版本；不同时间重建可能得到不同运行环境。

**修法：**固定基础镜像摘要，并制定系统包、pip 的版本与更新策略；构建产物记录依赖清单。

**核实方式：**分别重建并比较镜像摘要、系统包及 Python 依赖清单。

## 已查未见问题或未能确认

以下按任务书 13 项列示。**“抽查未见问题”不等于该项已完成全面审计。**

1. **认证与会话。**查了 [account_store.py](/F:/合同审查agent/Agent-T/app/services/account_store.py:35)、[routes_local_accounts.py](/F:/合同审查agent/Agent-T/app/api/routes_local_accounts.py:118)、[account_bootstrap.py](/F:/合同审查agent/Agent-T/app/services/account_bootstrap.py:14)。看到 scrypt、随机盐、常量时间比较、登录失败锁定及哈希并发槽位；令牌使用 `token_urlsafe(32)`，数据库保存令牌摘要；登出删除服务器会话，改密删除该用户会话。Cookie 为 HttpOnly、SameSite=Strict、`secure=False`，后者与所述 SSH 隧道内 HTTP 访问有关，**不能扩展成适用于公网 HTTP 的结论**。首位管理员入口是离线命令，建管理员时有事务及已有账户检查；未完成对所有初始化调用路径的穷举。

2. **授权与越权。**查了 [routes_local_accounts.py](/F:/合同审查agent/Agent-T/app/api/routes_local_accounts.py:93)、[routes_local_rule_management.py](/F:/合同审查agent/Agent-T/app/api/routes_local_rule_management.py:81)、[routes_local_owned_reviews.py](/F:/合同审查agent/Agent-T/app/api/routes_local_owned_reviews.py:62)、[access_policy.py](/F:/合同审查agent/Agent-T/app/services/access_policy.py:12)。抽查的账户管理、发布和本人审查读取有服务端会话、角色或 owner 检查；审查读取的 SQL 带 `owner_user_id`。`access_policy.py` 对未知动作拒绝。**未完成每个 `/api/local-*` 路由及下游服务的逐条追踪，不能排除其他 IDOR。**

3. **CSRF 与来源。**查了 [local_access.py](/F:/合同审查agent/Agent-T/app/api/local_access.py:10)、[main.py](/F:/合同审查agent/Agent-T/app/main.py:130)、账户、上传和规则路由的公共入口。账户模式中间件对非 GET/HEAD/OPTIONS 请求执行 Origin 检查；抽查的账户写接口还校验会话绑定 CSRF。代码拒绝常见 `Forwarded` 和 `X-Forwarded-*` 请求头。**未逐一证明所有改状态路径都覆盖，反向代理/ASGI 实际地址行为也未实测。**

4. **注入与路径。**查了上传入口、[extract.py](/F:/合同审查agent/Agent-T/app/services/extract.py:32)、本人审查读取和部分账户 SQL。抽查 SQL 使用参数绑定；上传截取文件名末段、限制扩展名及原始大小，临时文件通常在 `finally` 清理。发现 B1。**没有逐条检查全部 SQL、下载和导出路径，不能声称全部参数化或不存在路径问题。**

5. **XSS。**搜索了 `app/static/` 下 `innerHTML`、`insertAdjacentHTML` 和 `document.write`，并抽查 [app.js](/F:/合同审查agent/Agent-T/app/static/app.js:548)、[owned_workspace.js](/F:/合同审查agent/Agent-T/app/static/owned_workspace.js:48)。抽查的合同或展示字段使用 `escapeHtml` 或 `textContent`。**尚未逐一追踪所有 HTML 拼接的数据来源，不能给出“全部安全”的结论。**

6. **密钥与日志。**查了 [owned_llm_transport.py](/F:/合同审查agent/Agent-T/app/services/owned_llm_transport.py:75)、[llm_client.py](/F:/合同审查agent/Agent-T/app/services/llm_client.py:47)、上传异常日志和部分解析日志。账户上传的顶层异常日志只记录异常类型；但其他路径存在 `logger.exception` 和记录异常文本。**未完成密钥、供应商响应、异常链和审计表的全链路追踪，不能确认绝无泄露。**

7. **规则发布链。**查了 [rule_release.py](/F:/合同审查agent/Agent-T/app/services/rule_release.py:173)、[rule_full_regression_service.py](/F:/合同审查agent/Agent-T/app/services/rule_full_regression_service.py:383)、[rule_job_mutex.py](/F:/合同审查agent/Agent-T/app/services/rule_job_mutex.py:28)、[regression_process.py](/F:/合同审查agent/Agent-T/app/services/regression_process.py:21) 和 [candidate_workspace.py](/F:/合同审查agent/Agent-T/app/services/candidate_workspace.py:65)。发布事务中可见管理员复验、摘要、代次、最新验证/审批、完整回归及互斥检查；回归进程使用参数列表、超时及 Windows 进程树控制。发现 G1 的过时注释。**尚未完成所有重放、锁竞争、异常清场与子进程边界的独立推演。**已登记的 Linux 回归限制仍然存在。

8. **LLM 边界。**查了 [llm_ask.py](/F:/合同审查agent/Agent-T/app/services/llm_ask.py:427)、[scorecard.py](/F:/合同审查agent/Agent-T/app/services/scorecard.py:219)、`model_review.py` 和 `owned_llm_transport.py`。看到超时、预算、部分类型检查及不可信内容提示词保护；发现 I1。提示词保护只能作为缓解措施，不能从静态代码证明模型不会服从合同中的恶意指令。**未逐一审完所有模型输出路径。**

9. **任务生命周期与 SQLite。**查了 [owned_review_jobs.py](/F:/合同审查agent/Agent-T/app/services/owned_review_jobs.py:100)、[owned_review_worker.py](/F:/合同审查agent/Agent-T/app/services/owned_review_worker.py:145)、[owned_review_maintenance.py](/F:/合同审查agent/Agent-T/app/services/owned_review_maintenance.py:144)、`account_store.py` 和 `store.py`。可见任务状态、worker 秘钥校验、失败提交、维护回收、SQLite 10 秒连接超时与部分 `BEGIN IMMEDIATE`。上传和预审设有进程内并发槽位。**未证明多进程部署下全局并发上限、所有锁冲突处理或完整状态机正确。**

10. **审查内核抽查。**查了 [pipeline.py](/F:/合同审查agent/Agent-T/app/graph/pipeline.py:108)、`checklist.py` 的部分循环，以及 `evidence.py`、`report.py` 的搜索结果。解析错误会进入错误状态；部分模型异常显式降级。**未逐行审完 evidence、checklist、report，不能排除空结果误判、异常吞掉或高复杂度输入。**

11. **本次 HEAD 修复。**查了 `git show HEAD`、[owned_workspace.js](/F:/合同审查agent/Agent-T/app/static/owned_workspace.js:38)、[tests/test_owned_workspace_frontend.py](/F:/合同审查agent/Agent-T/tests/test_owned_workspace_frontend.py:74) 及全静态目录中的 `setSession`、广播调用点。静态逻辑上，未登录探测返回时保留已输入密码；跨页广播额外清空密码；登录结束路径也清空密码。两条新增测试具有针对性，但有 G2 的时序局限。**没有运行浏览器或测试，不能证明修复在真实浏览器通过。**

12. **测试质量抽查。**查了新增工作台测试和 `tests/` 中 `sleep`、`wait_for_timeout`、`skip/xfail`、恒真断言的搜索结果。存在定时等待及 Windows 专项跳过；部分 `assert True` 是被测试的模拟测试内容，不能仅凭搜索认定为无效测试。**未完成全部 173 个测试文件的质量审查，也未运行任何测试。**

13. **部署与配置。**查了 [Dockerfile.server](/F:/合同审查agent/Agent-T/Dockerfile.server:8)、[requirements-lock.txt](/F:/合同审查agent/Agent-T/requirements-lock.txt:1)、`main.py` 及部分 `config/`。镜像设置非 root 用户；所列 Python 依赖均为 `==` 精确版本；发现 S1，容器回环问题见 B2。锁文件没有提供包哈希；未完整审计所有配置默认值。按本次不联网约束，**仅凭已有知识无法可靠确认锁文件中存在具体已知高危版本**，因此不指定 CVE 或断言依赖安全。

## 覆盖范围与局限

- 审计基线：`384392e31f5d1a6c4fdc8c11369ec34ac5c03fef`；检查时 `git status --short` 无输出。
- 本次只读查看代码、搜索和 Git 信息；**未修改文件，未运行 pytest、ruff、pyright、浏览器、容器或联网查询**。
- 这是基于风险优先级的**部分静态检查**，不是对代码地图中所有文件的逐行全面审计。13 项均交代了已查文件和缺口，但不能据此推断未列出的路径安全。
- 建议先处理 B1，并在目标部署环境确认 B2；随后补完账户越权矩阵、全部前端 HTML 插入点、规则发布并发链及内核边界审计，再结合用户允许的运行验证作最终上线决定。

---

## 附：核实时的原始记录（Hermes，2026-11-26）

# Codex 全面审计（2026-11-26）结论核实草稿 —— 逐条对实物，未经核实的不得写进仓库文档

审计原件：closure-home/codex-audit-full-20261126.md（201 行）
自报范围：按风险排序的抽查，非逐行全覆盖（未查范围以原件所列为准，入档时如实写）

| 编号 | Codex 结论 | 核实方法 | 核实结果 | 处置 |
|---|---|---|---|---|
| B1 阻断 | 文档解压后没有上限 | 读 `app/services/extract.py` 全文（226 行）+ grep 全仓解析器调用点 | **属实**。DOCX：`Document(io.BytesIO(raw))`（:159）整包读进内存，无解压后上限；PDF：`_try_pypdf`（:212–226）无页数/文本量上限；`.doc` 路径有 30 秒超时。全仓只有 extract.py 直接调用解析器；3 个调用方（`graph/pipeline.py:118`、`api/routes.py`、`services/owned_review_precheck.py:121`）全走 `extract_text` 入口。上传入口只限压缩前 10MB | **上线前修**：DOCX 解析前预检（条目数/单部件/合计，声明值+实测）；PDF 页数上限；全部路径正文总量上限 |
| B2 阻断 | 容器看到的对端不是回环地址 | 真实拓扑实验：`scratch/topology_probe2.py`（本机 18085 → SSH 隧道 → 服务器 127.0.0.1:18080）+ 服务器 `docker inspect` | **不成立**。容器网络模式 `host`、应用启动命令自绑 `127.0.0.1:18080` 且 `--no-proxy-headers`；经隧道实测 `/health` 200，账户接口回 401「请输入访问账号和密码」（外层口令门），不是回环守卫的 403 | 不处置；证据入档 |
| 重要 | 「问一句」非 JSON 回答被包成成功 | 读 `llm_ask.py:696–714`、`owned_ask_service.py:579–631` | **属实，不阻断**。`_parse_structured` 遇非 JSON 把整段原文塞进「问题是啥」并自填「风险等级：中」，账户版 `_normalize_result` 按契约收窄后放行 | 上线后与产品定口径（失败重试 vs 保留散文但去掉自填等级）；记债 |
| 一般 | 两处注释过期 | 读 `rule_full_regression_service.py:14–20`、`rule_release.py:243–249` | **属实** | 随 B1 修复一并改（只动注释） |
| 一般 | 新登录测试的等待按次数不按时间 | 读 `tests/test_owned_workspace_frontend.py:106–114` | **属实** | 改为按时间预算（20 秒） |
| 建议 | 基础镜像未锁摘要 | 未实验 | 属实（`Dockerfile.server` 用 `python:3.12-slim` 浮动标签） | 不在本次改动范围；下次构建镜像时锁定，记债 |

## 修后仍存在的边界（如实入档）
- PDF 单个内容流的解压炸弹：pypdf 在提取文字时解码流，本次只加页数/文本量上限，没有对流做限流；
  一个小体积 PDF 仍可能在解析阶段占用大量内存。
- 解析在应用进程内同步执行，没有时间上限：病态文档可长时间占住一个请求。
- 以上两条的根治办法=把解析放进带内存/时间限制的独立进程，列为上线后事项。

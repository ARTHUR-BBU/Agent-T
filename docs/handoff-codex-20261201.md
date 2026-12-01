# Agent-T 项目交接：Codex 接回独立审计

交接日期：2026-12-01（北京时间）。本文面向接回独立审计的 Codex，同时给继续开发的 Claude Code 和负责统筹、复核、实跑验证与本地提交的 Hermes 看。本文是审计任务书式的交接，不是验收结论，也不是部署许可。

## 1. 目标、分工与用户要求

目标是把账户版合同审查系统从「已上线、人工测试首日」推进到 M2 隔离验收、M3 最终验收。用户 2026-12-01 定下的三角分工，三者严格分离——实施者不自审，审核者不改码，验证者独立实跑：

- **Claude Code：开发。** 只改文件；不跑 pytest / ruff / pyright / git / node（验证全部由 Hermes 实跑）；按任务书实施，交活只报「改了什么」，不宣称「完成 / 通过」。
- **Codex：独立审计（只读）。** 对已提交的树审 diff 或做全面审计；结论逐条标「读代码核实」或「推断」；退出码 0 与结论文件都不算验收，每条结论仍由 Hermes 对源码复核后才处置。
- **Hermes：统筹 + 复核 + 实跑 + 本地提交。** 写任务书、派活、跑验收闸与全量回归、复核审计结论、回文档账本；仅本地提交，不推送。
- 用户：拍板方向与授权（部署、真实合同、密钥、成本）；人工测试反馈先进反馈账、汇总后修，严重运行 bug 当场处理。
- 沟通：中文、先说结论、对非技术人员解释；不推送、不动服务器、不读取或打印任何密钥；未验收的事不得写成已验收。

历史脉络：11-17 由 Hermes 接任审核（`docs/handoff-hermes-20261117.md`）；11-26 Codex 做过一次全面只读审计（`docs/audit-codex-full-20261126.md`，HEAD `384392e`：B1 属实已修、B2 不成立、I1 记债）；12-01 审计交回 Codex，Hermes 保留统筹、复核与实跑。

## 2. 现状与工作区

- 项目 `F:\合同审查agent\Agent-T`，分支 `b76-followup-recovery`。交接时 HEAD `bf41b94`（文档提交），最后一个功能提交 `9a4ec2a`（R6「转正 + 人性化」批次，16 文件 +891/−118），**工作区干净**。接手先 `git status --short` + `git log --oneline -5`，现场与本文不符以现场为准，先报漂移再审。
- 代码实际在 `app/`（`app/api`、`app/services`、`app/static`）；`CLAUDE.md` 的目录结构章节仍是初始化模板，以仓库实物为准。
- 线上：账户版容器跑镜像 `agent-t:9a4ec2a`（12-01 20:04:43 换装，加密隧道路线，只有用户本机可达）；旧共享版容器（8080）未动；回滚物 = 保留的旧容器 `agent-t-account-prev-20261201-200443` + 停机快照。审计**不需要也不允许**访问服务器。
- 测试基线（Hermes 实跑，HEAD `9a4ec2a`）：全量 **2341 passed / 7 skipped / 0 failed**，4462.04 秒，零负载单跑；ruff 全绿；pyright 全仓 15 错为存量（均在未触碰文件）。真实模型冒烟 `SMOKE_EXIT=0`，容器内存峰值 109.6MiB。
- 权威文档：进度清单 `docs/local-delivery-plan-20261115.md`；反馈账 `docs/demo-feedback-20261117.md`（FB-1～29，含「修复轮 R6」）；两份复盘 `docs/retrospective-local-delivery-20261126.md`、`docs/retrospective-r6-20261201.md`；上线记录 `docs/launch-account-tunnel-20261126.md`；M2 矩阵 `docs/m2-account-isolation-matrix.md`；上次审计 `docs/audit-codex-full-20261126.md`。

## 3. 总体进度（已完成与未完成分开）

已完成（都有提交或实跑记录）：M0 演示（11-23 用户验收）；M1 规则管理闭环（11-26 全量关账 2328/7/0，`980bf16`）；11-26 11:09 隧道线上线；12-01 管理员建成与交接（14:27:15）；R6 批次 `9a4ec2a`（去「试用/试验」字样、管理页入口中枢、首次使用引导、修新部署工作台 503 = FB-29）；全量 2341/7/0；换装与三层验证。

未完成：M2 五项（计划 `:86-93`）、M3 四项（`:97-100`，其中第 3 项就是「Codex 独立审核关键权限、安全和数据边界」）；FB-19～22（交付脚本类）；FB-28 两套壳只打通入口未合并；P1 债——I1（LLM 非 JSON 回答包成成功）、完整回归失败后查不到原因、B1 残余（解析在进程内同步执行无时间上限，根治 = 带内存/时间上限的独立进程）；S1 底座镜像未锁版本；多人并发、长期稳定、真人输入法登录、备份恢复演练均未验证。

**注意**：R6 批次 `9a4ec2a` 由 Claude 实施、Hermes 复核与实跑，**尚未经过第三方独立审计**——这是接手后的第一单。

## 4. 下一步：审计清单（按优先级）

1. **R6 批次 `9a4ec2a` 的 diff 审计**（`git diff 6bebe2f..9a4ec2a -- app tests`）。重点逐项必答：
   - `app/api/routes_local_owned_reviews.py` 的 FB-29 守卫：`sqlite_master` 查无 `reviews` 表时列表回 `{"reviews": [], "scope": "isolated_read_trial"}`、按 id 抛 404、只读连接不建表。核：该判定能否被用来绕过 owner 隔离或掩盖真实故障；`sqlite_master` 查询在 WAL / 并发建表下的正确性；按 id 404 是否泄露记录存在性；只读连接是否真的不落任何写。
   - `app/static/accounts.js` 两态分流：503 + 专用响应头 `x-rule-execution-trial: database_test` = 未初始化（给初始化入口）；其它失败（网络、JSON 解析、无头的 5xx）= 「没加载出来，请刷新」；catch 分支不得登记「未初始化」；受限管理员（临时密码待改）单列「先改密码再去初始化」。核分流条件是否精确、有没有把真故障引导成「去初始化」。
   - `app/static/app.js` `deferTrialWarningToHub`：试运行提示推迟到中枢展示。首页仍保留一句如实声明是用户决定；核推迟后用户在首页/工作台是否会错过必要声明，或出现重复提示。
   - `tests/test_accounts_frontend.py` 夹具 `_load_shell` 改为 `page.route` 拦文档、出页前把 `<body>` 换成 `class="account-mode"` 再 fulfill（生产由 `_account_shell()` 打类，`app.js` 启动即读）。核：被测对象是否仍与生产出页路径同口径；既有元素 ID 是否原样保留；有没有断言放宽、skip / xfail、删 noqa。
   - 文案改动与测试同步：「四类合同」→「各类合同」（不写死品类数）；「请联系管理员」→「请先修改密码」；每个旧串在 tests 的耦合面是否同步换干净。
2. **M3 第 3 项：关键权限、安全与数据边界终审**（计划原文）。范围：账户隔离矩阵未覆盖端点（`docs/m2-account-isolation-matrix.md` 列的 rules 12 项 + accounts 的 capability / logout / create / role）；上传票据绑定；导出屏障；撤权在途；CSRF / Origin；三层门（整站 Basic Auth → `require_loopback` 回环 + Host + 转发头拒绝 → 账户会话）叠在一起有无互相抵消的路径；容器参数 `--network host` 绑 `127.0.0.1` + `--no-proxy-headers` 的假设（拓扑类结论 Hermes 用真实部署实验核实，不只读码）。
3. **11-26 审计遗留复核**：I1、B1 残余两条、G1（规则回归文档与实现矛盾）、G2（前端测试短轮询窗口）、S1 的现状——若声称已修，核修法与测试，不只看声明；未修的按现风险重排级别。
4. **之后的常态**：每批 Claude 交活 → Hermes 跑闸 → Codex 只读审 diff → 结论由 Hermes 逐条对实物复核 → 需修的回 Claude → 复核。会改代码的审计结论安排在下一轮全量回归**之前**，否则全量证据作废。

## 5. 审计约束与输出格式

- **只读**：不改文件、不跑测试 / lint / 类型检查 / 浏览器、不做 git 写操作、不访问服务器、不读取或打印任何密钥文件（`.env`、服务器 env 文件、桌面 `登录信息.txt` 一律不碰）。测试数字只引用 Hermes 实跑记录，不自报。
- **调用口径**（Hermes 代为调用时）：仓库根、对**已提交的树**（任务书点名 HEAD）执行 `codex exec --sandbox read-only -m <model> -o <结论文件> "$(cat 任务书)" < /dev/null`，后台跑并把退出码落同一日志；非 git 目录须加 `--skip-git-repo-check`；`-m` 只用 `~/.codex/sessions/**/rollout-*.jsonl` 里出现过的模型名。全面审计任务书按 skill `codex` 的 `templates/audit-brief.md`（先例：`F:/Hermes_windows/cache/agent-t-closure-home/codex-audit-brief-20261126.md`）。
- **输出**：结论先行；逐条 BLOCKER / MAJOR / MINOR / NIT；每条标【读代码核实】或【推断】；单列「已核实无问题」与「无法核实」；末尾写覆盖范围与局限（区分「干净」与「没看」）。产物落 `docs/audit-codex-<主题>-<日期>.md`。
- **已登记的已知边界**（不必重报，除非实际比描述更糟）：摘要 / 哈希不防有权同时改库者；同机 HMAC 类加固不防能读密钥文件的攻击者；`/health` 免口令（`_EXEMPT_PATHS`，服务只绑回环）；首页一句「试运行提示」是用户决定保留、M2 验收后才替换；Linux 上不能跑完整回归（线上只用基线规则）；多人并发与长期稳定未验证（M2）；B1 残余两条见上次审计「修后仍存在的边界」。

## 6. 检查与交接记录

2026-12-01 实况：HEAD `bf41b94`，工作区干净；线上 `agent-t:9a4ec2a`，换装 20:04:43，新容器 4 秒健康 200；全量 2341 / 7 / 0（日志 `F:/Hermes_windows/cache/agent-t-closure-home/full-r6-9a4ec2a.log`）；三层验证（服务器内部探 / 本机隧道复验 / 口令探针）全过。本交接不是验收结论；第 4 节第 1 项（R6 diff 审计）尚未开始。接手顺序：核现场漂移 → 读 `docs/retrospective-r6-20261201.md` 与 `docs/audit-codex-full-20261126.md` → 按第 4 节开工。

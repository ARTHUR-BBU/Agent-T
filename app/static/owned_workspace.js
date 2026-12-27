/* Local account trial. Never persist credentials, contract content or tickets in the browser. */
(() => {
  const $ = (id) => document.getElementById(id);
  let session = null, generation = 0, selection = 0, categories = [], pending = null, busy = false, timer = null;
  let pendingAutoPanel = null;  // 确认后自动展开面板（老板拍板：AI 发现直达修改建议）
  let pendingAutoMount = false; // 自动展开面板的补挂载旗标（codex P2：消费晚于 mountPanels）
  let activeCapSelector = null;  // 点击持久亮显的行选择器（老板反馈 2026-12-21 二轮）
  let currentReview = null, exportingId = null, exportSeq = 0, exportCtl = null, reportUrl = null, reportTimer = null;
  // 第二批能力写口（AI 发现人工决定/追问/修改建议）的页内状态：只存内存，
  // 随 clearPrivate/resetInteraction 整体清空（对话、草案、输入框一律不落浏览器存储）
  let thread = null, threadSeq = 0, revSeq = 0, detailItems = [];
  const revisionStates = new Map(), expandedPanels = new Set(), collapsedPanels = new Set(), askDrafts = new Map(), revBusy = new Map(), revNotices = new Map(), askSeqs = new Map();
  // 补写（remediate）页内状态：条目结果与任务状态来自详情读口（服务端唯一权威）；
  // notice/busy/序号只存内存，随 resetInteraction 整体清空
  let remediations = {}, remediationStates = {};
  const remBusy = new Map(), remNotices = new Map(), remSeqs = new Map();
  const DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
  // R4/FB-07 详情页报告化：档位常量（checklist.py 单一权威）→ 徽标
  // 配色类名映射；排列风险优先（红线→需关注→未找到→通过→本类不适用；
  // P2-2 条件式红线为第五态，codex P1-05 整改：漏计/置底/错样式=风险降级）
  const STATUS_CLASS = {"红线": "redline", "通过": "pass", "需关注": "attention", "未找到": "notfound", "本类不适用": "na"};
  const STATUS_ORDER = ["红线", "需关注", "未找到", "通过", "本类不适用"];
  const channel = typeof BroadcastChannel === "function" ? new BroadcastChannel("agent-t-account-session") : null;
  const show = (id, yes) => $(id).classList.toggle("hidden", !yes);
  const notice = (text) => { $("message").textContent = text; };
  function releaseReportUrl() {
    clearTimeout(reportTimer); reportTimer = null;
    if (reportUrl) { URL.revokeObjectURL(reportUrl); reportUrl = null; }
  }
  // 旧导出立即失效（Codex UI 二审 P1）：切合同/新审查/清场时调用——序号
  // 递增使旧操作所有检查点失效、abort 中止在途 fetch、释放逻辑锁并清旧
  // 提示；按钮状态交给当前流程（poll/openReview）按新状态决定。
  function invalidateExport() {
    if (!exportingId) return;
    exportSeq++;
    if (exportCtl) { try { exportCtl.abort(); } catch (e) { /* 已中止即目标达成 */ } exportCtl = null; }
    exportingId = null;
    notice("");
  }
  function clearPrivate() {
    generation++; selection++; clearTimeout(timer); pending = null; busy = false;
    invalidateExport(); currentReview = null; releaseReportUrl();
    resetInteraction();  // 对话/草案/影响分析/提问草稿/展开的面板一并清空（不跨会话残留）
    closeEvidenceDialog();
    if ($("confirm").open) $("confirm").close();
    $("upload-form").reset(); $("password").value = ""; $("history").replaceChildren(); $("items").replaceChildren();
    categories = []; $("category").replaceChildren(); $("stance").replaceChildren();
    $("detail-title").textContent = ""; $("detail-status").textContent = ""; $("detail-precheck").textContent = "";
    $("detail-stage").textContent = ""; $("detail-stance").textContent = ""; $("capabilities").replaceChildren();
    const toc = $("detail-toc"); if (toc) { toc.replaceChildren(); toc.classList.add("hidden"); }
    show("detail", false); show("upload-form", true); $("submit").disabled = true;
    show("export-actions", false); $("export-report").disabled = true;
  }
  function setSession(value) {
    const next = value && value.user && value.csrf_token ? value : null;
    // 只有会话真正变化时才清掉已输入的登录口令：启动会话探测可能慢于
    // 用户输入或浏览器密码自动填充，「未登录→未登录」不是会话变化，
    // 照旧清空会把刚填好的口令擦掉，点登录时浏览器校验发现密码为空，
    // 静默拒绝提交，登录请求根本发不出去。
    const changed = session !== next;
    const typed = changed ? "" : $("password").value;
    clearPrivate(); session = next;
    if (!changed) $("password").value = typed;
    const user = session && session.user;
    $("identity").textContent = user ? `${user.display_name} · ${user.role === "admin" ? "管理员" : "普通用户"}` : "";
    show("login", !user); show("workspace", !!user && !user.must_change_password); show("logout", !!user);
    // R1/FB-05：顶栏右侧常驻身份区（账号+角色徽标；与侧栏 display_name
    // 文案区分，避免 get_by_text 重复命中）
    const headerIdentity = $("header-identity");
    if (headerIdentity) {
      if (user) {
        headerIdentity.replaceChildren();
        headerIdentity.append(`${user.username} · `);
        const roleBadge = document.createElement("span");
        roleBadge.className = "owned-role-badge";
        roleBadge.textContent = user.role === "admin" ? "管理员" : "普通用户";
        headerIdentity.append(roleBadge);
        headerIdentity.classList.remove("hidden");
      } else {
        headerIdentity.replaceChildren();
        headerIdentity.classList.add("hidden");
      }
    }
    // R5/FB-08：受限会话分步状态感——两态可区分（第 1/2 步 → 完成提示
    // 由账户对话框改密成功文案承接）
    notice(user && user.must_change_password
      ? "首次登录请先修改密码：点右上角「我的账户」，在「修改自己的密码」里完成。" : "");
    if (user && !user.must_change_password) { loadCategories(); loadHistory(); }
  }
  async function request(path, options = {}) {
    const snapshot = session, epoch = generation;
    const headers = {};
    if (snapshot && snapshot.csrf_token && path !== "/session") headers["X-CSRF-Token"] = snapshot.csrf_token;
    let body = options.body;
    if (body && !(body instanceof FormData)) { headers["Content-Type"] = "application/json"; body = JSON.stringify(body); }
    const res = await fetch("/api/local-accounts" + path, {method: options.method || "GET", body, headers, credentials:"same-origin", cache:"no-store"});
    const data = await res.json().catch(() => ({}));
    if (epoch !== generation || snapshot !== session) throw Object.assign(new Error("会话已变化"), {stale:true});
    if (!res.ok) {
      if (snapshot && (res.status === 401 || (res.status === 403 && data.detail === "请求验证失败"))) {
        setSession(null); notice("会话已失效，请重新登录。");
        throw Object.assign(new Error("会话已失效"), {stale:true});
      }
      throw new Error(typeof data.detail === "string" ? data.detail : "操作失败，请重试");
    }
    return data;
  }
  const error = (e) => { if (!e.stale) notice(e.message || "操作失败，请重试"); };
  async function loadCategories() {
    const epoch = generation;
    try {
      const response = await fetch("/api/categories", {cache:"no-store"});
      const data = await response.json();
      if (epoch !== generation) return;
      if (!response.ok || !Array.isArray(data.categories)) {
        // 2A：初始化指引只认「503 + 专用未初始化标识同时匹配」——只有旧
        // 模式头的 503 是读取故障，给刷新重试文案（试验头只表示来源）
        if (response.status === 503 && response.headers.get("X-Rule-Baseline-State") === "uninitialized") {
          const user = session && session.user;
          throw new Error(user && user.role === "admin" && !user.must_change_password
            ? "规则尚未初始化：请到「规则管理 → 初始化基线」把各类合同各初始化一次，然后回到本页刷新。"
            : "系统尚未完成初始化，请联系管理员初始化规则基线。");
        }
        throw new Error("合同类型不可用，请刷新后重试。");
      }
      categories = data.categories.filter((c) => c && /^[a-z0-9_]{1,64}$/.test(c.id) && typeof c.label === "string" && c.stances && Array.isArray(c.stances.allowed) && c.stances.allowed.length);
      $("category").replaceChildren();
      for (const c of categories) { const opt = document.createElement("option"); opt.value = c.id; opt.textContent = c.label; $("category").append(opt); }
      if (!categories.length) throw new Error("没有可用的合同类型，请检查规则基线。");
      renderStances(); $("submit").disabled = false;
    } catch (e) { if (epoch === generation) error(e); }
  }
  function renderStances() {
    const c = categories.find((item) => item.id === $("category").value);
    $("stance").replaceChildren();
    for (const value of (c ? c.stances.allowed : [])) { const opt = document.createElement("option"); opt.value = value; opt.textContent = c.stances.labels?.[value] || value; $("stance").append(opt); }
  }
  // 2B 收口：侧栏行状态文案单一来源（loadHistory 与终态回写共用，避免两处口径漂移）
  const historyStatusLabel = (status) => status === "done" ? "已完成" : status === "error" ? "未完成" : "处理中";
  // ---------- 第一批能力读口（owned-full-capability）：AI 发现/补盲/观察/异议/
  // 核验 只读呈现 + 原文定位。铁律：DOM API + textContent，不拼 HTML；「跑过
  // 无命中」与「没跑/失败」必须能区分，不冒充「未发现风险」。写操作（确认/
  // 争议/再核/追问/建议）属第二批，本页只呈现状态。 ----------
  const STAGE_LABEL = {triage: "分诊中", scanning: "逐条核查中", scoring: "评分中", analyzing: "质量与核验中", done: "已完成", error: "失败"};
  // 分段进度条（老板反馈 2026-12-19：审查 5-8 分钟只有一行字没感知）。
  // 四步映射 pipeline 真实阶段（_emit_stage：scanning→scoring→analyzing→
  // 异议层 fully_complete），不编百分比：走完第几步亮几格。
  const PROGRESS_STEPS = [
    {stage: "scanning", label: "逐条核查"},
    {stage: "scoring", label: "模型评分"},
    {stage: "analyzing", label: "质量与核验"},
    {stage: "finalize", label: "异议层与收尾"},
  ];
  function renderProgress(status, stage, completion) {
    const fill = $("detail-progress-fill"), text = $("detail-progress-text");
    if (!fill) return;
    // 用 .hidden 类而非 hidden 属性：.owned-progress 的 display:flex 特异性
    // 会顶掉 hidden 属性的 UA display:none（回归实证）
    show("detail-progress", status === "processing");
    if (status !== "processing") return;
    let step = PROGRESS_STEPS.findIndex((s) => s.stage === stage);
    if (step === -1) step = 0;
    if (completion === "fully_complete") step = PROGRESS_STEPS.length - 1;
    fill.style.width = Math.round((step + 1) / PROGRESS_STEPS.length * 100) + "%";
    text.textContent = `第 ${step + 1} / ${PROGRESS_STEPS.length} 步：${PROGRESS_STEPS[step].label}`;
  }
  const REASON_LABEL = {disabled: "功能未开启", not_attempted: "未运行", no_llm_key: "未配置模型服务",
    llm_error: "模型调用失败", parse_failed: "模型输出解析失败", budget_exceeded: "预算已用尽",
    busy: "服务繁忙", error: "处理失败", incomplete_model_output: "模型输出不完整"};
  const FINDING_STATUS = {pending: "待你确认", viewed: "已阅", confirmed: "已确认", disputed: "已提异议"};
  const DIMENSION_LABEL = {completeness: "完整性", consistency: "一致性", impact: "对您的影响"};
  const DIRECTION_LABEL = {false_positive: "模型认为可能误判", omission: "模型认为可能漏判"};
  const VERIFY_VERDICT = {verified: "已核对存档原文", unverified: "未核对存档原文",
    ambiguous: "位置存疑（多处命中）", missing: "未能定位原文"};
  const QUESTION_STATUS = {pending: "待你确认", confirmed: "已确认", disputed: "已提异议", rechecked: "已再核"};
  // 原文弹窗生命周期（codex 组1）：关闭即清内容——确认/争议等信息不跨合同残留；
  // 关闭按钮、Esc、清场、切合同、跨标签退出全部走同一清理出口
  function closeEvidenceDialog() {
    const dialog = $("evidence-dialog");
    if (dialog.open) dialog.close();
    $("evidence-meta").textContent = ""; $("evidence-quote").textContent = "";
    $("evidence-context").replaceChildren();
  }
  const capEl = (tag, cls, text) => {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  };
  const reasonText = (reason) => REASON_LABEL[reason] || (reason ? String(reason) : "原因未知");
  const capStateLine = (noun, mod) => {
    if (!mod || mod.state === "found" || mod.state === "empty") return null;
    return mod.state === "not_run"
      ? `${noun}：未运行（${reasonText(mod.reason)}）`
      : `${noun}：未完成（${reasonText(mod.reason)}）`;
  };
  async function showEvidence(reviewId, params) {
    const startSelection = selection, id = currentReview;
    if (!session || id !== reviewId) return;
    try {
      const query = new URLSearchParams(params).toString();
      const result = await request(`/contracts/${encodeURIComponent(reviewId)}/evidence/context?${query}`);
      if (startSelection !== selection || currentReview !== reviewId) return;  // 迟到响应丢弃
      $("evidence-meta").textContent = [
        result.clause ? `条款：${result.clause.heading || result.clause.id}` : "",
        result.verification ? VERIFY_VERDICT[result.verification] || result.verification : "",
        result.ambiguous ? "该摘句出现多处，请核对上下文" : ""
      ].filter(Boolean).join(" · ") || "原文摘录";
      $("evidence-quote").textContent = result.quote ? `引用：${result.quote}` : "";
      const box = $("evidence-context"); box.replaceChildren();
      for (const snippet of (result.snippets || [])) {
        const pre = capEl("pre", "owned-evidence-snippet",
          (snippet.start !== null && snippet.start !== undefined ? `〔位置 ${snippet.start}〕` : "") + (snippet.text || ""));
        box.append(pre);
      }
      if (!result.snippets || !result.snippets.length) box.append(capEl("p", "owned-muted", "未能定位原文。"));
      $("evidence-dialog").showModal();
    } catch (e) { if (startSelection === selection) error(e); }
  }
  $("evidence-close").addEventListener("click", () => closeEvidenceDialog());
  // Esc/系统关闭也走同一清理：内容不跨合同残留
  $("evidence-dialog").addEventListener("close", () => {
    $("evidence-meta").textContent = ""; $("evidence-quote").textContent = "";
    $("evidence-context").replaceChildren();
  });
  function evidenceButton(reviewId, evidenceId, clauseId) {
    if (!evidenceId && !clauseId) return null;   // 锚点缺失：不给按钮，如实呈现引用文本
    const button = capEl("button", "owned-evidence-btn", "查看原文");
    button.type = "button";
    button.addEventListener("click", () => {
      showEvidence(reviewId, clauseId && !evidenceId ? {clause_id: clauseId} : {evidence_id: evidenceId});
    });
    return button;
  }
  // 独立缺失条款章节（P2-2 设计稿 §二：签署前补齐清单，逐条销号；
  // 老钱形态③：按段分组折叠，段头只透缺失计数，不混入各段展示）
  // 修复（2026-12-22 P1）：容器 box 由调用方传入——此前函数内裸引 box，
  // 但 box 声明在 renderCapabilities 作用域里，带 mc 章节的详情页一进
  // 本函数就 ReferenceError，整页渲染中断（无 mc 章节不触发=「偶发」假象）
  function renderMissingClausesSection(ai, box) {
    const sec = ai && ai.missing_clauses_section;
    if (!sec || !sec.available || !box) return;
    const wrap = document.createElement("div");
    wrap.className = "owned-mc-section";
    const head = document.createElement("h2");
    head.textContent = `签署前补齐清单（缺失 ${sec.total} 项` +
      (sec.redline_count ? `，其中红线 ${sec.redline_count} 项` : "") + "）";
    wrap.append(head);
    for (const g of sec.groups || []) {
      const details = document.createElement("details");
      details.className = "owned-mc-group";
      const summary = document.createElement("summary");
      summary.textContent = `${g.segment_name}：缺失 ${g.count} 项`;
      details.append(summary);
      for (const it of g.items || []) {
        const card = document.createElement("div");
        card.className = "owned-item owned-card " +
          (it.status === "红线" ? "owned-card-redline" : "owned-card-notfound");
        const name = document.createElement("strong");
        name.textContent = it.name || it.id || "";
        const badge = document.createElement("span");
        badge.className = "owned-badge owned-badge-" +
          (it.status === "红线" ? "redline" : "notfound");
        badge.textContent = it.status || "";
        const note = document.createElement("p");
        note.textContent = it.note || "";
        card.append(name, badge, note);
        if (it.law_ref) {
          const law = document.createElement("p");
          law.className = "owned-muted";
          law.textContent = `法律依据：${it.law_ref}`;
          card.append(law);
        }
        details.append(card);
      }
      wrap.append(details);
    }
    box.append(wrap);
  }

  function renderCapabilities(reviewId, data, reload) {
    const box = $("capabilities"); box.replaceChildren();
    const ai = data && data.ai;
    if (!ai) { renderToc([]); return; }
    renderMissingClausesSection(ai, box);
    const itemById = {};
    for (const it of (Array.isArray(data.items) ? data.items : [])) {
      if (it && it.id) itemById[it.id] = it;
    }
    const sections = [];   // 本页目录（左栏树状定位，老板反馈 2026-12-21）
    // 审查树骨架（战略令第八节，2026-12-27）：原「清单逐条」平铺改为分级
    // 分类两视图（按风险等级/按合同段落），叶子点击定位到条目卡片
    for (const treeSection of buildReviewTree(data)) sections.push(treeSection);
    // —— 统一 AI 发现（B7-5a 口径：观察+核验问题合并，人工状态随行）——
    // 老板反馈 2026-12-21 拆卡：事实类（有原文锚点、可确认入清单）留在「AI 发现」；
    // 观点类（对您的影响）独立成卡+作用说明——此前混在一卡里没有归属，
    // 且下方 AI 观察卡把同一批观察重复渲染了一遍（本卡已合并，观察卡撤整卡）。
    const findingsAll = Array.isArray(ai.findings) ? ai.findings : [];
    const factFindings = findingsAll.filter((f) => f && typeof f === "object" && f.fact_type !== false);
    const opinionFindings = findingsAll.filter((f) => f && typeof f === "object" && f.fact_type === false);
    const renderFindingRow = (card, finding) => {
      const row = capEl("div", "owned-cap-row");
      row.dataset.findingAnchor = finding.finding_key || "";
      const isCe = finding.source_type === "ce_suggest" || finding.source_type === "blind_candidate";
      if (isCe) row.classList.add("owned-cap-row-ce");
      const badgeText = finding.source_type === "ce_suggest" ? "改档建议"
        : finding.source_type === "blind_candidate" ? "补盲候选"
        : (FINDING_STATUS[finding.status] || finding.status || "待你确认");
      const cls = finding.status === "confirmed" ? "pass" : finding.status === "disputed" ? "attention" : "notfound";
      row.append(capEl("span", `owned-badge owned-badge-${cls}`, badgeText));
      const dimension = isCe ? "" : (finding.source_type === "standalone" ? "需核实" : DIMENSION_LABEL[finding.dimension] || finding.dimension || "观察");
      row.append(capEl("strong", null, dimension ? `${dimension}：${finding.title || "（无标题）"}` : (finding.title || "（无标题）")));
      if (finding.comment) row.append(capEl("p", "owned-card-note", finding.comment));
      if (finding.anchor_warning) row.append(capEl("p", "owned-card-note owned-anchor-warning", finding.anchor_warning));
      if (finding.rule_link) {
        const link = capEl("p", "owned-muted", `关联规则：${finding.rule_link}`);
        // 带规则条目 id 时可点 → 跳到清单里该条（共享版「清单相关条目 ↗」）
        if (finding.rule_item_id && itemById[finding.rule_item_id]) {
          link.append(jumpButton("清单相关条目 ↗", finding.rule_item_id));
        }
        row.append(link);
      }
      if (finding.quote) row.append(capEl("blockquote", "owned-card-quote", `原文：${finding.quote}`));
      const button = evidenceButton(reviewId, finding.evidence && finding.evidence.evidence_id, finding.clause_id);
      if (button) row.append(button);
      // 物化状态：确认后已列入逐条清单（本页清单在 AI 发现卡上方）
      if (pendingAutoPanel && pendingAutoPanel.key === finding.finding_key && finding.item_id) {
        expandedPanels.add(pendingAutoPanel.role + ":" + finding.item_id);
        collapsedPanels.delete(pendingAutoPanel.role + ":" + finding.item_id);
        pendingAutoPanel = null;
        // codex P2：此处消费晚于 poll 里的 mountPanels()——挂补挂载旗标，
        // poll 在 renderCapabilities 之后补一次 mountPanels，否则「确认并
        // 生成修改建议」成功后面板不出现（手动开关还会先折叠隐形态）
        pendingAutoMount = true;
      }
      if (finding.materialized) {
        const materialized = capEl("p", "owned-muted");
        materialized.append(finding.status === "disputed"
          ? "已从清单撤回（可恢复确认）" : "已列入上方清单，可生成修改建议、可追问");
        if (finding.status !== "disputed" && finding.item_id && itemById[finding.item_id]) {
          materialized.append(jumpButton("清单中的这条 ↗", finding.item_id));
        }
        row.append(materialized);
      }
      addMaybe(row, findingActions(reviewId, finding, reload));
      row.append(panelsBox("opinion:" + finding.finding_key, finding.title || "AI 观点"));
      card.append(row);
    };
    if (ai.findings_state === "failed") {
      box.append(capEl("p", "owned-state-line", "AI 发现：生成失败，请稍后刷新重试。"));
    } else if (Array.isArray(ai.findings)) {
      const card = capEl("div", "owned-card owned-cap-card");
      card.id = "cap-findings";
      card.append(capEl("h3", null, "AI 发现（规则清单之外的补充观察）"));
      if (!factFindings.length) {
        // 「已检查、没有发现」≠「没跑/没跑完」（codex 组3）：全部来源跑完才说
        // 已检查；任一来源失败必须如实说未完成，不得拿另一个来源的成功冒充
        const sources = [ai.quality, ai.blind].filter(Boolean);
        const ranAll = sources.length > 0 && sources.every(
          (s) => s.state === "empty" || s.state === "found");
        const failed = sources.find((s) => s.state === "failed");
        if (ranAll) {
          card.append(capEl("p", "owned-muted", "AI 已检查，本次没有补充发现。"));
        } else if (failed) {
          // 只有确实有来源真跑完（found/empty）才说「部分来源已完成」
          const ranCount = sources.filter((s) => s.state === "empty" || s.state === "found").length;
          card.append(capEl("p", "owned-state-line",
            `AI 未完成发现检查（${reasonText(failed.reason)}${ranCount > 0 ? `；已完成 ${ranCount} 项来源` : ""}）。`));
        } else {
          const pendingSource = sources.find((s) => s.state === "not_run");
          card.append(capEl("p", "owned-state-line",
            `AI 未完成发现检查（${reasonText(pendingSource && (pendingSource.reason || pendingSource.skipped_reason))}）。`));
        }
      }
      if (factFindings.length) {
        card.append(capEl("p", "owned-muted", "以下发现带原文锚点，仅供参考；经您确认后才列入清单。"));
      }
      for (const finding of factFindings) renderFindingRow(card, finding);
      // 事实材料与免责声明（原 AI 观察卡尾部内容）：随本卡呈现，不再单开重复卡
      const quality = ai.quality;
      if (quality && quality.state === "found") {
        for (const fact of (quality.facts || [])) {
          if (fact && fact.label) card.append(capEl("p", "owned-muted", `事实材料：${fact.label} = ${fact.value || ""}`));
        }
        if (quality.disclaimer) card.append(capEl("p", "owned-muted", quality.disclaimer));
      }
      box.append(card);
      sections.push({
        label: "AI 发现", anchor: "#cap-findings",
        children: factFindings.filter((f) => f.finding_key)
          .map((f) => ({label: f.title || "（无标题）", anchor: '[data-finding-anchor="' + CSS.escape(String(f.finding_key)) + '"]'})),
      });
      // —— 对您的影响（观点类独立卡；老板反馈：没有单独划分区域+看不懂作用）——
      if (opinionFindings.length) {
        const impact = capEl("div", "owned-card owned-cap-card");
        impact.id = "cap-impact";
        impact.append(capEl("h3", null, "对您的影响（AI 分析观点）"));
        impact.append(capEl("p", "owned-muted",
          "这是 AI 对合同潜在后果的分析观点：多数没有逐字原文锚点，仅供讨论参考；少数带已核对引句的观点经您确认后同样列入清单。您也可以对不认同的观点提异议。"));
        for (const finding of opinionFindings) renderFindingRow(impact, finding);
        box.append(impact);
        sections.push({
          label: "对您的影响（观点）", anchor: "#cap-impact",
          children: opinionFindings.filter((f) => f.finding_key)
            .map((f) => ({label: f.title || "（无标题）", anchor: '[data-finding-anchor="' + CSS.escape(String(f.finding_key)) + '"]'})),
        });
      }
    }
    // —— 补盲（清单外疑点原文引用）——
    const blind = ai.blind;
    if (blind) {
      const card = capEl("div", "owned-card owned-cap-card");
      card.id = "cap-blind";
      card.append(capEl("h3", null, "AI 补盲（清单之外的风险线索）"));
      const line = capStateLine("补盲", blind);
      if (line) { card.append(capEl("p", "owned-state-line", line)); }
      else if (blind.state === "empty") { card.append(capEl("p", "owned-muted", "AI 已检查，未发现清单外疑点。")); }
      const children = [];
      const blindFindingAnchor = {};
      for (const f of findingsAll) {
        if (f && typeof f === "object" && f.source_type === "blind_candidate" &&
            f.rule_item_id && f.finding_key) {
          blindFindingAnchor[String(f.rule_item_id)] = String(f.finding_key);
        }
      }
      for (const candidate of (blind.candidates || [])) {
        const row = capEl("div", "owned-cap-row");
        row.append(capEl("strong", null,
          `${candidate.name || "疑点"}${candidate.named_by_scorecard ? "（评分卡点名）" : ""}`));
        if (candidate.note) row.append(capEl("p", "owned-card-note", candidate.note));
        if (candidate.quote) row.append(capEl("blockquote", "owned-card-quote", `原文：${candidate.quote}`));
        const evidenceId = candidate.evidence && candidate.evidence.evidence_id;
        const button = evidenceButton(reviewId, evidenceId, candidate.primary_clause_id || (candidate.clause_ids || [])[0]);
        if (button) row.append(button);
        // P1-1 升格桥：本卡降级为索引，采纳操作在 AI 发现卡的候选卡上
        const anchor = blindFindingAnchor[String(candidate.id)];
        if (anchor) {
          row.append(actionButton("去采纳 ↗", "owned-link-btn",
            () => jumpToSelector('[data-finding-anchor="' + CSS.escape(anchor) + '"]')));
        }
        children.push({label: (candidate.name || "疑点") + (candidate.named_by_scorecard ? "（评分卡点名）" : ""), anchor: "#cap-blind"});
        card.append(row);
      }
      box.append(card);
      sections.push({label: "AI 补盲", anchor: "#cap-blind", children});
    }
    // —— 质量观察：统一发现卡已合并全部观察（B7-5a），此处不再整卡重复渲染
    // （老板反馈 2026-12-21：同一观察出现两遍、「对您的影响」没有归属区域）；
    // 未跑/失败的如实状态行保留（不可整卡静默的参考版语义不变）——
    const quality = ai.quality;
    if (quality) {
      const line = capStateLine("AI 观察", quality);
      if (line) { box.append(capEl("p", "owned-state-line", line)); }
    }
    // —— 规则异议（原结论与模型反证同屏对比；写操作在治理路径，第二批接线）——
    const objections = ai.objections;
    if (objections) {
      const line = capStateLine("规则异议", objections);
      if (line) { box.append(capEl("p", "owned-state-line", line)); }
      else if (objections.state === "found") {
        const card = capEl("div", "owned-card owned-cap-card");
        card.id = "cap-objections";
        card.append(capEl("h3", null, "规则异议（模型对规则结论的反证）"));
        const children = [];
        let objectionIndex = 0;
        for (const objection of (objections.objections || [])) {
          const row = capEl("div", "owned-cap-row");
          row.dataset.objectionIndex = String(objectionIndex);
          const original = itemById[objection.item_id];
          const heading = `${DIRECTION_LABEL[objection.direction] || objection.direction}：${original ? original.name : objection.item_id}`;
          row.append(capEl("strong", null, heading));
          if (original) row.append(capEl("p", "owned-muted", `原规则结论：${original.status || ""}${original.note ? `（${original.note}）` : ""}`));
          if (objection.counter_evidence) row.append(capEl("p", "owned-card-note", `模型反证：${objection.counter_evidence}`));
          // 反证四态透出（盲测整改 P0-2a：present 只证明原文存在，不等于反证
          // 成立——档位永不因此改动，改档走「建议-确认」通道待老钱签认）
          const ceNote = objection.counter_evidence_status === "present" ? "反证原文已定位并存档"
            : objection.counter_evidence_status === "missing" ? "反证未能定位到原文"
            : objection.counter_evidence_status === "absent" ? "模型声明未发现反证原文"
            : "";
          if (ceNote) row.append(capEl("p", "owned-muted", `反证核查：${ceNote}`));
          if (objection.legal_reasoning) row.append(capEl("p", "owned-card-note", `理由：${objection.legal_reasoning}`));
          if (objection.quote) row.append(capEl("blockquote", "owned-card-quote", `原文：${objection.quote}`));
          const evidenceId = objection.evidence && objection.evidence.evidence_id;
          const button = evidenceButton(reviewId, evidenceId, objection.clause_id);
          if (button) row.append(button);
          children.push({label: heading, anchor: `[data-objection-index="${objectionIndex}"]`});
          objectionIndex += 1;
          card.append(row);
        }
        if (objections.disclaimer) card.append(capEl("p", "owned-muted", objections.disclaimer));
        box.append(card);
        sections.push({label: "规则异议", anchor: "#cap-objections", children});
      }
    }
    // —— 有界主动核验（只读呈现「需你确认」；确认/再核操作属第二批）——
    const verify = ai.verify;
    if (verify) {
      const line = capStateLine("主动核验", verify);
      if (line) { box.append(capEl("p", "owned-state-line", line)); }
      else if (verify.state === "found") {
        const card = capEl("div", "owned-card owned-cap-card");
        card.id = "cap-verify";
        card.append(capEl("h3", null, "需要你确认（AI 主动核验提出）"));
        card.append(capEl("p", "owned-muted",
          "以下是核验问题的索引；每一条的确认/异议操作在对应发现条目上，点「去确认 ↗」直达。"));
        // question_id ↔ 统一发现配对（ai_findings 派生同源）：跳转锚=发现行
        const questionAnchor = {};
        for (const f of findingsAll) {
          if (f && typeof f === "object" && f.question_id && f.finding_key) {
            questionAnchor[String(f.question_id)] = String(f.finding_key);
          }
        }
        const children = [];
        let verifyIndex = 0;
        for (const question of (verify.questions || [])) {
          const row = capEl("div", "owned-cap-row");
          row.dataset.verifyIndex = String(verifyIndex);
          row.append(capEl("strong", null, question.title || question.id || "核验问题"));
          // 真实记录字段是 status（pending|confirmed|disputed|rechecked，codex 组3）
          const statusText = QUESTION_STATUS[question.status] || QUESTION_STATUS[question.state] || question.status || question.state || "";
          if (statusText) row.append(capEl("p", "owned-muted", `状态：${statusText}`));
          if (question.quote) row.append(capEl("blockquote", "owned-card-quote", `原文：${question.quote}`));
          const evidenceId = question.evidence && question.evidence.evidence_id;
          const button = evidenceButton(reviewId, evidenceId, question.clause_id);
          if (button) row.append(button);
          // 老板反馈 2026-12-21：本卡只是索引，没有回到需要确认部分的按钮——
          // 按 question_id 配对跳回统一发现卡的可操作行（确认/异议在那条上）
          const anchor = questionAnchor[String(question.id)];
          if (anchor) {
            row.append(actionButton("去确认 ↗", "owned-link-btn",
              () => jumpToSelector('[data-finding-anchor="' + CSS.escape(anchor) + '"]')));
          }
          children.push({label: question.title || "核验问题", anchor: `[data-verify-index="${verifyIndex}"]`});
          verifyIndex += 1;
          card.append(row);
        }
        if (verify.disclaimer) card.append(capEl("p", "owned-muted", verify.disclaimer));
        box.append(card);
        sections.push({label: "需要你确认", anchor: "#cap-verify", children});
      }
    }
    // —— 合同条款目录（点读原文；全文不下发，按条款坐标切片）——
    const index = data.clause_index;
    if (index && Array.isArray(index.clauses) && index.clauses.length) {
      const card = capEl("div", "owned-card owned-cap-card");
      card.id = "cap-index";
      card.append(capEl("h3", null, "合同条款目录"));
      const children = [];
      for (const entry of index.clauses) {
        const row = capEl("div", "owned-cap-row owned-clause-row");
        row.append(capEl("span", null, `${entry.heading || entry.id}（约 ${entry.chars || (entry.end - entry.start) || 0} 字）`));
        const button = evidenceButton(reviewId, "", entry.id);
        if (button) row.append(button);
        card.append(row);
        children.push({label: entry.heading || entry.id, anchor: "#cap-index"});
      }
      box.append(card);
      sections.push({label: "合同条款目录", anchor: "#cap-index", children});
    }
    // 能力区条目卡片化（老板反馈 2026-12-21 二轮）：逐行编号供点击持久亮显
    // 的选择器定位；重渲后旧编号失效→亮显静默复位（不误亮别的行）
    let capSeq = 0;
    for (const row of box.querySelectorAll(".owned-cap-row")) {
      row.dataset.capId = String(capSeq++);
    }
    if (activeCapSelector) {
      const active = document.querySelector(activeCapSelector);
      if (active) active.classList.add("owned-cap-active"); else activeCapSelector = null;
    }
    renderToc(sections);
  }
  // ---------- 第二批能力写口（owned-full-capability）：AI 发现人工决定 / 追问 / 修改建议 ----------
  // 交互与文案移植自共享版 app.js（renderAiFindings / sendAsk / renderAnswer /
  // renderRevCards），呈现改为本页的 DOM API + textContent。铁律：
  // ① 模型/用户/服务端文本一律 textContent，不拼 HTML；
  // ② request_id 由前端为**每一次用户主动发起**生成（crypto.randomUUID，旧环境
  //    兜底），失败不自动原编号重发；结果「未确认」时只给「刷新回看」，不给会
  //    再次发送的按钮；
  // ③ 每个异步流程捕获「清场代数+会话+选择序号+当前合同」，await 之后先核验：
  //    等待期间切合同/退出登录/切账号 → 迟到结果一律丢弃、不碰页面；
  // ④ 服务端返回的非成功态（budget_exceeded/degraded/unconfirmed/stale/
  //    inflight…）的 message 原样呈现，不当成功；version_changed/selected_changed
  //    明示「之前版本/此前选定」，不冒充当前版别的结论；
  // ⑤ 补写（remediate）已接线：「未找到」条目给「补充参考」面板（生成/调整/
  //    选用/看上下文）；出草稿后开放「继续讨论」（与后端 ask 资格门同口径）。
  function resetInteraction() {
    thread = null; threadSeq++; revSeq++; detailItems = [];
    remediations = {}; remediationStates = {};
    revisionStates.clear(); expandedPanels.clear(); collapsedPanels.clear(); askDrafts.clear(); revBusy.clear(); revNotices.clear(); askSeqs.clear();
    remBusy.clear(); remNotices.clear(); remSeqs.clear();
  }
  const takeSnap = () => ({epoch: generation, session, selection, reviewId: currentReview});
  const snapCurrent = (snap) => snap.epoch === generation && snap.session === session
    && snap.selection === selection && currentReview === snap.reviewId;
  const newRequestId = () => (window.crypto && typeof crypto.randomUUID === "function")
    ? crypto.randomUUID()
    : "req-" + Date.now().toString(36) + Math.random().toString(36).slice(2);
  const ownedPath = (reviewId, suffix) => "/contracts/" + encodeURIComponent(reviewId) + suffix;
  const addMaybe = (parent, node) => { if (node) parent.append(node); };
  const str = (value) => (typeof value === "string" ? value : "");
  function actionButton(label, cls, handler, attributes) {
    const button = capEl("button", cls, label);
    button.type = "button";
    for (const [name, value] of Object.entries(attributes || {})) button.setAttribute(name, value);
    button.addEventListener("click", handler);
    return button;
  }
  // 追问资格（与后端 _resolve_item 同口径）：需关注可问；未找到须先补写出
  // 草稿（mode=draft）才能继续讨论（负类目/专家类目后端拦截，前端不预判）
  const hasRemDraft = (itemId) => {
    const entry = remediations[itemId];
    return !!(entry && typeof entry === "object" && entry.mode === "draft");
  };
  const askable = (item) => item.status === "需关注"
    || (item.status === "未找到" && hasRemDraft(item.id));
  const remEligible = (item) => item.status === "未找到" && item.tag_source !== "blind";
  const revEligible = (item) => item.status === "需关注" && item.tag_source !== "ai_opinion" && !!item.quote;
  function panelsBox(key, name) {
    const box = capEl("div");
    box.dataset.role = "panels"; box.dataset.itemId = key; box.dataset.name = name;
    return box;
  }
  function toggleButton(label, role, key, reviewId) {
    const button = actionButton(label, "owned-btn", () => {
      const token = role + ":" + key;
      // 用户手动折叠的面板记下来：之后重拉详情不再被自动展开顶开
      if (expandedPanels.has(token)) { expandedPanels.delete(token); collapsedPanels.add(token); }
      else { expandedPanels.add(token); collapsedPanels.delete(token); }
      mountPanels(reviewId);
      const panel = document.querySelector(`[data-role="${role}-panel"][data-item-id="${CSS.escape(key)}"]`);
      if (panel) { const input = panel.querySelector("textarea"); if (input) input.focus(); }
    }, {"aria-expanded": String(expandedPanels.has(role + ":" + key))});
    button.dataset.role = "toggle"; button.dataset.panelRole = role; button.dataset.panelKey = key;
    return button;
  }
  // 刷新恢复：已有对话记录/草案/选定/影响分析的检查项自动展开对应面板
  // （恢复出来的内容必须看得见）；返回是否有新展开
  function autoExpand(role, keys) {
    let changed = false;
    for (const key of keys) {
      const token = role + ":" + key;
      if (!expandedPanels.has(token) && !collapsedPanels.has(token)) { expandedPanels.add(token); changed = true; }
    }
    return changed;
  }
  // 跳转定位（零动画纪律：瞬时滚动+轮廓闪烁，不用 smooth）
  function jumpToSelector(selector) {
    let target = null;
    try { target = document.querySelector(selector); } catch (e) { target = null; }
    if (!target) return;
    target.scrollIntoView({block: "start"});
    target.classList.add("owned-flash");
    setTimeout(() => target.classList.remove("owned-flash"), 1600);
  }
  function jumpButton(label, itemId) {
    return actionButton(label, "owned-link-btn",
      () => jumpToSelector('.owned-item[data-item-id="' + CSS.escape(String(itemId)) + '"]'));
  }
  // 本页目录（老板反馈 2026-12-21）：右栏分块在左栏的树状定位。
  // sections=[{label, anchor(selector), children:[{label, anchor, children?}]}]；
  // children/grandchildren 各最多 60 条防失控。第三级（owned-toc-leaf）为
  // 审查树骨架新增（战略令第八节，2026-12-27）：分组下的条目叶子。
  function renderToc(sections) {
    const toc = $("detail-toc");
    if (!toc) return;
    toc.replaceChildren();
    const list = (sections || []).filter((s) => s && s.label && s.anchor);
    if (!list.length) { toc.classList.add("hidden"); return; }
    toc.append(capEl("h3", null, "本页目录"));
    const root = capEl("ul", "owned-toc-list");
    for (const s of list) {
      const li = capEl("li", "owned-toc-section");
      li.append(actionButton(s.label, "owned-toc-link", () => jumpToSelector(s.anchor)));
      const kids = (s.children || []).filter((c) => c && c.label && c.anchor).slice(0, 60);
      if (kids.length) {
        const sub = capEl("ul", "owned-toc-list");
        for (const c of kids) {
          const cli = capEl("li", "owned-toc-child");
          cli.append(actionButton(c.label, "owned-toc-link", () => jumpToSelector(c.anchor)));
          const leaves = (c.children || []).filter((l) => l && l.label && l.anchor).slice(0, 60);
          if (leaves.length) {
            const leafList = capEl("ul", "owned-toc-list");
            for (const leaf of leaves) {
              const leafLi = capEl("li", "owned-toc-leaf");
              leafLi.append(actionButton(leaf.label, "owned-toc-link", () => jumpToSelector(leaf.anchor)));
              leafList.append(leafLi);
            }
            cli.append(leafList);
          }
          sub.append(cli);
        }
        li.append(sub);
      }
      root.append(li);
    }
    toc.append(root);
    toc.classList.remove("hidden");
  }
  // 左侧审查树数据映射（战略令第八节骨架，2026-12-27）：从详情读口已有结构
  // 推导两个分类视图（按风险等级/按合同段落），叶子节点锚到条目卡片点击定位。
  // 本切片只做定位骨架：编辑/问答等后续能力留后续切片。
  // 自足性约定（前端冒烟 L2 按名提取执行，函数体不得引用 IIFE 作用域标识）：
  // 档位顺序在函数内自持，与 STATUS_ORDER 同源维护，改档位时两处同步。
  function buildReviewTree(data) {
    const items = (data && Array.isArray(data.items) ? data.items : []).filter((it) => it && it.id);
    if (!items.length) return [];
    const anchorOf = (id) => '.owned-item[data-item-id="' + CSS.escape(String(id)) + '"]';
    const leafOf = (it) => ({label: `${it.status || ""} ${it.name || it.id}`.trim(), anchor: anchorOf(it.id)});
    // 视图一：按风险等级（风险优先：红线→需关注→未找到→通过→本类不适用；
    // 旧数据可能出现的「已争议撤回」等未列档位归「其他」兜底，不丢节点）
    const order = ["红线", "需关注", "未找到", "通过", "本类不适用"];
    const grouped = [];   // [{items, isOther}]——兜底组用显式旗标，不用位置推断
    const listed = new Set();
    for (const st of order) {
      const group = items.filter((it) => it.status === st);
      if (group.length) { listed.add(st); grouped.push({items: group, isOther: false}); }
    }
    const rest = items.filter((it) => !listed.has(it.status));
    if (rest.length) grouped.push({items: rest, isOther: true});
    const riskView = grouped.map(({items: group, isOther}) => ({
      // 兜底组组名固定「其他」——混合未列档位的条目不能冒充第一条的状态
      label: `${isOther ? "其他" : group[0].status}（${group.length}）`,
      anchor: anchorOf(group[0].id),   // 分组节点定位到组内第一条
      children: group.map(leafOf),
    }));
    // 视图二：按合同段落。归组键=条款编号（primary_clause_id 优先、clause_ids
    // 首个兜底；同标题的不同条款是不同组），标题只用于显示；标题重复时组名
    // 附条款编号区分。未定位到条款的条目归「未定位条款」一组。
    const headings = {};
    const index = data && data.clause_index;
    if (index && Array.isArray(index.clauses)) {
      for (const c of index.clauses) if (c && c.id) headings[c.id] = c.heading || c.id;
    }
    const byClause = new Map();
    for (const it of items) {
      const cid = it.primary_clause_id || (Array.isArray(it.clause_ids) ? it.clause_ids[0] : "") || "";
      const key = cid || "未定位条款";
      if (!byClause.has(key)) byClause.set(key, []);
      byClause.get(key).push(it);
    }
    // 标题重复检测：同标题出现在多个条款编号→组名附编号，否则只用标题
    const headingCount = new Map();
    for (const key of byClause.keys()) {
      if (key === "未定位条款") continue;
      const h = headings[key] || key;
      headingCount.set(h, (headingCount.get(h) || 0) + 1);
    }
    const clauseView = [...byClause.entries()].map(([key, group]) => {
      const heading = key === "未定位条款" ? key : (headings[key] || key);
      const label = key !== "未定位条款" && headingCount.get(heading) > 1
        ? `${heading}（${key}）` : heading;
      return {label: `${label}（${group.length}）`, anchor: anchorOf(group[0].id), children: group.map(leafOf)};
    });
    return [
      {label: "按风险等级", anchor: "#items", children: riskView},
      {label: "按合同段落", anchor: "#items", children: clauseView},
    ];
  }
  // 用户补充要求区块（战略令第八节呈现结构，2026-12-27 卡 A 前端切片；
  // 测试线复核整改：区块移到审查条目与 AI 发现之后——「用户自己的部分」
  // 独立放后面）。原文单独展示（「无」态显式标注，与 Word 报告同口径）；
  // 重审卷追加沿用标注；带【应补充要求】标记的段结论由详情接口下发
  // （user_requirements_conclusions，与 Word 报告共用后端同一纯函数收集，
  // 页面不另写第二套扫描）；结果缺失时明示降级一句话，不静默留白。
  // 测试桩同款约定：函数内引用的 $/str/show 由冒烟测试按 globalThis 同名
  // 桩提供；「无」类清单在函数内自持（L2 按名提取执行不依赖 IIFE 作用域）。
  function renderUserRequirements(data) {
    const USER_REQ_NONE_MARKERS = ["无", "没有", "暂无", "不适用", "N/A", "n/a"];
    const box = $("user-requirements-block");
    if (!box) return;
    box.replaceChildren();
    const d = data && typeof data === "object" ? data : {};
    const raw = str(d.user_requirements).trim();
    const none = !raw || USER_REQ_NONE_MARKERS.indexOf(raw) >= 0;
    const carryover = !!d.user_requirements_carryover;
    const title = document.createElement("h2");
    title.textContent = "用户补充要求";
    const text = document.createElement("p");
    text.className = "owned-user-req-text";
    // 「无」态重审沿用：与 Word 报告同口径合成一句（测试线复核整改②：
    // 两端不得一个只有「无」一个带沿用说明）
    text.textContent = none ? (carryover ? "无（本次重审沿用原补充要求）" : "无") : raw;
    box.append(title, text);
    if (!none && carryover) {
      const carry = document.createElement("p");
      carry.className = "owned-muted owned-user-req-carry";
      carry.textContent = "（本次重审沿用原补充要求，未作修改）";
      box.append(carry);
    }
    show("user-requirements-block", true);
    // 「无」态没有可收的评语；未到 done 终态不下「模型没给结论」的判断
    //（processing 中评分卡还没跑，降级断言只在终态成立）
    if (none || d.status !== "done") return;
    const found = (Array.isArray(d.user_requirements_conclusions) ? d.user_requirements_conclusions : [])
      .filter((c) => c && typeof c.comment === "string" && c.comment);
    if (!found.length) {
      const missed = document.createElement("p");
      missed.className = "owned-muted owned-user-req-miss";
      missed.textContent = "本次模型未能就补充要求给出结论";
      box.append(missed);
      return;
    }
    // bbu 复核（2026-12-27）：评语原文带标记整段展示、不拆句不伪称逐条
    // 提取——小标题如实叫「含补充要求标记的评语」，不冒充「结论」
    const sub = document.createElement("p");
    sub.className = "owned-muted owned-user-req-subtitle";
    sub.textContent = "含补充要求标记的评语：";
    box.append(sub);
    for (const item of found) {
      const line = document.createElement("p");
      line.className = "owned-user-req-conclusion";
      const name = document.createElement("strong");
      name.textContent = (str(item.name) || "评分段") + "：";
      line.append(name, item.comment);
      box.append(line);
    }
  }
  // 补充要求长度预检（与后端 422 口径一致：超 2000 硬拒，不静默截断）
  function userRequirementsError(value) {
    const text = str(value).trim();
    if (text.length > 2000) return "补充要求最多 2000 字，当前 " + text.length + " 字，请精简后再提交。";
    return "";
  }
  function renderItemActions(reviewId, item) {
    const actions = capEl("div", "owned-item-actions");
    if (remEligible(item)) actions.append(toggleButton("补充参考", "rem", item.id, reviewId));
    if (askable(item)) {
      actions.append(toggleButton(item.status === "未找到" ? "继续讨论" : "问清楚一点", "ask", item.id, reviewId));
    }
    if (revEligible(item)) actions.append(toggleButton("AI 修改建议", "rev", item.id, reviewId));
    if (!actions.childElementCount) return null;
    const fragment = document.createDocumentFragment();
    fragment.append(actions, panelsBox(item.id, item.name || "检查项"));
    return fragment;
  }
  // 面板挂载：按内存里的展开态为每张检查项卡/AI 发现行挂载面板，再按已加载的
  // 对话/修改建议数据渲染内容（内容渲染只动面板内部，不碰输入框）
  function mountPanels(reviewId) {
    for (const box of document.querySelectorAll("[data-role='panels'][data-item-id]")) {
      const key = box.dataset.itemId;
      box.replaceChildren();
      if (expandedPanels.has("ask:" + key)) box.append(buildAskPanel(reviewId, key, box.dataset.name || ""));
      if (expandedPanels.has("rem:" + key)) box.append(buildRemPanel(key));
      if (expandedPanels.has("rev:" + key)) box.append(buildRevPanel(key));
    }
    for (const toggle of document.querySelectorAll("[data-role='toggle']")) {
      toggle.setAttribute("aria-expanded",
        expandedPanels.has(toggle.dataset.panelRole + ":" + toggle.dataset.panelKey) ? "true" : "false");
    }
    renderAllThreads();
    renderAllRemPanels(reviewId);
    renderAllRevPanels(reviewId);
  }
  // —— AI 发现的人工决定（确认/异议/恢复；观点类可讨论）——
  function findingActions(reviewId, finding, reload) {
    const actions = capEl("div", "owned-finding-actions");
    const submit = (status) => async (event) => {
      const row = event.currentTarget.closest(".owned-cap-row");
      const buttons = Array.from(row.querySelectorAll("button"));
      const snap = takeSnap();
      buttons.forEach((b) => { b.disabled = true; });
      try {
        const data = await request(ownedPath(reviewId, "/ai-finding/status"),
          {method: "POST", body: {finding_key: finding.finding_key, status}});
        if (!snapCurrent(snap)) return;             // 迟到响应：丢弃，不碰页面
        if (!data.ok) {
          notice(data.error || "操作失败，请重试");   // 服务端拒绝原因原样呈现
          buttons.forEach((b) => { b.disabled = false; });
          return;
        }
        await reload();                              // 重拉详情：卡片状态与物化条目以服务端为准
      } catch (e) {
        if (!snapCurrent(snap)) return;
        error(e);
        buttons.forEach((b) => { b.disabled = false; });
      }
    };
    // 确认+直达：先记下自动展开意图再确认，重渲后清单条目的修改建议面板自动亮起
    const submitAuto = (status, role) => async (event) => {
      const row = event.currentTarget.closest(".owned-cap-row");
      const buttons = Array.from(row.querySelectorAll("button"));
      const snap = takeSnap();
      buttons.forEach((b) => { b.disabled = true; });
      pendingAutoPanel = { key: finding.finding_key, role };
      try {
        const data = await request(ownedPath(reviewId, "/ai-finding/status"),
          {method: "POST", body: {finding_key: finding.finding_key, status}});
        if (!snapCurrent(snap)) return;
        if (!data.ok) {
          notice(data.error || "操作失败，请重试");
          pendingAutoPanel = null;
          buttons.forEach((b) => { b.disabled = false; });
          return;
        }
        await reload();
      } catch (e) {
        if (!snapCurrent(snap)) return;
        pendingAutoPanel = null;
        error(e);
        buttons.forEach((b) => { b.disabled = false; });
      }
    };
    const fact = !!finding.fact_type, status = finding.status;
    const ceLabel = finding.source_type === "ce_suggest";
    const blLabel = finding.source_type === "blind_candidate";
    if (!fact && status !== "disputed") {
      // 观点类（对您的影响）无原文可核：入口是讨论，不是确认
      actions.append(toggleButton("讨论这个观点", "ask", "opinion:" + finding.finding_key, reviewId));
      if (!finding.materialized && finding.anchor_verified) {
        // 老板拍板 2026-12-21：AI 发现直达修改建议——确认后自动展开清单条目
        // 的修改建议面板（pendingAutoPanel 在重渲时挂载）
        actions.append(actionButton("确认并生成修改建议", "owned-btn owned-btn-primary", submitAuto("confirmed", "rev")));
      }
    }
    if (fact && status !== "confirmed" && status !== "disputed") {
      // 改档建议/补盲候选（P0-2b+P1-1 老钱签认）：采纳/驳回，文案区分来源
      const primaryLabel = ceLabel ? "采纳建议（列入清单）" : blLabel ? "采纳（列入清单）" : "确认无误";
      const rejectLabel = ceLabel ? "驳回建议" : blLabel ? "不采纳" : "有异议";
      actions.append(actionButton(primaryLabel, "owned-btn owned-btn-primary", submit("confirmed")));
      actions.append(actionButton(rejectLabel, "owned-btn", submit("disputed")));
    } else if (status === "confirmed") {
      const withdrawLabel = ceLabel ? "撤回采纳" : blLabel ? "撤回采纳" : "有异议（撤回）";
      actions.append(actionButton(withdrawLabel, "owned-btn", submit("disputed")));
    } else if (status === "disputed") {
      // 事实类恢复确认（复活检查项）；观点类恢复已阅（不物化）
      const revive = fact || finding.materialized;
      const reviveLabel = (ceLabel || blLabel) ? "恢复候选" : (revive ? "恢复确认" : "恢复已阅");
      actions.append(actionButton(reviveLabel, "owned-btn", submit(revive ? "confirmed" : "viewed")));
    } else if (!fact) {
      // 观点类：默认已阅，仅提供异议入口（观点不物化、不可改写）
      actions.append(actionButton("有异议", "owned-btn", submit("disputed")));
    }
    return actions.childElementCount ? actions : null;
  }
  // —— 追问：每张「需关注」检查项卡内嵌提问输入 + 对话记录（本疑点范围）——
  function buildAskPanel(reviewId, key, name) {
    const panel = capEl("div", "owned-panel owned-ask-panel");
    panel.dataset.role = "ask-panel"; panel.dataset.itemId = key;
    const head = capEl("p", "owned-panel-head owned-muted"); head.dataset.role = "thread-head";
    const list = capEl("div", "owned-thread"); list.dataset.role = "thread";
    const followups = capEl("div", "owned-followups hidden"); followups.dataset.role = "followups";
    const status = capEl("p", "owned-inline-error hidden"); status.dataset.role = "ask-status";
    status.setAttribute("role", "status");
    const input = capEl("textarea", "owned-ask-input");
    input.rows = 3; input.placeholder = "例如：违约金风险大吗？";
    input.setAttribute("aria-label", `追问：${name}`);
    input.value = askDrafts.get(key) || "";   // 重渲染后回填未发送的草稿（仅内存）
    input.addEventListener("input", () => askDrafts.set(key, input.value));
    const send = actionButton("发送", "primary owned-send", () => sendAsk(reviewId, key, input));
    send.dataset.role = "ask-send";
    const actions = capEl("div", "owned-actions"); actions.append(send);
    panel.append(head, list, followups, status, input, actions);
    return panel;
  }
  const turnsFor = (key) => (thread && Array.isArray(thread.turns) ? thread.turns : [])
    .filter((t) => t && t.item_id === key);
  function renderAllThreads() {
    for (const panel of document.querySelectorAll("[data-role='ask-panel'][data-item-id]")) {
      const key = panel.dataset.itemId, turns = turnsFor(key);
      panel.querySelector("[data-role='thread-head']").textContent = `历史对话（${turns.length}轮）`;
      const list = panel.querySelector("[data-role='thread']"); list.replaceChildren();
      for (const turn of turns) list.append(renderTurn(turn));
      if (!turns.length) list.append(capEl("p", "owned-thread-empty", "这个疑点还没有对话记录。"));
      // 「还想问」建议 chips：取该疑点最近一轮成功回答（换行切分，最多 3 条）
      const latest = turns.slice().reverse().find((t) => t.state === "success" && t.answer && typeof t.answer === "object");
      const ideas = str(latest && latest.answer["还想问"]).split(/\n/).map((q) => q.trim()).filter(Boolean).slice(0, 3);
      const followups = panel.querySelector("[data-role='followups']");
      followups.replaceChildren(); followups.classList.toggle("hidden", !ideas.length);
      if (ideas.length) {
        followups.append(capEl("span", null, "不知道问什么？可以试试："));
        const field = panel.querySelector("textarea");
        const ul = document.createElement("ul");
        for (const idea of ideas) {
          const li = document.createElement("li");
          li.append(actionButton(idea, "owned-chip", () => {
            field.value = idea; askDrafts.set(key, idea); field.focus();
          }));
          ul.append(li);
        }
        followups.append(ul);
      }
    }
  }
  function renderTurn(turn) {
    const msg = capEl("div", "owned-msg");
    msg.dataset.turnItem = turn.item_id || "";
    let about = "关于：" + (turn.item_name || "");
    if (turn.source === "remediate") about += " · 补写";
    if (turn.source === "opinion") about += "（AI 观点）";
    msg.append(capEl("p", "owned-msg-about", about), capEl("p", "owned-msg-q", turn.question || ""));
    const answer = capEl("div", "owned-msg-ans");
    if (turn.state === "success" && turn.answer && typeof turn.answer === "object") {
      answer.append(renderAnswer(turn.answer, turn.raw_text || "", turn.quote_verified === true));
    } else if (turn.state === "processing") {
      answer.append(capEl("p", "owned-msg-state", "正在回答…"));
    } else if (turn.state === "failed") {
      // 失败原因原样呈现（含「追问结果未确认」）；对话记录里的失败轮不提供重发
      answer.append(capEl("p", "owned-msg-state", "这次没有答上来" + (turn.error ? `（${turn.error}）` : "")));
    }
    msg.append(answer);
    return msg;
  }
  const ANSWER_UNLOCATED = "未定位到原文";
  // 四段式呈现（共享版 renderAnswer 的 DOM 版；后端七键不动）：原文依据 /
  // 实际影响 / 建议改法 / 建议改写稿；未核验摘录不得呈现为已核实来源
  function renderAnswer(answer, raw, quoteVerifiedFlag) {
    const box = capEl("div", "owned-answer");
    const where = str(answer["原文在哪"]), impact = str(answer["问题是啥"]);
    const rewrite = str(answer["建议怎么改"]), draft = str(answer["改写稿"]);
    const verified = !!quoteVerifiedFlag && !!where && where !== ANSWER_UNLOCATED;
    if (where) {
      box.append(capEl("p", "owned-detail-label", "原文依据"));
      if (verified) {
        box.append(capEl("div", "owned-detail-note owned-muted", where));
      } else {
        box.append(capEl("div", "owned-detail-note owned-muted", ANSWER_UNLOCATED));
        if (where !== ANSWER_UNLOCATED) box.append(capEl("div", "owned-detail-note owned-muted", "（模型摘句未通过原文核验，已隐藏）"));
      }
    }
    box.append(capEl("p", "owned-detail-label", "实际影响"));
    if (impact) box.append(capEl("div", "owned-detail-note", impact));
    else if (raw) box.append(capEl("pre", "owned-raw", raw));   // raw_text 兜底保留（结构化失败不装正常）
    else box.append(capEl("div", "owned-detail-note owned-muted", "暂无"));
    box.append(capEl("p", "owned-detail-label", "建议改法"));
    if (rewrite) box.append(capEl("div", "owned-detail-note", rewrite));
    else if (!draft) box.append(capEl("div", "owned-detail-note owned-muted", "暂无"));
    if (draft && verified) {
      // 未核验原文时不展示可复制改写稿
      const block = capEl("div", "owned-rewrite");
      block.append(capEl("p", "owned-detail-label", "建议改写稿"), capEl("div", "owned-rewrite-text", draft));
      const row = capEl("div", "owned-actions");
      row.append(actionButton("复制改写稿", "owned-btn", (event) => copyRewrite(event.currentTarget, draft)),
        capEl("span", "owned-muted", "改写自上方原文摘句"));
      block.append(row, capEl("p", "owned-rewrite-hint", "复制前先对照原文核一遍（确认意思没跑偏）"));
      box.append(block);
    }
    return box;
  }
  async function copyRewrite(button, text) {
    let copied = false;
    try {
      await navigator.clipboard.writeText(text);
      copied = true;
    } catch (e) {
      // 非安全上下文（如局域网 http 访问）无 clipboard API：退回临时文本框
      const area = document.createElement("textarea");
      area.value = text; area.style.position = "fixed"; area.style.opacity = "0";
      document.body.append(area); area.select();
      try { copied = document.execCommand("copy"); } catch (e2) { copied = false; }
      area.remove();
    }
    button.textContent = copied ? "已复制 · 请核对后使用" : "复制失败，请手动选择复制";
    button.classList.add("copied");
    setTimeout(() => { button.textContent = "复制改写稿"; button.classList.remove("copied"); }, 2000);
  }
  function setAskStatus(panel, text, onRefresh) {
    const line = panel.querySelector("[data-role='ask-status']");
    line.replaceChildren(); line.classList.toggle("hidden", !text);
    if (!text) return;
    line.append(text);
    // 「结果未确认」只能刷新回看（重读对话记录，零发送）——不给会再次发送的按钮
    addMaybe(line, onRefresh ? actionButton("刷新回看", "owned-btn", onRefresh) : null);
  }
  async function loadThread(reviewId) {
    const snap = takeSnap(), seq = ++threadSeq;
    try {
      const data = await request(ownedPath(reviewId, "/ask/thread"));
      if (!snapCurrent(snap) || seq !== threadSeq) return;   // 迟到/过期响应丢弃
      thread = {turns: Array.isArray(data.turns) ? data.turns.filter((t) => t && typeof t === "object") : []};
      const reopened = autoExpand("ask", thread.turns.map((t) => t.item_id).filter(Boolean));
      if (reopened) mountPanels(reviewId); else renderAllThreads();
    } catch (e) { if (snapCurrent(snap) && seq === threadSeq) error(e); }
  }
  // 优先看服务端的结构化标记（unconfirmed / outcome）；旧记录或旧服务不带标记时
  // 退回文案匹配（受控文案固定含「未确认」）
  const askUncertain = (data) => data.unconfirmed === true || data.outcome === "unconfirmed"
    || /未确认|未落档/.test(str(data.error));
  async function sendAsk(reviewId, key, input) {
    const question = input.value.trim();
    const panel = input.closest("[data-role='ask-panel']");
    const button = panel.querySelector("[data-role='ask-send']");
    if (!question) { setAskStatus(panel, "请输入问题。"); return; }
    const snap = takeSnap(), op = (askSeqs.get(key) || 0) + 1;   // 同一检查项的后发请求作废先发的迟到结果
    askSeqs.set(key, op);
    button.disabled = true; input.disabled = true; setAskStatus(panel, "");
    const lookBack = () => { setAskStatus(panel, ""); loadThread(reviewId); };
    try {
      const data = await request(ownedPath(reviewId, "/ask"),
        {method: "POST", body: {item_id: key, question, request_id: newRequestId()}});
      if (!snapCurrent(snap) || askSeqs.get(key) !== op) return;   // 迟到响应：丢弃，不碰页面
      if (data.ok && (data.status === "completed" || data.status === "replayed")) {
        setAskStatus(panel, "");
      } else if (askUncertain(data)) {
        // 结果未确认/未落档：清掉输入框（问题已留在对话记录里），只给「刷新回看」
        input.value = ""; askDrafts.delete(key);
        setAskStatus(panel, data.error || "追问结果未确认，请稍后在对话记录中查看", lookBack);
      } else {
        setAskStatus(panel, data.error || "这次没有答上来");  // 确定失败：原因原样呈现，输入保留
      }
      await loadThread(reviewId);                             // 对话记录以服务端为准
    } catch (e) {
      if (!snapCurrent(snap) || askSeqs.get(key) !== op) return;
      if (e instanceof TypeError) {
        // 无应答（断网/服务不可达）：发送结果无法确认——同「未确认」处理，不诱导重发
        input.value = ""; askDrafts.delete(key);
        setAskStatus(panel, "网络异常，本次提问的结果未确认，请先刷新回看对话记录。", lookBack);
      } else error(e);
    } finally {
      if (askSeqs.get(key) === op) { button.disabled = false; input.disabled = false; }
    }
  }
  // —— 补写（remediate）：「未找到」条目查「写在别处」/ 出中性示范草稿 ——
  // 交互与文案移植自共享版 renderDraftEntry/renderRemediationResult；账户端点：
  // POST /remediate（retry_unconfirmed + request_id）、/remediate/edit 与
  // /remediate/adopt（必带 expected_draft）、GET /remediate/context/{index}。
  // 铁律：文本一律 textContent；每次用户主动发起带新操作编号（同一编号的重发
  // 由服务端判重只回看）；结果未确认只给「刷新回看」+ 显式「另起一次」，绝不
  // 自动原编号重发；重读详情走 detailReload（poll 登记的当前读口）。
  const REM_UNCONFIRMED = "上次补写结果未确认（处理超时），已发出的模型请求可能已计费；如需重新检查，请另起一次。";
  const REM_LEGAL = "AI 生成的示范文本。仅供参考，不构成法律意见。采用前请专业人士复核，并与您的实际交易情况核对。";
  const REM_EDITED_LEGAL = "基于 AI 示范文本，经您自行调整。仅供参考，不构成法律意见。采用前请专业人士复核，并与您的实际交易情况核对。";
  let detailReload = null;   // poll 每次渲染时登记自身；供「刷新回看」重读当前合同
  const remEntryFor = (itemId) => {
    const entry = remediations[itemId];
    return entry && typeof entry === "object" && entry.mode && entry.mode !== "error" ? entry : null;
  };
  const refreshDetail = async (reviewId) => {
    // 切合同后旧引用失效：只重读当前打开的这份（poll 内部还有 selection 守卫）
    if (currentReview === reviewId && typeof detailReload === "function") await detailReload();
  };
  const refreshRem = (reviewId, itemId) => {
    // 刷新回看：清掉本条目的旧提示（其余条目不动），重读详情以服务端为准
    if (itemId) remNotices.delete(itemId);
    return refreshDetail(reviewId);
  };
  function buildRemPanel(itemId) {
    const panel = capEl("div", "owned-panel owned-rem-panel");
    panel.dataset.role = "rem-panel"; panel.dataset.itemId = itemId;
    panel.append(capEl("p", "owned-muted", "正在读取…"));
    return panel;
  }
  function renderAllRemPanels(reviewId) {
    for (const panel of document.querySelectorAll("[data-role='rem-panel'][data-item-id]")) {
      const item = detailItems.find((it) => it.id === panel.dataset.itemId);
      if (item) renderRemPanel(reviewId, item, panel);
    }
  }
  function renderRemPanel(reviewId, item, panel) {
    panel.replaceChildren();
    const saved = remNotices.get(item.id);
    if (saved) {
      const line = capEl("p", saved.error ? "owned-inline-error" : "owned-inline-note");
      line.setAttribute("role", "status"); line.dataset.role = "rem-notice";
      line.append(saved.text);
      if (saved.refresh) line.append(actionButton("刷新回看", "owned-btn",
        () => refreshRem(reviewId, item.id)));
      panel.append(line);
    }
    if (remBusy.get(item.id)) {
      panel.append(capEl("p", "owned-muted",
        "正在结合整份合同检查：相关内容是否写在别处、是否已有替代安排……"));
      return;
    }
    const entry = remEntryFor(item.id);
    if (entry) { renderRemResult(reviewId, item, entry, panel); return; }
    const state = str(remediationStates[item.id]);
    if (state === "unconfirmed") {
      // 结果未确认：只给「刷新回看」与显式「另起一次」（带新操作编号；
      // 同一编号的重发由服务端判重只回看，不会二次扣额）
      const line = capEl("p", "owned-inline-note", REM_UNCONFIRMED);
      const row = capEl("div", "owned-actions");
      row.append(actionButton("刷新回看", "owned-btn", () => refreshRem(reviewId, item.id)),
        actionButton("另起一次重试", "owned-btn", () => remGenerate(reviewId, item, true)));
      panel.append(line, row,
        capEl("p", "owned-muted", "「另起一次」会再次调用模型；已发出的请求照常计额。"));
      return;
    }
    if (state === "processing") {
      const line = capEl("p", "owned-inline-note", "上一次补写请求仍在处理中，请稍后刷新回看。");
      line.append(actionButton("刷新回看", "owned-btn", () => refreshRem(reviewId, item.id)));
      panel.append(line);
      return;
    }
    if (state === "interrupted") {
      panel.append(capEl("p", "owned-inline-note",
        "上次补写已中断，已发出的模型请求可能已计费；可重新发起一次。"));
    } else if (state === "failed") {
      panel.append(capEl("p", "owned-inline-note", "上次补写没有成功。"));
    }
    // 空态/失败终态共用触发入口（每次点击都是新操作编号：服务端按新尝试处理）
    panel.append(capEl("p", "owned-muted",
      "系统未找到对应内容。AI 可分段检查并提供补充参考，请您对照整份合同核实。单份合同最多预留 36 次模型调用额度；长合同可能等待较久。"));
    panel.append(actionButton("看看怎么补", "owned-btn", () => remGenerate(reviewId, item, false)));
  }
  function renderRemResult(reviewId, item, entry, panel) {
    if (entry.mode === "guidance") {
      panel.append(capEl("p", "owned-detail-label", "行动指引（该类内容不宜由 AI 出示范文本）"));
      panel.append(capEl("div", "owned-detail-note", str(entry.guidance)));
      return;
    }
    if (entry.mode === "elsewhere") {
      const ew = entry.elsewhere && typeof entry.elsewhere === "object" ? entry.elsewhere : {};
      panel.append(capEl("p", "owned-muted", "以下原文可能与此项有关，请结合全文核对："));
      if (str(ew.summary)) panel.append(capEl("p", "owned-detail-note", str(ew.summary)));
      const quotes = Array.isArray(ew.quotes) ? ew.quotes.slice(0, 3) : [];
      quotes.forEach((quote, index) => {
        if (!str(quote)) return;
        panel.append(capEl("p", "owned-card-quote", `原文摘句：${quote}`));
        if (ew.context_available) panel.append(contextButton(reviewId, item, index));
      });
      panel.append(capEl("p", "owned-muted",
        "如果您仍觉得缺——可回到清单对该条目的说明再核对，或咨询专业人士。"));
      return;
    }
    if (entry.mode !== "draft") return;
    const dr = entry.draft && typeof entry.draft === "object" ? entry.draft : {};
    const draftText = str(dr.clause_draft);
    panel.append(capEl("p", "owned-detail-label", `补充草稿 · 关于：${item.name || ""}`));
    panel.append(capEl("p", "owned-muted", entry.user_edited ? REM_EDITED_LEGAL : REM_LEGAL));
    if (entry.adopted) {
      panel.append(capEl("p", "owned-inline-note",
        "已标记选用；合同原文件不会被修改。补入后建议重新提交审查确认。导出的报告会包含这版示范文本。"));
    }
    panel.append(capEl("div", "owned-rewrite-text", draftText));
    const blanks = Array.isArray(dr.blanks) ? dr.blanks.filter(Boolean) : [];
    if (blanks.length) panel.append(capEl("p", "owned-muted", `留空待填：${blanks.join("、")}`));
    if (str(dr.placement)) panel.append(capEl("p", "owned-muted", `常见位置参考：${dr.placement}`));
    const related = Array.isArray(dr.related) ? dr.related.filter(Boolean) : [];
    if (related.length) panel.append(capEl("p", "owned-muted", `关联条款：${related.join("；")}`));
    const row = capEl("div", "owned-actions");
    row.append(actionButton("复制示范文本", "owned-btn",
      (event) => copyRewrite(event.currentTarget, draftText)));
    row.append(actionButton("调整文本", "owned-btn",
      () => renderRemEditor(reviewId, item, draftText)));
    row.append(actionButton("继续讨论", "owned-btn", () => {
      expandedPanels.add("ask:" + item.id); collapsedPanels.delete("ask:" + item.id);
      mountPanels(reviewId);
      const input = document.querySelector(
        `[data-role='ask-panel'][data-item-id='${CSS.escape(String(item.id))}'] textarea`);
      if (input) input.focus();
    }));
    row.append(adoptButton(reviewId, item, entry, draftText));
    panel.append(row, capEl("p", "owned-muted", "复制前先对照原文核一遍（确认意思没跑偏）"));
  }
  function adoptButton(reviewId, item, entry, draftText) {
    // 标记选用必带 expected_draft（用户看到的那一版）：旧页面提交 → 409 如实呈现
    const button = actionButton(entry.adopted ? "已标记选用" : "标记选用", "owned-btn",
      async (event) => {
        if (entry.adopted) return;
        const self = event.currentTarget;
        self.disabled = true; self.textContent = "标记中…";
        const snap = takeSnap();
        try {
          await request(ownedPath(reviewId, `/items/${encodeURIComponent(item.id)}/remediate/adopt`),
            {method: "POST", body: {expected_draft: draftText}});
          if (!snapCurrent(snap)) return;
          await refreshDetail(reviewId);   // 已选定状态以服务端为准
        } catch (e) {
          if (!snapCurrent(snap)) return;
          notice(e.message || "标记失败，请重试");
          await refreshDetail(reviewId);   // 冲突时重读：面板呈现服务端当前草稿
        }
      });
    if (entry.adopted) { button.disabled = true; button.setAttribute("aria-pressed", "true"); }
    return button;
  }
  function contextButton(reviewId, item, index) {
    // 已保存摘句周围的有限原文（多处命中不猜位置）；纯读
    return actionButton("查看合同上下文", "owned-link-btn", async (event) => {
      const button = event.currentTarget, parent = button.parentNode;
      button.disabled = true;
      const snap = takeSnap();
      const put = (box) => {
        box.dataset.role = "rem-context";
        const old = parent.querySelector("[data-role='rem-context']");
        if (old) old.replaceWith(box); else parent.insertBefore(box, button.nextSibling);
      };
      try {
        const data = await request(ownedPath(reviewId,
          `/items/${encodeURIComponent(item.id)}/remediate/context/${encodeURIComponent(String(index))}`));
        if (!snapCurrent(snap)) return;
        const box = capEl("div", "owned-muted");
        if (data.status !== "verified") {
          box.append(capEl("p", null, data.status === "ambiguous"
            ? "摘句在合同多处出现，无法确定具体位置，请对照合同全文核对。"
            : "当前无法在合同中定位摘句，请对照合同全文核对。"));
        } else {
          box.append(capEl("p", null, (data.heading ? `所在条款：${data.heading}。` : "合同原文上下文。")
            + (data.truncated ? "仅显示局部，请结合全文核对。" : "请结合全文核对。")));
          const pre = document.createElement("pre");
          pre.className = "owned-evidence-snippet";
          const mark = document.createElement("mark");
          mark.textContent = data.match || "";
          pre.append(str(data.before), mark, str(data.after));
          box.append(pre);
        }
        put(box);
      } catch (e) {
        if (!snapCurrent(snap)) return;
        put(capEl("p", "owned-muted", e.message || "暂时无法读取合同上下文"));
      } finally {
        if (snapCurrent(snap)) button.disabled = false;
      }
    });
  }
  function renderRemEditor(reviewId, item, original) {
    const panel = document.querySelector(
      `[data-role='rem-panel'][data-item-id='${CSS.escape(String(item.id))}']`);
    if (!panel) return;
    panel.replaceChildren();
    const input = capEl("textarea", "owned-ask-input");
    input.rows = 5; input.maxLength = 6000; input.value = original;
    input.setAttribute("aria-label", `调整补充草稿：${item.name || ""}`);
    const errLine = capEl("p", "owned-inline-error hidden");
    errLine.setAttribute("role", "status");
    const actions = capEl("div", "owned-actions");
    const save = actionButton("保存调整", "owned-btn", async () => {
      const text = input.value.trim();
      if (!text) {
        errLine.textContent = "请输入参考文本"; errLine.classList.remove("hidden");
        return;
      }
      save.disabled = true; input.disabled = true;
      errLine.classList.add("hidden");
      const snap = takeSnap();
      try {
        await request(ownedPath(reviewId, `/items/${encodeURIComponent(item.id)}/remediate/edit`),
          {method: "POST", body: {clause_draft: text, expected_draft: original}});
        if (!snapCurrent(snap)) return;
        await refreshDetail(reviewId);   // 调整后的草稿以服务端为准
      } catch (e) {
        if (!snapCurrent(snap)) return;
        await refreshDetail(reviewId);   // 冲突时先重读服务端当前草稿
        notice(e.message || "保存失败，请重试");
        renderAllRemPanels(reviewId);    // 重读后按服务端状态重挂面板
      }
    });
    const cancel = actionButton("取消", "owned-btn", () => renderAllRemPanels(reviewId));
    actions.append(save, cancel);
    panel.append(capEl("p", "owned-detail-label", "自行调整参考文本（保存不会修改合同原文件）"),
      input, errLine, actions);
    input.focus();
  }
  async function remGenerate(reviewId, item, retry) {
    if (remBusy.get(item.id)) return;                     // 在途禁重复请求
    const snap = takeSnap(), op = (remSeqs.get(item.id) || 0) + 1;
    remSeqs.set(item.id, op);
    const token = {};
    remBusy.set(item.id, token);
    remNotices.delete(item.id);
    renderAllRemPanels(reviewId);                         // busy 文案
    try {
      const data = await request(ownedPath(reviewId, `/items/${encodeURIComponent(item.id)}/remediate`),
        {method: "POST", body: retry ? {retry_unconfirmed: true, request_id: newRequestId()}
                                     : {request_id: newRequestId()}});
      if (!snapCurrent(snap) || remSeqs.get(item.id) !== op) return;   // 迟到响应丢弃
      if (data && data.unconfirmed === true) {
        remNotices.set(item.id, {text: str(data.error) || REM_UNCONFIRMED, refresh: true});
      } else if (!data || data.ok === false) {
        // 确定失败（含「已提交过」回放/额度未开启）：原因原样呈现，不冒充成功
        remNotices.set(item.id, {text: str(data && data.error) || "这次没有生成成功", error: true});
      }
    } catch (e) {
      if (!snapCurrent(snap) || remSeqs.get(item.id) !== op) return;
      if (e instanceof TypeError) {
        // 无应答（断网/服务不可达）：发送结果无法确认——不自动原编号重发，
        // 只给「刷新回看」（服务端按任务状态呈现真实进度）
        remNotices.set(item.id, {text: "网络异常，本次补写的结果未确认，请刷新回看。", refresh: true});
      } else {
        remNotices.set(item.id, {text: e.message || "操作失败，请重试", error: true});
      }
    } finally {
      const running = remBusy.get(item.id);               // 只清自己的在途标记
      if (running === token) remBusy.delete(item.id);
    }
    renderAllRemPanels(reviewId);
    await refreshDetail(reviewId);                        // 结果/状态以服务端为准
  }
  // —— 修改建议：三卡（生成 / 选定 / 连带影响）——
  const VERSION_NOTE = "历史记录（版别不一致）：基于较早版本的合同正文，仅供历史参考，不冒充当前版别的结论。";
  const STALE_IMPACT_NOTE = "该结果对应您此前选定的版本，已过期。建议对新选定版本重新检查。";
  // 请求账本终态的如实文案（与后端 inflight / unconfirmed 返回的 message 同句）
  const REV_REQUEST_NOTE = {
    unknown: {revision: "上次生成结果未确认（处理超时），请在历史记录中查看状态",
      impact: "上次分析结果未确认（处理超时），请在历史记录中查看状态"},
    pending: {revision: "上次请求仍在处理中，请稍后刷新回看", impact: "上次请求仍在处理中，请稍后刷新回看"},
  };
  const REV_REFRESH_STATUSES = new Set(["unconfirmed", "inflight", "stale"]);
  function buildRevPanel(key) {
    const panel = capEl("div", "owned-panel owned-rev-panel");
    panel.dataset.role = "rev-panel"; panel.dataset.itemId = key;
    panel.append(capEl("p", "owned-muted", "正在读取…"));
    return panel;
  }
  const revFmtTime = (ts) => {
    try {
      const d = new Date(ts * 1000);
      return `${d.getMonth() + 1}月${d.getDate()}日 ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
    } catch (e) { return ""; }
  };
  function revButton(label, action, reviewId, item, primary, extra) {
    const button = actionButton(label, primary ? "owned-rev-btn owned-btn-primary" : "owned-rev-btn", () => {
      revTrigger(action, reviewId, item, extra);
    });
    if (revBusy.get(item.id)) button.disabled = true;   // 该检查项有写操作在途：禁重复请求
    return button;
  }
  function requestNote(reviewId, item, kind) {
    const entry = ((revisionStates.get(item.id) || {}).requests || {})[kind];
    if (!entry || !REV_REQUEST_NOTE[entry.outcome]) return null;
    const line = capEl("p", "owned-rev-line", REV_REQUEST_NOTE[entry.outcome][kind]);
    if (entry.outcome === "pending") {
      line.append(actionButton("刷新回看", "owned-rev-btn", () => loadRevisionStates(reviewId)));
    }
    return line;
  }
  function renderRevCards(reviewId, item, panel) {
    const data = revisionStates.get(item.id) || {};
    panel.replaceChildren();
    const notice = revNotices.get(item.id);
    if (notice) {
      const line = capEl("p", notice.error ? "owned-inline-error" : "owned-inline-note");
      line.setAttribute("role", "status"); line.dataset.role = "rev-notice";
      line.append(notice.text);
      addMaybe(line, notice.refresh ? actionButton("刷新回看", "owned-btn", () => {
        revNotices.delete(item.id); loadRevisionStates(reviewId);
      }) : null);
      panel.append(line);
    }
    if (data.readFail) {
      // 读取失败层：只重发 GET state（纯读库零消耗），绝不触发任何模型调用
      const line = capEl("p", "owned-rev-line", `暂时读不到您的方案记录：${data.readFail}`);
      line.append(actionButton("重新读取", "owned-rev-btn", () => loadRevisionStates(reviewId)));
      panel.append(line);
      return;
    }
    const sel = data.selected || null;
    const drafts = Array.isArray(data.drafts) ? data.drafts.filter((d) => d && typeof d === "object") : [];
    const imp = data.impact || null, remaining = data.remaining || {};
    const remR = Number(remaining.revision) || 0, remI = Number(remaining.impact) || 0;
    // 额度为 0 的原因：聚合状态带 enabled 时如实区分「未开启」与「已用完」；
    // 不带（旧服务）时两种情形前端无法区分，如实并列
    const enabled = data.enabled || {};
    const quotaWord = (isOpen) => isOpen === true ? "已用完" : isOpen === false ? "未开启" : "已用完或未开启";
    const busy = (revBusy.get(item.id) || {}).action || null;   // 在途操作：generate | impact | select
    // 刚收到「结果未确认 / 仍在处理 / 版本已变化」的写响应：此刻只给「刷新回看」，
    // 不出任何会再次触发的按钮（刷新回看后按服务端真实状态重新呈现）
    const held = !!(notice && notice.refresh);
    // 请求账本显示该类请求仍在处理：不再给触发按钮（避免在途时重复调用），只留说明 + 刷新回看
    const requests = data.requests || {};
    const pendingRevision = !!(requests.revision && requests.revision.outcome === "pending");
    const pendingImpact = !!(requests.impact && requests.impact.outcome === "pending");
    const cards = capEl("div", "owned-rev-cards");
    // 卡一：改写建议卡
    const card1 = capEl("div", "owned-rev-card");
    card1.append(capEl("p", "owned-rev-title", "✎ AI 修改建议"));
    if (busy === "generate") {
      card1.append(capEl("p", "owned-rev-line", "正在生成…"));
    } else if (!drafts.length && remR === 0) {
      card1.append(capEl("p", "owned-rev-line", `本合同的生成次数${quotaWord(enabled.revision)}。`));
    } else if (!drafts.length && !pendingRevision && !held) {
      // （该类请求仍在处理时不给触发按钮：说明见卡片底部的请求账本行）
      card1.append(revButton("生成修改建议", "generate", reviewId, item, true),
        capEl("p", "owned-rev-caption", `本合同还可生成 ${remR} 次`));
    }
    drafts.forEach((d, i) => {
      const head = (i === 0 ? "最新生成 · " : "此前生成 · ") + revFmtTime(d.created_at)
        + (d.is_selected ? " ● 您已从这批选定" : "");
      card1.append(capEl("p", "owned-rev-caption", head));
      if (d.version_changed) card1.append(capEl("p", "owned-rev-line", VERSION_NOTE));
      if (d.status === "ok") {
        (Array.isArray(d.versions) ? d.versions : []).forEach((v, vi) => {
          if (!v || typeof v !== "object") return;
          const selectedHere = !!(sel && sel.draft_id === d.draft_id && sel.stance === v.stance);
          const block = capEl("div", "owned-rev-version" + (selectedHere ? " owned-rev-selected" : ""));
          block.append(capEl("p", "owned-rev-version-title",
            `方案${["一", "二", "三"][vi] || vi + 1} · ${str(v.stance)}${selectedHere ? "（已选定）" : ""}`));
          block.append(capEl("p", "owned-rev-text", str(v.text)), capEl("p", "owned-rev-caption", `适用：${str(v.note)}`));
          const choose = revButton(selectedHere ? "已选定" : "选定这一版", "select", reviewId, item, false,
            {draft_id: d.draft_id, stance: str(v.stance)});
          choose.setAttribute("aria-pressed", selectedHere ? "true" : "false");
          block.append(choose);
          card1.append(block);
        });
        card1.append(capEl("p", "owned-rev-caption", `三版共同理由：${str(d.rationale)}`));
        const assumptions = Array.isArray(d.assumptions) ? d.assumptions : [];
        if (assumptions.length) {
          card1.append(capEl("p", "owned-rev-caption", "事实假设："));
          for (const assumption of assumptions) card1.append(capEl("p", "owned-rev-caption", `· ${assumption}`));
        }
        card1.append(capEl("p", "owned-rev-caption", str(d.declaration)));
      } else {
        // 降级态如实显示，不展示残缺方案；重试要花次数，先讲清楚
        card1.append(capEl("p", "owned-rev-line", "修改建议这次没有生成成功，已为您记录在案。"));
        if (!held && remR > 0 && i === 0 && !pendingRevision) {
          card1.append(revButton("再试一次", "generate", reviewId, item, false),
            capEl("p", "owned-rev-caption", `再试一次将消耗一次可用次数（剩 ${remR} 次）`));
        }
      }
    });
    if (remR === 0 && drafts.length) card1.append(capEl("p", "owned-rev-caption", `本合同的生成次数${quotaWord(enabled.revision)}。`));
    if (sel) card1.append(capEl("p", "owned-rev-caption", "导出的报告会包含您选定的方案"));
    addMaybe(card1, requestNote(reviewId, item, "revision"));
    // 卡二：选定卡
    const card2 = capEl("div", "owned-rev-card");
    card2.append(capEl("p", "owned-rev-title", "☑ 您选定的版本"));
    if (!sel) {
      card2.append(capEl("p", "owned-rev-line", "还没有选定。请从上方三版中选定一版。"));
    } else {
      const batch = drafts.find((d) => d.draft_id === sel.draft_id) || null;
      card2.append(capEl("p", "owned-rev-line",
        `已选定：${str(sel.stance)}版${batch ? `（${revFmtTime(batch.created_at)} 生成的那批）` : ""}`));
      if (sel.version_changed) card2.append(capEl("p", "owned-rev-line", VERSION_NOTE));
      card2.append(capEl("p", "owned-rev-caption", "选定只代表您的选择，不会自动修改合同，也不代表重新审查通过。"),
        capEl("p", "owned-rev-caption", "导出的报告会包含您选定的方案"));
    }
    // 卡三：牵连检查卡（选定 ≠ 分析：两个独立动作，分析由用户另点）
    const card3 = capEl("div", "owned-rev-card");
    card3.append(capEl("p", "owned-rev-title", "⛓ 改动会影响其他条款吗"));
    if (!sel) {
      // 未选定前置闸：有选定才能跑连带分析（后端同样校验，双保险）
      card3.append(capEl("p", "owned-rev-line", "请先在上方选定一版，再检查其他条款。"));
      const blocked = actionButton("检查其他条款", "owned-rev-btn", () => {});
      blocked.disabled = true;
      card3.append(blocked);
    } else if (busy === "impact") {
      card3.append(capEl("p", "owned-rev-line", "正在检查…"));
    } else if (!imp) {
      if (!pendingImpact && !held) {
        if (enabled.impact === false) {
          // 未开启（默认 0）：按钮不出，如实说明（codex 复核 ca7a49f：
          // 未开启却显示可点击按钮会诱导无效操作）
          card3.append(capEl("p", "owned-rev-caption", "检查次数未开启，请联系管理员"));
        } else if (remI === 0) {
          card3.append(capEl("p", "owned-rev-caption", "检查次数已用完"));
        } else {
          card3.append(revButton("检查其他条款", "impact", reviewId, item, true),
            capEl("p", "owned-rev-caption", `可用次数 ${remI}`));
        }
      }
    } else {
      const bound = imp.bound || {};
      const stale = bound.draft_id !== sel.draft_id || bound.stance !== sel.stance;
      if (stale) card3.append(capEl("p", "owned-rev-line", STALE_IMPACT_NOTE));
      if (imp.version_changed) card3.append(capEl("p", "owned-rev-line", VERSION_NOTE));
      if (imp.state === "ok" && !stale) {
        // 摘录与说明按下标对齐；缺任一侧不凑对（宁缺一条，不错配一条）
        const excerpts = Array.isArray(imp.excerpts) ? imp.excerpts : [];
        const findings = Array.isArray(imp.findings) ? imp.findings : [];
        excerpts.forEach((excerpt, i) => {
          const finding = findings.find((x) => x && x.index === i);
          if (!finding || !excerpt || typeof excerpt !== "object") return;
          const block = capEl("div", "owned-rev-finding");
          block.append(capEl("p", "owned-rev-caption", `▸ 第 ${i + 1} 条`));
          if (excerpt.excerpt_truncated) {
            block.append(capEl("p", "owned-rev-caption", "（本条款过长已按段摘录，非完整条款原文）"));
          }
          block.append(capEl("p", "owned-rev-text", `摘录：${str(excerpt.excerpt)}`));
          addMaybe(block, evidenceButton(reviewId, "", excerpt.clause_id));
          block.append(capEl("p", "owned-rev-caption", `说明：${str(finding.note)}`));
          card3.append(block);
        });
        if (excerpts.some((excerpt) => excerpt && excerpt.excerpt_truncated)) {
          card3.append(capEl("p", "owned-rev-caption", "本条款过长：相关内容已按段送审并摘录，摘录非完整条款原文。"));
        }
        const hiddenCount = Number(imp.hidden_findings) || 0;
        if (hiddenCount > 0) {
          card3.append(capEl("p", "owned-rev-caption", `有 ${hiddenCount} 条说明未通过安全检查，已如实隐藏。`),
            capEl("p", "owned-rev-caption", `牵连分析结果不完整（${hiddenCount} 条说明未通过安全检查）。`));
        }
        if (imp.notice) card3.append(capEl("p", "owned-rev-caption", str(imp.notice)));
      } else if (imp.state === "uncovered" && !stale) {
        // 两种「没查到」如实分开：材料缺失 ≠ 检索未命中
        card3.append(capEl("p", "owned-rev-line", imp.uncovered_code === "missing_source"
          ? "这份合同缺少可对照的完整内容，暂时无法检查其他条款。"
          : "检查过了：合同其他部分没有检索到与这处改动相关的条款。这不代表没有冲突。"));
        if (imp.uncovered_reason) card3.append(capEl("p", "owned-rev-caption", str(imp.uncovered_reason)));
      } else if (imp.state === "degraded") {
        card3.append(capEl("p", "owned-rev-line", "这次检查没有完成，已为您记录在案。"));
        if (!held && remI > 0 && !pendingImpact) {
          card3.append(revButton("再试一次", "impact", reviewId, item, false),
            capEl("p", "owned-rev-caption", `再试一次将消耗一次可用次数（剩 ${remI} 次）`));
        }
      } else if (remI > 0) {
        // 过期（对应此前选定的版本）等：出「重新检查」按钮；次数用完只留文案
        if (!pendingImpact && !held) {
          card3.append(revButton("检查其他条款", "impact", reviewId, item, true),
            capEl("p", "owned-rev-caption", `可用次数 ${remI}`));
        }
      } else {
        card3.append(capEl("p", "owned-rev-caption", `检查次数${quotaWord(enabled.impact)}`));
      }
    }
    addMaybe(card3, requestNote(reviewId, item, "impact"));
    cards.append(card1, card2, card3);
    panel.append(cards);
  }
  function renderAllRevPanels(reviewId) {
    for (const panel of document.querySelectorAll("[data-role='rev-panel'][data-item-id]")) {
      const item = detailItems.find((it) => it.id === panel.dataset.itemId);
      if (item) renderRevCards(reviewId, item, panel);
    }
  }
  async function loadRevisionStates(reviewId) {
    const ids = detailItems.filter(revEligible).map((it) => it.id);
    const snap = takeSnap(), seq = ++revSeq;
    const results = await Promise.all(ids.map((id) => request(ownedPath(reviewId, "/revision?item_id=" + encodeURIComponent(id)))
      .then((data) => ({id, data}), (e) => ({id, error: e}))));
    if (!snapCurrent(snap) || seq !== revSeq) return;       // 迟到/过期响应丢弃
    for (const result of results) {
      // 读取失败如实留在该检查项的面板里；会话失效已由 request() 收口（stale）
      revisionStates.set(result.id, result.error ? {readFail: result.error.message || "读取失败"} : result.data);
    }
    const active = [];
    for (const [id, state] of revisionStates) {
      if (!state.readFail && ((state.drafts && state.drafts.length) || state.selected || state.impact)) active.push(id);
    }
    if (autoExpand("rev", active)) mountPanels(reviewId); else renderAllRevPanels(reviewId);
  }
  function noteFromResponse(data) {
    const status = data && data.status;
    if (status === "ok" || status === "selected" || status === "uncovered") {
      // 成功态带版本/选定变化标记：明示这是之前版本/此前选定的结果
      const flags = [];
      if (data.version_changed) flags.push(VERSION_NOTE);
      if (data.selected_changed) flags.push(STALE_IMPACT_NOTE);
      return flags.length ? {text: flags.join(" ")} : null;
    }
    const message = str(data && data.message) || str(data && data.error) || "操作失败，请重试";
    return {text: message, error: true, refresh: REV_REFRESH_STATUSES.has(status)};
  }
  // 触发类 POST（用户显式点按）。返回后一律重读 GET state 渲染真实态（业务结果
  // 不在本地猜测）；非成功态的 message 原样放进该检查项的状态行；迟到响应丢弃。
  async function revTrigger(action, reviewId, item, extra) {
    if (revBusy.get(item.id)) return;                     // 在途禁重复请求
    const sel = (revisionStates.get(item.id) || {}).selected;
    if (action === "impact" && (!sel || !sel.draft_id)) return;
    const suffix = {generate: "/revision", select: "/revision/select", impact: "/impact"}[action];
    const body = {item_id: item.id};
    if (action === "select") Object.assign(body, {draft_id: extra.draft_id, stance: extra.stance});
    if (action === "impact") Object.assign(body, {draft_id: sel.draft_id});
    if (action !== "select") body.request_id = newRequestId();   // 每次用户主动发起一个新编号
    const snap = takeSnap(), token = {};
    revBusy.set(item.id, {action, token});
    renderAllRevPanels(reviewId);                         // busy 文案 + 按钮禁用
    let notice = null;
    try {
      const data = await request(ownedPath(reviewId, suffix), {method: "POST", body});
      if (!snapCurrent(snap)) return;
      notice = noteFromResponse(data);
    } catch (e) {
      if (!snapCurrent(snap)) return;
      notice = {text: e.message || "操作失败，请重试", error: true, refresh: false};
    } finally {
      const running = revBusy.get(item.id);               // 只清自己的在途标记
      if (running && running.token === token) revBusy.delete(item.id);
    }
    if (notice) revNotices.set(item.id, notice); else revNotices.delete(item.id);
    renderAllRevPanels(reviewId);
    await loadRevisionStates(reviewId);                   // 额度按合同汇总：全部检查项的状态一起重读
  }
  // 已归档记录移入独立档案区（owned_archive.html，顶栏入口）；工作台列表只看在审
  async function loadHistory() {
    try {
      const data = await request("/contracts");
      $("history").replaceChildren();
      const rows = data.reviews || [];
      // R6 首次使用引导：空列表给一句说明（DOM API + textContent，不拼 HTML）
      if (!rows.length) {
        const empty = document.createElement("p"); empty.className = "owned-muted";
        empty.textContent = "还没有审查记录，上传第一份合同后会显示在这里。";
        $("history").append(empty);
      }
      for (const row of rows) {
        const button = document.createElement("button"); button.type = "button"; button.className = "owned-history-item";
        button.dataset.reviewId = row.id;
        button.textContent = `${row.filename || "未命名合同"} · ${historyStatusLabel(row.status)}`;
        button.addEventListener("click", () => openReview(row.id, button)); $("history").append(button);
      }
    } catch (e) { error(e); }
  }
  // 重新审查：复用原合同全文+品类+立场（与上传同管线）。intake 建议换类
  // 时走既有 confirm 对话框（pending 机制与上传同源，带确认票重查）。
  async function reReview(id, opts) {
    opts = opts || {};
    if (busy) { notice("有审查在提交中，请稍候。"); return; }
    busy = true;
    try {
      const params = new URLSearchParams();
      if (opts.token) params.set("confirmation_token", opts.token);
      if (opts.category) params.set("category", opts.category);
      const query = params.toString() ? `?${params.toString()}` : "";
      const data = await request(`/contracts/${encodeURIComponent(id)}/rereview${query}`, {method:"POST"});
      if (data.status === "category_confirm") {
        pending = {rereview: id, token: data.confirmation_token, suggested: data.suggested_category,
                   originalCategory: opts.originalCategory || opts.category || ""};
        const proposed = categories.find((c) => c.id === data.suggested_category);
        const proposedLabel = proposed ? (proposed.stances.labels?.neutral || "中性（未声明）") : "";
        $("confirm-summary").textContent = (data.summary || "系统建议重新确认合同类型。") + (proposedLabel ? ` 切换类型后立场将变为“${proposedLabel}”。` : "");
        show("confirm-switch", !!proposed); if (proposed) $("confirm-switch").textContent = `切换为${proposed.label}`;
        $("confirm").showModal(); $("confirm-keep").focus();
        return;
      }
      if (data.status !== "uploaded" || !data.review_id) throw new Error("重新审查结果无效，请稍后重试。");
      notice("");
      await loadHistory();
      await openReview(data.review_id);
    } catch (e) { error(e); }
    finally { busy = false; }
  }
  async function archiveReview(id, archived) {
    // codex P2：await 前拍快照——等待期间切到别的审查时，A 的归档结果不得
    // 写到 B 的管理条上（迟到响应无副作用丢弃，只刷新列表）
    const snap = takeSnap();
    try {
      await request(`/contracts/${encodeURIComponent(id)}/archive`, {method:"POST", body:{archived}});
      if (!snapCurrent(snap)) { await loadHistory(); return; }
      notice(archived ? "已归档；在「已归档」里可以找回。" : "已恢复到列表。");
      setManageBar(id, true, archived);  // 就地更新按钮文案（归档↔取消归档）
      await loadHistory();
    } catch (e) { if (snapCurrent(snap)) error(e); }
  }
  // 删除确认弹窗（老板反馈 2026-12-19：window.confirm 换页面内 dialog）。
  let deleteTarget = null;
  function askDelete(id, filename) {
    deleteTarget = id;
    $("delete-confirm-text").textContent = `确定删除「${filename || "未命名合同"}」吗？`;
    $("delete-confirm").showModal(); $("delete-confirm-ok").focus();
  }
  async function deleteReview(id) {
    try {
      await request(`/contracts/${encodeURIComponent(id)}`, {method:"DELETE"});
      notice("已删除。");
      if (String(currentReview) === String(id)) {  // 正在看被删的那条：清场回上传页
        currentReview = null; show("detail", false); show("upload-form", true);
        setManageBar(null, false, false);
      }
      await loadHistory();
    } catch (e) { error(e); }
  }
  // 管理动作条（老板反馈 2026-12-19：重审/归档/删除放审查主位上部，立体按钮）。
  // 仅终态（done/error）可见；归档态按钮文案就地切换。
  function setManageBar(id, terminal, archived, canRereview) {
    show("review-manage", !!id && terminal);
    if (!id || !terminal) return;
    $("btn-archive").textContent = archived ? "取消归档" : "归档";
    // error 卷未存正文，重审必 422——仅 done 亮重审（审计 P3-a）
    $("btn-rereview").hidden = !canRereview;
  }
  async function openReview(id, button) {
    const current = ++selection; clearTimeout(timer); show("upload-form", false); show("detail", true);
    document.querySelectorAll(".owned-history-item").forEach((b) => b.removeAttribute("aria-current"));
    if (button) button.setAttribute("aria-current", "true");
    invalidateExport();  // 旧导出立即失效：释放锁、清旧提示，按钮交给新流程
    closeEvidenceDialog();  // 切合同关原文弹窗并清内容（codex 组1）
    resetInteraction();  // 切合同：上一份的对话/草案/影响分析/提问草稿/展开态全部作废
    currentReview = id; show("export-actions", false); $("export-report").disabled = true;
    setManageBar(null, false, false);  // 新详情：管理条等终态再亮
    $("items").replaceChildren(); $("capabilities").replaceChildren();
    const reqBox = $("user-requirements-block"); if (reqBox) reqBox.replaceChildren();  // 切合同清上一份的补充要求区块
    $("detail-title").textContent = "正在加载";
    const toc = $("detail-toc"); if (toc) { toc.replaceChildren(); toc.classList.add("hidden"); }  // 切合同收起本页目录
    $("detail-status").textContent = ""; $("detail-precheck").textContent = "";
    $("detail-stage").textContent = ""; $("detail-stance").textContent = "";
    if ($("detail-progress")) show("detail-progress", false);  // 切合同先收起进度条
    async function poll() {
      detailReload = poll;   // 登记当前读口：供补写等「刷新回看」类动作重读当前合同
      try {
        const data = await request("/contracts/" + encodeURIComponent(id));
        if (current !== selection) return;
        $("detail-title").textContent = data.filename || "审查结果";
        $("detail-status").textContent = data.status === "done" ? "审查已完成" : data.status === "error" ? "审查未完成，请重新提交。" : "审查进行中…";
        // 2B 收口：详情拿到服务端终态时，只回写**同一审查记录**的侧栏行
        // （成功/失败都同步，无需手动刷新）。守卫链：上方 current!==selection
        // 已丢弃切换记录/退出后的迟到响应；此处再限定行内记录 id 与本次
        // 详情一致；会话失效由 request() 的 stale 抛错承接，不会走到这里。
        if (data.status === "done" || data.status === "error") {
          const historyRow = document.querySelector(
            '.owned-history-item[data-review-id="' + CSS.escape(String(id)) + '"]');
          if (historyRow) historyRow.textContent =
            `${data.filename || "未命名合同"} · ${historyStatusLabel(data.status)}`;
        }
        const pre = data.precheck;
        $("detail-precheck").textContent = pre?.performed === true ? "已执行预审" : pre?.performed === false ? `未执行预审（${pre.skip_reason || "原因未知"}）` : "预审状态未知";
        // 阶段进度（参考版阶段语义接回）：预审/分段节点级进度独立于完成态
        $("detail-stage").textContent = data.stage ? `进度：${STAGE_LABEL[data.stage] || data.stage}` : "";
        renderProgress(data.status, data.stage, data.completion);
        renderUserRequirements(data);  // 卡 A：补充要求区块（原文/沿用标注/结论收集）随每次详情读口刷新
        setManageBar(id, data.status === "done" || data.status === "error", !!data.archived,
                     data.status === "done");
        $("review-manage").dataset.category = data.category || "";
        $("detail-stance").textContent = data.stance_declaration || "";
        // 导出入口仅对已完成条目开放（未完成不可点 = 不可导出）
        const exportable = data.status === "done";
        show("export-actions", exportable); $("export-report").disabled = !exportable;
        // 补写状态先行接收（条目卡渲染的入口按钮要据此决定是否出现：
        // 「未找到 + 已有草稿」才显示「继续讨论」），再渲染清单
        remediations = (data.remediations && typeof data.remediations === "object"
          && !Array.isArray(data.remediations)) ? data.remediations : {};
        remediationStates = (data.remediation_states && typeof data.remediation_states === "object"
          && !Array.isArray(data.remediation_states)) ? data.remediation_states : {};
        $("items").replaceChildren();
        if (data.status === "done") {
          // R4/FB-07 详情页报告化：数据同源（items API/DOCX 生成器零改动），
          // 仅渲染层对齐 DOCX 报告版式——顶部档位汇总横幅 + 条目卡片化
          // （档位徽标/正文突出/引句弱化），风险优先排序（JS sort 稳定，
          // 同档位保持 API 原序）。如实边界：现数据无独立条款定位字段，
          // 不做示意稿中的"条款右上角"元素（字段不存在不硬造）。
          const items = (Array.isArray(data.items) ? data.items : []).slice();
          const counts = {};
          for (const item of items) {
            const cls = STATUS_CLASS[item.status];
            if (cls) counts[item.status] = (counts[item.status] || 0) + 1;
          }
          const banner = document.createElement("div"); banner.className = "owned-report-banner";
          for (const status of STATUS_ORDER) {
            const badge = document.createElement("span");
            badge.className = `owned-badge owned-badge-${STATUS_CLASS[status]}`;
            badge.textContent = `${status} ${counts[status] || 0}`;
            banner.append(badge);
          }
          const summary = document.createElement("p"); summary.className = "owned-report-summary";
          // P1-05 复验整改：汇总与徽标同源计数、按 STATUS_ORDER 迭代
          // （红线进汇总；各档合计恒等于总数）。B01 整改：已争议撤回退出
          // 当前风险统计（同 Word 口径），不计入总数避免合计不等
          const active = items.filter((it) => it.status !== "已争议撤回");
          const withdrawnN = items.length - active.length;
          summary.textContent = `共 ${active.length} 条审查项：` + STATUS_ORDER.map(
            (st) => `${st} ${counts[st] || 0}`).join(" · ")
            + (withdrawnN ? ` · 已争议撤回 ${withdrawnN} 项（历史留痕）` : "");
          banner.append(summary);
          $("items").append(banner);
          items.sort((a, b) => {
            const ra = STATUS_ORDER.indexOf(a.status), rb = STATUS_ORDER.indexOf(b.status);
            return (ra === -1 ? STATUS_ORDER.length : ra) - (rb === -1 ? STATUS_ORDER.length : rb);
          });
          for (const item of items) {
            const cls = STATUS_CLASS[item.status] || "notfound";
            const card = document.createElement("div");
            card.className = `owned-item owned-card owned-card-${cls}`;
            const head = document.createElement("div"); head.className = "owned-card-head";
            const badge = document.createElement("span");
            badge.className = `owned-badge owned-badge-${cls}`;
            badge.textContent = typeof item.status === "string" ? item.status : "";
            const name = document.createElement("strong"); name.textContent = item.name || item.id || "检查项";
            head.append(badge, name); card.append(head);
            if (item.note) {
              const note = document.createElement("p"); note.className = "owned-card-note";
              note.textContent = item.note; card.append(note);
            }
            if (item.quote_context) {
              // 宽窗上下文+两层高亮（老板反馈 2026-12-21：关键词级高亮不完整，
              // 范围应以「句」为界）。offset 定位不猜；句界=。；！？与换行。
              // 两层：命中所在整句黄底（问题范围），命中词句内加粗下划线（触发点）。
              const quote = document.createElement("blockquote"); quote.className = "owned-card-quote";
              const ctx = String(item.quote_context);
              const hit = String(item.quote_hit || "");
              const off = Number(item.quote_hit_offset);
              const BOUND = "。；！？!?;\n";
              if (hit && Number.isInteger(off) && off >= 0 && ctx.slice(off, off + hit.length) === hit) {
                const hitEnd = off + hit.length;
                let sentStart = off;
                while (sentStart > 0 && !BOUND.includes(ctx[sentStart - 1])) sentStart--;
                let sentEnd = hitEnd;
                while (sentEnd < ctx.length && !BOUND.includes(ctx[sentEnd])) sentEnd++;
                if (sentEnd < ctx.length) sentEnd++;  // 句读符归入句子
                quote.append(`原文：${ctx.slice(0, sentStart)}`);
                const sentence = document.createElement("mark"); sentence.className = "owned-quote-sentence";
                sentence.textContent = ctx.slice(sentStart, off);
                const core = document.createElement("strong"); core.className = "owned-quote-hit";
                core.textContent = hit;
                sentence.append(core, ctx.slice(hitEnd, sentEnd));
                quote.append(sentence, ctx.slice(sentEnd));
              } else {
                quote.textContent = `原文：${ctx}`;
              }
              card.append(quote);
            } else if (item.quote) {
              const quote = document.createElement("blockquote"); quote.className = "owned-card-quote";
              quote.textContent = `原文：${item.quote}`; card.append(quote);
            }
            // 入口与面板位（追问 / 修改建议）：data-item-id 供面板挂载与清单内跳转定位
            if (item.id) card.dataset.itemId = item.id;
            addMaybe(card, renderItemActions(id, item));
            $("items").append(card);
          }
        }
        detailItems = data.status === "done" ? (Array.isArray(data.items) ? data.items.filter((it) => it && it.id) : []) : [];
        // 刷新恢复：已有补充参考或补写任务在途/未确认的条目自动展开面板
        //（恢复出来的内容必须看得见）
        const remActive = Object.keys(remediationStates)
          .filter((k) => remediationStates[k] === "unconfirmed" || remediationStates[k] === "processing")
          .concat(Object.keys(remediations).filter((k) => {
            const entry = remediations[k];
            return entry && typeof entry === "object" && entry.mode && entry.mode !== "error";
          }));
        autoExpand("rem", remActive);
        mountPanels(id);  // 重渲染后按内存里的展开态恢复面板（提问草稿随 askDrafts 回填）
        if (data.status === "done") {
          // P1-2 降级横幅（codex P2 移位）：置于详情头部（管理条上方），
          // 不随清单滚动沉底；仅终态终判
          const banner = $("degrade-banner");
          if (banner) {
            const ai = data.ai || {};
            if (ai.observation_degraded) {
              banner.classList.remove("hidden", "owned-degrade-banner--partial");
              banner.textContent = "本次审查 AI 观点层未完整产出（模型调用失败或解析失败），以下结果以规则底线检为准；建议稍后重新审查补全 AI 观察。";
            } else if (ai.observation_partial_degraded) {
              // 横幅分级（老钱聚焦令）：观察层健康但异议/核实单腿失败 → 黄横幅
              banner.classList.add("owned-degrade-banner--partial");
              banner.classList.remove("hidden");
              banner.textContent = "部分 AI 模块本次未产出（异议或核实层失败），相关内容缺失；已产出的结果不受影响。";
            } else {
              banner.classList.add("hidden");
              banner.classList.remove("owned-degrade-banner--partial");
            }
          }
          renderCapabilities(id, data, poll);
          if (pendingAutoMount) {  // codex P2：自动展开的消费晚于首次挂载，补挂一次
            pendingAutoMount = false;
            mountPanels(id);
          }
          // 刷新恢复：对话记录 + 修改建议聚合状态（纯读；以服务端为准）
          await Promise.all([loadThread(id), loadRevisionStates(id)]);
        }
        if (data.status === "processing") timer = setTimeout(poll, 2000);
      } catch (e) { if (current === selection) error(e); }
    }
    await poll();
  }
  // 本人报告导出（专用路径：二进制响应，不走 request() 的 JSON 解析）。
  // 并发纪律（Codex 双审）：捕获 session+generation+selection+review 与
  // 唯一操作序号，**每次 await 之后、任何提示/下载动作之前**复核；过期
  // 一律无副作用丢弃（不落提示、不创建 URL、不清当前会话）；finally 只
  // 清自己的锁并按当前状态恢复按钮。
  async function exportReport() {
    if (exportingId) return;                       // 在途禁重复请求
    const snapshot = session, epoch = generation, startSelection = selection;
    const id = currentReview, button = $("export-report");
    if (!snapshot || !id) return;
    const op = ++exportSeq;
    // AbortController：切合同/登出/清场时中止在途 fetch（含响应正文读取中），
    // 旧请求不再占用锁或延迟失效判定
    exportCtl = typeof AbortController === "function" ? new AbortController() : null;
    exportingId = id; button.disabled = true; notice("正在生成报告…");
    const stale = () => epoch !== generation || snapshot !== session
      || startSelection !== selection || currentReview !== id || op !== exportSeq;
    try {
      const res = await fetch("/api/local-accounts/contracts/" + encodeURIComponent(id) + "/export",
        {method: "GET", headers: {"X-CSRF-Token": snapshot.csrf_token},
         credentials: "same-origin", cache: "no-store",
         signal: exportCtl ? exportCtl.signal : undefined});
      if (stale()) return;                         // 迟到响应：无副作用丢弃
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        if (stale()) return;                       // 迟到错误不得清当前会话
        if (res.status === 401 || (res.status === 403 && data.detail === "请求验证失败")) {
          setSession(null); notice("会话已失效，请重新登录。"); return;
        }
        notice(typeof data.detail === "string" ? data.detail
          : res.status === 404 ? "该审查记录不存在或已过期。"
          : "报告导出失败，请稍后重试。");
        return;
      }
      // 杜绝把 HTML/JSON 错误页误存为 DOCX：媒体类型精确匹配 + ZIP 魔数双重校验
      const type = (res.headers.get("Content-Type") || "").split(";")[0].trim().toLowerCase();
      const buf = await res.arrayBuffer();
      if (stale()) return;                         // 正文迟到：不下载旧报告
      const head = new Uint8Array(buf.slice(0, 2));
      if (type !== DOCX_TYPE || head[0] !== 0x50 || head[1] !== 0x4b) {
        notice("返回内容不是有效的报告文件，已放弃保存。"); return;
      }
      // URL 创建与文件名解码都在受保护窗口内；异常即时释放已创建的 URL
      try {
        releaseReportUrl();
        reportUrl = URL.createObjectURL(new Blob([buf], {type: DOCX_TYPE}));
        const link = document.createElement("a");
        let name = "审查报告.docx";
        const named = /filename\*=UTF-8''([^;]+)/i.exec(res.headers.get("Content-Disposition") || "");
        if (named) { try { name = decodeURIComponent(named[1]) || name; } catch (e) { name = "审查报告.docx"; } }
        link.href = reportUrl; link.download = name;
        document.body.append(link); link.click(); link.remove();
        if (stale()) { releaseReportUrl(); return; }  // 已下载但状态已变：不留 URL
        notice("报告已导出。");
        reportTimer = setTimeout(releaseReportUrl, 10000);  // 下载已触发，及时释放
      } catch (e) {
        releaseReportUrl();                        // 异常路径不留悬空 Blob URL
        notice("报告导出失败，请稍后重试。");
      }
    } catch (e) {
      if (!stale()) notice("报告导出失败，请检查本机服务后重试。");
    } finally {
      if (op === exportSeq && exportingId === id) {  // 只清自己的锁
        exportingId = null;
        if (!stale()) button.disabled = false;       // 依当前状态恢复按钮
      }
    }
  }
  $("export-report").addEventListener("click", exportReport);
  // 点击持久亮显（老板反馈 2026-12-21 二轮）：清单条目与能力区条目一次只亮
  // 一条；点按钮等交互不拦截（亮显随冒泡设置，按钮动作照常）。
  // 零动画纪律：亮显是静态轮廓切换，无 transition。
  const highlightHandler = (event) => {
    const row = event.target.closest(".owned-cap-row, .owned-item");
    if (!row || !row.dataset.capId && !row.classList.contains("owned-item")) return;
    document.querySelectorAll(".owned-cap-active").forEach((el) => el.classList.remove("owned-cap-active"));
    row.classList.add("owned-cap-active");
    activeCapSelector = row.classList.contains("owned-item")
      ? '.owned-item[data-item-id="' + CSS.escape(String(row.dataset.itemId || "")) + '"]'
      : '[data-cap-id="' + CSS.escape(String(row.dataset.capId)) + '"]';
  };
  $("capabilities").addEventListener("click", highlightHandler);
  $("items").addEventListener("click", highlightHandler);
  function makePayload(snapshot, choice, token) {
    const form = new FormData();
    if (snapshot.file) form.append("file", snapshot.file); else form.append("pasted_text", snapshot.text);
    form.append("category", choice);
    if (token) form.append("confirmation_token", token); else form.append("stance", snapshot.stance);
    // 卡 A：补充要求只随首次建任务请求携带；确认分支不重收（与后端同口径
    // ——确认=同一卷宗继续，重发第二次值会给「改基准」留口子）
    if (!token && typeof snapshot.requirements === "string" && snapshot.requirements.trim()) {
      form.append("user_requirements", snapshot.requirements.trim());
    }
    return form;
  }
  async function submit(snapshot, choice, ticket) {
    if (busy) return; const epoch = generation, submittingSession = session; busy = true; $("submit").disabled = true; notice("");
    try {
      const data = await request("/contracts/upload", {method:"POST", body:makePayload(snapshot, choice, ticket)});
      if (data.status === "category_confirm") {
        pending = {snapshot, token:data.confirmation_token, suggested:data.suggested_category};
        const proposed = categories.find((c) => c.id === data.suggested_category);
        const proposedLabel = proposed ? (proposed.stances.labels?.neutral || "中性（未声明）") : "";
        $("confirm-summary").textContent = (data.summary || "系统建议重新确认合同类型。") + (proposedLabel ? ` 切换类型后立场将变为“${proposedLabel}”。` : "");
        show("confirm-switch", !!proposed); if (proposed) $("confirm-switch").textContent = `切换为${proposed.label}`;
        $("confirm").showModal(); $("confirm-keep").focus(); return;
      }
      if (data.status !== "uploaded" || !data.review_id) throw new Error("上传结果无效，请刷新记录后确认。");
      $("upload-form").reset(); renderStances(); await loadHistory();
      if (epoch !== generation || submittingSession !== session) return;
      await openReview(data.review_id);
    } catch (e) { error(e); }
    finally { if (epoch === generation && submittingSession === session) { busy = false; $("submit").disabled = !categories.length; } }
  }
  // FB-06：登录失败表单内联错误行（红字/aria-live）——后端 detail 原文
  // 展示；输入即清空旧错误；顶部 #message 全局提示条保留不动。
  const loginError = (text) => {
    const line = $("login-error");
    line.textContent = text;
    line.hidden = !text;
  };
  $("username").addEventListener("input", () => loginError(""));
  $("password").addEventListener("input", () => loginError(""));
  $("login").addEventListener("submit", async (event) => {
    event.preventDefault(); const button = event.currentTarget.querySelector("button"); if (button.disabled) return; button.disabled = true;
    loginError("");
    try { const value = await request("/login", {method:"POST", body:{username:$("username").value, password:$("password").value}}); setSession(value); loginError(""); channel?.postMessage("changed"); }
    catch (e) { if (!e.stale) loginError(e.message || "登录失败，请重试"); }
    finally { $("password").value = ""; button.disabled = false; }
  });
  $("logout").addEventListener("click", async () => { try { await request("/logout", {method:"POST"}); setSession(null); channel?.postMessage("changed"); } catch (e) { error(e); } });
  $("category").addEventListener("change", renderStances);
  $("upload-form").addEventListener("submit", (event) => {
    event.preventDefault(); const file = $("file").files[0], text = $("text").value.trim();
    if (!!file === !!text) { notice("请选择文件或粘贴正文，两者只能选择一项。"); return; }
    if (!$("category").value || !$("stance").value) { notice("请先选择有效的合同类型和立场。"); return; }
    // 卡 A：补充要求长度预检（超 2000 阻止提交，口径与后端 422 一致）
    const requirements = $("user-requirements") ? $("user-requirements").value : "";
    const reqError = userRequirementsError(requirements);
    if (reqError) { notice(reqError); return; }
    submit({file, text, category:$("category").value, stance:$("stance").value, requirements}, $("category").value, "");
  });
  function confirm(useSuggestion) {
    if (!pending) return; const current = pending; pending = null; $("confirm").close();
    if (current.rereview) { reReview(current.rereview, {token: current.token, originalCategory: current.originalCategory, category: useSuggestion ? current.suggested : current.originalCategory}); return; }
    submit(current.snapshot, useSuggestion ? current.suggested : current.snapshot.category, current.token);
  }
  $("confirm-switch").addEventListener("click", () => confirm(true)); $("confirm-keep").addEventListener("click", () => confirm(false));
  $("confirm-cancel").addEventListener("click", () => $("confirm").close()); $("confirm").addEventListener("close", () => { pending = null; });
  // 「新审查」= 离开当前合同：与切合同同口径清场（对话/草案/影响分析/提问草稿不留在页面里）
  // 审查主位管理条（老板反馈 2026-12-19：重审/归档/删除立体按钮+删除弹窗确认）
  $("btn-rereview").addEventListener("click", () => {
    if (currentReview) reReview(currentReview, {originalCategory: $("review-manage").dataset.category || ""});
  });
  $("btn-archive").addEventListener("click", () => {
    if (currentReview) archiveReview(currentReview, $("btn-archive").textContent !== "取消归档");
  });
  $("btn-delete").addEventListener("click", () => {
    if (currentReview) askDelete(currentReview, $("detail-title").textContent);
  });
  $("delete-confirm-cancel").addEventListener("click", () => $("delete-confirm").close());
  $("delete-confirm").addEventListener("close", () => { deleteTarget = null; });
  $("delete-confirm-ok").addEventListener("click", () => {
    $("delete-confirm").close();
    if (deleteTarget) deleteReview(deleteTarget);
  });
  $("new-review").addEventListener("click", () => {
    invalidateExport(); selection++; clearTimeout(timer); resetInteraction(); currentReview = null;
    $("items").replaceChildren(); $("capabilities").replaceChildren();
    const reqBox = $("user-requirements-block"); if (reqBox) reqBox.replaceChildren();  // 卡 A：补充要求区块随切场清空
    show("detail", false); show("upload-form", true);
    // 空态点击也要有回音（老板反馈 2026-12-19：无审查时点「新审查」页面零变化
    // 像失灵）——明确告知下一步动作，并把上传表单滚进视野
    notice("已准备好开始新审查：请在下方选择合同类型与立场，然后上传合同。");
    $("upload-form").scrollIntoView({block: "start"});   // 零动画纪律：不用 smooth
  });
  // 其他标签页的账户变化广播 = 明确的会话事件：除 setSession 外还要清掉已输入的口令
  // （setSession 只豁免「未登录→未登录」的启动探测，这条清场路径保持原样）
  if (channel) channel.onmessage = () => { setSession(null); $("password").value = ""; notice("账户状态已在其他页面变化，请重新登录。"); };
  request("/session").then(setSession).catch((e) => { if (!e.stale) setSession(null); })
    .finally(() => { $("login").querySelector("button").disabled = false; });
})();

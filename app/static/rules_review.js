/* Local, account-bound candidate review; it never publishes effective rules. */
(() => {
  const $ = (id) => document.getElementById(id);
  const accounts = window.AgentLocalAccounts;
  let versions = [], selected = null, detailSeq = 0, listSeq = 0, catalogSeq = 0, listLoading = false, nextBefore = null, pendingSubmission = null, previousUser = null, decisionPending = false;
  let releaseEnabled = false, releaseTargets = [], pendingRollback = null, validationBlocked = true, validationRunning = false;
  // R3/FB-03 批次三：规则审核对话框 Tab 化（原生实现）——初始化基线
  // （仅管理员）/ 提交候选 / 审核队列 / 版本与回滚（发布试验开启的管理
  // 员）。按钮显隐沿用既有角色与 releaseEnabled 判断；默认落点=管理员
  // 「审核队列」/普通用户「提交候选」（与工作流优先级一致，切换仅
  // hidden toggle）。
  const RULE_TABS = [
    {button: "rule-tab-init", panel: "rule-review-init", allowed: () => currentUser().role === "admin"},
    {button: "rule-tab-candidates", panel: "rule-review-form", allowed: () => true},
    {button: "rule-tab-queue", panel: "rule-review-queue-section", allowed: () => true},
    {button: "rule-tab-release", panel: "rule-release-section", allowed: () => releaseEnabled},
  ];
  let activeRuleTab = "rule-review-form";
  function syncRuleTabs() {
    const user = currentUser();
    const hintUser = $("rule-tab-hint-user"), hintAdmin = $("rule-tab-hint-admin");
    if (hintUser && hintAdmin) {
      hintUser.classList.toggle("hidden", !!user && user.role === "admin");
      hintAdmin.classList.toggle("hidden", !user || user.role !== "admin");
    }
    if (!user) return;
    for (const tab of RULE_TABS) {
      const allowed = tab.allowed();
      $(tab.button).classList.toggle("hidden", !allowed);
      // 角色变化后落在不可用 Tab → 回「提交候选」（普通用户默认落点）
      if (!allowed && activeRuleTab === tab.panel) activeRuleTab = "rule-review-form";
    }
    for (const tab of RULE_TABS) {
      $(tab.panel).classList.toggle("hidden", tab.panel !== activeRuleTab);
      $(tab.button).classList.toggle("account-tab-active", tab.panel === activeRuleTab);
    }
  }
  for (const tab of RULE_TABS) {
    $(tab.button).addEventListener("click", () => { activeRuleTab = tab.panel; syncRuleTabs(); });
  }
  const show = (id, visible) => $(id).classList.toggle("hidden", !visible);
  function setValidationBlocked(value, reason = "unknown") {
    validationBlocked = value;
    $("rule-validation-block-warning").textContent = reason === "running"
      ? "其他规则测试正在进行，完成后可审核通过或发布。"
      : reason === "blocked" ? "规则测试已暂停，请联系管理员检查此前测试进程及工作区。"
      : "规则测试状态尚未确认，请稍候或联系管理员检查。";
    show("rule-validation-block-warning", value);
    if (value) {
      $("rule-review-validate").disabled = true;
      $("rule-review-decision").querySelector('[value="approve"]').disabled = true;
    } else if (selected) {
      $("rule-review-validate").disabled = validationRunning || ["测试中", "已退回", "基线已变化", "测试已中断，请检查后恢复"].includes(selected.status);
      $("rule-review-decision").querySelector('[value="approve"]').disabled = validationRunning || decisionPending || !selected.reviewable;
    }
  }
  const message = (text) => { $("rule-review-message").textContent = text; };
  const reportError = (error) => { if (!error.stale) message(error.message); };
  const currentUser = () => accounts.user();
  const req = (path, method = "GET", body) => accounts.request("/rules" + path, method, body);
  const option = (select, value, text) => {
    const node = document.createElement("option"); node.value = value; node.textContent = text; select.append(node);
  };
  const currentVersion = () => versions.find((version) => version.category === $("rule-review-version").value);

  function syncAccount() {
    const user = currentUser();
    const allowed = !!user && !user.must_change_password;
    show("btn-rule-review", allowed);
    if (!allowed || user !== previousUser) {
      if ($("rule-review-dialog").open) $("rule-review-dialog").close();
      catalogSeq++;  // 账号切换使在途清单请求失效（codex R5：不得污染新一轮）
      $("rule-review-form").reset(); $("rule-review-decision").reset(); $("rule-review-list").replaceChildren();
      $("rule-review-detail-body").replaceChildren(); versions = []; selected = null; pendingSubmission = null; detailSeq++; listSeq++; listLoading = false; nextBefore = null;
      show("rule-review-more", false);
      releaseEnabled = false; releaseTargets = []; pendingRollback = null; show("rule-release-section", false);
      setValidationBlocked(true);
      $("rule-release-events").replaceChildren(); $("rule-rollback-target").replaceChildren(); $("rule-rollback-form").reset();
      message("");
    }
    previousUser = user;
  }

  function syncForm() {
    const version = currentVersion(), operation = $("rule-review-operation").value;
    const adding = operation === "add", editing = operation === "edit";
    show("rule-review-id-wrap", adding); show("rule-review-target-wrap", !adding);
    show("rule-review-name-wrap", adding || editing); show("rule-review-description-wrap", adding || editing);
    show("rule-review-segment-wrap", adding); show("rule-review-examples", adding);
    for (const id of ["item-id", "segment", "literal", "positive", "negative"]) $("rule-review-" + id).required = adding;
    for (const id of ["name", "description"]) $("rule-review-" + id).required = adding || editing;
    $("rule-review-target").required = !adding;
    const target = $("rule-review-target"), segment = $("rule-review-segment");
    const selectedTarget = target.value, selectedSegment = segment.value;
    target.replaceChildren(); segment.replaceChildren(); option(target, "", "请选择检查项"); option(segment, "", "请选择分段");
    if (version) {
      const items = version.items.filter((item) => operation === "enable" ? !item.enabled :
        operation === "disable" ? item.enabled && !item.has_hardline : !item.has_hardline);
      for (const item of items) option(target, item.id, item.name);
      for (const item of version.segments) option(segment, item.key, `${item.key} · ${item.name}`);
      if (items.some((item) => item.id === selectedTarget)) target.value = selectedTarget;
      if (version.segments.some((item) => item.key === selectedSegment)) segment.value = selectedSegment;
    }
    $("rule-review-submit").disabled = !version;
  }

  function fillEditedItem() {
    if ($("rule-review-operation").value !== "edit") return;
    const version = currentVersion();
    const item = version && version.items.find((entry) => entry.id === $("rule-review-target").value);
    $("rule-review-name").value = item ? item.name : "";
    $("rule-review-description").value = item ? item.description : "";
  }

  async function loadVersions() {
    const user = currentUser(), data = await req("/versions");
    if (!user || currentUser() !== user) return;
    versions = data.versions;
    const validationReason = data.validation_state === "running" ? "running" : data.validation_blocked === true ? "blocked" : "unknown";
    setValidationBlocked(data.validation_blocked !== false, validationReason);
    releaseEnabled = data.release_trial_available === true && user.role === "admin";
    syncRuleTabs();
    const select = $("rule-review-version"), previous = select.value;
    select.replaceChildren(); option(select, "", "请选择已初始化的基线");
    for (const version of versions) option(select, version.category, `${version.label} · 第 ${version.generation} 版`);
    if (versions.some((version) => version.category === previous)) select.value = previous;
    syncForm();
  }

  async function loadReleaseHistory() {
    if (!releaseEnabled) return;
    const user = currentUser(), data = await req("/release-history");
    if (currentUser() !== user || !$('rule-review-dialog').open) return;
    const events = $("rule-release-events"), target = $("rule-rollback-target");
    events.replaceChildren(); target.replaceChildren(); option(target, "", "请选择曾生效的历史版本");
    for (const event of data.events) {
      const row = document.createElement("p"); row.className = "rule-review-detail-line";
      row.textContent = `${event.category} · ${event.action === "rollback" ? "回滚" : "发布"} · 第 ${event.generation} 版 · ${event.display_name}（${event.username}）${event.reason ? " · " + event.reason : ""}`;
      events.append(row);
    }
    if (!data.events.length) events.textContent = "暂无发布或回滚记录。";
    if (data.events_truncated || data.versions_truncated) {
      const warning = document.createElement("p"); warning.textContent = "仅显示最近 100 条记录或版本；更早的版本暂不支持在页面选择。"; events.append(warning);
    }
    releaseTargets = [];
    for (const version of data.versions) {
      const active = data.active.find((entry) => entry.category === version.category);
      if (!active || active.version_id === version.id) continue;
      releaseTargets.push({category:version.category, version_id:version.id, generation:active.generation});
      option(target, version.id, `${version.category} · ${version.sha256.slice(0, 12)} · 当前第 ${active.generation} 版`);
    }
    $("rule-rollback-submit").disabled = !releaseTargets.length;
  }

  async function loadCandidates(append = false) {
    if (append && listLoading) return;
    const user = currentUser(), seq = ++listSeq, before = append ? nextBefore : null;
    if (append && before === null) return;
    listLoading = true; $("rule-review-more").disabled = true;
    try {
      const data = await req(before === null ? "/candidates" : `/candidates?before=${encodeURIComponent(before)}`);
      if (!user || currentUser() !== user || seq !== listSeq) return;
      const list = $("rule-review-list"); if (!append) list.replaceChildren();
      nextBefore = data.has_more ? data.next_before : null;
      show("rule-review-more", nextBefore !== null);
      if (!data.candidates.length && !append) { list.textContent = "暂无候选"; return; }
      for (const candidate of data.candidates) {
        const row = document.createElement("div"), text = document.createElement("span"), button = document.createElement("button");
        row.className = "rule-review-row";
        // 2B 收口（codex 边界修正）：仅「待核验测试环境」换人话提示——
        // 该状态在详情里还要经环境核验二段确认，列表快照容易与详情不一致；
        // 其余状态（待测试/测试中/已退回/待审核…）按服务端结果原样保留
        text.textContent = `${candidate.category} · ${candidate.status === "待核验测试环境" ? "打开详情确认审核状态" : candidate.status} · ${candidate.sha256.slice(0, 12)}`;
        button.type = "button"; button.textContent = "查看";
        button.addEventListener("click", () => loadDetails(candidate.id).catch(reportError));
        row.append(text, button); list.append(row);
      }
    } finally {
      if (seq === listSeq) { listLoading = false; $("rule-review-more").disabled = false; }
    }
  }

  function line(parent, label, value) {
    const node = document.createElement("p"); node.className = "rule-review-detail-line";
    node.textContent = `${label}：${value}`; parent.append(node);
  }
  function describe(value) {
    if (!value) return "无";
    const labels = {id: "编号", name: "名称", description: "说明", segment: "分段", enabled: "状态", literal: "关键词"};
    return Object.entries(value).map(([key, val]) => `${labels[key] || key}：${key === "enabled" ? (val ? "启用" : "停用") : val}`).join("；");
  }
  async function loadDetails(id) {
    const seq = ++detailSeq, user = currentUser();
    selected = null; show("rule-review-detail", false); $("rule-review-detail-body").replaceChildren();
    const [detail, results] = await Promise.all([req(`/candidates/${encodeURIComponent(id)}`), req(`/candidates/${encodeURIComponent(id)}/validations`)]);
    if (seq !== detailSeq || !user || currentUser() !== user) return;
    selected = detail; const body = $("rule-review-detail-body"); body.replaceChildren();
    line(body, "状态", detail.status); line(body, "提交账户（当前显示名）", `${detail.submitted_by_display_name || "未知"} · ${detail.submitted_by_username || "未知账号"} · ${detail.submitted_by.slice(0, 8)}`);
    // 2B 收口：样例测试进行中/已中断给下一步指引（按角色；禁用与服务端
    // 恢复/审核门禁原样保留，这里只补「用户该做什么」）
    if (detail.status === "测试中") {
      line(body, "下一步", "样例测试可能仍在后台运行；可稍后重新打开本条查看结果。");
    } else if (detail.status === "测试已中断，请检查后恢复") {
      line(body, "下一步", user.role === "admin"
        ? "样例测试已中断：请先检查后台测试进程与本机工作区，确认无残留后再安排恢复。"
        : "样例测试已中断：请联系管理员处理。");
    }
    line(body, "变更理由", detail.reason); line(body, "变更前", describe(detail.change.before)); line(body, "变更后", describe(detail.change.after));
    if (detail.examples.positive) { line(body, "应命中示例", detail.examples.positive); line(body, "不应命中示例", detail.examples.negative); }
    const latest = results.validations[0];
    detail.visible_validation_id = latest ? latest.id : null;
    detail.reviewable = detail.status === "待审核" && !!latest && latest.passed === true && latest.exit_code === 0 &&
      Number.isInteger(latest.collected_tests) && latest.collected_tests > 0 && latest.passed_tests === latest.collected_tests &&
      latest.skipped_tests === 0 && Array.isArray(latest.failed_test_ids) && latest.failed_test_ids.length === 0;
    if (latest) {
      const state = latest.passed ? "通过" : (latest.exit_code === null ? "超时或未完成" : "未通过");
      line(body, "最近一次已完成的品类金标", `${state} · ${latest.passed_tests}/${latest.collected_tests} 项通过 · ${latest.scope}`);
      if (latest.failed_test_ids && latest.failed_test_ids.length) line(body, "失败项目", latest.failed_test_ids.join("；"));
    }
    if (detail.review) line(body, "最近审核（当前显示名）", `${detail.review.reviewer_display_name || "未知"} · ${detail.review.reviewer_username || "未知账号"} · ${detail.review.reviewer_id.slice(0, 8)} · ${detail.review.decision === "approve" ? "通过" : "退回"} · ${detail.review.self_review ? "管理员自审 · " : ""}${detail.review.reason}`);
    show("rule-review-detail", true);
    $("rule-review-validate").disabled = validationBlocked || validationRunning || ["测试中", "已退回", "基线已变化", "测试已中断，请检查后恢复"].includes(detail.status);
    show("rule-review-decision", user.role === "admin" && !["已退回", "基线已变化", "测试中"].includes(detail.status));
    $("rule-review-decision").querySelector('[value="approve"]').disabled = validationBlocked || validationRunning || decisionPending || !detail.reviewable;
    $("rule-review-decision").querySelector('[value="reject"]').disabled = decisionPending;
  }

  // R6：可选页签=深链接直达（#rules-init → 初始化基线；中枢「去初始化」同用）。
  // 仍是同一套打开流程（序号/清空/禁用逻辑不另写一份），只改默认落点
  async function openRules(tab) {
    const user = currentUser();
    if (!user || user.must_change_password) return;
    setValidationBlocked(true); message(""); $("rule-review-dialog").showModal(); show("rule-review-detail", false);
    const isAdmin = currentUser().role === "admin";
    show("rule-review-init", isAdmin);
    // R3：默认落点=管理员「审核队列」/普通用户「提交候选」
    activeRuleTab = isAdmin ? "rule-review-queue-section" : "rule-review-form";
    if (tab && RULE_TABS.some((entry) => entry.panel === tab && entry.allowed())) activeRuleTab = tab;
    syncRuleTabs();
    const initSelect = $("rule-review-init-category");
    const initButton = $("rule-review-init").querySelector("button[type=submit]");
    // codex R5/R6：每次打开独立序号——关闭、重开、切换账号都会使在途清单
    // 请求失效，迟到的旧答复不得污染新一轮（不得恢复旧选项或提前启用）
    const seq = ++catalogSeq;
    if (isAdmin) {
      // codex R5：打开即清空并禁用——旧选项/按钮在新请求结束前不可操作
      initSelect.replaceChildren(); initSelect.disabled = true; initButton.disabled = true;
    }
    try {
      if (isAdmin) {
        // codex R4：初始化可选品类来自**可信本机规则文件清单**——试验模式
        // （RULE_EXECUTION_DB_TRIAL=1）下 /api/categories 按数据库试验版本
        // 过滤，新库尚无版本时为空，不能作为初始化来源（否则构成「先有
        // 基线才能初始化基线」死锁）。服务端与 /initialize 同源校验。
        let categories = [], loadFailed = false;
        try {
          const catalog = await req("/initializable-categories");
          if (seq !== catalogSeq || currentUser() !== user || !$("rule-review-dialog").open) return;
          categories = catalog.categories || [];
          for (const category of categories) option(initSelect, category.id, category.label);
        } catch (error) {
          loadFailed = true;
          if (!error.stale && seq === catalogSeq && currentUser() === user && $("rule-review-dialog").open) {
            message("初始化品类清单加载失败，请重新打开规则管理重试。");
          }
        }
        if (seq !== catalogSeq || currentUser() !== user || !$("rule-review-dialog").open) return;
        // codex R6：失败与合法空清单是两回事——失败保持禁用并报「加载失败」，
        // 空清单才报「清单为空」；不得互相覆盖
        if (loadFailed) {
          initSelect.disabled = true; initButton.disabled = true;
        } else if (categories.length) {
          initSelect.disabled = false; initButton.disabled = false;
        } else {
          message("暂无可初始化的合同类型：本机规则文件清单为空，请联系管理员检查规则文件。");
        }
      }
      await Promise.all([loadVersions(), loadCandidates()]);
      await loadReleaseHistory();
    } catch (error) { reportError(error); }
  }

  window.addEventListener("agent-local-account", syncAccount);
  $("btn-rule-review").addEventListener("click", () => openRules());
  window.AgentRuleReview = {open: openRules};
  $("rule-review-close").addEventListener("click", () => $("rule-review-dialog").close());
  $("rule-review-dialog").addEventListener("close", () => { detailSeq++; catalogSeq++; selected = null; $("rule-review-detail-body").replaceChildren(); });
  $("rule-review-operation").addEventListener("change", () => { syncForm(); fillEditedItem(); });
  $("rule-review-version").addEventListener("change", () => { syncForm(); fillEditedItem(); });
  $("rule-review-target").addEventListener("change", fillEditedItem);
  $("rule-review-more").addEventListener("click", async () => {
    try { await loadCandidates(true); } catch (error) { reportError(error); }
  });
  $("rule-rollback-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const target = releaseTargets.find((entry) => entry.version_id === $("rule-rollback-target").value);
    if (!target || !releaseEnabled) return;
    const reason = $("rule-rollback-reason").value.trim();
    if (!reason || !window.confirm(`确认将「${target.category}」的规则回滚到所选版本？只影响之后的新审查。`)) return;
    const key = JSON.stringify({target, reason});
    if (!pendingRollback || pendingRollback.key !== key) pendingRollback = {key, id:crypto.randomUUID().replaceAll("-", "")};
    const button = $("rule-rollback-submit"), user = currentUser(); let refreshFailed = false; button.disabled = true;
    try {
      await req("/rollback", "POST", {category:target.category, version_id:target.version_id, expected_generation:target.generation, reason, request_id:pendingRollback.id});
      if (currentUser() !== user) return;
      pendingRollback = null; $("rule-rollback-reason").value = ""; message("规则已回滚，只影响之后的新审查。");
      try { await loadVersions(); await loadReleaseHistory(); }
      catch (error) { if (!error.stale) { refreshFailed = true; message("回滚已完成，但记录刷新失败；请重新打开规则管理查看。"); } }
    } catch (error) { reportError(error); } finally { if (currentUser() === user) button.disabled = refreshFailed || !releaseTargets.length; }
  });
  $("rule-review-init").addEventListener("submit", async (event) => {
    event.preventDefault(); const button = event.submitter; button.disabled = true;
    // codex R5：清单未加载完成（空值/禁用）时不发起初始化
    const initSelect = $("rule-review-init-category");
    const category = initSelect.value;
    if (!category) { button.disabled = false; return; }
    // FB-04：品类显示名取当次选中项；发送前清空上一次提示（成功/失败
    // 互斥刷新，不残留）；成功/失败文案均带品类名
    const initLabel = (initSelect.selectedOptions[0] && initSelect.selectedOptions[0].textContent) || category;
    message("");
    try { await req("/initialize", "POST", {category}); message(`【${initLabel}】规则基线已初始化，新审查即可使用。`); await loadVersions(); }
    catch (error) {
      if (!error.stale) message(`【${initLabel}】规则基线初始化失败：${error.message}`);
    }
    finally { button.disabled = false; }
  });
  // R6：一键初始化全部合同类型——按清单**顺序**逐类请求；后端对已初始化品类
  // 回「品类规则版本已初始化」（原文比对），计入 existing 继续；其他错误停下
  // 并报进度。两个初始化按钮运行期间同时禁用，结束后恢复
  $("rule-review-init-all").addEventListener("click", async () => {
    const initSelect = $("rule-review-init-category"), initButton = $("rule-review-init").querySelector("button[type=submit]"), allButton = $("rule-review-init-all");
    const entries = Array.from(initSelect.options).map((node) => ({category: node.value, label: node.textContent}));
    if (initSelect.disabled || !entries.length || entries.some((entry) => !entry.category)) { message("初始化品类清单尚未加载完成，请稍候再试。"); return; }
    initButton.disabled = true; allButton.disabled = true;
    let done = 0, existing = 0, stopped = false;
    try {
      for (const [index, entry] of entries.entries()) {
        message(`正在初始化（${index + 1}/${entries.length}）：${entry.label}`);
        try { await req("/initialize", "POST", {category: entry.category}); done++; }
        catch (error) {
          if (error.stale) return;
          if (error.message === "品类规则版本已初始化") { existing++; continue; }
          message(`【${entry.label}】初始化失败：${error.message}（已完成 ${done}/${entries.length}）`);
          stopped = true;
          break;
        }
      }
      if (!stopped) {
        message(`已初始化 ${done} 类${existing ? `，${existing} 类此前已初始化` : ""}，共 ${entries.length} 类。可以回到工作台开始审查。`);
        // 管理页中枢若此前提示「规则基线尚未初始化」（app.js 登记），全部品类
        // 初始化完成后撤掉提示与「去初始化」入口——不留过时警示
        window.AgentRulesBaselineMissing = false;
        if (window.AgentLocalAccounts && typeof window.AgentLocalAccounts.syncHub === "function") window.AgentLocalAccounts.syncHub();
      }
      // 刷新版本下拉；失败不覆盖上面的结果文案（中断路径的失败静默）
      try { await loadVersions(); }
      catch (error) { if (!error.stale && !stopped) message(`${$("rule-review-message").textContent}版本列表刷新失败，请重新打开规则管理。`); }
    } finally {
      allButton.disabled = false;
      // 沿用单项初始化的恢复写法；清单仍在加载（下拉禁用）时不抢跑启用
      if (!initSelect.disabled) initButton.disabled = false;
    }
  });
  $("rule-review-form").addEventListener("submit", async (event) => {
    event.preventDefault(); const version = currentVersion(), operation = $("rule-review-operation").value;
    if (!version) return;
    if (operation === "add" && !$("rule-review-ack").checked) { message("请先确认示例的查看与保存范围"); return; }
    const draft = {category: version.category, operation, item_id: operation === "add" ? $("rule-review-item-id").value : $("rule-review-target").value,
      reason: $("rule-review-reason").value, base_sha256: version.sha256};
    if (operation === "add" || operation === "edit") {
      draft.name = $("rule-review-name").value; draft.description = $("rule-review-description").value;
    }
    if (operation === "add") {
      draft.segment = $("rule-review-segment").value; draft.literal = $("rule-review-literal").value;
      draft.positive = $("rule-review-positive").value; draft.negative = $("rule-review-negative").value;
    }
    const key = JSON.stringify({draft, generation: version.generation});
    if (!pendingSubmission || pendingSubmission.key !== key) pendingSubmission = {key, id: crypto.randomUUID().replaceAll("-", "")};
    const button = $("rule-review-submit"), seq = detailSeq; button.disabled = true;
    try {
      const created = await req("/candidates", "POST", {draft, expected_generation: version.generation, request_id: pendingSubmission.id, examples_acknowledged: true});
      message("候选已提交，等待管理员审核。");
      try {
        await loadCandidates();
        if (seq === detailSeq && $("rule-review-dialog").open) await loadDetails(created.id);
      } catch (error) { if (!error.stale) message("候选已提交，但列表刷新失败；请重新打开查看"); }
    } catch (error) { reportError(error); } finally { button.disabled = !currentVersion(); }
  });
  $("rule-review-validate").addEventListener("click", async () => {
    if (!selected || validationBlocked || validationRunning) return; const id = selected.id, seq = detailSeq, button = $("rule-review-validate"); validationRunning = true; button.disabled = true;
    message("正在运行品类金标，通常几分钟内完成；期间可关闭本对话框，稍后重新打开详情查看结果；请勿关闭服务。");
    try {
      const result = await req(`/candidates/${encodeURIComponent(id)}/validate`, "POST");
      const prefix = seq === detailSeq ? "" : `候选 ${id.slice(0, 8)}：`;
      message(prefix + (result.passed ? "品类金标通过；仍需人工审核和完整回归" : (result.exit_code === null ? "测试中断，请联系管理员检查进程和工作区" : "品类金标未通过，请查看详情")));
      if (result.exit_code === null) setValidationBlocked(true, "blocked");
      await loadVersions(); await loadCandidates(); if (seq === detailSeq && $("rule-review-dialog").open) await loadDetails(id);
    } catch (error) {
      if (!error.stale) setValidationBlocked(true);
      reportError(error);
    } finally {
      validationRunning = false;
      button.disabled = validationBlocked || !selected || ["测试中", "已退回", "基线已变化", "测试已中断，请检查后恢复"].includes(selected.status);
      $("rule-review-decision").querySelector('[value="approve"]').disabled = validationBlocked || decisionPending || !selected || !selected.reviewable;
    }
  });
  $("rule-review-decision").addEventListener("submit", async (event) => {
    event.preventDefault(); if (!selected || decisionPending) return;
    const id = selected.id, seq = detailSeq, button = event.submitter;
    decisionPending = true;
    $("rule-review-decision").querySelectorAll("button").forEach((entry) => { entry.disabled = true; });
    try {
      const result = await req(`/candidates/${encodeURIComponent(id)}/review`, "POST", {candidate_sha256: selected.sha256, decision: button.value, reason: $("rule-review-reason-decision").value, expected_validation_id: button.value === "approve" ? selected.visible_validation_id : null});
      $("rule-review-reason-decision").value = "";
      const prefix = seq === detailSeq ? "" : `候选 ${id.slice(0, 8)}：`;
      message(prefix + (result.decision === "approve" ? "审核已记录。候选需通过完整回归后才会发布。" : "候选已退回"));
      await loadCandidates(); if (seq === detailSeq && $("rule-review-dialog").open) await loadDetails(id);
    } catch (error) { reportError(error); } finally {
      decisionPending = false;
      $("rule-review-decision").querySelector('[value="approve"]').disabled = validationBlocked || !selected || !selected.reviewable;
      $("rule-review-decision").querySelector('[value="reject"]').disabled = !selected;
    }
  });
  syncAccount();
})();

/* Local account trial. Never persist credentials, contract content or tickets in the browser. */
(() => {
  const $ = (id) => document.getElementById(id);
  let session = null, generation = 0, selection = 0, categories = [], pending = null, busy = false, timer = null;
  let currentReview = null, exportingId = null, exportSeq = 0, exportCtl = null, reportUrl = null, reportTimer = null;
  const DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
  // R4/FB-07 详情页报告化：档位四态常量（checklist.py 单一权威）→ 徽标
  // 配色类名映射；排列风险优先（需关注→未找到→通过→本类不适用）
  const STATUS_CLASS = {"通过": "pass", "需关注": "attention", "未找到": "notfound", "本类不适用": "na"};
  const STATUS_ORDER = ["需关注", "未找到", "通过", "本类不适用"];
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
    if ($("confirm").open) $("confirm").close();
    $("upload-form").reset(); $("password").value = ""; $("history").replaceChildren(); $("items").replaceChildren();
    categories = []; $("category").replaceChildren(); $("stance").replaceChildren();
    $("detail-title").textContent = ""; $("detail-status").textContent = ""; $("detail-precheck").textContent = "";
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
  async function openReview(id, button) {
    const current = ++selection; clearTimeout(timer); show("upload-form", false); show("detail", true);
    document.querySelectorAll(".owned-history-item").forEach((b) => b.removeAttribute("aria-current"));
    if (button) button.setAttribute("aria-current", "true");
    invalidateExport();  // 旧导出立即失效：释放锁、清旧提示，按钮交给新流程
    currentReview = id; show("export-actions", false); $("export-report").disabled = true;
    $("items").replaceChildren(); $("detail-title").textContent = "正在加载"; $("detail-status").textContent = ""; $("detail-precheck").textContent = "";
    async function poll() {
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
        // 导出入口仅对已完成条目开放（未完成不可点 = 不可导出）
        const exportable = data.status === "done";
        show("export-actions", exportable); $("export-report").disabled = !exportable;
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
          summary.textContent = `共 ${items.length} 条审查项：通过 ${counts["通过"] || 0} · 需关注 ${counts["需关注"] || 0} · 未找到 ${counts["未找到"] || 0} · 本类不适用 ${counts["本类不适用"] || 0}`;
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
            if (item.quote) {
              const quote = document.createElement("blockquote"); quote.className = "owned-card-quote";
              quote.textContent = `原文：${item.quote}`; card.append(quote);
            }
            $("items").append(card);
          }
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
  function makePayload(snapshot, choice, token) {
    const form = new FormData();
    if (snapshot.file) form.append("file", snapshot.file); else form.append("pasted_text", snapshot.text);
    form.append("category", choice);
    if (token) form.append("confirmation_token", token); else form.append("stance", snapshot.stance);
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
    submit({file, text, category:$("category").value, stance:$("stance").value}, $("category").value, "");
  });
  function confirm(useSuggestion) {
    if (!pending) return; const current = pending; pending = null; $("confirm").close();
    submit(current.snapshot, useSuggestion ? current.suggested : current.snapshot.category, current.token);
  }
  $("confirm-switch").addEventListener("click", () => confirm(true)); $("confirm-keep").addEventListener("click", () => confirm(false));
  $("confirm-cancel").addEventListener("click", () => $("confirm").close()); $("confirm").addEventListener("close", () => { pending = null; });
  $("new-review").addEventListener("click", () => { invalidateExport(); selection++; clearTimeout(timer); show("detail", false); show("upload-form", true); notice(""); });
  // 其他标签页的账户变化广播 = 明确的会话事件：除 setSession 外还要清掉已输入的口令
  // （setSession 只豁免「未登录→未登录」的启动探测，这条清场路径保持原样）
  if (channel) channel.onmessage = () => { setSession(null); $("password").value = ""; notice("账户状态已在其他页面变化，请重新登录。"); };
  request("/session").then(setSession).catch((e) => { if (!e.stale) setSession(null); })
    .finally(() => { $("login").querySelector("button").disabled = false; });
})();

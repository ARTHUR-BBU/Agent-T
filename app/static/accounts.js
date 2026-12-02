/* Explicit local account experiment. It does not protect contract routes. */
(() => {
  const $ = (id) => document.getElementById(id);
  const api = "/api/local-accounts";
  let session = null;
  const accountChannel = typeof BroadcastChannel === "function" ? new BroadcastChannel("agent-t-account-session") : null;

  async function request(path, method = "GET", body = undefined) {
    const headers = {};
    const requestingSession = session;
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (session && session.csrf_token && path !== "/session") headers["X-CSRF-Token"] = session.csrf_token;
    const res = await fetch(api + path, {
      method, headers, credentials: "same-origin", cache: "no-store",
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const data = await res.json().catch(() => ({}));
    if (path !== "/login" && requestingSession && session === requestingSession && (res.status === 401 ||
        (res.status === 403 && data.detail === "请求验证失败"))) {
      session = null;
      clearPasswords();
      renderSession();
      accountChannel?.postMessage("changed");
    }
    if (!res.ok) {
      const error = new Error(typeof data.detail === "string" ? data.detail : "操作失败，请检查输入");
      error.stale = requestingSession !== session && session !== null;
      throw error;
    }
    if (path !== "/login" && requestingSession !== session) {
      const error = new Error("会话已变化"); error.stale = true; throw error;
    }
    return data;
  }

  function message(value) { $("account-message").textContent = value; }
  function messageError(error) { if (!error.stale) message(error.message); }
  function show(id, visible) { $(id).classList.toggle("hidden", !visible); }
  // R2/FB-01 批次三：账户对话框 Tab 化（原生实现，无第三方库）——
  // 我的账户 / 账户列表（仅管理员）/ 重置密码（仅管理员）。Tab 按钮
  // 显隐沿用 renderSession 既有角色判断；面板切换仅 hidden toggle。
  const ACCOUNT_TABS = [
    {button: "account-tab-mine-button", panel: "account-tab-mine", adminOnly: false},
    {button: "account-tab-list-button", panel: "account-tab-list", adminOnly: true},
    {button: "account-tab-reset-button", panel: "account-tab-reset", adminOnly: true},
  ];
  let activeAccountTab = "account-tab-mine";
  function syncAccountTabs() {
    const user = session && session.user;
    const adminReady = !!user && user.role === "admin" && !user.must_change_password;
    for (const tab of ACCOUNT_TABS) {
      const allowed = !tab.adminOnly || adminReady;
      $(tab.button).classList.toggle("hidden", !allowed);
      // 角色变化后落在不可用 Tab → 回「我的账户」（默认落点）
      if (!allowed && activeAccountTab === tab.panel) activeAccountTab = "account-tab-mine";
    }
    for (const tab of ACCOUNT_TABS) {
      $(tab.panel).classList.toggle("hidden", tab.panel !== activeAccountTab);
      $(tab.button).classList.toggle("account-tab-active", tab.panel === activeAccountTab);
    }
  }
  for (const tab of ACCOUNT_TABS) {
    $(tab.button).addEventListener("click", () => { activeAccountTab = tab.panel; syncAccountTabs(); });
  }
  function clearPasswords() {
    $("account-dialog").querySelectorAll('input[type="password"]').forEach((field) => { field.value = ""; });
  }
  function renderSession() {
    const user = session && session.user;
    show("account-login-form", !user);
    show("account-session", !!user);
    show("account-restricted", !!user && user.must_change_password);
    show("account-admin", !!user && user.role === "admin" && !user.must_change_password);
    $("account-identity").textContent = user ? `${user.display_name} · ${user.role === "admin" ? "管理员" : "普通用户"}` : "";
    if (!user || user.role !== "admin" || user.must_change_password) {
      $("account-users").replaceChildren(); $("account-reset-user").replaceChildren();
    }
    // R1/FB-05：壳层顶栏常驻身份区+退出（任意登录状态可见，不依赖打开
    // 业务对话框）；元素仅存在于管理页壳层（index.html），owned 页无此
    // 挂载点——存在性守卫，不发明节点
    const shellIdentity = document.getElementById("shell-identity");
    const shellLogout = document.getElementById("shell-logout");
    if (shellIdentity && shellLogout) {
      if (user) {
        shellIdentity.replaceChildren();
        shellIdentity.append(`${user.username} · `);
        const shellRoleBadge = document.createElement("span");
        shellRoleBadge.className = "shell-role-badge";
        shellRoleBadge.textContent = user.role === "admin" ? "管理员" : "普通用户";
        shellIdentity.append(shellRoleBadge);
        shellIdentity.classList.remove("hidden");
        shellLogout.classList.remove("hidden");
      } else {
        shellIdentity.replaceChildren();
        shellIdentity.classList.add("hidden");
        shellLogout.classList.add("hidden");
      }
    }
    window.dispatchEvent(new CustomEvent("agent-local-account", {detail: {user: user || null}}));
    syncAccountTabs();
    if (user && user.role === "admin" && !user.must_change_password) loadUsers().catch(messageError);
    syncHub();
  }

  // R6：管理页中枢（#account-mode-notice）状态同步——登录身份变化、/api/categories
  // 失败（app.js 登记 AgentRulesBaselineMissing）、capability 返回时各调一次。
  // 基线未初始化的指引按身份分流：管理员给「去初始化」入口；普通用户与未登录
  // 只给一句话，不给入口（初始化是管理员专用操作）
  function syncHub() {
    const hint = document.getElementById("hub-init-hint"), wrap = document.getElementById("hub-init-action-wrap");
    if (!hint || !wrap) return;
    const missing = window.AgentRulesBaselineMissing === true;
    const failed = window.AgentRulesLoadFailed === true;
    const user = session && session.user;
    const admin = !!user && user.role === "admin" && !user.must_change_password;
    let text = "";
    if (missing && admin) text = "规则基线尚未初始化：各类合同各初始化一次后，就可以开始审查。";
    // 受限管理员（临时密码待改）自己就是管理员：让他先改密码，再说初始化
    else if (missing && user && user.must_change_password && user.role === "admin") text = "规则基线尚未初始化。请先修改密码，再到「规则管理 → 初始化基线」完成初始化。";
    // 2A（codex 复核二）：待改密的**普通用户**改完密码也没有初始化权限——
    // 改完应联系管理员，不得引导去初始化页签
    else if (missing && user && user.must_change_password) text = "规则基线尚未初始化。请先修改密码，完成后请联系管理员初始化规则基线。";
    else if (missing && user) text = "系统尚未完成初始化，请联系管理员初始化规则基线。";
    else if (missing) text = "规则基线尚未初始化。请先登录（点「我的账户」）；管理员登录后可一键初始化。";
    // 「没加载出来」与「未初始化」是两件事：只说刷新重试，不给初始化入口
    else if (failed && user) text = "规则信息暂时没有加载出来，请刷新页面重试。";
    hint.textContent = text;
    hint.classList.toggle("hidden", !text);
    wrap.classList.toggle("hidden", !(missing && admin));
  }

  async function loadUsers() {
    const requestingSession = session;
    const data = await request("/users");
    if (!session || session !== requestingSession || session.user.role !== "admin" || session.user.must_change_password) return;
    const list = $("account-users"), select = $("account-reset-user");
    list.replaceChildren(); select.replaceChildren();
    for (const user of data.users) {
      const row = document.createElement("div"); row.className = "account-user-row";
      const info = document.createElement("div"), name = document.createElement("strong"), meta = document.createElement("div");
      name.textContent = user.display_name;
      meta.className = "account-user-meta";
      meta.textContent = `${user.username} · ${user.role === "admin" ? "管理员" : "普通用户"} · ${user.active ? "已启用" : "已停用"}${user.must_change_password ? " · 待修改临时密码" : ""}`;
      info.append(name, meta);
      const actions = document.createElement("div"); actions.className = "account-user-actions";
      const toggle = document.createElement("button"); toggle.type = "button"; toggle.textContent = user.active ? "停用" : "启用";
      toggle.addEventListener("click", async () => {
        // FB-02 高危操作二次确认：明示操作对象与后果，确认才执行
        const action = user.active ? "停用账户" : "启用账户";
        if (!window.confirm(`确认对账户【${user.username}】执行【${action}】？该操作立即生效。`)) return;
        toggle.disabled = true;
        try { await request(`/users/${encodeURIComponent(user.id)}/active`, "POST", {active: !user.active}); message("账户状态已更新"); await loadUsers(); }
        catch (error) { messageError(error); toggle.disabled = false; }
      });
      const role = document.createElement("button"); role.type = "button"; role.textContent = user.role === "admin" ? "设为普通用户" : "设为管理员";
      role.addEventListener("click", async () => {
        // FB-02 高危操作二次确认：明示操作对象与后果，确认才执行
        const action = user.role === "admin" ? "设为普通用户" : "设为管理员";
        if (!window.confirm(`确认对账户【${user.username}】执行【${action}】？该操作立即生效。`)) return;
        role.disabled = true;
        try { await request(`/users/${encodeURIComponent(user.id)}/role`, "POST", {role: user.role === "admin" ? "user" : "admin"}); message("账户角色已更新"); await loadUsers(); }
        catch (error) { messageError(error); role.disabled = false; }
      });
      actions.append(toggle, role); row.append(info, actions); list.append(row);
      if (session && user.id !== session.user.id) {
        const option = document.createElement("option"); option.value = user.id; option.textContent = `${user.display_name}（${user.username}）`;
        // FB-02：重置密码确认文案需要账号名（display_name 之外的登录名）
        option.dataset.username = user.username;
        select.append(option);
      }
    }
    if (!data.users.length) list.textContent = "暂无账户";
  }

  $("account-close").addEventListener("click", () => $("account-dialog").close());
  $("account-dialog").addEventListener("close", () => {
    clearPasswords();
  });
  // 同一会话（令牌与账号都相同）的重复探测不算变化：保留原对象。规则管理
  // （rules_review.js syncAccount）以对象身份判定「账号切换」并清场、关对话框；
  // 启动探测（R6）之后每次打开账户对话框都会重新探测，换对象会被误判为切换账号
  const sameSession = (a, b) => !!(a && b && a.csrf_token && a.csrf_token === b.csrf_token
    && a.user && b.user && a.user.id === b.user.id);
  $("btn-local-accounts").addEventListener("click", async () => {
    message(""); activeAccountTab = "account-tab-mine"; $("account-dialog").showModal();
    const startingSession = session;
    try {
      const current = await request("/session");
      if (session === startingSession) session = sameSession(session, current) ? session : current;
    }
    catch (_) { if (session === startingSession) session = null; }
    renderSession();
  });
  $("account-login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = $("account-login-form").querySelector('button[type="submit"]');
    if (button.disabled) return;
    button.disabled = true;
    try {
      session = await request("/login", "POST", {username: $("account-login-username").value, password: $("account-login-password").value});
      message(""); renderSession(); accountChannel?.postMessage("changed");
    } catch (error) { messageError(error); }
    finally { $("account-login-password").value = ""; button.disabled = false; }
  });
  $("account-password-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const submittingSession = session;
    try {
      await request("/password", "POST", {current_password: $("account-current-password").value, new_password: $("account-new-password").value});
      if (session !== submittingSession) return;
      // R5/FB-08：改密成功明确两态（与受限会话「第 1/2 步」提示区分）；
      // FB-09：成功后落回「我的账户」Tab——登录表单 + 顶部成功提示同屏，
      // 界面不再误示"仍在强制改密"（退出按钮随会话消失是正确行为）
      session = null; activeAccountTab = "account-tab-mine"; renderSession(); accountChannel?.postMessage("changed"); message("临时密码修改完成 ✓（第 1 步完成）。请用新密码重新登录，即可正常使用。");
    } catch (error) {
      // FB-06/FB-08 同源：临时密码过期文案增强——后端 detail 含「过期」
      // 字样时追加明确指引（不含则原样展示，不动后端语义）
      if (!error.stale) {
        const detail = error.message || "";
        message(detail.includes("过期")
          ? `临时密码已过期，请联系管理员重置（${detail}）` : detail);
      }
    }
    finally { $("account-password-form").reset(); }
  });
  // R1/FB-05：壳层顶栏退出——沿用既有 /logout 请求与会话清理语义
  const shellLogoutButton = document.getElementById("shell-logout");
  if (shellLogoutButton) shellLogoutButton.addEventListener("click", async () => {
    const submittingSession = session;
    try { await request("/logout", "POST"); if (session !== submittingSession) return; session = null; clearPasswords(); renderSession(); accountChannel?.postMessage("changed"); message("已退出登录"); }
    catch (error) { messageError(error); }
  });
  $("account-logout").addEventListener("click", async () => {
    const submittingSession = session;
    try { await request("/logout", "POST"); if (session !== submittingSession) return; session = null; clearPasswords(); renderSession(); accountChannel?.postMessage("changed"); message("已退出登录"); }
    catch (error) { messageError(error); }
  });
  $("account-create-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    // FB-02 高危操作二次确认：明示账号与角色，确认才执行（取消不清理表单）
    const createRoleLabel = $("account-create-role").value === "admin" ? "管理员" : "普通用户";
    if (!window.confirm(`确认对账户【${$("account-create-username").value}】执行【创建账户（角色：${createRoleLabel}）】？该操作立即生效。`)) return;
    try {
      await request("/users", "POST", {username: $("account-create-username").value, display_name: $("account-create-name").value, password: $("account-create-password").value, role: $("account-create-role").value});
      $("account-create-form").reset(); message("账户已创建，请安全地将临时密码交给使用者"); await loadUsers();
    } catch (error) { messageError(error); }
    finally { $("account-create-password").value = ""; }
  });
  $("account-reset-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    // FB-02 高危操作二次确认：明示目标账户（账号名取自选中项 dataset）
    const resetSelect = $("account-reset-user");
    const resetOption = resetSelect.selectedOptions[0];
    const targetUsername = resetOption ? (resetOption.dataset.username || resetOption.textContent) : "";
    if (!window.confirm(`确认对账户【${targetUsername}】执行【重置密码】？该操作立即生效。新临时密码将立即生效。`)) return;
    try {
      await request(`/users/${encodeURIComponent($("account-reset-user").value)}/password`, "POST", {new_password: $("account-reset-password").value, admin_password: $("account-reset-admin-password").value});
      message("临时密码已重置，请安全地交给使用者"); await loadUsers();
    } catch (error) { messageError(error); }
    finally { $("account-reset-password").value = ""; $("account-reset-admin-password").value = ""; }
  });
  // 返回账户工作台（boss 指令：避免用户只能浏览器后退）——**仅当服务端
  // workspace_available 为 true 时显示**：该字段与 GET / 的页面判定同源
  // （同一 enabled() 五开关口径）。capability.available 只证明账户管理
  // 可用，五开关不全时首页是旧共享页——不得用它代替（独立审核阻断）。
  $("btn-back-workspace").addEventListener("click", () => { window.location.href = "/"; });
  // R6 中枢按钮：只转发到既有入口，不另写一套打开逻辑。元素仅存在于管理页
  // （index.html），逐一判空；入口不可见时不转发
  const hubElement = (id) => document.getElementById(id);
  const visibleEntry = (id) => { const node = $(id); return node && !node.classList.contains("hidden") ? node : null; };
  const hubAccount = hubElement("hub-account");
  if (hubAccount) hubAccount.addEventListener("click", () => { const entry = visibleEntry("btn-local-accounts"); if (entry) entry.click(); });
  // 「规则管理」入口转发（中枢按钮与 #rules 深链接共用）：已登录且非受限会话
  // → 规则管理对话框；否则（未登录/待改密）没有该入口 → 打开账户对话框
  // （先登录/先改密）；账户管理不可用时两者皆无 → 不动作
  const openRulesEntry = () => {
    const entry = visibleEntry("btn-rule-review") || visibleEntry("btn-local-accounts");
    if (entry) entry.click();
  };
  const hubRules = hubElement("hub-rules");
  if (hubRules) hubRules.addEventListener("click", openRulesEntry);
  const hubBack = hubElement("hub-back");
  if (hubBack) hubBack.addEventListener("click", () => { const entry = visibleEntry("btn-back-workspace"); if (entry) entry.click(); });
  const hubInitAction = hubElement("hub-init-action");
  if (hubInitAction) hubInitAction.addEventListener("click", () => {
    if (visibleEntry("btn-rule-review") && window.AgentRuleReview) window.AgentRuleReview.open("rule-review-init");
  });
  // R6 深链接：工作台顶栏「我的账户」「规则管理」直达对应对话框（#account /
  // #rules），#rules-init 直落初始化页签。只在启动探测与 capability 都返回后
  // 处理一次（入口可见性取决于二者）；入口不可见时不动作
  function handleHash() {
    const hash = (location.hash || "").replace(/^#/, "");
    const accountsEntry = visibleEntry("btn-local-accounts"), rulesEntry = visibleEntry("btn-rule-review");
    if (hash === "account" && accountsEntry) { accountsEntry.click(); return; }
    if (hash === "rules") { openRulesEntry(); return; }
    if (hash === "rules-init" && rulesEntry && window.AgentRuleReview) window.AgentRuleReview.open("rule-review-init");
  }
  window.AgentLocalAccounts = {request, user: () => session && session.user, syncHub};
  // 启动探测会话：进管理页即可见顶栏身份区、「规则管理」入口与中枢状态（此前
  // 要等打开账户对话框才出现）。**仅在 capability 报告账户管理可用时才探测**：
  // 账户功能未开启的服务器上 /session 是 404，无条件探测会给每个旧壳页面
  // 平白多一条控制台资源错误。探测失败（含未登录 401）保持未登录，不报错
  const probeSession = () => {
    const startingSession = session;
    return request("/session")
      .then((value) => { if (session === startingSession) session = value; renderSession(); })
      .catch(() => {});
  };
  request("/capability").then((result) => {
    show("btn-local-accounts", result.available === true);
    show("btn-back-workspace", result.workspace_available === true);
    show("hub-back", result.workspace_available === true);
    syncHub();
    return result.available === true ? probeSession() : undefined;
  }).catch(() => {}).finally(handleHash);
})();

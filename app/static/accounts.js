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
  $("btn-local-accounts").addEventListener("click", async () => {
    message(""); activeAccountTab = "account-tab-mine"; $("account-dialog").showModal();
    const startingSession = session;
    try { const current = await request("/session"); if (session === startingSession) session = current; }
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
  window.AgentLocalAccounts = {request, user: () => session && session.user};
  request("/capability").then((result) => {
    show("btn-local-accounts", result.available === true);
    show("btn-back-workspace", result.workspace_available === true);
  }).catch(() => {});
})();

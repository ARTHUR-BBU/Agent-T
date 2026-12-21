// 档案区（已归档审查）：调回工作区 / 删除（老板反馈 2026-12-19：
// 归档=不在工作区但可从档案区调回；入口在顶栏「已归档」）。
// 沿用工作台同款 request 模式与立体按钮样式；零动画。
(() => {
  const $ = (id) => document.getElementById(id);
  let session = null;
  const csrf = () => (session && session.csrf_token) || "";
  const notice = (text) => { $("message").textContent = text; };

  async function request(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (session && session.csrf_token) headers["X-CSRF-Token"] = session.csrf_token;
    let body = options.body;
    if (body && !(body instanceof FormData)) { headers["Content-Type"] = "application/json"; body = JSON.stringify(body); }
    const res = await fetch("/api/local-accounts" + path, { method: options.method || "GET", body, headers, credentials: "same-origin", cache: "no-store" });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      if (res.status === 401) { showLogin(); throw Object.assign(new Error("会话已失效"), { stale: true }); }
      throw new Error(typeof data.detail === "string" ? data.detail : "操作失败，请重试");
    }
    return data;
  }

  function showLogin() {
    show("archive-pane", false);
    show("archive-login", true);
  }
  const show = (id, yes) => $(id).classList.toggle("hidden", !yes);

  async function loadArchive() {
    try {
      const data = await request("/contracts?view=archived");
      const rows = data.reviews || [];
      const list = $("archive-list");
      list.replaceChildren();
      if (!rows.length) {
        const empty = document.createElement("p"); empty.className = "owned-muted";
        empty.textContent = "没有已归档的审查记录；在工作台打开某条审查后点「归档」即可存入这里。";
        list.append(empty);
        return;
      }
      for (const row of rows) {
        const line = document.createElement("div"); line.className = "owned-archive-row";
        const name = document.createElement("span"); name.className = "owned-archive-name";
        name.textContent = `${row.filename || "未命名合同"} · ${row.status === "done" ? "已完成" : row.status === "error" ? "未完成" : row.status}`;
        const actions = document.createElement("span"); actions.className = "owned-archive-actions";
        const restore = document.createElement("button"); restore.type = "button";
        restore.className = "owned-manage-btn"; restore.textContent = "调回工作区";
        restore.addEventListener("click", () => archiveReview(row.id, false));
        const del = document.createElement("button"); del.type = "button";
        del.className = "owned-manage-btn owned-manage-danger"; del.textContent = "删除";
        del.addEventListener("click", () => askDelete(row.id, row.filename));
        actions.append(restore, del);
        line.append(name, actions); list.append(line);
      }
    } catch (e) { if (!e.stale) notice(e.message || "加载失败，请刷新重试"); }
  }

  async function archiveReview(id, archived) {
    try {
      await request(`/contracts/${encodeURIComponent(id)}/archive`, { method: "POST", body: { archived } });
      notice(archived ? "已归档。" : "已调回工作区：在工作台左侧列表可见。");
      await loadArchive();
    } catch (e) { if (!e.stale) notice(e.message || "操作失败，请重试"); }
  }

  let deleteTarget = null;
  function askDelete(id, filename) {
    deleteTarget = id;
    $("delete-confirm-text").textContent = `确定删除「${filename || "未命名合同"}」吗？`;
    $("delete-confirm").showModal(); $("delete-confirm-ok").focus();
  }
  async function deleteReview(id) {
    try {
      await request(`/contracts/${encodeURIComponent(id)}`, { method: "DELETE" });
      notice("已删除。");
      await loadArchive();
    } catch (e) { if (!e.stale) notice(e.message || "操作失败，请重试"); }
  }

  $("delete-confirm-cancel").addEventListener("click", () => $("delete-confirm").close());
  $("delete-confirm").addEventListener("close", () => { deleteTarget = null; });
  $("delete-confirm-ok").addEventListener("click", () => {
    $("delete-confirm").close();
    if (deleteTarget) deleteReview(deleteTarget);
  });

  (async () => {
    try {
      session = await request("/session");
      if (!session || !session.user) { showLogin(); return; }
      const who = $("header-identity");
      who.textContent = `${session.user.display_name || session.user.username} · 已归档`;
      who.classList.remove("hidden");
      await loadArchive();
    } catch (e) { if (!e.stale) showLogin(); }
  })();
})();

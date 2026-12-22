(() => {
  const state = {
    reviewId: null,
    review: null,
    askItem: null,
    selectedItemId: null,
    shellContextKey: "overview",
    shellContextReviewId: null,
    resultsScrollY: 0,
    askReqSeq: 0,
    // B7-6d：未发送草稿按条目留存 + 历史查看范围（本疑点/本合同全部）
    askDrafts: {},
    threadScope: "item",
    threadExpanded: false,
  };

  /** 追问竞态守卫（可信度 P1 F04）：仅当仍是同一审查/条目且为本轮最新请求时应用结果。 */
  function isAskResponseCurrent(snapshot) {
    if (!snapshot) return false;
    if (state.reviewId !== snapshot.reviewId) return false;
    if (!state.askItem || state.askItem.id !== snapshot.itemId) return false;
    if (state.askReqSeq !== snapshot.reqId) return false;
    return true;
  }

  const $ = (id) => document.getElementById(id);
  let categorySourceReady = false;
  let uploadInProgress = false;

  function syncUploadAvailability() {
    const btn = $("btn-upload"), pasteWrap = $("paste-wrap"), pasteArea = $("paste-text");
    if (!btn) return;
    const pasteActive = pasteWrap && !pasteWrap.classList.contains("hidden");
    const length = pasteActive ? (pasteArea && pasteArea.value || "").trim().length : 0;
    btn.disabled = !categorySourceReady || uploadInProgress || (pasteActive && length > 200000);
  }
  // A4 九哥定稿（上传/结果/追问共用；铁律旁注常驻可见）
  const STANCE_IRON_LAW = "立场只影响解释，不改变清单通过/需关注等规则档";
  const STANCE_EXPLAIN_GUIDE = "按当前立场说明谁受益、谁担责";

  /** B7-6 整壳：三屏模型退役，工作区三态（ws-empty/ws-running/ws-results）。
   * show() 保留为兼容壳：旧调用点 show("upload"/"results") 语义不变，
   * show("ask") 退役（对话工作台不是屏，挂在右栏详情之下）。 */
  function setWs(name) {
    const main = $("shell-main");
    if (main) main.dataset.ws = name;
    const states = { empty: "ws-empty", running: "ws-running", results: "ws-results" };
    Object.entries(states).forEach(([k, id]) => {
      const el = $(id);
      if (el) el.classList.toggle("hidden", k !== name);
    });
    syncShellChrome();
  }

  function show(name) {
    if (name === "ask") return; // 对话工作台不是屏
    setWs(name === "upload" ? "empty" : name);
  }

  /** 左栏下区显隐：有打开的审查才渲染「本份合同」导航区 */
  function syncShellChrome() {
    const has = state.reviewId != null && state.review != null && state.review.id === state.reviewId;
    const sect = $("shell-context-sect");
    const list = $("shell-context");
    if (sect) sect.classList.toggle("hidden", !has);
    if (list) list.classList.toggle("hidden", !has);
  }

  function statusClass(status) {
    if (status === "通过") return "pass";
    if (status === "需关注") return "attention";
    if (status === "本类不适用") return "na";
    return "notfound";
  }

  function statusLabel(status) {
    if (status === "本类不适用") return "不适用";
    return status;
  }

  /** Prefer rule hit strings from checklist; fall back to substrings present in quote. */
  function keywordsForHighlight(hits, quote) {
    if (!quote) return [];
    const found = [];
    const seen = new Set();
    (hits || []).forEach((kw) => {
      const t = (kw || "").trim();
      if (!t || seen.has(t)) return;
      // Hit may be regex match spanning punctuation; still try direct include
      if (quote.includes(t)) {
        seen.add(t);
        found.push(t);
        return;
      }
      // If hit longer than quote window, try sliding substrings of 2..12 chars present in both
      if (t.length > 12) {
        for (let len = Math.min(12, t.length); len >= 2; len--) {
          for (let i = 0; i + len <= t.length; i++) {
            const sub = t.slice(i, i + len);
            if (quote.includes(sub) && !seen.has(sub) && /[\u4e00-\u9fff]/.test(sub)) {
              seen.add(sub);
              found.push(sub);
            }
          }
        }
      }
    });
    found.sort((a, b) => b.length - a.length);
    return found;
  }

  function highlightQuoteHtml(quote, hits) {
    if (!quote) {
      return `<span class="empty">暂无原文摘句</span>`;
    }
    const kws = keywordsForHighlight(hits || [], quote);
    if (!kws.length) {
      return (
        `<span class="quote-miss muted">未在原文定位到关键词</span>` +
        `<div class="quote-plain">${escapeHtml(quote)}</div>`
      );
    }

    // Build a simple non-overlapping highlighter
    const ranges = [];
    kws.forEach((kw) => {
      let from = 0;
      while (from < quote.length) {
        const idx = quote.indexOf(kw, from);
        if (idx < 0) break;
        const end = idx + kw.length;
        const overlaps = ranges.some((r) => !(end <= r[0] || idx >= r[1]));
        if (!overlaps) ranges.push([idx, end]);
        from = end;
      }
    });
    ranges.sort((a, b) => a[0] - b[0]);

    let out = "";
    let cursor = 0;
    ranges.forEach(([s, e]) => {
      out += escapeHtml(quote.slice(cursor, s));
      out += `<mark class="kw">${escapeHtml(quote.slice(s, e))}</mark>`;
      cursor = e;
    });
    out += escapeHtml(quote.slice(cursor));
    return out;
  }

  function categoryLabel(id) {
    const opt = [...$("category").options].find((o) => o.value === id);
    return opt ? opt.textContent : id;
  }

  let pendingConfirmationToken = "";

  function hidePrecheckConfirm() {
    // 阶段 1.4⑤ dialog 化：开闭走 showModal/close，不用 hidden 类
    const dlg = $("precheck-dialog");
    if (dlg && dlg.open) dlg.close();
  }

  // LLM 预审确认（分类≠裁判：AI 只建议，用户拍板；静默切换是事故温床）。
  // Esc / 点遮罩 = 放弃本次上传（确认类弹窗的默认逃生门必须是「不继续」）
  function showPrecheckConfirm(data) {
    pendingConfirmationToken = data.confirmation_token || "";
    const dlg = $("precheck-dialog");
    const pc = data.precheck || {};
    const detected = pc.detected_type || "其他类型合同";
    $("precheck-summary").textContent = pc.summary
      ? `AI 预判这是一份「${detected}」（${pc.summary}）。`
      : `AI 预判这是一份「${detected}」。`;
    if (data.suggested_category) {
      $("precheck-question").textContent =
        `与您选择的「${categoryLabel($("category").value)}」不一致。` +
        "用哪套清单审查，决定提示是否切题。";
      $("btn-precheck-switch").textContent = `切换为${categoryLabel(data.suggested_category)}`;
      $("btn-precheck-switch").classList.remove("hidden");
      $("btn-precheck-keep").textContent = "按原类型继续";
    } else {
      // 支持列表由后端数据渲染（肉饼门禁 P3-2：硬编码在未来加品类时必漂移）
      const supported = (data.supported_categories || [])
        .map((c) => c.label)
        .filter(Boolean)
        .join("、");
      $("precheck-question").textContent =
        `该类型暂不在支持范围内（当前支持：${supported || "租赁合同、采购合同、保密协议 NDA"}），` +
        "因此本次未生成审查报告。未审查不等于没有风险，" +
        "签署前请自行仔细核对，必要时咨询专业律师。";
      $("btn-precheck-switch").classList.add("hidden");
      // 小智娘门禁 P3-2：无路可走时「按原类型继续」是误导，改文案只收起弹窗
      $("btn-precheck-keep").textContent = "重新选择类型";
    }
    dlg.dataset.suggested = data.suggested_category || "";
    dlg.showModal();
    // 焦点给非破坏按钮（阳仔：回车党默认动作不该是改品类）
    $("btn-precheck-keep").focus();
  }

  async function upload(categoryOverride, force = false) {
    if (!categorySourceReady || uploadInProgress) return;
    const confirmationToken = force ? pendingConfirmationToken : "";
    pendingConfirmationToken = "";
    const fileInput = $("file");
    const err = $("upload-error");
    err.classList.add("hidden");
    hidePrecheckConfirm();
    closeAskContext(); // codex 十轮 P1：新合同会话开始，旧问答上下文清场
    const pasteMode = !$("paste-wrap").classList.contains("hidden");
    const fd = new FormData();
    if (pasteMode) {
      // B7-6 附录 B：粘贴模式（前端预检；后端独立校验双保险）
      const text = ($("paste-text").value || "").trim();
      if (!text) {
        err.textContent = "粘贴内容为空。";
        err.classList.remove("hidden");
        return;
      }
      if (text.length > 200000) {
        err.textContent = "超出 20 万字符上限，请删减后提交。";
        err.classList.remove("hidden");
        return;
      }
      fd.append("pasted_text", text);
    } else {
      if (!fileInput.files || !fileInput.files[0]) {
        err.textContent = "请先选择合同文件。";
        err.classList.remove("hidden");
        return;
      }
      fd.append("file", fileInput.files[0]);
    }
    uploadInProgress = true;
    syncUploadAvailability();
    $("stance-seg").disabled = true; // 上传进行中立场锁定（阳仔线框）
    fd.append("category", categoryOverride || $("category").value);
    // 阶段 1.3：立场随请求上报（默认 neutral）
    fd.append("stance", selectedStance());
    // 确认弹窗里的拍板必须带 force（小智娘门禁 P1）：
    // 否则重传会重跑预审，LLM 持续不同意 = 用户永远开不了审
    if (force) {
      fd.append("force", "1");
      if (confirmationToken) fd.append("confirmation_token", confirmationToken);
    }
    try {
      const res = await fetch("/api/upload", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "上传失败");
      if (data.status === "category_confirm") {
        showPrecheckConfirm(data);
        return;
      }
      state.reviewId = data.review_id;
      state.selectedItemId = null;
      state.stageIdx = 0;
      setReviewHash(data.review_id);
      setWs("running");
      $("results-loading").classList.remove("hidden");
      $("results-body").classList.add("hidden");
      $("results-error").classList.add("hidden");
      $("item-detail").classList.add("hidden");
      revHideAll(); // B7-3a：清单重渲/新审查时三卡一并收起
      resetStages();
      await pollReview();
    } catch (e) {
      err.textContent = e.message || String(e);
      err.classList.remove("hidden");
    } finally {
      uploadInProgress = false;
      syncUploadAvailability();
      $("stance-seg").disabled = false;
    }
  }

  // ===== 阶段 0.2 等待页真实进度（阳仔线框）=====
  // 诚实进度：只点亮后端真实到达的段位，无百分比无倒计时。
  // 阶段 2.1 追加第 4 段 analyzing（质量层）——quality 关闭/降级时后端不发，
  // 等待页自然停在已完成的三段
  const STAGE_ORDER = ["triage", "scanning", "scoring", "analyzing"];
  const STAGE_BADGE = { pending: "等待中", active: "进行中", done: "已完成", error: "未能完成" };

  function resetStages() {
    state.stageIdx = 0;
    document.querySelectorAll("#stage-list .stage").forEach((li) => {
      li.classList.remove("is-active", "is-done", "is-error");
      li.querySelector(".stage-badge").textContent = STAGE_BADGE.pending;
    });
    const legacy = $("stage-legacy");
    if ($("stage-list")) $("stage-list").classList.remove("hidden");
    if (legacy) legacy.classList.add("hidden");
  }

  function updateStages(stage) {
    const list = $("stage-list");
    const legacy = $("stage-legacy");
    if (!list) return;
    if (!stage) {
      // 旧记录无 stage 字段：退化单行文案（兼容不空转）
      list.classList.add("hidden");
      if (legacy) legacy.classList.remove("hidden");
      return;
    }
    list.classList.remove("hidden");
    if (legacy) legacy.classList.add("hidden");
    const idx = STAGE_ORDER.indexOf(stage);
    if (idx < 0) return;
    // 只前进不回退：stage 乱序/重复到达时取 max
    state.stageIdx = Math.max(state.stageIdx || 0, idx);
    document.querySelectorAll("#stage-list .stage").forEach((li, i) => {
      const badge = li.querySelector(".stage-badge");
      li.classList.toggle("is-done", i < state.stageIdx);
      li.classList.toggle("is-active", i === state.stageIdx);
      if (!badge) return;
      if (i < state.stageIdx) badge.textContent = STAGE_BADGE.done;
      else if (i === state.stageIdx) badge.textContent = STAGE_BADGE.active;
      else badge.textContent = STAGE_BADGE.pending;
    });
  }

  function markStageError() {
    // 失败段置 ✕；其后 pending 段保持「等待中」不动——stage 清单答「走到哪」，
    // #results-error 卡答「为什么停」+ 下一步指引（职责划分，阳仔）
    const idx = state.stageIdx || 0;
    document.querySelectorAll("#stage-list .stage").forEach((li, i) => {
      if (i !== idx) return;
      li.classList.remove("is-active");
      li.classList.add("is-error");
      const badge = li.querySelector(".stage-badge");
      if (badge) badge.textContent = STAGE_BADGE.error;
    });
  }

  async function pollReview() {
    const loading = $("results-loading");
    const body = $("results-body");
    const errBox = $("results-error");
    // 快照 reviewId（小智娘复验 P3）：用户中途 Back 走人后，睡醒的循环不得
    // 拿着失效 rid 去 fetch/清 hash，干扰用户刚导航到的新审查
    const rid = state.reviewId;
    // 审查已改为后台任务（上传秒回 review_id）：阶段 1.2 起长合同走分段阅读
    // （最多 4 块 × 每块 ~1 分钟量级），轮询预算放宽到 10 分钟（300 × 2s），
    // done/error 提前退出
    for (let i = 0; i < 300; i++) {
      if (state.reviewId !== rid) return;
      const res = await fetch(`/api/review/${rid}`);
      const data = await res.json();
      if (state.reviewId !== rid) return;
      if (!res.ok) {
        loading.classList.add("hidden");
        errBox.textContent = data.detail || "获取结果失败";
        errBox.classList.remove("hidden");
        // 404（记录不存在/已过期）：清掉 hash，避免刷新永远 404（小智娘 P3-3）
        if (res.status === 404 && state.reviewId === rid) clearReviewHash();
        return;
      }
      state.review = data;
      if (data.status === "processing" || data.status === "pending") {
        updateStages(data.stage);
        // A5：规则已出即可展示清单（AI 未完成横幅），不抹掉规则结果
        if ((data.items || []).length && data.completion) {
          loading.classList.add("hidden");
          renderResults(data, { partial: data.completion !== "fully_complete" });
          body.classList.remove("hidden");
          setWs("results");
          renderShellHistory(); // B7-6 历史侧栏随新记录刷新
        }
        await new Promise((r) => setTimeout(r, 2000));
        continue;
      }
      loading.classList.add("hidden");
      if (data.status === "error") {
        markStageError();
        // 规则已出而后续失败：仍展示已有 items
        if ((data.items || []).length) {
          renderResults(data, { partial: true, failed: true });
          body.classList.remove("hidden");
          renderShellHistory();
          errBox.textContent = data.error || "AI 部分未完成，规则结果仍可查看";
          errBox.classList.remove("hidden");
          return;
        }
        errBox.textContent = data.error || "审查失败，请返回重新上传";
        errBox.classList.remove("hidden");
        return;
      }
      renderResults(data);
      body.classList.remove("hidden");
      renderShellHistory();
      return;
    }
    loading.classList.add("hidden");
    errBox.textContent = "审查超时，请重试。";
    errBox.classList.remove("hidden");
  }


  function coverageOf(data) {
    const sc = (data && data.scorecard) || {};
    if (sc.coverage) return sc.coverage;
    const q = (data && data.quality) || {};
    return q.coverage || null;
  }

  function renderReadingScope(data) {
    const el = $("reading-scope");
    if (!el) return;
    const cov = coverageOf(data);
    if (!cov) {
      // 无 AI 覆盖信息时：规则扫描为全文
      el.textContent = "阅读范围：本次已读全文（规则扫描）";
      el.classList.remove("hidden");
      return;
    }
    if (cov.limited) {
      let line = "合同较长，本次只读到部分内容，结论供参考";
      const range = readClauseRangeLabel(data, cov);
      if (range) line += " · " + range;
      el.textContent = "阅读范围：" + line;
    } else {
      el.textContent = "阅读范围：本次已读全文";
    }
    el.classList.remove("hidden");
  }

  function readClauseRangeLabel(data, cov) {
    const clauses = data.clause_index && data.clause_index.clauses;
    if (!clauses || !clauses.length) return "";
    const unread = cov.unread_ranges || [];
    if (!unread.length && cov.chars_covered && cov.original_chars) {
      const n = Math.max(
        1,
        Math.min(
          clauses.length,
          Math.round((clauses.length * cov.chars_covered) / cov.original_chars)
        )
      );
      return n > 1 ? "已读第 1–" + n + " 段" : "已读第 1 段";
    }
    const unreadIdx = new Set();
    unread.forEach((rng) => {
      if (!rng || rng.length < 2) return;
      const lo = rng[0], hi = rng[1];
      clauses.forEach((c, i) => {
        if (c.start < hi && c.end > lo) unreadIdx.add(i);
      });
    });
    const read = [];
    for (let i = 0; i < clauses.length; i++) {
      if (!unreadIdx.has(i)) read.push(i + 1);
    }
    if (!read.length) return "";
    const a = read[0], b = read[read.length - 1];
    return a === b ? "已读第 " + a + " 段" : "已读第 " + a + "–" + b + " 段";
  }

  function renderFacts(data) {
    const panel = $("facts-panel");
    if (!panel) return;
    let facts = data.facts || [];
    if ((!facts || !facts.length) && data.quality && data.quality.facts) {
      facts = data.quality.facts;
    }
    panel.innerHTML = "";
    const h = document.createElement("h3");
    h.textContent = "事实材料";
    panel.appendChild(h);
    if (!facts || !facts.length) {
      const empty = document.createElement("p");
      empty.className = "facts-empty";
      empty.textContent = "未抽出可核对事实";
      panel.appendChild(empty);
      panel.classList.remove("hidden");
      return;
    }
    const ul = document.createElement("ul");
    ul.className = "facts-list";
    facts.forEach((f) => {
      const li = document.createElement("li");
      const lab = document.createElement("span");
      lab.className = "facts-label";
      lab.textContent = f.label || f.kind || "事实";
      const val = document.createElement("span");
      val.className = "facts-value";
      val.textContent = f.value || "";
      li.appendChild(lab);
      li.appendChild(val);
      ul.appendChild(li);
    });
    panel.appendChild(ul);
    panel.classList.remove("hidden");
  }

  function jumpToEvidence(targetEl, evidence) {
    if (!targetEl) return;
    targetEl.scrollIntoView({ behavior: "smooth", block: "center" });
    targetEl.classList.add("is-flash");
    setTimeout(() => targetEl.classList.remove("is-flash"), 1600);
    // 证据引用：有条款时在旁注提示（不写 EvidenceRef）
    if (evidence && evidence.clause_id) {
      const heading = clauseHeadingById(evidence.clause_id);
      if (heading) {
        const clauseEl = $("detail-clause");
        if (clauseEl) {
          clauseEl.textContent = "证据引用 · 所在条款：" + heading;
          clauseEl.classList.remove("hidden");
        }
      }
    }
  }

  function renderResults(data, opts) {
    const items = data.items || [];
    const blinds = (data.blind_enabled && (data.blind_candidates || []).length)
      ? (data.blind_candidates || [])
      : [];
    const nAtt = items.filter((i) => i.status === "需关注").length;
    const nPass = items.filter((i) => i.status === "通过").length;
    const nBlind = blinds.length;
    let metaExtra = `需关注 ${nAtt} 项 · 已通过 ${nPass} 项`;
    if (nBlind > 0) {
      metaExtra += ` · 补盲 ${nBlind} 项`;
    }
    // 品类存疑非阻断提示（老钱金标：知情权不能省，打断权必须不给）
    const suspectBox = $("precheck-suspect");
    if (data.precheck && data.precheck.suspect) {
      suspectBox.textContent =
        `品类存疑：本报告按「${data.category_label || data.category}」清单审查，` +
        `AI 预判倾向「${data.precheck.detected_type || "其他类型"}」（把握较低）。` +
        "结论请结合文件实际类型阅读。";
      suspectBox.classList.remove("hidden");
    } else {
      suspectBox.classList.add("hidden");
    }
    // 阶段 1.3 分支 C 立场知情提示（非阻断；文案服务端下发，前端只渲染）
    const stanceNoticeBox = $("stance-notice");
    const noticeText = data.precheck && data.precheck.stance_notice_text;
    if (noticeText) {
      stanceNoticeBox.textContent = noticeText;
      stanceNoticeBox.classList.remove("hidden");
    } else {
      stanceNoticeBox.classList.add("hidden");
    }
    // 立场声明（老钱裁决书：中性也声明——按哪个方向读必须摆在明面上）
    const stanceDecl = data.stance_declaration || "";
    // 阶段 2.3 IA 重排：JS 只整写 #results-meta-main（导出按钮在静态兄弟
    // #meta-actions 里，防 innerHTML 抹除）；#results-meta 外层仍含全部文本，
    // e2e/读屏语义不变
    $("results-meta-main").innerHTML =
      `<strong>${escapeHtml(data.filename || "")}</strong>` +
      ` · ${escapeHtml(data.category_label || data.category || "")}` +
      `<br/>${metaExtra}`;

    const provenance = data.rule_provenance;
    const ruleInfo = document.createElement("p");
    ruleInfo.className = "stance-declaration";
    if (provenance && provenance.source === "local_file" && /^[0-9a-f]{64}$/.test(provenance.content_sha256 || "")) {
      ruleInfo.textContent = `选定规则文件：本机 · 摘要 ${provenance.content_sha256.slice(0, 12)}`;
      ruleInfo.title = `完整 SHA-256：${provenance.content_sha256}；该摘要不代表完整运行环境。`;
    } else if (provenance && provenance.source === "database_test" && /^[0-9a-f]{64}$/.test(provenance.content_sha256 || "")) {
      ruleInfo.textContent = `选定规则：数据库试验版本 · 代次 ${provenance.generation} · 摘要 ${provenance.content_sha256.slice(0, 12)}`;
      ruleInfo.title = `版本 ${provenance.version_id}，完整 SHA-256：${provenance.content_sha256}；未正式发布。`;
    } else {
      ruleInfo.textContent = "选定规则文件：版本未知";
    }
    $("results-meta-main").appendChild(ruleInfo);

    // 阶段 1.1 条款索引：meta 行露出「已识别 N 段」（无索引时静默，旧记录兼容）
    const nClauses = data.clause_index && data.clause_index.count;
    if (nClauses > 0) {
      const clauseNote = document.createElement("span");
      clauseNote.className = "clause-count-note";
      clauseNote.textContent = ` · 已识别条款 ${nClauses} 段`;
      $("results-meta-main").appendChild(clauseNote);
    }
    // 阶段 1.3 立场声明行（服务端生成，含「核查口径不因立场而改变」语义）
    if (stanceDecl) {
      const decl = document.createElement("p");
      decl.className = "stance-declaration";
      decl.textContent = stanceDecl;
      $("results-meta-main").appendChild(decl);
    }
    // A4：胶囊 + 铁律旁注 + 「谁受益、谁担责」引导（常驻，不折叠）
    renderStanceChrome(data);

    // 部分完成横幅
    let banner = document.getElementById("partial-banner");
    if (!banner) {
      banner = document.createElement("p");
      banner.id = "partial-banner";
      banner.className = "partial-banner hidden";
      const meta = $("results-meta");
      if (meta && meta.parentNode) meta.parentNode.insertBefore(banner, meta.nextSibling);
    }
    const partial = !!(opts && opts.partial);
    if (partial) {
      const doneRules = data.completion === "rules_complete";
      banner.textContent = doneRules
        ? "规则已出，AI 评分尚未完成——清单结果可先看，导出需等全部完成"
        : (opts && opts.failed)
          ? "AI 部分未完成；规则核查结果仍保留"
          : "规则已出，AI 尚未全部完成";
      banner.classList.remove("hidden");
    } else {
      banner.textContent = "";
      banner.classList.add("hidden");
    }

    renderReadingScope(data);
    renderFacts(data);

    // M4：审查完成后开放报告导出（GET /api/review/{id}/report）
    if (data.id && data.status === "done") {
      $("btn-export-report").href = `/api/review/${data.id}/report`;
      $("meta-actions").classList.remove("hidden");
      const note = $("export-scope-note");
      if (note) {
        note.textContent = data.export_scope_note
          || "报告只含本次读到并展示的内容；未读部分不写入结论";
      }
    } else if ($("meta-actions")) {
      $("meta-actions").classList.add("hidden");
    }
    renderScorecard(data);
    const list = $("item-list");
    list.innerHTML = "";
    state.selectedItemId = null;
    // 结果重绘会关闭详情，不能继续把旧条目标为当前项。
    if (state.shellContextKey.startsWith("item:")) state.shellContextKey = "checklist";
    $("item-detail").classList.add("hidden");
    syncSideEmpty();
    revHideAll(); // B7-3a：清单重渲时三卡一并收起

    items.forEach((item) => {
      list.appendChild(buildItemRow(item, { blind: false }));
    });

    blinds.forEach((item) => {
      list.appendChild(buildItemRow(item, { blind: true }));
    });

    // Surface skip messages (e.g. 缺少原文依据) without fake 需关注 rows
    let skipEl = document.getElementById("blind-skip-note");
    if (!skipEl) {
      skipEl = document.createElement("p");
      skipEl.id = "blind-skip-note";
      skipEl.className = "blind-skip-note hidden";
      list.parentNode.insertBefore(skipEl, list.nextSibling);
    }
    const skips = (data.blind_enabled && (data.blind_skipped_messages || []).length)
      ? data.blind_skipped_messages
      : [];
    if (skips.length) {
      skipEl.textContent = skips.join("；");
      skipEl.classList.remove("hidden");
    } else {
      skipEl.textContent = "";
      skipEl.classList.add("hidden");
    }

    renderAiFindings(data);
    renderObjections(data);
    // B7-6 对话工作台：历史流恢复（刷新/换机不丢）+ 左栏下区导航刷新；
    // 工作台在结果态常驻（未选条目也可看历史——codex 十二轮 P2-5）
    renderThreadFromData(threadTurnsForScope(
      ((data.ask_thread || {}).turns) || []));
    renderShellContext();
    syncShellChrome();
    const wb = $("ask-workbench");
    if (wb) wb.classList.remove("hidden");
  }

  /** 阶段 2.1 质量层：清单之后的「AI 观察」虚线容器。
   * 参谋不是裁判：不计分、不改档位；每条带原文引用+待人工确认。
   * 不可用（available=false）与旧记录（quality=null）同走静默隐藏。
   * 模型态字段一律 textContent，零 innerHTML 拼接（escapeHtml 之上再不给拼接机会）。 */
  // 阶段 2.1 三维度人话化显示（九哥裁定 09-13）：枚举英文不变，只换显示文案，
  // 与等待页副标题「有没有漏写、有没有自相矛盾、对您的影响」逐字呼应
  const QUALITY_DIM_LABEL = {
    completeness: "有没有漏写",
    consistency: "有没有自相矛盾",
    impact: "对您的影响",
  };


  /** B7-5a 统一「AI 发现」面板：观察+核验疑点合并为一条流水线。
   * 发现 → 自动取证核对 → 人拍板（确认/有异议）→ 事实类确认后物化为
   * 清单检查项（可生成修改建议/可追问/入报告）；有异议=反悔撤回；
   * 派生问题类的确认走既有 confirm 链（决定记录进报告「人工决定与确认」）。
   * 观点类（对您的影响）无原文可核，如实标注「观点·无核对」，不可改写。
   * 数据不可用（旧记录异常形态）整卡静默隐藏；textContent 纪律同前。 */
  const VERIFY_ASIDE = "主动核查只提疑点，不改变清单规则档";
  const VERIFY_FLOW = ["疑点", "取证", "核对", "问你"];
  const FINDING_STATUS_LABEL = {
    pending: "待确认",
    viewed: "观点·无核对",
    confirmed: "已确认",
    disputed: "已争议撤回",
    rechecked: "已再审",
  };

  async function refreshReviewAndRender(reviewId) {
    try {
      const res = await fetch(`/api/review/${reviewId}`);
      if (!res.ok) return;
      const data = await res.json();
      state.review = data;
      renderResults(data, { partial: data.completion !== "fully_complete" });
    } catch (err) {
      console.warn("ai-finding refresh error", err);
    }
  }

  async function submitFindingStatus(reviewId, findingKey, status) {
    if (!reviewId || !findingKey) return;
    try {
      const res = await fetch("/api/review/" + reviewId + "/ai-finding/status", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ finding_key: findingKey, status: status }),
      });
      const body = await res.json();
      if (!res.ok || !body.ok) {
        console.warn("ai-finding status failed", body && body.error);
        return;
      }
      await refreshReviewAndRender(reviewId);
    } catch (err) {
      console.warn("ai-finding status error", err);
    }
  }

  async function submitVerifyRecheck(reviewId, questionId) {
    if (!reviewId || !questionId) return;
    try {
      const res = await fetch("/api/review/" + reviewId + "/reverify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question_id: questionId }),
      });
      const body = await res.json();
      if (!res.ok || !body.ok) {
        console.warn("reverify failed", body && body.error);
        return;
      }
      await refreshReviewAndRender(reviewId);
    } catch (err) {
      console.warn("reverify error", err);
    }
  }

  function renderAiFindings(data) {
    const panel = $("ai-findings-panel");
    if (!panel) return;
    const af = data.ai_findings;
    const list = (af && af.available && Array.isArray(af.findings))
      ? af.findings
      : [];
    if (!list.length) {
      panel.innerHTML = "";
      panel.classList.add("hidden");
      return;
    }
    panel.innerHTML = "";

    const head = document.createElement("div");
    head.className = "quality-head";
    const badge = document.createElement("span");
    badge.className = "source-badge quality";
    badge.textContent = "AI 发现";
    head.appendChild(badge);
    const disc = document.createElement("span");
    disc.className = "quality-disclaimer";
    disc.textContent = "以下包含 AI 的分析观点，仅供参考；有原文锚点的发现经您确认后才列入清单。";
    head.appendChild(disc);
    panel.appendChild(head);

    // 再核余量（沿用原需你确认预算行：只对派生问题类生效）
    const v = data.verify;
    if (v && v.available) {
      const budget = v.budget || {};
      const roundsLeft = typeof budget.rounds_remaining === "number"
        ? budget.rounds_remaining
        : Math.max(0, (v.max_rounds || 0) - (v.rounds_used || 0));
      const bud = document.createElement("p");
      bud.className = "verify-budget";
      bud.textContent = "还可再核 " + roundsLeft + " 次"
        + (typeof budget.questions_pending === "number"
          ? " · 待核实 " + budget.questions_pending + " 条"
          : "");
      panel.appendChild(bud);
    }

    const ul = document.createElement("ul");
    ul.className = "quality-list";
    list.forEach((f) => {
      const li = document.createElement("li");
      li.className = "quality-item verify-item";
      li.dataset.findingKey = f.finding_key || "";

      const line1 = document.createElement("p");
      line1.className = "quality-title-line";
      const dim = document.createElement("span");
      dim.className = "quality-dim";
      dim.textContent = f.source_type === "standalone"
        ? "需核实"
        : (QUALITY_DIM_LABEL[f.dimension] || "观察");
      line1.appendChild(dim);
      const title = document.createElement("span");
      title.className = "quality-title";
      title.textContent = f.title || "";
      line1.appendChild(title);
      const st = document.createElement("span");
      st.className = "verify-status";
      // 人的决定与核对进度分开呈现（codex 四轮 P1-1）：已再审只附加显示，
      // 不吞掉确认状态
      st.textContent = (FINDING_STATUS_LABEL[f.status] || f.status || "")
        + (f.check_state === "rechecked" ? "·已再审" : "");
      line1.appendChild(st);
      li.appendChild(line1);

      if (f.comment) {
        const c = document.createElement("p");
        c.className = "quality-comment";
        c.textContent = f.comment;
        li.appendChild(c);
      }

      if (f.quote) {
        const quote = document.createElement("div");
        quote.className = "quality-quote";
        quote.textContent = "原文：" + f.quote;
        li.appendChild(quote);
        const jump = document.createElement("button");
        jump.type = "button";
        jump.className = "link evidence-jump";
        jump.textContent = "看原文";
        jump.onclick = () => jumpToEvidence(quote, f.clause_id || null);
        li.appendChild(jump);
      }

      // 跨源标注（B7-5a）：同主题规则条目名，同主题≠结论一致
      // B7-5b C3：带 rule_item_id 时可点 → 跳到该规则条目并选中
      if (f.rule_link) {
        const rl = document.createElement("p");
        rl.className = "quality-meta-line";
        const tag = document.createElement("span");
        tag.className = "quality-clause";
        tag.textContent = f.rule_link;
        rl.appendChild(tag);
        if (f.rule_item_id) {
          const go = document.createElement("button");
          go.type = "button";
          go.className = "link finding-jump";
          go.textContent = "清单相关条目 ↗";
          go.onclick = () => jumpToItem(f.rule_item_id);
          rl.appendChild(go);
        }
        li.appendChild(rl);
      }

      // 条款锚 + 核对证据（派生问题类）：核对结论中文直陈
      const heading = f.clause_id ? clauseHeadingById(f.clause_id) : null;
      if (heading || f.verification) {
        const verLabel = {
          verified: "摘句对得上",
          ambiguous: "摘句位置不唯一",
          missing: "原文未找到摘句",
          unverified: "尚未核对",
        };
        const meta = document.createElement("p");
        meta.className = "verify-meta";
        if (heading) {
          const cs = document.createElement("span");
          cs.textContent = "条款 " + heading;
          meta.appendChild(cs);
        }
        if (f.verification) {
          const ver = document.createElement("span");
          ver.textContent = verLabel[f.verification] || f.verification;
          meta.appendChild(ver);
        }
        li.appendChild(meta);
      }

      // 物化状态：确认后已列入逐条清单
      // B7-5b C3：在线（非撤回）且已知 item_id 时可点 → 回跳清单该条
      if (f.materialized) {
        const mat = document.createElement("p");
        mat.className = "verify-meta";
        const mt = document.createElement("span");
        mt.textContent = f.status === "disputed"
          ? "已从清单撤回（可恢复确认）"
          : "已列入下方清单，可生成修改建议、可追问";
        mat.appendChild(mt);
        if (f.status !== "disputed" && f.item_id) {
          const go = document.createElement("button");
          go.type = "button";
          go.className = "link finding-jump";
          go.textContent = "清单中的这条 ↗";
          go.onclick = () => jumpToItem(f.item_id);
          mat.appendChild(go);
        }
        li.appendChild(mat);
      }

      const actions = document.createElement("div");
      actions.className = "verify-actions";

      if (!f.fact_type && f.status !== "disputed") {
        const askOpinion = document.createElement("button");
        askOpinion.type = "button";
        askOpinion.className = "link";
        askOpinion.textContent = "讨论这个观点";
        askOpinion.onclick = () => openItemAsk({
          id: "opinion:" + f.finding_key, name: f.title || "AI 观点",
          status: "AI 观点", tag_source: "ai_opinion", note: f.comment || "",
          quote: f.quote || "", clause_ids: f.clause_id ? [f.clause_id] : [], hits: [],
        });
        actions.appendChild(askOpinion);
        if (!f.materialized && f.anchor_verified) {
          const confirmOpinion = document.createElement("button");
          confirmOpinion.type = "button";
          confirmOpinion.className = "verify-btn-primary";
          confirmOpinion.textContent = "确认并列入清单";
          confirmOpinion.onclick = () => submitFindingStatus(data.id, f.finding_key, "confirmed");
          actions.appendChild(confirmOpinion);
        }
      }

      if (f.status === "pending" && f.fact_type) {
        const btnOk = document.createElement("button");
        btnOk.type = "button";
        btnOk.className = "verify-btn-primary";
        btnOk.textContent = "确认无误";
        btnOk.onclick = () => submitFindingStatus(data.id, f.finding_key, "confirmed");
        actions.appendChild(btnOk);

        const btnNo = document.createElement("button");
        btnNo.type = "button";
        btnNo.className = "verify-btn-secondary";
        btnNo.textContent = "有异议";
        btnNo.onclick = () => submitFindingStatus(data.id, f.finding_key, "disputed");
        actions.appendChild(btnNo);
      } else if (f.status === "confirmed") {
        const btnUndo = document.createElement("button");
        btnUndo.type = "button";
        btnUndo.className = "verify-btn-secondary";
        btnUndo.textContent = "有异议（撤回）";
        btnUndo.onclick = () => submitFindingStatus(data.id, f.finding_key, "disputed");
        actions.appendChild(btnUndo);

        // 再审入口（B7-5b §4，codex 七轮 P2：仅 ≥1024 调整；<1024 保留现状）
        // 桌面：去掉常驻 ↻ 半成品图标（无 CSS=隐形入口+隐形扣费双杀），
        // 改条件化文字链接——只在「上次核对没把握」时出现；结论「摘句对得上」
        // 不出口（白耗余量）。移动端：↻ 图标照旧
        if (f.question_id) {
          if (mqDesktop.matches) {
            const lowConf = !f.verification
              || f.verification === "unverified"
              || f.verification === "ambiguous"
              || f.verification === "missing";
            if (lowConf) {
              const btnRe = document.createElement("button");
              btnRe.type = "button";
              btnRe.className = "link evidence-jump";
              btnRe.textContent = "再核一次（耗 1 次余量）";
              btnRe.onclick = () => submitVerifyRecheck(data.id, f.question_id);
              actions.appendChild(btnRe);
            }
          } else {
            const btnRe = document.createElement("button");
            btnRe.type = "button";
            btnRe.className = "verify-btn-recheck";
            btnRe.title = "再核一次（消耗再核余量）";
            btnRe.textContent = "↻";
            btnRe.onclick = () => submitVerifyRecheck(data.id, f.question_id);
            actions.appendChild(btnRe);
          }
        }
      } else if (f.status === "disputed") {
        const btnRevive = document.createElement("button");
        btnRevive.type = "button";
        btnRevive.className = "verify-btn-secondary";
        // 事实类恢复确认（复活检查项）；观点类恢复已阅（不物化）
        btnRevive.textContent = (f.fact_type || f.materialized) ? "恢复确认" : "恢复已阅";
        btnRevive.onclick = () => submitFindingStatus(
          data.id, f.finding_key, (f.fact_type || f.materialized) ? "confirmed" : "viewed");
        actions.appendChild(btnRevive);
      } else if (!f.fact_type) {
        // 观点类：默认已阅，仅提供异议入口（观点不物化、不可改写）
        const btnNo = document.createElement("button");
        btnNo.type = "button";
        btnNo.className = "verify-btn-secondary";
        btnNo.textContent = "有异议";
        btnNo.onclick = () => submitFindingStatus(data.id, f.finding_key, "disputed");
        actions.appendChild(btnNo);
      }
      if (actions.childNodes.length) li.appendChild(actions);
      ul.appendChild(li);
    });
    panel.appendChild(ul);
    panel.classList.remove("hidden");
  }
  /** 阶段 3 异议层：规则异议候选（疑似误报/疑似漏报）。
   * 铁律 3：异议永不改档位——这里只展示候选线索；「采纳」只生成规则改进
   * 提案供人工评审，不是当次改判。只渲染 accepted=true 的条目
   * （五要件拒收条目是内部留痕，不外露）；不可用与旧记录静默隐藏。
   * 模型态字段一律 textContent，零 innerHTML 拼接（同质量层纪律）。 */
  const OBJECTION_DIR_LABEL = {
    false_positive: "疑似误报",
    omission: "疑似漏报",
  };

  function renderObjections(data) {
    const panel = $("objections-panel");
    if (!panel) return;
    const obj = data.objections;
    const list = (obj && obj.available && Array.isArray(obj.objections))
      ? obj.objections
      : [];
    const shown = list.filter((x) => x && x.accepted);
    if (!shown.length) {
      panel.innerHTML = "";
      panel.classList.add("hidden");
      return;
    }
    panel.innerHTML = "";

    const head = document.createElement("div");
    head.className = "quality-head";
    const badge = document.createElement("span");
    badge.className = "source-badge quality";
    badge.textContent = "规则异议";
    head.appendChild(badge);
    const disclaimer = document.createElement("span");
    disclaimer.className = "quality-disclaimer";
    disclaimer.textContent = obj.disclaimer || "异议只是候选线索，不改变逐条核查结论；是否成立由人工与规则修订决定。";
    head.appendChild(disclaimer);
    panel.appendChild(head);

    const ul = document.createElement("ul");
    ul.className = "quality-list";
    list.forEach((ob, rawIndex) => {
      if (!ob || !ob.accepted) return; // 拒收留痕不渲染，但保留原始下标供采纳
      const li = document.createElement("li");
      li.className = "quality-item";

      const line1 = document.createElement("p");
      line1.className = "quality-title-line";
      const dir = document.createElement("span");
      dir.className = "quality-dim";
      dir.textContent = OBJECTION_DIR_LABEL[ob.direction] || "异议";
      line1.appendChild(dir);
      const title = document.createElement("span");
      title.className = "quality-title";
      title.textContent = itemLabelById(ob.item_id) || "对一条规则结论的异议";
      line1.appendChild(title);
      li.appendChild(line1);

      if (ob.quote) {
        const quote = document.createElement("div");
        quote.className = "quality-quote";
        quote.textContent = "原文：" + ob.quote;
        li.appendChild(quote);
        const jump = document.createElement("button");
        jump.type = "button";
        jump.className = "link evidence-jump";
        jump.textContent = "看原文";
        jump.onclick = () => jumpToEvidence(quote, { clause_id: ob.clause_id || null });
        li.appendChild(jump);
      }

      if (ob.legal_reasoning) {
        const reasoning = document.createElement("p");
        reasoning.className = "quality-comment";
        reasoning.textContent = ob.legal_reasoning;
        li.appendChild(reasoning);
      }

      // 提案文本：采纳后人工评审的唯一输入（3.2 交付物出口，textContent 零拼接）
      if (ob.proposal) {
        const proposal = document.createElement("p");
        proposal.className = "quality-comment objection-proposal";
        proposal.textContent = "改进提案：" + ob.proposal;
        li.appendChild(proposal);
      }

      const line4 = document.createElement("p");
      line4.className = "quality-meta-line";
      const heading = clauseHeadingById(ob.clause_id);
      if (heading) {
        const clause = document.createElement("span");
        clause.className = "quality-clause";
        clause.textContent = "条款 " + heading;
        line4.appendChild(clause);
      }
      if (ob.clause_ambiguous) {
        // 外审批 2：摘句跨多条款时明示（受理但归属不定，人工确认时重点核对）
        const amb = document.createElement("span");
        amb.className = "quality-clause";
        amb.textContent = "摘句跨多个条款";
        line4.appendChild(amb);
      }
      const confirm = document.createElement("span");
      confirm.className = "quality-confirm";
      confirm.textContent = "待人工确认";
      line4.appendChild(confirm);
      li.appendChild(line4);

      // 采纳动作：只生成规则改进提案（复制给人评审），不改当次结论
      const adoptBtn = document.createElement("button");
      adoptBtn.type = "button";
      adoptBtn.className = "link objection-adopt";
      if (ob.adopted && ob.decision && ob.decision.consistency === "consistent") {
        adoptBtn.textContent = "已采纳为改进提案（新版本左侧可评审）";
        adoptBtn.disabled = true;
      } else if (ob.adopted) {
        adoptBtn.textContent = ob.claim_id ? "提案已变化，请核对后重新提交" : "提案证据已失效，请重新审查合同";
        adoptBtn.disabled = !ob.claim_id;
        if (ob.claim_id) adoptBtn.onclick = () => adoptObjection(data.id, rawIndex, adoptBtn);
      } else {
        adoptBtn.textContent = "采纳为规则改进提案";
        adoptBtn.onclick = () =>
          adoptObjection(data.id, rawIndex, adoptBtn);
      }
      li.appendChild(adoptBtn);

      ul.appendChild(li);
    });
    panel.appendChild(ul);
    panel.classList.remove("hidden");
  }

  async function adoptObjection(reviewId, index, btn) {
    if (!reviewId || typeof index !== "number") return;
    btn.disabled = true;
    try {
      const res = await fetch("/api/review/" + reviewId + "/objections/adopt", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ index }),
      });
      const body = await res.json();
      if (!res.ok) {
        console.warn("adopt failed", body && body.detail);
        btn.disabled = false;
        return;
      }
      if (state.review && state.review.id === reviewId && state.review.objections
          && Array.isArray(state.review.objections.objections)) {
        if (body && Array.isArray(body.objections) && body.objections[index]) {
          state.review.objections.objections[index] = body.objections[index];
        } else {
          state.review.objections.objections[index].adopted = true;
        }
      }
      btn.textContent = "已采纳为改进提案（新版本左侧可评审）";
    } catch (err) {
      console.warn("adopt error", err);
      btn.disabled = false;
    }
  }
  function renderScorecard(data) {
    const card = $("score-card");
    const sc = data.scorecard || {};
    if (!sc.available || typeof sc.total !== "number") {
      card.classList.add("hidden");
      card.removeAttribute("data-reason");
      if (sc.reason === "no_llm_key") {
        const note = document.createElement("span");
        note.className = "score-unavailable";
        note.textContent = " · 评分暂未开通（其余逐条结果不受影响）";
        // 阶段 2.3：跟随正文区（#results-meta-main），不落到导出按钮后面
        $("results-meta-main").appendChild(note);
      }
      return;
    }
    card.classList.remove("hidden");
    $("score-total").textContent = String(sc.total);
    const tier = sc.tier || {};
    $("score-grade").textContent = [tier.label, tier.hint].filter(Boolean).join("：");
    $("score-summary").textContent = sc.summary || "";
    $("score-disclaimer").textContent =
      (sc.disclaimer || "模型评分仅供参考，以逐条规则结论为准") +
      ((sc.coverage && sc.coverage.limited)
        ? "（合同较长，本次只读到部分内容，结论供参考；规则扫描仍为全文）"
        : "");
    const capsEl = $("score-caps");
    const caps = sc.caps_applied || [];
    if (caps.length) {
      capsEl.textContent = caps.join("；");
      capsEl.classList.remove("hidden");
    } else {
      capsEl.textContent = "";
      capsEl.classList.add("hidden");
    }
    const breakdown = $("score-breakdown");
    breakdown.innerHTML = "";
    (sc.segments || []).forEach((seg) => {
      const li = document.createElement("li");
      li.className = "score-seg";
      if (seg.na) {
        li.innerHTML =
          `<span class="score-seg-name">${escapeHtml(seg.name)}</span>` +
          `<span class="score-seg-score">—</span>` +
          `<span class="score-seg-note">本类不适用</span>`;
      } else {
        li.innerHTML =
          `<span class="score-seg-name">${escapeHtml(seg.name)}</span>` +
          `<span class="score-seg-score">${seg.score}/${seg.weight}</span>` +
          `<span class="score-seg-note">${escapeHtml(seg.comment || "")}</span>`;
        // P2-3 双向立场对照（失衡段观察素材：铁律 3，只呈现不裁决）
        const dir = seg.bias_direction;
        if ((dir === "pro_a" || dir === "pro_b") && (seg.bias_impact_a || seg.bias_impact_b)) {
          const bias = document.createElement("div");
          bias.className = "score-seg-bias";
          const dirLabel = dir === "pro_a" ? "该段约定偏向甲方" : "该段约定偏向乙方";
          bias.innerHTML =
            `<span class="score-bias-dir">${escapeHtml(dirLabel)}</span>` +
            (seg.bias_impact_a ? `<div class="score-bias-line">【若你是甲方】${escapeHtml(seg.bias_impact_a)}</div>` : "") +
            (seg.bias_impact_b ? `<div class="score-bias-line">【若你是乙方】${escapeHtml(seg.bias_impact_b)}</div>` : "");
          li.appendChild(bias);
        }
      }
      breakdown.appendChild(li);
    });
  }

  function buildItemRow(item, opts) {
    const isBlind = !!(opts && opts.blind);
    const li = document.createElement("li");
    li.className = isBlind
      ? "item blind-candidate"
      : `item ${statusClass(item.status)}`;
    li.dataset.itemId = isBlind ? `blind:${item.id}` : item.id;
    li.dataset.blind = isBlind ? "1" : "0";
    li.setAttribute("role", "button");
    li.setAttribute("aria-pressed", "false");
    li.tabIndex = 0;

    const head = document.createElement("div");
    head.className = "item-head";

    const nameSpan = document.createElement("span");
    nameSpan.className = "item-name";
    nameSpan.textContent = item.name || "";

    const badges = document.createElement("span");
    badges.className = "item-badges";

    const statusTag = document.createElement("span");
    statusTag.className = `tag ${statusClass(item.status)}`;
    statusTag.textContent = statusLabel(item.status);
    badges.appendChild(statusTag);

    if (!isBlind && item.status === "需关注") {
      const ruleBadge = document.createElement("span");
      ruleBadge.className = "source-badge rule";
      ruleBadge.textContent = "系统核查";
      badges.appendChild(ruleBadge);
    }
    if (isBlind) {
      const blindBadge = document.createElement("span");
      blindBadge.className = "source-badge blind";
      // 九哥词表：补盲区淡紫「补盲」；「待核实」只留给需你确认区
      blindBadge.textContent = "补盲";
      badges.appendChild(blindBadge);
    }

    head.appendChild(nameSpan);
    head.appendChild(badges);
    li.appendChild(head);

    if (isBlind) {
      const cap = document.createElement("div");
      cap.className = "item-caption";
      // M3.5：评分卡点名的候选走文案区分，不加第三种颜色（阳仔决策）
      cap.textContent = item.named_by_scorecard
        ? "候选，需人工确认 · 来自评分卡点名"
        : "候选，需人工确认";
      li.appendChild(cap);
    } else {
      // 阶段 2.3 IA 重排：每条露一句话摘要（note 首句，≤60 字；空则不渲染）
      const summary = firstSentence(item.note || "");
      if (summary) {
        const cap = document.createElement("div");
        cap.className = "item-caption";
        cap.textContent = summary;
        li.appendChild(cap);
      }
    }

    const viewItem = { ...item, _blind: isBlind };
    li.addEventListener("click", () => selectItem(viewItem));
    li.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        selectItem(viewItem);
      }
    });
    return li;
  }

  /** 阶段 1.1 条款锚点：clause_ids[0] → clause_index 查表，返回 heading。
   *  无索引（旧记录）/未定位/查不到 → 空串（调用方据此隐藏徽章）。 */
  function clauseHeadingFor(item) {
    const ids = (item && item.clause_ids) || [];
    const index = state.review && state.review.clause_index;
    if (!ids.length || !index || !Array.isArray(index.clauses)) return "";
    const target = index.clauses.find((c) => c.id === ids[0]);
    return (target && target.heading) || "";
  }

  /** 阶段 2.1 质量层：按单个 clause_id 查条款标题（查不到静默——
   * 伪造 id 已在服务端归一 null，此处只防旧记录/索引缺失）。 */
  function clauseHeadingById(clauseId) {
    if (!clauseId) return "";
    const index = state.review && state.review.clause_index;
    if (!index || !Array.isArray(index.clauses)) return "";
    const target = index.clauses.find((c) => c.id === clauseId);
    return (target && target.heading) || "";
  }

  /** 阶段 3 异议层：条目 id → 清单显示名（异议面板标题用）。 */
  function itemLabelById(itemId) {
    if (!itemId) return "";
    const items = state.review && state.review.items;
    if (!Array.isArray(items)) return "";
    const target = items.find((it) => it && it.id === itemId);
    return (target && (target.name || target.title)) || "";
  }

  function selectItem(item) {
    // B7-6：整壳统一——所有尺寸都是行内详情（移动端 hash 详情页随三屏
    // 模型退役；对话工作台入口亦走此路径）
    const selKey = item._blind ? `blind:${item.id}` : item.id;
    state.selectedItemId = selKey;
    document.querySelectorAll(".item").forEach((el) => {
      const selected = el.dataset.itemId === selKey;
      el.classList.toggle("selected", selected);
      el.setAttribute("aria-pressed", selected ? "true" : "false");
    });
    setShellContextActive(item.status === "需关注" && !item._blind ? `item:${item.id}` : "checklist");

    const detail = $("item-detail");
    const noteEl = $("detail-note");
    const quoteEl = $("detail-quote");
    const actions = $("detail-actions");
    const clauseEl = $("detail-clause");

    // 阶段 1.1 条款锚点：clause_ids[0] → clause_index 查表露出「所在条款」。
    // 无索引（旧记录）/未定位到条款 → 静默隐藏，绝不占位。
    const clauseInfo = clauseHeadingFor(item);
    if (clauseInfo) {
      clauseEl.textContent = `所在条款：${clauseInfo}`;
      clauseEl.classList.remove("hidden");
    } else {
      clauseEl.textContent = "";
      clauseEl.classList.add("hidden");
    }

    noteEl.textContent = item.note || "（无说明）";
    const relatedEl = $("detail-ai-links");
    if (relatedEl) {
      relatedEl.innerHTML = "";
      const findings = state.review && state.review.ai_findings && state.review.ai_findings.findings;
      const related = Array.isArray(findings) ? findings.filter((f) => f.rule_item_id === item.id) : [];
      relatedEl.classList.toggle("hidden", related.length === 0);
      related.forEach((finding) => {
        const link = document.createElement("button");
        link.type = "button";
        link.className = "link";
        link.textContent = "相关 AI 发现：" + (finding.title || "查看") + " ↗";
        link.onclick = () => {
          const target = Array.from(document.querySelectorAll(".quality-item[data-finding-key]"))
            .find((el) => el.dataset.findingKey === finding.finding_key);
          if (target) target.scrollIntoView({ behavior: "smooth", block: "center" });
        };
        relatedEl.appendChild(link);
      });
    }
    const jumpBtn = $("detail-evidence-jump");
    if (item.quote) {
      quoteEl.classList.remove("empty");
      quoteEl.innerHTML = highlightQuoteHtml(item.quote, item.hits || []);
      if (jumpBtn) {
        jumpBtn.classList.remove("hidden");
        jumpBtn.onclick = () => jumpToEvidence(quoteEl, item.evidence || null);
      }
    } else {
      quoteEl.classList.add("empty");
      quoteEl.textContent = "暂无原文摘句";
      if (jumpBtn) {
        jumpBtn.classList.add("hidden");
        jumpBtn.onclick = null;
      }
    }

    // B7-5b 详情头（右栏离清单远，详情必须自带身份）：名+档位 tag+来源徽章
    const head = $("detail-head");
    if (head) {
      head.innerHTML = "";
      const nm = document.createElement("span");
      nm.className = "detail-head-name";
      nm.textContent = item.name || "";
      head.appendChild(nm);
      head.appendChild(_statusTagEl(item));
      const hb = document.createElement("span");
      hb.className = item._blind
        ? "source-badge blind"
        : (item.tag_source === "ai_finding" || item.tag_source === "ai_opinion"
          ? "source-badge quality" : "source-badge rule");
      hb.textContent = item._blind
        ? "补盲"
        : (item.tag_source === "ai_finding" ? "AI 发现" : item.tag_source === "ai_opinion" ? "AI 观点" : "系统核查");
      head.appendChild(hb);
      head.classList.remove("hidden");
    }

    // Blind candidates need human confirm; do not offer rule-style ask as if stamped
    if (item.status === "需关注" && !item._blind) {
      actions.classList.remove("hidden");
      $("detail-ask").onclick = () => openItemAsk(item);
      // B7-6d（codex 拍板规则①）：选中即同步——标题/输入目标/发送对象
      // 跟选中走，无需再点一次「问清楚」。工作台常驻露出（不抢焦点不
      // 滚动，openItemAsk 才聚焦）；草稿按条目留存，切换不丢
    } else {
      actions.classList.add("hidden");
      $("detail-ask").onclick = null;
    }
    // 即使新条目不可追问，也要更新目标并取消旧条目的界面响应。
    const wb = $("ask-workbench");
    if (wb) wb.classList.remove("hidden");
    fillAskContext(item);
    renderThreadFromData(threadTurnsForScope(
      (state.review && state.review.ask_thread
        && state.review.ask_thread.turns) || []));

    renderDraftEntry(item);

    // B7-3a 三卡：符合条件的检查项挂载（GET state 只读恢复，零消耗）
    if (revEligible(item) && state.reviewId) {
      loadRevCards(state.reviewId, item);
    } else {
      $("rev-cards").classList.add("hidden");
    }

    detail.classList.remove("hidden");
    syncSideEmpty();
    if (mqDesktop.matches) {
      const side = document.querySelector(".col-side");
      if (side) side.scrollTop = 0;
    } else {
      detail.scrollIntoView({ behavior: "smooth", block: "nearest" });
    }
  }

  /** 阶段 2.4：移动端点条目 = 独立详情页。hash 是唯一事实源——写 hash 后由
   * hashchange 统一驱动视图（Back 手势/返回键免费获得）；同 hash 重复点击
   * 不触发事件（已在页上，符合直觉）。 */
  /** 阶段 2.4 详情/追问屏已随 B7-6 三屏模型退役（hash 详情页/弹窗均废，
   * 统一为对话工作台 openItemAsk）。fillAskContext 全量初始化保留： */
  /** B7-5b（codex 八轮 P1-1 补明）：两种入口共用**完整初始化**——抽取范围
   * 是 openAskDetail 的全部前置工作（登记/seq 判废/立场文案/状态行/段1/
   * 段2/段3-4 可用性门禁与禁用态/清空旧答案与 chips），不只段1/段2。
   * 节点查找改 document 级：.ask-interact 搬进 dialog 后旧容器查找必失效。 */
  function fillAskContext(item) {
    // 切换条目即作废进行中的追问响应（可信度 P1 F04）
    if (!state.askItem || state.askItem.id !== item.id) {
      state.askReqSeq += 1;
      // B7-6d（codex 拍板规则④）：切换疑点时未发送草稿按条目留存——
      // 换条目不丢稿，切回原条目草稿原样回来
      if (state.askItem && state.askItem.id) {
        const prevInput = $("ask-input");
        if (prevInput && prevInput.value.trim()) {
          state.askDrafts[state.askItem.id] = prevInput.value;
        }
      }
      // B7-6d 线框 §1.3：切换条目 → 折叠回收到默认态、范围回到本疑点
      // （新疑点的说明不摊开，避免旧展开状态盖住新内容第一眼）
      const fold = $("wb-context-details");
      if (fold) fold.removeAttribute("open");
      if (state.threadScope !== "item") {
        state.threadScope = "item";
      }
    }
    state.askItem = item;
    // B7-6d 线框 §1.2①：工作台头常驻（标题+正在讨论前缀），占位退场
    const head = $("wb-head");
    if (head) head.classList.remove("hidden");
    const ph = $("wb-placeholder");
    if (ph) ph.classList.add("hidden");
    // 页头：条目名 + 档位/来源双通道（tag 文字+底色；徽章描边）
    $("ask-title").textContent = item.name || "问清楚一点";
    const askGuide = $("ask-stance-guide");
    const askIron = $("ask-stance-iron");
    if (askGuide) askGuide.textContent = STANCE_EXPLAIN_GUIDE;
    if (askIron) askIron.textContent = STANCE_IRON_LAW;
    const statusLine = $("ask-status-line");
    statusLine.innerHTML = "";
    statusLine.appendChild(_statusTagEl(item));
    if (item.status === "需关注") {
      // 来源徽章（codex 九轮 P2-6：来源标识与档位 tag 是两回事，缺了会把
      // 来源信息丢成两个重复档位）
      const badge = document.createElement("span");
      badge.className = item._blind ? "source-badge blind" : "source-badge rule";
      badge.textContent = item._blind ? "补盲" : "系统核查";
      statusLine.appendChild(badge);
    }

    // 段1 说明卡：note 全文 + 条款锚点（首句截断是清单的事，这里给全文）
    $("ask-context").textContent = item.note || "（无说明）";
    const clauseInfo = clauseHeadingFor(item);
    const clauseEl = $("ask-clause");
    if (clauseInfo) {
      clauseEl.textContent = `所在条款：${clauseInfo}`;
      clauseEl.classList.remove("hidden");
    } else {
      clauseEl.textContent = "";
      clauseEl.classList.add("hidden");
    }

    // 段2 原文卡（高亮复用，无 quote 走 .empty 退化）
    const quoteBox = $("ask-quote");
    if (item.quote) {
      quoteBox.classList.remove("empty");
      quoteBox.innerHTML = highlightQuoteHtml(item.quote, item.hits || []);
    } else {
      quoteBox.classList.add("empty");
      quoteBox.textContent = "暂无原文摘句";
    }

    // 段3/4 追问卡显隐分流 + 可用性门禁（现状逻辑收编）
    const rem = _remediationFor(item.id);
    const askable = !item._blind && (item.status === "需关注" || item.tag_source === "ai_opinion"
      || (item.status === "未找到" && rem && rem.mode === "draft"));
    const interactCard = document.querySelector(".ask-interact");
    const available = !!(state.review && state.review.ask_available);
    const banner = $("ask-unavailable");
    const btn = $("btn-ask");
    const input = $("ask-input");
    if (!askable) {
      interactCard.classList.add("hidden");
    } else {
      interactCard.classList.remove("hidden");
      // B7-6d：草稿按条目恢复（换条目不丢稿，切回原稿原样回来）
      $("ask-input").value = state.askDrafts[item.id] || "";
      $("ask-error").classList.add("hidden");
      $("ask-answer").classList.add("hidden");
      $("ask-answer").innerHTML = "";
      // 阶段 2.2：换条目追问时清掉上一轮的「还想问」建议 chips
      renderFollowups([]);
      if (available) {
        banner.classList.add("hidden");
        btn.disabled = false;
        input.disabled = false;
      } else {
        banner.classList.remove("hidden");
        banner.textContent = "追问暂未开通";
        btn.disabled = true;
        input.disabled = true;
      }
      // codex 十五轮 P1-3：断线/刷新遗留的未完成提问——恢复卡（原编号重试）
      renderPendingRetry(item);
    }

  }

  /** B7-6：问清楚入口统一走对话工作台（openItemAsk）。openAskDetail 的
   * hash 问答屏随三屏模型退役；fillAskContext 全量初始化由 openItemAsk
   * 复用（selectItem 内含高亮+详情填充）。 */

  async function sendAsk() {
    const err = $("ask-error");
    const ans = $("ask-answer");
    err.classList.add("hidden");
    ans.classList.add("hidden");
    // 重新提问即弃上一轮建议 chips（门禁 P3：失败路径不得残留旧建议）
    renderFollowups([]);
    const question = $("ask-input").value.trim();
    if (!question) {
      err.textContent = "请输入问题。";
      err.classList.remove("hidden");
      return;
    }
    if (!state.reviewId || !state.askItem || !state.askItem.id) {
      err.textContent = "请先选择需关注条目再追问。";
      err.classList.remove("hidden");
      return;
    }
    const btn = $("btn-ask");
    btn.disabled = true;
    // 快照当前页身份 + 单调请求号（镜像 pollReview rid 守卫）
    const snapshot = {
      reviewId: state.reviewId,
      itemId: state.askItem.id,
      reqId: ++state.askReqSeq,
    };
    // B7-6 幂等键（codex 十三轮）：失败重试沿用同一 request_id（原 turn
    // 复活流转，不重复入账）；新问题新键。服务端按 (review_id, request_id)
    // 去重——断线重发/同键并发都只一条记录一次调用
    const retry = state.lastAskFail
      && state.lastAskFail.review_id === snapshot.reviewId
      && state.lastAskFail.item_id === snapshot.itemId
      && state.lastAskFail.question === question;
    const request_id = retry
      ? state.lastAskFail.request_id
      : ((window.crypto && crypto.randomUUID)
        ? crypto.randomUUID()
        : "req-" + Date.now().toString(36) + Math.random().toString(36).slice(2));
    // codex 十六轮 P1-1：请求身份在发送之前就落盘——请求在途关标签再重开，
    // 恢复卡才能接上（失败后才存会漏掉「发出但没等到回执」的窗口）
    state.lastAskFail = {
      review_id: snapshot.reviewId,
      item_id: snapshot.itemId, question, request_id,
    };
    savePendingAsk(state.lastAskFail);
    try {
      const res = await fetch("/api/ask", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          review_id: snapshot.reviewId,
          item_id: snapshot.itemId,
          question,
          request_id,
        }),
      });
      const data = await res.json();
      if (!isAskResponseCurrent(snapshot)) return;
      if (!res.ok) throw new Error(data.detail || "请求失败");
      if (!data.ok) {
        err.textContent = data.error || "追问暂未开通";
        err.classList.remove("hidden");
        return;
      }
      // codex 十六轮 P1-2：「仍在处理」不是「已回答」——processing 去重
      // 回执没有答案，不得清编号、不得渲染「暂无」。保留恢复编号，对话流
      // 显示等待态，轮询读最终结果（成功清编号 / 失败保留可原号重试）
      if (data.deduped && !data.answer) {
        const waitEl = appendWaitingBubble(question, state.askItem);
        threadScrollBottom();
        pollAskTurn(snapshot.reviewId, request_id, snapshot, waitEl, 0);
        return;
      }
      state.lastAskFail = null;
      clearPendingAsk();
      const verified = data.quote_verified !== false
        && !!(data.answer && data.answer.quote_verified !== false
              && data.answer["原文在哪"]
              && data.answer["原文在哪"] !== "未定位到原文");
      renderAnswer(data.answer || {}, data.raw_text, { quoteVerified: verified });
      ans.classList.remove("hidden");
      // B7-6 对话工作台：本轮问答归档进共享流（关于：××条目）
      appendThreadBubble(question, ans, state.askItem);
      threadScrollBottom();
    } catch (e) {
      if (!isAskResponseCurrent(snapshot)) return;
      state.lastAskFail = {
        review_id: snapshot.reviewId,
        item_id: snapshot.itemId, question, request_id,
      };
      savePendingAsk(state.lastAskFail);
      err.textContent = e.message || String(e);
      err.classList.remove("hidden");
    } finally {
      // 仅最新请求或已离开本条目时解锁，避免慢请求覆盖后把新请求的 loading 打断
      if (state.askReqSeq === snapshot.reqId
          || !state.askItem
          || state.askItem.id !== snapshot.itemId
          || state.reviewId !== snapshot.reviewId) {
        btn.disabled = false;
      }
    }
  }

  /** B7-6（codex 十五轮 P1-3）：未完成提问的持久化与恢复。
   * request_id 只活在内存变量里，刷新即换号——断线重发会二次调模型。
   * 失败即落 localStorage（随浏览器留存），成功即清；恢复卡提供明确
   * 重试入口，原编号原问题重发（服务端按 (review_id, request_id) 去重，
   * 不重复计费）。 */
  const PENDING_ASK_KEY = "ask-pending-v1";

  function savePendingAsk(p) {
    try {
      localStorage.setItem(PENDING_ASK_KEY, JSON.stringify({
        review_id: p.review_id, item_id: p.item_id,
        question: p.question, request_id: p.request_id,
        saved_at: Date.now(),
      }));
    } catch (e) { /* 隐私模式/配额满：降级为仅内存（旧行为） */ }
  }

  function clearPendingAsk() {
    try { localStorage.removeItem(PENDING_ASK_KEY); } catch (e) { /* 同上 */ }
  }

  function loadPendingAsk() {
    try {
      const raw = localStorage.getItem(PENDING_ASK_KEY);
      if (!raw) return null;
      const p = JSON.parse(raw);
      if (!p || !p.request_id || !p.question) return null;
      return p;
    } catch (e) { return null; }
  }

  /** 恢复卡：当前条目与遗留提问匹配时显示，点击回填原问题（发送时
   * 走同键重试路径——lastAskFail 已在启动时从 localStorage 恢复）。 */
  function renderPendingRetry(item) {
    const el = $("ask-pending");
    if (!el) return;
    const pending = loadPendingAsk();
    if (!pending || !state.reviewId || !item
        || pending.review_id !== state.reviewId
        || pending.item_id !== item.id) {
      el.classList.add("hidden");
      el.textContent = "";
      return;
    }
    el.textContent = "";
    const label = document.createElement("span");
    label.textContent = "上次有一条提问没有完成：「" + pending.question + "」 ";
    const btnRetry = document.createElement("button");
    btnRetry.type = "button";
    btnRetry.className = "link";
    btnRetry.textContent = "重新发送（不会重复计费）";
    btnRetry.addEventListener("click", () => {
      const input = $("ask-input");
      if (input) {
        input.value = pending.question;
        input.focus();
      }
      el.classList.add("hidden");
    });
    el.appendChild(label);
    el.appendChild(btnRetry);
    el.classList.remove("hidden");
  }

  /** B7-6 共享对话流：把刚渲染的 #ask-answer 归档成一条消息气泡
   * （关于：××条目 + 问题 + 四段式答案克隆），原槽位清空供下一轮。
   * renderAnswer 按 ID 写入，故历史轮用内容克隆而非节点搬移。 */
  function appendThreadBubble(question, answerEl, item) {
    const thread = $("ask-thread");
    if (!thread || !answerEl) return;
    const msg = document.createElement("div");
    msg.className = "ask-msg ask-msg-user";
    // 线框 §4 e2e 锚点：实时轮次同样带归属
    msg.dataset.turnItem = (item && item.id) || "";
    const about = document.createElement("p");
    about.className = "ask-msg-about";
    // B7-6c：补写轮来源标记
    let aboutText = "关于：" + ((item && item.name) || "");
    if (item && item.status === "未找到") aboutText += " · 补写";
    if (item && item.tag_source === "ai_opinion") aboutText += "（AI 观点）";
    about.textContent = aboutText;
    const q = document.createElement("p");
    q.className = "ask-msg-q";
    q.textContent = question;
    const ansWrap = document.createElement("div");
    ansWrap.className = "ask-msg-ans";
    const ansClone = document.createElement("div");
    ansClone.className = "answer";
    ansClone.innerHTML = answerEl.innerHTML;
    ansWrap.appendChild(ansClone);
    msg.appendChild(about);
    msg.appendChild(q);
    msg.appendChild(ansWrap);
    thread.appendChild(msg);
    expandThreadHistory();
    renderThreadScopeBar(); // B7-6d：实时轮次也计入「历史对话（N轮）」
    answerEl.innerHTML = "";
    answerEl.classList.add("hidden");
  }

  /** B7-6（codex 十六轮 P1-2）：处理中等待气泡——processing 去重回执
   * 没有答案，对话流如实显示等待态（拿到最终结果后整条移除）。 */
  function appendWaitingBubble(question, item) {
    const thread = $("ask-thread");
    if (!thread) return null;
    const msg = document.createElement("div");
    msg.className = "ask-msg ask-msg-waiting";
    msg.dataset.turnItem = (item && item.id) || "";
    expandThreadHistory();
    const about = document.createElement("p");
    about.className = "ask-msg-about";
    let aboutText = "关于：" + ((item && item.name) || "");
    if (item && item.status === "未找到") aboutText += " · 补写";
    if (item && item.tag_source === "ai_opinion") aboutText += "（AI 观点）";
    about.textContent = aboutText;
    const q = document.createElement("p");
    q.className = "ask-msg-q";
    q.textContent = question;
    const st = document.createElement("p");
    st.className = "ask-msg-state";
    st.textContent = "正在回答…";
    msg.appendChild(about);
    msg.appendChild(q);
    msg.appendChild(st);
    thread.appendChild(msg);
    return msg;
  }

  /** B7-6（codex 十六轮 P1-1/2）：处理中轮询——2 秒一次、上限 2 分钟。
   * success：清编号+渲染气泡（仅当仍在同一审查同一条目；离开过就交给
   * syncThreadFromServer 补渲，旧快照不回写）；failed：保留编号可原号
   * 重试；超时：如实告知并指向恢复卡。 */
  function pollAskTurn(reviewId, requestId, snapshot, waitEl, attempt, question) {
    if (attempt > 60) {
      if (waitEl && waitEl.parentNode) waitEl.remove();
      const err = $("ask-error");
      if (err && isAskResponseCurrent(snapshot)) {
        err.textContent = "等了很久还没拿到结果，请点恢复卡重新发送（原编号重试，不会重复计费）";
        err.classList.remove("hidden");
      }
      return;
    }
    fetch("/api/review/" + encodeURIComponent(reviewId))
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error("read"))))
      .then((data) => {
        if (data && state.reviewId === reviewId) state.review = data;
        const turns = (data && data.ask_thread && data.ask_thread.turns) || [];
        const turn = turns.find((t) => t && t.request_id === requestId);
        if (!turn || turn.state === "processing") {
          setTimeout(() => pollAskTurn(
            reviewId, requestId, snapshot, waitEl, attempt + 1, question), 2000);
          return;
        }
        if (waitEl && waitEl.parentNode) waitEl.remove();
        if (turn.state === "success") {
          // codex 十七轮 P1：只清理属于自己的待办——核对合同+请求编号。
          // 旧轮询（甲）拿到结果时，恢复记录可能已是新问题（乙）的编号，
          // 无条件清空会让乙在途时丢掉同编号重试能力
          const pending = loadPendingAsk();
          if (pending && pending.review_id === reviewId
              && pending.request_id === requestId) {
            clearPendingAsk();
          }
          if (state.lastAskFail && state.lastAskFail.review_id === reviewId
              && state.lastAskFail.request_id === requestId) {
            state.lastAskFail = null;
          }
          // 界面写入复用请求守卫（镜像 isAskResponseCurrent）：期间发过
          // 新问题（seq 已进位）则不现场写——syncThreadFromServer 在下次
          // 进入工作台时按持久化轮次补渲，旧轮询不抢新请求的界面
          if (isAskResponseCurrent(snapshot)) {
            const verified = turn.quote_verified !== false
              && !!(turn.answer && turn.answer.quote_verified !== false
                    && turn.answer["原文在哪"]
                    && turn.answer["原文在哪"] !== "未定位到原文");
            const box = document.createElement("div");
            renderAnswer(turn.answer || {}, turn.raw_text || "",
              { quoteVerified: verified }, box);
            appendThreadBubble(turn.question || question || "",
              box, state.askItem);
            threadScrollBottom();
          }
        } else {
          const err = $("ask-error");
          if (err && isAskResponseCurrent(snapshot)) {
            err.textContent = turn.error || "这次没有答上来，可原编号重试";
            err.classList.remove("hidden");
          }
        }
      })
      .catch(() => {
        // 读档失败不放弃：继续轮询（服务端归档是事实源）
        setTimeout(() => pollAskTurn(
          reviewId, requestId, snapshot, waitEl, attempt + 1, question), 2000);
      });
  }

  /** B7-6 共享对话流：从持久化 turns 渲染全部历史（刷新恢复/未选条目
   * 也可查看——codex 十二轮 P2-5：选中只门禁发送，不门禁查看） */
  /** B7-6d（codex 拍板规则③）：历史双范围——默认「本疑点」，可切「本合同
   * 全部」；每轮「关于哪条」标签保留（渲染层过滤，后台仍一份记录）。 */
  function threadTurnsForScope(turns) {
    const list = (turns || []).filter(Boolean);
    if (state.threadScope === "item" && state.askItem) {
      return list.filter((t) => t.item_id === state.askItem.id);
    }
    return list;
  }

  function renderThreadScopeBar() {
    const bar = $("wb-scope-bar");
    const fold = $("wb-history");
    const turns = (state.review && state.review.ask_thread
      && state.review.ask_thread.turns) || [];
    const mine = state.askItem
      ? turns.filter((t) => t && t.item_id === state.askItem.id).length
      : 0;
    // 线框 §1.2④：0 轮整区隐藏（不显示「历史对话（0轮）」空壳）；
    // 但实时气泡（等待中/刚回答）也算轮次存在——服务端快照滞后时
    // 不能把刚落地的对话藏掉
    const thread = $("ask-thread");
    const hasLocal = !!(thread && thread.children.length);
    if (turns.length > 0 || hasLocal) state.threadExpanded = true;
    if (fold) {
      fold.classList.toggle(
        "hidden", turns.length === 0 && !hasLocal && !state.threadExpanded);
    }
    const cnt = $("wb-thread-count");
    if (cnt) {
      cnt.textContent = state.threadScope === "item"
        ? `历史对话（${mine}轮）`
        : `历史对话（全部 ${turns.length}轮）`;
    }
    if (bar) {
      bar.querySelectorAll("button").forEach((b) => {
        const active = b.dataset.scope === state.threadScope;
        b.classList.toggle("wb-scope-active", active);
        b.setAttribute("aria-pressed", active ? "true" : "false");
      });
    }
  }

  /** 线框 §1.2④：发送新问题/收到新回答时自动展开历史区一次
   * （用户需要看到回答落进哪一格——纯收起等于把对话藏起来）。
   * 发送即展开：此刻服务端已有在途轮次，「0 轮隐藏」不再适用。 */
  function expandThreadHistory() {
    state.threadExpanded = true;
    const fold = $("wb-history");
    if (fold) {
      fold.classList.remove("hidden");
      fold.open = true;
    }
  }

  function setThreadScope(scope) {
    if (state.threadScope === scope) return;
    state.threadScope = scope;
    renderThreadFromData(threadTurnsForScope(
      (state.review && state.review.ask_thread
        && state.review.ask_thread.turns) || []));
    renderThreadScopeBar();
  }

  function renderThreadFromData(turns) {
    const thread = $("ask-thread");
    if (!thread) return;
    thread.innerHTML = "";
    renderThreadScopeBar();
    if (!turns || !turns.length) {
      // 线框 §1.2④：本疑点无轮次时给一行空态（不占折叠体外空间）
      const empty = document.createElement("p");
      empty.className = "ask-thread-empty";
      empty.textContent = state.threadScope === "item" && state.askItem
        ? "这个疑点还没有对话记录。"
        : "还没有对话记录。";
      thread.appendChild(empty);
      return;
    }
    let lastItemKey = null;
    (turns || []).forEach((t) => {
      // 线框 §1.2④：本合同全部视图下，相邻轮次条目变化处渲染切换分隔线
      if (state.threadScope === "all" && state.askItem
          && lastItemKey !== null && t.item_id !== lastItemKey) {
        const divider = document.createElement("p");
        divider.className = "ask-thread-divider";
        divider.textContent = "切换到：" + (t.item_name || "其他条目");
        thread.appendChild(divider);
      }
      lastItemKey = t.item_id;
      const msg = document.createElement("div");
      msg.className = "ask-msg ask-msg-user";
      // 线框 §4 e2e 锚点：轮次带归属（data-turn-item），归档谁的归谁的
      msg.dataset.turnItem = t.item_id || "";
      const about = document.createElement("p");
      about.className = "ask-msg-about";
      // B7-6c：补写轮带来源标记「· 补写」；观点类带「（AI 观点）」（老钱 1.4）
      let aboutText = "关于：" + (t.item_name || "");
      if (t.source === "remediate") aboutText += " · 补写";
      if (t.source === "opinion") aboutText += "（AI 观点）";
      about.textContent = aboutText;
      const q = document.createElement("p");
      q.className = "ask-msg-q";
      q.textContent = t.question || "";
      const ansWrap = document.createElement("div");
      ansWrap.className = "ask-msg-ans";
      if (t.state === "success" && t.answer) {
        const ansDiv = document.createElement("div");
        ansDiv.className = "answer";
        renderAnswer(t.answer, t.raw_text || "",
          { quoteVerified: t.quote_verified !== false }, ansDiv);
        ansWrap.appendChild(ansDiv);
      } else if (t.state === "processing") {
        const st = document.createElement("p");
        st.className = "ask-msg-state";
        st.textContent = "正在回答…";
        ansWrap.appendChild(st);
      } else if (t.state === "failed") {
        const st = document.createElement("p");
        st.className = "ask-msg-state";
        st.textContent = "这次没有答上来" + (t.error ? "（" + t.error + "）" : "");
        ansWrap.appendChild(st);
      }
      msg.appendChild(about);
      msg.appendChild(q);
      msg.appendChild(ansWrap);
      thread.appendChild(msg);
    });
  }

  function threadScrollBottom() {
    const thread = $("ask-thread");
    if (thread) thread.scrollTop = thread.scrollHeight;
  }

  /** 阶段 2.3 摘要行：取 note 第一句（。！？\n 切分），去句末标点，≤60 字；
   * 空返回空串（调用方不渲染占位）。 */
  function firstSentence(note) {
    const text = String(note || "").trim();
    if (!text) return "";
    const m = text.match(/^[\s\S]*?[。！？\n]/);
    // 含分隔符匹配会带进句末标点：strip 尾部（门禁 P2：与 e2e 断言口径对齐）
    const first = (m ? m[0] : text).trim().replace(/[。！？]+$/, "").trim();
    if (!first) return "";
    return first.length <= 60 ? first : first.slice(0, 60) + "…";
  }

  /** 阶段 2.2：「还想问」建议 chips（九哥裁定——不进答案正文，输入框上方
   * 可点回填；建议变一步发起）。空列表整块隐藏。 */
  function renderFollowups(questions) {
    const wrap = $("ask-followups-wrap");
    const ul = $("ask-followups");
    ul.innerHTML = "";
    const items = (questions || [])
      .map((q) => String(q || "").trim())
      .filter(Boolean)
      .slice(0, 3);
    if (!items.length) {
      wrap.classList.add("hidden");
      return;
    }
    items.forEach((q) => {
      const li = document.createElement("li");
      li.textContent = q;
      li.addEventListener("click", () => {
        const input = $("ask-input");
        input.value = q;
        input.focus();
      });
      ul.appendChild(li);
    });
    wrap.classList.remove("hidden");
  }

  /** 阶段 2.2 四段式（与质量层共用规范，呈现层映射——后端七键不动）：
   * 段① 原文依据 ←「原文在哪」（caption 灰字一行，钉顶原文卡已承载摘句）
   * 段② 实际影响 ←「问题是啥」（正文黑主权重；「这条在查啥」「风险等级」
   *     不上 UI——后者是「不伪造风险等级」设计禁令的落地）
   * 段③ 建议改法 ←「建议怎么改」+ 改写稿块（原样保留）
   * 段④ 待确认的事 ← 当前键无内容源，缺段静默隐藏
   * raw_text <pre> 兜底保留（结构化失败不装正常）。 */
  function renderAnswer(answer, raw, opts, targetEl) {
    const box = targetEl || $("ask-answer");
    const where = (answer && answer["原文在哪"]) || "";
    const impact = (answer && answer["问题是啥"]) || "";
    const rewrite = (answer && answer["建议怎么改"]) || "";
    const rewriteDraft = (answer && answer["改写稿"]) || "";
    const quoteVerified = !!(opts && opts.quoteVerified)
      && where
      && where !== "未定位到原文";
    let html = "";

    // 段① 原文依据（caption 灰字，不造第二个引块）
    // 未核验摘录不得呈现为已核实来源（可信度 P1 F02）
    if (where) {
      html += `<p class="detail-label">原文依据</p>`;
      if (quoteVerified) {
        html += `<div class="detail-note muted">${escapeHtml(where)}</div>`;
      } else {
        html += `<div class="detail-note muted">未定位到原文</div>`;
        if (where !== "未定位到原文") {
          html += `<div class="detail-note muted">（模型摘句未通过原文核验，已隐藏）</div>`;
        }
      }
    }

    // 段② 实际影响（主权重；raw 兜底挂这一段）
    html += `<p class="detail-label">实际影响</p>`;
    if (impact) {
      html += `<div class="detail-note">${escapeHtml(impact)}</div>`;
    } else if (raw) {
      html += `<pre style="white-space:pre-wrap">${escapeHtml(raw)}</pre>`;
    } else {
      html += `<div class="detail-note muted">暂无</div>`;
    }

    // 段③ 建议改法
    html += `<p class="detail-label">建议改法</p>`;
    if (rewrite) {
      html += `<div class="detail-note">${escapeHtml(rewrite)}</div>`;
    } else if (!rewriteDraft) {
      html += `<div class="detail-note muted">暂无</div>`;
    }
    if (rewriteDraft && quoteVerified) {
      // M3.5 建议改写稿：可粘贴，但必须对照原文核对（阳仔交互 + 九哥文案）
      // 未核验原文时不展示可复制改写稿（可信度 P1 F02）
      html += `<div class="rewrite-block">`;
      html += `<p class="detail-label">建议改写稿</p>`;
      html += `<div id="ask-rewrite-text" class="rewrite-text detail-quote">${escapeHtml(rewriteDraft)}</div>`;
      html += `<div class="rewrite-actions">`;
      html += `<button type="button" class="rewrite-copy" id="btn-copy-rewrite">复制改写稿</button>`;
      html += `<span class="rewrite-provenance">改写自上方原文摘句</span>`;
      html += `</div>`;
      html += `<p class="rewrite-hint">复制前先对照原文核一遍（确认意思没跑偏）</p>`;
      html += `</div>`;
    }

    box.innerHTML = html;

    const copyBtn = $("btn-copy-rewrite");
    if (copyBtn) {
      copyBtn.addEventListener("click", () => copyRewrite(copyBtn, rewriteDraft));
    }

    // 「还想问」→ 输入框上方 chips（换行切分，最多 3 条）
    const followups = String((answer && answer["还想问"]) || "").split(/\n/);
    renderFollowups(followups);
  }

  async function copyRewrite(btn, text, original = "复制改写稿") {
    let copied = false;
    try {
      await navigator.clipboard.writeText(text);
      copied = true;
    } catch (e) {
      // 兼容非安全上下文（如局域网 http 访问）
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try {
        copied = document.execCommand("copy");
      } catch (e2) {
        copied = false;
      }
      document.body.removeChild(ta);
    }
    btn.textContent = copied ? "已复制 · 请核对后使用" : "复制失败，请手动选择复制";
    btn.classList.add("copied");
    setTimeout(() => {
      btn.textContent = original;
      btn.classList.remove("copied");
    }, 2000);
  }

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // 审查记录进 URL（阳仔 UI 提案：reviewId 只存内存 = 刷新即丢 1-2 分钟的等待，
  // 事故级体验）。刷新/重开页面时从 hash 恢复轮询。
  function setReviewHash(rid) {
    try {
      window.location.hash = "#/review/" + rid;
    } catch (e) { /* 隐私模式等场景忽略 */ }
  }

  function clearReviewHash() {
    try {
      history.replaceState(null, "", window.location.pathname + window.location.search);
    } catch (e) { /* ignore */ }
  }

  function reviewIdFromHash() {
    return routeFromHash().rid;
  }

  /** 阶段 2.4 hash 路由：#/review/{rid} → 结果页；#/review/{rid}/item/{key}
   *  → 移动详情页。blind 条目 key 含冒号（blind:c07），清单 id 是
   *  snake_case（early_termination）——itemId 字符集必须含下划线
   *  （门禁 P1：漏下划线会让正则整体匹配失败，用户被踢回上传页）。 */
  function routeFromHash() {
    const m = (window.location.hash || "").match(
      /^#\/review\/([A-Za-z0-9]+)(?:\/item\/([A-Za-z0-9_:]+))?$/
    );
    return m ? { rid: m[1], itemId: m[2] || null } : { rid: null, itemId: null };
  }

  const mqMobile = window.matchMedia("(max-width: 480px)");

  // 阶段 2.4：滚动恢复由 JS 接管——浏览器原生 same-document 滚动恢复晚于
  // hashchange 处理器执行，会把 Back 回清单的精确恢复覆盖掉
  if ("scrollRestoration" in history) {
    history.scrollRestoration = "manual";
  }

  /** 按 key（id 或 blind:{id}）在已渲染的审查数据里找条目（含 _blind 标记）。 */
  function findItemByKey(key) {
    const review = state.review;
    if (!review) return null;
    if (key.startsWith("blind:")) {
      const id = key.slice(6);
      const hit = (review.blind_candidates || []).find((c) => c.id === id);
      return hit ? { ...hit, _blind: true } : null;
    }
    const hit = (review.items || []).find((c) => c.id === key);
    return hit ? { ...hit, _blind: false } : null;
  }

  async function resumeFromHash() {
    const rid = reviewIdFromHash();
    if (!rid) return;
    state.reviewId = rid;
    state.selectedItemId = null;
    // 切换加载时旧合同导航不能对新合同发起操作。
    state.review = null;
    document.querySelectorAll("#shell-history .is-current").forEach((el) => {
      el.classList.remove("is-current");
      el.removeAttribute("aria-current");
    });
    show("results");
    hidePrecheckConfirm();
    $("results-loading").classList.remove("hidden");
    $("results-body").classList.add("hidden");
    $("results-error").classList.add("hidden");
    $("item-detail").classList.add("hidden");
    await pollReview();
  }

  // 浏览器 Back/Forward 与界面同步（小智娘门禁 P2-4：hash 已退界面还在，
  // 此时刷新会让「刷新丢结果」事故从 Back 路径复发）。
  // B7-6：item 段路由随三屏模型退役——hash 只有 #/review/{rid} 一种形态。
  window.addEventListener("hashchange", () => {
    // codex 十轮 P1：任何 hash 导航都视为退出当前问答上下文（对话工作台
    // 自身不触发 hash 事件——凡 hash 变了必是用户在导航，旧问答一律清场）
    closeAskContext();
    const route = routeFromHash();
    if (route.rid !== state.reviewId) {
      if (route.rid) {
        resumeFromHash();
      } else {
        state.reviewId = null;
        state.selectedItemId = null;
        hidePrecheckConfirm();
        show("upload");
      }
      return;
    }
    show("results");
    // codex 十二轮 P2-5：滚动位置存取迁移到工作区滚动容器
    $("shell-main").scrollTop = state.resultsScrollY || 0;
  });

  $("btn-upload").addEventListener("click", () => upload());
  $("btn-precheck-switch").addEventListener("click", () => {
    const sug = $("precheck-dialog").dataset.suggested;
    if (sug) {
      $("category").value = sug;
      // 程序赋值不触发 change 事件：立场必须显式重渲复位中性，否则残留
      // 旧品类的立场重传会吃 422（用户界面上没有任何可修入口，交互死路）
      renderStanceOptions();
      hidePrecheckConfirm();
      upload(sug, true); // 用户已拍板，带 force 防预审重跑死循环
    }
  });
  $("btn-precheck-keep").addEventListener("click", () => {
    const sug = $("precheck-dialog").dataset.suggested;
    hidePrecheckConfirm();
    if (sug) upload(undefined, true); // 坚持按原品类审：已确认，force 继续
    // 无 sug（不支持类）：仅收起弹窗，用户回表单重新选择类型
  });
  $("btn-ask").addEventListener("click", sendAsk);
  $("btn-back-upload").addEventListener("click", () => {
    closeAskContext();
    clearReviewHash();
    state.reviewId = null;
    show("upload");
    renderShellHistory();
  });
  // B7-6：详情返回按钮随 hash 详情页退役——按钮仍在结果头（回空态引导），
  // 行为与「重新上传」一致
  const backResults = $("btn-back-results");
  if (backResults) {
    // 节点随 #screen-ask 退役（B7-6）：绑定留空守卫，防旧引用崩
    backResults.addEventListener("click", () => {
      closeAskContext();
      clearReviewHash();
      state.reviewId = null;
      show("upload");
      renderShellHistory();
    });
  }

  // ===== 阶段 1.3 立场 segmented（阳仔线框①）=====
  // 数据源：/api/categories 的 stances 元数据（YAML 单一来源）；
  // fetch 失败退化内置兜底表（同老钱矩阵）。不可审立场不渲染 + 前馈小字。
  const STANCE_FALLBACK = {
    procurement: {
      allowed: ["neutral", "buyer"],
      labels: { neutral: "中性（未声明）", buyer: "买方（采购方）" },
      note: "卖方立场审查暂不支持",
    },
    lease: {
      allowed: ["neutral", "lessee"],
      labels: { neutral: "中性（未声明）", lessee: "承租方" },
      note: "出租方立场审查暂不支持",
    },
    nda: {
      allowed: ["neutral", "disclosing", "receiving"],
      labels: { neutral: "中性（未声明）", disclosing: "披露方", receiving: "接收方" },
      note: "",
    },
  };
  let STANCE_META = null;

  function stanceMeta(cat) {
    return (STANCE_META && STANCE_META[cat]) || STANCE_FALLBACK[cat]
      || { allowed: ["neutral"], labels: { neutral: "中性（未声明）" }, note: "" };
  }

  function selectedStance() {
    const checked = document.querySelector('input[name="stance"]:checked');
    return checked ? checked.value : "neutral";
  }

  function updateStanceHint() {
    const meta = stanceMeta($("category").value);
    const v = selectedStance();
    const label = (meta.labels && meta.labels[v]) || v;
    // 措辞红线（九哥 A4）：谁受益、谁担责；绝不暗示规则档被立场改写
    $("stance-hint").textContent =
      v === "neutral"
        ? "中性视角：规则核查照旧；AI 解释不偏向任何一方。"
        : `按「${label}」读：AI 解释会点明谁受益、谁担责。`;
    const ironUp = $("stance-iron-upload");
    if (ironUp) ironUp.textContent = STANCE_IRON_LAW;
  }

  function renderStanceChrome(data) {
    // 结果页顶栏右侧胶囊 + 铁律旁注 + 解释区引导（阳仔视觉 / 九哥用词）
    const capsule = $("stance-capsule");
    const iron = $("stance-iron");
    const guide = $("stance-explain-guide");
    if (iron) iron.textContent = STANCE_IRON_LAW;
    if (guide) guide.textContent = STANCE_EXPLAIN_GUIDE;
    if (!capsule) return;
    const label = (data && data.stance_label) || "未知（历史标签未留存）";
    capsule.textContent = "审查立场 · " + label;
    capsule.classList.remove("hidden");
    capsule.title = label;
  }

  function renderStanceOptions() {
    const meta = stanceMeta($("category").value);
    const track = $("stance-track");
    track.innerHTML = "";
    meta.allowed.forEach((s, i) => {
      const label = document.createElement("label");
      label.className = "seg-item";
      const input = document.createElement("input");
      input.type = "radio";
      input.name = "stance";
      input.value = s;
      input.checked = i === 0; // 默认中性是真选中态，不是「未选」
      input.addEventListener("change", updateStanceHint);
      const span = document.createElement("span");
      span.textContent = (meta.labels && meta.labels[s]) || s;
      label.appendChild(input);
      label.appendChild(span);
      track.appendChild(label);
    });
    const note = $("stance-note");
    if (meta.note) {
      note.textContent = meta.note;
      note.classList.remove("hidden");
    } else {
      note.classList.add("hidden");
    }
    updateStanceHint();
  }

  /** 账户模式管理页（body.account-mode）：旧上传区不显示，/api/categories 的
      试验警告在这页只会以「规则数据库试验暂不可用」的假警报出现（真因通常是
      规则基线未初始化）。此处隐藏该段、登记「基线未初始化」，交账户中枢
      （accounts.js syncHub）按登录身份给出下一步；非账户模式的旧页不走这里。 */
  function deferTrialWarningToHub(state) {
    // state："missing" = 503 + 试验头（基线未初始化）；"failed" = 其他失败（没加载出来，
    // 网络错误 / JSON 解析失败 / 无试验头的 5xx）——两者给用户的话必须不同，不能把
    // 一切失败都说成「尚未初始化」
    $("rule-execution-trial-warning").classList.add("hidden");
    window.AgentRulesBaselineMissing = state === "missing";
    window.AgentRulesLoadFailed = state === "failed";
    if (window.AgentLocalAccounts && typeof window.AgentLocalAccounts.syncHub === "function") window.AgentLocalAccounts.syncHub();
    syncUploadAvailability();
  }

  async function loadStanceMeta() {
    let trialMode = false;
    const accountMode = document.body.classList.contains("account-mode");
    try {
      const res = await fetch("/api/categories");
      trialMode = !!res.headers.get("X-Rule-Execution-Trial");
      if (trialMode && !accountMode) $("rule-execution-trial-warning").classList.remove("hidden");
      if (!res.ok && trialMode) {
        $("category").replaceChildren();
        $("category").disabled = true;
        // 2A：初始化指引只认「503 + 专用未初始化标识同时匹配」——只有
        // 旧模式头的 503 是读取故障，走刷新重试（试验头只表示来源）
        if (accountMode) {
          deferTrialWarningToHub(
            res.status === 503 && res.headers.get("X-Rule-Baseline-State") === "uninitialized"
              ? "missing" : "failed");
          return;
        }
        $("rule-execution-trial-warning").textContent = "本机规则数据库试验暂不可用，请检查试验基线；合同数据尚未按账户隔离。";
        syncUploadAvailability();
        return;
      }
      if (!res.ok) throw new Error("合同类型暂不可用");
      const data = await res.json();
      if (!Array.isArray(data.categories) || !data.categories.length ||
          !data.categories.every((c) => c && typeof c.id === "string" && /^[a-z0-9_]{1,64}$/.test(c.id) && typeof c.label === "string" && c.label.trim()) ||
          new Set(data.categories.map((c) => c.id)).size !== data.categories.length) throw new Error("合同类型暂不可用");
      if (data.rule_source === "database_test" && !accountMode) {
        $("rule-execution-trial-warning").classList.remove("hidden");
      }
      const select = $("category");
      const previous = select.value;
      select.replaceChildren();
      const meta = {};
      data.categories.forEach((c) => {
        const option = document.createElement("option");
        option.value = c.id;
        option.textContent = c.label;
        select.appendChild(option);
        if (c.stances && Array.isArray(c.stances.allowed) && c.stances.allowed.length) {
          meta[c.id] = c.stances;
        }
      });
      select.value = data.categories.some((c) => c.id === previous) ? previous : data.categories[0].id;
      select.disabled = false;
      if (Object.keys(meta).length) STANCE_META = meta;
      categorySourceReady = true;
    } catch (e) {
      $("category").replaceChildren();
      $("category").disabled = true;
      if (accountMode) { deferTrialWarningToHub("failed"); return; }
      $("rule-execution-trial-warning").textContent = trialMode
        ? "本机规则数据库试验暂不可用，请刷新后重试；合同数据尚未按账户隔离。"
        : "合同类型暂不可用，请刷新后重试。";
      $("rule-execution-trial-warning").classList.remove("hidden");
      syncUploadAvailability();
      return;
    }
    renderStanceOptions();
    syncUploadAvailability();
  }

  // 品类切换：枚举重渲 + 复位中性（旧立场作废——品类换了尺子，静默保留是事故温床）
  $("category").addEventListener("change", renderStanceOptions);

  // ===== 阶段 1.4⑤ dialog 行为（阳仔线框）=====
  // 点遮罩（backdrop）= 放弃本次上传；Esc 原生走同一 close 路径
  $("precheck-dialog").addEventListener("click", (ev) => {
    if (ev.target === $("precheck-dialog")) hidePrecheckConfirm();
  });
  // close（含 Esc/遮罩）清 suggested，防「拒诊→关→换文件→上传」串台
  $("precheck-dialog").addEventListener("close", () => {
    $("precheck-dialog").dataset.suggested = "";
  });

  // 外审 P1-3：HTTP 红线警示——非加密连接时显眼常驻（HTTPS 下移除）。
  // 判定按 location.protocol（file:// 本地开发不吓人，https 正式环境不显示）
  (function renderHttpWarning() {
    const el = $("http-warning");
    if (!el) return;
    if (location.protocol === "https:") {
      el.classList.add("hidden");
    } else if (location.protocol === "http:") {
      el.classList.remove("hidden");
    }
  })();

  // ===== B7-3a「改得有用」三卡（线框 docs/b7-3/wireframe-b7-3a.md）=====
  // GET state 只读恢复；触发类 POST 用户显式点按；过期响应丢弃；
  // 建议不回写判定层。挂载点：桌面 #rev-cards、移动 #rev-cards-ask，
  // 由当前可见屏决定渲染目标（不看 offsetParent，看屏类名，确定性优先）。
  const REV_STATE = { seq: 0, ctx: null, busy: false, lastData: null };

  function revBoxes() {
    return Array.prototype.slice.call(document.querySelectorAll(".rev-cards"));
  }

  function revHideAll() {
    revBoxes().forEach((b) => b.classList.add("hidden"));
  }

  function revPickBox() {
    // B7-6：三屏退役，三卡固定挂右栏详情内的 #rev-cards（对话工作台/详情
    // 同容器滚动），不再有移动端第二挂载点
    return $("rev-cards");
  }

  function revFmtTime(ts) {
    try {
      const d = new Date(ts * 1000);
      return (d.getMonth() + 1) + "月" + d.getDate() + "日 " +
        String(d.getHours()).padStart(2, "0") + ":" +
        String(d.getMinutes()).padStart(2, "0");
    } catch (e) { return ""; }
  }

  /** 读取失败层（线框 §1.5）：kind = network | login | gone。
   * 只重发 GET state（纯读库零消耗），绝不触发任何 AI 调用。 */
  function renderRevReadFail(kind) {
    REV_STATE.busy = false;
    const box = revPickBox();
    if (!box || box.classList.contains("hidden")) return;
    if (kind === "login") {
      box.innerHTML =
        '<p class="rev-line">登录已过期，请重新登录后再查看。</p>' +
        '<button type="button" class="rev-btn" data-action="relogin">重新登录</button>';
    } else if (kind === "gone") {
      box.innerHTML =
        '<p class="rev-line">这份审查记录已过期或不存在，无法查看修改建议。</p>' +
        '<button type="button" class="rev-btn" data-action="back">返回清单</button>';
    } else {
      box.innerHTML =
        '<p class="rev-line">暂时读不到您的方案记录，请检查网络后重新读取。</p>' +
        '<button type="button" class="rev-btn" data-action="reread">重新读取</button>';
    }
  }

  /** 三卡渲染：data 来自 GET state（只读渲染，不发明字段）。 */
  function renderRevCards(item, data) {
    const box = revPickBox();
    if (!box || box.classList.contains("hidden")) return;
    const sel = data.selected || null;
    const parts = [];

    // 卡一：改写建议卡
    parts.push('<div class="rev-card"><p class="rev-card-title">✎ AI 修改建议</p>');
    const drafts = data.drafts || [];
    const remR = data.remaining ? data.remaining.revision : 0;
    if (REV_STATE.busy === "generate") {
      parts.push('<p class="rev-line">正在生成…</p>');
    } else if (!drafts.length && remR === 0) {
      parts.push('<p class="rev-line">本合同的生成次数已用完。</p>');
    } else if (!drafts.length) {
      parts.push('<button type="button" class="rev-btn primary" data-action="generate">生成修改建议</button>');
      parts.push('<p class="rev-caption">本合同还可生成 ' + remR + " 次</p>");
    } else {
      drafts.forEach((d, i) => {
        const head = (i === 0 ? "最新生成 · " : "此前生成 · ") + revFmtTime(d.created_at);
        const selMark = d.is_selected
          ? ' <span class="rev-chip">● 您已从这批选定</span>'
          : "";
        parts.push('<p class="rev-caption">' + head + selMark + "</p>");
        if (d.status === "ok") {
          (d.versions || []).forEach((v, vi) => {
            const selectedHere = !!(sel && sel.draft_id === d.draft_id &&
              sel.stance === v.stance);
            parts.push('<div class="rev-version' + (selectedHere ? " selected" : "") + '">');
            parts.push('<p class="rev-version-title">方案' + "一二三"[vi] + " · " +
              escapeHtml(v.stance || "") + (selectedHere ? "（已选定）" : "") + "</p>");
            parts.push('<p class="rev-text">' + escapeHtml(v.text || "") + "</p>");
            parts.push('<p class="rev-caption">适用：' + escapeHtml(v.note || "") + "</p>");
            parts.push('<button type="button" class="rev-btn" aria-pressed="' + (selectedHere ? "true" : "false") + '" data-action="select" data-draft="' +
              escapeHtml(d.draft_id) + '" data-stance="' + escapeHtml(v.stance || "") +
              '">' + (selectedHere ? "已选定" : "选定这一版") + '</button>');
            parts.push("</div>");
          });
          parts.push('<p class="rev-caption">三版共同理由：' + escapeHtml(d.rationale || "") + "</p>");
          const asm = d.assumptions || [];
          if (asm.length) {
            parts.push('<p class="rev-caption">事实假设：</p>');
            asm.forEach((a) => {
              parts.push('<p class="rev-caption">· ' + escapeHtml(a) + "</p>");
            });
          }
          parts.push('<p class="rev-caption">' + escapeHtml(d.declaration || "") + "</p>");
        } else {
          // 降级态如实显示，不展示残缺方案；重试要花次数，先讲清楚
          parts.push('<p class="rev-line">修改建议这次没有生成成功，已为您记录在案。</p>');
          if (remR > 0 && i === 0) {
            parts.push('<button type="button" class="rev-btn" data-action="generate">再试一次</button>');
            parts.push('<p class="rev-caption">再试一次将消耗一次可用次数（剩 ' + remR + " 次）</p>");
          }
        }
      });
    }
    if (remR === 0 && drafts.length) {
      parts.push('<p class="rev-caption">本合同的生成次数已用完。</p>');
    }
    // B7-3b 已交付草案章节，导出承诺成立（#163 复批 3 撤下的那句加回）；
    // 未选定时报告只写「未选定修改建议」，承诺句不成立故不显示
    if (sel) {
      parts.push('<p class="rev-caption">导出的报告会包含您选定的方案</p>');
    }
    parts.push("</div>");

    // 卡二：选定卡
    parts.push('<div class="rev-card"><p class="rev-card-title">☑ 您选定的版本</p>');
    if (!sel) {
      parts.push('<p class="rev-line">还没有选定。请从上方三版中选定一版。</p>');
    } else {
      const selBatch = drafts.find((d) => d.draft_id === sel.draft_id) || null;
      parts.push('<p class="rev-line">已选定：' + escapeHtml(sel.stance || "") + "版" +
        (selBatch ? "（" + revFmtTime(selBatch.created_at) + " 生成的那批）" : "") + "</p>");
      parts.push('<p class="rev-caption">选定只代表您的选择，不会自动修改合同，也不代表重新审查通过。</p>');
      parts.push('<p class="rev-caption">导出的报告会包含您选定的方案</p>');
    }
    parts.push("</div>");

    // 卡三：牵连检查卡
    parts.push('<div class="rev-card"><p class="rev-card-title">⛓ 改动会影响其他条款吗</p>');
    const imp = data.impact || null;
    const remI = data.remaining ? data.remaining.impact : 0;
    if (!sel) {
      // 未选定前置闸：有选定才能跑连带分析（后端同样校验，双保险）
      parts.push('<p class="rev-line">请先在上方选定一版，再检查其他条款。</p>');
      parts.push('<button type="button" class="rev-btn" disabled>检查其他条款</button>');
    } else if (REV_STATE.busy === "impact") {
      parts.push('<p class="rev-line">正在检查…</p>');
    } else if (!imp) {
      parts.push('<button type="button" class="rev-btn" data-action="impact">检查其他条款</button>');
      parts.push('<p class="rev-caption">可用次数 ' + remI + "</p>");
    } else {
      const stale = !!(imp.legacy || (imp.bound && sel &&
        (imp.bound.draft_id !== sel.draft_id || imp.bound.stance !== sel.stance)));
      if (imp.legacy) {
        parts.push('<p class="rev-line">这是一条历史检查记录（当时未登记版本），建议重新检查。</p>');
      } else if (imp.bound && sel &&
        (imp.bound.draft_id !== sel.draft_id || imp.bound.stance !== sel.stance)) {
        parts.push('<p class="rev-line">该结果对应您此前选定的版本，已过期。建议对新选定版本重新检查。</p>');
      }
      if (imp.state === "ok" && !stale) {
        // 摘录与说明按下标对齐；缺任一侧不凑对（宁缺一条，不错配一条）
        (imp.excerpts || []).forEach((e, i) => {
          const f = (imp.findings || []).find((x) => x.index === i);
          if (!f) return;
          parts.push('<div class="rev-finding">');
          parts.push('<p class="rev-caption">▸ 第 ' + (i + 1) + " 条</p>");
          if (e.excerpt_truncated) {
            parts.push('<p class="rev-caption">（本条款过长已按段摘录，非完整条款原文）</p>');
          }
          // B7-5b C3：牵连摘录「看原文」（codex 九轮 P2-3：定位对象=摘录
          // 本身——flash 摘录文本，不碰当前条目的「所在条款」身份提示）
          parts.push('<p class="rev-text" data-rev-excerpt>摘录：' + escapeHtml(e.excerpt || "") + "</p>");
          if (e.clause_id) {
            parts.push('<button type="button" class="link evidence-jump" data-rev-jump="' + escapeHtml(String(e.clause_id)) + '">看原文</button>');
          }
          parts.push('<p class="rev-caption">说明：' + escapeHtml(f.note || "") + "</p>");
          parts.push("</div>");
        });
        if ((imp.excerpts || []).some((e) => e.excerpt_truncated)) {
          parts.push('<p class="rev-caption">本条款过长：相关内容已按段送审并摘录，摘录非完整条款原文。</p>');
        }
        const hid = imp.hidden_findings || 0;
        if (hid > 0) {
          parts.push('<p class="rev-caption">有 ' + hid + " 条说明未通过安全检查，已如实隐藏。</p>");
          parts.push('<p class="rev-caption">牵连分析结果不完整（' + hid + " 条说明未通过安全检查）。</p>");
        }
        if (imp.notice) {
          parts.push('<p class="rev-caption">' + escapeHtml(imp.notice) + "</p>");
        }
      } else if (imp.state === "uncovered" && !stale) {
        // F1/F2 两种「没查到」如实分开：材料缺失≠检索未命中
        if (imp.uncovered_code === "missing_source") {
          parts.push('<p class="rev-line">这份合同缺少可对照的完整内容，暂时无法检查其他条款。</p>');
        } else {
          parts.push('<p class="rev-line">检查过了：合同其他部分没有检索到与这处改动相关的条款。这不代表没有冲突。</p>');
        }
      } else if (imp.state === "degraded") {
        parts.push('<p class="rev-line">这次检查没有完成，已为您记录在案。</p>');
        if (remI > 0) {
          parts.push('<button type="button" class="rev-btn" data-action="impact">再试一次</button>');
          parts.push('<p class="rev-caption">再试一次将消耗一次可用次数（剩 ' + remI + " 次）</p>");
        }
      } else {
        // not_initiated / 过期 / legacy：出「检查/重新检查」按钮（次数用完只留文案）
        if (remI > 0) {
          parts.push('<button type="button" class="rev-btn" data-action="impact">检查其他条款</button>');
          parts.push('<p class="rev-caption">可用次数 ' + remI + "</p>");
        } else {
          parts.push('<p class="rev-caption">检查次数已用完</p>');
        }
      }
    }
    parts.push("</div>");

    box.innerHTML = parts.join("");
  }

  /** 迟到响应判废：seq 变了或上下文（审查单+检查项）对不上 = 请求已
   * 过期，丢弃不渲染（codex #163 复批 5——成功失败一律先验上下文）。 */
  function revStaleResp(seq, reviewId, itemId) {
    return seq !== REV_STATE.seq || !REV_STATE.ctx ||
      REV_STATE.ctx.reviewId !== reviewId ||
      REV_STATE.ctx.itemId !== itemId;
  }

  /** 触发类 POST（用户显式点按）。返回后一律 GET state 重渲染真实态
   * （业务结果不在本地猜测——严格圈账口径在后端）。busy 在 POST 返回
   * 时一律复位（codex #163 复批 1：成功路径不复位会永远「正在生成」）；
   * 过期响应丢弃：上下文对不上不覆盖当前显示。 */
  async function revTrigger(action, reviewId, item, body) {
    if (REV_STATE.busy) return;
    const seq = REV_STATE.seq;
    const suffixByAction = {
      generate: "/revision",
      select: "/revision/select",
      impact: "/revision/impact",
    };
    const suffix = suffixByAction[action];
    if (!suffix) return;
    REV_STATE.busy = action;
    renderRevCards(item, REV_STATE.lastData || {}); // busy 文案 + 按钮禁用
    let res;
    try {
      res = await fetch("/api/review/" + reviewId + "/items/" + item.id + suffix, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {}),
      });
    } catch (e) {
      REV_STATE.busy = false;
      if (revStaleResp(seq, reviewId, item.id)) return;
      renderRevReadFail("network");
      return;
    }
    // POST 已返回：忙碌态一律复位，后续渲染全走 GET 真实态
    REV_STATE.busy = false;
    if (res.status === 401 || res.status === 404) {
      if (revStaleResp(seq, reviewId, item.id)) return;
      renderRevReadFail(res.status === 401 ? "login" : "gone");
      return;
    }
    if (revStaleResp(seq, reviewId, item.id)) return; // 已切项：丢弃不刷新
    await loadRevCards(reviewId, item);
  }

  /** 三卡容器点击委托（按钮随渲染重建，事件挂容器不挂按钮）。 */
  function bindRevCards() {
    revBoxes().forEach((box) => {
      if (box.dataset.revBound) return;
      box.dataset.revBound = "1";
      box.addEventListener("click", (ev) => {
        // B7-5b C3：牵连摘录「看原文」（codex 九轮 P2-3）——定位=flash
        // 对应摘录文本；绝不调用 jumpToEvidence（它会把当前条目的
        // 「所在条款」旁注改写成牵连条款）
        const jumpBtn = ev.target.closest("[data-rev-jump]");
        if (jumpBtn) {
          const finding = jumpBtn.closest(".rev-finding");
          const ex = finding ? finding.querySelector("[data-rev-excerpt]") : null;
          if (ex) {
            ex.scrollIntoView({ behavior: "smooth", block: "center" });
            ex.classList.add("is-flash");
            setTimeout(() => ex.classList.remove("is-flash"), 1600);
          }
          return;
        }
        const btn = ev.target.closest("[data-action]");
        if (!btn || btn.disabled) return;
        const ctx = REV_STATE.ctx;
        if (!ctx) return;
        const act = btn.dataset.action;
        if (act === "reread") { loadRevCards(ctx.reviewId, ctx.item); return; }
        if (act === "relogin") { window.location.reload(); return; }
        if (act === "back") {
          // 记录已失效：走审查 hash 回清单（#/results 不是合法路由，
          // 会命中 route.rid=null 分支把用户踢回上传页）
          if (ctx.reviewId) window.location.hash = "#/review/" + ctx.reviewId;
          else show("results");
          return;
        }
        if (act === "generate") {
          revTrigger("generate", ctx.reviewId, ctx.item, {});
          return;
        }
        if (act === "select") {
          revTrigger("select", ctx.reviewId, ctx.item, {
            draft_id: btn.dataset.draft,
            stance: btn.dataset.stance,
          });
          return;
        }
        if (act === "impact") {
          const sel = ctx.selected;
          if (!sel) return;
          revTrigger("impact", ctx.reviewId, ctx.item, { draft_id: sel.draft_id });
        }
      });
    });
  }

  /** 入口：点开「需关注」检查项详情时调用（桌面/移动共用渲染函数）。 */
  function loadRevCards(reviewId, item) {
    bindRevCards();
    REV_STATE.seq += 1;
    const seq = REV_STATE.seq;
    REV_STATE.ctx = { reviewId: reviewId, itemId: item.id, item: item, selected: null };
    const box = revPickBox();
    revHideAll();
    if (!box) return;
    box.classList.remove("hidden");
    box.innerHTML = '<p class="rev-line">正在读取…</p>';
    fetch("/api/review/" + reviewId + "/items/" + item.id + "/revision/state")
      .then(async (res) => {
        // 过期判定前置（codex #163 复批 5）：切项后旧请求的成功/失败
        // 分支一律丢弃，绝不覆盖新条目
        if (seq !== REV_STATE.seq) return;
        if (res.status === 401) { renderRevReadFail("login"); return; }
        if (res.status === 404) { renderRevReadFail("gone"); return; }
        if (!res.ok) { renderRevReadFail("network"); return; }
        const data = await res.json();
        // 二次校验（codex #163 二轮 P1）：读正文是异步的——头到时没切项
        // 不代表正文读完没切，这里不复查就会把旧条目内容渲染到新条目上
        if (seq !== REV_STATE.seq) return;
        if (data.selected) REV_STATE.ctx.selected = data.selected;
        REV_STATE.lastData = data;
        renderRevCards(item, data);
      })
      .catch(() => {
        if (seq === REV_STATE.seq) renderRevReadFail("network");
      });
  }

  /** 三卡挂载门禁：仅「需关注且非补盲且有原文摘句」的检查项出三卡
   * （与追问卡同一族；补盲待人工确认，不让它混进建议流）。 */
  function revEligible(item) {
    return item.status === "需关注" && !item._blind && item.tag_source !== "ai_opinion" && !!item.quote;
  }

  /** B7-5b 桌面双栏 + 「问清楚」对话框（阳仔线框；codex 七/八轮补明）。
   * 节点搬迁零复制（revPickBox/mqMobile 同款先例）；<1024 搬回原位，
   * DOM 与旧版逐字节一致。判废机制一行不碰——关闭弹窗只是 seq 计数器的
   * 新增使用点（守卫判定逻辑原样）。 */
  const mqDesktop = window.matchMedia("(min-width: 1024px)");
  const askWorkbench = $("ask-workbench");

  function _statusTagEl(item) {
    const tag = document.createElement("span");
    tag.className = `tag ${statusClass(item.status)}`;
    tag.textContent = statusLabel(item.status);
    return tag;
  }

  function syncSideEmpty() {
    // 右栏空态：仅桌面且未选中条目时可见（显隐与 item-detail.hidden 取反）
    const se = $("side-empty");
    const d = $("item-detail");
    if (!se || !d) return;
    se.classList.toggle(
      "hidden", !(mqDesktop.matches && d.classList.contains("hidden")));
  }

  function cleanupAskSession() {
    // codex 七轮 P1-2：作废在途响应+按钮复位——晚到旧响应被
    // isAskResponseCurrent 的 seq 比对拒写；守卫逻辑本身零改动
    state.askReqSeq += 1;
    const btn = $("btn-ask");
    if (btn) btn.disabled = false;
  }

  function applyDesktopLayout() {
    // 搬迁清单（codex 十二轮 P2-5：detail+对话块两节点都显式搬，
    // 「原样搬迁」不覆盖新增节点）
    const aside = document.querySelector(".col-side");
    const detail = $("item-detail");
    if (detail && aside) {
      if (mqDesktop.matches) {
        if (detail.parentNode !== aside) aside.appendChild(detail);
      } else if (detailAnchor.parent
                 && detail.parentNode !== detailAnchor.parent) {
        detailAnchor.parent.insertBefore(detail, detailAnchor.next);
      }
    }
    if (askWorkbench && aside) {
      if (mqDesktop.matches) {
        if (askWorkbench.parentNode !== aside) aside.appendChild(askWorkbench);
      } else if (wbAnchor.parent && askWorkbench.parentNode !== wbAnchor.parent) {
        wbAnchor.parent.insertBefore(askWorkbench, wbAnchor.next);
      }
    }
    syncSideEmpty();
  }

  // 锚点捕获（启动时一次；next 存真实节点引用，节点搬走后引用依然有效）
  const detailAnchor = (() => {
    const d = $("item-detail");
    return { parent: d.parentNode, next: d.nextSibling };
  })();
  const wbAnchor = (() => {
    const w = askWorkbench;
    return w ? { parent: w.parentNode, next: w.nextSibling }
             : { parent: null, next: null };
  })();

  function jumpToItem(itemId) {
    // C3 跨源跳转：复用行点击=高亮+右栏填充（任何跳转不丢当前位置）
    const row = document.querySelector(
      `.item[data-item-id="${CSS.escape(String(itemId))}"]`);
    if (row) row.click();
  }

  function scrollToEl(el) {
    if (el) el.scrollIntoView({ block: "start" }); // 零动画纪律：不用 smooth
  }

  /** codex 十轮 P1：退出问答上下文统一清理——清 seq+旧条目+按钮复位
   * （弹窗已随 B7-6 退役；askItem 一清，迟到旧响应双保险拒写） */
  function closeAskContext() {
    state.askItem = null;
    state.askReqSeq += 1;
    const btn = $("btn-ask");
    if (btn) btn.disabled = false;
  }

  /** B7-6 对话工作台：问清楚入口统一——选中+全量初始化+滚动聚焦。
   * 原 openAskDetail（hash 问答屏）与 openAskDialog（弹窗）均随三屏模型退役。 */
  function openItemAsk(item) {
    selectItem(item);
    fillAskContext(item);
    if (askWorkbench) {
      askWorkbench.classList.remove("hidden");
      syncSideEmpty();
      askWorkbench.scrollIntoView({ block: "center" });
      const input = $("ask-input");
      if (input) input.focus();
    }
    // 线框 §1.2④：显式打开工作台 = 要看对话——历史区自动展开
    expandThreadHistory();
    // codex 十五轮 P2-4：回到条目即按持久化轮次同步共享流——甲条回答中
    // 切到乙条，页面守卫拒写的迟到响应已归档在服务端；切回时不重读就
    // 只能整页刷新才见。守卫保留零改动，这里只做「以服务端为准」的补渲
    syncThreadFromServer();
  }

  /** B7-6（codex 十五轮 P2-4）：从服务端补渲共享对话流（纯读，零费用）。
   * seq 守卫：同步期间发生任何新交互（发问/切条目）则放弃——那些路径
   * 自带渲染，旧快照不得回写盖住新状态。 */
  function syncThreadFromServer() {
    const rid = state.reviewId;
    if (!rid) return;
    const seqAtReq = state.askReqSeq;
    fetch("/api/review/" + encodeURIComponent(rid))
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => {
        if (!data) return;
        if (state.reviewId !== rid) return;
        if (state.askReqSeq !== seqAtReq) return;
        state.review = data; // 轮数/过滤的真相源随最新读档刷新
        renderThreadFromData(threadTurnsForScope(
          (data.ask_thread && data.ask_thread.turns) || []));
      })
      .catch(() => { /* 纯增益路径：失败静默（下次切条目再试） */ });
  }

  mqDesktop.addEventListener("change", () => {
    applyDesktopLayout();
    // codex 十五轮 P2-7：断点切到桌面时同步退出抽屉——抽屉开着拉宽窗口，
    // 汉堡已隐藏（桌面顶栏无此按钮），inert 却还罩着工作区，交互死路
    if (mqDesktop.matches) shellDrawer(false);
    // codex 九轮 P2-2：跨断点刷新 AI 发现面板（↻ 入口随宽度双向切换）
    if (state.review) renderAiFindings(state.review);
  });
  applyDesktopLayout(); // 首次进入即按当前断点归位

  // ---- B7-6 左栏：历史记录 / 当前合同导航 / 抽屉 / 空态入口 ----

  function shellDrawer(open) {
    const nav = $("shell-nav");
    const mask = $("drawer-mask");
    const btn = $("shell-menu");
    if (!nav) return;
    const wasOpen = nav.classList.contains("is-open");
    nav.classList.toggle("is-open", open);
    if (mask) mask.classList.toggle("hidden", !open);
    if (btn) btn.setAttribute("aria-expanded", open ? "true" : "false");
    const main = $("shell-main");
    if (main) {
      // codex 十二轮 P2-6：inert 只罩右工作区——顶栏保持可点（汉堡关闭通道）
      try { main.inert = open; } catch (e) { /* 老浏览器无 inert：降级不阻断 */ }
    }
    document.body.style.overflow = open ? "hidden" : "";
    if (open) {
      const first = nav.querySelector(".shell-item, .shell-new");
      if (first) first.focus();
    } else if (btn && wasOpen) {
      btn.focus();
    }
  }

  function renderShellHistory() {
    const ul = $("shell-history");
    if (!ul) return;
    fetch("/api/reviews?limit=50")
      .then((r) => (r.ok ? r.json() : { reviews: [] }))
      .then((data) => {
        ul.innerHTML = "";
        const list = data.reviews || [];
        if (!list.length) {
          const li = document.createElement("li");
          li.className = "shell-item";
          li.style.cursor = "default";
          li.textContent = "还没有审查记录，点上方按钮开始第一份";
          ul.appendChild(li);
          return;
        }
        list.forEach((rv) => {
          const li = document.createElement("li");
          const button = document.createElement("button");
          button.type = "button";
          button.className = "shell-item" + (rv.id === state.reviewId ? " is-current" : "");
          button.dataset.rid = rv.id;
          if (rv.id === state.reviewId) button.setAttribute("aria-current", "page");
          const mainL = document.createElement("p");
          mainL.className = "shell-item-main";
          mainL.textContent = rv.filename || "(未命名)";
          const sub = document.createElement("p");
          sub.className = "shell-item-sub";
          const dot = document.createElement("span");
          dot.className = "shell-dot st-" + (rv.status === "done" ? "done"
            : rv.status === "error" ? "error" : "running");
          sub.appendChild(dot);
          sub.appendChild(document.createTextNode(
            (rv.category_label || rv.category || "") + " · " +
            (rv.status === "done" ? "已完成" : rv.status === "error" ? "失败" : "审查中")));
          button.appendChild(mainL);
          button.appendChild(sub);
          button.onclick = () => {
            shellDrawer(false);
            if (rv.id === state.reviewId) return;
            setReviewHash(rv.id); // hashchange 驱动 resumeFromHash 加载
          };
          li.appendChild(button);
          ul.appendChild(li);
        });
      })
      .catch(() => { /* 历史列表加载失败静默（侧栏降级为无历史，主流程不受影响） */ });
  }

  /** 左栏下区：当前合同导航（锚点跳转，不复制内容；codex 十二轮 P2-5：
   * 对话历史不依赖选中态——未选条目也可经「对话」锚点查看全部历史） */
  function setShellContextActive(key) {
    const list = $("shell-context");
    if (!list) return;
    const target = Array.from(list.querySelectorAll("button[data-context-key]"))
      .find((button) => button.dataset.contextKey === key && !button.disabled);
    if (!target) return;
    state.shellContextKey = key;
    list.querySelectorAll("button[data-context-key]").forEach((button) => {
      const active = button === target;
      button.classList.toggle("is-current", active);
      if (active) button.setAttribute("aria-current", "location");
      else button.removeAttribute("aria-current");
    });
  }

  function renderShellContext() {
    const ul = $("shell-context");
    if (!ul) return;
    ul.innerHTML = "";
    const data = state.review;
    if (!data) return;
    if (state.shellContextReviewId !== data.id) {
      state.shellContextReviewId = data.id;
      state.shellContextKey = "overview";
    }
    const entries = [
      { key: "overview", label: "概览", act: () => scrollToEl($("results-meta")) },
      { key: "checklist", label: "清单", act: () => scrollToEl($("item-list")) },
    ];
    (data.items || []).filter((i) => i.status === "需关注").forEach((i) => {
      entries.push({ key: `item:${i.id}`, label: i.name || i.id, act: () => jumpToItem(i.id) });
    });
    const af = data.ai_findings;
    const pending = (af && af.available && Array.isArray(af.findings))
      ? af.findings.filter((f) => f.status === "pending").length : 0;
    entries.push({
      key: "ai", label: "AI 发现" + (pending ? `（${pending} 待确认）` : ""),
      unavailable: $("ai-findings-panel").classList.contains("hidden"),
      act: () => scrollToEl($("ai-findings-panel")),
    });
    const turns = ((data.ask_thread || {}).turns) || [];
    entries.push({
      key: "chat", label: "对话" + (turns.length ? `（${turns.length}）` : ""),
      act: () => {
        if (askWorkbench) {
          askWorkbench.classList.remove("hidden");
          scrollToEl(askWorkbench);
        }
      },
    });
    entries.push({ key: "score", label: "评分", unavailable: $("score-card").classList.contains("hidden"),
      act: () => scrollToEl($("score-card")) });
    entries.forEach((it) => {
      const li = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.className = "shell-item";
      button.dataset.contextKey = it.key;
      button.textContent = it.label;
      button.disabled = !!it.unavailable;
      if (it.unavailable) button.title = "本次审查暂无此内容";
      button.onclick = () => { it.act(); setShellContextActive(it.key); shellDrawer(false); };
      li.appendChild(button);
      ul.appendChild(li);
    });
    setShellContextActive(state.shellContextKey);
    if (!ul.querySelector("[aria-current]")) setShellContextActive("overview");
  }

  // ---- B7-6 空态入口卡：文件/粘贴互斥切换 + 粘贴字数与超限禁提交 ----

  function bindShellEntries() {
    const entryFile = $("entry-file");
    const entryPaste = $("entry-paste");
    const settings = $("ws-settings");
    const pasteWrap = $("paste-wrap");
    const fileWrap = $("file-wrap");
    const pasteArea = $("paste-text");
    const pasteErr = $("paste-error");
    if (!entryFile || !entryPaste || !settings) return;
    const reveal = () => settings.classList.remove("hidden");
    // codex 十五轮 P2-8：提交可用性只由「当前激活的入口」决定——粘贴超限
    // 禁用了按钮，切回文件入口必须重算，否则正常文件也提交不了
    const updateSubmitEnabled = () => {
      syncUploadAvailability();
    };
    entryFile.onclick = () => {
      reveal();
      entryFile.setAttribute("aria-pressed", "true");
      entryPaste.setAttribute("aria-pressed", "false");
      pasteWrap.classList.add("hidden");
      fileWrap.classList.remove("hidden");
      updateSubmitEnabled();
      // 不自动唤起原生文件选择器：用户自己点「选择文件」（e2e 也可稳定操作）
    };
    entryPaste.onclick = () => {
      reveal();
      entryFile.setAttribute("aria-pressed", "false");
      entryPaste.setAttribute("aria-pressed", "true");
      fileWrap.classList.add("hidden");
      pasteWrap.classList.remove("hidden");
      updateSubmitEnabled();
      if (pasteArea) pasteArea.focus();
    };
    if (pasteArea) {
      pasteArea.addEventListener("input", () => {
        const n = (pasteArea.value || "").trim().length;
        const cnt = $("paste-count");
        if (cnt) cnt.textContent = n + " 字符";
        const over = n > 200000;
        if (pasteErr) {
          pasteErr.textContent = over ? "超出 20 万字符上限，请删减后提交。" : "";
          pasteErr.classList.toggle("hidden", !over);
        }
        syncUploadAvailability();
      });
    }
    // 启动恢复：上次遗留的未完成提问回到 lastAskFail（同键重试路径的前提）
    const pending = loadPendingAsk();
    if (pending && pending.review_id && pending.item_id) {
      state.lastAskFail = {
        review_id: pending.review_id,
        item_id: pending.item_id,
        question: pending.question,
        request_id: pending.request_id,
      };
    }
  }

  // ---- 抽屉四通道（遮罩/汉堡/Esc/导航项后自动关）+ 各入口绑定 + 首渲 ----
  const menuBtn = $("shell-menu");
  if (menuBtn) {
    menuBtn.addEventListener("click", () => {
      const nav = $("shell-nav");
      shellDrawer(!(nav && nav.classList.contains("is-open")));
    });
  }
  const drawerMask = $("drawer-mask");
  if (drawerMask) drawerMask.addEventListener("click", () => shellDrawer(false));

  // ===== B7-6c「看看怎么补」（老钱裁定：示范文本/中性/不改档位） =====
  // 线框 §2.2 状态机：idle→checking→guidance/elsewhere/draft/error；
  // 结果随单持久（remediations），选中未找到条目即按存档渲染。

  function _remediationFor(itemId) {
    const rems = state.review && state.review.remediations;
    const rem = rems ? rems[itemId] : null;
    return rem && typeof rem === "object" ? rem : null;
  }

  function renderDraftEntry(item) {
    const card = $("draft-entry-card");
    if (!card) return;
    if (!item || item.status !== "未找到" || item._blind) {
      card.classList.add("hidden");
      card.innerHTML = "";
      return;
    }
    card.classList.remove("hidden");
    const stored = _remediationFor(item.id);
    if (stored && stored.mode && stored.mode !== "error") {
      renderRemediationResult(card, item, stored);
      return;
    }
    if (card.dataset.item === item.id
        && (card.dataset.state === "checking"
            || card.dataset.state === "draft"
            || card.dataset.state === "elsewhere"
            || card.dataset.state === "guidance")) {
      return; // 会话内已渲染的状态不被重渲覆盖（刷新后由存档接管）
    }
    card.dataset.item = item.id;
    card.dataset.state = "idle";
    card.innerHTML = "";
    const cap = document.createElement("p");
    cap.className = "draft-caption";
    cap.textContent = "系统未找到对应内容。AI 可分段检查并提供补充参考，请您对照整份合同核实。单份合同最多预留 36 次模型调用额度；长合同可能等待较久。";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "link";
    btn.id = "draft-entry-btn";
    btn.textContent = "看看怎么补 →";
    btn.onclick = () => startRemediate(item);
    card.appendChild(cap);
    card.appendChild(btn);
  }

  function startRemediate(item) {
    const card = $("draft-entry-card");
    if (!card || !state.reviewId) return;
    card.dataset.item = item.id;
    card.dataset.state = "checking";
    card.innerHTML = "";
    const cap = document.createElement("p");
    cap.className = "draft-caption";
    cap.textContent = "正在结合整份合同检查：相关内容是否写在别处、是否已有替代安排……";
    card.appendChild(cap);
    const reviewId = state.reviewId;
    const isCurrent = () => state.reviewId === reviewId
      && state.selectedItemId === item.id;
    const base = "/api/review/" + encodeURIComponent(reviewId)
      + "/items/" + encodeURIComponent(item.id) + "/remediate";
    fetch(base, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    })
      .then(async (res) => {
        const data = await res.json().catch(() => ({}));
        if (!res.ok || data.ok === false) {
          if (isCurrent()) renderRemediationError(item, data.error || data.detail || ("请求失败（" + res.status + "）"));
          return;
        }
        if (state.reviewId !== reviewId || !state.review) return;
        // 本地同步存档（服务端已持久，刷新后走存档渲染）
        if (!state.review.remediations) state.review.remediations = {};
        state.review.remediations[item.id] = {
          mode: data.mode, elsewhere: data.elsewhere || {},
          draft: data.draft || {}, guidance: data.guidance || null,
          quote_verified: data.quote_verified, adopted: !!data.adopted,
          user_edited: !!data.user_edited,
        };
        if (isCurrent()) {
          renderRemediationResult(card, item, state.review.remediations[item.id]);
          fillAskContext(item);
        }
      })
      .catch((e) => { if (isCurrent()) renderRemediationError(item, e.message || String(e)); });
  }

  function renderRemediationError(item, message) {
    const card = $("draft-entry-card");
    if (!card) return;
    card.dataset.item = item.id;
    card.dataset.state = "error";
    card.innerHTML = "";
    const err = document.createElement("p");
    err.className = "error";
    err.id = "draft-error";
    err.textContent = message;
    const retry = document.createElement("button");
    retry.type = "button";
    retry.className = "link";
    retry.textContent = "重试";
    retry.onclick = () => startRemediate(item);
    card.appendChild(err);
    card.appendChild(retry);
  }

  function renderRemediationResult(card, item, rem) {
    card.dataset.item = item.id;
    card.dataset.state = rem.mode || "error";
    card.innerHTML = "";

    if (rem.mode === "guidance") {
      const cap = document.createElement("p");
      cap.className = "draft-caption";
      cap.textContent = "行动指引（该类内容不宜由 AI 出示范文本）：";
      card.appendChild(cap);
      const body = document.createElement("p");
      body.className = "draft-guidance";
      body.textContent = rem.guidance || "";
      card.appendChild(body);
      return;
    }

    if (rem.mode === "elsewhere") {
      const ew = rem.elsewhere || {};
      const cap = document.createElement("p");
      cap.className = "draft-caption";
      cap.textContent = "以下原文可能与此项有关，请结合全文核对：";
      card.appendChild(cap);
      if (ew.summary) {
        const s = document.createElement("p");
        s.textContent = ew.summary;
        card.appendChild(s);
      }
      const quotes = Array.isArray(ew.quotes) ? ew.quotes : [];
      quotes.slice(0, 3).forEach((q, index) => {
        const quote = document.createElement("p");
        quote.className = "draft-quote";
        quote.textContent = "原文摘句：" + q;
        card.appendChild(quote);
        if (ew.context_available) {
          const link = document.createElement("button");
          link.type = "button";
          link.className = "link draft-context-link";
          link.textContent = "查看合同上下文";
          const context = document.createElement("div");
          context.className = "draft-source-context hidden";
          context.tabIndex = -1;
          link.onclick = () => showRemediationContext(item, index, link, context);
          card.append(link, context);
        }
      });
      const hint = document.createElement("p");
      hint.className = "draft-hint";
      hint.textContent = "如果您仍觉得缺——可回到清单对该条目的说明再核对，或咨询专业人士。";
      card.appendChild(hint);
      return;
    }

    if (rem.mode !== "draft") return;
    const dr = rem.draft || {};
    const head = document.createElement("p");
    head.className = "draft-caption";
    head.textContent = "补充草稿 · 关于：" + (item.name || "");
    card.appendChild(head);
    // 老钱 2.5：草稿头部固定声明
    const legal = document.createElement("p");
    legal.className = "draft-legal";
    legal.textContent = (rem.user_edited ? "基于 AI 示范文本，经您自行调整。" : "AI 生成的示范文本。")
      + "仅供参考，不构成法律意见。采用前请专业人士复核，并与您的实际交易情况核对。";
    card.appendChild(legal);
    if (rem.adopted) {
      const ad = document.createElement("p");
      ad.className = "draft-adopted";
      ad.textContent = "已标记选用；合同原文件不会被修改。补入后建议重新提交审查确认。";
      card.appendChild(ad);
    }
    const body = document.createElement("div");
    body.id = "draft-body";
    body.className = "draft-body";
    // 留空占位高亮（「____（待填写：××）」空得看得见）
    body.innerHTML = escapeHtml(dr.clause_draft || "")
      .replace(/____（待填写：([^）]+)）/g,
        '<span class="draft-blank">____（待填写：$1）</span>');
    card.appendChild(body);
    if ((dr.blanks || []).length) {
      const blanks = document.createElement("p");
      blanks.className = "draft-blanks";
      blanks.textContent = "留空待填：" + dr.blanks.join("、");
      card.appendChild(blanks);
    }
    if (dr.placement) {
      const place = document.createElement("p");
      place.className = "draft-place";
      place.textContent = "常见位置参考：" + dr.placement;
      card.appendChild(place);
    }
    if ((dr.related || []).length) {
      const rel = document.createElement("p");
      rel.className = "draft-related";
      rel.textContent = "关联条款：" + dr.related.join("；");
      card.appendChild(rel);
    }
    const hint = document.createElement("p");
    hint.className = "draft-hint";
    hint.textContent = "复制前先对照原文核一遍（确认意思没跑偏）";
    card.appendChild(hint);

    const actions = document.createElement("div");
    actions.className = "draft-actions";
    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "link";
    copyBtn.textContent = "复制示范文本";
    copyBtn.onclick = () => copyRewrite(copyBtn, dr.clause_draft || "", "复制示范文本");
    const editBtn = document.createElement("button");
    editBtn.type = "button";
    editBtn.className = "link";
    editBtn.textContent = "调整文本";
    editBtn.onclick = () => renderRemediationEditor(card, item, rem);
    const askBtn = document.createElement("button");
    askBtn.type = "button";
    askBtn.className = "link";
    askBtn.textContent = "继续讨论";
    askBtn.onclick = () => discussRemediation(item);
    const adoptBtn = document.createElement("button");
    adoptBtn.type = "button";
    adoptBtn.className = "link";
    adoptBtn.id = "btn-draft-adopt";
    adoptBtn.textContent = rem.adopted ? "已标记选用" : "标记选用";
    adoptBtn.disabled = !!rem.adopted;
    adoptBtn.onclick = () => adoptRemediation(item);
    const ignoreBtn = document.createElement("button");
    ignoreBtn.type = "button";
    ignoreBtn.className = "link";
    ignoreBtn.textContent = "忽略";
    ignoreBtn.onclick = () => renderDraftEntryIdle(item);
    actions.appendChild(copyBtn);
    actions.appendChild(editBtn);
    actions.appendChild(askBtn);
    actions.appendChild(adoptBtn);
    actions.appendChild(ignoreBtn);
    card.appendChild(actions);
  }

  async function showRemediationContext(item, index, button, context) {
    const reviewId = state.reviewId;
    if (!reviewId) return;
    button.disabled = true;
    try {
      const url = "/api/review/" + encodeURIComponent(reviewId) + "/items/"
        + encodeURIComponent(item.id) + "/remediate/context/" + index;
      const res = await fetch(url);
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "暂时无法读取合同上下文");
      if (state.reviewId !== reviewId || state.selectedItemId !== item.id || !context.isConnected) return;
      context.innerHTML = "";
      const label = document.createElement("p");
      label.className = "draft-context-label";
      if (data.status !== "verified") {
        label.textContent = data.status === "ambiguous"
          ? "摘句在合同多处出现，无法确定具体位置，请对照合同全文核对。"
          : "当前无法在合同中定位摘句，请对照合同全文核对。";
        context.appendChild(label);
      } else {
        label.textContent = (data.heading ? "所在条款：" + data.heading + "。" : "合同原文上下文。")
          + (data.truncated ? "仅显示局部，请结合全文核对。" : "请结合全文核对。");
        const source = document.createElement("div");
        source.className = "draft-context-text";
        const before = document.createTextNode(data.before || "");
        const match = document.createElement("mark");
        match.textContent = data.match || "";
        const after = document.createTextNode(data.after || "");
        source.append(before, match, after);
        context.append(label, source);
      }
      context.classList.remove("hidden");
      context.scrollIntoView({behavior: "smooth", block: "nearest"});
      context.focus({preventScroll: true});
    } catch (e) {
      if (state.reviewId === reviewId && state.selectedItemId === item.id && context.isConnected) {
        context.textContent = e.message || "暂时无法读取合同上下文";
        context.classList.remove("hidden");
      }
    } finally {
      button.disabled = false;
    }
  }

  function renderRemediationEditor(card, item, rem) {
    const reviewId = state.reviewId;
    const original = (rem.draft && rem.draft.clause_draft) || "";
    card.innerHTML = "";
    const label = document.createElement("label");
    label.textContent = "自行调整参考文本（保存不会修改合同原文件）";
    const input = document.createElement("textarea");
    input.id = "draft-edit-input";
    input.maxLength = 6000;
    input.value = original;
    label.appendChild(input);
    const error = document.createElement("p");
    error.className = "error hidden";
    const save = document.createElement("button");
    save.type = "button";
    save.textContent = "保存调整";
    save.onclick = async () => {
      if (!input.value.trim()) { error.textContent = "请输入参考文本"; error.classList.remove("hidden"); return; }
      save.disabled = true;
      try {
        const url = "/api/review/" + encodeURIComponent(reviewId) + "/items/"
          + encodeURIComponent(item.id) + "/remediate";
        const res = await fetch(url, {method: "PUT", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({clause_draft: input.value, expected_draft: original})});
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data.ok) throw new Error(data.detail || data.error || "保存失败");
        if (state.reviewId !== reviewId || !state.review) return;
        const current = _remediationFor(item.id);
        if (current) { current.draft = data.draft; current.adopted = !!data.adopted; current.user_edited = true; }
        if (state.selectedItemId === item.id && current) renderRemediationResult(card, item, current);
      } catch (e) {
        if (state.reviewId === reviewId && state.selectedItemId === item.id) {
          error.textContent = e.message || "保存失败"; error.classList.remove("hidden"); save.disabled = false;
        }
      }
    };
    const cancel = document.createElement("button");
    cancel.type = "button";
    cancel.textContent = "取消";
    cancel.onclick = () => renderRemediationResult(card, item, rem);
    card.append(label, error, save, cancel);
    input.focus();
  }

  function renderDraftEntryIdle(item) {
    // 忽略只收起界面；已保存的记录和报告留痕不删除。
    const card = $("draft-entry-card");
    if (!card) return;
    const rem = _remediationFor(item.id);
    card.innerHTML = "";
    card.dataset.state = "idle";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "link";
    btn.textContent = "查看补充参考";
    btn.onclick = () => renderRemediationResult(card, item, rem);
    card.appendChild(btn);
  }

  function discussRemediation(item) {
    // 线框 §2.3：继续讨论 → 该未找到条目为讨论对象（窄门：仅草稿卡
    // 生成后开放——renderRemediationResult 能到这一步说明 remediation 存在）
    const wb = $("ask-workbench");
    if (wb) wb.classList.remove("hidden");
    fillAskContext(item);
    renderThreadFromData(threadTurnsForScope(
      (state.review && state.review.ask_thread
        && state.review.ask_thread.turns) || []));
    expandThreadHistory();
    syncSideEmpty();
    const wbEl = $("ask-workbench");
    if (wbEl) wbEl.scrollIntoView({ block: "center" });
    const input = $("ask-input");
    if (input) input.focus();
  }

  async function adoptRemediation(item) {
    if (!state.reviewId) return;
    const reviewId = state.reviewId;
    const isCurrent = () => state.reviewId === reviewId && state.selectedItemId === item.id;
    const btn = $("btn-draft-adopt");
    if (btn) { btn.disabled = true; btn.textContent = "标记中…"; }
    try {
      const base = "/api/review/" + encodeURIComponent(reviewId)
        + "/items/" + encodeURIComponent(item.id) + "/remediate/adopt";
      const res = await fetch(base, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) throw new Error(data.detail || "标记失败");
      if (state.reviewId !== reviewId) return;
      const rem = _remediationFor(item.id);
      if (rem) rem.adopted = true;
      if (isCurrent() && rem) renderRemediationResult($("draft-entry-card"), item, rem);
      // 铁律：不改档位——清单 tag 原样保持「未找到」
    } catch (e) {
      if (isCurrent()) renderRemediationError(item, e.message || String(e));
    }
  }


  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const nav = $("shell-nav");
    if (nav && nav.classList.contains("is-open")) shellDrawer(false);
  });
  const newBtn = $("btn-new-review");
  if (newBtn) {
    newBtn.addEventListener("click", () => {
      shellDrawer(false);
      closeAskContext();
      clearReviewHash();
      state.reviewId = null;
      state.selectedItemId = null;
      hidePrecheckConfirm();
      show("upload");
      renderShellHistory();
    });
  }
  bindShellEntries();
  // B7-6d：历史范围切换（本疑点/本合同全部）
  const scopeBar = $("wb-scope-bar");
  if (scopeBar) {
    scopeBar.addEventListener("click", (e) => {
      const btn = e.target.closest("button[data-scope]");
      if (btn) setThreadScope(btn.dataset.scope);
    });
  }
  renderShellHistory();
  renderShellContext();

  applyDesktopLayout();

  // 桌面三栏分隔线：键盘、鼠标和触屏共享同一宽度限制。
  function setupColumnResizers() {
    const shell = $("shell");
    const nav = $("nav-resizer");
    const detail = $("detail-resizer");
    if (!shell || !nav || !detail) return;
    function setWidth(kind, value) {
      const available = shell.clientWidth;
      const navWidth = parseFloat(getComputedStyle(shell).getPropertyValue("--shell-sidebar-w")) || 280;
      const sideWidth = parseFloat(getComputedStyle(shell).getPropertyValue("--side-w")) || 400;
      // 留出清单最小宽度、两条分隔线及工作区内边距。
      const max = kind === "nav" ? Math.max(180, Math.min(400, available - sideWidth - 370))
        : Math.max(280, Math.min(750, available - navWidth - 370));
      const min = kind === "nav" ? 180 : 280;
      const width = Math.round(Math.min(max, Math.max(min, value)));
      shell.style.setProperty(kind === "nav" ? "--shell-sidebar-w" : "--side-w", width + "px");
      const handle = kind === "nav" ? nav : detail;
      handle.setAttribute("aria-valuemin", String(min));
      handle.setAttribute("aria-valuemax", String(max));
      handle.setAttribute("aria-valuenow", String(width));
    }
    for (const [handle, kind] of [[nav, "nav"], [detail, "detail"]]) {
      const getWidth = () => kind === "nav"
        ? $("shell-nav").getBoundingClientRect().width
        : document.querySelector(".col-side").getBoundingClientRect().width;
      handle.addEventListener("pointerdown", (event) => {
        if (event.button !== 0) return;
        event.preventDefault();
        const start = event.clientX, width = getWidth();
        handle.setPointerCapture(event.pointerId);
        const move = (e) => setWidth(kind, width + (e.clientX - start) * (kind === "nav" ? 1 : -1));
        const end = () => {
          handle.removeEventListener("pointermove", move);
          handle.removeEventListener("pointerup", end);
          handle.removeEventListener("pointercancel", end);
        };
        handle.addEventListener("pointermove", move);
        handle.addEventListener("pointerup", end);
        handle.addEventListener("pointercancel", end);
      });
      handle.addEventListener("keydown", (event) => {
        if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
        event.preventDefault();
        const delta = event.key === "ArrowRight" ? 16 : -16;
        setWidth(kind, getWidth() + delta * (kind === "nav" ? 1 : -1));
      });
    }
    window.addEventListener("resize", () => {
      if (mqDesktop.matches) {
        const styles = getComputedStyle(shell);
        setWidth("nav", parseFloat(styles.getPropertyValue("--shell-sidebar-w")) || 280);
        setWidth("detail", parseFloat(styles.getPropertyValue("--side-w")) || 400);
      }
    });
    if (mqDesktop.matches) {
      setWidth("nav", parseFloat(getComputedStyle(shell).getPropertyValue("--shell-sidebar-w")) || 280);
      setWidth("detail", parseFloat(getComputedStyle(shell).getPropertyValue("--side-w")) || 400);
    }
  }
  setupColumnResizers();

  // 提案评审只记录人工意见；不修改规则或发布规则版本。
  const proposalDialog = $("proposal-dialog");
  const proposalList = $("proposal-list");
  async function loadProposals() {
    proposalList.textContent = "正在读取提案…";
    try {
      const res = await fetch("/api/objection-proposals");
      if (!res.ok) throw new Error("读取失败，请稍后重试");
      const data = await res.json();
      proposalList.textContent = "";
      if (!data.proposals.length) proposalList.textContent = "当前没有可评审的提案。";
      for (const item of data.proposals) {
        const card = document.createElement("section");
        card.className = "proposal-card";
        const title = document.createElement("h3");
        title.textContent = (item.filename || "审查记录") + " · " + (item.rule_id || item.item_id);
        const proposal = document.createElement("p");
        proposal.textContent = "改进提案：" + (item.proposal || "无文本");
        const reasoning = document.createElement("p");
        reasoning.textContent = "异议理由：" + (item.reasoning || "无");
        const quote = document.createElement("p");
        quote.textContent = "合同摘句：" + (item.quote || "无");
        const counter = document.createElement("p");
        counter.textContent = "反证说明：" + (item.counter_evidence || "无");
        const hint = document.createElement("p");
        hint.textContent = "摘句可能不完整，请返回审查记录并结合合同原文核对。";
        const openReview = document.createElement("a");
        openReview.href = "#/review/" + encodeURIComponent(item.review_id);
        openReview.textContent = "打开对应审查记录";
        openReview.addEventListener("click", () => proposalDialog.close());
        card.append(title, proposal, reasoning, quote, counter, hint, openReview);
        const history = Array.isArray(item.reviews) ? item.reviews : [];
        for (const record of history) {
          const line = document.createElement("p");
          const current = record.claim_id === item.claim_id && record.claim_content_hash === item.claim_content_hash
            && record.snapshot_hash === item.snapshot_hash;
          line.textContent = (current ? "当前提案：" : "旧版本提案（不适用于当前内容）：")
            + (record.verdict === "approved" ? "评审通过，待规则维护" : "评审未通过")
            + " · 填写人：" + record.reviewer + " · " + record.at + " · " + record.note;
          card.appendChild(line);
        }
        const form = document.createElement("form");
        const reviewer = document.createElement("input");
        reviewer.required = true; reviewer.maxLength = 80; reviewer.placeholder = "填写评审人姓名";
        reviewer.setAttribute("aria-label", "评审人姓名");
        const note = document.createElement("textarea");
        note.required = true; note.maxLength = 2000; note.placeholder = "填写评审理由";
        note.setAttribute("aria-label", "评审理由");
        const verdict = document.createElement("select");
        verdict.setAttribute("aria-label", "评审结论");
        verdict.required = true;
        for (const [value, label] of [["", "请选择评审结论"], ["approved", "通过，交规则负责人处理"], ["rejected", "不通过"]]) {
          const option = document.createElement("option"); option.value = value; option.textContent = label;
          verdict.appendChild(option);
        }
        const submit = document.createElement("button");
        submit.type = "submit"; submit.textContent = "记录评审意见";
        const error = document.createElement("p"); error.className = "error";
        form.append(reviewer, note, verdict, submit, error);
        form.addEventListener("submit", async (event) => {
          event.preventDefault(); submit.disabled = true; error.textContent = "";
          try {
            const result = await fetch("/api/review/" + encodeURIComponent(item.review_id) + "/objection-proposals/review", {
              method: "POST", headers: {"Content-Type": "application/json"},
              body: JSON.stringify({claim_id: item.claim_id, claim_content_hash: item.claim_content_hash, snapshot_hash: item.snapshot_hash,
                revision: history.length, reviewer: reviewer.value, note: note.value, verdict: verdict.value}),
            });
            if (!result.ok) {
              const body = await result.json(); throw new Error(body.detail || "保存失败");
            }
            await loadProposals();
          } catch (e) { error.textContent = e.message || "保存失败"; submit.disabled = false; }
        });
        card.appendChild(form); proposalList.appendChild(card);
      }
      if (data.truncated) {
        const warning = document.createElement("p"); warning.textContent = "仅检查最近 1000 条审查记录。";
        proposalList.appendChild(warning);
      }
    } catch (e) { proposalList.textContent = e.message || "读取失败，请稍后重试"; }
  }
  if (proposalDialog && proposalList) {
    const proposalButton = $("btn-proposals");
    fetch("/api/objection-proposals/capability")
      .then((res) => res.ok ? res.json() : null)
      .then((body) => { if (body && body.available === true) proposalButton.classList.remove("hidden"); })
      .catch(() => {});
    proposalButton.addEventListener("click", () => { shellDrawer(false); proposalDialog.showModal(); loadProposals(); });
    $("proposal-close").addEventListener("click", () => proposalDialog.close());
  }

  const catalogButton = $("btn-rule-catalog");
  const catalogDialog = $("rule-catalog-dialog");
  const catalogList = $("rule-catalog-list");
  if (catalogButton && catalogDialog && catalogList) {
    fetch("/api/rules/catalog/capability").then((res) => {
      if (res.status !== 404) catalogButton.classList.remove("hidden");
    }).catch(() => catalogButton.classList.remove("hidden"));
    catalogButton.addEventListener("click", async () => {
      shellDrawer(false);
      catalogDialog.showModal();
      catalogList.textContent = "正在读取规则清单…";
      try {
        const response = await fetch("/api/rules/catalog");
        if (!response.ok) throw new Error("读取失败，请稍后重试。");
        const data = await response.json();
        catalogList.textContent = "";
        if (!data.packs.length) catalogList.textContent = "目前没有开放的规则清单。";
        data.packs.forEach((pack) => {
          const group = document.createElement("details");
          const title = document.createElement("summary");
          title.textContent = `${pack.label} · ${pack.items.length} 项 · 配置版本：${pack.version == null ? "未标注" : pack.version}`;
          group.appendChild(title);
          pack.items.forEach((item) => {
            const row = document.createElement("div"); row.className = "catalog-item";
            const classLabels = { existence: "存在性检查", heuristic: "线索判断" };
            const categoryLabel = classLabels[item.class] || (item.class ? `其他（${item.class}）` : "未标注");
            const name = document.createElement("strong"); name.textContent = `${item.name || item.id}（${item.id} · ${item.enabled === false ? "停用" : "启用"} · 分段：${item.segment || "未标注"} · 默认类别：${categoryLabel}）`;
            const desc = document.createElement("p"); desc.textContent = item.description || "暂无说明";
            const definition = document.createElement("details");
            const definitionTitle = document.createElement("summary"); definitionTitle.textContent = "查看规则配置字段";
            const definitionBody = document.createElement("pre");
            definitionBody.textContent = item.definition ? JSON.stringify(item.definition, null, 2) : "当前服务未提供详细配置。";
            definition.append(definitionTitle, definitionBody);
            row.append(name, desc, definition); group.appendChild(row);
          });
          catalogList.appendChild(group);
        });
      } catch (error) { catalogList.textContent = error.message || "读取失败，请稍后重试。"; }
    });
    $("rule-catalog-close").addEventListener("click", () => catalogDialog.close());
  }

  const draftButton = $("btn-rule-drafts");
  const draftDialog = $("rule-drafts-dialog");
  if (draftButton && draftDialog) {
    let draftPacks = [];
    let editingDraft = null;
    let draftInitialized = false;
    let formBaseSha = "";
    let lastDraftCategory = "";
    let lastDraftOperation = "add";
    let lastDraftTarget = "";
    let draftLoading = false;
    let draftSaving = false;
    let draftCatalogReady = false;
    let draftLoadSequence = 0;
    let draftListSequence = 0;
    let cleanDraftSignature = "";
    const el = (name) => $("draft-" + name);
    const message = (value) => { el("message").textContent = value; };
    const syncDraftDisabled = () => {
      const blocked = draftLoading || draftSaving || !draftCatalogReady;
      el("fields").disabled = blocked;
      el("list").querySelectorAll("button").forEach((button) => { button.disabled = blocked; });
    };
    const request = async (url, options) => {
      const response = await fetch(url, options);
      const body = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : "操作失败，请检查填写内容");
      return body;
    };
    const option = (select, value, label) => {
      const o = document.createElement("option"); o.value = value; o.textContent = label; select.appendChild(o);
    };
    const currentPack = () => draftPacks.find((pack) => pack.id === el("category").value);
    const draftSignature = () => JSON.stringify(["category", "operation", "target", "item-id", "name", "description", "segment", "literal", "positive", "negative", "reason"].map((key) => el(key).value));
    const syncForm = (fill) => {
      const pack = currentPack();
      const operation = el("operation").value;
      const adding = operation === "add";
      ["id-wrap", "segment-wrap", "examples-wrap"].forEach((id) => el(id).classList.toggle("hidden", !adding));
      el("target-wrap").classList.toggle("hidden", adding);
      ["name-wrap", "description-wrap"].forEach((id) => el(id).classList.toggle("hidden", !adding && operation !== "edit"));
      if (!pack) return;
      const selected = el("target").value;
      el("target").textContent = "";
      option(el("target"), "", "请选择检查项");
      const targets = pack.items.filter((item) => operation === "enable" ? !item.enabled :
        operation === "disable" ? item.enabled && !item.has_hardline : !item.has_hardline);
      targets.forEach((item) => option(el("target"), item.id, item.name + (item.has_hardline ? "（含硬性规则）" : "")));
      if (targets.some((item) => item.id === selected)) el("target").value = selected;
      const noTargets = !adding && !targets.length;
      el("target-hint").classList.toggle("hidden", adding || (!noTargets && operation === "enable"));
      el("target-hint").textContent = noTargets ? (operation === "enable" ? "当前没有已停用的检查项。" : "当前没有可选择的检查项。") : "含硬性规则的检查项不能通过普通草稿修改或停用。";
      const stale = Boolean(formBaseSha && pack.base_sha256 !== formBaseSha);
      if (stale) message("规则基线已变化，内容已保留；请核对后清空并新建草稿。");
      const segment = el("segment").value;
      el("segment").textContent = "";
      option(el("segment"), "", "请选择分段");
      pack.segments.forEach((s) => option(el("segment"), s.key, `${s.key} · ${s.name}`));
      if (pack.segments.some((s) => s.key === segment)) el("segment").value = segment;
      el("save").disabled = stale || (!adding && !el("target").value) || (adding && !el("segment").value);
      if (fill && operation === "edit") {
        const item = pack.items.find((i) => i.id === el("target").value);
        el("name").value = item ? item.name : "";
        el("description").value = item ? item.description : "";
      }
    };
    const resetDraft = (category) => {
      editingDraft = null; el("category").disabled = false; el("operation").disabled = false; el("form").reset(); el("save").textContent = "保存草稿";
      if (category && draftPacks.some((p) => p.id === category)) el("category").value = category;
      lastDraftCategory = el("category").value;
      lastDraftOperation = "add"; lastDraftTarget = "";
      formBaseSha = currentPack() ? currentPack().base_sha256 : "";
      message(""); syncForm(true); cleanDraftSignature = draftSignature();
    };
    const loadDrafts = async () => {
      const sequence = ++draftListSequence;
      const list = el("list"); list.textContent = "正在读取…";
      try {
        const data = await request("/api/rule-drafts");
        if (sequence !== draftListSequence) return;
        list.textContent = "";
        if (!data.drafts.length) list.textContent = "还没有规则变更草稿。";
        data.drafts.forEach((draft) => {
          const card = document.createElement("article"); card.className = "draft-record";
          const pack = draftPacks.find((p) => p.id === draft.category);
          const action = {add: "新增", edit: "修改", disable: "建议停用", enable: "建议启用"}[draft.operation] || draft.operation;
          const title = document.createElement("strong"); title.textContent = `${pack ? pack.label : draft.category} · ${action} · ${(draft.after && draft.after.name) || draft.item_id}（未生效）`;
          const change = document.createElement("p");
          const labels = {name: "名称", description: "说明", segment: "分段", literal: "关键词", enabled: "状态"};
          const describe = (obj) => obj ? Object.entries(obj).map(([k, v]) => `${labels[k] || k}：${k === "enabled" ? (v ? "启用" : "停用") : v}`).join("；") : "无";
          change.textContent = `创建时的规则：${describe(draft.before)}；建议：${describe(draft.after)}`;
          const validation = document.createElement("p"); validation.textContent = draft.validation.scope;
          const freshness = document.createElement("p");
          freshness.textContent = !pack ? "当前无法核验原合同类型，请勿将此草稿用于发布。" :
            pack.base_sha256 !== draft.base_sha256 ? "规则基线已变化：以上旧值为创建时内容，需重新创建并复核。" : "规则基线与创建时一致。";
          const edit = document.createElement("button"); edit.type = "button"; edit.className = "secondary"; edit.textContent = "继续编辑";
          edit.addEventListener("click", () => {
            if (draftLoading || draftSaving || !draftCatalogReady) return;
            if (cleanDraftSignature && draftSignature() !== cleanDraftSignature &&
                !window.confirm("打开另一份草稿会覆盖当前未保存内容，是否继续？")) return;
            editingDraft = draft; formBaseSha = draft.base_sha256; el("form").reset(); el("category").value = draft.category;
            lastDraftCategory = draft.category;
            el("category").disabled = true; el("operation").disabled = true;
            el("operation").value = draft.operation; syncForm(false);
            el("target").value = draft.item_id;
            lastDraftOperation = draft.operation; lastDraftTarget = el("target").value;
            ["name", "description", "segment", "literal", "positive", "negative", "reason"].forEach((key) => { el(key).value = draft[key] || ""; });
            el("item-id").value = draft.item_id; el("save").textContent = "更新草稿"; syncForm(false);
            cleanDraftSignature = draftSignature();
            if (pack && pack.base_sha256 === formBaseSha) message("正在编辑已保存的草稿；合同类型和变更方式不可更改，规则基线变化时需要重新创建。");
            el("operation").focus();
          });
          const remove = document.createElement("button"); remove.type = "button"; remove.className = "secondary"; remove.textContent = "删除草稿";
          remove.addEventListener("click", async () => {
            if (draftLoading || draftSaving || !draftCatalogReady) return;
            if (!window.confirm("删除这份草稿？此操作不会改变正式规则。")) return;
            try { await request(`/api/rule-drafts/${encodeURIComponent(draft.id)}?revision=${draft.revision}`, { method: "DELETE" }); if (editingDraft && editingDraft.id === draft.id) resetDraft(); await loadDrafts(); message("草稿已删除。"); }
            catch (error) { message(error.message); }
          });
          card.append(title, change, freshness, validation, edit, remove); list.appendChild(card);
        });
        syncDraftDisabled();
      } catch (error) { if (sequence === draftListSequence) list.textContent = error.message; }
    };
    fetch("/api/rule-drafts/capability")
      .then((res) => res.ok ? res.json() : null)
      .then((body) => { if (body && body.available === true) draftButton.classList.remove("hidden"); })
      .catch(() => {});
    draftButton.addEventListener("click", async () => {
      const sequence = ++draftLoadSequence;
      shellDrawer(false); draftDialog.showModal(); draftLoading = true; draftCatalogReady = false; syncDraftDisabled(); message("正在读取规则基线…");
      try {
        const data = await request("/api/rule-drafts/catalog");
        if (sequence !== draftLoadSequence) return;
        draftPacks = data.packs;
        const previous = el("category").value;
        el("category").textContent = ""; draftPacks.forEach((p) => option(el("category"), p.id, p.label));
        if (draftPacks.some((p) => p.id === previous)) el("category").value = previous;
        if (!draftPacks.length) { message("当前没有可管理的合同类型。"); return; }
        if (!draftInitialized) { resetDraft(); draftInitialized = true; } else { message(""); syncForm(false); }
        draftCatalogReady = true;
        await loadDrafts();
      } catch (error) { if (sequence === draftLoadSequence) message(error.message); }
      finally { if (sequence === draftLoadSequence) { draftLoading = false; syncDraftDisabled(); } }
    });
    $("rule-drafts-close").addEventListener("click", () => draftDialog.close());
    el("category").addEventListener("change", () => {
      const selected = el("category").value;
      const hasContent = ["item-id", "name", "description", "literal", "positive", "negative", "reason"].some((key) => el(key).value.trim());
      if (hasContent && !window.confirm("切换合同类型会清空当前未保存内容，是否继续？")) { el("category").value = lastDraftCategory; return; }
      resetDraft(selected); message("已切换合同类型，请填写新的草稿。");
    });
    el("operation").addEventListener("change", () => {
      const selected = el("operation").value;
      const hasContent = ["item-id", "name", "description", "literal", "positive", "negative", "reason"].some((key) => el(key).value.trim());
      if (hasContent && !window.confirm("切换变更方式会清空当前未保存内容，是否继续？")) { el("operation").value = lastDraftOperation; return; }
      ["item-id", "name", "description", "literal", "positive", "negative", "reason"].forEach((key) => { el(key).value = ""; });
      el("target").value = ""; lastDraftTarget = ""; lastDraftOperation = selected; syncForm(true);
    });
    el("target").addEventListener("change", () => {
      const selected = el("target").value;
      const previous = currentPack() && currentPack().items.find((item) => item.id === lastDraftTarget);
      const changed = el("operation").value === "edit" && previous &&
        (el("name").value !== previous.name || el("description").value !== previous.description);
      if (changed && !window.confirm("切换检查项会覆盖当前未保存的名称和说明，是否继续？")) { el("target").value = lastDraftTarget; return; }
      lastDraftTarget = selected; syncForm(true);
    });
    el("segment").addEventListener("change", () => syncForm(false));
    el("new").addEventListener("click", () => resetDraft(el("category").value));
    el("form").addEventListener("submit", async (event) => {
      event.preventDefault(); if (draftSaving || draftLoading || !draftCatalogReady) return;
      const pack = currentPack(); if (!pack) { message("请先选择合同类型。"); return; }
      const operation = el("operation").value;
      const data = { category: pack.id, operation, item_id: operation === "add" ? el("item-id").value.trim() : el("target").value,
        name: (operation === "add" || operation === "edit") ? el("name").value.trim() : "",
        description: (operation === "add" || operation === "edit") ? el("description").value.trim() : "", reason: el("reason").value.trim(),
        segment: operation === "add" ? el("segment").value : "", literal: operation === "add" ? el("literal").value : "",
        positive: operation === "add" ? el("positive").value : "", negative: operation === "add" ? el("negative").value : "",
        base_sha256: formBaseSha };
      if (editingDraft) data.revision = editingDraft.revision;
      draftSaving = true; syncDraftDisabled(); el("save").disabled = true; message("正在保存…");
      try {
        await request(editingDraft ? `/api/rule-drafts/${encodeURIComponent(editingDraft.id)}` : "/api/rule-drafts", {
          method: editingDraft ? "PUT" : "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data),
        });
        resetDraft(pack.id); await loadDrafts(); message("草稿已保存，尚未生效。");
      } catch (error) { message(error.message); }
      finally { draftSaving = false; syncForm(false); syncDraftDisabled(); }
    });
  }

  loadStanceMeta();
  resumeFromHash();
})();

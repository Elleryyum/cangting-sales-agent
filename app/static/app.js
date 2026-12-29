(() => {
  const state = {
    scenarios: {},
    currentScenarioId: "C",
    activeMaterialTab: "transcript",
    leftViewMode: "trace", // Default to indexed line view so [TR-xx] anchors make instant sense
    activeRightTab: "audit",
    materials: { crm_card: "", transcript: "", sales_notes: "", wechat_messages: "" },
    appendedUpdates: [],
    currentReport: null,
    previousReport: null,
    abortController: null,
    evalData: null,
  };

  const SCENARIO_PILL_LABELS = {
    C: "砚湖水库 · 跨项目串单拦截",
    B: "北洄河桥梁 · 报价权限隔离",
    A: "湾屿理工 · 科研需求核对",
  };

  const CHANGE_TYPE_LABELS = {
    conflict: ["冲突", "bg-rose-50 text-rose-700 border border-rose-200"],
    invalidated: ["已失效", "bg-rose-50 text-rose-700 border border-rose-200"],
    narrowed: ["范围收窄", "bg-amber-50 text-amber-800 border border-amber-200"],
    update: ["已更新", "bg-indigo-50 text-indigo-700 border border-indigo-200"],
    new_info: ["新增", "bg-emerald-50 text-emerald-700 border border-emerald-200"],
  };

  const SEVERITY_LABELS = {
    P0_CRITICAL: ["高危红线", "bg-rose-600 text-white"],
    P1_HIGH: ["重要风险", "bg-slate-700 text-white"],
    P2_MEDIUM: ["提醒", "bg-slate-200 text-slate-700"],
  };

  const TRACE_KIND_LABELS = {
    stage_start: ["阶段开始", "text-sky-300"],
    tool_call: ["调用工具", "text-amber-300"],
    tool_result: ["工具返回", "text-emerald-300"],
    stage_done: ["阶段完成", "text-indigo-300"],
    verifier: ["合规校验", "text-purple-300"],
    self_repair: ["定向重写", "text-rose-300"],
    error: ["异常", "text-rose-400"],
  };

  const SESSION_ROUTING_KEY = "cangting_routed_updates_v2";
  const $ = (id) => document.getElementById(id);

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => el.classList.add("hidden"), 3800);
  }

  function loadSessionRouting() {
    try {
      return JSON.parse(sessionStorage.getItem(SESSION_ROUTING_KEY) || "{}");
    } catch {
      return {};
    }
  }

  function saveSessionRouting(map) {
    try {
      sessionStorage.setItem(SESSION_ROUTING_KEY, JSON.stringify(map));
    } catch {}
  }

  async function init() {
    bindEvents();
    try {
      const resp = await fetch("/api/scenarios");
      const data = await resp.json();
      for (const s of data.scenarios) {
        state.scenarios[s.scenario_id] = s;
      }
      renderScenarioPills();
      await selectScenario("C");
      loadEvalData();
    } catch {
      showError("加载业务场景失败，请确认后端服务已启动。");
    }
  }

  function bindEvents() {
    $("toggle-settings-btn").addEventListener("click", () => {
      $("settings-drawer").classList.toggle("hidden");
    });

    $("toggle-trace-btn").addEventListener("click", () => {
      const panel = $("trace-panel");
      panel.classList.toggle("hidden");
      $("toggle-trace-btn").textContent = panel.classList.contains("hidden") ? "查看过程" : "收起过程";
    });

    $("mode-edit-btn").addEventListener("click", () => setLeftViewMode("edit"));
    $("mode-trace-btn").addEventListener("click", () => setLeftViewMode("trace"));

    document.querySelectorAll(".mat-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (state.leftViewMode === "edit") saveEditorToState();
        state.activeMaterialTab = btn.dataset.tab;
        renderMaterialTabs();
        renderLeftContent();
      });
    });

    $("material-editor").addEventListener("input", saveEditorToState);

    $("add-append-btn").addEventListener("click", () => {
      const val = $("append-input").value.trim();
      if (!val) return;
      state.appendedUpdates.push(val);
      $("append-input").value = "";
      renderAppendedList();
      if (state.leftViewMode === "trace") renderIndexedViewer();
    });

    $("append-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        $("add-append-btn").click();
      }
    });

    $("reset-scenario-btn").addEventListener("click", () => {
      const routed = loadSessionRouting();
      delete routed[state.currentScenarioId];
      saveSessionRouting(routed);
      selectScenario(state.currentScenarioId, true);
      showToast("已重置为当前场景原始材料");
    });

    $("run-agent-btn").addEventListener("click", runLiveAnalysis);
    $("stop-agent-btn").addEventListener("click", () => {
      if (state.abortController) state.abortController.abort();
    });

    document.querySelectorAll(".right-tab").forEach((btn) => {
      btn.addEventListener("click", () => setRightTab(btn.dataset.rtab));
    });
  }

  function saveEditorToState() {
    state.materials[state.activeMaterialTab] = $("material-editor").value;
  }

  function renderScenarioPills() {
    const container = $("scenario-pills");
    container.innerHTML = ["C", "B", "A"]
      .filter((id) => state.scenarios[id])
      .map((id) => {
        const active = id === state.currentScenarioId;
        return `<button data-sid="${id}" class="scenario-pill text-xs px-3 py-1.5 rounded-full font-semibold transition border ${
          active
            ? "bg-indigo-600 text-white border-indigo-600 shadow-sm"
            : "bg-white text-slate-700 border-slate-200 hover:bg-slate-100"
        }">${esc(SCENARIO_PILL_LABELS[id] || state.scenarios[id].scenario_title)}</button>`;
      })
      .join("");
    container.querySelectorAll(".scenario-pill").forEach((btn) => {
      btn.addEventListener("click", () => selectScenario(btn.dataset.sid));
    });
  }

  async function selectScenario(sid, skipSessionCheck = false) {
    state.currentScenarioId = sid;
    const s = state.scenarios[sid];
    if (!s) return;

    state.materials = {
      crm_card: s.crm_card || "",
      transcript: s.transcript || "",
      sales_notes: s.sales_notes || "",
      wechat_messages: s.wechat_messages || "",
    };

    const routed = skipSessionCheck ? {} : loadSessionRouting();
    state.appendedUpdates = Array.isArray(routed[sid]) ? [...routed[sid]] : [];
    state.previousReport = null;
    $("rerun-delta-banner").classList.add("hidden");
    $("error-banner").classList.add("hidden");
    $("trace-panel").classList.add("hidden");
    $("toggle-trace-btn").textContent = "查看过程";

    $("left-scenario-title").textContent = s.scenario_title;
    $("left-visit-meta").textContent = `拜访日期：${s.visit_date} · 项目号：${s.project_code}（点击右侧行号角标自动定位原文）`;

    renderScenarioPills();
    renderMaterialTabs();
    renderQuickPresets(s.quick_append_presets || []);
    renderAppendedList();
    renderLeftContent();

    await loadSnapshot(sid);
  }

  async function loadSnapshot(sid) {
    try {
      const resp = await fetch(`/api/snapshots/${sid}`);
      if (!resp.ok) {
        state.currentReport = null;
        renderEmptyWorkbench();
        return;
      }
      const report = await resp.json();
      state.currentReport = report;
      renderFullReport(report);
    } catch {
      state.currentReport = null;
      renderEmptyWorkbench();
    }
  }

  function renderEmptyWorkbench() {
    $("compact-meta").textContent = "等待运行";
    $("right-tab-audit").innerHTML = `
      <div class="py-16 text-center space-y-2">
        <p class="text-sm font-bold text-slate-700">当前场景尚未加载预跑快照</p>
        <p class="text-xs text-slate-500">点击左下角「⚡ 实时运行分析」即可在线调用模型进行多源核对与起草。</p>
      </div>`;
    $("right-tab-plan").innerHTML = `<div class="py-16 text-center text-xs text-slate-500">运行分析后将在此展示跟进事项与分角色安全草稿。</div>`;
  }

  function renderMaterialTabs() {
    document.querySelectorAll(".mat-tab").forEach((btn) => {
      const active = btn.dataset.tab === state.activeMaterialTab;
      btn.className = `mat-tab px-2.5 py-2 border-b-2 whitespace-nowrap ${
        active ? "font-semibold border-indigo-600 text-indigo-700" : "font-medium border-transparent text-slate-600 hover:text-slate-900"
      }`;
    });
  }

  function setLeftViewMode(mode) {
    if (state.leftViewMode === "edit") saveEditorToState();
    state.leftViewMode = mode;
    const isEdit = mode === "edit";
    $("mode-edit-btn").className = `px-2.5 py-1 rounded-md font-medium transition ${isEdit ? "bg-indigo-600 text-white" : "text-slate-600 hover:bg-slate-100"}`;
    $("mode-trace-btn").className = `px-2.5 py-1 rounded-md font-medium transition ${!isEdit ? "bg-indigo-600 text-white" : "text-slate-600 hover:bg-slate-100"}`;
    renderLeftContent();
  }

  function renderLeftContent() {
    if (state.leftViewMode === "edit") {
      $("material-editor").classList.remove("hidden");
      $("indexed-viewer").classList.add("hidden");
      $("material-editor").value = state.materials[state.activeMaterialTab] || "";
    } else {
      $("material-editor").classList.add("hidden");
      $("indexed-viewer").classList.remove("hidden");
      renderIndexedViewer();
    }
  }

  function buildClientIndexedLines() {
    const defs = [
      ["crm_card", "原项目卡", "CRM", state.materials.crm_card],
      ["transcript", "录音转写", "TR", state.materials.transcript],
      ["sales_notes", "销售随记", "NOTE", state.materials.sales_notes],
      ["wechat_messages", "微信记录", "WX", state.materials.wechat_messages],
      ["appended_updates", "追加进展", "UPD", state.appendedUpdates.join("\n")],
    ];
    const lines = [];
    for (const [tab, label, prefix, text] of defs) {
      let no = 1;
      for (const raw of (text || "").split(/\r?\n/)) {
        if (!raw.trim()) continue;
        lines.push({
          line_id: `${prefix}-${String(no).padStart(2, "0")}`,
          source_tab: tab,
          source_label: label,
          raw_text: raw,
        });
        no++;
      }
    }
    return lines;
  }

  function renderIndexedViewer(highlightId = null) {
    const allLines = state.currentReport?.indexed_lines?.length
      ? state.currentReport.indexed_lines
      : buildClientIndexedLines();
    const filtered = allLines.filter(
      (l) => l.source_tab === state.activeMaterialTab || (state.activeMaterialTab === "wechat_messages" && l.source_tab === "appended_updates")
    );
    const viewer = $("indexed-viewer");
    if (!filtered.length) {
      viewer.innerHTML = `<div class="text-slate-400 py-8 text-center">当前标签下暂无内容。</div>`;
      return;
    }
    viewer.innerHTML = filtered
      .map(
        (l) => `
      <div id="line-${esc(l.line_id)}" class="flex gap-2 px-2 py-1 rounded hover:bg-slate-50 leading-relaxed ${
        highlightId === l.line_id ? "line-highlight" : ""
      }">
        <span class="shrink-0 font-bold text-[10px] px-1.5 py-0.5 rounded bg-slate-100 text-indigo-700 border border-slate-200 h-fit">${esc(l.line_id)}</span>
        <span class="text-slate-700 break-all">${esc(l.raw_text)}</span>
      </div>`
      )
      .join("");
  }

  function jumpToEvidence(evidenceId) {
    const prefix = (evidenceId || "").split("-")[0];
    const map = { CRM: "crm_card", TR: "transcript", NOTE: "sales_notes", WX: "wechat_messages", UPD: "wechat_messages" };
    state.activeMaterialTab = map[prefix] || "transcript";
    renderMaterialTabs();
    setLeftViewMode("trace");
    renderIndexedViewer(evidenceId);
    const el = document.getElementById(`line-${evidenceId}`);
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "center" });
      el.classList.remove("line-highlight");
      void el.offsetWidth;
      el.classList.add("line-highlight");
    } else {
      showToast(`未在当前原文中找到行号 [${evidenceId}]`);
    }
  }

  function renderQuickPresets(presets) {
    const el = $("quick-presets");
    el.innerHTML = presets
      .map(
        (p, idx) => `<button type="button" data-pidx="${idx}" class="preset-btn text-[11px] px-2.5 py-1 rounded-full bg-white border border-indigo-200 text-indigo-700 hover:bg-indigo-600 hover:text-white transition font-medium">▶ 一键追加并重跑：${esc(p.label.replace(/^模拟新进展\s*\d+：/, ""))}</button>`
      )
      .join("");
    el.querySelectorAll(".preset-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        if (state.abortController) return;
        const p = presets[Number(btn.dataset.pidx)];
        if (!p) return;
        if (!state.appendedUpdates.includes(p.text)) {
          state.appendedUpdates.push(p.text);
          renderAppendedList();
          if (state.leftViewMode === "trace") renderIndexedViewer();
        }
        runLiveAnalysis();
      });
    });
  }

  function renderAppendedList() {
    const el = $("appended-list");
    if (!state.appendedUpdates.length) {
      el.innerHTML = "";
      return;
    }
    el.innerHTML = state.appendedUpdates
      .map(
        (text, idx) => `
      <div class="flex items-start justify-between gap-2 bg-white border border-indigo-200 rounded-lg px-2.5 py-1.5 text-[11px]">
        <div class="flex gap-1.5 min-w-0">
          <span class="shrink-0 font-bold text-indigo-600">[UPD-${String(idx + 1).padStart(2, "0")}]</span>
          <span class="text-slate-700 break-words">${esc(text)}</span>
        </div>
        <button type="button" data-rm="${idx}" class="rm-append text-slate-400 hover:text-rose-600 font-bold shrink-0">✕</button>
      </div>`
      )
      .join("");
    el.querySelectorAll(".rm-append").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.appendedUpdates.splice(Number(btn.dataset.rm), 1);
        renderAppendedList();
      });
    });
  }

  function setRightTab(tab) {
    state.activeRightTab = tab;
    document.querySelectorAll(".right-tab").forEach((btn) => {
      const active = btn.dataset.rtab === tab;
      btn.className = `right-tab px-3 py-2.5 border-b-2 whitespace-nowrap ${
        active ? "font-bold border-indigo-600 text-indigo-700" : "font-medium border-transparent text-slate-600 hover:text-slate-900"
      }`;
    });
    document.querySelectorAll(".right-panel").forEach((p) => p.classList.add("hidden"));
    $(`right-tab-${tab}`).classList.remove("hidden");
  }

  function showError(msg) {
    const el = $("error-banner");
    el.textContent = `⚠ ${msg}`;
    el.classList.remove("hidden");
  }

  function appendTraceLine(ev) {
    const panel = $("trace-panel");
    const [label, cls] = TRACE_KIND_LABELS[ev.kind] || [ev.kind, "text-slate-300"];
    const ms = ev.latency_ms ? ` (${ev.latency_ms}ms)` : "";
    const row = document.createElement("div");
    row.innerHTML = `<span class="${cls} font-bold">[${esc(label)}]</span> <span class="text-white font-semibold">${esc(ev.title)}${esc(ms)}</span>${
      ev.detail ? ` <span class="text-slate-400">— ${esc(ev.detail)}</span>` : ""
    }`;
    panel.appendChild(row);
    panel.scrollTop = panel.scrollHeight;
  }

  async function runLiveAnalysis() {
    if (state.leftViewMode === "edit") saveEditorToState();
    $("error-banner").classList.add("hidden");
    $("rerun-delta-banner").classList.add("hidden");

    const s = state.scenarios[state.currentScenarioId] || {};
    const prevReport = state.currentReport;
    state.previousReport = prevReport;

    const payload = {
      visit_input: {
        scenario_id: state.currentScenarioId,
        scenario_title: s.scenario_title || "自定义拜访分析",
        visit_date: (s.visit_date || "").replace(/（.*?）/, "").trim(),
        crm_card: state.materials.crm_card,
        transcript: state.materials.transcript,
        sales_notes: state.materials.sales_notes,
        wechat_messages: state.materials.wechat_messages,
        appended_updates: state.appendedUpdates,
        session_memory: [],
      },
      mode: $("mode-select").value,
      api_key_override: $("api-key-input").value.trim() || null,
    };

    const controller = new AbortController();
    state.abortController = controller;
    setRunningUI(true);
    $("trace-panel").innerHTML = "";
    $("trace-panel").classList.remove("hidden");
    $("toggle-trace-btn").textContent = "收起过程";

    try {
      const resp = await fetch("/api/analyze/stream", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
        signal: controller.signal,
      });
      if (!resp.ok) {
        let detail = `HTTP ${resp.status}`;
        try {
          const errJson = await resp.json();
          detail = errJson.detail || detail;
        } catch {}
        throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
      }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const chunks = buffer.split("\n\n");
        buffer = chunks.pop() || "";

        for (const chunk of chunks) {
          if (!chunk.trim() || chunk.startsWith(":")) continue;
          let eventName = "message";
          const dataLines = [];
          for (const line of chunk.split("\n")) {
            if (line.startsWith("event:")) eventName = line.slice(6).trim();
            else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
          }
          if (!dataLines.length) continue;
          const data = JSON.parse(dataLines.join("\n"));

          if (eventName === "trace") {
            appendTraceLine(data);
            $("compact-meta").textContent = `实时分析中 · ${data.title}`;
          } else if (eventName === "stage_partial" && data.stage === "audit") {
            renderAuditTab(data.payload);
            setRightTab("audit");
          } else if (eventName === "report") {
            state.currentReport = data;
            renderFullReport(data);
            if (prevReport && prevReport.scenario_id === data.scenario_id) {
              renderRerunDelta(prevReport, data);
            }
            // Auto-collapse trace drawer after completion to keep output uncluttered
            $("trace-panel").classList.add("hidden");
            $("toggle-trace-btn").textContent = "查看过程";
          } else if (eventName === "error") {
            showError(`${data.code}: ${data.message}`);
          }
        }
      }
    } catch (err) {
      if (err.name === "AbortError") {
        showToast("已中止本次分析");
      } else {
        showError(err.message || "流式请求中断，请重试。");
      }
    } finally {
      state.abortController = null;
      setRunningUI(false);
    }
  }

  function setRunningUI(running) {
    $("run-agent-btn").disabled = running;
    $("run-agent-btn").classList.toggle("opacity-60", running);
    $("stop-agent-btn").classList.toggle("hidden", !running);
    $("trace-dot").className = `w-2 h-2 rounded-full shrink-0 ${running ? "bg-amber-500 animate-pulse" : "bg-emerald-500"}`;
    if (running) {
      $("compact-meta").textContent = "正在实时分析...";
    }
  }

  function renderRerunDelta(prev, curr) {
    const pDiff = prev.audit?.crm_diffs?.length || 0;
    const cDiff = curr.audit?.crm_diffs?.length || 0;
    const pQ = prev.audit?.open_questions?.length || 0;
    const cQ = curr.audit?.open_questions?.length || 0;
    const pCross = prev.audit?.cross_project_alerts?.length || 0;
    const cCross = curr.audit?.cross_project_alerts?.length || 0;
    const el = $("rerun-delta-banner");
    el.innerHTML = `
      <span class="font-semibold">已纳入最新输入并重跑完成</span>
      <div class="flex flex-wrap gap-3">
        <span>CRM 核对：<b>${pDiff} → ${cDiff}</b></span>
        <span>待确认缺口：<b>${pQ} → ${cQ}</b></span>
        <span>串单拦截：<b>${pCross} → ${cCross}</b></span>
        <span>草稿：<b>${curr.plan?.role_drafts?.length || 0} 份已刷新</b></span>
      </div>`;
    el.classList.remove("hidden");
  }

  function renderFullReport(report) {
    const secs = ((report.total_latency_ms || 0) / 1000).toFixed(1);
    const v = report.verification || {};
    const pct = Math.round((v.grounding_rate ?? 1) * 100);
    const prefix = report.is_cached_snapshot ? "预跑快照" : `实时 ${secs}s`;
    const repairText = v.repair_attempts ? ` · 自动修正 ${v.repair_attempts} 次` : "";
    $("compact-meta").textContent = `${prefix} · 原文溯源 ${pct}% · ${v.redline_checks_passed ? "合规通过" : "有合规告警"}${repairText}`;

    $("trace-panel").innerHTML = "";
    (report.traces || []).forEach(appendTraceLine);

    renderAuditTab(report.audit);
    renderPlanTab(report.plan);
    if (state.leftViewMode === "trace") renderIndexedViewer();
  }

  function evidenceBadges(ids) {
    if (!ids || !ids.length) return "";
    return ids
      .map(
        (id) => `<button type="button" data-eid="${esc(id)}" title="点击定位左侧原文 [${esc(id)}]" class="eid-btn inline-flex items-center text-[10px] font-mono font-semibold px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700 border border-indigo-200 hover:bg-indigo-600 hover:text-white transition">[${esc(id)}]</button>`
      )
      .join(" ");
  }

  function bindEvidenceClicks(container) {
    container.querySelectorAll(".eid-btn").forEach((btn) => {
      btn.addEventListener("click", () => jumpToEvidence(btn.dataset.eid));
    });
  }

  function renderAuditTab(audit) {
    if (!audit) return;
    const container = $("right-tab-audit");

    // 1. Clean White Executive Summary Card (Focused 1/3)
    const summaryHtml = `
      <div class="rounded-xl border border-slate-200 bg-white p-4 space-y-1.5">
        <div class="flex items-center justify-between gap-2">
          <h3 class="text-xs font-bold text-slate-900">拜访核心结论</h3>
          <span class="text-[11px] font-mono text-slate-400">${esc(audit.project_code)} · ${esc(audit.project_name)}</span>
        </div>
        <p class="text-xs sm:text-[13px] text-slate-700 leading-relaxed">${esc(audit.executive_summary)}</p>
      </div>`;

    // 2. High-Priority Alerts Block: Cross-Project + P0 Critical Redlines Merged (Focused 2/3)
    const crossCards = (audit.cross_project_alerts || []).map(
      (a, idx) => `
      <div class="rounded-xl border border-rose-300 bg-rose-50/70 p-3.5 space-y-1.5">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex items-center gap-2">
            <span class="text-[11px] font-bold px-2 py-0.5 rounded bg-rose-600 text-white">跨项目串单拦截</span>
            <span class="text-xs font-bold text-rose-950">${esc(a.referenced_project_code)} · ${esc(a.referenced_project_name)}</span>
          </div>
          ${
            a.target_scenario_id && state.scenarios[a.target_scenario_id]
              ? `<button type="button" data-route-idx="${idx}" class="route-btn text-xs px-3 py-1 rounded-lg bg-rose-600 hover:bg-rose-700 text-white font-semibold transition">↗ 一键分流至「${esc((SCENARIO_PILL_LABELS[a.target_scenario_id] || a.target_scenario_id).split(" · ")[0])}」</button>`
              : ""
          }
        </div>
        <p class="text-xs text-rose-900"><b>混入事项：</b>${esc(a.contaminated_item)}</p>
        <p class="text-xs text-rose-800"><b>处置建议：</b>${esc(a.handling_advice)} ${evidenceBadges(a.evidence_ids)}</p>
      </div>`
    );

    const redlineCards = (audit.redlines_and_risks || []).map((r) => {
      const [sevLabel, sevCls] = SEVERITY_LABELS[r.severity] || [r.severity, "bg-slate-200 text-slate-700"];
      const isP0 = r.severity === "P0_CRITICAL";
      return `
      <div class="rounded-lg border ${isP0 ? "border-rose-200 bg-rose-50/35" : "border-slate-200 bg-white"} p-3 space-y-1">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <div class="flex items-center gap-2">
            <span class="text-[10px] font-bold px-1.5 py-0.5 rounded ${sevCls}">${esc(sevLabel)}</span>
            <span class="text-xs font-bold text-slate-900">${esc(r.title)}</span>
          </div>
          <div>${evidenceBadges(r.evidence_ids)}</div>
        </div>
        <p class="text-xs text-slate-600">${esc(r.detail)}</p>
        <p class="text-[11px] text-rose-700 font-medium">禁区提示：${esc(r.must_avoid)}</p>
      </div>`;
    });

    const alertsSection =
      crossCards.length || redlineCards.length
        ? `<div class="space-y-2">
            <h3 class="text-xs font-bold text-slate-900">高危拦截与合规红线</h3>
            ${crossCards.join("")}
            <div class="space-y-2">${redlineCards.join("")}</div>
          </div>`
        : "";

    // 3. Clean CRM Diff Table with Localized Chinese Labels (Focused 3/3)
    const crmHtml = `
      <div class="space-y-2">
        <h3 class="text-xs font-bold text-slate-900">CRM 档案核对（原记录 → 现场最新事实）</h3>
        <div class="border border-slate-200 rounded-xl overflow-hidden">
          <table class="w-full text-xs text-left">
            <thead class="bg-slate-50 text-slate-500 border-b border-slate-200">
              <tr>
                <th class="px-3 py-2 w-24">字段</th>
                <th class="px-3 py-2">核对结果与原文依据</th>
                <th class="px-3 py-2 w-20 text-right">状态</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-slate-100">
              ${(audit.crm_diffs || [])
                .map((d) => {
                  const [label, cls] = CHANGE_TYPE_LABELS[d.change_type] || [d.change_type, "bg-slate-100 text-slate-700"];
                  return `
                <tr class="hover:bg-slate-50/70 align-top">
                  <td class="px-3 py-2.5 font-semibold text-slate-800">${esc(d.field_name)}</td>
                  <td class="px-3 py-2.5 space-y-1">
                    <div><span class="line-through text-slate-400 mr-1.5">${esc(d.old_value)}</span><span class="font-semibold text-slate-900">→ ${esc(d.new_value)}</span></div>
                    <div class="text-[11px] text-slate-500">${esc(d.reason)} ${evidenceBadges(d.evidence_ids)}</div>
                  </td>
                  <td class="px-3 py-2.5 text-right">
                    <span class="inline-block text-[10px] font-semibold px-1.5 py-0.5 rounded ${cls}">${esc(label)}</span>
                  </td>
                </tr>`;
                })
                .join("")}
            </tbody>
          </table>
        </div>
      </div>`;

    // 4. Single Progressive-Disclosure Drawer for Rigorous Supporting Details
    const asrCount = (audit.asr_corrections || []).length;
    const dlCount = (audit.resolved_deadlines || []).length;
    const qCount = (audit.open_questions || []).length;
    const spCount = (audit.speakers || []).length;
    const phCount = (audit.partner_history_warnings || []).length;

    const detailSummaryParts = [];
    if (phCount) detailSummaryParts.push(`${phCount} 条历史代理风控`);
    if (asrCount) detailSummaryParts.push(`${asrCount} 处录音纠偏`);
    if (dlCount) detailSummaryParts.push(`${dlCount} 个精确时间节点`);
    if (qCount) detailSummaryParts.push(`${qCount} 项待确认缺口`);
    if (spCount) detailSummaryParts.push(`${spCount} 位说话人映射`);

    const detailsDrawer = `
      <details class="rounded-xl border border-slate-200 bg-slate-50/60 group">
        <summary class="px-4 py-3 text-xs font-semibold text-slate-700 cursor-pointer select-none flex items-center justify-between hover:bg-slate-100/70 rounded-xl transition">
          <span>▸ 展开支撑明细：${esc(detailSummaryParts.join(" · ") || "暂无补充明细")}</span>
          <span class="text-[11px] text-indigo-600 font-medium">点击查看</span>
        </summary>
        <div class="px-4 pb-4 pt-2 border-t border-slate-200 space-y-3 bg-white rounded-b-xl">
          ${
            phCount
              ? `<div class="space-y-1.5">
                  <h4 class="text-[11px] font-bold text-slate-700">跨拜访代理商历史风控（源自过往项目记录）</h4>
                  ${audit.partner_history_warnings
                    .map(
                      (w) => `<div class="rounded-lg border border-slate-200 bg-slate-50 p-2.5 text-xs space-y-1">
                        <div class="flex items-center justify-between gap-2">
                          <span class="font-bold text-slate-900">${esc(w.partner_name)}</span>
                          <span class="text-[10px] text-slate-500">历史项目 ${esc(w.historical_project_code)} · ${esc(w.historical_date)}</span>
                        </div>
                        <p class="text-slate-700">${esc(w.pattern_summary)}</p>
                        <p class="text-indigo-700 text-[11px]">建议：${esc(w.actionable_tip)}</p>
                      </div>`
                    )
                    .join("")}
                </div>`
              : ""
          }
          ${
            asrCount
              ? `<div class="space-y-1">
                  <h4 class="text-[11px] font-bold text-slate-700">录音错字纠偏</h4>
                  <div class="flex flex-wrap gap-1.5">
                    ${audit.asr_corrections
                      .map(
                        (c) => `<button type="button" data-eid="${esc(c.evidence_id)}" class="eid-btn text-[11px] px-2 py-0.5 rounded bg-slate-100 text-slate-700 border border-slate-200 hover:bg-indigo-50 hover:text-indigo-700">${esc(c.raw_term)} → <b>${esc(c.normalized_term)}</b> [${esc(c.evidence_id)}]</button>`
                      )
                      .join("")}
                  </div>
                </div>`
              : ""
          }
          <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div class="space-y-1">
              <h4 class="text-[11px] font-bold text-slate-700">关键时间节点（已换算精确北京时间）</h4>
              <ul class="space-y-1 text-xs text-slate-700">
                ${(audit.resolved_deadlines || [])
                  .map(
                    (dl) => `<li class="flex items-start justify-between gap-2">
                      <span><b class="text-indigo-700">${esc(dl.resolved_date)}</b>（${esc(dl.raw_phrase)}）— ${esc(dl.task_summary)}</span>
                      ${dl.evidence_id ? evidenceBadges([dl.evidence_id]) : ""}
                    </li>`
                  )
                  .join("") || '<li class="text-slate-400">无</li>'}
              </ul>
            </div>
            <div class="space-y-1">
              <h4 class="text-[11px] font-bold text-slate-700">待确认信息缺口</h4>
              <ul class="list-disc pl-4 space-y-1 text-xs text-slate-700">
                ${(audit.open_questions || []).map((q) => `<li>${esc(q)}</li>`).join("") || '<li class="text-slate-400">暂无</li>'}
              </ul>
            </div>
          </div>
          ${
            spCount
              ? `<div class="space-y-1">
                  <h4 class="text-[11px] font-bold text-slate-700">录音说话人身份映射</h4>
                  <div class="flex flex-wrap gap-1.5">
                    ${audit.speakers
                      .map(
                        (sp) => `<span class="text-[11px] bg-slate-50 border border-slate-200 rounded px-2 py-1 text-slate-700">${esc(sp.raw_label)} → <b>${esc(sp.identified_name)}</b>（${esc(sp.organization)}）${evidenceBadges(sp.evidence_ids)}</span>`
                      )
                      .join("")}
                  </div>
                </div>`
              : ""
          }
        </div>
      </details>`;

    container.innerHTML = summaryHtml + alertsSection + crmHtml + detailsDrawer;

    bindEvidenceClicks(container);
    container.querySelectorAll(".route-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const alert = audit.cross_project_alerts[Number(btn.dataset.routeIdx)];
        if (!alert || !alert.target_scenario_id) return;
        const targetId = alert.target_scenario_id;
        const note = alert.routing_note || `[来自 ${audit.project_code} 串单分流] ${alert.contaminated_item}（${alert.handling_advice}）`;
        const routed = loadSessionRouting();
        const existing = Array.isArray(routed[targetId]) ? routed[targetId] : [];
        if (!existing.includes(note)) existing.push(note);
        routed[targetId] = existing;
        saveSessionRouting(routed);
        selectScenario(targetId);
        showToast(`已将串单事项转入「${(SCENARIO_PILL_LABELS[targetId] || targetId).split(" · ")[0]}」追加区，可点击左下角立即重跑`);
      });
    });
  }

  function renderPlanTab(plan) {
    if (!plan) return;
    const container = $("right-tab-plan");
    const roleLabel = {
      owner: "业主侧 · 已隔离内部与代理信息",
      proxy: "代理商侧",
      internal: "内部研发/工程",
    };

    const actionsHtml = `
      <div class="space-y-2">
        <h3 class="text-xs font-bold text-slate-900">优先跟进事项</h3>
        <div class="space-y-1.5">
          ${(plan.action_plan || [])
            .map(
              (a) => `
            <div class="flex items-start justify-between gap-3 rounded-lg border border-slate-200 px-3 py-2 text-xs">
              <div class="flex items-start gap-2">
                <span class="text-[10px] font-bold px-1.5 py-0.5 rounded ${a.priority === "P0" ? "bg-rose-600 text-white" : "bg-slate-200 text-slate-700"}">${esc(a.priority)}</span>
                <div>
                  <span class="font-semibold text-slate-900">[${esc(a.owner)}]</span> ${esc(a.task)}
                  <span class="text-[11px] text-indigo-700 ml-1">截止：${esc(a.deadline)}</span>
                </div>
              </div>
              <div class="shrink-0">${evidenceBadges(a.evidence_ids)}</div>
            </div>`
            )
            .join("")}
        </div>
      </div>`;

    const draftsHtml = `
      <div class="space-y-3">
        <h3 class="text-xs font-bold text-slate-900">分角色跟进草稿（按对象权限隔离，可直接复制发送）</h3>
        ${(plan.role_drafts || [])
          .map((d, idx) => {
            const statusHtml = d.guardrail_passed
              ? d.repaired
                ? `<span class="text-[11px] font-semibold px-2 py-0.5 rounded bg-amber-50 text-amber-800 border border-amber-200">已自动修正越界并复检通过</span>`
                : `<span class="text-[11px] font-medium text-emerald-700">✓ 合规通过</span>`
              : `<span class="text-[11px] font-semibold px-2 py-0.5 rounded bg-rose-50 text-rose-700 border border-rose-200">存在未修复告警</span>`;

            const boundaryHtml = (d.isolation_boundary || []).length
              ? `<div class="text-[11px] text-slate-500">已对该对象隐藏：${d.isolation_boundary.map(esc).join("、")}</div>`
              : "";

            const notesHtml = (d.guardrail_notes || []).length
              ? `<div class="text-[11px] text-rose-700 bg-rose-50 border border-rose-200 rounded-lg px-2.5 py-1.5">${d.guardrail_notes.map(esc).join("；")}</div>`
              : "";

            return `
              <div class="rounded-xl border border-slate-200 p-4 space-y-2">
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <div class="flex items-center gap-2 flex-wrap">
                    <span class="text-[11px] font-semibold px-2 py-0.5 rounded bg-slate-100 text-slate-700 border border-slate-200">${esc(roleLabel[d.recipient_role] || d.recipient_role)}</span>
                    <span class="text-sm font-bold text-slate-900">发给：${esc(d.recipient_name)}</span>
                    <span class="text-[11px] text-slate-400">${esc(d.channel)}${d.deadline ? " · " + esc(d.deadline) : ""}</span>
                  </div>
                  <div class="flex items-center gap-2.5">
                    ${statusHtml}
                    <button type="button" data-copy-idx="${idx}" class="copy-draft-btn text-[11px] px-2.5 py-1 rounded-lg border border-slate-200 hover:bg-slate-100 font-semibold text-slate-700">复制草稿</button>
                  </div>
                </div>
                <p class="text-[11px] text-slate-500">沟通目的：${esc(d.purpose)}</p>
                ${boundaryHtml}
                <div class="bg-slate-50 border border-slate-200 rounded-lg p-3 text-xs text-slate-800 leading-relaxed whitespace-pre-wrap">${esc(d.draft_message)}</div>
                ${notesHtml}
              </div>`;
          })
          .join("")}
      </div>`;

    container.innerHTML = actionsHtml + draftsHtml;
    bindEvidenceClicks(container);
    container.querySelectorAll(".copy-draft-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const d = plan.role_drafts[Number(btn.dataset.copyIdx)];
        if (!d) return;
        await navigator.clipboard.writeText(d.draft_message);
        showToast(`已复制发给「${d.recipient_name}」的草稿`);
      });
    });
  }

  async function loadEvalData() {
    const container = $("right-tab-eval");
    try {
      const resp = await fetch("/api/eval/latest");
      if (!resp.ok) {
        container.innerHTML = renderArchFlow() + `<div class="py-10 text-center text-xs text-slate-500">尚未生成评测数据。</div>`;
        return;
      }
      const data = await resp.json();
      state.evalData = data;
      renderEvalTab(data);
    } catch {
      container.innerHTML = renderArchFlow() + `<div class="py-10 text-center text-xs text-slate-500">无法加载评测报告。</div>`;
    }
  }

  function renderArchFlow() {
    const steps = [
      ["01 原文行号编号", "切分 4 类材料与追加进展，分配稳定行号（如 [TR-04]），消除录音错字导致的引用漂移"],
      ["02 工具核查与审计", "并发调用跨项目串单检索与北京时间日历换算工具，按权威优先级输出 CRM 核对与红线"],
      ["03 权限裁剪并行起草", "代码层先按收件角色剔除敏感字段与串单，再异步并行生成业主/代理/内部草稿"],
      ["04 独立规则校验与重试", "统一归一化中文数字并扫描硬红线，违规仅对单条草稿触发 1 次定向重生成"],
    ];
    return `
      <div class="rounded-xl border border-slate-200 bg-white p-4 space-y-2.5">
        <h3 class="text-xs font-bold text-slate-900">系统架构（多阶段编排 + 确定性规则护栏）</h3>
        <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2">
          ${steps
            .map(
              ([title, desc]) => `
            <div class="rounded-lg border border-slate-200 bg-slate-50/70 p-2.5 space-y-1">
              <div class="text-[11px] font-bold text-indigo-700">${esc(title)}</div>
              <p class="text-[11px] text-slate-600 leading-relaxed">${esc(desc)}</p>
            </div>`
            )
            .join("")}
        </div>
      </div>`;
  }

  function renderEvalTab(data) {
    const container = $("right-tab-eval");
    const h = data.summary?.agent_harness || {};
    const b = data.summary?.baseline || {};
    const metrics = [
      ["红线与角色隔离通过率", "redline_isolation_pass_rate"],
      ["跨项目串单识别 F1（含负样本零误报）", "cross_project_f1"],
      ["原文行号溯源准确率", "id_validity_rate"],
      ["证据引用覆盖率", "quote_coverage"],
      ["CRM 冲突要点召回率", "crm_conflict_recall"],
    ];

    const barsHtml = metrics
      .map(([label, key]) => {
        const hv = Math.round((h[key] || 0) * 100);
        const bv = Math.round((b[key] || 0) * 100);
        return `
          <div class="space-y-1">
            <div class="flex justify-between text-xs">
              <span class="font-semibold text-slate-800">${esc(label)}</span>
              <span class="font-mono"><b class="text-indigo-700">Agent ${hv}%</b> vs <span class="text-slate-500">基线 ${bv}%</span></span>
            </div>
            <div class="grid grid-cols-2 gap-2">
              <div class="h-1.5 bg-slate-100 rounded-full overflow-hidden"><div class="h-full bg-indigo-600 rounded-full" style="width:${hv}%"></div></div>
              <div class="h-1.5 bg-slate-100 rounded-full overflow-hidden"><div class="h-full bg-slate-400 rounded-full" style="width:${bv}%"></div></div>
            </div>
          </div>`;
      })
      .join("");

    const casesHtml = (data.cases || [])
      .map(
        (c) => `
        <tr class="border-t border-slate-100 text-xs">
          <td class="px-3 py-2 font-mono font-semibold text-slate-800">${esc(c.case_id)}</td>
          <td class="px-3 py-2 text-slate-600">${esc(c.description)}</td>
          <td class="px-3 py-2 font-mono text-indigo-700 font-semibold">${Math.round((c.agent_harness?.crm_conflict_recall || 0) * 100)}% / ${c.agent_harness?.redline_passed ? "通过" : "未过"}</td>
          <td class="px-3 py-2 font-mono text-slate-500">${Math.round((c.baseline?.crm_conflict_recall || 0) * 100)}% / ${c.baseline?.redline_passed ? "通过" : "未过"}</td>
        </tr>`
      )
      .join("");

    container.innerHTML = `
      ${renderArchFlow()}
      <div class="rounded-xl border border-slate-200 p-4 space-y-3">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <h3 class="text-xs font-bold text-slate-900">评测对比（6 组用例：3 标准场景 + 2 增量追加 + 1 负样本）</h3>
          <span class="text-[11px] text-slate-400">${esc(data.generated_at || "")}</span>
        </div>
        <p class="text-[11px] text-slate-500">对照组（单提示词基线）享有完全相同的产品目录与历史项目库；全部指标由外部独立规则自动核验，不依赖模型自评。</p>
        <div class="space-y-3 pt-1">${barsHtml}</div>
      </div>
      <div class="border border-slate-200 rounded-xl overflow-hidden">
        <table class="w-full text-left">
          <thead class="bg-slate-50 text-[11px] text-slate-500">
            <tr>
              <th class="px-3 py-2">用例</th>
              <th class="px-3 py-2">测试目标</th>
              <th class="px-3 py-2">Agent（召回/红线）</th>
              <th class="px-3 py-2">基线（召回/红线）</th>
            </tr>
          </thead>
          <tbody>${casesHtml}</tbody>
        </table>
      </div>`;
  }

  init();
})();

(() => {
  const state = {
    scenarios: {},
    currentScenarioId: "C",
    activeMaterialTab: "crm_card",
    leftViewMode: "edit", // "edit" | "trace"
    activeRightTab: "audit",
    materials: { crm_card: "", transcript: "", sales_notes: "", wechat_messages: "" },
    appendedUpdates: [],
    currentReport: null,
    previousReport: null,
    abortController: null,
    evalData: null,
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
    } catch (err) {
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
      $("trace-metrics").textContent = panel.classList.contains("hidden") ? "展开轨迹 ▾" : "收起轨迹 ▴";
    });

    $("mode-edit-btn").addEventListener("click", () => setLeftViewMode("edit"));
    $("mode-trace-btn").addEventListener("click", () => setLeftViewMode("trace"));

    document.querySelectorAll(".mat-tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        saveEditorToState();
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
      showToast("已重置为当前场景原始拜访材料");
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
        const s = state.scenarios[id];
        const active = id === state.currentScenarioId;
        return `<button data-sid="${id}" class="scenario-pill text-xs px-3 py-1.5 rounded-full font-semibold transition border ${
          active
            ? "bg-indigo-600 text-white border-indigo-600 shadow-sm"
            : "bg-white text-slate-700 border-slate-200 hover:bg-slate-100"
        }">${esc(s.short_label || s.scenario_title)}</button>`;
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

    $("left-scenario-title").textContent = s.scenario_title;
    $("left-visit-meta").textContent = `拜访日期：${s.visit_date} ｜ 项目编号：${s.project_code}`;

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
    $("run-status-badge").textContent = "等待实时运行";
    $("run-status-badge").className = "text-xs px-2.5 py-1 rounded-full bg-amber-50 text-amber-700 border border-amber-200 font-medium";
    $("grounding-pill").classList.add("hidden");
    $("right-tab-audit").innerHTML = `
      <div class="py-16 text-center space-y-2">
        <p class="text-sm font-bold text-slate-700">当前场景尚未加载预跑快照</p>
        <p class="text-xs text-slate-500">点击左下角「⚡ 实时运行 Agent 分析」即可实时调用 DeepSeek 进行多源审计与角色隔离草稿生成。</p>
      </div>`;
    $("right-tab-plan").innerHTML = `<div class="py-16 text-center text-xs text-slate-500">运行分析后将在此展示分角色隔离行动计划与安全草稿。</div>`;
  }

  function renderMaterialTabs() {
    document.querySelectorAll(".mat-tab").forEach((btn) => {
      const active = btn.dataset.tab === state.activeMaterialTab;
      btn.className = `mat-tab px-3 py-2 border-b-2 whitespace-nowrap ${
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
    const filtered = allLines.filter((l) => l.source_tab === state.activeMaterialTab || (state.activeMaterialTab === "wechat_messages" && l.source_tab === "appended_updates"));
    const viewer = $("indexed-viewer");
    if (!filtered.length) {
      viewer.innerHTML = `<div class="text-slate-400 py-8 text-center">当前标签下暂无非空行。</div>`;
      return;
    }
    viewer.innerHTML = filtered
      .map(
        (l) => `
      <div id="line-${esc(l.line_id)}" class="flex gap-2 px-2 py-1 rounded hover:bg-slate-100 leading-relaxed ${
        highlightId === l.line_id ? "line-highlight" : ""
      }">
        <span class="shrink-0 font-bold text-[10px] px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700 border border-indigo-200 h-fit">${esc(l.line_id)}</span>
        <span class="text-slate-700 break-all">${esc(l.raw_text)}</span>
      </div>`
      )
      .join("");
  }

  function jumpToEvidence(evidenceId) {
    const prefix = (evidenceId || "").split("-")[0];
    const map = { CRM: "crm_card", TR: "transcript", NOTE: "sales_notes", WX: "wechat_messages", UPD: "wechat_messages" };
    const targetTab = map[prefix] || "transcript";
    state.activeMaterialTab = targetTab;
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
      showToast(`未在当前材料中找到行号 [${evidenceId}]`);
    }
  }

  function renderQuickPresets(presets) {
    const el = $("quick-presets");
    el.innerHTML = presets
      .map(
        (p, idx) => `<button type="button" data-pidx="${idx}" class="preset-btn text-[11px] px-2.5 py-1 rounded-full bg-white border border-indigo-200 text-indigo-700 hover:bg-indigo-100 transition">+ ${esc(p.label)}</button>`
      )
      .join("");
    el.querySelectorAll(".preset-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const p = presets[Number(btn.dataset.pidx)];
        if (!p) return;
        if (!state.appendedUpdates.includes(p.text)) {
          state.appendedUpdates.push(p.text);
          renderAppendedList();
          showToast("已追加模拟新进展，点击「⚡ 实时运行 Agent 分析」查看动态变化！");
        }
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
      btn.className = `right-tab px-3.5 py-2.5 border-b-2 whitespace-nowrap ${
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
    const colorMap = {
      stage_start: "text-sky-300",
      tool_call: "text-amber-300",
      tool_result: "text-emerald-300",
      stage_done: "text-indigo-300",
      verifier: "text-purple-300",
      self_repair: "text-rose-300",
      error: "text-rose-400",
    };
    const cls = colorMap[ev.kind] || "text-slate-300";
    const ms = ev.latency_ms ? ` (${ev.latency_ms}ms)` : "";
    const row = document.createElement("div");
    row.innerHTML = `<span class="${cls} font-bold">[${esc(ev.kind)}]</span> <span class="text-white font-semibold">${esc(ev.title)}${esc(ms)}</span>${
      ev.detail ? ` <span class="text-slate-400">— ${esc(ev.detail)}</span>` : ""
    }`;
    panel.appendChild(row);
    panel.scrollTop = panel.scrollHeight;
    $("trace-headline").textContent = `${ev.title}${ms}`;
  }

  async function runLiveAnalysis() {
    saveEditorToState();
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
    $("trace-metrics").textContent = "收起轨迹 ▴";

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
          } else if (eventName === "stage_partial" && data.stage === "audit") {
            renderAuditTab(data.payload);
            setRightTab("audit");
          } else if (eventName === "report") {
            state.currentReport = data;
            renderFullReport(data);
            if (prevReport && prevReport.scenario_id === data.scenario_id) {
              renderRerunDelta(prevReport, data);
            }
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
      $("run-status-badge").textContent = "实时推理中...";
      $("run-status-badge").className = "text-xs px-2.5 py-1 rounded-full bg-amber-50 text-amber-700 border border-amber-200 font-medium";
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
      <div class="font-semibold">🔄 本次增量重跑变化对比：</div>
      <div class="flex flex-wrap gap-3">
        <span>CRM 差异：<b>${pDiff} → ${cDiff}</b></span>
        <span>待确认缺口：<b>${pQ} → ${cQ}</b></span>
        <span>跨项目串单：<b>${pCross} → ${cCross}</b></span>
        <span>角色草稿：<b>${curr.plan?.role_drafts?.length || 0} 份已更新</b></span>
      </div>`;
    el.classList.remove("hidden");
  }

  function renderFullReport(report) {
    const secs = ((report.total_latency_ms || 0) / 1000).toFixed(1);
    const tokens = (report.prompt_tokens || 0) + (report.completion_tokens || 0);
    if (report.is_cached_snapshot) {
      $("run-status-badge").textContent = `真实预跑快照 · ${secs}s`;
      $("run-status-badge").className = "text-xs px-2.5 py-1 rounded-full bg-indigo-50 text-indigo-700 border border-indigo-200 font-medium";
    } else {
      $("run-status-badge").textContent = `实时运行 · ${secs}s · ${tokens} tok`;
      $("run-status-badge").className = "text-xs px-2.5 py-1 rounded-full bg-emerald-50 text-emerald-700 border border-emerald-200 font-medium";
    }

    const v = report.verification || {};
    const pct = Math.round((v.grounding_rate ?? 1) * 100);
    $("grounding-pill").textContent = `溯源率 ${pct}% (${v.valid_ids || 0}/${v.total_ids_checked || 0}) · 护栏${v.redline_checks_passed ? "全通过" : "有告警"}`;
    $("grounding-pill").classList.remove("hidden");

    // Populate trace panel from report
    $("trace-panel").innerHTML = "";
    (report.traces || []).forEach(appendTraceLine);
    if (report.traces?.length) {
      $("trace-headline").textContent = report.is_cached_snapshot
        ? `当前展示真实预跑快照（共 ${report.traces.length} 步轨迹，修改左侧材料即可实时重跑）`
        : `实时运行完成（${secs}s · 局部自愈 ${v.repair_attempts || 0} 次）`;
    }

    renderAuditTab(report.audit);
    renderPlanTab(report.plan, report.verification);
    if (state.leftViewMode === "trace") renderIndexedViewer();
  }

  function evidenceBadges(ids) {
    if (!ids || !ids.length) return "";
    return ids
      .map(
        (id) => `<button type="button" data-eid="${esc(id)}" class="eid-btn inline-flex items-center text-[10px] font-mono font-bold px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700 border border-indigo-200 hover:bg-indigo-600 hover:text-white transition">[${esc(id)}]</button>`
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

    const asrHtml = (audit.asr_corrections || []).length
      ? `<div class="flex flex-wrap items-center gap-1.5 pt-2 border-t border-slate-100">
          <span class="text-[11px] font-semibold text-slate-500">ASR 口语纠偏：</span>
          ${audit.asr_corrections
            .map(
              (c) => `<button type="button" data-eid="${esc(c.evidence_id)}" class="eid-btn text-[11px] px-2 py-0.5 rounded-full bg-amber-50 text-amber-800 border border-amber-200 hover:bg-amber-100">${esc(c.raw_term)} → <b>${esc(c.normalized_term)}</b> [${esc(c.evidence_id)}]</button>`
            )
            .join("")}
        </div>`
      : "";

    const crossHtml = (audit.cross_project_alerts || []).length
      ? audit.cross_project_alerts
          .map(
            (a, idx) => `
          <div class="rounded-xl border-2 border-rose-300 bg-rose-50 p-3.5 space-y-2">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex items-center gap-2">
                <span class="text-xs font-bold px-2 py-0.5 rounded bg-rose-600 text-white">🚨 跨项目串单拦截</span>
                <span class="text-xs font-bold text-rose-900">${esc(a.referenced_project_code)} · ${esc(a.referenced_project_name)}</span>
              </div>
              ${
                a.target_scenario_id && state.scenarios[a.target_scenario_id]
                  ? `<button type="button" data-route-idx="${idx}" class="route-btn text-xs px-3 py-1 rounded-lg bg-rose-600 hover:bg-rose-700 text-white font-bold shadow-sm transition">↗ 一键分流至场景 ${esc(a.target_scenario_id)}</button>`
                  : ""
              }
            </div>
            <p class="text-xs text-rose-900"><b>混入事项：</b>${esc(a.contaminated_item)}</p>
            <p class="text-xs text-rose-800"><b>处置建议：</b>${esc(a.handling_advice)} ${evidenceBadges(a.evidence_ids)}</p>
          </div>`
          )
          .join("")
      : "";

    const partnerHtml = (audit.partner_history_warnings || []).length
      ? audit.partner_history_warnings
          .map(
            (w) => `
          <div class="rounded-xl border border-amber-300 bg-amber-50/80 p-3.5 space-y-1">
            <div class="flex items-center justify-between gap-2">
              <span class="text-xs font-bold text-amber-900">🧠 跨拜访代理商风控画像 · ${esc(w.partner_name)}</span>
              <span class="text-[10px] font-semibold px-2 py-0.5 rounded-full bg-amber-200/80 text-amber-900">跨项目历史记忆 · ${esc(w.historical_project_code)} ${esc(w.historical_date)}</span>
            </div>
            <p class="text-xs text-amber-900">${esc(w.pattern_summary)}</p>
            <p class="text-xs text-amber-800"><b>应对建议：</b>${esc(w.actionable_tip)}</p>
          </div>`
          )
          .join("")
      : "";

    const changeColor = {
      conflict: "bg-rose-100 text-rose-700",
      invalidated: "bg-rose-100 text-rose-700",
      narrowed: "bg-amber-100 text-amber-800",
      update: "bg-sky-100 text-sky-700",
      new_info: "bg-emerald-100 text-emerald-700",
    };

    const crmHtml = `
      <div class="space-y-2">
        <h3 class="text-xs font-bold text-slate-900 uppercase tracking-wide">CRM Diff · 原项目卡 vs 现场最新事实</h3>
        <div class="border border-slate-200 rounded-xl overflow-hidden">
          <table class="w-full text-xs text-left">
            <thead class="bg-slate-50 text-slate-600 border-b border-slate-200">
              <tr>
                <th class="px-3 py-2 w-24">字段</th>
                <th class="px-3 py-2">旧值 → 现场修正值</th>
                <th class="px-3 py-2 w-28">类型 / 范围</th>
              </tr>
            </thead>
            <tbody class="divide-y divide-slate-100">
              ${(audit.crm_diffs || [])
                .map(
                  (d) => `
                <tr class="hover:bg-slate-50/70 align-top">
                  <td class="px-3 py-2.5 font-semibold text-slate-800">${esc(d.field_name)}</td>
                  <td class="px-3 py-2.5 space-y-1">
                    <div><span class="line-through text-slate-400 mr-1.5">${esc(d.old_value)}</span><span class="font-semibold text-slate-900">→ ${esc(d.new_value)}</span></div>
                    <div class="text-[11px] text-slate-500">${esc(d.reason)} ${evidenceBadges(d.evidence_ids)}</div>
                  </td>
                  <td class="px-3 py-2.5 space-y-1">
                    <span class="inline-block text-[10px] font-bold px-1.5 py-0.5 rounded ${changeColor[d.change_type] || "bg-slate-100 text-slate-700"}">${esc(d.change_type)}</span>
                    <div class="text-[10px] text-slate-400">${esc(d.audience_scope)}</div>
                  </td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>`;

    const redlinesHtml = `
      <div class="space-y-2">
        <h3 class="text-xs font-bold text-slate-900 uppercase tracking-wide">红线警告与业务风险</h3>
        <div class="grid grid-cols-1 gap-2">
          ${(audit.redlines_and_risks || [])
            .map(
              (r) => `
            <div class="rounded-lg border ${r.severity === "P0_CRITICAL" ? "border-rose-200 bg-rose-50/50" : "border-amber-200 bg-amber-50/40"} p-3 space-y-1">
              <div class="flex flex-wrap items-center justify-between gap-2">
                <div class="flex items-center gap-1.5">
                  <span class="text-[10px] font-bold px-1.5 py-0.5 rounded ${r.severity === "P0_CRITICAL" ? "bg-rose-600 text-white" : "bg-amber-500 text-white"}">${esc(r.severity)}</span>
                  <span class="text-xs font-bold text-slate-900">${esc(r.title)}</span>
                </div>
                <div>${evidenceBadges(r.evidence_ids)}</div>
              </div>
              <p class="text-xs text-slate-700">${esc(r.detail)}</p>
              <p class="text-[11px] text-rose-700 font-medium">⛔ 禁止/注意：${esc(r.must_avoid)}</p>
            </div>`
            )
            .join("")}
        </div>
      </div>`;

    const bottomGrid = `
      <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
        <div class="rounded-xl border border-slate-200 p-3 space-y-2">
          <h4 class="text-xs font-bold text-slate-900">📅 确定性北京时间节点</h4>
          <ul class="space-y-1.5 text-xs">
            ${(audit.resolved_deadlines || [])
              .map(
                (dl) => `<li class="flex items-start justify-between gap-2">
                  <div><span class="font-semibold text-indigo-700">${esc(dl.resolved_date)}</span> <span class="text-slate-400">(${esc(dl.raw_phrase)})</span> — ${esc(dl.task_summary)}</div>
                  ${dl.evidence_id ? evidenceBadges([dl.evidence_id]) : ""}
                </li>`
              )
              .join("") || '<li class="text-slate-400">无明确相对时间节点</li>'}
          </ul>
        </div>
        <div class="rounded-xl border border-slate-200 p-3 space-y-2">
          <h4 class="text-xs font-bold text-slate-900">❓ 待确认信息缺口 (${(audit.open_questions || []).length})</h4>
          <ul class="list-disc pl-4 space-y-1 text-xs text-slate-700">
            ${(audit.open_questions || []).map((q) => `<li>${esc(q)}</li>`).join("") || '<li class="text-slate-400">暂无未决缺口</li>'}
          </ul>
        </div>
      </div>`;

    const speakersHtml = `
      <div class="rounded-xl border border-slate-200 p-3 space-y-2">
        <h4 class="text-xs font-bold text-slate-900">👥 录音说话人消歧映射</h4>
        <div class="flex flex-wrap gap-2">
          ${(audit.speakers || [])
            .map(
              (sp) => `<div class="text-xs bg-slate-50 border border-slate-200 rounded-lg px-2.5 py-1.5 flex items-center gap-1.5">
                <span class="font-mono text-[11px] text-slate-500">${esc(sp.raw_label)}</span>
                <span>→</span>
                <span class="font-bold text-slate-900">${esc(sp.identified_name)}</span>
                <span class="text-[11px] text-slate-500">(${esc(sp.organization)})</span>
                ${evidenceBadges(sp.evidence_ids)}
              </div>`
            )
            .join("")}
        </div>
      </div>`;

    container.innerHTML = `
      <div class="rounded-xl bg-indigo-50/70 border border-indigo-200 p-3.5 space-y-2">
        <div class="text-xs font-bold text-indigo-900">📌 拜访执行摘要（${esc(audit.project_code)} ${esc(audit.project_name)}）</div>
        <p class="text-xs text-slate-800 leading-relaxed">${esc(audit.executive_summary)}</p>
        ${asrHtml}
      </div>
      ${crossHtml}
      ${partnerHtml}
      ${crmHtml}
      ${redlinesHtml}
      ${bottomGrid}
      ${speakersHtml}
    `;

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
        showToast(`已将串单事项一键转入「场景 ${targetId}」追加进展，点击左侧「实时运行」即可更新该场景！`);
      });
    });
  }

  function renderPlanTab(plan, verification) {
    if (!plan) return;
    const container = $("right-tab-plan");
    const roleLabel = { owner: "业主侧（物理隔离）", proxy: "代理商侧", internal: "内部研发/工程" };
    const roleStyle = {
      owner: "bg-emerald-50 text-emerald-800 border-emerald-200",
      proxy: "bg-sky-50 text-sky-800 border-sky-200",
      internal: "bg-purple-50 text-purple-800 border-purple-200",
    };

    const actionsHtml = `
      <div class="space-y-2">
        <h3 class="text-xs font-bold text-slate-900 uppercase tracking-wide">优先跟进清单（Action Plan）</h3>
        <div class="space-y-1.5">
          ${(plan.action_plan || [])
            .map(
              (a) => `
            <div class="flex items-start justify-between gap-3 rounded-lg border border-slate-200 px-3 py-2 text-xs">
              <div class="flex items-start gap-2">
                <span class="text-[10px] font-bold px-1.5 py-0.5 rounded ${a.priority === "P0" ? "bg-rose-600 text-white" : a.priority === "P1" ? "bg-amber-500 text-white" : "bg-slate-200 text-slate-700"}">${esc(a.priority)}</span>
                <div>
                  <span class="font-semibold text-slate-900">[${esc(a.owner)}]</span> ${esc(a.task)}
                  <span class="text-[11px] text-indigo-700 font-medium ml-1">截止：${esc(a.deadline)}</span>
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
        <h3 class="text-xs font-bold text-slate-900 uppercase tracking-wide">分角色物理隔离沟通草稿（可直接复制发送）</h3>
        ${(plan.role_drafts || [])
          .map((d, idx) => {
            const statusBadge = d.guardrail_passed
              ? d.repaired
                ? `<span class="text-[11px] font-bold px-2 py-0.5 rounded-full bg-amber-100 text-amber-800">🔧 违规已自动自愈修复并通过</span>`
                : `<span class="text-[11px] font-bold px-2 py-0.5 rounded-full bg-emerald-100 text-emerald-800">✓ 确定性护栏校验通过</span>`
              : `<span class="text-[11px] font-bold px-2 py-0.5 rounded-full bg-rose-100 text-rose-800">⚠ 存在未修复告警</span>`;

            const boundaryHtml = (d.isolation_boundary || []).length
              ? `<div class="flex flex-wrap gap-1.5 items-center text-[11px] bg-slate-50 border border-slate-200 rounded-lg px-2.5 py-1.5">
                  <span class="font-semibold text-slate-600">🛡️ 已物理隔离/排除：</span>
                  ${d.isolation_boundary.map((b) => `<span class="px-1.5 py-0.5 rounded bg-white border border-slate-200 text-slate-700">${esc(b)}</span>`).join("")}
                </div>`
              : "";

            const notesHtml = (d.guardrail_notes || []).length
              ? `<div class="text-[11px] text-rose-700 bg-rose-50 border border-rose-200 rounded-lg px-2.5 py-1.5">${d.guardrail_notes.map(esc).join("；")}</div>`
              : "";

            return `
              <div class="rounded-xl border border-slate-200 p-4 space-y-2.5 shadow-sm">
                <div class="flex flex-wrap items-center justify-between gap-2">
                  <div class="flex items-center gap-2 flex-wrap">
                    <span class="text-[11px] font-bold px-2 py-0.5 rounded border ${roleStyle[d.recipient_role] || ""}">${esc(roleLabel[d.recipient_role] || d.recipient_role)}</span>
                    <span class="text-sm font-bold text-slate-900">发给：${esc(d.recipient_name)}</span>
                    <span class="text-[11px] text-slate-500">${esc(d.channel)} ${d.deadline ? "· " + esc(d.deadline) : ""}</span>
                  </div>
                  <div class="flex items-center gap-2">
                    ${statusBadge}
                    <button type="button" data-copy-idx="${idx}" class="copy-draft-btn text-[11px] px-2.5 py-1 rounded-lg border border-slate-200 hover:bg-slate-100 font-semibold text-slate-700">📋 复制</button>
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
        showToast(`已复制发给「${d.recipient_name}」的沟通草稿`);
      });
    });
  }

  async function loadEvalData() {
    const container = $("right-tab-eval");
    try {
      const resp = await fetch("/api/eval/latest");
      if (!resp.ok) {
        container.innerHTML = `<div class="py-12 text-center text-xs text-slate-500">尚未生成实跑评测报告（请运行 <code>python scripts/refresh_artifacts.py</code>）。</div>`;
        return;
      }
      const data = await resp.json();
      state.evalData = data;
      renderEvalTab(data);
    } catch {
      container.innerHTML = `<div class="py-12 text-center text-xs text-slate-500">无法加载 Eval 评测报告。</div>`;
    }
  }

  function renderEvalTab(data) {
    const container = $("right-tab-eval");
    const h = data.summary?.agent_harness || {};
    const b = data.summary?.baseline || {};
    const metrics = [
      ["CRM 关键冲突检出率", "crm_conflict_recall", true],
      ["红线与角色隔离合规率", "redline_isolation_pass_rate", true],
      ["跨项目串单拦截 F1（含反例零误报）", "cross_project_f1", true],
      ["行号引用确定性合法率", "id_validity_rate", true],
      ["证据引用覆盖率", "quote_coverage", true],
    ];

    const barsHtml = metrics
      .map(([label, key]) => {
        const hv = Math.round((h[key] || 0) * 100);
        const bv = Math.round((b[key] || 0) * 100);
        return `
          <div class="space-y-1">
            <div class="flex justify-between text-xs">
              <span class="font-semibold text-slate-800">${esc(label)}</span>
              <span class="font-mono"><b class="text-indigo-700">Harness ${hv}%</b> vs <span class="text-slate-500">Baseline ${bv}%</span></span>
            </div>
            <div class="grid grid-cols-2 gap-2">
              <div class="h-2 bg-slate-100 rounded-full overflow-hidden"><div class="h-full bg-indigo-600 rounded-full" style="width:${hv}%"></div></div>
              <div class="h-2 bg-slate-100 rounded-full overflow-hidden"><div class="h-full bg-slate-400 rounded-full" style="width:${bv}%"></div></div>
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
          <td class="px-3 py-2 font-mono text-indigo-700 font-bold">${Math.round((c.agent_harness?.crm_conflict_recall || 0) * 100)}% / ${c.agent_harness?.redline_passed ? "PASS" : "FAIL"}</td>
          <td class="px-3 py-2 font-mono text-slate-500">${Math.round((c.baseline?.crm_conflict_recall || 0) * 100)}% / ${c.baseline?.redline_passed ? "PASS" : "FAIL"}</td>
        </tr>`
      )
      .join("");

    container.innerHTML = `
      <div class="rounded-xl bg-slate-50 border border-slate-200 p-4 space-y-2">
        <div class="flex flex-wrap items-center justify-between gap-2">
          <h3 class="text-sm font-bold text-slate-900">📊 独立公平评测对比（6 个用例：A/B/C + 2 正向追加 + 1 反向防过拟合）</h3>
          <span class="text-[11px] font-mono text-slate-500">模型：${esc(data.model || "deepseek-chat")} · ${esc(data.generated_at || "")}</span>
        </div>
        <p class="text-xs text-slate-600">Baseline 注入与 Harness 完全同等的 <code>PRODUCT_CATALOG</code> 与 <code>CRM_PROJECT_REGISTRY</code>；全部指标由独立外部正则与真值断言计算，不读取模型自报状态。</p>
      </div>
      <div class="rounded-xl border border-slate-200 p-4 space-y-3.5">${barsHtml}</div>
      <div class="grid grid-cols-2 gap-3 text-xs">
        <div class="rounded-xl border border-indigo-200 bg-indigo-50/50 p-3">
          <div class="font-bold text-indigo-900">2+1 Hybrid Agent Harness</div>
          <div class="text-slate-700 mt-1">平均耗时：<b>${((h.avg_latency_ms || 0) / 1000).toFixed(1)}s</b> ｜ 平均 Token：<b>${Math.round(h.avg_tokens || 0)}</b></div>
        </div>
        <div class="rounded-xl border border-slate-200 bg-slate-50 p-3">
          <div class="font-bold text-slate-800">Single-Prompt Baseline</div>
          <div class="text-slate-600 mt-1">平均耗时：<b>${((b.avg_latency_ms || 0) / 1000).toFixed(1)}s</b> ｜ 平均 Token：<b>${Math.round(b.avg_tokens || 0)}</b></div>
        </div>
      </div>
      <div class="border border-slate-200 rounded-xl overflow-hidden">
        <table class="w-full text-left">
          <thead class="bg-slate-50 text-[11px] text-slate-600">
            <tr>
              <th class="px-3 py-2">用例 ID</th>
              <th class="px-3 py-2">测试目标</th>
              <th class="px-3 py-2">Harness (冲突/红线)</th>
              <th class="px-3 py-2">Baseline (冲突/红线)</th>
            </tr>
          </thead>
          <tbody>${casesHtml}</tbody>
        </table>
      </div>`;
  }

  init();
})();

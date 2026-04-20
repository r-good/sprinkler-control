/* Pi Sprinkler — frontend application
   Vanilla JS, no build step, no dependencies.
   Talks to the Flask REST API via fetch().
*/
(function () {
  "use strict";

  // ─── Config ──────────────────────────────────────────────────────────────
  const POLL_MS = 15000; // active zone poll interval
  const DEFAULT_LIMIT = 20; // history page size

  // ─── State ───────────────────────────────────────────────────────────────
  const S = {
    tab: "zones",
    zones: [],
    programs: [],
    activeZone: null, // {zone_id, zone_name, elapsed_s, remaining_s}
    activeProgram: null, // {program_id, program_name, step, total_steps, zone_id, zone_name, elapsed_s, remaining_s}
    runs: [],
    runsTotal: 0,
    runsOffset: 0,
    _countdownAt: null, // Date.now() when active state was last fetched
    _expandedZone: null, // zone_id whose run-form is open
  };

  // Zone list being built in the create/edit program modal
  let _modalZones = []; // [{zone_id, duration_m}, ...]

  let pollTimer = null;
  let countdownInt = null;

  // ─── API helpers ─────────────────────────────────────────────────────────
  const api = {
    async _fetch(method, path, body) {
      const opts = { method, headers: {} };
      if (body !== undefined) {
        opts.headers["Content-Type"] = "application/json";
        opts.body = JSON.stringify(body);
      }
      const r = await fetch(path, opts);
      if (r.status === 204) return { data: null, error: null };
      return r.json();
    },
    get: (p) => api._fetch("GET", p),
    post: (p, b) => api._fetch("POST", p, b),
    put: (p, b) => api._fetch("PUT", p, b),
    patch: (p, b = {}) => api._fetch("PATCH", p, b),
    delete: (p) => api._fetch("DELETE", p),
  };

  // ─── Toast ───────────────────────────────────────────────────────────────
  function toast(msg, type = "ok") {
    const rack = document.getElementById("toast-rack");
    const el = document.createElement("div");
    el.className = `toast${type === "error" ? " toast-error" : type === "warn" ? " toast-warn" : ""}`;
    el.textContent = msg;
    rack.appendChild(el);
    setTimeout(() => {
      el.classList.add("removing");
      el.addEventListener("animationend", () => el.remove());
    }, 3200);
  }

  // ─── Modal ────────────────────────────────────────────────────────────────
  function openModal(html) {
    document.getElementById("modal-content").innerHTML = html;
    document.getElementById("modal-overlay").classList.remove("hidden");
    document.getElementById("modal-box").scrollTop = 0;
  }

  function closeModal() {
    document.getElementById("modal-overlay").classList.add("hidden");
    document.getElementById("modal-content").innerHTML = "";
    _modalZones = [];
  }

  // ─── Formatters ──────────────────────────────────────────────────────────
  function fmtSecs(totalSecs) {
    if (totalSecs == null) return "—";
    const m = Math.floor(Math.abs(totalSecs) / 60);
    const s = Math.abs(totalSecs) % 60;
    return `${m}:${String(s).padStart(2, "0")}`;
  }

  function fmtDuration(secs) {
    if (secs == null) return "—";
    if (secs < 60) return `${secs}s`;
    const m = Math.floor(secs / 60);
    const s = secs % 60;
    return s ? `${m}m ${s}s` : `${m} min`;
  }

  function fmtRelative(isoStr) {
    if (!isoStr) return "—";
    const diff = Math.floor(
      (Date.now() - new Date(isoStr.replace("Z", "") + "Z").getTime()) / 1000,
    );
    if (diff < 5) return "just now";
    if (diff < 60) return `${diff}s ago`;
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
    return new Date(isoStr).toLocaleDateString();
  }

  function fmtDatetime(isoStr) {
    if (!isoStr) return "—";
    const d = new Date(isoStr.replace("Z", "") + "Z");
    return d.toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
    });
  }

  function fmtCron(expr) {
    if (!expr) return expr;
    const parts = expr.trim().split(/\s+/);
    if (parts.length !== 5) return expr;
    const [min, hr, , , dow] = parts;
    const time = () => {
      const h = parseInt(hr, 10);
      const m = parseInt(min, 10);
      const suffix = h >= 12 ? "PM" : "AM";
      const h12 = h % 12 || 12;
      return m
        ? `${h12}:${String(m).padStart(2, "0")} ${suffix}`
        : `${h12} ${suffix}`;
    };
    if (dow === "*" && min !== "*" && hr !== "*") return `Daily at ${time()}`;
    if (dow === "1-5") return `Weekdays at ${time()}`;
    if (dow === "1,3,5") return `Mon/Wed/Fri at ${time()}`;
    if (dow === "2,4,6") return `Tue/Thu/Sat at ${time()}`;
    if (dow === "0,6" || dow === "6,0") return `Weekends at ${time()}`;
    if (min.startsWith("*/")) return `Every ${min.slice(2)} min`;
    return expr;
  }

  function zoneName(zoneId) {
    const z = S.zones.find((z) => z.id === zoneId);
    return z ? z.name : `Zone ${zoneId}`;
  }

  // ─── Active zone/program polling ─────────────────────────────────────────
  async function fetchActive() {
    const [zoneRes, progRes] = await Promise.all([
      api.get("/api/zones/active"),
      api.get("/api/programs/active"),
    ]);
    if (!zoneRes.error) S.activeZone = zoneRes.data;
    if (!progRes.error) S.activeProgram = progRes.data;
    S._countdownAt = Date.now();
    renderHeader();
    if (S.tab === "zones") renderZonesTab();
  }

  function startPolling() {
    if (pollTimer) return;
    pollTimer = setInterval(fetchActive, POLL_MS);

    countdownInt = setInterval(() => {
      // Choose active source: program run takes priority, else manual zone
      const active = S.activeProgram || S.activeZone;
      if (!active) return;
      const elapsed = Math.floor((Date.now() - S._countdownAt) / 1000);
      const remaining = Math.max(0, active.remaining_s - elapsed);
      const total = active.elapsed_s + active.remaining_s;

      // Header timer + progress bar
      const timerEl = document.getElementById("hdr-timer");
      const progressEl = document.getElementById("run-progress-bar");
      if (timerEl) timerEl.textContent = fmtSecs(remaining);
      if (progressEl && total > 0) {
        const pct = Math.min(100, ((total - remaining) / total) * 100);
        progressEl.style.width = `${pct}%`;
      }

      // Zone card inline timer (when zone tab is showing)
      const zoneId = active.zone_id;
      const cardTimerEl = document.getElementById(`ztimer-${zoneId}`);
      if (cardTimerEl) cardTimerEl.textContent = fmtSecs(remaining);
      const cardFillEl = document.getElementById(`zprog-${zoneId}`);
      if (cardFillEl && total > 0) {
        const pct = Math.min(100, ((total - remaining) / total) * 100);
        cardFillEl.style.width = `${pct}%`;
      }
    }, 1000);
  }

  function stopPolling() {
    clearInterval(pollTimer);
    clearInterval(countdownInt);
    pollTimer = countdownInt = null;
  }

  // ─── Header render ────────────────────────────────────────────────────────
  function renderHeader() {
    const banner = document.getElementById("active-banner");
    const progress = document.getElementById("run-progress-bar");
    if (!banner) return;

    if (S.activeProgram) {
      const ap = S.activeProgram;
      const total = ap.elapsed_s + ap.remaining_s;
      const pct = total > 0 ? Math.min(100, (ap.elapsed_s / total) * 100) : 0;
      progress.style.width = `${pct}%`;
      banner.innerHTML = `
        <div class="banner-active">
          <div class="pulse-dot"></div>
          <span class="banner-zone-name">${esc(ap.program_name)}</span>
          <span class="banner-step">Zone ${ap.step + 1}/${ap.total_steps}</span>
          <span class="banner-timer" id="hdr-timer">${fmtSecs(ap.remaining_s)}</span>
        </div>`;
      return;
    }

    if (S.activeZone) {
      const az = S.activeZone;
      const total = az.elapsed_s + az.remaining_s;
      const pct = total > 0 ? Math.min(100, (az.elapsed_s / total) * 100) : 0;
      progress.style.width = `${pct}%`;
      banner.innerHTML = `
        <div class="banner-active">
          <div class="pulse-dot"></div>
          <span class="banner-zone-name">${esc(az.zone_name)}</span>
          <span class="banner-timer" id="hdr-timer">${fmtSecs(az.remaining_s)}</span>
        </div>`;
      return;
    }

    banner.innerHTML = `
      <div class="banner-idle">
        <span class="dot"></span>
        <span>Idle</span>
      </div>`;
    progress.style.width = "0%";
  }

  // ─── Zones tab ────────────────────────────────────────────────────────────
  function renderZonesTab() {
    const main = document.getElementById("main-content");
    if (S.tab !== "zones") return;

    if (!S.zones.length) {
      main.innerHTML = `
        <div class="empty-state">
          <div class="empty-state-icon">💧</div>
          <p>No zones configured.<br>Add zones via <code>config.py</code> and re-seed the database.</p>
        </div>`;
      return;
    }

    const cards = S.zones.map((z) => zoneCard(z)).join("");
    main.innerHTML = `
      <div class="section-header">
        <span class="section-title">${S.zones.length} Zone${S.zones.length !== 1 ? "s" : ""}</span>
      </div>
      <div class="zone-grid">${cards}</div>`;
  }

  function zoneCard(zone) {
    const activeState = S.activeProgram || S.activeZone;
    const isActive = activeState && activeState.zone_id === zone.id;
    const isBusy = !!activeState && !isActive;
    const isDisabled = !zone.enabled;
    const isExpanded = S._expandedZone === zone.id;

    let badgeHtml;
    if (isActive) {
      badgeHtml = `<span class="badge badge-active">● Running</span>`;
    } else if (isDisabled) {
      badgeHtml = `<span class="badge badge-disabled">Disabled</span>`;
    } else {
      badgeHtml = `<span class="badge badge-idle">Idle</span>`;
    }

    let activeInfoHtml = "";
    if (isActive && activeState) {
      const total = activeState.elapsed_s + activeState.remaining_s;
      const pct =
        total > 0 ? Math.min(100, (activeState.elapsed_s / total) * 100) : 0;
      activeInfoHtml = `
        <div class="zone-progress-track">
          <div class="zone-progress-fill" id="zprog-${zone.id}" style="width:${pct}%"></div>
        </div>
        <div class="zone-active-info">
          <div>
            <div class="zone-timer-display" id="ztimer-${zone.id}">${fmtSecs(activeState.remaining_s)}</div>
            <div class="zone-timer-label">remaining</div>
          </div>
          <div style="margin-left:auto; text-align:right;">
            <div class="zone-timer-display text-muted" style="font-size:13px">${fmtSecs(activeState.elapsed_s)}</div>
            <div class="zone-timer-label">elapsed</div>
          </div>
        </div>`;
    }

    let actionsHtml;
    if (isActive) {
      const stopLabel = S.activeProgram ? "■ Stop Program" : "■ Stop Zone";
      actionsHtml = `
        <div class="zone-actions">
          <button class="btn btn-stop btn-sm" data-action="deactivate" data-zone="${zone.id}">
            ${stopLabel}
          </button>
        </div>`;
    } else {
      const runDisabled = isBusy || isDisabled ? "disabled" : "";
      const runTitle = isBusy
        ? "A zone is already running"
        : isDisabled
          ? "Zone is disabled"
          : "";
      actionsHtml = `
        <div class="zone-actions">
          <button class="btn btn-primary btn-sm"
                  data-action="${isExpanded ? "collapse" : "expand"}"
                  data-zone="${zone.id}"
                  ${runDisabled} title="${runTitle}">
            ${isExpanded ? "✕ Cancel" : "▶ Run Zone"}
          </button>
        </div>`;
    }

    const runFormHtml = isExpanded ? buildRunForm(zone) : "";

    return `
      <div class="zone-card${isActive ? " is-active" : ""}${isDisabled ? " is-disabled" : ""}"
           data-zone-id="${zone.id}">
        <div class="zone-card-body">
          <div class="zone-card-top">
            <div>
              <div class="zone-name">${esc(zone.name)}</div>
              <div class="zone-meta">GPIO&nbsp;${zone.pin} · max&nbsp;${fmtDuration(zone.max_duration_s)}</div>
            </div>
            ${badgeHtml}
          </div>
          ${activeInfoHtml}
          ${actionsHtml}
        </div>
        ${runFormHtml}
      </div>`;
  }

  function buildRunForm(zone) {
    const maxMin = Math.floor(zone.max_duration_s / 60);
    const defMin = Math.min(10, maxMin);
    return `
      <div class="run-form">
        <label class="run-form-label">Duration</label>
        <div class="duration-row">
          <input type="range" id="dur-slider-${zone.id}"
                 min="1" max="${maxMin}" value="${defMin}"
                 data-action="dur-change" data-zone="${zone.id}" />
          <span class="duration-display" id="dur-display-${zone.id}">${defMin}&nbsp;min</span>
        </div>
        <div class="run-form-actions">
          <button class="btn btn-primary btn-sm w-full"
                  data-action="start-zone" data-zone="${zone.id}">Start</button>
        </div>
      </div>`;
  }

  // ─── Programs tab ─────────────────────────────────────────────────────────
  function renderProgramsTab() {
    const main = document.getElementById("main-content");
    if (S.tab !== "programs") return;

    const items = S.programs.map((p) => programRow(p)).join("");
    main.innerHTML = `
      <div class="section-header">
        <span class="section-title">${S.programs.length} Program${S.programs.length !== 1 ? "s" : ""}</span>
        <button class="btn btn-primary btn-sm" data-action="open-create-program">+ New Program</button>
      </div>
      ${
        S.programs.length
          ? `<div class="schedule-list">${items}</div>`
          : `<div class="empty-state">
             <div class="empty-state-icon">🗓</div>
             <p>No programs yet.<br>Create one to automate your zones.</p>
           </div>`
      }`;
  }

  function programRow(p) {
    const cronHuman = fmtCron(p.cron_expr);
    const nextRun = p.next_run_at ? fmtDatetime(p.next_run_at) : "—";
    const isRunning = S.activeProgram?.program_id === p.id;
    const isBusy = S.activeZone !== null || S.activeProgram !== null;

    // Build zone chain summary: "Front (5m) → Back (10m)"
    const chainParts = (p.zones || []).map((pz) => {
      const name = zoneName(pz.zone_id);
      return `${esc(name)}&nbsp;<span class="text-mono" style="font-size:11px">(${fmtDuration(pz.duration_s)})</span>`;
    });
    const chainHtml = chainParts.join(
      ' <span style="color:var(--text-dim)">→</span> ',
    );

    return `
      <div class="schedule-card${p.enabled ? "" : " is-disabled"}" data-prog-id="${p.id}">
        <div class="schedule-info">
          <div class="schedule-name">
            ${esc(p.name)}
            ${isRunning ? '<span class="badge badge-active" style="margin-left:8px;font-size:10px">● Running</span>' : ""}
          </div>
          <div class="schedule-detail" style="margin-top:6px;flex-wrap:wrap">
            ${chainHtml}
          </div>
          <div class="schedule-detail" style="margin-top:5px">
            <span class="schedule-cron">${esc(p.cron_expr)}</span>
            <span title="${esc(cronHuman)}">🕐 ${esc(cronHuman)}</span>
            <span>⏱ ${fmtDuration(p.total_duration_s)}</span>
            ${p.next_run_at ? `<span class="schedule-next">next: ${nextRun}</span>` : ""}
          </div>
        </div>
        <div class="schedule-controls">
${
  isRunning
    ? `<button class="btn btn-danger btn-sm" data-action="cancel-program" title="Stop program">■ Stop</button>`
    : `<button class="btn btn-primary btn-sm" data-action="run-program" data-prog="${p.id}" ${isBusy ? "disabled" : ""} title="Run now">▶ Run</button>`
}
          <label class="toggle" title="${p.enabled ? "Disable" : "Enable"} program">
            <input type="checkbox" ${p.enabled ? "checked" : ""}
                   data-action="toggle-program" data-prog="${p.id}" />
            <span class="toggle-track"></span>
          </label>
          <button class="btn btn-ghost btn-icon btn-sm"
                  data-action="edit-program" data-prog="${p.id}" title="Edit program">
            <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2">
              <path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/>
              <path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/>
            </svg>
          </button>
          <button class="btn btn-ghost btn-icon btn-sm"
                  data-action="delete-program" data-prog="${p.id}" title="Delete program">
            <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2">
              <polyline points="3 6 5 6 21 6"/>
              <path d="M19 6l-1 14H6L5 6"/>
              <path d="M10 11v6M14 11v6"/>
              <path d="M9 6V4h6v2"/>
            </svg>
          </button>
        </div>
      </div>`;
  }

  // ─── History tab ──────────────────────────────────────────────────────────
  function renderHistoryTab() {
    const main = document.getElementById("main-content");
    if (S.tab !== "history") return;

    if (!S.runs.length) {
      main.innerHTML = `
        <div class="empty-state">
          <div class="empty-state-icon">📋</div>
          <p>No runs recorded yet.<br>Activate a zone to see history here.</p>
        </div>`;
      return;
    }

    const rows = S.runs
      .map((r) => {
        return `
        <tr>
          <td>${esc(zoneName(r.zone_id))}</td>
          <td><span class="badge badge-${r.triggered_by === "manual" ? "manual" : "program"}">${r.triggered_by}</span></td>
          <td class="td-muted" title="${fmtDatetime(r.started_at)}">${fmtRelative(r.started_at)}</td>
          <td class="td-mono">${r.actual_duration_s != null ? fmtDuration(r.actual_duration_s) : "—"}</td>
          <td><span class="badge badge-${r.status}">${r.status}</span></td>
        </tr>`;
      })
      .join("");

    const start = S.runsOffset + 1;
    const end = Math.min(S.runsOffset + S.runs.length, S.runsTotal);

    main.innerHTML = `
      <div class="section-header">
        <span class="section-title">Run History</span>
      </div>
      <div class="history-table-wrap">
        <table>
          <thead>
            <tr><th>Zone</th><th>Triggered</th><th>Started</th><th>Duration</th><th>Status</th></tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
      <div class="history-pagination">
        <span class="history-count">${start}–${end} of ${S.runsTotal}</span>
        <div class="flex gap-8">
          <button class="btn btn-ghost btn-sm" data-action="history-prev"
                  ${S.runsOffset === 0 ? "disabled" : ""}>← Prev</button>
          <button class="btn btn-ghost btn-sm" data-action="history-next"
                  ${end >= S.runsTotal ? "disabled" : ""}>Next →</button>
        </div>
      </div>`;
  }

  // ─── Master render ────────────────────────────────────────────────────────
  function render() {
    renderHeader();
    if (S.tab === "zones") renderZonesTab();
    if (S.tab === "programs") renderProgramsTab();
    if (S.tab === "history") renderHistoryTab();
  }

  // ─── Data loading ─────────────────────────────────────────────────────────
  async function loadZones() {
    const res = await api.get("/api/zones");
    if (!res.error) S.zones = res.data;
  }

  async function loadPrograms() {
    const res = await api.get("/api/programs");
    if (!res.error) S.programs = res.data;
  }

  async function loadHistory(offset = 0) {
    const res = await api.get(
      `/api/runs?limit=${DEFAULT_LIMIT}&offset=${offset}`,
    );
    if (!res.error) {
      S.runs = res.data.runs;
      S.runsTotal = res.data.total;
      S.runsOffset = offset;
    }
  }

  // ─── Program modal ────────────────────────────────────────────────────────
  function detectPreset(cronExpr) {
    const parts = (cronExpr || "").trim().split(/\s+/);
    if (parts.length !== 5) return { preset: "custom", timeVal: "06:00" };
    const [min, hr, , , dow] = parts;
    const h = parseInt(hr, 10);
    const m = parseInt(min, 10);
    if (isNaN(h) || isNaN(m)) return { preset: "custom", timeVal: "06:00" };
    const timeVal =
      String(h).padStart(2, "0") + ":" + String(m).padStart(2, "0");
    if (dow === "*") return { preset: "daily", timeVal };
    if (dow === "1-5") return { preset: "weekdays", timeVal };
    if (dow === "1,3,5") return { preset: "mwf", timeVal };
    return { preset: "custom", timeVal };
  }

  function getModalCronExpr() {
    const preset = document.querySelector(".preset-btn.selected")?.dataset
      .preset;
    const timeVal = document.getElementById("sc-time")?.value || "06:00";
    const [hh, mm] = timeVal.split(":").map(Number);
    if (preset === "custom") {
      return (document.getElementById("sc-cron")?.value || "").trim();
    }
    const dowMap = { daily: "*", weekdays: "1-5", mwf: "1,3,5" };
    const dow = dowMap[preset] ?? "*";
    return mm + " " + hh + " * * " + dow;
  }

  // Build the zone-list section inside the modal
  function zoneBuilderHtml() {
    const zoneOpts = S.zones
      .filter((z) => z.enabled)
      .map((z) => `<option value="${z.id}">${esc(z.name)}</option>`)
      .join("");

    const steps = ["①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧"];
    const rows = _modalZones
      .map((mz, i) => {
        const opts = S.zones
          .filter((z) => z.enabled)
          .map(
            (z) =>
              `<option value="${z.id}"${z.id === mz.zone_id ? " selected" : ""}>${esc(z.name)}</option>`,
          )
          .join("");
        return `
        <div class="zone-builder-row">
          <span class="zone-step-num">${steps[i] || i + 1}</span>
          <select class="form-select" style="flex:1;padding:7px 10px"
                  data-action="zone-select" data-zone-idx="${i}">${opts}</select>
          <input type="number" class="form-input" style="width:70px;padding:7px 8px"
                 min="1" max="30" value="${mz.duration_m}"
                 data-action="zone-dur" data-zone-idx="${i}" />
          <span style="font-size:12px;color:var(--text-muted);margin-left:2px">min</span>
          <button type="button" class="btn btn-ghost btn-icon btn-sm"
                  data-action="remove-zone" data-zone-idx="${i}"
                  ${_modalZones.length <= 1 ? "disabled" : ""}
                  title="Remove zone">
            <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2.5">
              <line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>
            </svg>
          </button>
        </div>`;
      })
      .join("");

    const totalMins = _modalZones.reduce(
      (s, z) => s + (parseInt(z.duration_m) || 0),
      0,
    );

    return `
      <div class="zone-builder-rows">${rows}</div>
      <div class="zone-builder-footer">
        <button type="button" class="btn btn-ghost btn-sm" data-action="add-zone">+ Add Zone</button>
        <span class="zone-total">Total: ${totalMins} min</span>
      </div>`;
  }

  function programModalHtml(prog) {
    const isEdit = prog !== null;
    const title = isEdit ? "Edit Program" : "New Program";
    const submitLabel = isEdit ? "Save Changes" : "Create Program";
    const submitAction = isEdit
      ? `submit-edit-program" data-prog="${prog.id}"`
      : 'submit-program"';
    const defName = isEdit ? esc(prog.name) : "";
    const { preset: defPreset, timeVal: defTime } = isEdit
      ? detectPreset(prog.cron_expr)
      : { preset: "daily", timeVal: "06:00" };
    const defCustomCron =
      defPreset === "custom" && isEdit ? esc(prog.cron_expr) : "";
    const showTime = defPreset !== "custom";

    const presetDefs = [
      { key: "daily", label: "Daily" },
      { key: "weekdays", label: "Weekdays" },
      { key: "mwf", label: "Mon/Wed/Fri" },
      { key: "custom", label: "Custom cron" },
    ];
    const presetBtns = presetDefs
      .map(
        (p) =>
          `<button type="button" class="preset-btn${p.key === defPreset ? " selected" : ""}" data-preset="${p.key}">${p.label}</button>`,
      )
      .join("\n          ");

    return `
      <div class="modal-title">${title}</div>
      <div class="form-group">
        <label class="form-label">Program name</label>
        <input id="sc-name" class="form-input" type="text"
               placeholder="e.g. Morning cycle" value="${defName}" />
      </div>
      <div class="form-group">
        <label class="form-label">Frequency</label>
        <div class="cron-presets">${presetBtns}</div>
        <div id="sc-time-row" class="time-row" style="${showTime ? "" : "display:none"}">
          <input id="sc-time" class="form-input" type="time" value="${defTime}" />
          <span class="text-muted" style="font-size:13px">local time</span>
        </div>
        <div id="sc-cron-row" style="${showTime ? "display:none" : ""}">
          <input id="sc-cron" class="form-input" type="text"
                 placeholder="e.g. 0 6 * * 1,3,5" value="${defCustomCron}" />
          <p class="form-hint">Standard 5-field cron: min hr dom mon dow</p>
        </div>
        <div id="sc-cron-error" class="form-error" style="display:none"></div>
      </div>
      <div class="form-group">
        <label class="form-label">Zone sequence</label>
        <div id="zone-builder">${zoneBuilderHtml()}</div>
      </div>
      <div class="form-actions">
        <button class="btn btn-ghost" data-action="close-modal">Cancel</button>
        <button class="btn btn-primary" data-action="${submitAction}>${submitLabel}</button>
      </div>`;
  }

  function openCreateProgramModal() {
    if (!S.zones.filter((z) => z.enabled).length) {
      toast("No enabled zones available", "warn");
      return;
    }
    _modalZones = [
      { zone_id: S.zones.find((z) => z.enabled)?.id || 1, duration_m: 10 },
    ];
    openModal(programModalHtml(null));
  }

  function openEditProgramModal(progId) {
    const prog = S.programs.find((p) => p.id === progId);
    if (!prog) {
      toast("Program not found", "error");
      return;
    }
    _modalZones = (prog.zones || []).map((pz) => ({
      zone_id: pz.zone_id,
      duration_m: Math.round(pz.duration_s / 60) || 1,
    }));
    if (!_modalZones.length)
      _modalZones = [{ zone_id: S.zones[0]?.id || 1, duration_m: 10 }];
    openModal(programModalHtml(prog));
  }

  function refreshZoneBuilder() {
    const el = document.getElementById("zone-builder");
    if (el) el.innerHTML = zoneBuilderHtml();
  }

  function updateZoneTotal() {
    const el = document.querySelector(".zone-total");
    if (el) {
      const total = _modalZones.reduce(
        (s, z) => s + (parseInt(z.duration_m) || 0),
        0,
      );
      el.textContent = "Total: " + total + " min";
    }
  }

  // ─── Event handling ───────────────────────────────────────────────────────
  function setupEvents() {
    document.getElementById("tab-nav").addEventListener("click", (e) => {
      const btn = e.target.closest(".tab-btn");
      if (!btn) return;
      const tab = btn.dataset.tab;
      S.tab = tab;
      S._expandedZone = null;

      document.querySelectorAll(".tab-btn").forEach((b) => {
        b.classList.toggle("active", b.dataset.tab === tab);
        b.setAttribute("aria-selected", b.dataset.tab === tab);
      });

      if (tab === "programs") loadPrograms().then(renderProgramsTab);
      else if (tab === "history") loadHistory(0).then(renderHistoryTab);
      else renderZonesTab();
    });

    document
      .getElementById("modal-close")
      .addEventListener("click", closeModal);
    document.getElementById("modal-overlay").addEventListener("click", (e) => {
      if (e.target === document.getElementById("modal-overlay")) closeModal();
    });

    document.addEventListener("click", handleClick);
    document.addEventListener("input", handleInput);
    document.addEventListener("change", handleChange);
  }

  function handleClick(e) {
    // Cron preset buttons use data-preset, not data-action
    const presetBtn = e.target.closest("[data-preset]");
    if (presetBtn) {
      document
        .querySelectorAll(".preset-btn")
        .forEach((b) => b.classList.remove("selected"));
      presetBtn.classList.add("selected");
      const isCustom = presetBtn.dataset.preset === "custom";
      const timeRow = document.getElementById("sc-time-row");
      const cronRow = document.getElementById("sc-cron-row");
      if (timeRow) timeRow.style.display = isCustom ? "none" : "flex";
      if (cronRow) cronRow.style.display = isCustom ? "block" : "none";
      return;
    }

    const el = e.target.closest("[data-action]");
    if (!el) return;

    const action = el.dataset.action;
    const zoneId = el.dataset.zone ? parseInt(el.dataset.zone, 10) : null;
    const progId = el.dataset.prog ? parseInt(el.dataset.prog, 10) : null;
    const zoneIdx =
      el.dataset.zoneIdx !== undefined
        ? parseInt(el.dataset.zoneIdx, 10)
        : null;

    switch (action) {
      // ── Zone run form ─────────────────────────────────────────────────
      case "expand":
        S._expandedZone = zoneId;
        renderZonesTab();
        setTimeout(() => {
          document
            .getElementById(`dur-slider-${zoneId}`)
            ?.scrollIntoView({ behavior: "smooth", block: "nearest" });
        }, 60);
        break;

      case "collapse":
        S._expandedZone = null;
        renderZonesTab();
        break;

      case "start-zone": {
        const slider = document.getElementById(`dur-slider-${zoneId}`);
        const durMins = parseInt(slider?.value || "10", 10);
        activateZone(zoneId, durMins * 60);
        break;
      }

      case "deactivate":
        deactivateZone();
        break;

      // ── Zone builder (inside program modal) ───────────────────────────
      case "add-zone":
        _modalZones.push({
          zone_id: S.zones.find((z) => z.enabled)?.id || 1,
          duration_m: 10,
        });
        refreshZoneBuilder();
        break;

      case "remove-zone":
        if (_modalZones.length > 1) {
          _modalZones.splice(zoneIdx, 1);
          refreshZoneBuilder();
        }
        break;

      // ── Programs ──────────────────────────────────────────────────────
      case "open-create-program":
        openCreateProgramModal();
        break;

      case "edit-program":
        openEditProgramModal(progId);
        break;

      case "delete-program":
        if (confirm("Delete this program?")) deleteProgram(progId);
        break;

      case "run-program":
        runProgram(progId);
        break;

      case "cancel-program":
        cancelProgram();
        break;

      case "submit-program":
        submitProgram();
        break;

      case "submit-edit-program":
        submitEditProgram(progId);
        break;

      // ── History ───────────────────────────────────────────────────────
      case "history-prev":
        loadHistory(Math.max(0, S.runsOffset - DEFAULT_LIMIT)).then(
          renderHistoryTab,
        );
        break;

      case "history-next":
        loadHistory(S.runsOffset + DEFAULT_LIMIT).then(renderHistoryTab);
        break;

      // ── Modal ─────────────────────────────────────────────────────────
      case "close-modal":
        closeModal();
        break;
    }
  }

  function handleInput(e) {
    const el = e.target.closest("[data-action]");
    if (!el) return;

    if (el.dataset.action === "dur-change") {
      const display = document.getElementById(`dur-display-${el.dataset.zone}`);
      if (display) display.textContent = `${el.value}\u00a0min`;
    }

    if (el.dataset.action === "zone-dur") {
      const idx = parseInt(el.dataset.zoneIdx, 10);
      if (_modalZones[idx]) {
        _modalZones[idx].duration_m = Math.max(1, parseInt(el.value) || 1);
        updateZoneTotal();
      }
    }
  }

  function handleChange(e) {
    // Program toggle checkbox
    const toggleEl = e.target.closest('[data-action="toggle-program"]');
    if (toggleEl) {
      toggleProgram(parseInt(toggleEl.dataset.prog, 10));
    }

    // Zone select inside modal builder
    const zoneSelEl = e.target.closest('[data-action="zone-select"]');
    if (zoneSelEl) {
      const idx = parseInt(zoneSelEl.dataset.zoneIdx, 10);
      if (_modalZones[idx]) {
        _modalZones[idx].zone_id = parseInt(zoneSelEl.value, 10);
      }
    }
  }

  // ─── Zone actions ─────────────────────────────────────────────────────────
  async function activateZone(zoneId, durationS) {
    const res = await api.post(`/api/zones/${zoneId}/activate`, {
      duration_s: durationS,
    });
    if (res.error) {
      toast(res.error.message || "Failed to start zone", "error");
      return;
    }
    S._expandedZone = null;
    toast(`Zone started · ${fmtDuration(durationS)}`);
    await fetchActive();
    await loadZones();
    renderZonesTab();
  }

  async function deactivateZone() {
    const activeId = S.activeZone?.zone_id || S.activeProgram?.zone_id;
    const res = await api.post(`/api/zones/${activeId || 0}/deactivate`);
    if (res.error) {
      toast(res.error.message, "error");
      return;
    }
    const wasProg = !!S.activeProgram;
    toast(wasProg ? "Program stopped" : "Zone stopped");
    S.activeZone = null;
    S.activeProgram = null;
    renderHeader();
    await loadZones();
    renderZonesTab();
  }

  // ─── Program actions ──────────────────────────────────────────────────────
  function _readModalForm() {
    const name = document.getElementById("sc-name")?.value?.trim();
    const cronExpr = getModalCronExpr();
    const errorEl = document.getElementById("sc-cron-error");
    if (errorEl) {
      errorEl.style.display = "none";
      errorEl.textContent = "";
    }

    if (!name) {
      toast("Please enter a program name", "warn");
      return null;
    }
    if (!cronExpr) {
      toast("Please enter a cron expression", "warn");
      return null;
    }
    if (!_modalZones.length) {
      toast("Add at least one zone", "warn");
      return null;
    }

    const zones = _modalZones.map((mz) => ({
      zone_id: mz.zone_id,
      duration_s: (parseInt(mz.duration_m) || 1) * 60,
    }));

    return { name, cron_expr: cronExpr, zones };
  }

  async function submitProgram() {
    const body = _readModalForm();
    if (!body) return;

    const res = await api.post("/api/programs", body);
    if (res.error) {
      if (res.error.code === "INVALID_CRON") {
        const el = document.getElementById("sc-cron-error");
        if (el) {
          el.textContent = "Invalid cron expression";
          el.style.display = "block";
        }
      } else {
        toast(res.error.message || "Failed to create program", "error");
      }
      return;
    }
    toast(`Program "${body.name}" created`);
    closeModal();
    await loadPrograms();
    renderProgramsTab();
  }

  async function submitEditProgram(progId) {
    const body = _readModalForm();
    if (!body) return;

    const res = await api.put(`/api/programs/${progId}`, body);
    if (res.error) {
      if (res.error.code === "INVALID_CRON") {
        const el = document.getElementById("sc-cron-error");
        if (el) {
          el.textContent = "Invalid cron expression";
          el.style.display = "block";
        }
      } else {
        toast(res.error.message || "Failed to update program", "error");
      }
      return;
    }
    toast(`Program "${body.name}" updated`);
    closeModal();
    await loadPrograms();
    renderProgramsTab();
  }

  async function toggleProgram(progId) {
    const res = await api.patch(`/api/programs/${progId}/toggle`);
    if (res.error) {
      toast(res.error.message, "error");
      return;
    }
    toast(res.data.enabled ? "Program enabled" : "Program paused");
    await loadPrograms();
    renderProgramsTab();
  }

  async function deleteProgram(progId) {
    const res = await api.delete(`/api/programs/${progId}`);
    if (res.error) {
      toast(res.error.message || "Failed to delete", "error");
      return;
    }
    toast("Program deleted");
    await loadPrograms();
    renderProgramsTab();
  }

  async function runProgram(progId) {
    const res = await api.post(`/api/programs/${progId}/run`);
    if (res.error) {
      const msg =
        res.error.code === "PROGRAM_BUSY" || res.error.code === "ZONE_BUSY"
          ? "A zone or program is already running"
          : res.error.message || "Failed to start program";
      toast(msg, "error");
      return;
    }
    toast("Program started");
    await fetchActive();
    await loadPrograms();
    renderProgramsTab();
  }

  async function cancelProgram() {
    const res = await api.post("/api/programs/active/cancel");
    if (res.error) {
      toast(res.error.message || "Failed to stop program", "error");
      return;
    }
    toast("Program stopped");
    await fetchActive();
    await loadPrograms();
    renderProgramsTab();
  }

  // ─── Utility ──────────────────────────────────────────────────────────────
  function esc(str) {
    if (str == null) return "";
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  // ─── Initialisation ───────────────────────────────────────────────────────
  async function init() {
    setupEvents();

    await Promise.all([loadZones(), fetchActive()]);

    render();
    startPolling();
  }

  document.addEventListener("DOMContentLoaded", init);
})();

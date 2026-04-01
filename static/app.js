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
    schedules: [],
    activeZone: null, // {zone_id, zone_name, elapsed_s, remaining_s, ...}
    runs: [],
    runsTotal: 0,
    runsOffset: 0,
    // local countdown interpolation between polls
    _countdownAt: null, // Date.now() when activeZone was last fetched
    _expandedZone: null, // zone_id whose run-form is open
  };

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
    // simple human descriptions for common patterns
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

  // ─── Active zone polling ─────────────────────────────────────────────────
  async function fetchActive() {
    const res = await api.get("/api/zones/active");
    if (res.error) return;
    S.activeZone = res.data;
    S._countdownAt = Date.now();
    renderHeader();

    // also refresh zones list if tab is visible (updates is_active badge)
    if (S.tab === "zones") renderZonesTab();
  }

  function startPolling() {
    if (pollTimer) return;
    pollTimer = setInterval(fetchActive, POLL_MS);

    // local countdown between polls
    countdownInt = setInterval(() => {
      if (!S.activeZone) return;
      const elapsed = Math.floor((Date.now() - S._countdownAt) / 1000);
      const remaining = Math.max(0, S.activeZone.remaining_s - elapsed);
      const total = S.activeZone.elapsed_s + S.activeZone.remaining_s;

      // update header timer and progress only (cheap DOM update)
      const timerEl = document.getElementById("hdr-timer");
      const progressEl = document.getElementById("run-progress-bar");
      if (timerEl) timerEl.textContent = fmtSecs(remaining);
      if (progressEl && total > 0) {
        const pct = Math.min(100, ((total - remaining) / total) * 100);
        progressEl.style.width = `${pct}%`;
      }

      // update inline zone card timer if visible
      const cardTimerEl = document.getElementById(
        `ztimer-${S.activeZone.zone_id}`,
      );
      if (cardTimerEl) cardTimerEl.textContent = fmtSecs(remaining);
      const cardFillEl = document.getElementById(
        `zprog-${S.activeZone.zone_id}`,
      );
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

    if (!S.activeZone) {
      banner.innerHTML = `
        <div class="banner-idle">
          <span class="dot"></span>
          <span>Idle</span>
        </div>`;
      progress.style.width = "0%";
      return;
    }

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
    const isActive = S.activeZone && S.activeZone.zone_id === zone.id;
    const isBusy = !!S.activeZone && !isActive; // another zone is running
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
    if (isActive) {
      const az = S.activeZone;
      const total = az.elapsed_s + az.remaining_s;
      const pct = total > 0 ? Math.min(100, (az.elapsed_s / total) * 100) : 0;
      activeInfoHtml = `
        <div class="zone-progress-track">
          <div class="zone-progress-fill" id="zprog-${zone.id}" style="width:${pct}%"></div>
        </div>
        <div class="zone-active-info">
          <div>
            <div class="zone-timer-display" id="ztimer-${zone.id}">${fmtSecs(az.remaining_s)}</div>
            <div class="zone-timer-label">remaining</div>
          </div>
          <div style="margin-left:auto; text-align:right;">
            <div class="zone-timer-display text-muted" style="font-size:13px">${fmtSecs(az.elapsed_s)}</div>
            <div class="zone-timer-label">elapsed</div>
          </div>
        </div>`;
    }

    let actionsHtml;
    if (isActive) {
      actionsHtml = `
        <div class="zone-actions">
          <button class="btn btn-stop btn-sm" data-action="deactivate" data-zone="${zone.id}">
            ■ Stop Zone
          </button>
        </div>`;
    } else {
      const runDisabled = isBusy || isDisabled ? "disabled" : "";
      const runTitle = isBusy
        ? "Another zone is running"
        : isDisabled
          ? "Zone is disabled"
          : "";
      actionsHtml = `
        <div class="zone-actions">
          <button class="btn btn-primary btn-sm"
                  data-action="${isExpanded ? "collapse" : "expand"}"
                  data-zone="${zone.id}"
                  ${runDisabled}
                  title="${runTitle}">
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
          <input type="range"
                 id="dur-slider-${zone.id}"
                 min="1" max="${maxMin}" value="${defMin}"
                 data-action="dur-change" data-zone="${zone.id}" />
          <span class="duration-display" id="dur-display-${zone.id}">${defMin}&nbsp;min</span>
        </div>
        <div class="run-form-actions">
          <button class="btn btn-primary btn-sm w-full"
                  data-action="start-zone" data-zone="${zone.id}">
            Start
          </button>
        </div>
      </div>`;
  }

  // ─── Schedules tab ────────────────────────────────────────────────────────
  function renderSchedulesTab() {
    const main = document.getElementById("main-content");
    if (S.tab !== "schedules") return;

    const items = S.schedules.map((s) => scheduleRow(s)).join("");

    main.innerHTML = `
      <div class="section-header">
        <span class="section-title">${S.schedules.length} Schedule${S.schedules.length !== 1 ? "s" : ""}</span>
        <button class="btn btn-primary btn-sm" data-action="open-create-schedule">
          + New Schedule
        </button>
      </div>
      ${
        S.schedules.length
          ? `<div class="schedule-list">${items}</div>`
          : `<div class="empty-state">
             <div class="empty-state-icon">🗓</div>
             <p>No schedules yet.<br>Create one to automate your zones.</p>
           </div>`
      }`;
  }

  function scheduleRow(s) {
    const zname = zoneName(s.zone_id);
    const nextRun = s.next_run_at ? fmtDatetime(s.next_run_at) : "—";
    const cronHuman = fmtCron(s.cron_expr);

    return `
      <div class="schedule-card${s.enabled ? "" : " is-disabled"}" data-sched-id="${s.id}">
        <div class="schedule-info">
          <div class="schedule-name">${esc(s.name)}</div>
          <div class="schedule-detail">
            <span>💧 ${esc(zname)}</span>
            <span>⏱ ${fmtDuration(s.duration_s)}</span>
            <span title="${esc(s.cron_expr)}">🕐 ${esc(cronHuman)}</span>
          </div>
          <div class="schedule-detail" style="margin-top:4px">
            <span class="schedule-cron">${esc(s.cron_expr)}</span>
            ${s.next_run_at ? `<span class="schedule-next">next: ${nextRun}</span>` : ""}
          </div>
        </div>
        <div class="schedule-controls">
          <label class="toggle" title="${s.enabled ? "Disable" : "Enable"} schedule">
            <input type="checkbox" ${s.enabled ? "checked" : ""}
                   data-action="toggle-schedule" data-sched="${s.id}" />
            <span class="toggle-track"></span>
          </label>
          <button class="btn btn-ghost btn-icon btn-sm"
                  data-action="edit-schedule" data-sched="${s.id}"
                  title="Edit schedule">
            <svg viewBox="0 0 24 24" width="14" height="14" fill="none"
                 stroke="currentColor" stroke-width="2">
              <path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/>
              <path d="M18.5 2.5a2.121 2.121 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/>
            </svg>
          </button>
          <button class="btn btn-ghost btn-icon btn-sm"
                  data-action="delete-schedule" data-sched="${s.id}"
                  title="Delete schedule">
            <svg viewBox="0 0 24 24" width="14" height="14" fill="none"
                 stroke="currentColor" stroke-width="2">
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
        const zname = zoneName(r.zone_id);
        const status = r.status;
        return `
        <tr>
          <td>${esc(zname)}</td>
          <td>
            <span class="badge badge-${r.triggered_by === "manual" ? "manual" : "schedule"}">
              ${r.triggered_by}
            </span>
          </td>
          <td class="td-muted" title="${fmtDatetime(r.started_at)}">${fmtRelative(r.started_at)}</td>
          <td class="td-mono">${r.actual_duration_s != null ? fmtDuration(r.actual_duration_s) : "—"}</td>
          <td><span class="badge badge-${status}">${status}</span></td>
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
            <tr>
              <th>Zone</th>
              <th>Triggered</th>
              <th>Started</th>
              <th>Duration</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
      <div class="history-pagination">
        <span class="history-count">${start}–${end} of ${S.runsTotal}</span>
        <div class="flex gap-8">
          <button class="btn btn-ghost btn-sm"
                  data-action="history-prev"
                  ${S.runsOffset === 0 ? "disabled" : ""}>← Prev</button>
          <button class="btn btn-ghost btn-sm"
                  data-action="history-next"
                  ${end >= S.runsTotal ? "disabled" : ""}>Next →</button>
        </div>
      </div>`;
  }

  // ─── Master render ────────────────────────────────────────────────────────
  function render() {
    renderHeader();
    if (S.tab === "zones") renderZonesTab();
    if (S.tab === "schedules") renderSchedulesTab();
    if (S.tab === "history") renderHistoryTab();
  }

  // ─── Data loading ─────────────────────────────────────────────────────────
  async function loadZones() {
    const res = await api.get("/api/zones");
    if (!res.error) S.zones = res.data;
  }

  async function loadSchedules() {
    const res = await api.get("/api/schedules");
    if (!res.error) S.schedules = res.data;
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

  // ─── Create schedule modal ────────────────────────────────────────────────
  // Detect which preset tab a saved cron expression matches.
  // Returns { preset: 'daily'|'weekdays'|'mwf'|'custom', timeVal: 'HH:MM' }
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

  // Shared HTML for both create and edit modals.
  // Pass null for sched when creating a new schedule.
  function scheduleModalHtml(sched) {
    const isEdit = sched !== null;
    const title = isEdit ? "Edit Schedule" : "New Schedule";
    const submitLabel = isEdit ? "Save Changes" : "Create Schedule";
    const submitAction = isEdit
      ? 'submit-edit-schedule" data-sched="' + sched.id + '"'
      : 'submit-schedule"';
    const defName = isEdit ? esc(sched.name) : "";
    const defZone = isEdit ? sched.zone_id : 0;
    const defDurMins = isEdit ? Math.round(sched.duration_s / 60) : 10;
    const { preset: defPreset, timeVal: defTime } = isEdit
      ? detectPreset(sched.cron_expr)
      : { preset: "daily", timeVal: "06:00" };
    const defCustomCron =
      defPreset === "custom" && isEdit ? esc(sched.cron_expr) : "";

    const zoneOptions = S.zones
      .filter((z) => z.enabled || (isEdit && z.id === defZone))
      .map(
        (z) =>
          '<option value="' +
          z.id +
          '"' +
          (z.id === defZone ? " selected" : "") +
          ">" +
          esc(z.name) +
          "</option>",
      )
      .join("");

    const presetDefs = [
      { key: "daily", label: "Daily" },
      { key: "weekdays", label: "Weekdays" },
      { key: "mwf", label: "Mon/Wed/Fri" },
      { key: "custom", label: "Custom cron" },
    ];
    const presetBtns = presetDefs
      .map(
        (p) =>
          '<button type="button" class="preset-btn' +
          (p.key === defPreset ? " selected" : "") +
          '" data-preset="' +
          p.key +
          '">' +
          p.label +
          "</button>",
      )
      .join("\n          ");

    const showTime = defPreset !== "custom";
    return (
      '<div class="modal-title">' +
      title +
      "</div>" +
      '<div class="form-group">' +
      '<label class="form-label">Zone</label>' +
      '<select id="sc-zone" class="form-select">' +
      '<option value="">Select a zone…</option>' +
      zoneOptions +
      "</select>" +
      "</div>" +
      '<div class="form-group">' +
      '<label class="form-label">Schedule name</label>' +
      '<input id="sc-name" class="form-input" type="text" placeholder="e.g. Morning front lawn" value="' +
      defName +
      '" />' +
      "</div>" +
      '<div class="form-group">' +
      '<label class="form-label">Frequency</label>' +
      '<div class="cron-presets">' +
      presetBtns +
      "</div>" +
      '<div id="sc-time-row" class="time-row" style="' +
      (showTime ? "" : "display:none") +
      '">' +
      '<input id="sc-time" class="form-input" type="time" value="' +
      defTime +
      '" />' +
      '<span class="text-muted" style="font-size:13px">local time</span>' +
      "</div>" +
      '<div id="sc-cron-row" style="' +
      (showTime ? "display:none" : "") +
      '">' +
      '<input id="sc-cron" class="form-input" type="text" placeholder="e.g. 0 6 * * 1,3,5" value="' +
      defCustomCron +
      '" />' +
      '<p class="form-hint">Standard 5-field cron: min hr dom mon dow</p>' +
      "</div>" +
      '<div id="sc-cron-error" class="form-error" style="display:none"></div>' +
      "</div>" +
      '<div class="form-group">' +
      '<label class="form-label">Duration</label>' +
      '<div class="duration-row">' +
      '<input type="range" id="sc-dur-slider" min="1" max="30" value="' +
      defDurMins +
      '" data-action="sc-dur-change" />' +
      '<span class="duration-display" id="sc-dur-display">' +
      defDurMins +
      "\u00a0min</span>" +
      "</div>" +
      "</div>" +
      '<div class="form-actions">' +
      '<button class="btn btn-ghost" data-action="close-modal">Cancel</button>' +
      '<button class="btn btn-primary" data-action="' +
      submitAction +
      ">" +
      submitLabel +
      "</button>" +
      "</div>"
    );
  }

  function openCreateScheduleModal() {
    openModal(scheduleModalHtml(null));
  }

  function openEditScheduleModal(schedId) {
    const sched = S.schedules.find((s) => s.id === schedId);
    if (!sched) {
      toast("Schedule not found", "error");
      return;
    }
    openModal(scheduleModalHtml(sched));
  }

  // Helper: read the cron expression out of the open modal form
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

  // ─── Event handling ───────────────────────────────────────────────────────
  function setupEvents() {
    // Tab switching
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

      if (tab === "schedules") loadSchedules().then(renderSchedulesTab);
      else if (tab === "history") loadHistory(0).then(renderHistoryTab);
      else renderZonesTab();
    });

    // Modal close
    document
      .getElementById("modal-close")
      .addEventListener("click", closeModal);
    document.getElementById("modal-overlay").addEventListener("click", (e) => {
      if (e.target === document.getElementById("modal-overlay")) closeModal();
    });

    // Delegated events on main content + modal
    document.addEventListener("click", handleClick);
    document.addEventListener("input", handleInput);
    document.addEventListener("change", handleChange);
  }

  function handleClick(e) {
    // Cron preset buttons use data-preset, not data-action — handle first.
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
    const schedId = el.dataset.sched ? parseInt(el.dataset.sched, 10) : null;

    switch (action) {
      // ── Zone run form ─────────────────────────────────────────────────
      case "expand":
        S._expandedZone = zoneId;
        renderZonesTab();
        // scroll slider into view on mobile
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

      // ── Schedules ─────────────────────────────────────────────────────
      case "open-create-schedule":
        openCreateScheduleModal();
        break;

      case "edit-schedule":
        openEditScheduleModal(schedId);
        break;

      case "delete-schedule":
        if (confirm("Delete this schedule?")) deleteSchedule(schedId);
        break;

      case "submit-schedule":
        submitSchedule();
        break;

      case "submit-edit-schedule":
        submitEditSchedule(schedId);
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

      // ── Cron preset buttons ───────────────────────────────────────────
      case undefined:
        break;
    }
  }

  function handleInput(e) {
    const el = e.target.closest("[data-action]");
    if (!el) return;

    // Zone card duration slider
    if (el.dataset.action === "dur-change") {
      const zoneId = parseInt(el.dataset.zone, 10);
      const display = document.getElementById(`dur-display-${zoneId}`);
      if (display) display.textContent = `${el.value}\u00a0min`;
    }

    // Schedule modal duration slider
    if (el.dataset.action === "sc-dur-change") {
      const display = document.getElementById("sc-dur-display");
      if (display) display.textContent = `${el.value}\u00a0min`;
    }
  }

  function handleChange(e) {
    // Schedule toggle
    const el = e.target.closest('[data-action="toggle-schedule"]');
    if (el) {
      const schedId = parseInt(el.dataset.sched, 10);
      toggleSchedule(schedId);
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
    const activeId = S.activeZone?.zone_id;
    const res = await api.post(`/api/zones/${activeId || 0}/deactivate`);
    if (res.error) {
      toast(res.error.message, "error");
      return;
    }
    toast("Zone stopped");
    S.activeZone = null;
    renderHeader();
    await loadZones();
    renderZonesTab();
  }

  // ─── Schedule actions ─────────────────────────────────────────────────────
  async function submitSchedule() {
    const zoneId = parseInt(document.getElementById("sc-zone")?.value, 10);
    const name = document.getElementById("sc-name")?.value?.trim();
    const cronExpr = getModalCronExpr();
    const durMins = parseInt(
      document.getElementById("sc-dur-slider")?.value || "10",
      10,
    );
    const errorEl = document.getElementById("sc-cron-error");

    // clear previous error
    if (errorEl) {
      errorEl.style.display = "none";
      errorEl.textContent = "";
    }

    if (!zoneId) {
      toast("Please select a zone", "warn");
      return;
    }
    if (!name) {
      toast("Please enter a schedule name", "warn");
      return;
    }
    if (!cronExpr) {
      toast("Please enter a cron expression", "warn");
      return;
    }

    const res = await api.post("/api/schedules", {
      zone_id: zoneId,
      name: name,
      cron_expr: cronExpr,
      duration_s: durMins * 60,
    });

    if (res.error) {
      if (res.error.code === "INVALID_CRON" && errorEl) {
        errorEl.textContent = "Invalid cron expression — check the format";
        errorEl.style.display = "block";
        document.getElementById("sc-cron")?.classList.add("error");
      } else {
        toast(res.error.message || "Failed to create schedule", "error");
      }
      return;
    }

    toast(`Schedule "${name}" created`);
    closeModal();
    await loadSchedules();
    renderSchedulesTab();
  }

  async function submitEditSchedule(schedId) {
    const zoneId = parseInt(document.getElementById("sc-zone")?.value, 10);
    const name = document.getElementById("sc-name")?.value?.trim();
    const cronExpr = getModalCronExpr();
    const durMins = parseInt(
      document.getElementById("sc-dur-slider")?.value || "10",
      10,
    );
    const errorEl = document.getElementById("sc-cron-error");

    if (errorEl) {
      errorEl.style.display = "none";
      errorEl.textContent = "";
    }
    if (!zoneId) {
      toast("Please select a zone", "warn");
      return;
    }
    if (!name) {
      toast("Please enter a schedule name", "warn");
      return;
    }
    if (!cronExpr) {
      toast("Please enter a cron expression", "warn");
      return;
    }

    const res = await api.put("/api/schedules/" + schedId, {
      zone_id: zoneId,
      name: name,
      cron_expr: cronExpr,
      duration_s: durMins * 60,
    });

    if (res.error) {
      if (res.error.code === "INVALID_CRON" && errorEl) {
        errorEl.textContent = "Invalid cron expression — check the format";
        errorEl.style.display = "block";
        document.getElementById("sc-cron")?.classList.add("error");
      } else {
        toast(res.error.message || "Failed to update schedule", "error");
      }
      return;
    }

    toast('Schedule "' + name + '" updated');
    closeModal();
    await loadSchedules();
    renderSchedulesTab();
  }

  async function toggleSchedule(schedId) {
    const res = await api.patch(`/api/schedules/${schedId}/toggle`);
    if (res.error) {
      toast(res.error.message, "error");
      return;
    }
    const enabled = res.data.enabled;
    toast(enabled ? "Schedule enabled" : "Schedule paused");
    await loadSchedules();
    renderSchedulesTab();
  }

  async function deleteSchedule(schedId) {
    const res = await api.delete(`/api/schedules/${schedId}`);
    if (res.error) {
      toast(res.error.message || "Failed to delete", "error");
      return;
    }
    toast("Schedule deleted");
    await loadSchedules();
    renderSchedulesTab();
  }

  // ─── Utility ──────────────────────────────────────────────────────────────
  // Simple HTML escape to prevent XSS from zone names etc.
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

    // Load initial data in parallel
    await Promise.all([loadZones(), fetchActive()]);

    render();
    startPolling();
  }

  document.addEventListener("DOMContentLoaded", init);
})();

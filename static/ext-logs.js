/* Per-app log watch UI: settings section, card badges, history viewer.
 * Extends the page without editing its inline script: wraps renderSettings(), decorates cards.
 * All text comes from the server (logs are untrusted): it is only ever set via textContent. */
(() => {
  "use strict";

  const { H, getJson, postJson, plural, ago, clock } = window.Ext;

  // ------------------------------------------------------------------ card badges
  let summaries = {};
  let watching = [];

  async function refreshSummaries() {
    try {
      const j = await getJson("/api/history-summary");
      summaries = j.summaries || {};
      watching = j.watching || [];
    } catch (e) { /* server restarting: keep the last data */ }
    decorateCards();
  }

  function badgeFor(id, name) {
    const w = watching.find((x) => x.id === id);
    if (w) return { sig: `w${w.seconds_left}`, node: H("span", { text: `Watching logs… ${w.seconds_left}s left` }), cls: "watching" };
    const s = summaries[id];
    if (!s) return { sig: "none", node: null, cls: "" };
    const e = s.errors || 0, wn = s.warnings || 0;
    const parts = [];
    if (e) parts.push(`✖ ${plural(e, "error")}`);
    if (wn) parts.push(`⚠ ${plural(wn, "warning")}`);
    const label = parts.length ? `${parts.join(" · ")} · ${ago(s.ended)}` : `✓ no log problems · ${ago(s.ended)}`;
    const cls = e ? "has-error" : wn ? "has-warning" : "";
    const btn = H("button", {
      class: `log-badge ${cls}`, type: "button", text: label,
      title: "Show the warnings/errors found in the logs after this app was powered on",
      "aria-label": `Log history for ${name}: ${label}`,
      onclick: () => openHistory(id, name),
    });
    return { sig: `${e}/${wn}/${Math.floor(s.ended / 30)}`, node: btn, cls: "" };
  }

  function decorateCards() {
    document.querySelectorAll(".card").forEach((card) => {
      const power = card.querySelector("[data-action='power']");
      if (!power) return;
      const id = power.dataset.id;
      const name = (card.querySelector(".name") || {}).textContent || id;
      let line = card.querySelector(".log-line");
      if (!line) {
        line = H("div", { class: "log-line" });
        const strip = card.querySelector(".tile-badges");
        if (strip) strip.append(line);
        else (card.querySelector(".btn-row") || card.lastElementChild).insertAdjacentElement("afterend", line);
      }
      const b = badgeFor(id, name);
      if (line.dataset.sig === b.sig) return;
      line.dataset.sig = b.sig;
      line.className = `log-line ${b.cls}`.trim();
      line.replaceChildren(...(b.node ? [b.node] : []));
    });
  }

  // ------------------------------------------------------------------ history modal
  function closeHistory() {
    const m = document.getElementById("historyModal");
    if (m) m.remove();
    document.removeEventListener("keydown", onKey);
  }
  function onKey(e) { if (e.key === "Escape") closeHistory(); }

  function sessionBlock(sess) {
    const start = sess.start || {};
    const end = sess.end;
    const when = start.started ? new Date(start.started * 1000).toLocaleString() : "(unknown start)";
    const meta = [];
    if (start.trigger) meta.push(start.trigger === "detected" ? "started outside the launcher" : "launched here");
    if (start.seconds) meta.push(`${start.seconds}s watch`);
    if (end) meta.push(`${plural(end.errors || 0, "error")}, ${plural(end.warnings || 0, "warning")}`);
    else meta.push("not finished (still watching, or the launcher restarted)");
    if (end && end.truncated) meta.push("output truncated at the per-run limit");
    const rows = sess.entries.map((e) =>
      H("div", { class: "hist-row" },
        H("span", { class: "time", text: clock(e.ts) }),
        H("span", { class: `lvl lvl-${e.level === "error" ? "error" : "warning"}`, text: e.level }),
        H("span", { class: "msg", text: e.message }),
        H("span", { class: "why", text: [e.source, e.ident, e.unit, e.pid ? `pid ${e.pid}` : "", `matched by ${e.reason}`].filter(Boolean).join(" · ") })));
    return H("section", { class: "hist-session" },
      H("div", { class: "hist-head" }, H("span", { class: "when", text: when }), H("span", { class: "meta", text: meta.join(" · ") })),
      rows.length ? rows : H("div", { class: "hist-empty", text: "No warnings or errors related to this app were found." }));
  }

  function groupSessions(records) {
    const by = new Map();
    for (const r of records) {
      if (!r.session) continue;
      if (!by.has(r.session)) by.set(r.session, { id: r.session, start: null, end: null, entries: [] });
      const s = by.get(r.session);
      if (r.type === "session_start") s.start = r;
      else if (r.type === "session_end") s.end = r;
      else if (r.type === "entry") s.entries.push(r);
    }
    return [...by.values()].reverse();   // newest first
  }

  async function openHistory(id, name) {
    closeHistory();
    const body = H("div", {}, H("div", { class: "loading", text: "Loading history…" }));
    const modal = H("div", { class: "modal wide", role: "dialog", "aria-modal": "true", "aria-label": `Log history for ${name}` },
      H("h3", { text: `Log history: ${name}` }),
      H("div", { class: "sub", text: "Warnings and errors found in the Ubuntu logs while this app was starting and running." }),
      body,
      H("div", { class: "modal-actions" }, H("button", { class: "btn", type: "button", text: "Close", onclick: closeHistory })));
    const back = H("div", { class: "modal-backdrop", id: "historyModal", onclick: (e) => { if (e.target === back) closeHistory(); } }, modal);
    document.body.append(back);
    document.addEventListener("keydown", onKey);
    modal.querySelector("button.btn").focus();
    try {
      const j = await getJson(`/api/history?id=${encodeURIComponent(id)}&limit=1000`);
      const sessions = groupSessions(j.records || []);
      const kids = [H("p", { class: "hist-note", text: `Stored in applications/${id}/history.jsonl` })];
      if (j.watching) kids.push(H("p", { class: "hist-note", text: `Watching now: ${j.watching.seconds_left}s left (${plural(j.watching.entries, "entry")} so far).` }));
      if (!sessions.length) kids.push(H("div", { class: "hist-empty", text: "No history yet. Logs are watched after an app is powered on; set how long in Settings." }));
      sessions.forEach((s) => kids.push(sessionBlock(s)));
      body.replaceChildren(...kids);
    } catch (e) {
      body.replaceChildren(H("div", { class: "hist-empty", text: "Could not load the history." }));
    }
  }

  // ------------------------------------------------------------------ settings section
  async function addLogSettings() {
    const host = document.querySelector("#grid .group");
    if (!host || document.getElementById("logSettings")) return;
    const { settings, log_files_builtin: builtin } = await getJson("/api/settings");
    const secs = H("input", { type: "number", id: "logSeconds", min: "0", max: "3600", step: "1", value: String(settings.log_watch_seconds) });
    const files = H("textarea", { id: "logFiles", spellcheck: "false", placeholder: "/home/you/.config/someapp/logs/app.log" });
    files.value = (settings.log_files || []).join("\n");
    const status = H("span", { class: "ext-status", role: "status" });
    const save = H("button", { class: "btn primary", type: "button", text: "Save log settings" });
    save.addEventListener("click", async () => {
      const body = {
        log_watch_seconds: Number(secs.value),
        log_files: files.value.split("\n").map((s) => s.trim()).filter(Boolean),
      };
      const r = await postJson("/api/settings", body);
      status.className = `ext-status ${r.ok ? "ok" : "err"}`;
      status.textContent = r.ok ? "Saved" : (r.data.error || "Could not save");
    });
    const section = H("div", { class: "group ext-section", id: "logSettings" },
      H("h2", { text: "Log watch" }),
      H("p", { class: "hint", text: "When an app is powered on, the Ubuntu logs are watched for this many seconds. Warnings and errors that relate to the app are saved in its own history file, and a badge on its card shows the result. 0 turns the watch off." }),
      H("div", { class: "ext-field" },
        H("label", { for: "logSeconds", text: "Watch duration (seconds, 0 to 3600)" }), secs),
      H("div", { class: "ext-field" },
        H("label", { for: "logFiles", text: "Extra log files to watch (one absolute path per line)" }), files),
      H("div", { class: "ext-row" }, save, status),
      H("p", { class: "hint", text: "Always watched when readable: the systemd journal (system and user, includes kernel messages) plus these files:" }),
      H("ul", { class: "ext-list" }, (builtin || []).map((p) => H("li", {}, H("code", { text: p })))));
    window.Ext.autoSave(section, save);
    host.querySelector("h2").after(section);
  }

  const originalRenderSettings = window.renderSettings;
  if (typeof originalRenderSettings === "function") {
    window.renderSettings = async function (...args) {
      try {
        return await originalRenderSettings.apply(this, args);
      } finally {   // add our section even if the page's own settings code throws
        try { await addLogSettings(); } catch (e) { console.error("log settings:", e); }
      }
    };
  }

  // ------------------------------------------------------------------ wiring
  let pending = 0;
  const schedule = () => { clearTimeout(pending); pending = setTimeout(decorateCards, 60); };
  ["grid", "servicesGrid"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) new MutationObserver(schedule).observe(el, { childList: true, subtree: true });
  });
  refreshSummaries();
  setInterval(refreshSummaries, 4000);
  window.openLogHistory = openHistory;   // used by other extensions (details modal)
})();

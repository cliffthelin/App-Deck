/* Update awareness: a badge on cards whose app has an update waiting, plus the "Update checks"
 * section in Settings (schedule + check now). Checks are read-only; nothing here installs anything. */
(() => {
  "use strict";
  const { H, getJson, postJson, ago } = window.Ext;

  let updates = {};
  let meta = {};

  async function refresh() {
    try {
      const j = await getJson("/api/updates");
      updates = j.updates || {};
      meta = j.meta || {};
    } catch (e) { /* server restarting: keep what we had */ }
    decorate();
  }

  function decorate() {
    document.querySelectorAll(".card").forEach((card) => {
      const power = card.querySelector("[data-action='power']");
      if (!power || power.dataset.kind === "service") return;
      const id = power.dataset.id;
      const entry = updates[id];
      let line = card.querySelector(".upd-line");
      const want = entry && entry.update_available === true;
      if (!want) { if (line) line.remove(); return; }
      const label = entry.installed && entry.available && entry.installed !== entry.available
        ? `⬆ Update: ${entry.installed} → ${entry.available}` : "⬆ Update available";
      if (line && line.dataset.sig === label) return;
      if (!line) {
        line = H("div", { class: "upd-line" });
        const strip = card.querySelector(".tile-badges");
        if (strip) strip.prepend(line);     // the update badge sits above the log badge
        else (card.querySelector(".btn-row") || card.lastElementChild).insertAdjacentElement("afterend", line);
      }
      line.dataset.sig = label;
      const name = (card.querySelector(".name") || {}).textContent || id;
      line.replaceChildren(H("button", {
        class: "upd-badge", type: "button", text: label, title: "Open details to see the update command",
        "aria-label": `${name}: ${label}`,
        onclick: () => { if (window.openInfo) window.openInfo("app", id, name); },
      }));
    });
  }

  // ---- settings section
  async function addUpdateSettings() {
    const host = document.querySelector("#grid .group");
    if (!host || document.getElementById("updateSettings")) return;
    const { settings } = await getJson("/api/settings");
    const select = H("select", { id: "updateScan" },
      ["manual", "daily", "weekly"].map((v) => H("option", { value: v, text: { manual: "Only when I press the button", daily: "Once a day", weekly: "Once a week" }[v] })));
    select.value = settings.update_scan;
    const status = H("span", { class: "ext-status", role: "status" });
    select.addEventListener("change", async () => {
      const r = await postJson("/api/settings", { update_scan: select.value });
      status.className = `ext-status ${r.ok ? "ok" : "err"}`;
      status.textContent = r.ok ? "Saved" : (r.data.error || "Could not save");
    });
    const now = H("button", { class: "btn", type: "button", text: "Check now" });
    now.addEventListener("click", async () => {
      now.disabled = true; now.textContent = "Checking… (about 10 s)";
      const r = await postJson("/api/check-updates", {});
      now.disabled = false; now.textContent = "Check now";
      status.className = `ext-status ${r.ok ? "ok" : "err"}`;
      status.textContent = r.ok ? "Done" : (r.data.error || "Check failed");
      await refresh();
      summary.textContent = summaryText();
    });
    const summaryText = () => {
      const n = Object.values(updates).filter((u) => u.update_available).length;
      const last = meta.last_full_check ? `Last full check ${ago(meta.last_full_check)}.` : "No full check yet.";
      return `${n} update${n === 1 ? "" : "s"} waiting. ${last}`;
    };
    const summary = H("p", { class: "hint", text: summaryText() });
    const section = H("div", { class: "group ext-section", id: "updateSettings" },
      H("h2", { text: "Update checks" }),
      H("p", { class: "hint", text: "Looks at snap, flatpak and apt for newer versions of your apps. It only reads; it never installs anything. Apps installed by hand (AppImage, scripts) can't be checked yet. For apt, the answer is only as fresh as your last `sudo apt update`." }),
      H("div", { class: "ext-field" }, H("label", { for: "updateScan", text: "Check automatically" }), select),
      H("div", { class: "ext-row" }, now, status), summary);
    const logs = document.getElementById("logSettings");
    if (logs) logs.after(section); else host.querySelector("h2").after(section);
  }

  const prev = window.renderSettings;
  if (typeof prev === "function") {
    window.renderSettings = async function (...args) {
      try { return await prev.apply(this, args); }
      finally { try { await addUpdateSettings(); } catch (e) { console.error("update settings:", e); } }
    };
  }

  let pending = 0;
  const schedule = () => { clearTimeout(pending); pending = setTimeout(decorate, 80); };
  ["grid", "servicesGrid"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) new MutationObserver(schedule).observe(el, { childList: true, subtree: true });
  });
  refresh();
  setInterval(refresh, 30000);
})();

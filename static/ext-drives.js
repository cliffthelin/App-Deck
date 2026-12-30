/* Group apps by drive + a "Missing" tab grouped by drive.
 *
 * Loaded in <head>, BEFORE the page's own script, because the page asks for /api/apps as soon as it runs.
 * So the response is adjusted at the fetch level: apps whose launcher target is gone are taken out of the
 * normal views (they only appear under "Missing"), and in "Drive" mode each app's category is its drive,
 * so the page's existing grouping and chips show drives with no change to its code. */
(() => {
  "use strict";
  const { H, postJson, plural, store } = window.Ext;

  const MODE_KEY = "launcher.groupBy";
  let mode = store.get(MODE_KEY, "category") === "drive" ? "drive" : "category";
  let present = [];   // apps whose target exists
  let missing = [];   // apps whose target is gone
  let drives = [];    // per-drive summary from the server
  window.Ext.missingCount = () => missing.length;     // read by the filter sidebar
  window.Ext.groupMode = () => mode;                    // "category" or "drive"

  // A leading space sorts the system drive first (the page sorts categories alphabetically) and is invisible in HTML.
  const driveTitle = (d) => `${d.id === "/" ? " " : ""}${d.label} · ${d.mountpoint}`;
  const view = (apps) => (mode === "drive" ? apps.map((a) => ({ ...a, category: driveTitle(a.drive) })) : apps);

  function absorb(data) {
    const all = Array.isArray(data.apps) ? data.apps : [];
    present = all.filter((a) => a.exists !== false);
    missing = all.filter((a) => a.exists === false);
    drives = data.drives || [];
    return { ...data, apps: view(present) };
  }

  // ---- fetch hook (must be installed before the page script runs)
  const realFetch = window.fetch.bind(window);
  window.fetch = async (input, init) => {
    const res = await realFetch(input, init);
    const url = typeof input === "string" ? input : (input && input.url) || "";
    if (res.ok && /\/api\/(apps|rescan)(\?|$)/.test(url)) {
      try {
        const data = absorb(await res.clone().json());
        return new Response(JSON.stringify(data), { status: res.status, headers: { "Content-Type": "application/json" } });
      } catch (e) { return res; }
    }
    return res;
  };

  // ---- everything below needs the page's own functions, so it waits for the page script to have run
  function refreshViews() {
    state.apps = view(present);
    if (state.chip === "Missing" && !missing.length) state.chip = "All";
    renderChips();
    render();
    const c = document.getElementById("count");
    if (c) c.textContent = `${state.apps.length} apps · ${state.services.length} services` + (missing.length ? ` · ${missing.length} missing` : "");
  }

  function addToggle() {
    const toolbar = document.querySelector(".toolbar");
    if (!toolbar || document.getElementById("groupByToggle")) return;
    const mk = (value, label) => H("button", {
      class: "seg-btn", type: "button", text: label, "data-mode": value, "aria-pressed": String(mode === value),
      onclick: () => {
        if (mode === value) return;
        mode = value;
        store.set(MODE_KEY, mode);
        group.querySelectorAll(".seg-btn").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.mode === mode)));
        state.chip = "All";
        refreshViews();
      },
    });
    const group = H("div", { class: "seg", id: "groupByToggle", role: "group", "aria-label": "Group apps by" },
      H("span", { class: "seg-label", text: "Group by" }), mk("category", "Category"), mk("drive", "Drive"));
    toolbar.insertBefore(group, document.getElementById("count"));
  }

  function wrapPageFunctions() {
    const origChips = window.renderChips;
    window.renderChips = function (...args) {
      const out = origChips.apply(this, args);
      const nav = document.getElementById("chips");
      if (nav && missing.length) {
        nav.append(H("button", {
          class: `chip chip-missing ${state.chip === "Missing" ? "active" : ""}`, type: "button",
          "data-chip": "Missing", text: `Missing (${missing.length})`,
        }));
      }
      return out;
    };
    const origRender = window.render;
    window.render = async function (...args) {
      if (state.chip === "Missing") {
        const services = document.getElementById("servicesGrid");
        if (services) services.innerHTML = "";
        renderMissing();
        return undefined;
      }
      return origRender.apply(this, args);
    };
  }

  // ---- the Missing tab
  const REASON_TEXT = {
    drive_offline: "Drive offline: its drive is not attached or not mounted",
    file_missing: "File missing: the drive is there but the launcher's file is gone",
    command_not_found: "Command not found: nothing with this name is installed",
  };
  const REASON_ORDER = ["drive_offline", "file_missing", "command_not_found"];

  async function copy(text, btn) {
    const old = btn.textContent;
    try { await navigator.clipboard.writeText(text); btn.textContent = "Copied"; }
    catch (e) { btn.textContent = "Copy failed"; }
    setTimeout(() => { btn.textContent = old; }, 1400);
  }

  function missingRow(a) {
    const path = a.target || a.exec;
    const btn = H("button", { class: "btn btn-small", type: "button", text: "Copy path", "aria-label": `Copy missing path for ${a.name}` });
    btn.addEventListener("click", () => copy(path, btn));
    return H("div", { class: "missing-row" },
      H("div", { class: "missing-name", text: a.name }),
      H("code", { class: "missing-path", text: path }),
      H("div", { class: "missing-from", text: a.desktop_file ? `Listed by ${a.desktop_file}` : "" }),
      btn);
  }

  function driveSection(d) {
    const rows = missing.filter((a) => a.drive && a.drive.id === d.id);
    const byReason = (r) => rows.filter((a) => a.missing_reason === r);
    const pill = d.mounted
      ? H("span", { class: "pill pill-mounted", text: "Drive mounted" })
      : H("span", { class: "pill pill-offline", text: "Drive offline" });
    const sub = [d.mountpoint, d.device, d.fstype, d.owner ? `mounted by user ${d.owner}` : ""].filter(Boolean).join(" · ");
    const groups = REASON_ORDER.map((r) => {
      const list = byReason(r);
      if (!list.length) return null;
      return H("div", { class: "missing-group" },
        H("h3", { class: "missing-reason", text: `${REASON_TEXT[r]} (${list.length})` }),
        list.sort((x, y) => x.name.localeCompare(y.name)).map(missingRow));
    });
    return H("section", { class: "missing-drive" },
      H("div", { class: "missing-drive-head" }, H("h2", { text: d.label }), pill, H("span", { class: "missing-sub", text: sub })),
      groups);
  }

  function renderMissing() {
    const grid = document.getElementById("grid");
    if (!grid) return;
    // offline drives first, then the others A-Z
    const withMissing = drives.filter((d) => d.missing_count > 0)
      .sort((a, b) => (a.mounted - b.mounted) || a.label.localeCompare(b.label));
    const rescan = H("button", { class: "btn", type: "button", text: "Re-scan" });
    rescan.addEventListener("click", async () => {
      rescan.disabled = true; rescan.textContent = "Scanning…";
      await postJson("/api/rescan", {});          // absorbed by the fetch hook
      const r = await fetch("/api/apps");          // same data, through the hook, to refresh our lists
      await r.json();
      refreshViews();
    });
    const root = H("div", { class: "missing-view" },
      H("div", { class: "missing-intro" },
        H("p", { text: `${plural(missing.length, "launcher")} in your applications menu can't run right now. They are grouped by the drive they live on. Nothing here is deleted or changed; plug the drive back in, restore the file, or remove the .desktop entry yourself.` }),
        rescan),
      withMissing.map(driveSection));
    grid.replaceChildren(root);
  }

  function install() {
    if (typeof state === "undefined" || typeof render !== "function") return;
    addToggle();
    wrapPageFunctions();
    refreshViews();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", install);
  else install();
})();

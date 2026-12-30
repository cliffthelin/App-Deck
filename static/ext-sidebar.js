/* Filter sidebar: the filter chips become a vertical list of on/off toggles, and the groups can be managed.
 *
 *   nothing selected   -> a page of your top used apps (from the launch log: /api/frequent)
 *   All                -> every app and service
 *   one or more filters-> the union of those groups (Services adds the services section)
 *   Missing / Settings -> those pages (selecting one clears the others)
 *
 * "All" and the specific filters exclude each other. A search (see ext-search.js) narrows whatever is shown.
 *
 * Edit mode (Categories > Edit): create, rename and delete groups, and drag an app tile onto a group to move it.
 * Groups only exist in "Category" grouping; in "Drive" grouping the list is read-only (drives are not groups).
 * Hooks for ext-search.js live on window.Ext.hooks: takeover(), searchFilter(), leave(). */
(() => {
  "use strict";
  const { H, getJson, postJson, plural, toast } = window.Ext;
  const hooks = window.Ext.hooks;

  const VIEWS = new Set(["@settings", "@missing", "@help"]);
  const TOP_LIMIT = 24;
  const TOP_TTL_MS = 15000;
  const DRAG_TYPE = "application/x-launcher-app";

  let filters = new Set();           // empty = top used page
  let sidebar = null;
  let renderToken = 0;
  let top = { at: 0, items: [] };
  let priorRender = null;
  let editMode = false;
  let renaming = null;               // group name being renamed
  let confirmDelete = null;          // group name awaiting "really delete?"
  let customGroups = [];             // groups you created (kept even while empty)
  let groupsList = [];

  const groupsEditable = () => typeof window.Ext.groupMode !== "function" || window.Ext.groupMode() === "category";
  const label = (name) => name.trim() || "Other";

  // ------------------------------------------------------------------ groups: data + calls
  async function loadGroups() {
    try {
      groupsList = (await getJson("/api/groups")).groups || [];
      customGroups = groupsList.filter((g) => g.custom).map((g) => g.name);
    } catch (e) { /* keep what we had */ }
  }

  async function groupsCall(body, okText) {
    const r = await postJson("/api/groups", body);
    if (!r.ok) { toast(r.data.error || "That didn't work", true); return false; }
    if (okText) toast(okText);
    await loadGroups();
    if (typeof init === "function") await init();         // re-reads the apps (their group changed) and redraws everything
    return true;
  }

  function categories() {
    const counts = new Map();
    state.apps.forEach((a) => counts.set(a.category || "Other", (counts.get(a.category || "Other") || 0) + 1));
    if (groupsEditable()) customGroups.forEach((n) => { if (!counts.has(n)) counts.set(n, 0); });   // an empty group you made
    return [...counts.entries()].sort((a, b) => a[0].localeCompare(b[0], undefined, { sensitivity: "base" }));
  }

  const missingCount = () => (typeof window.Ext.missingCount === "function" ? window.Ext.missingCount() : 0);

  // ------------------------------------------------------------------ toggling
  const single = () => !!(window.Ext.body && window.Ext.body.single());
  function enforceSingle() {                                 // keep only the first selected category
    if (!single()) return;
    let seen = false;
    filters = new Set([...filters].filter((f) => f.startsWith("@") || (seen ? false : (seen = true))));
  }

  function toggle(name) {
    if (hooks.leave) hooks.leave();                          // picking a filter leaves Discover / Assistant
    if (VIEWS.has(name)) {
      filters = filters.has(name) ? new Set() : new Set([name]);
    } else if (name === "@all") {
      filters = filters.has("@all") ? new Set() : new Set(["@all"]);
    } else {
      const next = new Set([...filters].filter((f) => f !== "@all" && !VIEWS.has(f)));
      const wasOn = next.has(name);
      if (single() && !name.startsWith("@")) [...next].forEach((f) => { if (!f.startsWith("@")) next.delete(f); });   // one category at a time
      if (wasOn) next.delete(name); else next.add(name);
      filters = next;
    }
    renderSidebar();
    render();
  }

  function pruneFilters() {
    const known = new Set(["@all", "@services", "@settings", "@help", ...categories().map(([c]) => c)]);
    if (missingCount() > 0) known.add("@missing");
    const kept = new Set([...filters].filter((f) => known.has(f)));
    if (kept.size !== filters.size) filters = kept;          // e.g. after switching Category <-> Drive grouping
  }

  // ------------------------------------------------------------------ building the list
  function toggleButton(name, text, count, extraClass = "") {
    const on = filters.has(name);
    return H("button", {
      type: "button", class: `filter-btn ${extraClass}`.trim(), "aria-pressed": String(on), "data-filter": name,
      onclick: () => toggle(name),
    },
    H("span", { class: "filter-mark", "aria-hidden": "true", text: "✓" }),
    H("span", { class: "filter-name", text }),
    count != null ? H("span", { class: "filter-count", text: String(count) }) : null);
  }

  function renameBox(name) {
    const input = H("input", { type: "text", class: "filter-input", value: name, maxlength: "40", "aria-label": `New name for ${name}` });
    let done = false;
    const finish = async (save) => {
      if (done) return;
      done = true;
      const next = input.value.trim();
      renaming = null;
      if (save && next && next !== name) {
        const wasOn = filters.has(name);
        if (await groupsCall({ action: "rename", name, new_name: next }, `Renamed to “${next}”`)) {
          if (wasOn) { filters.delete(name); filters.add(next); }
        }
      }
      renderSidebar();
    };
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") finish(true);
      else if (e.key === "Escape") finish(false);
    });
    input.addEventListener("blur", () => finish(false));
    setTimeout(() => { input.focus(); input.select(); }, 0);
    return H("div", { class: "filter-row editing" }, input);
  }

  function deleteConfirm(name, count) {
    return H("div", { class: "filter-row confirm", role: "alertdialog", "aria-label": `Delete ${name}?` },
      H("p", { class: "filter-confirm-text", text: `Delete “${name}”? Its ${plural(count, "app")} move back to where they came from.` }),
      H("div", { class: "filter-confirm-actions" },
        H("button", { type: "button", class: "btn btn-small danger", text: "Delete", onclick: async () => {
          confirmDelete = null;
          filters.delete(name);
          await groupsCall({ action: "delete", name }, `Deleted “${name}”`);
          renderSidebar();
        } }),
        H("button", { type: "button", class: "btn btn-small", text: "Cancel", onclick: () => { confirmDelete = null; renderSidebar(); } })));
  }

  function categoryRow(name, count) {
    if (renaming === name) return renameBox(name);
    if (confirmDelete === name) return deleteConfirm(name, count);
    const row = H("div", { class: "filter-row", "data-group": name });
    row.append(toggleButton(name, label(name), count));
    if (editMode && groupsEditable()) {
      row.append(
        H("button", { type: "button", class: "filter-act", title: `Rename ${label(name)}`, "aria-label": `Rename ${label(name)}`, text: "✎",
          onclick: () => { renaming = name; renderSidebar(); } }),
        name === "Other" ? null : H("button", { type: "button", class: "filter-act danger", title: `Delete ${label(name)}`, "aria-label": `Delete ${label(name)}`, text: "🗑",
          onclick: () => { confirmDelete = name; renderSidebar(); } }));
      wireDrop(row, name);
    }
    return row;
  }

  function newGroupRow() {
    const input = H("input", { type: "text", class: "filter-input", maxlength: "40", placeholder: "New group…", "aria-label": "Name for a new group" });
    const add = async () => {
      const name = input.value.trim();
      if (!name) return;
      if (await groupsCall({ action: "create", name }, `Created “${name}”`)) { input.value = ""; renderSidebar(); }
    };
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") add(); });
    return H("div", { class: "filter-row new-group" }, input,
      H("button", { type: "button", class: "filter-act", title: "Create the group", "aria-label": "Create the group", text: "＋", onclick: add }));
  }

  function autoRow() {
    const row = H("div", { class: "filter-row auto-drop" },
      H("span", { class: "filter-auto", text: "↩ Drop here: back to its original group" }));
    wireDrop(row, "");
    return row;
  }

  function renderSidebar() {
    if (!sidebar || typeof state === "undefined") return;
    pruneFilters();
    const cats = categories();
    const editable = groupsEditable();
    if (!editable && editMode) editMode = false;
    const titleRow = H("div", { class: "filter-group-title row" }, H("span", { text: "Categories" }),
      editable ? H("button", { type: "button", class: "filter-edit", "aria-pressed": String(editMode), text: editMode ? "Done" : "Edit",
        title: editMode ? "Finish editing groups" : "Create, rename or delete groups, or drag apps between them",
        onclick: () => { editMode = !editMode; renaming = confirmDelete = null; renderSidebar(); markDraggable(); } }) : null);
    const missingN = missingCount();
    sidebar.replaceChildren(
      H("div", { class: "filter-group" },
        H("div", { class: "filter-row" }, toggleButton("@all", "All", state.apps.length)),
        H("div", { class: "filter-row" }, toggleButton("@services", "Services", state.services.length))),
      titleRow,
      // replaceChildren is the native method: a null argument would be inserted as the text "null".
      ...(editMode ? [H("p", { class: "filter-help", text: "Drag an app tile onto a group to move it, or choose a group in the app's details." })] : []),
      H("div", { class: "filter-group", id: "filterCategories" }, cats.map(([c, n]) => categoryRow(c, n)),
        editMode && editable ? [newGroupRow(), autoRow()] : []),
      H("div", { class: "filter-group-title", text: "Pages" }),
      H("div", { class: "filter-group" },
        missingN > 0 ? H("div", { class: "filter-row" }, toggleButton("@missing", "Missing", missingN, "filter-missing")) : null,
        H("div", { class: "filter-row" }, toggleButton("@settings", "Settings", null)),
        H("div", { class: "filter-row" }, toggleButton("@help", "Help", null))));
  }

  // ------------------------------------------------------------------ drag an app onto a group
  function markDraggable() {
    document.querySelectorAll(".tile2").forEach((t) => {
      if (editMode && groupsEditable() && t.dataset.tileKind === "app") t.setAttribute("draggable", "true");
      else t.removeAttribute("draggable");
    });
    document.body.classList.toggle("groups-editing", editMode && groupsEditable());
  }

  function wireDrop(row, group) {
    row.addEventListener("dragover", (e) => {
      if (![...e.dataTransfer.types].includes(DRAG_TYPE)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = "move";
      row.classList.add("drop-target");
    });
    row.addEventListener("dragleave", () => row.classList.remove("drop-target"));
    row.addEventListener("drop", async (e) => {
      row.classList.remove("drop-target");
      const id = e.dataTransfer.getData(DRAG_TYPE);
      if (!id) return;
      e.preventDefault();
      const app = state.apps.find((a) => a.id === id);
      await groupsCall({ action: "move", app_id: id, group },
        group ? `Moved ${app ? app.name : "the app"} to “${group}”` : `${app ? app.name : "The app"} is back in its original group`);
    });
  }

  document.addEventListener("dragstart", (e) => {
    const tile = e.target.closest && e.target.closest(".tile2");
    if (!tile || !editMode || tile.dataset.tileKind !== "app") return;
    e.dataTransfer.setData(DRAG_TYPE, tile.dataset.tileId);
    e.dataTransfer.effectAllowed = "move";
    tile.classList.add("dragging");
  });
  document.addEventListener("dragend", () => document.querySelectorAll(".dragging, .drop-target").forEach((n) => n.classList.remove("dragging", "drop-target")));

  // ------------------------------------------------------------------ the top used page
  async function fetchTop() {
    try {
      top = { at: Date.now(), items: (await getJson(`/api/frequent?limit=${TOP_LIMIT}`)).items || [] };
    } catch (e) { /* keep the last list */ }
    return top.items;
  }

  function paintTop(items) {
    const grid = document.getElementById("grid");
    const services = document.getElementById("servicesGrid");
    const section = document.querySelector("section.services");
    if (services) services.innerHTML = "";
    if (section) section.hidden = true;
    const tiles = items
      .map((f) => ({ f, app: (f.kind === "service" ? state.services : state.apps).find((x) => x.id === f.id) }))
      .filter((x) => x.app);
    if (!tiles.length) {
      grid.innerHTML = `<div class="top-empty"><h2>Top used</h2><p>Open a few apps and the ones you use most will appear here. Pick a filter on the left to browse everything.</p></div>`;
      return;
    }
    const note = H("p", { class: "top-note", text: "Your most used first. Pick one or more filters on the left to browse by category, or turn on All." });
    grid.innerHTML = `<div class="group"><h2>Top used</h2><div class="top-note-slot"></div><div class="grid">${tiles.map((x) => cardHTML(x.app, x.f.kind)).join("")}</div></div>`;
    grid.querySelector(".top-note-slot").replaceWith(note);
  }

  async function renderTop(token) {
    if (top.items.length) paintTop(top.items);               // instantly, from the last list we had
    if (top.items.length && Date.now() - top.at < TOP_TTL_MS) return;
    const items = await fetchTop();                          // then refresh it
    if (token !== renderToken) return;                       // the user already picked something else
    paintTop(items);
  }

  // ------------------------------------------------------------------ wrapping the page's render()
  function showServices(show) {
    const section = document.querySelector("section.services");
    if (section) section.hidden = !show;
    if (!show) { const g = document.getElementById("servicesGrid"); if (g) g.innerHTML = ""; }
  }

  async function filteredRender(...args) {
    const token = ++renderToken;
    renderSidebar();
    if (hooks.takeover && await hooks.takeover(token)) return undefined;     // Discover / Assistant draw their own page
    if (token !== renderToken) return undefined;
    if (filters.has("@help") && window.Ext.help) {            // the Help page draws its own content (guides + checks)
      showServices(false);
      window.Ext.help.mount(document.getElementById("grid"));
      return undefined;
    }
    if (filters.has("@settings") || filters.has("@missing")) {
      state.chip = filters.has("@settings") ? "Settings" : "Missing";
      showServices(false);
      return priorRender.apply(this, args);                  // the page's settings view / the Missing page
    }
    const sf = hooks.searchFilter ? await hooks.searchFilter() : null;        // {active, apps:Set, services:Set} or null
    if (token !== renderToken) return undefined;
    const searching = !!(sf && sf.active);
    if (!filters.size && !searching) { state.chip = "All"; return renderTop(token); }

    const wantAll = filters.has("@all") || (!filters.size && searching);
    const cats = [...filters].filter((f) => !f.startsWith("@"));
    const wantServices = wantAll || filters.has("@services");
    const savedApps = state.apps, savedServices = state.services, savedQuery = state.query;
    let apps = wantAll ? savedApps : savedApps.filter((a) => cats.includes(a.category));
    let services = savedServices;
    if (searching) { apps = apps.filter((a) => sf.apps.has(a.id)); services = services.filter((s) => sf.services.has(s.id)); }
    state.apps = apps;
    state.services = services;
    state.query = "";                                         // the page's own text filter is replaced by ours
    state.chip = !wantAll && cats.length === 0 ? "Services" : "All";   // "Services" = only the services section
    let done;
    try { done = priorRender.apply(this, args); }             // draws synchronously (no awaits on this path)
    finally { state.apps = savedApps; state.services = savedServices; state.query = savedQuery; }
    showServices(wantServices);
    markDraggable();
    return done;
  }

  function trackHeaderHeight() {
    const header = document.querySelector("header");
    if (!header || typeof ResizeObserver === "undefined") return;
    const set = () => document.documentElement.style.setProperty("--header-h", `${Math.round(header.getBoundingClientRect().height)}px`);
    new ResizeObserver(set).observe(header);
    set();
  }

  async function install() {
    if (typeof state === "undefined" || typeof render !== "function") return;
    const chips = document.getElementById("chips");
    const main = document.querySelector("main");
    if (!chips || !main) return;

    sidebar = H("nav", { id: "filterSidebar", "aria-label": "Filters" });
    const layout = H("div", { class: "layout" }, sidebar);
    chips.before(layout);
    layout.append(main);
    chips.hidden = true;                                   // the old chip row is replaced by the sidebar

    priorRender = window.render;
    window.render = filteredRender;
    window.renderChips = renderSidebar;                    // the page (and ext-drives) call this to refresh the filter list
    // tiles that appear later (search, filters) must be draggable while editing
    ["grid", "servicesGrid"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) new MutationObserver(() => { if (editMode) markDraggable(); }).observe(el, { childList: true, subtree: true });
    });
    window.Ext.sidebar = {
      selectedCount: () => filters.size,
      clearFilters: () => { filters = new Set(); renderSidebar(); },
      getFilters: () => [...filters],
      setFilters: (list) => { filters = new Set(Array.isArray(list) ? list : []); pruneFilters(); enforceSingle(); renderSidebar(); },
      normalize: () => { enforceSingle(); renderSidebar(); },
      groupNames: () => categories().map(([c]) => c),
      refreshGroups: loadGroups,
    };
    trackHeaderHeight();
    await loadGroups();
    renderSidebar();
    render();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", install);
  else install();
})();

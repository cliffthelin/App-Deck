/* How the body shows the categories, with a gear at its top right.
 *
 *   Arrangement  Stacked        categories stacked top to bottom, the apps of each side by side (scroll down for more)
 *                Side by side   categories side by side, the apps of each stacked (scroll across for more)
 *   Fit          Stacked: the apps wrap to the width of the window, so nothing scrolls sideways.
 *                Side by side: every category is sized to the height of the window, tiles shrink or form extra
 *                columns, so nothing scrolls up and down.
 *                Off: stacked categories become one scrolling strip each; side-by-side columns keep a fixed tile size.
 *   One at a time  the sidebar's categories switch each other off, and the body shows just the one you picked.
 *
 * Saved as the "body" setting (server-side, so it is part of Export / Import), cached in this browser so the page
 * does not flash the old arrangement while it loads. */
(() => {
  "use strict";
  const { H, getJson, postJson, store } = window.Ext;

  const DEFAULTS = { flow: "rows", fit: true, single: false };
  const KEY = "appdeck.body";
  const GAP = 14, MIN_TILE = 112, MAX_TILE = 220, FIXED_TILE = 200;

  const valid = (v) => {
    const out = { ...DEFAULTS };
    if (v && typeof v === "object") {
      if (v.flow === "rows" || v.flow === "columns") out.flow = v.flow;
      if (typeof v.fit === "boolean") out.fit = v.fit;
      if (typeof v.single === "boolean") out.single = v.single;
    }
    return out;
  };
  let body = (() => { try { return valid(JSON.parse(store.get(KEY, "null"))); } catch (e) { return { ...DEFAULTS }; } })();
  const listeners = [];
  let main = null, grid = null, saveTimer = 0, raf = 0;

  // ------------------------------------------------------------------ marking and fitting
  // Only a list of categories is arranged: the Settings, Help and Discover pages draw other things into the same box.
  function isCategoryList() {
    const kids = [...grid.children];
    return kids.length > 0 && kids.every((c) => c.classList.contains("group") && c.querySelector(":scope > .grid"));
  }

  function availableHeight() {
    const s = window.Ext.layout && window.Ext.layout.scroller();
    const cs = getComputedStyle(main);
    const pad = parseFloat(cs.paddingTop) + parseFloat(cs.paddingBottom);
    const box = s ? s.clientHeight : window.innerHeight - main.getBoundingClientRect().top - 8;
    return Math.max(0, box - pad);
  }

  // the fewest columns (so the narrowest category) in which the tiles still fit the height at a readable size
  function fitGroup(group, gridEl, avail) {
    const n = gridEl ? gridEl.children.length : 0;
    if (!n) return;
    const head = gridEl.getBoundingClientRect().top - group.getBoundingClientRect().top + 6;
    const room = Math.max(MIN_TILE, avail - head);
    let rows = 1, tile = MIN_TILE;
    for (let c = 1; c <= n; c++) {
      const r = Math.ceil(n / c);
      const s = Math.floor(Math.min(MAX_TILE, (room - (r - 1) * GAP) / r));
      if (s >= MIN_TILE) { rows = r; tile = s; break; }
      if (c === n) { rows = Math.max(1, Math.floor((room + GAP) / (MIN_TILE + GAP))); tile = MIN_TILE; }
    }
    group.style.setProperty("--rows", String(rows));
    group.style.setProperty("--tile", `${tile}px`);
  }

  function update() {
    raf = 0;
    if (!main || !grid) return;
    document.documentElement.dataset.single = body.single ? "1" : "";
    main.dataset.flow = body.flow;
    main.dataset.fit = body.fit ? "1" : "0";
    main.style.setProperty("--main-w", `${main.clientWidth}px`);
    const listing = isCategoryList();
    const wrapper = grid.parentElement;
    for (const el of [grid, wrapper]) { if (listing) el.dataset.cats = ""; else delete el.dataset.cats; }
    const services = document.querySelector("section.services");
    const svcGrid = services && services.querySelector("#servicesGrid > .grid");
    const svcListing = !!(svcGrid && !services.hidden && svcGrid.children.length);
    if (services) { if (svcListing) services.dataset.cats = ""; else delete services.dataset.cats; }
    if (body.flow === "columns" && body.fit) {
      const avail = availableHeight();
      if (listing) [...grid.children].forEach((g) => fitGroup(g, g.querySelector(":scope > .grid"), avail));
      if (svcListing) fitGroup(services, svcGrid, avail);
    }
  }
  const schedule = () => { if (!raf) raf = requestAnimationFrame(update); };

  // ------------------------------------------------------------------ the setting
  function save() {
    store.set(KEY, JSON.stringify(body));
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => postJson("/api/settings", { body }).catch(() => {}), 250);
  }

  function change(patch) {
    const wasSingle = body.single;
    body = valid({ ...body, ...patch });
    update();
    save();
    listeners.forEach((fn) => fn());
    if (body.single && !wasSingle && window.Ext.sidebar) { window.Ext.sidebar.normalize(); if (typeof render === "function") render(); }
    else if (patch.single === false && wasSingle && typeof render === "function") render();
  }

  // ------------------------------------------------------------------ the controls (gear panel and Settings page)
  const FLOW_TEXT = {
    rows: { name: "Stacked", mark: "☰", hint: "Categories one under another, their apps side by side. Scroll down for more." },
    columns: { name: "Side by side", mark: "⫼", hint: "Categories next to each other, their apps stacked. Scroll across for more." },
  };
  const fitText = () => (body.flow === "columns"
    ? "Fit to the screen height: nothing scrolls up and down; tiles resize or form extra columns."
    : "Fit to the screen width: apps wrap so nothing scrolls sideways. Off gives each category one scrolling strip.");

  function controls(onChange) {
    const flowButtons = Object.keys(FLOW_TEXT).map((f) => H("button", {
      type: "button", role: "radio", "data-flow": f, "aria-checked": String(body.flow === f),
      onclick: () => change({ flow: f }),
    }, H("span", { "aria-hidden": "true", text: FLOW_TEXT[f].mark }), H("span", { text: FLOW_TEXT[f].name })));
    const hint = H("p", { class: "dock-pop-note", text: FLOW_TEXT[body.flow].hint });
    const check = (id, label, on, handler) => {
      const box = H("input", { type: "checkbox", id });
      box.checked = on;                                        // a property: setAttribute("checked", false) would still tick it
      box.addEventListener("change", () => handler(box.checked));
      return H("label", { class: "dock-check", for: id }, box, H("span", { text: label }));
    };
    const fitBox = check("body_fit", "Fit categories to the screen", body.fit, (v) => change({ fit: v }));
    const fitNote = H("p", { class: "dock-pop-note", text: fitText() });
    const singleBox = check("body_single", "Show one category at a time", body.single, (v) => change({ single: v }));
    const singleNote = H("p", { class: "dock-pop-note", text: "Picking a category in the sidebar switches the others off, and the body shows only that one." });
    const refresh = () => {
      flowButtons.forEach((b) => b.setAttribute("aria-checked", String(body.flow === b.dataset.flow)));
      hint.textContent = FLOW_TEXT[body.flow].hint;
      fitNote.textContent = fitText();
      fitBox.querySelector("input").checked = body.fit;
      singleBox.querySelector("input").checked = body.single;
      if (onChange) onChange();
    };
    listeners.push(refresh);
    return [
      H("p", { class: "dock-pop-label", text: "Arrangement" }),
      H("div", { class: "dock-seg", role: "radiogroup", "aria-label": "Arrangement of categories" }, flowButtons), hint,
      H("p", { class: "dock-pop-label dock-gap", text: "Size" }), fitBox, fitNote,
      H("p", { class: "dock-pop-label dock-gap", text: "Categories" }), singleBox, singleNote,
    ];
  }

  function openPanel(anchor) {
    const L = window.Ext.layout;
    if (!L) return;
    const nodes = controls(() => L.place());
    L.panel("body", anchor, "Body settings", [...nodes,
      H("div", { class: "dock-pop-row" }, H("button", { type: "button", class: "btn btn-small", text: "Reset", onclick: () => change({ ...DEFAULTS }) }))]);
  }

  async function addSettingsSection() {
    const host = document.querySelector("#grid .group");
    if (!host || document.getElementById("bodySettings")) return;
    const section = H("div", { class: "group ext-section", id: "bodySettings" },
      H("h2", { text: "Body" }),
      H("p", { class: "hint", text: "How the categories are arranged in the main area. The gear at the top right of the body has the same choices. Saved as you change it." }),
      ...controls(null),
      H("div", { class: "ext-row" }, H("button", { type: "button", class: "btn", text: "Reset", onclick: () => change({ ...DEFAULTS }) })));
    const anchor = document.getElementById("layoutSettings") || document.getElementById("pollSettings");
    if (anchor) anchor.after(section); else host.querySelector("h2").after(section);
  }

  // ------------------------------------------------------------------ start
  function install() {
    main = document.querySelector(".layout > main") || document.querySelector("main");
    grid = document.getElementById("grid");
    if (!main || !grid || !window.Ext.layout) return;
    const bar = H("div", { class: "body-bar" }, window.Ext.layout.gear("Body", openPanel));
    main.prepend(bar);

    new MutationObserver(schedule).observe(grid, { childList: true });
    const services = document.getElementById("servicesGrid");
    if (services) new MutationObserver(schedule).observe(services, { childList: true });
    if (typeof ResizeObserver !== "undefined") new ResizeObserver(schedule).observe(main);
    window.addEventListener("resize", schedule);
    update();

    // the server's copy is the truth (it follows you across browsers and comes back with Import)
    getJson("/api/settings").then((r) => {
      const server = valid(r.settings && r.settings.body);
      if (JSON.stringify(server) !== JSON.stringify(body)) {
        body = server; store.set(KEY, JSON.stringify(body));
        listeners.forEach((fn) => fn());
        if (window.Ext.sidebar) window.Ext.sidebar.normalize();
        update();
        if (typeof render === "function") render();
      }
    }).catch(() => {});

    const prev = window.renderSettings;
    if (typeof prev === "function") {
      window.renderSettings = async function (...args) {
        try { return await prev.apply(this, args); }
        finally { try { await addSettingsSection(); } catch (e) { console.error("body section:", e); } }
      };
    }
  }

  window.Ext.body = { get: () => ({ ...body }), single: () => body.single, change };
  document.documentElement.dataset.single = body.single ? "1" : "";

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", install);
  else install();
})();

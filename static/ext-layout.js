/* Docking and the gear on each bar.
 *
 * The header bar and the filter sidebar can each be docked to the top, bottom, left or right edge of the window, like a
 * desktop taskbar. The choice is the "layout" setting (saved on the server, so it is part of Export/Import, and kept in
 * this browser too so the page does not flash the old layout while it loads). Each bar has a gear at its end that opens
 * a small panel with the position; Settings > Layout has the same choices. On narrow screens the page just stacks. */
(() => {
  "use strict";
  const { H, getJson, postJson, store } = window.Ext;

  const POSITIONS = ["top", "bottom", "left", "right"];
  const DEFAULTS = { header: "top", sidebar: "left" };
  const TITLES = { header: "Header", sidebar: "Sidebar" };
  const LABELS = { top: "Top", bottom: "Bottom", left: "Left", right: "Right" };
  const MARKS = { top: "▲", bottom: "▼", left: "◀", right: "▶" };
  const SIDE_WIDTH = { header: 270, sidebar: 232 };       // column width when a bar is docked left or right
  const ORDER = ["header", "sidebar"];                    // on a shared edge the header is outermost
  const KEY = "appdeck.layout";
  const GEAR = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>';

  const valid = (v) => {
    const out = { ...DEFAULTS };
    if (v && typeof v === "object") for (const k of ORDER) if (POSITIONS.includes(v[k])) out[k] = v[k];
    return out;
  };
  let layout = (() => { try { return valid(JSON.parse(store.get(KEY, "null"))); } catch (e) { return { ...DEFAULTS }; } })();
  const listeners = [];
  let shell = null, header = null, sidebar = null, main = null;
  let pop = null, popFor = null, popAnchor = null, saveTimer = 0;

  // ------------------------------------------------------------------ placing the parts
  function apply() {
    if (!shell) return;
    const els = { header, sidebar };
    const edge = (pos) => ORDER.filter((k) => layout[k] === pos);          // outermost first
    const top = edge("top"), bottom = edge("bottom"), left = edge("left"), right = edge("right");
    const midRow = top.length + 1, midCol = left.length + 1;
    shell.style.setProperty("--dock-rows", [...top.map(() => "auto"), "minmax(0, 1fr)", ...bottom.map(() => "auto")].join(" "));
    shell.style.setProperty("--dock-cols", [...left.map((k) => `${SIDE_WIDTH[k]}px`), "minmax(0, 1fr)", ...right.map((k) => `${SIDE_WIDTH[k]}px`)].join(" "));
    const put = (el, dock, row, col) => { el.dataset.dock = dock; el.style.setProperty("--row", row); el.style.setProperty("--col", col); };
    put(main, "main", midRow, midCol);
    top.forEach((k, i) => put(els[k], "top", i + 1, "1 / -1"));
    bottom.forEach((k, i) => put(els[k], "bottom", midRow + bottom.length - i, "1 / -1"));
    left.forEach((k, i) => put(els[k], "left", midRow, i + 1));
    right.forEach((k, i) => put(els[k], "right", midRow, midCol + right.length - i));
    listeners.forEach((fn) => fn());
  }

  function save() {
    store.set(KEY, JSON.stringify(layout));
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => postJson("/api/settings", { layout }).catch(() => {}), 250);
  }

  function set(section, pos) {
    if (!ORDER.includes(section) || !POSITIONS.includes(pos) || layout[section] === pos) return;
    layout = { ...layout, [section]: pos };
    apply();
    save();
  }

  function reset() {
    layout = { ...DEFAULTS };
    apply();
    save();
  }

  // ------------------------------------------------------------------ the gear + its panel
  const narrow = () => window.matchMedia("(max-width: 900px)").matches;

  function closePop(refocus) {
    if (!pop) return;
    pop.remove();
    document.removeEventListener("keydown", onKey, true);
    document.removeEventListener("pointerdown", onOutside, true);
    window.removeEventListener("resize", place);
    const anchor = popAnchor;
    pop = popFor = popAnchor = null;
    if (anchor) anchor.setAttribute("aria-expanded", "false");
    if (refocus && anchor) anchor.focus();
  }
  function onKey(e) { if (e.key === "Escape") { e.stopPropagation(); closePop(true); } }
  function onOutside(e) { if (pop && !pop.contains(e.target) && !(popAnchor && popAnchor.contains(e.target))) closePop(false); }

  function place() {
    if (!pop || !popAnchor) return;
    const r = popAnchor.getBoundingClientRect();
    const w = pop.offsetWidth, h = pop.offsetHeight, m = 8;
    let left = r.left + r.width / 2 > window.innerWidth / 2 ? r.right - w : r.left;
    let topPx = r.bottom + m;
    if (topPx + h > window.innerHeight - m) topPx = Math.max(m, r.top - h - m);       // no room below: open upwards
    pop.style.left = `${Math.max(m, Math.min(left, window.innerWidth - w - m))}px`;
    pop.style.top = `${topPx}px`;
  }

  // a small panel under (or over) a gear: a title and whatever nodes the caller built
  function openPanel(id, anchor, title, nodes) {
    if (pop && popFor === id) return closePop(true);
    closePop(false);
    popFor = id; popAnchor = anchor;
    anchor.setAttribute("aria-expanded", "true");
    pop = H("div", { class: "dock-pop", role: "dialog", "aria-label": title }, H("p", { class: "dock-pop-title", text: title }), ...nodes);
    document.body.append(pop);
    place();
    document.addEventListener("keydown", onKey, true);
    document.addEventListener("pointerdown", onOutside, true);
    window.addEventListener("resize", place);
    const first = pop.querySelector('[aria-checked="true"], input, button');
    if (first) first.focus();
  }

  function openPop(section, anchor) {
    const buttons = POSITIONS.map((p) => H("button", {
      type: "button", role: "radio", "data-pos": p, "aria-checked": String(layout[section] === p),
      onclick: () => { set(section, p); refresh(); requestAnimationFrame(place); },
    }, H("span", { "aria-hidden": "true", text: MARKS[p] }), H("span", { text: LABELS[p] })));
    const refresh = () => buttons.forEach((b) => b.setAttribute("aria-checked", String(layout[section] === b.dataset.pos)));
    openPanel(section, anchor, `${TITLES[section]} settings`, [
      H("p", { class: "dock-pop-label", text: "Position" }),
      H("div", { class: "dock-seg", role: "radiogroup", "aria-label": `${TITLES[section]} position` }, buttons),
      narrow() ? H("p", { class: "dock-pop-note", text: "This screen is narrow, so the bars stack. Your choice applies on a wider window." }) : null,
      H("div", { class: "dock-pop-row" },
        H("button", { type: "button", class: "btn btn-small", text: "Reset layout", onclick: () => { reset(); refresh(); requestAnimationFrame(place); } }))]);
  }

  // a gear button; `open(button)` is called when it is pressed
  function gearButton(label, open) {
    const b = H("button", { type: "button", class: "dock-gear", title: `${label} settings`, "aria-label": `${label} settings`,
      "aria-haspopup": "dialog", "aria-expanded": "false" });
    b.innerHTML = GEAR;                       // a constant string, never data
    b.addEventListener("click", () => open(b));
    return b;
  }

  // the sidebar redraws itself often (replaceChildren), so keep its gear as the last child
  function keepSidebarGear() {
    let gear = null;
    const ensure = () => {
      if (!gear) gear = gearButton(TITLES.sidebar, (b) => openPop("sidebar", b));
      if (sidebar.lastElementChild !== gear) sidebar.append(gear);
    };
    new MutationObserver(ensure).observe(sidebar, { childList: true });
    ensure();
  }

  // ------------------------------------------------------------------ Settings > Layout
  async function addSettingsSection() {
    const host = document.querySelector("#grid .group");
    if (!host || document.getElementById("layoutSettings")) return;
    const selects = {};
    const row = (section) => {
      const sel = H("select", { id: `layout_${section}` }, POSITIONS.map((p) => H("option", { value: p, text: LABELS[p] })));
      sel.value = layout[section];
      sel.addEventListener("change", () => set(section, sel.value));
      selects[section] = sel;
      return H("div", { class: "ext-field" }, H("label", { for: sel.id, text: `${TITLES[section]} position` }), sel);
    };
    const sync = () => { for (const k of ORDER) if (selects[k] && selects[k].isConnected) selects[k].value = layout[k]; };
    listeners.push(sync);
    const section = H("div", { class: "group ext-section", id: "layoutSettings" },
      H("h2", { text: "Layout" }),
      H("p", { class: "hint", text: "Dock the header bar and the filter sidebar to any edge of the window, like a desktop taskbar. The gear at the end of each bar does the same. Saved as you change it." }),
      row("header"), row("sidebar"),
      H("div", { class: "ext-row" }, H("button", { type: "button", class: "btn", text: "Reset layout", onclick: reset })));
    const anchor = document.getElementById("pollSettings");
    if (anchor) anchor.before(section); else host.querySelector("h2").after(section);
  }

  // ------------------------------------------------------------------ start
  const scroller = () => {
    const m = document.querySelector(".layout[data-shell] > main");
    return m && /auto|scroll/.test(getComputedStyle(m).overflowY) ? m : null;
  };

  function install() {
    shell = document.querySelector(".layout");
    header = document.querySelector("header");
    sidebar = document.getElementById("filterSidebar");
    main = shell && shell.querySelector("main");
    if (!shell || !header || !sidebar || !main) return;       // an older page without the sidebar: nothing to dock
    shell.prepend(header);
    shell.dataset.shell = "";
    const footer = document.querySelector("body > footer");
    if (footer) main.append(footer);                          // the docked area fills the window: the footer scrolls with the content
    const toolbar = header.querySelector(".toolbar");
    if (toolbar) toolbar.append(gearButton(TITLES.header, (b) => openPop("header", b)));
    keepSidebarGear();
    apply();

    // the server's copy is the truth (it follows you across browsers and comes back with Import)
    getJson("/api/settings").then((r) => {
      const server = valid(r.settings && r.settings.layout);
      if (JSON.stringify(server) !== JSON.stringify(layout)) { layout = server; store.set(KEY, JSON.stringify(layout)); apply(); }
    }).catch(() => {});

    const prev = window.renderSettings;
    if (typeof prev === "function") {
      window.renderSettings = async function (...args) {
        try { return await prev.apply(this, args); }
        finally { try { await addSettingsSection(); } catch (e) { console.error("layout section:", e); } }
      };
    }
  }

  window.Ext.layout = {
    get: () => ({ ...layout }), set, reset, scroller, panel: openPanel, gear: gearButton, place: () => requestAnimationFrame(place),
    scrollTop: () => { const s = scroller(); if (s) s.scrollTop = 0; else window.scrollTo({ top: 0 }); },
  };

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", install);
  else install();
})();

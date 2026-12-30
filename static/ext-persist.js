/* Remembers where you left off, and puts you back there.
 *
 * What is remembered (saved on the server as the "ui_state" setting, so it survives closing the browser, clearing
 * its data, or opening the page from another browser): the sidebar selection (a group, Settings, Help ...), the
 * search text, and how far down the page you were. Changes are saved a moment after they happen, and once more when
 * the tab is hidden or closed. Nothing is saved until the old state has been restored, so opening the page never
 * overwrites it with an empty one. */
(() => {
  "use strict";
  const { getJson } = window.Ext;

  const SAVE_DELAY_MS = 800;
  let ready = false;
  let timer = 0;
  let lastSent = "";

  // the page scrolls inside the middle panel once the bars are docked (see ext-layout.js), otherwise the window does
  const scroller = () => (window.Ext.layout ? window.Ext.layout.scroller() : null);
  const scrollPos = () => { const s = scroller(); return s ? s.scrollTop : (window.scrollY || 0); };
  const scrollTo = (y) => { const s = scroller(); if (s) s.scrollTop = y; else window.scrollTo(0, y); };

  const current = () => {
    const sidebar = window.Ext.sidebar, search = window.Ext.search;
    const mode = search ? search.mode() : "name";
    const body = {
      filters: sidebar ? sidebar.getFilters() : [],
      query: search && (mode === "name" || mode === "desc") ? search.query().slice(0, 200) : "",
      scroll: Math.max(0, Math.round(scrollPos())),
    };
    if (mode === "name" || mode === "desc") body.search_mode = mode;
    return body;
  };

  function send(keepalive) {
    if (!ready) return;
    const ui_state = current();
    const text = JSON.stringify({ ui_state });
    if (text === lastSent) return;
    lastSent = text;
    fetch("/api/settings", { method: "POST", keepalive: !!keepalive, headers: { "Content-Type": "application/json" }, body: text })
      .catch(() => { lastSent = ""; });                          // try again with the next change
  }

  function schedule() {
    if (!ready) return;
    clearTimeout(timer);
    timer = setTimeout(() => send(false), SAVE_DELAY_MS);
  }

  const waitFor = (test, ms = 10000) => new Promise((resolve) => {
    const t0 = Date.now();
    const tick = () => (test() ? resolve(true) : Date.now() - t0 > ms ? resolve(false) : setTimeout(tick, 100));
    tick();
  });

  async function restore() {
    let saved = {};
    try { saved = (await getJson("/api/settings")).settings.ui_state || {}; } catch (e) { /* start fresh */ }
    // the page loads its apps, then the sidebar draws: wait for both before putting the selection back
    const loaded = await waitFor(() => window.Ext.sidebar && window.Ext.search && typeof state !== "undefined"
      && state.apps.length > 0 && (document.getElementById("count") || {}).textContent);
    if (loaded && Object.keys(saved).length) {
      try {
        if (saved.search_mode && window.Ext.search.mode() !== saved.search_mode) window.Ext.search.setMode(saved.search_mode);
        window.Ext.search.setQuery(saved.query || "");
        window.Ext.sidebar.setFilters(saved.filters || []);
        await render();
        if (saved.scroll) {
          await new Promise((r) => setTimeout(r, 250));              // let the tiles lay out first
          scrollTo(saved.scroll);
        }
      } catch (e) { console.error("restore:", e); }
    }
    lastSent = JSON.stringify({ ui_state: current() });             // what is on screen now equals what is saved (or is the start)
    ready = true;
  }

  function install() {
    const prevRender = window.render;
    if (typeof prevRender === "function") {
      window.render = async function (...args) {
        try { return await prevRender.apply(this, args); }
        finally { schedule(); }
      };
    }
    const search = document.getElementById("search");
    if (search) search.addEventListener("input", schedule);
    // scroll events do not bubble: listen in the capture phase so the docked middle panel is heard too
    document.addEventListener("scroll", () => { if (ready) { clearTimeout(timer); timer = setTimeout(() => send(false), 1500); } }, { capture: true, passive: true });
    document.addEventListener("visibilitychange", () => { if (document.hidden) send(true); });
    window.addEventListener("pagehide", () => send(true));
    restore();
  }

  // the other scripts install on DOMContentLoaded too; this file is last, so it runs after them
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", install);
  else install();
})();

/* Search modes. A selector next to the search box chooses what the box does:
 *
 *   Name                 filter your apps and services by name
 *   Name + description   also look in descriptions, keywords and details the launcher already read (server: /api/search)
 *   Discover             what you have + LINKS that open a new tab on Snap Store, Flathub, GitHub, a web search or an
 *                        AI website with your search already filled in. Nothing from those sites is loaded into this page.
 *   Ask AI               chat with the assistant about your apps (ext-ai.js)
 *
 * This file owns the search box. It talks to the sidebar through window.Ext.hooks (searchFilter / takeover / leave). */
(() => {
  "use strict";
  const { H, getJson, store, plural } = window.Ext;
  const hooks = window.Ext.hooks;

  const MODES = [
    { id: "name", label: "Name", placeholder: "Search…" },
    { id: "desc", label: "Name + description", placeholder: "Search…" },
    { id: "discover", label: "Discover", placeholder: "Discover…" },
    { id: "ai", label: "Ask AI", placeholder: "Ask…" },
  ];
  const KEY = "launcher.searchMode";
  let mode = MODES.some((m) => m.id === store.get(KEY, "name")) ? store.get(KEY, "name") : "name";
  if (mode === "discover" || mode === "ai") mode = "name";          // always start on a plain page; the mode is a tool, not a place
  let query = "";
  let select = null;
  let input = null;
  let timer = 0;
  let descCache = { q: "", mode: "", apps: new Set(), services: new Set() };
  let discoverToken = 0;

  const words = (q) => (q.toLowerCase().match(/[a-z0-9][a-z0-9+._-]*/g) || []).slice(0, 8);
  const plain = (s) => (s || "").toLowerCase();

  // ------------------------------------------------------------------ name / name + description
  async function searchFilter() {
    if (mode === "discover" || mode === "ai") return null;
    const q = query.trim();
    const ws = words(q);
    if (!ws.length) return { active: false };
    if (mode === "name") {
      const hit = (name) => ws.every((w) => plain(name).includes(w));
      return {
        active: true,
        apps: new Set(state.apps.filter((a) => hit(a.name)).map((a) => a.id)),
        services: new Set(state.services.filter((s) => hit((s.name || s.id).replace(/\.service$/, ""))).map((s) => s.id)),
      };
    }
    if (descCache.q !== q || descCache.mode !== "desc") {
      try {
        const r = await getJson(`/api/search?q=${encodeURIComponent(q)}&mode=desc`);
        descCache = { q, mode: "desc", apps: new Set(r.results.filter((m) => m.kind === "app").map((m) => m.id)),
                      services: new Set(r.results.filter((m) => m.kind === "service").map((m) => m.id)) };
      } catch (e) { descCache = { q, mode: "desc", apps: new Set(), services: new Set() }; }
    }
    return { active: true, apps: descCache.apps, services: descCache.services };
  }

  // ------------------------------------------------------------------ the Discover page
  function tilesFor(items) {
    return items.map((it) => {
      const list = it.kind === "service" ? state.services : state.apps;
      const found = list.find((x) => x.id === it.id);
      return found ? cardHTML(found, it.kind) : "";
    }).join("");
  }

  function linkCard(l) {
    return H("a", { class: "handoff", href: l.url, target: "_blank", rel: "noopener noreferrer" },
      H("span", { class: "handoff-label", text: l.label }),
      H("span", { class: "handoff-note", text: l.note }),
      H("span", { class: "handoff-arrow", "aria-hidden": "true", text: "↗" }));
  }

  function discoverIntro() {
    return H("div", { class: "discover" },
      H("h2", { text: "Discover" }),
      H("p", { class: "discover-note", text: "Type what you're looking for. You'll see what you already have, plus quick links that open Snap Store, Flathub, GitHub, a web search or an AI website in a new tab with your search filled in." }));
  }

  async function renderDiscover(token) {
    const grid = document.getElementById("grid");
    const q = query.trim();
    if (!words(q).length) { grid.replaceChildren(discoverIntro()); return; }
    let data;
    try { data = await getJson(`/api/discover?q=${encodeURIComponent(q)}`); } catch (e) { grid.replaceChildren(H("p", { class: "discover-note", text: "Couldn't search just now." })); return; }
    if (token !== discoverToken) return;                    // a newer search is already running
    const page = H("div", { class: "discover" }, H("h2", { text: "Discover" }));
    const mine = data.installed || [];
    page.append(H("h3", { text: `On this computer${mine.length ? ` (${mine.length})` : ""}` }));
    if (!mine.length) {
      page.append(H("p", { class: "discover-note", text: `Nothing you have matches “${data.query}”. The links below can look further.` }));
    } else {
      if (data.partial) page.append(H("p", { class: "discover-note", text: "No single app matches every word, so these are the closest matches." }));
      const holder = H("div", { class: "grid" });
      holder.innerHTML = tilesFor(mine);                     // our own tile markup (text is escaped by cardHTML)
      page.append(holder);
    }
    const groups = new Map();
    (data.elsewhere || []).forEach((l) => { if (!groups.has(l.group)) groups.set(l.group, []); groups.get(l.group).push(l); });
    page.append(H("h3", { class: "discover-else", text: `Look elsewhere for “${data.query}”` }),
      H("p", { class: "discover-note", text: "These open in a new tab with your search filled in. Nothing from those sites is loaded into this page." }));
    groups.forEach((links, name) => {
      page.append(H("div", { class: "handoff-group" }, H("h4", { text: name }), H("div", { class: "handoff-row" }, links.map(linkCard))));
    });
    page.append(H("p", { class: "discover-note" }, "Want help choosing? ",
      H("button", { type: "button", class: "linklike", text: "Ask the assistant about this instead", onclick: () => { setMode("ai"); render(); } })));
    grid.replaceChildren(page);
  }

  function hideServices() {
    const section = document.querySelector("section.services");
    if (section) section.hidden = true;
    const g = document.getElementById("servicesGrid");
    if (g) g.innerHTML = "";
  }

  async function takeover(token) {
    if (mode === "discover") {
      hideServices();
      discoverToken = token;
      await renderDiscover(token);
      return true;
    }
    if (mode === "ai") {
      hideServices();
      if (window.Ext.ai) window.Ext.ai.mount(document.getElementById("grid"));
      else document.getElementById("grid").textContent = "The assistant isn't available.";
      return true;
    }
    return false;
  }

  // ------------------------------------------------------------------ the selector + the box
  function setMode(next, redraw = false) {
    mode = MODES.some((m) => m.id === next) ? next : "name";
    if (select) select.value = mode;
    if (input) input.placeholder = MODES.find((m) => m.id === mode).placeholder;
    if (mode === "name" || mode === "desc") store.set(KEY, mode);
    document.body.dataset.searchMode = mode;
    if (redraw) render();
  }

  function leave() {                                         // a sidebar filter was picked: back to browsing
    if (mode === "discover" || mode === "ai") {
      setMode("name");
      query = "";
      if (input) input.value = "";
    }
  }

  function install() {
    input = document.getElementById("search");
    if (!input || typeof render !== "function") return;
    select = H("select", { id: "searchMode", "aria-label": "What the search box does" },
      MODES.map((m) => H("option", { value: m.id, text: m.label })));
    input.before(select);
    select.addEventListener("change", () => {
      setMode(select.value);
      if (mode === "ai") { query = ""; input.value = ""; }
      render();
      if (mode === "discover" || mode === "ai") input.focus();
    });
    input.addEventListener("input", () => {
      query = input.value;
      if (mode === "ai") return;                               // nothing happens until you press Enter
      clearTimeout(timer);
      timer = setTimeout(() => render(), mode === "discover" ? 350 : 120);
    });
    input.addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      if (mode === "ai" && window.Ext.ai && input.value.trim()) {
        const text = input.value.trim();
        input.value = ""; query = "";
        window.Ext.ai.ask(text);
      } else if (mode === "discover") {
        clearTimeout(timer);
        render();
      }
    });
    hooks.searchFilter = searchFilter;
    hooks.takeover = takeover;
    hooks.leave = leave;
    window.Ext.search = {
      mode: () => mode, setMode: (m) => setMode(m, true), query: () => query,
      setQuery: (text) => { query = String(text || ""); input.value = query; },     // restoring where you left off (no redraw)
    };
    setMode(mode);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", install);
  else install();
})();

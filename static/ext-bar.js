/* The top application bar.
 *
 *   [ search ]  FREQUENT  (icons of what you open most, click to start)   |   RUNNING  (everything that is on)
 *
 * Frequent comes from the launch log's summary (/api/frequent). Running comes from the page's own
 * status polling (state.running). A running icon opens a small menu (Details / Stop), because there is
 * no safe way for a web page to bring another program's window to the front. Stopping always goes
 * through the page's own "Stop application?" confirmation.
 * Nothing here uses data-action="power": the page's stop dialog looks those up by id and would find us first. */
(() => {
  "use strict";
  const { H, getJson, postJson, ago, plural } = window.Ext;

  const FREQUENT_LIMIT = 10;
  const MAX_RUNNING_SHOWN = 40;

  let frequent = [];
  let freqSig = "";
  let runSig = "";
  let frequentBar = null;
  let runningBar = null;
  let menu = null;

  const isOn = (kind, id) => !!(state.running && state.running[`${kind}:${id}`]);
  const find = (kind, id) => (kind === "service" ? state.services : state.apps).find((x) => x.id === id) || null;
  const hueOf = (name) => [...(name || "?")].reduce((h, c) => (h * 31 + c.charCodeAt(0)) % 360, 7);

  function iconNode(item, kind) {
    if (kind === "app" && item.icon) {
      return H("img", { class: "bar-icon", src: `/api/icon/${encodeURIComponent(item.id)}`, alt: "", width: "28", height: "28", decoding: "async" });
    }
    const chosen = kind === "app" && state.overrides && state.overrides[item.id];
    const emoji = chosen || (typeof emojiFor === "function" ? emojiFor(item.name, item.comment) : "");
    if (emoji && !String(emoji).includes("<")) return H("span", { class: "bar-emoji", text: emoji });
    return H("span", { class: "bar-letter", style: `--hue:${hueOf(item.name)}`, text: ((item.name || "?").trim()[0] || "?").toUpperCase() });
  }

  // ------------------------------------------------------------------ small feedback + menu
  const toast = (text, isError) => window.Ext.toast(text, isError);

  function closeMenu() {
    if (menu) { menu.remove(); menu = null; }
    document.removeEventListener("keydown", onMenuKey, true);
  }
  function onMenuKey(e) { if (e.key === "Escape") { closeMenu(); } }

  function openMenu(anchor, kind, id, name) {
    closeMenu();
    const r = anchor.getBoundingClientRect();
    menu = H("div", { class: "bar-menu", role: "menu", "aria-label": `${name} actions` },
      H("div", { class: "bar-menu-title", text: name }),
      H("button", { type: "button", role: "menuitem", text: "Details & setup", onclick: () => { closeMenu(); if (window.openInfo) window.openInfo(kind, id, name); } }),
      H("button", { type: "button", role: "menuitem", class: "danger", text: "Stop…", onclick: () => { closeMenu(); askStop(kind, id, name); } }));
    document.body.append(menu);
    const w = menu.offsetWidth;
    menu.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - w - 8))}px`;
    menu.style.top = `${r.bottom + 6}px`;
    menu.querySelector("button").focus();
    document.addEventListener("keydown", onMenuKey, true);
  }

  // ------------------------------------------------------------------ start / stop
  async function start(kind, id, name, el) {
    if (el.classList.contains("busy")) return;
    el.classList.add("busy");
    const r = await postJson("/api/launch", { kind, id });
    el.classList.remove("busy");
    if (!r.ok) { toast(`Couldn't start ${name}: ${r.data.error || "unknown error"}`, true); return; }
    toast(`Starting ${name}…`);
    [1000, 3000, 7000].forEach((ms) => setTimeout(() => { if (typeof poll === "function") poll(); }, ms));
    setTimeout(loadFrequent, 1500);
  }

  function askStop(kind, id, name) {
    // The page's confirmStop() needs a button to flash; a detached one does the job.
    state.stopConfirm = { kind, id, btn: document.createElement("button"), statusEl: null, name };
    document.getElementById("stopText").textContent = kind === "service" ? `Stop systemd service ${id}?` : `Stop ${name}?`;
    document.getElementById("stopModal").style.display = "flex";
  }

  // ------------------------------------------------------------------ the two strips
  function frequentButton(f, app) {
    const name = app.name || f.id;
    const on = isOn(f.kind, f.id);
    const tip = f.source === "launcher"
      ? `${name}: opened ${plural(f.opens, "time")}, last ${ago(f.last_open)}`
      : `${name}: often used in GNOME (imported)`;
    return H("button", {
      class: `bar-item${on ? " is-on" : ""}`, type: "button", title: tip, "data-bar-id": f.id,
      "aria-label": on ? `${name} (running). Open menu` : `Start ${name}`,
      onclick: (e) => (isOn(f.kind, f.id) ? openMenu(e.currentTarget, f.kind, f.id, name) : start(f.kind, f.id, name, e.currentTarget)),
    }, iconNode(app, f.kind), on ? H("span", { class: "bar-dot" }) : null);
  }

  function renderFrequent() {
    if (!frequentBar || typeof state === "undefined") return;
    const items = frequent.map((f) => ({ f, app: find(f.kind, f.id) })).filter((x) => x.app).slice(0, FREQUENT_LIMIT);
    const sig = items.map((x) => `${x.f.id}:${isOn(x.f.kind, x.f.id) ? 1 : 0}:${x.f.opens}:${x.app.icon ? 1 : 0}`).join("|");
    if (sig === freqSig) return;
    freqSig = sig;
    frequentBar.hidden = items.length === 0;
    frequentBar.replaceChildren(H("span", { class: "bar-label", text: "Frequent" }), ...items.map((x) => frequentButton(x.f, x.app)));
  }

  function renderRunning() {
    if (!runningBar || typeof state === "undefined") return;
    const on = Object.entries(state.running || {}).filter(([, v]) => v).map(([k]) => {
      const i = k.indexOf(":");
      return { kind: k.slice(0, i), id: k.slice(i + 1) };
    }).map((r) => ({ ...r, app: find(r.kind, r.id) })).filter((r) => r.app)
      .sort((a, b) => a.app.name.localeCompare(b.app.name));
    const sig = on.map((r) => `${r.kind}:${r.id}:${r.app.icon ? 1 : 0}`).join("|");
    if (sig === runSig) return;
    runSig = sig;
    runningBar.hidden = on.length === 0;
    const shown = on.slice(0, MAX_RUNNING_SHOWN);
    const more = on.length - shown.length;
    runningBar.replaceChildren(
      H("span", { class: "bar-label", text: "Running" }),
      ...shown.map((r) => H("button", {
        class: "bar-item is-on", type: "button", title: `${r.app.name} is running`, "aria-label": `${r.app.name} (running). Open menu`,
        onclick: (e) => openMenu(e.currentTarget, r.kind, r.id, r.app.name),
      }, iconNode(r.app, r.kind), H("span", { class: "bar-dot" }))),
      ...(more > 0 ? [H("span", { class: "bar-more", title: `${more} more running`, text: `+${more}` })] : []));
  }

  async function loadFrequent() {
    try {
      frequent = (await getJson(`/api/frequent?limit=${FREQUENT_LIMIT + 4}`)).items || [];
    } catch (e) { /* server restarting: keep what we had */ }
    renderFrequent();
  }

  function install() {
    if (typeof state === "undefined") return;
    const search = document.getElementById("search");
    if (!search) return;
    frequentBar = H("div", { class: "bar-group", id: "frequentBar", role: "group", "aria-label": "Frequently opened apps", hidden: "" });
    runningBar = H("div", { class: "bar-group", id: "runningBar", role: "group", "aria-label": "Running apps", hidden: "" });
    search.after(frequentBar);
    const header = search.closest("header");
    (header || document.body).append(runningBar);      // its own row: the application bar

    const origPoll = window.poll;
    if (typeof origPoll === "function") {
      window.poll = async function (...args) {
        try { return await origPoll.apply(this, args); }
        finally { renderRunning(); renderFrequent(); }     // after every status refresh
      };
    }
    const stop = document.getElementById("stopConfirm");
    if (stop) stop.addEventListener("click", () => [1500, 4000].forEach((ms) => setTimeout(() => { if (typeof poll === "function") poll(); }, ms)));
    document.addEventListener("click", (e) => { if (menu && !menu.contains(e.target) && !e.target.closest(".bar-item")) closeMenu(); });
    window.addEventListener("resize", closeMenu);

    loadFrequent();
    setInterval(loadFrequent, 30000);
    document.addEventListener("visibilitychange", () => { if (!document.hidden) loadFrequent(); });
    setTimeout(() => { renderRunning(); renderFrequent(); }, 1500);   // in case the first poll already finished
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", install);
  else install();
})();

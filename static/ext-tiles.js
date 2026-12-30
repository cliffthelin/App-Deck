/* Icon-first tiles.
 *
 * Replaces the page's cardHTML(): the icon fills the whole tile (no padding, no border), a power button
 * and the app's name sit in the top-left corner, and on hover (or keyboard focus, or a first tap on a
 * touch screen) the icon gives way to a short description; clicking the description opens the details.
 *
 * It keeps every hook the page's own code uses: .card, .meta .name, [data-action=power|info],
 * .status, and the power button's on / starting / stopping classes. */
(() => {
  "use strict";
  const { getJson } = window.Ext;

  const descCache = new Map();          // "kind:id" -> description text read from the details
  const requested = new Set();
  let inflight = 0;
  const queue = [];

  const hueOf = (name) => [...(name || "?")].reduce((h, c) => (h * 31 + c.charCodeAt(0)) % 360, 7);

  function tileHTML(a, kind) {
    const isApp = kind === "app";
    const running = !!state.running[keyOf(kind, a.id)];
    const chosen = isApp && state.overrides && state.overrides[a.id];
    const emojiHtml = chosen ? escapeHtml(String(chosen)) : emojiFor(a.name, a.comment);     // your pick is text; emojiFor's own markup is escaped at the source
    const img = isApp && a.icon ? `/api/icon/${encodeURIComponent(a.id)}` : "";
    const art = img
      ? `<div class="tile-art has-img" style="--icon:url('${escapeAttr(img)}')"><img src="${img}" alt="" loading="lazy" decoding="async"></div>`
      : `<div class="tile-art no-img" style="--hue:${hueOf(a.name)}"><span class="tile-emoji">${emojiHtml}</span></div>`;
    const text = descCache.get(`${kind}:${a.id}`) || (a.comment || "").trim() || "Open for details and setup.";
    const id = escapeAttr(a.id);
    return `
      <div class="card tile2" data-tile-id="${id}" data-tile-kind="${kind}">
        ${art}
        <button type="button" class="tile-desc" data-action="info" data-kind="${kind}" data-id="${id}" aria-label="Details and setup for ${escapeAttr(a.name)}">
          <span class="desc-text">${escapeHtml(text)}</span>
          <span class="desc-cue">Details &amp; setup →</span>
        </button>
        <div class="tile-top">
          <button type="button" class="power-btn ${running ? "on" : ""}" data-action="power" data-kind="${kind}" data-id="${id}"
                  aria-label="Power ${escapeAttr(a.name)}" aria-pressed="${running}">⏻</button>
          <div class="meta"><div class="name" title="${escapeAttr(a.name)}">${escapeHtml(a.name)}</div></div>
        </div>
        <div class="tile-badges">${kind === "service" ? `<span class="tile-kind">systemd</span>` : ""}</div>
        <div class="status"></div>
      </div>`;
  }

  // ---- the description: read lazily (only when the pointer rests on a tile), shared and cached by the server
  function pickText(details) {
    if (!details) return null;
    const raw = (details.description || details.summary || "").replace(/\s+/g, " ").trim();
    if (!raw) return null;
    if (raw.length <= 300) return raw;
    const cut = raw.slice(0, 300);
    const end = Math.max(cut.lastIndexOf(". "), cut.lastIndexOf("! "), cut.lastIndexOf("? "));
    return end > 120 ? cut.slice(0, end + 1) : cut.replace(/\s+\S*$/, "") + "…";
  }

  async function loadDescription(tile) {
    const id = tile.dataset.tileId, kind = tile.dataset.tileKind;
    try {
      const j = await getJson(`/api/info?id=${encodeURIComponent(id)}&kind=${encodeURIComponent(kind)}`);
      const text = pickText(j.details);
      if (text) {
        descCache.set(`${kind}:${id}`, text);
        const el = tile.querySelector(".desc-text");
        if (el) el.textContent = text;
      }
    } catch (e) { /* keep the Comment= line */ }
  }

  function pump() {
    while (inflight < 2 && queue.length) {          // never more than two package-data reads at once
      const tile = queue.shift();
      inflight++;
      loadDescription(tile).finally(() => { inflight--; pump(); });
    }
  }

  function wireHover(grid) {
    grid.addEventListener("mouseover", (e) => {
      const tile = e.target.closest && e.target.closest(".tile2");
      if (!tile || tile._timer) return;
      const key = `${tile.dataset.tileKind}:${tile.dataset.tileId}`;
      if (requested.has(key)) return;
      tile._timer = setTimeout(() => { tile._timer = null; requested.add(key); queue.push(tile); pump(); }, 350);
    });
    grid.addEventListener("mouseout", (e) => {
      const tile = e.target.closest && e.target.closest(".tile2");
      if (!tile || (e.relatedTarget && tile.contains(e.relatedTarget))) return;
      clearTimeout(tile._timer);
      tile._timer = null;
    });
  }

  // ---- touch screens have no hover: the first tap shows the description, the next tap on it opens the details
  function wireTouch(grid) {
    grid.addEventListener("click", (e) => {
      if (!window.matchMedia("(hover: none)").matches) return;
      const tile = e.target.closest && e.target.closest(".tile2");
      if (!tile || e.target.closest("[data-action='power']")) return;
      if (tile.classList.contains("reveal")) return;           // second tap: let the page open the details
      e.stopPropagation();
      e.preventDefault();
      document.querySelectorAll(".tile2.reveal").forEach((t) => t.classList.remove("reveal"));
      tile.classList.add("reveal");
    }, true);
    document.addEventListener("click", (e) => {
      if (!e.target.closest || !e.target.closest(".tile2")) document.querySelectorAll(".tile2.reveal").forEach((t) => t.classList.remove("reveal"));
    });
  }

  // aria-pressed follows the power button's "on" class, which the page's poll toggles
  function syncPressed(el) {
    el.querySelectorAll(".tile2 [data-action='power']").forEach((b) => b.setAttribute("aria-pressed", String(b.classList.contains("on"))));
  }

  function install() {
    if (typeof cardHTML !== "function" || typeof state === "undefined") return;
    window.cardHTML = tileHTML;
    ["grid", "servicesGrid"].forEach((id) => {
      const el = document.getElementById(id);
      if (!el) return;
      wireHover(el);
      wireTouch(el);
      new MutationObserver((muts) => {
        if (muts.some((m) => m.type === "attributes" || m.addedNodes.length)) syncPressed(el);
      }).observe(el, { attributes: true, attributeFilter: ["class"], subtree: true, childList: true });
    });
    if (typeof render === "function") render();     // redraw what the page already drew with the old tiles
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", install);
  else install();
})();

/* Tiny shared helpers for the extension scripts (window.Ext). Loaded first, in <head>. */
(() => {
  "use strict";

  // Element builder. Text only ever goes in via textContent/text nodes: server data is untrusted.
  const H = (tag, props = {}, ...kids) => {
    const n = document.createElement(tag);
    for (const [k, v] of Object.entries(props)) {
      if (k === "class") n.className = v;
      else if (k === "text") n.textContent = v;
      else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
      else n.setAttribute(k, v);
    }
    for (const kid of kids.flat()) if (kid != null) n.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
    return n;
  };

  const getJson = (path) => fetch(path).then((r) => r.json());
  const postJson = (path, body) =>
    fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) })
      .then(async (r) => ({ ok: r.ok, status: r.status, data: await r.json().catch(() => ({})) }));

  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const ago = (epoch) => {
    const s = Math.max(0, Math.round(Date.now() / 1000 - epoch));
    if (s < 90) return `${s}s ago`;
    if (s < 5400) return `${Math.round(s / 60)}m ago`;
    if (s < 129600) return `${Math.round(s / 3600)}h ago`;
    return `${Math.round(s / 86400)}d ago`;
  };
  const clock = (epoch) => new Date(epoch * 1000).toLocaleTimeString([], { hour12: false });

  // localStorage can throw (private windows, blocked storage): never depend on it.
  const store = {
    get(key, fallback) { try { const v = localStorage.getItem(key); return v === null ? fallback : v; } catch (e) { return fallback; } },
    set(key, value) { try { localStorage.setItem(key, value); } catch (e) { /* ignore */ } },
  };

  // A small message at the bottom of the page (also used for errors). Text only.
  let toastTimer = 0;
  const toast = (text, isError) => {
    let el = document.getElementById("barToast");
    if (!el) {
      el = H("div", { id: "barToast", class: "bar-toast", role: "status", "aria-live": "polite" });
      document.body.append(el);
    }
    el.textContent = text;
    el.className = `bar-toast show${isError ? " err" : ""}`;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.className = "bar-toast"; }, isError ? 7000 : 4200);
  };

  // Saves a settings section as you go: `button` is the section's own Save button, clicked a moment after the last
  // edit (at once when a choice is made, after a pause while typing), so there is nothing to forget to press.
  const autoSave = (root, button, typingDelay = 1200) => {
    let timer = 0;
    const later = (ms) => { clearTimeout(timer); timer = setTimeout(() => button.click(), ms); };
    root.addEventListener("input", (e) => { if (e.target.matches("input[type=text], input[type=number], textarea")) later(typingDelay); });
    root.addEventListener("change", () => later(150));
  };

  window.Ext = { H, getJson, postJson, plural, ago, clock, store, toast, autoSave, hooks: {} };
})();

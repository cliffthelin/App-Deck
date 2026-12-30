/* The assistant page: a chat about your apps and services (window.Ext.ai = { mount, ask }).
 *
 * Answers come from /api/ai/chat. Text is drawn with textContent only (a tiny markdown-lite: paragraphs, "-" lists,
 * **bold**, `code`, https links), so nothing the model writes can run as HTML. The launcher never installs anything:
 * install commands are copy buttons. Links to other places open in a new tab. */
(() => {
  "use strict";
  const { H } = window.Ext;

  let host = null;          // the element the page is drawn into
  let log = null;           // the message list inside it
  let chatId = null;
  let busy = false;
  let pendingText = "";     // the question waiting on a consent answer

  // ------------------------------------------------------------------ markdown-lite (DOM only)
  function inline(text) {
    const out = [];
    const re = /(\*\*[^*]+\*\*|`[^`]+`|https:\/\/[^\s)<>"]+)/g;
    let last = 0, m;
    while ((m = re.exec(text))) {
      if (m.index > last) out.push(text.slice(last, m.index));
      let t = m[0];
      if (t.startsWith("https://")) t = t.replace(/[.,;:!?'’\]]+$/, "");        // sentence punctuation is not part of the address
      if (t.startsWith("**")) out.push(H("strong", { text: t.slice(2, -2) }));
      else if (t.startsWith("`")) out.push(H("code", { text: t.slice(1, -1) }));
      else out.push(H("a", { href: t, target: "_blank", rel: "noopener noreferrer", text: t }));
      last = m.index + t.length;
      re.lastIndex = last;
    }
    if (last < text.length) out.push(text.slice(last));
    return out;
  }

  function markdown(text) {
    const box = H("div", { class: "ai-text" });
    let list = null;
    String(text || "").split(/\n/).forEach((line) => {
      const item = line.match(/^\s*[-*]\s+(.*)$/);
      if (item) {
        if (!list) { list = H("ul"); box.append(list); }
        list.append(H("li", {}, inline(item[1])));
      } else if (line.trim()) {
        list = null;
        box.append(H("p", {}, inline(line)));
      } else list = null;
    });
    return box;
  }

  // ------------------------------------------------------------------ references under an answer
  async function copy(text, btn) {
    const old = btn.textContent;
    try { await navigator.clipboard.writeText(text); btn.textContent = "Copied"; } catch (e) { btn.textContent = "Copy failed"; }
    setTimeout(() => { btn.textContent = old; }, 1400);
  }

  function refsBlock(refs) {
    if (!refs) return null;
    const box = H("div", { class: "ai-refs" });
    const inst = refs.installed || [];
    if (inst.length) {
      box.append(H("h4", { text: "On this computer" }), H("div", { class: "ai-chips" }, inst.map((r) =>
        H("button", { type: "button", class: "ai-chip", text: r.name, title: r.comment || "",
          onclick: () => { if (typeof window.openInfo === "function") window.openInfo(r.kind, r.id, r.name); } }))));
    }
    const avail = refs.available || [];
    if (avail.length) {
      box.append(H("h4", { text: "Available to install" }), avail.map((r) => {
        const row = H("div", { class: "ai-avail" },
          H("strong", { text: r.title }), r.installed ? H("span", { class: "pill", text: "installed" }) : null,
          H("span", { class: "ai-sub", text: r.summary || "" }));
        if (r.install_cmd) {
          const b = H("button", { type: "button", class: "btn btn-small", text: "Copy install command" });
          b.addEventListener("click", () => copy(r.install_cmd, b));
          row.append(H("code", { text: r.install_cmd }), b);
        }
        return row;
      }));
    }
    const else_ = refs.elsewhere || [];
    if (else_.length) {
      box.append(H("h4", { text: "Look elsewhere (new tab)" }), H("div", { class: "handoff-row" }, else_.map((l) =>
        H("a", { class: "handoff", href: l.url, target: "_blank", rel: "noopener noreferrer" },
          H("span", { class: "handoff-label", text: l.label }), H("span", { class: "handoff-note", text: l.note || l.group || "" }),
          H("span", { class: "handoff-arrow", "aria-hidden": "true", text: "↗" })))));
    }
    return box.children.length ? box : null;
  }

  // ------------------------------------------------------------------ the page
  function bubble(role, body, extra) {
    const b = H("div", { class: `ai-msg ai-${role}` }, body);
    if (extra) b.append(extra);
    log.append(b);
    b.scrollIntoView({ block: "end" });
    return b;
  }

  function note(text) { return bubble("note", H("p", { text })); }

  function consentPrompt(message) {
    const allow = H("button", { type: "button", class: "btn", text: "Allow and ask" });
    const card = bubble("note", H("div", {},
      H("p", { text: message }),
      H("p", { class: "ai-sub", text: "Your question and a short list of your apps would be sent to that provider. Nothing is sent until you allow it. Allowing is remembered; you can turn it off again in Settings > Assistant." }),
      allow));
    allow.addEventListener("click", async () => {
      allow.disabled = true;
      let saved = false;
      try {
        const r = await fetch("/api/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ai_remote_ok: true }) });
        saved = r.ok;
      } catch (e) { saved = false; }
      if (!saved) { allow.disabled = false; note("Couldn't save your answer, so nothing was sent."); return; }
      card.remove();
      const text = pendingText; pendingText = "";
      if (text) send(text, false);
    });
  }

  async function send(text, showQuestion = true) {
    if (busy) { note("Still answering the last question — wait a moment."); return; }
    busy = true;
    if (showQuestion) bubble("user", H("p", { text }));
    const waiting = bubble("note", H("p", { text: "Thinking…" }));
    try {
      const res = await fetch("/api/ai/chat", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text, chat_id: chatId }) });
      const data = await res.json().catch(() => ({}));
      waiting.remove();
      if (res.status === 409) { pendingText = text; consentPrompt(data.error || "This model is not on this computer."); return; }
      if (!res.ok || !data.ok) { note(data.error || `The assistant couldn't answer (${res.status}).`); return; }
      chatId = data.chat_id;
      const foot = H("div", { class: "ai-sub", text: [data.label, data.seconds != null ? `${data.seconds}s` : ""].filter(Boolean).join(" · ") });
      bubble("assistant", markdown(data.reply), H("div", {}, refsBlock(data.refs), foot));
    } catch (e) {
      waiting.remove();
      note("Couldn't reach the assistant.");
    } finally { busy = false; }
  }

  async function mount(container) {
    host = container;
    log = H("div", { class: "ai-log", "aria-live": "polite" });
    host.replaceChildren(H("div", { class: "ai-page" },
      H("h2", { text: "Ask the assistant" }),
      H("p", { class: "discover-note", text: "Ask what could do something for you, or what an app on this computer is for. Type in the search box and press Enter." }),
      log));
    try {
      const cfg = await (await fetch("/api/ai/config")).json();
      const st = cfg.status || {};
      if (!st.ready && st.needs_ack && !st.problem) {
        note(`Using ${st.label} (off this computer — you will be asked before anything is sent).`);
      } else if (!st.ready) {
        const why = st.provider === "off" || !st.problem
          ? "The assistant isn't set up yet. Choose a model in Settings > Assistant."
          : `The assistant isn't ready: ${st.problem}. Check Settings > Assistant.`;
        const open = H("button", { type: "button", class: "btn btn-small", text: "Open Settings", onclick: () => {
          const btn = document.querySelector('#filterSidebar [data-filter="@settings"]');
          if (btn) btn.click();
        } });
        bubble("note", H("div", {}, H("p", { text: why }), open));
      } else {
        note(`Using ${st.label}${st.local ? " (on this computer)" : " (off this computer — you will be asked before anything is sent)"}.`);
      }
    } catch (e) { note("Couldn't read the assistant settings."); }
    if (pendingText === "" && chatId) note("Continuing your last conversation.");
  }

  window.Ext.ai = {
    mount,
    ask(text) {
      if (!log || !host || !host.contains(log)) return mount(document.getElementById("grid")).then(() => send(text));
      return send(text);
    },
  };
})();

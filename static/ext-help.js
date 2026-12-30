/* The Help page (window.Ext.help = { mount }): the training guides from /api/docs, "Check this computer" (/api/detect) and the
 * filing suggestions (/api/associate).
 *
 * Guides are plain text drawn through a small renderer (headings, paragraphs, lists, tables, code blocks, **bold**, `code`, links):
 * everything is built with textContent, so nothing in a guide can run as HTML. A link to another guide is doc:<name>; every other
 * link must be https and opens in a new tab. Nothing here changes anything by itself: a suggestion has a Move button, and Move is
 * the same /api/groups action as moving an app by hand. */
(() => {
  "use strict";
  const { H, getJson, postJson, toast } = window.Ext;

  const ui = { doc: null, docs: null, report: null, ai: null, aiNote: "", moved: new Set(), confirmAll: false, busy: "" };
  let host = null;

  // H() sets attributes, and disabled="false" still disables: set the property instead.
  const button = (props, disabled = false) => { const b = H("button", { type: "button", ...props }); b.disabled = !!disabled; return b; };

  // ------------------------------------------------------------------ a safe markdown renderer (DOM only)
  const INLINE = /(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\((?:doc:[0-9]{2}-[a-z0-9-]+|https:\/\/[^\s)]+)\)|https:\/\/[^\s)<>"]+)/g;

  function inline(text) {
    const out = [];
    let last = 0, m;
    INLINE.lastIndex = 0;
    while ((m = INLINE.exec(text))) {
      if (m.index > last) out.push(text.slice(last, m.index));
      const t = m[0];
      if (t.startsWith("**")) out.push(H("strong", { text: t.slice(2, -2) }));
      else if (t.startsWith("`")) out.push(H("code", { text: t.slice(1, -1) }));
      else if (t.startsWith("[")) {
        const label = t.slice(1, t.indexOf("]("));
        const target = t.slice(t.indexOf("](") + 2, -1);
        if (target.startsWith("doc:")) out.push(H("button", { type: "button", class: "linklike", text: label, onclick: () => openDoc(target.slice(4)) }));
        else out.push(H("a", { href: target, target: "_blank", rel: "noopener noreferrer", text: label }));
      } else out.push(H("a", { href: t, target: "_blank", rel: "noopener noreferrer", text: t }));
      last = m.index + t.length;
    }
    if (last < text.length) out.push(text.slice(last));
    return out;
  }

  const cells = (line) => line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
  const isRule = (line) => /^\s*\|[\s:|-]+\|\s*$/.test(line);

  function markdown(md, skipTitle = false) {
    const box = H("div", { class: "help-doc" });
    const lines = String(md || "").replace(/\r/g, "").split("\n");
    for (let i = 0; i < lines.length;) {
      const line = lines[i];
      if (!line.trim()) { i++; continue; }
      if (line.startsWith("```")) {
        const body = [];
        for (i++; i < lines.length && !lines[i].startsWith("```"); i++) body.push(lines[i]);
        i++;
        box.append(H("pre", { class: "help-code" }, H("code", { text: body.join("\n") })));
        continue;
      }
      const heading = line.match(/^(#{1,3})\s+(.*)$/);
      if (heading) {
        if (!(skipTitle && heading[1].length === 1)) box.append(H(`h${heading[1].length + 1}`, { text: heading[2] }));   // the page shows the title itself
        i++; continue;
      }
      if (line.startsWith(">")) {
        const quote = [];
        for (; i < lines.length && lines[i].startsWith(">"); i++) quote.push(lines[i].replace(/^>\s?/, ""));
        box.append(H("p", { class: "help-lead" }, inline(quote.join(" "))));
        continue;
      }
      if (line.trim().startsWith("|") && i + 1 < lines.length && isRule(lines[i + 1])) {
        const head = cells(line);
        const rows = [];
        for (i += 2; i < lines.length && lines[i].trim().startsWith("|"); i++) rows.push(cells(lines[i]));
        box.append(H("div", { class: "help-table-wrap" }, H("table", { class: "help-table" },
          H("thead", {}, H("tr", {}, head.map((c) => H("th", { text: c })))),
          H("tbody", {}, rows.map((r) => H("tr", {}, r.map((c) => H("td", {}, inline(c)))))))));
        continue;
      }
      const bullet = line.match(/^\s*([-*]|\d+\.)\s+(.*)$/);
      if (bullet) {
        const ordered = /\d/.test(bullet[1]);
        const items = [];
        while (i < lines.length) {
          const item = lines[i].match(/^\s*([-*]|\d+\.)\s+(.*)$/);
          if (item) items.push(item[2]);
          else if (/^\s{2,}\S/.test(lines[i]) && items.length) items[items.length - 1] += ` ${lines[i].trim()}`;
          else break;
          i++;
        }
        box.append(H(ordered ? "ol" : "ul", {}, items.map((t) => H("li", {}, inline(t)))));
        continue;
      }
      const para = [];
      for (; i < lines.length && lines[i].trim() && !/^(#{1,3}\s|```|>|\s*([-*]|\d+\.)\s|\s*\|)/.test(lines[i]); i++) para.push(lines[i].trim());
      if (para.length) box.append(H("p", {}, inline(para.join(" "))));
      else i++;
    }
    return box;
  }

  // ------------------------------------------------------------------ the guides
  async function openDoc(name) {
    ui.busy = "doc";
    redraw();
    try {
      const r = await fetch(`/api/docs/${encodeURIComponent(name)}`);
      ui.doc = r.ok ? await r.json() : { name, title: "Not found", markdown: "That guide does not exist." };
    } catch (e) {
      ui.doc = { name, title: "Couldn't load", markdown: "The launcher didn't answer." };
    }
    ui.busy = "";
    redraw();
    if (window.Ext.layout) window.Ext.layout.scrollTop(); else window.scrollTo({ top: 0 });
  }

  function closeDoc() { ui.doc = null; redraw(); }

  function guidesSection() {
    if (ui.doc) {
      return H("section", { class: "help-section" },
        H("button", { type: "button", class: "btn btn-small", text: "← All guides", onclick: closeDoc }),
        H("h2", { class: "help-title", text: ui.doc.title }),
        markdown(ui.doc.markdown, true),
        H("button", { type: "button", class: "btn btn-small", text: "← All guides", onclick: closeDoc }));
    }
    return H("section", { class: "help-section" },
      H("h3", { text: "Guides" }),
      H("p", { class: "discover-note", text: "How this launcher works, how to detect what a computer has, and how to rebuild it somewhere else. Plain code decides everything it can; an assistant is only asked about what no rule can decide." }),
      H("div", { class: "help-cards" }, (ui.docs || []).map((d) =>
        H("button", { type: "button", class: "help-card", onclick: () => openDoc(d.name) },
          H("span", { class: "help-card-title", text: d.title }), H("span", { class: "help-card-note", text: d.summary })))));
  }

  // ------------------------------------------------------------------ check this computer
  async function runCheck() {
    ui.busy = "check";
    ui.report = null; ui.ai = null; ui.aiNote = ""; ui.confirmAll = false; ui.moved = new Set();
    redraw();
    try { ui.report = await getJson("/api/detect"); } catch (e) { ui.report = { error: "The launcher didn't answer." }; }
    ui.busy = "";
    redraw();
  }

  function reportText(rep) {
    const tag = { ok: "[ok]", info: "[info]", warn: "[warn]", missing: "[MISSING]" };
    return rep.checks.map((c) => [`${tag[c.status]} ${c.title}`, ...c.detail.split("\n").filter(Boolean).map((l) => `    ${l}`), c.fix ? `    -> ${c.fix}` : ""].filter(Boolean).join("\n")).join("\n");
  }

  async function copy(text, btn) {
    const old = btn.textContent;
    try { await navigator.clipboard.writeText(text); btn.textContent = "Copied"; } catch (e) { btn.textContent = "Copy failed"; }
    setTimeout(() => { btn.textContent = old; }, 1400);
  }

  function checkRow(c) {
    return H("div", { class: `help-check is-${c.status}` },
      H("span", { class: "help-pill", text: c.status === "warn" ? "look" : c.status }),
      H("div", { class: "help-check-body" },
        H("div", { class: "help-check-title", text: c.title }),
        c.detail ? H("pre", { class: "help-detail", text: c.detail }) : null,
        c.fix ? H("div", { class: "help-fix", text: c.fix }) : null));
  }

  // ------------------------------------------------------------------ filing suggestions (never applied by themselves)
  async function move(item, btn) {
    btn.disabled = true;
    const r = await postJson("/api/groups", { action: "move", app_id: item.id, group: item.suggested, create: true });
    if (!r.ok) { btn.disabled = false; toast((r.data && r.data.error) || "That didn't work", true); return false; }
    ui.moved.add(item.id);
    return true;
  }

  async function moveOne(item, btn) {
    if (await move(item, btn)) { toast(`${item.name} is now in ${item.suggested}`); await refreshPage(); redraw(); }
  }

  async function moveAll(items) {
    ui.busy = "moveall"; redraw();
    let done = 0;
    for (const item of items) {
      if (ui.moved.has(item.id)) continue;
      const r = await postJson("/api/groups", { action: "move", app_id: item.id, group: item.suggested, create: true });
      if (!r.ok) { toast((r.data && r.data.error) || "Stopped: that didn't work", true); break; }
      ui.moved.add(item.id); done++;
    }
    ui.busy = ""; ui.confirmAll = false;
    toast(`Moved ${done} app${done === 1 ? "" : "s"}`);
    await refreshPage();
    redraw();
  }

  async function refreshPage() { if (typeof init === "function") { try { await init(); } catch (e) { /* the page redraws itself */ } } }

  async function askAssistant(candidates) {
    ui.busy = "ask"; ui.aiNote = ""; redraw();
    const r = await postJson("/api/associate", { ids: candidates.slice(0, 20).map((a) => a.id) });
    ui.busy = "";
    if (!r.ok) { ui.ai = null; ui.aiNote = (r.data && r.data.error) || "The assistant couldn't answer."; }
    else {
      ui.ai = r.data;
      ui.aiNote = `Asked about ${r.data.asked} app${r.data.asked === 1 ? "" : "s"}; ${r.data.suggestions.length} suggestion${r.data.suggestions.length === 1 ? "" : "s"}` +
        (r.data.rejected.length ? `; ${r.data.rejected.length} answer${r.data.rejected.length === 1 ? "" : "s"} discarded because they weren't valid` : "") + ".";
    }
    redraw();
  }

  function suggestionRow(item) {
    const done = ui.moved.has(item.id);
    const btn = button({ class: "btn btn-small", text: done ? "Moved ✓" : "Move" }, done || ui.busy === "moveall");
    if (!done) btn.addEventListener("click", () => moveOne(item, btn));
    return H("tr", {}, H("td", { text: item.name }), H("td", { class: "help-muted", text: item.group }), H("td", { text: item.suggested }),
      H("td", { class: "help-muted", text: item.source }), H("td", {}, btn));
  }

  function suggestionTable(items) {
    return H("div", { class: "help-table-wrap" }, H("table", { class: "help-table" },
      H("thead", {}, H("tr", {}, ["App", "Now in", "Suggested group", "Where the suggestion came from", ""].map((t) => H("th", { text: t })))),
      H("tbody", {}, items.map(suggestionRow))));
  }

  function judgmentBlock(nj) {
    if (!nj || !nj.count) return H("p", { class: "discover-note", text: "Every app already has a clear group." });
    const rule = nj.rule.filter((x) => !ui.moved.has(x.id));
    const rest = nj.ai_candidates.filter((x) => !ui.moved.has(x.id) && !(ui.ai && ui.ai.suggestions.some((s) => s.id === x.id && ui.moved.has(s.id))));
    const box = H("div", { class: "help-judgment" },
      H("h3", { text: `Apps without a clear group (${Math.max(nj.count - ui.moved.size, 0)} left of ${nj.count})` }),
      H("p", { class: "discover-note", text: "Their own first category is a technical tag or missing. A rule can place some of them; the rest could be sent to the assistant. These are suggestions only: nothing moves until you press Move." }));
    if (nj.rule.length) {
      box.append(H("h4", { text: `A rule can place ${nj.rule.length}` }), suggestionTable(nj.rule));
      const left = rule.length;
      if (left > 1) {
        box.append(ui.confirmAll
          ? H("div", { class: "help-confirm" }, H("span", { text: `Move ${left} apps to the groups shown?` }),
              button({ class: "btn btn-small danger", text: "Yes, move them", onclick: () => moveAll(rule) }, ui.busy === "moveall"),
              H("button", { type: "button", class: "btn btn-small", text: "Cancel", onclick: () => { ui.confirmAll = false; redraw(); } }))
          : H("button", { type: "button", class: "btn btn-small", text: `Move all ${left}…`, onclick: () => { ui.confirmAll = true; redraw(); } }));
      }
    }
    if (nj.ai_candidates.length) {
      box.append(H("h4", { text: `${nj.ai_candidates.length} need the assistant` }),
        H("ul", { class: "help-plain" }, nj.ai_candidates.slice(0, 8).map((a) => H("li", { text: `${a.name}${a.comment ? ` — ${a.comment}` : ""}` })),
          nj.ai_candidates.length > 8 ? H("li", { class: "help-muted", text: `…and ${nj.ai_candidates.length - 8} more` }) : null),
        button({ class: "btn btn-small", text: ui.busy === "ask" ? "Asking…" : `Ask the assistant about ${Math.min(nj.ai_candidates.length, 20)}`, onclick: () => askAssistant(rest.length ? rest : nj.ai_candidates) }, ui.busy === "ask"));
      if (ui.aiNote) box.append(H("p", { class: "help-note", text: ui.aiNote }));
      if (ui.ai && ui.ai.suggestions.length) box.append(suggestionTable(ui.ai.suggestions));
      if (ui.aiNote && !ui.ai) box.append(H("button", { type: "button", class: "btn btn-small", text: "Open Settings", onclick: () => { const b = document.querySelector('#filterSidebar [data-filter="@settings"]'); if (b) b.click(); } }));
    }
    return box;
  }

  function checkSection() {
    const rep = ui.report;
    const head = H("div", { class: "help-actions" },
      button({ class: "btn", text: ui.busy === "check" ? "Checking…" : (rep ? "Check again" : "Check this computer"), onclick: runCheck }, ui.busy === "check"));
    if (rep && rep.checks) {
      const copyBtn = H("button", { type: "button", class: "btn btn-small", text: "Copy report" });
      copyBtn.addEventListener("click", () => copy(reportText(rep), copyBtn));
      head.append(copyBtn);
    }
    const out = [H("h3", { text: "Check this computer" }),
      H("p", { class: "discover-note", text: "Read-only checks of what this computer has: app folders, package systems, services, the system log, drives, icons, model servers. Nothing is changed and nothing leaves the computer. The report shows ~ for your home folder and no host or user names, so it can be pasted into an issue." }), head];
    if (rep && rep.error) out.push(H("p", { class: "help-note", text: rep.error }));
    if (rep && rep.checks) {
      const s = rep.summary;
      out.push(H("p", { class: "help-summary", text: `${s.ok} ok · ${s.info} info · ${s.warn} to look at · ${s.missing} missing` }),
        H("div", { class: "help-checks" }, rep.checks.map(checkRow)), judgmentBlock(rep.needs_judgment));
    }
    return H("section", { class: "help-section" }, out);
  }

  // ------------------------------------------------------------------ the page
  function redraw() {
    if (!host || !host.isConnected) return;
    host.replaceChildren(H("div", { class: "help" },
      ui.doc ? null : H("h2", { text: "Help" }),
      guidesSection(),
      ui.doc ? null : checkSection()));
  }

  async function mount(container) {
    host = container;
    redraw();
    if (!ui.docs) {
      try { ui.docs = (await getJson("/api/docs")).docs || []; } catch (e) { ui.docs = []; }
      redraw();
    }
  }

  window.Ext.help = { mount };
})();

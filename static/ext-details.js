/* App details modal ("what is this, where does it come from, can it be updated").
 * Replaces the page's older info modal (window.openInfo). Everything shown comes from the server's
 * local package metadata and is set with textContent; links are https only. */
(() => {
  "use strict";
  const { H, getJson, postJson, ago } = window.Ext;

  const ORIGIN_TEXT = {
    snap: "Installed as a snap", flatpak: "Installed as a flatpak", deb: "Installed from an Ubuntu/Debian package",
    manual: "Installed manually (AppImage, download or script)", service: "systemd service",
  };

  let openToken = 0;

  const safeLink = (url, text) =>
    typeof url === "string" && url.startsWith("https://")
      ? H("a", { href: url, target: "_blank", rel: "noopener noreferrer", text: text || url })
      : H("span", { text: text || url || "" });

  function close() {
    const m = document.getElementById("detailsModal");
    if (m) m.remove();
    document.removeEventListener("keydown", onKey);
    openToken++;
  }
  function onKey(e) { if (e.key === "Escape") close(); }

  async function copy(text, btn) {
    const old = btn.textContent;
    try { await navigator.clipboard.writeText(text); btn.textContent = "Copied"; } catch (e) { btn.textContent = "Copy failed"; }
    setTimeout(() => { btn.textContent = old; }, 1400);
  }

  const fact = (label, value) => (value ? [H("dt", { text: label }), H("dd", {}, value.nodeType ? value : document.createTextNode(String(value)))] : []);

  // How the launcher tells that the app is on (so a gray power button is never a mystery)
  function trackingText(t) {
    if (!t) return null;
    if (t.untracked) {
      return `Can't tell when it is running${t.reason ? `: ${t.reason}` : ""}. Set a process name for it in Settings and its power button will follow it.`;
    }
    const by = [...(t.names || []), ...(t.cmdline_contains || [])];
    return by.length ? `Recognised by its process name: ${by.join(", ")}` : null;
  }

  function updateBlock(update, kind, origin) {
    if (kind === "service") {
      return H("p", { class: "dm-muted", text: origin && origin.package ? `Updates arrive with the package "${origin.package}" (apt).` : "Updates arrive with the system packages." });
    }
    if (!update || (update.checked_at === undefined && update.at === undefined)) {
      return H("p", { class: "dm-muted", text: "Not checked yet." });
    }
    const available = update.update_available;
    const lines = [];
    if (update.installed || update.available) {
      lines.push(H("p", { class: "dm-muted", text: update.available && update.available !== update.installed
        ? `Installed ${update.installed || "?"} → available ${update.available}` : `Installed ${update.installed || "?"}` }));
    }
    if (available === true) lines.push(H("p", { class: "dm-warn", text: "An update is available." }));
    else if (available === false) lines.push(H("p", { class: "dm-ok", text: "Up to date." }));
    else lines.push(H("p", { class: "dm-muted", text: update.error || "Can't be checked automatically." }));
    if (update.cmd) {
      const btn = H("button", { class: "btn btn-small", type: "button", text: "Copy command" });
      btn.addEventListener("click", () => copy(update.cmd, btn));
      lines.push(H("div", { class: "dm-cmd" }, H("code", { text: update.cmd }), btn));
      lines.push(H("p", { class: "dm-muted", text: "Updating needs administrator rights, so run this in a terminal. The launcher never updates anything by itself." }));
    }
    if (update.lists_age_seconds && update.lists_age_seconds > 2 * 86400) {
      lines.push(H("p", { class: "dm-muted", text: `This comes from apt's package lists, last refreshed ${Math.round(update.lists_age_seconds / 86400)} days ago. Run "sudo apt update" for newer information.` }));
    }
    return H("div", {}, lines);
  }

  async function open(kind, id, name) {
    close();
    const token = ++openToken;
    const body = H("div", {}, H("div", { class: "loading", text: "Reading what this machine knows about it…" }));
    const closeBtn = H("button", { class: "btn", type: "button", text: "Close", onclick: close });
    const modal = H("div", { class: "modal wide", role: "dialog", "aria-modal": "true", "aria-label": `Details for ${name}` },
      H("h3", { text: name }),
      H("div", { class: "sub", text: kind === "service" ? `systemd service · ${id}` : `app · ${id}` }),
      body,
      H("div", { class: "modal-actions" },
        H("button", { class: "btn", type: "button", text: "Change icon", onclick: () => { if (window.openIcon) window.openIcon(kind, id, name); } }),
        H("button", { class: "btn", type: "button", text: "Log history", onclick: () => { if (window.openLogHistory) window.openLogHistory(id, name); } }),
        closeBtn));
    const back = H("div", { class: "modal-backdrop", id: "detailsModal", onclick: (e) => { if (e.target === back) close(); } }, modal);
    document.body.append(back);
    document.addEventListener("keydown", onKey);
    closeBtn.focus();

    let data;
    try {
      data = await getJson(`/api/info?id=${encodeURIComponent(id)}&kind=${encodeURIComponent(kind)}`);
    } catch (e) {
      body.replaceChildren(H("div", { class: "loading", text: "Could not load the details." }));
      return;
    }
    if (token !== openToken) return;       // closed or replaced meanwhile
    render(body, data, kind, id, name, token);
  }

  function render(body, data, kind, id, name, token) {
    if (data.error || !data.details) {
      body.replaceChildren(H("div", { class: "loading", text: data.error || "No details." }));
      return;
    }
    const d = data.details;
    const origin = d.origin || {};
    const kids = [];

    kids.push(H("p", { class: "dm-lead", text: d.summary || "No summary found for this app on this machine." }));
    if (d.installed_version) kids.push(H("p", { class: "dm-version", text: `Installed version ${d.installed_version}` }));

    kids.push(H("h4", { text: "What it does" }));
    if (d.description) d.description.split(/\n{2,}/).forEach((p) => kids.push(H("p", { class: "dm-desc", text: p })));
    else kids.push(H("p", { class: "dm-muted", text: "No description was found locally. Add a homepage below to build up more detail over time." }));

    const facts = [
      ...fact("Installed from", [ORIGIN_TEXT[origin.type] || origin.type, origin.package ? ` · ${origin.package}` : "", origin.remote ? ` (${origin.remote})` : ""].join("")),
      ...fact("Publisher", d.publisher), ...fact("Licence", d.license), ...fact("Size on disk", d.size),
      ...fact("Repository", d.repository),
      ...fact("Homepage", d.homepage ? safeLink(d.homepage) : null),
      ...fact("Download page", d.download_url && d.download_url !== d.homepage ? safeLink(d.download_url) : null),
      ...fact("Support / contact", d.contact ? safeLink(d.contact) : null),
      ...fact("Running detection", trackingText(data.tracking)),
    ];
    if (facts.length) kids.push(H("dl", { class: "dm-facts" }, facts));

    if (kind !== "service" && window.Ext.groupMode && window.Ext.groupMode() === "category" && window.Ext.sidebar && window.Ext.sidebar.groupNames) {
      const app = (state.apps || []).find((a) => a.id === id);
      const sel = H("select", { id: "dmGroup", "aria-label": "Group" });
      sel.append(H("option", { value: "@auto", text: "Original (automatic)" }));
      window.Ext.sidebar.groupNames().forEach((g) => sel.append(H("option", { value: g, text: g })));
      sel.append(H("option", { value: "@new", text: "＋ New group…" }));
      // Set the value as a property: H() uses setAttribute, so `selected: false` would still mark the option selected
      // and the LAST group would always show (and could never be picked, since no change event fires).
      sel.value = app && [...sel.options].some((o) => o.value === app.category) ? app.category : "@auto";
      sel.addEventListener("change", async () => {
        let group = sel.value, create = false;
        if (group === "@new") { group = (prompt("Name for the new group") || "").trim(); if (!group) return; create = true; }
        const r = await postJson("/api/groups", { action: "move", app_id: id, group: group === "@auto" ? "" : group, create });
        if (!r.ok) { alert(r.data.error || "Could not move"); return; }
        if (typeof init === "function") init();
      });
      kids.push(H("div", { class: "dm-group" }, H("label", { for: "dmGroup", text: "Group " }), sel));
    }

    if (kind !== "service") kids.push(H("h4", { text: "Updates" }));
    const updateHost = H("div", {}, updateBlock(data.update, kind, origin));
    kids.push(updateHost);
    if (kind !== "service") {
      const btn = H("button", { class: "btn btn-small", type: "button", text: "Check for updates" });
      btn.addEventListener("click", async () => {
        btn.disabled = true; btn.textContent = "Checking…";
        const r = await postJson("/api/update", { id });      // no confirm: a read-only check
        if (token === openToken) updateHost.replaceChildren(updateBlock(r.data, kind, origin));
        btn.disabled = false; btn.textContent = "Check for updates";
      });
      kids.push(btn);
    }

    kids.push(H("h4", { text: "More from the web" }));
    const webHost = H("div", {});
    const renderWeb = (web) => {
      const out = [];
      (web.pages || []).forEach((p) => {
        out.push(H("div", { class: "dm-webpage" },
          H("div", { class: "dm-weblabel" }, safeLink(p.url, p.label), p.title ? ` · ${p.title}` : ""),
          p.description ? H("p", { class: "dm-desc", text: p.description }) : H("p", { class: "dm-muted", text: "That page has no description." })));
      });
      if (web.readme) {
        out.push(H("div", { class: "dm-webpage" },
          H("div", { class: "dm-weblabel" }, safeLink(web.readme.url, "README"), web.github ? ` · github.com/${web.github}` : ""),
          ...web.readme.excerpt.split(/\n{2,}/).map((t) => H("p", { class: "dm-desc", text: t }))));
      }
      if (web.release) {
        const have = d.installed_version ? ` You have ${d.installed_version}.` : "";
        out.push(H("p", { class: "dm-desc" }, "Latest release: ", safeLink(web.release.url, web.release.version || web.release.title || "see releases"),
          web.release.date ? ` (${web.release.date}).` : ".", have));
      }
      if (!out.length) out.push(H("p", { class: "dm-muted", text: "Nothing was found on the web pages we could read." }));
      (web.errors || []).forEach((e) => out.push(H("p", { class: "dm-muted", text: `Couldn't read: ${e}` })));
      out.push(H("p", { class: "dm-muted", text: `Looked up ${ago(web.fetched_at)}.` }));
      webHost.replaceChildren(...out);
    };
    if (data.web) renderWeb(data.web);
    else webHost.append(H("p", { class: "dm-muted", text: "Nothing looked up yet. This looks at the app's public pages (snapcraft.io, Flathub, its homepage, and GitHub when it has one). Only these pages are contacted, and only when you press the button." }));
    kids.push(webHost);
    const lookup = H("button", { class: "btn btn-small", type: "button", text: data.web ? "Look up again" : "Look up online" });
    lookup.addEventListener("click", async () => {
      lookup.disabled = true; lookup.textContent = "Reading pages… (up to a minute)";
      const r = await postJson("/api/details-web", { id, kind });
      if (token === openToken) {
        if (r.ok) renderWeb(r.data.web);
        else webHost.replaceChildren(H("p", { class: "dm-warn", text: r.data.error || "Look-up failed." }));
        lookup.disabled = false; lookup.textContent = "Look up again";
      }
    });
    kids.push(lookup);

    kids.push(H("h4", { text: "Where this information came from" }));
    const src = (d.sources || []).map((s) => H("li", {}, s.url ? safeLink(s.url, s.label) : document.createTextNode(s.label)));
    kids.push(H("ul", { class: "dm-sources" }, src.length ? src : H("li", { text: "Nothing could be read." })));
    kids.push(H("p", { class: "dm-muted", text: `Read from this machine's own package data. Saved ${ago(d.fetched_at)}.` }));
    const refresh = H("button", { class: "btn btn-small", type: "button", text: "Refresh" });
    refresh.addEventListener("click", async () => {
      refresh.disabled = true; refresh.textContent = "Reading…";
      const fresh = await getJson(`/api/info?id=${encodeURIComponent(id)}&kind=${encodeURIComponent(kind)}&refresh=1`);
      if (token === openToken) render(body, fresh, kind, id, name, token);
    });
    kids.push(refresh);

    // The user can add a link to improve what we know (stored per app, https only).
    const input = H("input", { type: "url", id: "dmHomepage", placeholder: "https://github.com/owner/project", value: d.user_homepage || "", "aria-label": "Homepage or GitHub URL" });
    const msg = H("span", { class: "ext-status", role: "status" });
    const save = H("button", { class: "btn btn-small", type: "button", text: "Save link" });
    save.addEventListener("click", async () => {
      const r = await postJson("/api/details-override", { id, kind, homepage: input.value.trim() });
      msg.className = `ext-status ${r.ok ? "ok" : "err"}`;
      msg.textContent = r.ok ? "Saved" : (r.data.error || "Could not save");
      if (r.ok && token === openToken) render(body, { ...data, details: r.data.details }, kind, id, name, token);
    });
    kids.push(H("h4", { text: "Homepage or GitHub link" }));
    kids.push(H("div", { class: "dm-link-row" }, input, save, msg));

    body.replaceChildren(...kids);
  }

  window.openInfo = open;
})();

/* Settings page: "Back up & restore". Export downloads one JSON file with everything you set up; Import reads one
 * back (merging into what you have, or replacing it). All text from the server is shown with textContent only. */
(() => {
  "use strict";
  const { H, postJson } = window.Ext;

  const LABELS = { settings: "settings", process_match: "tracked apps", icons: "icons", groups: "groups", links: "saved links", found: "lookups" };

  async function addSection() {
    const host = document.querySelector("#grid .group");
    if (!host || document.getElementById("backupSettings")) return;

    const status = H("div", { class: "ext-status", role: "status" });
    const say = (ok, text) => { status.className = `ext-status ${ok ? "ok" : "err"}`; status.textContent = text; };
    const notes = H("ul", { class: "ext-list" });

    const exportLink = H("a", { class: "btn primary", href: "/api/export", download: "", text: "Export settings" });
    const file = H("input", { type: "file", id: "importFile", accept: "application/json,.json" });
    const replace = H("input", { type: "checkbox", id: "importReplace" });
    const importBtn = H("button", { class: "btn", type: "button", text: "Import" });

    let armed = 0;
    importBtn.addEventListener("click", async () => {
      notes.replaceChildren();
      const f = file.files && file.files[0];
      if (!f) return say(false, "Choose a settings file first.");
      if (f.size > 16 * 1024 * 1024) return say(false, "That file is too large to be an AppDeck settings file.");
      if (replace.checked && !armed) {                                   // replacing deletes what is here: ask once more
        importBtn.textContent = "Really replace? Click again";
        armed = setTimeout(() => { armed = 0; importBtn.textContent = "Import"; }, 6000);
        return;
      }
      clearTimeout(armed); armed = 0; importBtn.textContent = "Import";
      let doc;
      try { doc = JSON.parse(await f.text()); } catch (e) { return say(false, "That file is not valid JSON."); }
      say(true, "Importing…");
      const r = await postJson("/api/import", { doc, replace: replace.checked });
      if (!r.ok) return say(false, r.data.error || "Import failed.");
      const parts = Object.entries(r.data.imported || {}).map(([k, n]) => `${n} ${LABELS[k] || k}`);
      say(true, `${r.data.mode === "replace" ? "Replaced with" : "Merged in"}: ${parts.join(", ") || "nothing"}.`);
      (r.data.notes || []).forEach((n) => notes.append(H("li", { text: n })));
      setTimeout(() => location.reload(), notes.children.length ? 6000 : 1500);   // show everything as it is now
    });

    const section = H("div", { class: "group ext-section", id: "backupSettings" },
      H("h2", { text: "Back up & restore" }),
      H("p", { class: "hint", text: "Settings, tracked apps, icons you picked or uploaded, groups, saved links and what AppDeck looked up are saved to one file, so you can keep a copy, move to another computer, or undo a mistake. Changes on these pages are saved automatically; the page also remembers where you were. Assistant chats and the launch and log history are not included." }),
      H("div", { class: "ext-row" }, exportLink),
      H("div", { class: "ext-field" }, H("label", { for: "importFile", text: "Import a settings file" }), file),
      H("div", { class: "ext-field" }, H("label", { for: "importReplace", text: "Replace what I have instead of merging into it" }), replace),
      H("div", { class: "ext-row" }, importBtn, status),
      notes);
    host.append(section);
  }

  const prev = window.renderSettings;
  if (typeof prev === "function") {
    window.renderSettings = async function (...args) {
      try { return await prev.apply(this, args); }
      finally { try { await addSection(); } catch (e) { console.error("backup section:", e); } }
    };
  }
})();

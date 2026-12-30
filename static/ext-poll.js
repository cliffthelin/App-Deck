/* Keeps the power buttons truthful: asks the server what is running every `status_poll_seconds`
 * (a Settings value, 2 to 300), pauses while the tab is hidden, and checks again shortly after a
 * power click. Also adds that setting to the Settings view. The page's own poll() does the drawing. */
(() => {
  "use strict";
  const { H, getJson, postJson } = window.Ext;

  let seconds = 5;
  let timer = 0;

  async function loadSetting() {
    try {
      const s = (await getJson("/api/settings")).settings;
      seconds = Math.min(300, Math.max(2, Number(s.status_poll_seconds) || 5));
    } catch (e) { /* keep the default */ }
  }

  function tick() {
    clearTimeout(timer);
    if (!document.hidden && typeof poll === "function") Promise.resolve(poll()).catch(() => {});
    timer = setTimeout(tick, seconds * 1000);
  }

  document.addEventListener("visibilitychange", () => { if (!document.hidden) tick(); });
  document.addEventListener("click", (e) => {
    if (!e.target.closest || !e.target.closest("[data-action='power']")) return;
    [1200, 3500, 8000].forEach((ms) => setTimeout(() => { if (typeof poll === "function") poll(); }, ms));   // a launch takes a moment to show up
  });

  async function addPollSetting() {
    const host = document.querySelector("#grid .group");
    if (!host || document.getElementById("pollSettings")) return;
    const input = H("input", { type: "number", id: "pollSeconds", min: "2", max: "300", step: "1", value: String(seconds) });
    const status = H("span", { class: "ext-status", role: "status" });
    const save = H("button", { class: "btn primary", type: "button", text: "Save" });
    save.addEventListener("click", async () => {
      const r = await postJson("/api/settings", { status_poll_seconds: Number(input.value) });
      status.className = `ext-status ${r.ok ? "ok" : "err"}`;
      status.textContent = r.ok ? "Saved" : (r.data.error || "Could not save");
      if (r.ok) { seconds = r.data.settings.status_poll_seconds; tick(); }
    });
    const section = H("div", { class: "group ext-section", id: "pollSettings" },
      H("h2", { text: "Running status" }),
      H("p", { class: "hint", text: "How often the page asks which apps are running, so a power button shows green while its app is up and gray when it is not. Between 2 and 300 seconds. It pauses while this tab is in the background." }),
      H("div", { class: "ext-field" }, H("label", { for: "pollSeconds", text: "Check every (seconds)" }), input),
      H("div", { class: "ext-row" }, save, status));
    window.Ext.autoSave(section, save);
    const anchor = document.getElementById("logSettings") || host.querySelector("h2");
    anchor.before ? (anchor.id === "logSettings" ? anchor.before(section) : anchor.after(section)) : host.append(section);
  }

  const prev = window.renderSettings;
  if (typeof prev === "function") {
    window.renderSettings = async function (...args) {
      try { return await prev.apply(this, args); }
      finally { try { await addPollSetting(); } catch (e) { console.error("poll setting:", e); } }
    };
  }

  loadSetting().then(tick);
})();

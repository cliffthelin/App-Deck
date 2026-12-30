/* Assistant section in Settings: provider, server + model, Detect, Claude model, key-variable NAME, consent, Test. */
(() => {
  "use strict";
  const { H, getJson, postJson } = window.Ext;

  async function addSection() {
    const host = document.querySelector("#grid .group");
    if (!host || document.getElementById("aiSettings")) return;
    const cfg = await getJson("/api/ai/config");
    const s = cfg.settings || {};
    const f = {};
    const field = (id, label, el) => { f[id] = el; return H("div", { class: "ext-field" }, H("label", { for: id, text: label }), el); };
    const provider = H("select", { id: "ai_provider" }, [["off", "Off"], ["openai_compat", "A model server (Ollama, llama.cpp, …)"], ["claude_cli", "Claude subscription"]]
      .map(([v, t]) => H("option", { value: v, text: t })));
    provider.value = ["off", "openai_compat", "claude_cli"].includes(s.ai_provider) ? s.ai_provider : "off"; // not selected:false (setAttribute makes that "selected")
    f.ai_provider = provider;
    const text = (id, v, ph) => H("input", { id, type: "text", value: v || "", placeholder: ph || "" });
    // H() uses setAttribute, so checked:false would become checked="false" (= ticked). Set the property instead.
    const check = (id, v) => { const box = H("input", { id, type: "checkbox" }); box.checked = !!v; return box; };
    const status = H("span", { class: "ext-status", role: "status" });
    const say = (ok, msg) => { status.className = `ext-status ${ok ? "ok" : "err"}`; status.textContent = msg; };
    const values = () => ({
      ai_provider: provider.value, ai_base_url: f.ai_base_url.value.trim(), ai_model: f.ai_model.value.trim(),
      ai_claude_model: f.ai_claude_model.value.trim(), ai_key_env: f.ai_key_env.value.trim(),
      ai_remote_ok: f.ai_remote_ok.checked, ai_search_sources: f.ai_search_sources.checked, ai_max_tokens: Number(f.ai_max_tokens.value),
    });
    const save = H("button", { class: "btn primary", type: "button", text: "Save", onclick: async () => {
      const r = await postJson("/api/settings", values()); say(r.ok, r.ok ? "Saved" : (r.data.error || "Could not save"));
    } });
    const test = H("button", { class: "btn", type: "button", text: "Test", onclick: async () => {
      const r = await postJson("/api/settings", values());
      if (!r.ok) return say(false, r.data.error || "Could not save");
      say(true, "Testing…"); const t = await postJson("/api/ai/test", {});
      say(t.ok, t.ok ? (t.data.reply || "Works") : (t.data.error || "Test failed"));
    } });
    const detect = H("button", { class: "btn", type: "button", text: "Detect", onclick: async () => {
      say(true, "Looking…"); const d = await postJson("/api/ai/detect", {});
      const found = (d.data.servers || [])[0];
      if (!found) return say(false, "No model server found on this computer.");
      provider.value = "openai_compat"; f.ai_base_url.value = found.base_url; f.ai_model.value = (found.models || [])[0] || "";
      const ollamaNote = /ollama/i.test(found.label) ? " Note: Ollama loads the model into memory when first asked, which can take a lot of GPU memory; Test will do that." : "";
      say(true, `Found ${found.label}.${ollamaNote} Press Save.`);
    } });
    const section = H("div", { class: "group ext-section", id: "aiSettings" },
      H("h2", { text: "Assistant" }),
      H("p", { class: "hint", text: "Chat about your apps. A model on this computer keeps everything here; Claude subscription sends your question and a short app list to Anthropic, only after you allow it below." }),
      field("ai_provider", "Provider", provider),
      field("ai_base_url", "Server address", text("ai_base_url", s.ai_base_url, "http://127.0.0.1:8080/v1")),
      field("ai_model", "Model name", text("ai_model", s.ai_model, "model name")),
      field("ai_claude_model", "Claude model (optional)", text("ai_claude_model", s.ai_claude_model)),
      field("ai_key_env", "Key variable NAME (never the key)", text("ai_key_env", s.ai_key_env, "e.g. MY_MODEL_KEY")),
      field("ai_max_tokens", "Max answer length", H("input", { id: "ai_max_tokens", type: "number", min: "200", max: "4000", value: String(s.ai_max_tokens || 1500) })),
      field("ai_remote_ok", "I agree questions + my app list may leave this computer", check("ai_remote_ok", s.ai_remote_ok)),
      field("ai_search_sources", "Also read this computer's package lists", check("ai_search_sources", s.ai_search_sources)),
      H("div", { class: "ext-row" }, save, test, detect, status));
    window.Ext.autoSave(section, save);                    // Test / Detect are not wired: they only run when pressed
    (document.getElementById("pollSettings") || host.querySelector("h2")).after(section);
  }

  const prev = window.renderSettings;
  if (typeof prev === "function") {
    window.renderSettings = async function (...a) {
      try { return await prev.apply(this, a); }
      finally { try { await addSection(); } catch (e) { console.error("ai settings:", e); } }
    };
  }
})();

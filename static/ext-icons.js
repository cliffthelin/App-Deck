/* Icon picker: use an emoji, upload your own image, or go back to the app's own icon.
 * Replaces the page's older picker (window.openIcon). Uploads are checked here for size/type and
 * again by the server, which looks at the file's real bytes. */
(() => {
  "use strict";
  const { H, postJson } = window.Ext;

  const MAX_BYTES = 512 * 1024;
  const TYPES = ["image/png", "image/jpeg", "image/webp", "image/svg+xml"];
  const EMOJI = ["🦙", "🗄️", "🐳", "☸️", "🌐", "💻", "🖥️", "🎵", "🎬", "🎨", "🖌️", "🖼️", "📝", "💬", "📒", "🚀", "🔧",
    "🧠", "🐍", "⚙️", "🔑", "📦", "🎮", "🧪", "🗺️", "📊", "📁", "🔒", "🛠️", "🧰", "📡", "🔍", "☁️", "⭐", "🔥", "🧩"];

  function close() {
    const m = document.getElementById("iconPickerModal");
    if (m) m.remove();
    document.removeEventListener("keydown", onKey);
  }
  function onKey(e) { if (e.key === "Escape") close(); }

  const toBase64 = (file) => new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result).split(",")[1] || "");
    r.onerror = () => reject(r.error);
    r.readAsDataURL(file);
  });

  async function refreshPage() {
    close();
    if (typeof init === "function") await init();    // re-reads apps + icons and redraws
  }

  function open(kind, id, name) {
    close();
    const status = H("p", { class: "ext-status", role: "status" });
    const say = (text, ok) => { status.className = `ext-status ${ok ? "ok" : "err"}`; status.textContent = text; };

    const save = async (icon) => {
      const r = await postJson("/api/icons", { id, icon });
      if (!r.ok) return say(r.data.error || "Could not save", false);
      await refreshPage();
    };

    const emojiGrid = H("div", { class: "icon-grid" }, EMOJI.map((e) =>
      H("button", { class: "icon-choice", type: "button", text: e, "aria-label": `Use ${e}`, onclick: () => save(e) })));
    const custom = H("input", { type: "text", id: "iconPickerCustom", maxlength: "8", placeholder: "Any emoji…", "aria-label": "Custom emoji" });
    const useCustom = H("button", { class: "btn", type: "button", text: "Use this emoji", onclick: () => { if (custom.value.trim()) save(custom.value.trim()); } });

    const sections = [
      H("h4", { text: "Emoji" }), emojiGrid,
      H("div", { class: "dm-link-row" }, custom, useCustom),
    ];

    if (kind !== "service") {
      const file = H("input", { type: "file", id: "iconPickerFile", accept: TYPES.join(","), "aria-label": "Image file" });
      const preview = H("img", { class: "icon-preview", alt: "", hidden: "" });
      let chosen = null;
      file.addEventListener("change", () => {
        chosen = file.files[0] || null;
        preview.hidden = true;
        if (!chosen) return;
        if (!TYPES.includes(chosen.type)) { chosen = null; return say("Use a PNG, JPEG, WebP or SVG image.", false); }
        if (chosen.size > MAX_BYTES) { chosen = null; return say(`That image is larger than ${MAX_BYTES / 1024} KB.`, false); }
        preview.src = URL.createObjectURL(chosen);
        preview.hidden = false;
        say("", true);
      });
      const upload = H("button", { class: "btn primary", type: "button", text: "Use this image" });
      upload.addEventListener("click", async () => {
        if (!chosen) return say("Choose an image first.", false);
        upload.disabled = true;
        try {
          const r = await postJson("/api/icon-upload", { id, data: await toBase64(chosen) });
          if (!r.ok) { say(r.data.error || "Upload failed", false); upload.disabled = false; return; }
          await refreshPage();
        } catch (e) { say("Could not read that file.", false); upload.disabled = false; }
      });
      sections.push(H("h4", { text: "Your own image" }),
        H("p", { class: "dm-muted", text: "PNG, JPEG, WebP or SVG, up to 512 KB. It stays on this computer." }),
        H("div", { class: "dm-link-row" }, file, upload), preview);
    }

    sections.push(H("h4", { text: "Original" }),
      H("button", { class: "btn", type: "button", text: "Use the app's own icon", onclick: () => save("") }), status);

    const modal = H("div", { class: "modal wide", role: "dialog", "aria-modal": "true", "aria-label": `Icon for ${name}` },
      H("h3", { text: `Icon for ${name}` }), H("div", { class: "sub", text: "Pick how this app looks on its card." }),
      sections,
      H("div", { class: "modal-actions" }, H("button", { class: "btn", type: "button", text: "Cancel", onclick: close })));
    const back = H("div", { class: "modal-backdrop", id: "iconPickerModal", onclick: (e) => { if (e.target === back) close(); } }, modal);
    document.body.append(back);
    document.addEventListener("keydown", onKey);
    emojiGrid.querySelector("button").focus();
  }

  window.openIcon = open;
})();

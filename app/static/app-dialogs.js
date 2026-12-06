"use strict";

function dialog(title, build) {
  const dlg = h("dialog");
  const body = h("div", { class: "dlg-body" });
  const close = () => { if (dlg.open) dlg.close(); };
  dlg.append(h("header", {}, h("h2", {}, title), h("button", { class: "btn small", type: "button", onclick: close }, "Close")), body);
  dlg.addEventListener("close", () => dlg.remove());
  build(body, close, dlg);
  document.body.append(dlg);
  dlg.showModal();
  return dlg;
}

async function showRecoveryCodes(codes, close, body, title = "Save your recovery codes") {
  const text = codes.join("\n");
  const codeList = h("pre", { class: "recovery-code-list", tabindex: "0" }, text);
  const error = h("p", { class: "error", role: "alert" });
  const copy = h("button", { class: "btn", type: "button" }, "Copy codes");
  const download = h("button", { class: "btn", type: "button" }, "Download TXT");
  copy.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(text); copy.textContent = "Copied"; }
    catch { error.textContent = "Clipboard access is unavailable. Select and copy the codes manually."; }
  });
  download.addEventListener("click", () => {
    const url = URL.createObjectURL(new Blob([`XACIONA recovery codes\n\n${text}\n\nEach code can be used once. Store this file securely.\n`], { type: "text/plain;charset=utf-8" }));
    const link = h("a", { href: url, download: "xaciona-recovery-codes.txt" });
    document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  const saved = h("button", { class: "btn primary", type: "button", onclick: close }, "I have saved my recovery codes");
  body.replaceChildren(
    h("p", { class: "recovery-warning" }, "These twelve recovery codes are shown only once. Each code can be used one time if you lose access to your authenticator. Save them somewhere secure before closing this window."),
    codeList,
    h("div", { class: "dlg-actions recovery-actions" }, copy, download, saved), error);
}

async function openTwoFactorSetup() {
  if (state.user?.two_factor_enabled) return manageTwoFactor();
  const dlg = dialog("Set up two-factor authentication", (body, close, dialogEl) => {
    const password = h("input", { type: "password", required: true, autocomplete: "current-password" });
    const start = h("button", { class: "btn primary", type: "button" }, "Continue");
    const error = h("p", { class: "error", role: "alert", "aria-live": "polite" });
    let setup = null, qrUrl = null;
    const setupPanel = h("div", { class: "totp-enrollment-panel", hidden: true });
    start.addEventListener("click", async () => {
      start.disabled = true; error.textContent = "";
      try {
        setup = await api("/api/me/totp/setup", { method: "POST", json: { password: password.value } });
        qrUrl = URL.createObjectURL(new Blob([setup.qr_svg], { type: "image/svg+xml" }));
        const code = h("input", { type: "text", inputmode: "numeric", autocomplete: "one-time-code", maxlength: "6", minlength: "6", placeholder: "Enter 6-digit code", required: true });
        const enable = h("button", { class: "btn primary", type: "button" }, "Confirm and enable");
        enable.addEventListener("click", async () => {
          enable.disabled = true; error.textContent = "";
          try {
            const result = await api("/api/me/totp/enable", { method: "POST", json: { code: code.value.trim() } });
            state.user.two_factor_enabled = true;
            await showRecoveryCodes(result.recovery_codes, close, body);
            if (state.view === "settings") renderSettingsMain();
          } catch (ex) { error.textContent = ex.message; enable.disabled = false; code.select(); }
        });
        setupPanel.hidden = false;
        setupPanel.replaceChildren(
          h("p", { class: "muted totp-intro" }, "Scan this QR code with an authenticator app. Enter the current six-digit code to finish setup."),
          h("div", { class: "totp-layout" },
            h("div", { class: "totp-qr-side" }, h("img", { class: "totp-qr", src: qrUrl, alt: "Authenticator setup QR code" }), h("small", {}, "Scan with your phone")),
            h("div", { class: "totp-details" }, h("b", {}, "Manual setup"), h("p", { class: "muted" }, "Enter this key in your authenticator app if you cannot scan the QR code."), h("code", { class: "totp-secret" }, setup.secret), h("label", { class: "field totp-uri-field" }, h("span", {}, "Authenticator setup link"), h("textarea", { readonly: true, rows: 3 }, setup.otpauth_uri)))),
          h("label", { class: "field totp-code-field" }, h("span", {}, "Current authenticator code"), code), enable);
      } catch (ex) { error.textContent = ex.message; start.disabled = false; }
    });
    const form = h("form", { onsubmit: (event) => { event.preventDefault(); start.click(); } },
      h("p", { class: "muted" }, "Verify your password before adding an authenticator app to this account."),
      h("label", { class: "field" }, h("span", {}, "Current password"), password), start);
    body.append(form, setupPanel, error);
    dialogEl.addEventListener("close", () => { if (qrUrl) URL.revokeObjectURL(qrUrl); }, { once: true });
  });
  dlg.classList.add("totp-dialog");
  return dlg;
}

async function manageTwoFactor() {
  if (!state.user?.two_factor_enabled) return openTwoFactorSetup();
  let security = { recovery_codes_remaining: 0 };
  try { security = await api("/api/me/security/status"); } catch { /* the panel remains usable */ }
  const dlg = dialog("Two-factor authentication", (body, close) => {
    const remaining = h("strong", {}, String(security.recovery_codes_remaining));
    const regen = h("button", { class: "btn", type: "button" }, "Generate new recovery codes");
    const note = state.user?.is_admin
      ? "Two-factor authentication is mandatory for global administrators. It cannot be disabled while this account has administrator privileges."
      : "Two-factor authentication is enabled for sign-in and sensitive account changes.";
    regen.addEventListener("click", async () => {
      regen.disabled = true;
      try {
        const result = await apiWithStepUp("/api/me/totp/recovery-codes/regenerate", { method: "POST", json: {} },
          "account.totp.recovery.regenerate", "Regenerate all recovery codes. Existing unused codes will stop working.", { allowRecovery: false });
        if (!result) { regen.disabled = false; return; }
        await showRecoveryCodes(result.recovery_codes, close, body, "New recovery codes");
      } catch (ex) { toast(ex.message); regen.disabled = false; }
    });
    const actions = [regen];
    if (!state.user?.is_admin) {
      actions.push(h("button", { class: "btn danger-btn", type: "button", onclick: async () => {
        try {
          const result = await apiWithStepUp("/api/me/totp/disable", { method: "POST", json: {} },
            "account.totp.disable", "Disable two-factor authentication for this account.");
          if (!result) return;
          state.user.two_factor_enabled = false; close(); toast("Two-factor authentication has been turned off.");
          if (state.view === "settings") renderSettingsMain();
        } catch (ex) { toast(ex.message); }
      } }, "Disable 2FA"));
    }
    body.append(
      h("p", { class: "muted" }, note),
      h("div", { class: "recovery-count-row" }, h("span", {}, "Unused recovery codes: "), remaining, h("span", {}, " codes.")),
      h("div", { class: "dlg-actions" }, ...actions));
  });
  dlg.classList.add("totp-dialog");
  return dlg;
}

function maybePromptTwoFactor() {
  if (!state.user || state.user.two_factor_enabled || state.user.is_admin) return;
  let alreadyPrompted = false;
  try { alreadyPrompted = localStorage.getItem(`xaciona-2fa-prompted-${state.user.id}`) === "1"; } catch { /* ignore */ }
  if (alreadyPrompted) return;
  try { localStorage.setItem(`xaciona-2fa-prompted-${state.user.id}`, "1"); } catch { /* ignore */ }
  setTimeout(() => { if (state.user && !state.user.two_factor_enabled && !state.user.is_admin) openTwoFactorSetup(); }, 700);
}

function askText(title, label, { password = false, confirmLabel = "Save" } = {}) {
  return new Promise((resolve) => {
    let answer = null;
    const dlg = dialog(title, (body, close) => {
      const input = h("input", { type: password ? "password" : "text", autocomplete: "new-password", required: true });
      const form = h("form", {
        onsubmit: (e) => { e.preventDefault(); answer = input.value; close(); },
      }, h("label", { class: "field" }, h("span", {}, label), input),
      h("div", { class: "dlg-actions" },
        h("button", { class: "btn", type: "button", onclick: close }, "Cancel"),
        h("button", { class: "btn primary", type: "submit" }, confirmLabel)));
      body.append(form);
      setTimeout(() => input.focus(), 0);
    });
    dlg.addEventListener("close", () => resolve(answer));
  });
}


/* Native, dependency-free circular profile-picture cropper. The chosen crop is
   previewed locally immediately and saved with the account when sign-up completes. */
async function cropProfilePicture(file) {
  const objectUrl = URL.createObjectURL(file);
  const source = new Image();
  try {
    source.src = objectUrl;
    if (source.decode) await source.decode();
    else await new Promise((resolve, reject) => {
      source.onload = resolve;
      source.onerror = () => reject(new Error("Could not open that picture"));
    });
  } catch {
    URL.revokeObjectURL(objectUrl);
    throw new Error("Could not open that picture");
  }

  return new Promise((resolve) => {
    const dlg = h("dialog", { class: "avatar-crop-dialog", "aria-label": "Crop profile picture" });
    const title = h("h2", {}, "Adjust profile picture");
    const closeButton = h("button", { class: "icon-btn", type: "button", title: "Close cropper", "aria-label": "Close cropper" }, icon("close"));
    const header = h("header", {}, title, closeButton);
    const stage = h("div", { class: "avatar-crop-stage", role: "img", "aria-label": "Circular crop preview. Drag the picture to reposition it." });
    const cropImage = h("img", { alt: "", draggable: "false" });
    cropImage.src = objectUrl;
    stage.append(cropImage);
    const hint = h("p", { class: "avatar-crop-hint" }, "Drag to choose the visible area");
    const zoomLabel = h("label", { class: "avatar-crop-zoom" }, h("span", {}, "Zoom"));
    const zoom = h("input", { type: "range", min: "100", max: "300", value: "100", step: "1", "aria-label": "Zoom profile picture" });
    const zoomValue = h("span", { class: "avatar-crop-zoom-value" }, "100%");
    zoomLabel.append(zoom, zoomValue);
    const cancel = h("button", { class: "btn small", type: "button" }, "Cancel");
    const usePhoto = h("button", { class: "btn primary small", type: "button" }, "Use photo");
    const actions = h("div", { class: "dlg-actions avatar-crop-actions" }, cancel, usePhoto);
    dlg.append(header, h("div", { class: "avatar-crop-body" }, stage, hint, zoomLabel, actions));
    document.body.append(dlg);

    let stageSize = 0;
    let baseScale = 1;
    let scale = 1;
    let left = 0;
    let top = 0;
    let dragging = false;
    let lastX = 0;
    let lastY = 0;
    let result = null;
    let settled = false;

    const clampPosition = () => {
      const width = source.naturalWidth * scale;
      const height = source.naturalHeight * scale;
      left = Math.min(0, Math.max(stageSize - width, left));
      top = Math.min(0, Math.max(stageSize - height, top));
    };
    const paint = () => {
      cropImage.style.width = `${source.naturalWidth * scale}px`;
      cropImage.style.height = `${source.naturalHeight * scale}px`;
      cropImage.style.left = `${left}px`;
      cropImage.style.top = `${top}px`;
    };
    const finish = (value) => {
      if (settled) return;
      settled = true;
      URL.revokeObjectURL(objectUrl);
      dlg.remove();
      resolve(value);
    };
    const close = () => { result = null; if (dlg.open) dlg.close(); else finish(null); };

    dlg.addEventListener("close", () => finish(result));
    dlg.addEventListener("click", (event) => { if (event.target === dlg) close(); });
    dlg.addEventListener("cancel", () => { result = null; });
    closeButton.addEventListener("click", close);
    cancel.addEventListener("click", close);

    const initialize = () => {
      stageSize = stage.clientWidth;
      baseScale = Math.max(stageSize / source.naturalWidth, stageSize / source.naturalHeight);
      scale = baseScale;
      left = (stageSize - source.naturalWidth * scale) / 2;
      top = (stageSize - source.naturalHeight * scale) / 2;
      clampPosition();
      paint();
    };
    requestAnimationFrame(initialize);

    stage.addEventListener("pointerdown", (event) => {
      dragging = true;
      lastX = event.clientX;
      lastY = event.clientY;
      stage.setPointerCapture?.(event.pointerId);
    });
    stage.addEventListener("pointermove", (event) => {
      if (!dragging) return;
      left += event.clientX - lastX;
      top += event.clientY - lastY;
      lastX = event.clientX;
      lastY = event.clientY;
      clampPosition();
      paint();
    });
    const stopDragging = () => { dragging = false; };
    stage.addEventListener("pointerup", stopDragging);
    stage.addEventListener("pointercancel", stopDragging);
    stage.addEventListener("lostpointercapture", stopDragging);

    zoom.addEventListener("input", () => {
      const factor = Number(zoom.value) / 100;
      const focusX = (stageSize / 2 - left) / scale;
      const focusY = (stageSize / 2 - top) / scale;
      scale = baseScale * factor;
      left = stageSize / 2 - focusX * scale;
      top = stageSize / 2 - focusY * scale;
      clampPosition();
      paint();
      zoomValue.textContent = `${zoom.value}%`;
    });

    usePhoto.addEventListener("click", () => {
      try {
        const cropX = (0 - left) / scale;
        const cropY = (0 - top) / scale;
        const cropSide = stageSize / scale;
        const canvas = document.createElement("canvas");
        canvas.width = 512;
        canvas.height = 512;
        const context = canvas.getContext("2d");
        if (!context) throw new Error("Your browser could not crop this picture");
        context.clearRect(0, 0, 512, 512);
        context.save();
        context.beginPath();
        context.arc(256, 256, 256, 0, Math.PI * 2);
        context.clip();
        context.drawImage(source, cropX, cropY, cropSide, cropSide, 0, 0, 512, 512);
        context.restore();
        const webp = canvas.toDataURL("image/webp", 0.92);
        result = webp.startsWith("data:image/webp,") ? webp : canvas.toDataURL("image/png");
        dlg.close();
      } catch (error) {
        hint.textContent = error.message || "Could not crop that picture";
        hint.classList.add("error");
      }
    });

    dlg.showModal();
  });
}

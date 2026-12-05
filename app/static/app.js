"use strict";
/* XACIONA browser app. All user text is inserted with textContent (never innerHTML). */

const $ = (sel, root = document) => root.querySelector(sel);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) {
    if (kid == null || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

function icon(name) {
  const paths = {
    search: "M11 19a8 8 0 1 1 0-16 8 8 0 0 1 0 16ZM17 17l4 4",
    refresh: "M20 7v5h-5M4 17v-5h5M5.6 9A7 7 0 0 1 18 6l2 6M4 12l2 6a7 7 0 0 0 12.4-3",
    bell: "M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9ZM10 21h4",
    more: "M5 12h.01M12 12h.01M19 12h.01",
    plus: "M12 5v14M5 12h14",
    edit: "M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L8 18l-4 1 1-4Z",
    settings: "M12 8.5a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7ZM19.4 15a1.7 1.7 0 0 0 .34 1.88l.06.06-1.7 2.94-.09-.03a1.7 1.7 0 0 0-1.84.5l-.05.07h-3.4l-.04-.08a1.7 1.7 0 0 0-1.58-1.07 1.7 1.7 0 0 0-.53.08l-.08.03-2.94-1.7.03-.09a1.7 1.7 0 0 0-.5-1.84l-.07-.05v-3.4l.08-.04a1.7 1.7 0 0 0 1.07-1.58 1.7 1.7 0 0 0-.08-.53l-.03-.08 1.7-2.94.09.03a1.7 1.7 0 0 0 1.84-.5l.05-.07h3.4l.04.08a1.7 1.7 0 0 0 1.58 1.07 1.7 1.7 0 0 0 .53-.08l.08-.03 2.94 1.7-.03.09a1.7 1.7 0 0 0 .5 1.84l.07.05v3.4l-.08.04a1.7 1.7 0 0 0-1.39.95Z",
    profile: "M20 21a8 8 0 0 0-16 0M12 13a5 5 0 1 0 0-10 5 5 0 0 0 0 10Z",
    privacy: "M12 22s8-4 8-11V5l-8-3-8 3v6c0 7 8 11 8 11ZM9 12l2 2 4-4",
    back: "m15 18-6-6 6-6M9 12h12",
    clip: "m21.4 11.1-8.5 8.5a6 6 0 0 1-8.5-8.5l9.2-9.2a4 4 0 0 1 5.7 5.7l-9.2 9.2a2 2 0 0 1-2.8-2.8l8.5-8.5",
    send: "m22 2-7 20-4-9-9-4 20-7ZM22 2 11 13",
    users: "M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8ZM22 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75",
    close: "M18 6 6 18M6 6l12 12",
    moon: "M20.5 14.5A8.5 8.5 0 0 1 9.5 3.5 8.5 8.5 0 1 0 20.5 14.5Z",
    monitor: "M3 4h18v13H3zM8 21h8M12 17v4",
    sun: "M12 3v2M12 19v2M3 12h2M19 12h2M5.64 5.64l1.42 1.42M16.94 16.94l1.42 1.42M18.36 5.64l-1.42 1.42M7.06 16.94l-1.42 1.42M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z",
    file: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6M8 13h8M8 17h8",
    picture: "M4 4h16v16H4zM8.5 10a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3ZM20 15l-5-5L5 20",
    document: "M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zM14 2v6h6M8 13h8M8 17h6",
    music: "M9 18V5l12-2v13M9 18a3 3 0 1 1-3-3c1.66 0 3 1.34 3 3ZM21 16a3 3 0 1 1-3-3c1.66 0 3 1.34 3 3Z",
    drive: "M3 7h6l2 2h10v10H3zM3 7V5a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v2",
    download: "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3",
    star: "m12 3 2.8 5.7 6.2.9-4.5 4.4 1.1 6.2L12 17.3l-5.6 2.9 1.1-6.2L3 9.6l6.2-.9Z",
    eye: "M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7-10-7-10-7ZM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6Z",
  };
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("width", "18");
  svg.setAttribute("height", "18");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.8");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
  path.setAttribute("d", paths[name] || paths.more);
  svg.append(path);
  return svg;
}

const state = {
  user: null, groups: [], activeId: null, users: [],
  msgs: new Map(), hasMore: new Map(), members: new Map(),
  online: new Set(), unread: new Map(), ws: null, membersOpen: false,
  railFilter: "all", railSearch: "",
  chatSearch: "",
  retry: 0, closing: false,
  themeMode: document.documentElement.dataset.theme || "system",
  attachmentMenu: null, attachmentButton: null,
  view: "chat", settingsSection: "profile", settingsData: null, settingsAccordion: null,
  blockDrawerOpen: false,
  adminRequests: [], joinNotificationQueue: [], joinNoticeTimer: null, joinNoticeActive: false,
  seenJoinRequestIds: new Set(),
  serverMonitorTimer: null, serverUsersTimer: null, serverSecurityTimer: null, adminAccountsTimer: null,
  serverHistory: { cpu: [], ram: [], gpu: [], network: [] },
  replyTo: null, replyPreviewElement: null, contextMenu: null, contextMenuDismissListener: null, touchMenuTimer: null,
};

const THEME_MODES = ["system", "dark", "light"];
const THEME_META = {
  system: { label: "System theme", icon: "monitor" },
  dark: { label: "Dark theme", icon: "moon" },
  light: { label: "Light theme", icon: "sun" },
};

function setThemeMode(mode, notify = false) {
  if (!THEME_MODES.includes(mode)) mode = "system";
  state.themeMode = mode;
  document.documentElement.dataset.theme = mode;
  try { localStorage.setItem("xaciona-theme-mode", mode); } catch { /* storage may be disabled */ }
  const prefersDark = window.matchMedia?.("(prefers-color-scheme: dark)").matches;
  $("meta[name='theme-color']")?.setAttribute("content", mode === "dark" || (mode === "system" && prefersDark) ? "#171717" : "#ffffff");
  const button = $("#theme-toggle");
  if (button) {
    const meta = THEME_META[mode];
    button.replaceChildren(icon(meta.icon));
    button.title = `${meta.label} — click to change`;
    button.setAttribute("aria-label", `${meta.label}. Click to change theme`);
    button.dataset.mode = mode;
  }
  // Theme changes are intentionally silent; they should never open a notice dialog.
}

function cycleThemeMode() {
  const current = THEME_MODES.indexOf(state.themeMode);
  setThemeMode(THEME_MODES[(current + 1) % THEME_MODES.length], false);
}

function updateViewportMetrics() {
  const viewport = window.visualViewport;
  const height = Math.round(viewport?.height || window.innerHeight);
  const top = Math.round(viewport?.offsetTop || 0);
  document.documentElement.style.setProperty("--app-height", `${height}px`);
  document.documentElement.style.setProperty("--vv-top", `${top}px`);
}

updateViewportMetrics();
window.addEventListener("resize", updateViewportMetrics, { passive: true });
window.visualViewport?.addEventListener("resize", updateViewportMetrics, { passive: true });
window.visualViewport?.addEventListener("scroll", updateViewportMetrics, { passive: true });
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && state.user) {
    renderRows();
    refreshGroups().catch(() => { /* the normal reconnect path will refresh */ });
  }
});
const systemColorScheme = window.matchMedia?.("(prefers-color-scheme: dark)");
systemColorScheme?.addEventListener?.("change", () => {
  if (state.themeMode === "system") setThemeMode("system");
});

document.addEventListener("pointerdown", (event) => {
  if (state.attachmentMenu?.classList.contains("open") &&
      !state.attachmentMenu.contains(event.target) &&
      !state.attachmentButton?.contains(event.target)) closeAttachmentMenu();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeAttachmentMenu();
});

function closeAttachmentMenu() {
  if (!state.attachmentMenu) return;
  state.attachmentMenu.classList.remove("open");
  state.attachmentMenu.setAttribute("aria-hidden", "true");
  state.attachmentButton?.setAttribute("aria-expanded", "false");
}

function toggleAttachmentMenu() {
  if (!state.attachmentMenu) return;
  const opening = !state.attachmentMenu.classList.contains("open");
  if (opening) {
    state.attachmentMenu.classList.add("open");
    state.attachmentMenu.setAttribute("aria-hidden", "false");
    state.attachmentButton?.setAttribute("aria-expanded", "true");
  } else closeAttachmentMenu();
}

/* ---------------------------------------------------------------- helpers */
async function api(path, opts = {}) {
  const init = { method: opts.method || "GET", headers: { ...(opts.headers || {}) }, credentials: "same-origin", signal: opts.signal };
  if (opts.json !== undefined) {
    init.body = JSON.stringify(opts.json);
    init.headers["Content-Type"] = "application/json";
  } else if (opts.body !== undefined) {
    init.body = opts.body;
  }
  const res = await fetch(path, init);
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (!res.ok) {
    if (res.status === 401 && state.user && !opts.quiet401) signedOut();
    let msg = data && data.detail ? data.detail : res.statusText;
    if (Array.isArray(msg)) msg = "Please check what you entered.";
    throw Object.assign(new Error(msg), { status: res.status, data });
  }
  return data;
}

// Request a short-lived, one-use grant. The raw grant exists only in memory and
// is sent in a header for the one operation it authorizes.
function requestStepUp(actionScope, description = "Confirm this sensitive action", options = {}) {
  const allowRecovery = options.allowRecovery !== false;
  return new Promise((resolve) => {
    let settled = false;
    const finish = (value) => { if (settled) return; settled = true; resolve(value); };
    const dlg = dialog("Confirm your identity", (body, close, dialogEl) => {
      const password = h("input", { type: "password", required: true, autocomplete: "current-password", maxlength: "256" });
      const factor = state.user?.two_factor_enabled
        ? h("input", { type: "text", required: true, autocomplete: "one-time-code", autocapitalize: "characters", spellcheck: "false", placeholder: allowRecovery ? "6-digit authenticator or recovery code" : "6-digit authenticator code" })
        : null;
      const error = h("p", { class: "error", role: "alert", "aria-live": "polite" });
      const submit = h("button", { class: "btn primary", type: "submit" }, "Verify and continue");
      const form = h("form", { onsubmit: async (event) => {
        event.preventDefault(); error.textContent = ""; submit.disabled = true;
        const payload = { password: password.value, action_scope: actionScope };
        if (factor) {
          const entered = factor.value.trim();
          if (/^\d{6}$/.test(entered)) payload.code = entered;
          else if (allowRecovery) payload.recovery_code = entered;
          else { error.textContent = "Enter a current six-digit authenticator code."; submit.disabled = false; factor.focus(); return; }
        }
        try {
          const result = await api("/api/me/security/verify", { method: "POST", json: payload });
          finish(result.grant);
          close();
        } catch (ex) { error.textContent = ex.message; submit.disabled = false; if (factor) factor.select(); }
      } },
        h("p", { class: "muted step-up-description" }, description),
        h("label", { class: "field" }, h("span", {}, "Current password"), password),
        factor && h("label", { class: "field" }, h("span", {}, "Authenticator or recovery code"), factor),
        factor && h("p", { class: "muted step-up-note" }, allowRecovery
          ? "Authenticator codes can only be used once. A saved recovery code is an alternative and is also single-use."
          : "A current, unused authenticator code is required for this recovery-code operation."),
        error, h("div", { class: "dlg-actions" },
          h("button", { class: "btn", type: "button", onclick: close }, "Cancel"), submit));
      body.append(form);
      password.focus();
      dialogEl.addEventListener("close", () => finish(null), { once: true });
    });
    dlg.classList.add("step-up-dialog");
  });
}

async function apiWithStepUp(path, opts, actionScope, description, stepUpOptions = {}) {
  const grant = await requestStepUp(actionScope, description, stepUpOptions);
  if (!grant) return null;
  return api(path, { ...(opts || {}), headers: { ...((opts && opts.headers) || {}), "X-Xaciona-Step-Up": grant } });
}

// App feedback is presented in the same accessible, theme-aware modal style as
// account and privacy confirmations, rather than a transient browser-style toast.
const noticeQueue = [];
let noticeDialogOpen = false;
function toast(text) {
  const message = String(text ?? "").trim();
  if (!message) return;
  noticeQueue.push(message);
  showNextNoticeDialog();
}

function showNextNoticeDialog() {
  if (noticeDialogOpen || noticeQueue.length === 0) return;
  noticeDialogOpen = true;
  const message = noticeQueue.shift();
  const dlg = h("dialog", { class: "message-dialog", role: "alertdialog", "aria-modal": "true", "aria-labelledby": "message-dialog-title" });
  const close = () => { if (dlg.open) dlg.close(); };
  const ok = h("button", { class: "btn primary", type: "button", onclick: close }, "OK");
  dlg.append(
    h("header", {}, h("h2", { id: "message-dialog-title" }, "XACIONA")),
    h("div", { class: "message-dialog-body" }, h("p", {}, message)),
    h("footer", { class: "message-dialog-actions" }, ok),
  );
  dlg.addEventListener("cancel", (event) => { event.preventDefault(); close(); });
  dlg.addEventListener("close", () => {
    dlg.remove();
    noticeDialogOpen = false;
    showNextNoticeDialog();
  }, { once: true });
  document.body.append(dlg);
  dlg.showModal();
  ok.focus();
}

function confirmDialog(title, message, confirmLabel = "Confirm", danger = false) {
  return new Promise((resolve) => {
    let accepted = false;
    const dlg = dialog(title, (body, close) => {
      body.append(
        h("p", { class: "confirm-dialog-message" }, message),
        h("div", { class: "dlg-actions" },
          h("button", { class: "btn", type: "button", onclick: close }, "Cancel"),
          h("button", { class: "btn " + (danger ? "danger" : "primary"), type: "button", onclick: () => { accepted = true; close(); } }, confirmLabel)),
      );
    });
    dlg.setAttribute("role", "alertdialog");
    dlg.setAttribute("aria-modal", "true");
    dlg.setAttribute("aria-label", title);
    dlg.addEventListener("close", () => resolve(accepted), { once: true });
  });
}

function fmtSize(n) {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return (i === 0 ? n : n.toFixed(n >= 100 ? 0 : 1)) + " " + units[i];
}
const fmtTime = (ts) => new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
function fmtListTime(ts) {
  if (!ts) return "";
  const date = new Date(ts * 1000);
  if (dayKey(ts) === dayKey(Math.floor(Date.now() / 1000))) return fmtTime(ts);
  if (dayKey(ts) === dayKey(Math.floor(Date.now() / 1000) - 86400)) return "Yesterday";
  return date.toLocaleDateString([], { weekday: "short" });
}
const dayKey = (ts) => { const d = new Date(ts * 1000); return `${d.getFullYear()}-${d.getMonth()}-${d.getDate()}`; };
function dayLabel(ts) {
  const now = Math.floor(Date.now() / 1000);
  if (dayKey(ts) === dayKey(now)) return "Today";
  if (dayKey(ts) === dayKey(now - 86400)) return "Yesterday";
  return new Date(ts * 1000).toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" });
}
// Avatar images use the authenticated fetch path rather than relying on a bare <img>
// request. This is important for DMs: avatar resources are session-protected, and
// an explicit same-origin fetch guarantees the session cookie is sent on every view.
const avatarObjectUrls = new Map();
const avatarFetches = new Map();
async function loadAvatarObjectUrl(imageUrl) {
  if (avatarObjectUrls.has(imageUrl)) return avatarObjectUrls.get(imageUrl);
  if (avatarFetches.has(imageUrl)) return avatarFetches.get(imageUrl);
  const pending = (async () => {
    const response = await fetch(imageUrl, {
      method: "GET", credentials: "same-origin", cache: "no-store",
      headers: { Accept: "image/avif,image/webp,image/png,image/jpeg,image/gif" },
    });
    if (!response.ok) throw new Error(`Avatar request failed (${response.status})`);
    const blob = await response.blob();
    if (!blob.type.startsWith("image/")) throw new Error("Avatar response was not an image");
    const objectUrl = URL.createObjectURL(blob);
    avatarObjectUrls.set(imageUrl, objectUrl);
    return objectUrl;
  })().finally(() => avatarFetches.delete(imageUrl));
  avatarFetches.set(imageUrl, pending);
  return pending;
}

function clearAvatarImageCache() {
  for (const url of avatarObjectUrls.values()) URL.revokeObjectURL(url);
  avatarObjectUrls.clear();
  avatarFetches.clear();
}

function avatar(name, id, imageUrl = null, bio = "") {
  const initials = name.trim().split(/\s+/).slice(0, 2).map((w) => w[0] || "").join("").toUpperCase() || "?";
  const a = h("span", { class: "avatar", "aria-hidden": "true" }, initials);
  a.style.setProperty("--avatar-tone", `${91 - (Math.abs(Number(id) || 0) % 4) * 5}%`);
  a.title = bio ? `${name} — ${bio}` : name;
  if (imageUrl) {
    const img = h("img", { alt: "", decoding: "async", draggable: "false" });
    img.addEventListener("load", () => a.classList.add("has-image"), { once: true });
    img.addEventListener("error", () => { img.remove(); a.classList.remove("has-image"); }, { once: true });
    a.append(img);
    loadAvatarObjectUrl(imageUrl)
      .then((objectUrl) => { img.src = objectUrl; })
      .catch(() => { img.remove(); a.classList.remove("has-image"); });
  }
  return a;
}
const activeGroup = () => state.groups.find((g) => g.id === state.activeId) || null;
const userById = (id) => state.users.find((u) => u.id === id);

/* ---------------------------------------------------------------- dialogs */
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
    h("p", { class: "recovery-warning" }, "These ten recovery codes are shown only once. Each code can be used one time if you lose access to your authenticator. Save them somewhere secure before closing this window."),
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
      h("div", { class: "recovery-count-row" }, h("span", {}, "Unused recovery codes"), remaining),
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

/* ---------------------------------------------------------------- sign in */
async function boot() {
  try {
    state.user = await api("/api/me", { quiet401: true });
    await startApp();
  } catch {
    await api("/api/setup-status");
    renderAuth();
  }
}

function renderAuth() {
  document.title = "Log into XACIONA";
  let pendingToken = "";
  try { pendingToken = sessionStorage.getItem("xaciona-pending-request") || ""; } catch { /* storage can be disabled */ }
  let mode = pendingToken ? "pending" : "login";
  let signupStage = "credentials";
  let credentials = { username: "", password: "", confirm: "" };
  let avatarData = "";
  let pendingStatus = { status: "pending", denied_count: 0, data_purged: false };
  let pendingPollTimer = null;
  const card = h("section", { class: "auth-card" });

  const makePasswordControl = (input, label) => h("label", { class: "field password-field" },
    h("span", {}, label),
    h("span", { class: "password-control" }, input,
      h("button", { class: "icon-btn password-eye", type: "button", title: "Show password", "aria-label": "Show password", onclick: (e) => {
        const visible = input.type === "password";
        input.type = visible ? "text" : "password";
        e.currentTarget.setAttribute("aria-label", visible ? "Hide password" : "Show password");
        e.currentTarget.title = visible ? "Hide password" : "Show password";
      } }, icon("eye"))));

  const stopPendingPoll = () => { if (pendingPollTimer) clearTimeout(pendingPollTimer); pendingPollTimer = null; };
  const schedulePendingPoll = () => {
    stopPendingPoll();
    if (mode !== "pending" || !pendingToken) return;
    pendingPollTimer = setTimeout(async () => {
      try {
        const next = await api("/api/join-request/status", { method: "POST", quiet401: true, json: { request_token: pendingToken } });
        const changed = next.status !== pendingStatus.status || next.denied_count !== pendingStatus.denied_count || next.data_purged !== pendingStatus.data_purged;
        pendingStatus = next;
        if (changed) render(); else schedulePendingPoll();
      } catch (error) {
        pendingStatus = { ...pendingStatus, status: "missing", data_purged: true };
        render();
      }
    }, 4500);
  };

  const render = () => {
    stopPendingPoll();
    const err = h("p", { class: "error", role: "alert", "aria-live": "polite" });
    let title = mode === "signup" ? "Create your XACIONA account" : "Log into XACIONA";
    let form;

    if (mode === "pending") {
      const status = pendingStatus.status;
      if (status === "approved") {
        title = "Request approved";
        form = h("div", { class: "join-status-panel" },
          h("div", { class: "join-status-mark approved" }, "✓"),
          h("h2", {}, "You're approved!"),
          h("p", {}, "The administrator approved your request. You can now sign in with the username and password you created."),
          h("button", { class: "btn primary", type: "button", onclick: () => { try { sessionStorage.removeItem("xaciona-pending-request"); } catch {} pendingToken = ""; mode = "login"; render(); } }, "Go to Login"));
      } else if (pendingStatus.data_purged || status === "missing") {
        title = "Request closed";
        form = h("div", { class: "join-status-panel" },
          h("div", { class: "join-status-mark denied" }, "!"),
          h("h2", {}, "Your request was denied three times."),
          h("p", {}, "Your submitted profile picture and profile details have been removed. Please contact the server administrator for next steps."),
          h("button", { class: "btn", type: "button", onclick: () => { try { sessionStorage.removeItem("xaciona-pending-request"); } catch {} pendingToken = ""; mode = "login"; render(); } }, "Back to Login"));
      } else if (status === "denied") {
        title = "Request not approved";
        form = h("div", { class: "join-status-panel" },
          h("div", { class: "join-status-mark denied" }, "×"),
          h("h2", {}, "Sorry, the admin rejected your request :("),
          h("p", {}, `You can send the same request again. Rejections: ${pendingStatus.denied_count} of 3.`),
          h("button", { class: "btn primary", type: "button", onclick: async (event) => {
            const button = event.currentTarget; button.disabled = true;
            try { await api("/api/join-request/resubmit", { method: "POST", json: { request_token: pendingToken } }); pendingStatus = { ...pendingStatus, status: "pending" }; render(); }
            catch (ex) { err.textContent = ex.message; button.disabled = false; }
          } }, "Send Again?"), err);
      } else {
        title = "Request is sent";
        form = h("div", { class: "join-status-panel" },
          h("div", { class: "join-status-mark waiting" }, "…"),
          h("h2", {}, "Request is sent"),
          h("p", {}, "Your request is waiting for administrator review. You'll be able to log in after an admin approves it."),
          h("p", { class: "join-status-note" }, "You can leave this page open; XACIONA will check for an update automatically."),
          h("button", { class: "btn", type: "button", onclick: () => { stopPendingPoll(); mode = "login"; render(); } }, "Back to Login"));
      }
      card.replaceChildren(h("h1", { class: "auth-title" }, title), form);
      schedulePendingPoll();
      return;
    }

    if (mode === "twofactor") {
      title = "Verify it's you";
      let recoveryMode = false;
      const code = h("input", { type: "text", inputmode: "numeric", autocomplete: "one-time-code", maxlength: "6", minlength: "6", pattern: "[0-9]{6}", required: true, placeholder: "000000", "aria-label": "6-digit authenticator code" });
      const factorLabel = h("span", {}, "Authenticator code");
      const toggleRecovery = h("button", { class: "auth-link auth-recovery-toggle", type: "button" }, "Use a recovery code instead");
      const submit = h("button", { class: "btn primary", type: "submit" }, "Verify and Sign In");
      toggleRecovery.addEventListener("click", () => {
        recoveryMode = !recoveryMode;
        factorLabel.textContent = recoveryMode ? "One-time recovery code" : "Authenticator code";
        code.type = "text"; code.inputMode = recoveryMode ? "text" : "numeric";
        code.maxLength = recoveryMode ? 40 : 6; code.minLength = recoveryMode ? 32 : 6;
        code.pattern = recoveryMode ? "[A-Fa-f0-9-]{32,40}" : "[0-9]{6}";
        code.placeholder = recoveryMode ? "Enter one saved recovery code" : "000000";
        code.value = ""; toggleRecovery.textContent = recoveryMode ? "Use an authenticator code instead" : "Use a recovery code instead";
      });
      form = h("form", { onsubmit: async (event) => {
        event.preventDefault(); err.textContent = ""; submit.disabled = true;
        try {
          const payload = recoveryMode ? { recovery_code: code.value.trim() } : { code: code.value.trim() };
          state.user = await api("/api/login/2fa", { method: "POST", quiet401: true, json: payload }); await startApp();
        } catch (ex) { err.textContent = ex.message; submit.disabled = false; code.select(); }
      } },
        h("p", { class: "muted auth-helper" }, recoveryMode ? "Enter one unused recovery code you saved during authenticator setup." : "Enter the current 6-digit code from your authenticator app. Codes refresh every 30 seconds."),
        h("label", { class: "field" }, factorLabel, code), toggleRecovery, err, submit,
        h("button", { class: "auth-link auth-back", type: "button", onclick: () => { mode = "login"; render(); } }, "Back to Login"));
    } else if (mode === "login") {
      const username = h("input", { type: "text", autocomplete: "username", required: true, autocapitalize: "off", spellcheck: "false", minlength: "3", maxlength: "32" });
      const password = h("input", { type: "password", autocomplete: "current-password", required: true });
      const submit = h("button", { class: "btn primary", type: "submit" }, "Login");
      form = h("form", { onsubmit: async (e) => {
        e.preventDefault(); err.textContent = ""; submit.disabled = true;
        try {
          const result = await api("/api/login", { method: "POST", quiet401: true, json: { username: username.value.trim(), password: password.value } });
          if (result.requires_2fa) { mode = "twofactor"; render(); return; }
          state.user = result; await startApp();
        } catch (ex) { err.textContent = ex.message; submit.disabled = false; }
      } },
        h("label", { class: "field" }, h("span", {}, "Username"), username),
        h("label", { class: "field" }, h("span", {}, "Password"), password), err, submit);
    } else if (signupStage !== "profile") {
      const username = h("input", { type: "text", autocomplete: "username", required: true, autocapitalize: "off", spellcheck: "false", minlength: "3", maxlength: "32", value: credentials.username });
      const password = h("input", { type: "password", autocomplete: "new-password", required: true, minlength: "8", value: credentials.password });
      const confirm = h("input", { type: "password", autocomplete: "new-password", required: true, value: credentials.confirm });
      const submit = h("button", { class: "btn primary", type: "submit" }, "Sign up");
      form = h("form", { onsubmit: (e) => {
        e.preventDefault(); err.textContent = "";
        credentials = { username: username.value.trim(), password: password.value, confirm: confirm.value };
        if (credentials.password !== credentials.confirm) { err.textContent = "Passwords do not match"; return; }
        if (credentials.password.length < 8) { err.textContent = "Password must be at least 8 characters"; return; }
        signupStage = "profile"; render();
      } },
        h("label", { class: "field" }, h("span", {}, "Username"), username),
        h("label", { class: "field" }, h("span", {}, "Set Password"), password),
        makePasswordControl(confirm, "Confirm Password"), err, submit);
    } else {
      const fileInput = h("input", { class: "profile-file-input", type: "file", accept: "image/png,image/jpeg,image/gif,image/webp", tabindex: "-1", "aria-label": "Choose profile picture" });
      const preview = h("span", { class: "profile-photo-preview" }, h("span", { class: "profile-photo-placeholder" }, "＋"));
      if (avatarData) preview.replaceChildren(h("img", { src: avatarData, alt: "Profile picture preview" }));
      const photoPicker = h("button", { class: "profile-photo-picker", type: "button", title: "Add profile picture", onclick: () => fileInput.click() },
        preview, h("span", { class: "profile-photo-edit", "aria-hidden": "true" }, icon("edit")));
      fileInput.addEventListener("change", async () => {
        const file = fileInput.files?.[0]; if (!file) return; err.textContent = "";
        if (!["image/png", "image/jpeg", "image/gif", "image/webp"].includes(file.type)) { err.textContent = "Choose a PNG, JPEG, GIF or WebP image"; fileInput.value = ""; return; }
        if (file.size > 30 * 1024 * 1024) { err.textContent = "Profile pictures must be 30 MB or smaller"; fileInput.value = ""; return; }
        photoPicker.disabled = true; photoPicker.classList.add("is-loading");
        try {
          const cropped = await cropProfilePicture(file);
          if (cropped) { avatarData = cropped; preview.replaceChildren(h("img", { src: avatarData, alt: "Cropped profile picture preview" })); photoHelp.textContent = "Profile picture ready · Tap to change"; }
        } catch (ex) { err.textContent = ex.message || "Could not open that picture"; }
        finally { photoPicker.disabled = false; photoPicker.classList.remove("is-loading"); fileInput.value = ""; }
      });
      const displayName = h("input", { type: "text", required: true, maxlength: "20", autocomplete: "name", placeholder: "Your name (up to 20 characters)" });
      const username = h("input", { type: "text", required: true, minlength: "3", maxlength: "32", autocapitalize: "off", spellcheck: "false", autocomplete: "username", value: credentials.username });
      const bio = h("input", { type: "text", maxlength: "30", placeholder: "Share a little about yourself" });
      const done = h("button", { class: "btn profile-done", type: "submit", disabled: true }, "Done");
      const validate = () => { const ready = displayName.value.trim().length > 0 && username.value.trim().length >= 3; done.disabled = !ready; done.classList.toggle("ready", ready); };
      displayName.addEventListener("input", validate); username.addEventListener("input", validate);
      const photoHelp = h("span", { class: "profile-photo-help" }, "Profile picture · Up to 30 MB");
      form = h("form", { class: "profile-form", onsubmit: async (e) => {
        e.preventDefault(); err.textContent = ""; if (!displayName.value.trim() || !username.value.trim()) { validate(); return; }
        done.disabled = true;
        try {
          const result = await api("/api/signup", { method: "POST", quiet401: true, json: {
            username: username.value.trim(), password: credentials.password, confirm_password: credentials.confirm,
            display_name: displayName.value.trim(), bio: bio.value.trim(), avatar_data: avatarData || null,
          } });
          pendingToken = result.request_token;
          try { sessionStorage.setItem("xaciona-pending-request", pendingToken); } catch { /* the current page can still track it */ }
          pendingStatus = { status: "pending", denied_count: 0, data_purged: false }; mode = "pending"; render();
        } catch (ex) { err.textContent = ex.message; validate(); }
      } },
        h("div", { class: "profile-photo-row" }, photoPicker, fileInput, photoHelp),
        h("label", { class: "field" }, h("span", {}, "Name · Required"), displayName),
        h("label", { class: "field" }, h("span", {}, "Username · Required"), username),
        h("label", { class: "field" }, h("span", {}, "Bio"), bio), err, done);
      validate();
    }

    if (mode === "twofactor") {
      card.replaceChildren(h("h1", { class: "auth-title" }, title), form);
    } else if (mode === "login" || (mode === "signup" && signupStage !== "profile")) {
      card.replaceChildren(
        h("h1", { class: "auth-title" }, title), form,
        h("div", { class: "auth-switch" },
          h("span", {}, mode === "login" ? "New Here?" : "Already have an account?"),
          h("button", { class: "auth-link", type: "button", onclick: () => {
            mode = mode === "login" ? "signup" : "login"; signupStage = "credentials"; credentials = { username: "", password: "", confirm: "" }; avatarData = ""; render();
          } }, mode === "login" ? "Sign up" : "Login")));
    } else {
      card.replaceChildren(h("h1", { class: "auth-title" }, signupStage === "profile" ? "Complete your profile" : title), form,
        h("div", { class: "auth-switch" }, h("span", {}, "Already have an account?"),
          h("button", { class: "auth-link", type: "button", onclick: () => { mode = "login"; signupStage = "credentials"; render(); } }, "Login")));
    }
  };
  render();
  $("#root").replaceChildren(h("main", { class: "auth" }, card));
  card.querySelector("input")?.focus();
}

async function signedOut() {
  clearTimeout(state.disappearingRefreshTimer);
  clearAvatarImageCache();
  state.closing = true;
  if (state.ws) { try { state.ws.close(); } catch { /* already closed */ } }
  Object.assign(state, { user: null, groups: [], activeId: null, users: [], membersOpen: false, view: "chat", settingsData: null, settingsAccordion: null, blockDrawerOpen: false });
  state.msgs.clear(); state.hasMore.clear(); state.members.clear(); state.unread.clear(); state.online = new Set();
  document.title = "XACIONA";
  try { await api("/api/setup-status"); } catch { /* show sign-in regardless */ }
  renderAuth();
}

/* ---------------------------------------------------------------- app shell */
async function renderMandatoryAdminEnrollment() {
  state.closing = false;
  try { state.ws?.close(1000, "Administrator 2FA enrollment required"); } catch { /* no active socket */ }
  state.ws = null;
  document.title = "Secure administrator account · XACIONA";
  const root = $("#root");
  const card = h("section", { class: "auth-card admin-enrollment-card" });
  const error = h("p", { class: "error", role: "alert", "aria-live": "polite" });
  const step = h("div", { class: "admin-enrollment-step" });
  let qrUrl = null;
  let setup = null;
  const logout = h("button", { class: "btn", type: "button" }, "Log out");
  logout.addEventListener("click", async () => { try { await api("/api/logout", { method: "POST" }); } catch {} await signedOut(); });

  const renderStart = () => {
    const password = h("input", { type: "password", required: true, autocomplete: "current-password", maxlength: "256" });
    const start = h("button", { class: "btn primary", type: "submit" }, "Set up authenticator");
    step.replaceChildren(
      h("div", { class: "admin-enrollment-badge" }, "Administrator security requirement"),
      h("h1", { class: "auth-title" }, "Protect your administrator account"),
      h("p", { class: "muted" }, "XACIONA now requires every global administrator to use authenticator-app two-factor authentication. Access to chats and server controls remains restricted until setup is complete."),
      h("p", { class: "muted" }, "Install an authenticator app on your phone, then verify your current password to begin."),
      h("form", { onsubmit: async (event) => {
        event.preventDefault(); error.textContent = ""; start.disabled = true;
        try {
          setup = await api("/api/me/totp/setup", { method: "POST", json: { password: password.value } });
          if (qrUrl) URL.revokeObjectURL(qrUrl);
          qrUrl = URL.createObjectURL(new Blob([setup.qr_svg], { type: "image/svg+xml" }));
          renderAuthenticator();
        } catch (ex) { error.textContent = ex.message; start.disabled = false; }
      } }, h("label", { class: "field" }, h("span", {}, "Current administrator password"), password), start),
      error, logout);
    password.focus();
  };

  const renderAuthenticator = () => {
    const code = h("input", { type: "text", inputmode: "numeric", autocomplete: "one-time-code", maxlength: "6", minlength: "6", pattern: "[0-9]{6}", required: true, placeholder: "000000" });
    const confirm = h("button", { class: "btn primary", type: "submit" }, "Enable 2FA and continue");
    step.replaceChildren(
      h("div", { class: "admin-enrollment-badge" }, "Step 2 of 2 · Verify authenticator"),
      h("h1", { class: "auth-title" }, "Scan your authenticator QR code"),
      h("p", { class: "muted" }, "Scan the QR code in your authenticator app. If you cannot scan it, enter the manual setup key."),
      h("div", { class: "totp-layout admin-enrollment-totp-layout" },
        h("div", { class: "totp-qr-side" }, h("img", { class: "totp-qr", src: qrUrl, alt: "Authenticator setup QR code" }), h("small", {}, "Scan with your phone")),
        h("div", { class: "totp-details" }, h("b", {}, "Manual setup key"), h("code", { class: "totp-secret" }, setup.secret), h("p", { class: "muted" }, "Keep this key private. Anyone with it can generate your sign-in codes."))),
      h("form", { onsubmit: async (event) => {
        event.preventDefault(); error.textContent = ""; confirm.disabled = true;
        try {
          const result = await api("/api/me/totp/enable", { method: "POST", json: { code: code.value.trim() } });
          state.user.two_factor_enabled = true;
          renderRecovery(result.recovery_codes);
        } catch (ex) { error.textContent = ex.message; confirm.disabled = false; code.select(); }
      } }, h("label", { class: "field" }, h("span", {}, "Current six-digit authenticator code"), code), confirm),
      error, logout);
    code.focus();
  };

  const renderRecovery = (codes) => {
    const text = codes.join("\n");
    const list = h("pre", { class: "recovery-code-list", tabindex: "0" }, text);
    const copy = h("button", { class: "btn", type: "button" }, "Copy codes");
    const download = h("button", { class: "btn", type: "button" }, "Download TXT");
    const continueButton = h("button", { class: "btn primary", type: "button" }, "I have saved my recovery codes");
    copy.addEventListener("click", async () => {
      try { await navigator.clipboard.writeText(text); copy.textContent = "Copied"; }
      catch { error.textContent = "Clipboard access is unavailable. Select and copy the codes manually."; }
    });
    download.addEventListener("click", () => {
      const url = URL.createObjectURL(new Blob([`XACIONA administrator recovery codes\n\n${text}\n\nEach code can be used only once. Store securely.\n`], { type: "text/plain;charset=utf-8" }));
      const link = h("a", { href: url, download: "xaciona-admin-recovery-codes.txt" }); document.body.append(link); link.click(); link.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
    continueButton.addEventListener("click", async () => {
      continueButton.disabled = true;
      try {
        state.user = await api("/api/me", { quiet401: true });
        await startApp();
      } catch (ex) { error.textContent = ex.message; continueButton.disabled = false; }
    });
    step.replaceChildren(
      h("div", { class: "admin-enrollment-badge" }, "Two-factor authentication enabled"),
      h("h1", { class: "auth-title" }, "Save your recovery codes"),
      h("p", { class: "recovery-warning" }, "These ten codes are displayed once. Each code can be used once if you lose access to your authenticator. Save them in a secure location before continuing."),
      list, h("div", { class: "dlg-actions recovery-actions" }, copy, download, continueButton), error);
  };

  card.append(h("div", { class: "auth-brand" }, h("img", { src: "/static/brand-logo.png", alt: "" }), "XACIONA"), step);
  root.replaceChildren(h("main", { class: "auth admin-enrollment-auth" }, card));
  renderStart();
  const oldCleanup = window.__xacionaAdminEnrollmentCleanup;
  if (oldCleanup) oldCleanup();
  window.__xacionaAdminEnrollmentCleanup = () => { if (qrUrl) URL.revokeObjectURL(qrUrl); };
}

async function startApp() {
  state.closing = false;
  if (state.user?.is_admin && !state.user?.two_factor_enabled) {
    await renderMandatoryAdminEnrollment();
    return;
  }
  window.__xacionaAdminEnrollmentCleanup?.();
  window.__xacionaAdminEnrollmentCleanup = null;
  buildShell();
  await Promise.all([refreshGroups(), refreshUsers()]);
  connectSocket();
  const first = [...state.groups].sort((a, b) => (b.last_at || 0) - (a.last_at || 0))[0]
    || state.groups.find((g) => g.kind === "chat") || state.groups[0];
  if (first) await selectGroup(first.id, { openPane: false });
  else renderConvo();
  maybePromptTwoFactor();
  if (state.user?.is_admin) syncAdminJoinRequests(true).catch(() => {});
}

function buildShell() {
  const root = h("div", { class: "app", id: "app" },
    h("aside", { class: "rail" },
      h("header", { class: "rail-head" },
        h("div", { class: "brand-row" },
          h("div", { class: "brand-lockup" }, h("span", { class: "brand-mark" },
            h("img", { src: "/static/brand-logo.png", alt: "XACIONA logo" })),
            h("div", { class: "brand-copy" }, h("strong", { class: "brand" }, "XACIONA"))),
          h("div", { class: "brand-actions" },
            h("button", { class: "icon-btn theme-toggle", id: "theme-toggle", type: "button", title: "System theme — click to change", "aria-label": "System theme. Click to change theme", onclick: cycleThemeMode }, icon(THEME_META[state.themeMode].icon)),
            h("button", { class: "icon-btn settings-toggle", id: "settings-toggle", type: "button", title: "Settings", "aria-label": "Settings", onclick: toggleSettings }, icon("settings")))),
        h("label", { class: "searchbar" }, icon("search"),
          h("input", { id: "chat-search", type: "search", placeholder: "Search chats", autocomplete: "off", value: state.railSearch,
            oninput: (e) => { state.railSearch = e.target.value; renderRail(); } })),
        h("nav", { class: "filter-tabs", id: "rail-tabs", "aria-label": "Filter conversations" })),
      h("nav", { class: "grouplist", id: "grouplist", "aria-label": "Conversations" }),
      h("footer", { class: "rail-foot", id: "railfoot" })),
    h("main", { class: "convo", id: "convo" }),
    h("aside", { class: "members hidden", id: "members", "aria-label": "Members" }));
  $("#root").replaceChildren(root);
  setThemeMode(state.themeMode);
  renderFoot();
}

function renderFoot() {
  const u = state.user;
  const actions = h("div", { class: "actions" },
    u.is_admin && h("button", { class: "btn small", onclick: openNewGroup }, "New group"),
    u.is_admin && h("button", { class: "btn small", onclick: openAdmin }, "People"));
  $("#railfoot").replaceChildren(
    h("div", { class: "me" }, avatar(u.display_name, u.id, u.avatar_url, u.bio),
      h("div", { class: "who" }, h("b", {}, u.display_name), h("span", {}, u.is_admin ? "Administrator" : "@" + u.username)),
      h("span", { class: "account-status", title: "Signed in" })),
    state.view !== "settings" && h("button", { class: "btn primary start-chat", onclick: openNewChat }, icon("edit"), "Start a new chat"),
    actions);
}

async function refreshGroups() {
  state.groups = await api("/api/groups");
  if (state.activeId && !activeGroup()) state.activeId = null;
  renderRail();
  scheduleDisappearingRefresh();
}
async function refreshUsers() {
  state.users = await api("/api/users");
  // Presence payloads are also filtered server-side; this is a second UI guard if the
  // contact directory has just changed due to a privacy preference update.
  state.online = new Set([...state.online].filter((id) => userById(id)?.can_see_activity));
  // DM rows use the other participant's public profile for their conversation avatar.
  renderRail();
}

function conversationAvatar(g) {
  if (g.kind === "dm") {
    const peer = userById(g.other_id);
    if (peer) return avatar(peer.display_name, peer.id, peer.avatar_url, peer.bio);
  }
  return avatar(g.title, g.id);
}

function toggleSettings() {
  state.view = state.view === "settings" ? "chat" : "settings";
  state.settingsSection = state.settingsSection || "profile";
  state.settingsAccordion = null;
  const app = $("#app");
  app?.classList.toggle("settings-open", state.view === "settings");
  if (state.view === "settings") {
    if (!state.settingsData) api("/api/me/settings").then((data) => { state.settingsData = data; renderRail(); renderSettingsMain(); }).catch((e) => toast(e.message));
  } else {
    stopServerMonitor();
  }
  const button = $("#settings-toggle");
  if (button) { button.replaceChildren(icon(state.view === "settings" ? "back" : "settings")); button.title = state.view === "settings" ? "Back to chats" : "Settings"; button.setAttribute("aria-label", button.title); }
  renderFoot();
  renderRail();
  if (state.view === "settings") renderSettingsMain(); else renderConvo();
}

function renderRail() {
  const list = $("#grouplist");
  if (!list) return;
  const settingsView = state.view === "settings";
  list.classList.toggle("settings-list", settingsView);
  $(".searchbar")?.classList.toggle("hidden", settingsView);
  $("#rail-tabs")?.classList.toggle("hidden", settingsView);
  $("#app")?.classList.toggle("settings-open", settingsView);
  if (settingsView) {
    const sections = [
      ["profile", "Profile", "profile"],
      ["privacy", "Privacy", "privacy"],
      ["account", "Account", "users"],
      ...(state.user?.is_admin ? [["admin", "Admin Management", "users"], ["server", "Server", "monitor"]] : []),
    ];
    list.replaceChildren(
      h("div", { class: "settings-nav-title" }, "Settings"),
      ...sections.map(([id, label, ico]) => h("button", { class: "settings-nav-item" + (state.settingsSection === id ? " active" : ""), type: "button", onclick: () => { state.settingsSection = id; state.settingsAccordion = null; renderRail(); renderSettingsMain(); } }, icon(ico), h("span", {}, label))),
      h("div", { class: "settings-nav-spacer" }),
      h("button", { class: "settings-nav-back", type: "button", onclick: toggleSettings }, icon("back"), "Back to chats"));
    return;
  }
  const friends = state.groups.filter((g) => g.kind === "dm");
  const groups = state.groups.filter((g) => g.kind !== "dm");
  const tabs = [
    ["all", "All", state.groups.length],
    ["friends", "Friends", friends.length],
    ["groups", "Groups", groups.length],
  ];
  const tabNav = $("#rail-tabs");
  if (tabNav) tabNav.dataset.activeIndex = String(Math.max(0, tabs.findIndex(([id]) => id === state.railFilter)));
  tabNav?.replaceChildren(...tabs.map(([id, label, count]) => h("button", {
    class: "filter-tab" + (state.railFilter === id ? " active" : ""),
    type: "button", "aria-pressed": state.railFilter === id ? "true" : "false",
    onclick: () => { state.railFilter = id; renderRail(); },
  }, label, h("span", { class: "tab-count" }, count))));

  const query = state.railSearch.trim().toLocaleLowerCase();
  const source = state.groups.filter((g) => {
    if (state.railFilter === "friends" && g.kind !== "dm") return false;
    if (state.railFilter === "groups" && g.kind === "dm") return false;
    return !query || `${g.title} ${g.last_message || ""}`.toLocaleLowerCase().includes(query);
  }).sort((a, b) => (b.last_at || 0) - (a.last_at || 0) || a.title.localeCompare(b.title));

  const nodes = source.map((g) => {
    const unread = state.unread.get(g.id) || 0;
    const online = g.kind === "dm" && state.online.has(g.other_id);
    const preview = g.last_message
      ? `${g.last_user_id === state.user.id ? "You: " : ""}${g.last_message}`
      : (g.kind === "dm" ? "Start a conversation" : (g.kind === "announcement" ? "Announcements" : "No messages yet"));
    return h("button", {
      class: "gitem" + (g.id === state.activeId ? " active" : "") + (g.kind === "announcement" ? " notice" : ""),
      onclick: () => selectGroup(g.id),
      "aria-current": g.id === state.activeId ? "page" : null,
    },
    h("span", { class: "gitem-avatar" }, conversationAvatar(g),
      online && h("i", { class: "presence-dot", title: "Online" })),
    h("span", { class: "gitem-copy" },
      h("span", { class: "gitem-top" }, h("span", { class: "name" }, g.title), h("time", { class: "stamp" }, fmtListTime(g.last_at))),
      h("span", { class: "preview" }, preview)),
    unread > 0 && h("span", { class: "badge" }, unread > 99 ? "99+" : unread));
  });
  list.replaceChildren(...(nodes.length ? nodes : [h("div", { class: "list-empty" }, query ? "No chats match your search." : "Nothing here yet. Start a new chat.")]));
  const total = [...state.unread.values()].reduce((a, b) => a + b, 0);
  document.title = (total ? `(${total}) ` : "") + "XACIONA";
}

const PRIVACY_CHOICES = [
  ["everyone", "Everyone", "Anyone on this server"],
  ["contacts", "My Contacts", "People you have chatted with"],
  ["except", "My contacts except…", "Choose people to exclude"],
  ["nobody", "Nobody", "Only you"],
];
const PRIVACY_FIELDS_UI = [
  ["avatar_visibility", "Who can see my profile picture", "avatar_url"],
  ["about_visibility", "Who can see my About", "bio"],
  ["activity_visibility", "Who can see my Activity?", "activity"],
];
function getSettingsData() { return state.settingsData || { profile: state.user, privacy: { show_activity: true, avatar_visibility: "everyone", about_visibility: "everyone", activity_visibility: "everyone", default_disappearing_seconds: 0, exceptions: {} }, blocked: [] }; }
function contactUsers() {
  const ids = new Set(state.groups.filter((g) => g.kind === "dm").map((g) => g.other_id));
  return state.users.filter((u) => ids.has(u.id) && u.id !== state.user.id);
}
function settingsMobileTabs() {
  return h("nav", { class: "settings-mobile-tabs", "aria-label": "Settings sections" },
    ...[["profile", "Profile"], ["privacy", "Privacy"], ["account", "Account"], ...(state.user?.is_admin ? [["admin", "Admin"], ["server", "Server"]] : [])].map(([id, label]) =>
      h("button", { type: "button", class: state.settingsSection === id ? "active" : "", onclick: () => { state.settingsSection = id; state.settingsAccordion = null; renderRail(); renderSettingsMain(); } }, label)));
}
async function reloadSettings() {
  state.settingsData = await api("/api/me/settings");
  state.user = state.settingsData.profile;
  clearAvatarImageCache();
  await Promise.all([refreshUsers(), refreshGroups()]);
  renderFoot();
  if (state.view === "settings") { renderRail(); renderSettingsMain(); }
  else if (activeGroup()?.kind === "dm") renderConvo();
}
async function savePrivacy(patch) {
  try {
    await api("/api/me/privacy", { method: "PATCH", json: patch });
    state.settingsData = await api("/api/me/settings");
    await refreshUsers();
    state.online = new Set([...state.online].filter((id) => userById(id)?.can_see_activity));
    renderRail(); renderSettingsMain();
  } catch (e) { toast(e.message); }
}
function stopServerMonitor() {
  if (state.serverMonitorTimer) clearInterval(state.serverMonitorTimer);
  if (state.serverUsersTimer) clearInterval(state.serverUsersTimer);
  if (state.serverSecurityTimer) clearInterval(state.serverSecurityTimer);
  if (state.adminAccountsTimer) clearInterval(state.adminAccountsTimer);
  state.serverMonitorTimer = null;
  state.serverUsersTimer = null;
  state.serverSecurityTimer = null;
  state.adminAccountsTimer = null;
}
function renderSettingsMain() {
  const convo = $("#convo");
  if (!convo || state.view !== "settings") return;
  stopServerMonitor();
  const data = getSettingsData();
  const header = h("header", { class: "settings-head" },
    h("button", { class: "icon-btn settings-mobile-back", type: "button", title: "Back to chats", onclick: toggleSettings }, icon("back")),
    h("div", {}, h("h1", {}, "Settings")));
  const content = h("section", { class: "settings-content", id: "settings-content" });
  convo.replaceChildren(header, settingsMobileTabs(), content);
  if (!state.settingsData) { content.append(h("p", { class: "muted" }, "Loading settings…")); return; }
  if (state.settingsSection === "profile") renderProfileSettings(content, data);
  else if (state.settingsSection === "privacy") renderPrivacySettings(content, data);
  else if (state.settingsSection === "admin" && state.user?.is_admin) renderAdminManagement(content);
  else if (state.settingsSection === "server" && state.user?.is_admin) renderServerSettings(content);
  else renderAccountSettings(content, data);
}
async function syncAdminJoinRequests(notifyExisting = false) {
  if (!state.user?.is_admin) return;
  const requests = await api("/api/admin/join-requests");
  state.adminRequests = requests;
  for (const request of requests) {
    if (notifyExisting && !state.seenJoinRequestIds.has(request.id)) queueJoinNotification(request);
  }
  if (state.view === "settings" && state.settingsSection === "admin") renderSettingsMain();
}

function queueJoinNotification(request) {
  state.seenJoinRequestIds.add(request.id);
  state.joinNotificationQueue.push(request);
  showNextJoinNotification();
}

function showNextJoinNotification() {
  if (state.joinNoticeActive || !state.joinNotificationQueue.length || !state.user?.is_admin) return;
  const request = state.joinNotificationQueue.shift();
  state.joinNoticeActive = true;
  const pill = h("div", { class: "join-request-toast", role: "status" },
    h("span", { class: "join-request-toast-copy" }, h("b", {}, `@${request.username}`), " request to join!"),
    h("div", { class: "join-request-toast-actions" },
      h("button", { class: "btn small", type: "button", onclick: () => decideJoinRequest(request.id, "deny", pill) }, "Deny"),
      h("button", { class: "btn small primary", type: "button", onclick: () => decideJoinRequest(request.id, "approve", pill) }, "Confirm")));
  document.body.append(pill);
  requestAnimationFrame(() => pill.classList.add("visible"));
  let finished = false;
  const finish = () => {
    if (finished) return; finished = true;
    clearTimeout(state.joinNoticeTimer); pill.classList.remove("visible"); pill.classList.add("leaving");
    setTimeout(() => { pill.remove(); state.joinNoticeActive = false; showNextJoinNotification(); }, 260);
  };
  state.joinNoticeTimer = setTimeout(finish, 3000);
  pill.addEventListener("animationend", (event) => { if (event.animationName === "join-toast-enter") pill.classList.add("settled"); });
  pill._finish = finish;
}

async function decideJoinRequest(requestId, decision, pill = null) {
  const buttons = pill?.querySelectorAll("button") || [];
  buttons.forEach((button) => { button.disabled = true; });
  try {
    const result = await apiWithStepUp(`/api/admin/join-requests/${requestId}/decision`,
      { method: "POST", json: { decision } }, `admin.join_request.decide:${requestId}`,
      `${decision === "approve" ? "Approve" : "Deny"} this server join request.`);
    if (!result) { buttons.forEach((button) => { button.disabled = false; }); return; }
    if (pill?._finish) pill._finish();
    toast(decision === "approve" ? `@${result.username} was approved and can now sign in.` :
      (result.data_purged ? `@${result.username} was denied for the third time. Their submitted profile data was removed.` : `@${result.username} was denied. Rejections: ${result.denied_count}/3.`));
    await syncAdminJoinRequests(false);
  } catch (error) {
    if (pill?._finish) pill._finish();
    toast(error.message);
    await syncAdminJoinRequests(false).catch(() => {});
  }
}

function confirmAdminAccountDeletion(account, refreshAccounts) {
  dialog("Permanently delete account", (body, close) => {
    const requiredText = `DELETE @${account.username}`;
    const warning = h("div", { class: "admin-delete-warning" },
      h("b", {}, `You are about to permanently delete @${account.username}.`),
      h("p", {}, "This removes the account, profile, active sessions, pending uploads, uploaded files, and messages, reactions, stars and reports created by this account."),
      h("p", {}, "All direct-message conversations involving this account will be deleted for both participants, including the other participant's messages in those conversations."),
      h("p", {}, "Shared group conversations will remain for their other members. Messages authored by this account will be removed, and media uploaded by this account will be removed even when referenced by another member's message."),
      h("p", { class: "admin-delete-warning-final" }, "This operation cannot be undone."));
    const phrase = h("input", { type: "text", required: true, autocomplete: "off", autocapitalize: "off", spellcheck: "false", placeholder: requiredText });
    const error = h("p", { class: "error", role: "alert", "aria-live": "polite" });
    const submit = h("button", { class: "btn danger-btn", type: "submit", disabled: true }, "Permanently delete account");
    const validate = () => { submit.disabled = phrase.value !== requiredText; };
    phrase.addEventListener("input", validate);
    const form = h("form", { onsubmit: async (event) => {
      event.preventDefault(); error.textContent = ""; submit.disabled = true;
      try {
        const result = await apiWithStepUp(`/api/admin/accounts/${account.id}`,
          { method: "DELETE", json: { confirmation: phrase.value } }, `admin.account.delete:${account.id}`,
          `Permanently delete @${account.username} and the server data owned by this account.`);
        if (!result) { validate(); return; }
        close();
        toast(`@${result.username} was permanently deleted. Removed ${result.files_deleted} files, ${result.messages_deleted} messages and ${result.direct_conversations_deleted} direct conversations.`);
        await refreshAccounts();
      } catch (ex) { error.textContent = ex.message; validate(); }
    } }, warning,
      h("label", { class: "field" }, h("span", {}, `Type ${requiredText} to confirm`), phrase),
      h("p", { class: "muted" }, "You will be asked to verify your administrator password and authenticator code before deletion."),
      error,
      h("div", { class: "dlg-actions" },
        h("button", { class: "btn", type: "button", onclick: close }, "Cancel"), submit));
    body.append(form);
    phrase.focus();
  });
}

function renderAdminManagement(root) {
  const title = h("div", { class: "settings-section-title" },
    h("h2", {}, "Admin Management"),
    h("p", {}, "Review join requests and manage accounts on this XACIONA server."));
  const list = h("div", { class: "admin-request-list" }, h("p", { class: "muted" }, "Loading requests…"));
  const refresh = h("button", { class: "btn small", type: "button", onclick: async () => {
    refresh.disabled = true;
    try { await syncAdminJoinRequests(false); }
    catch (error) { /* keep refresh silent; the next manual refresh can retry */ }
    finally { refresh.disabled = false; }
  } }, "Refresh");
  root.append(title, h("div", { class: "admin-request-toolbar" }, h("span", {}, "Join requests"), refresh), list);
  api("/api/admin/join-requests").then((requests) => {
    state.adminRequests = requests;
    list.replaceChildren(...(requests.length ? requests.map((request) => {
      const controls = h("div", { class: "admin-request-actions" },
        h("button", { class: "btn small", type: "button", onclick: () => decideJoinRequest(request.id, "deny") }, "Deny"),
        h("button", { class: "btn small primary", type: "button", onclick: () => decideJoinRequest(request.id, "approve") }, "Confirm"));
      return h("article", { class: "admin-request-card" },
        avatar(request.display_name, request.id, request.avatar_url, request.bio),
        h("div", { class: "admin-request-copy" },
          h("b", {}, request.display_name),
          h("span", {}, "@" + request.username),
          h("p", {}, request.bio || "No bio provided"),
          h("small", {}, `Requested ${new Date(request.created_at * 1000).toLocaleString()} · Previous denials: ${request.denied_count}/3`)),
        controls);
    }) : [h("div", { class: "admin-request-empty" }, "No pending join requests.")]));
  }).catch((error) => list.replaceChildren(h("p", { class: "error" }, error.message)));

  const accountCount = h("span", { class: "muted admin-account-count" }, "Loading accounts…");
  const accountList = h("div", { class: "admin-account-list" }, h("p", { class: "muted" }, "Loading accounts…"));
  const refreshAccountsButton = h("button", { class: "btn small", type: "button" }, "Refresh");
  const accountsSection = h("section", { class: "admin-accounts-section" },
    h("div", { class: "settings-section-title admin-accounts-heading" },
      h("h3", {}, "Manage Accounts"),
      h("p", {}, "View every account registered on this server and permanently remove an account with its server-stored data.")),
    h("div", { class: "admin-request-toolbar admin-accounts-toolbar" }, accountCount, refreshAccountsButton),
    accountList);
  root.append(accountsSection);

  const refreshAccounts = async () => {
    if (!accountList.isConnected || refreshAccountsButton.disabled) return;
    refreshAccountsButton.disabled = true;
    accountList.replaceChildren(h("p", { class: "muted" }, "Loading accounts…"));
    try {
      const accounts = await api("/api/admin/accounts");
      accountCount.textContent = `${accounts.length} ${accounts.length === 1 ? "account" : "accounts"}`;
      const cards = accounts.map((account) => {
        const role = account.is_admin ? h("span", { class: "tag" }, "Administrator") : h("span", { class: "tag" }, "Member");
        const active = h("span", { class: "admin-account-status " + (account.activity === "online" ? "online" : "offline") },
          account.activity === "online" ? "Online" : "Offline");
        const deactivated = account.is_active ? null : h("span", { class: "tag warn" }, "Deactivated");
        const groupText = account.groups?.length ? account.groups.join(" · ") : "No group access";
        const action = account.id === state.user?.id
          ? h("span", { class: "admin-account-current" }, "Current account")
          : h("button", { class: "btn small danger-btn", type: "button", onclick: () => confirmAdminAccountDeletion(account, refreshAccounts) }, "Delete account");
        return h("article", { class: "admin-account-card" },
          h("div", { class: "admin-account-top" },
            h("div", { class: "admin-account-identity" },
              h("b", {}, account.display_name || account.username),
              h("span", {}, "@" + account.username),
              h("div", { class: "admin-account-tags" }, role, active, deactivated)),
            action),
          h("div", { class: "admin-account-stats" },
            h("span", {}, `Created ${formatSessionDate(account.created_at)}`),
            h("span", {}, `${account.files_uploaded} files · ${fmtSize(account.file_bytes)}`),
            h("span", {}, `${account.messages_authored} messages`),
            h("span", {}, `${account.groups?.length || 0} groups / chats`)),
          h("div", { class: "admin-account-groups" },
            h("b", {}, "Group access"), h("span", {}, groupText)));
      });
      accountList.replaceChildren(...(cards.length ? cards : [h("div", { class: "admin-request-empty" }, "No accounts have been created yet.")]));
    } catch (error) {
      accountCount.textContent = "Accounts unavailable";
      accountList.replaceChildren(h("p", { class: "error" }, error.message));
    } finally { refreshAccountsButton.disabled = false; }
  };
  refreshAccountsButton.addEventListener("click", refreshAccounts);
  refreshAccounts();
  state.adminAccountsTimer = setInterval(() => {
    if (state.view === "settings" && state.settingsSection === "admin" && accountList.isConnected) {
      refreshAccounts();
    }
  }, 12000);
}

function serverSparkline() {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 180 42");
  svg.setAttribute("preserveAspectRatio", "none");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", "Live performance history");
  const line = document.createElementNS("http://www.w3.org/2000/svg", "polyline");
  line.setAttribute("points", "0,38 180,38");
  line.setAttribute("fill", "none");
  line.setAttribute("stroke", "currentColor");
  line.setAttribute("stroke-width", "2.4");
  line.setAttribute("stroke-linecap", "round");
  line.setAttribute("stroke-linejoin", "round");
  svg.append(line);
  return svg;
}
function updateServerSparkline(svg, values, maxValue = null) {
  if (!svg) return;
  const line = svg.querySelector("polyline");
  if (!line) return;
  const points = values.slice(-40);
  if (!points.length) { line.setAttribute("points", "0,38 180,38"); return; }
  const max = maxValue || Math.max(1, ...points);
  const coords = points.map((value, index) => {
    const x = points.length === 1 ? 180 : (index / (points.length - 1)) * 180;
    const y = 38 - (Math.max(0, Math.min(max, value)) / max) * 34;
    return `${x.toFixed(1)},${y.toFixed(1)}`;
  });
  line.setAttribute("points", coords.join(" "));
}
function setServerMetric(id, value) {
  const node = document.getElementById(id);
  if (node) node.textContent = value;
}
function setServerMeter(id, value) {
  const node = document.getElementById(id);
  if (node) node.style.width = `${Math.max(0, Math.min(100, Number(value) || 0))}%`;
}
function renderServerUserRows(tbody, users) {
  if (!tbody) return;
  const rows = users.map((user) => {
    const groups = user.groups || [];
    const groupCell = h("div", { class: "server-group-tags" },
      ...(groups.length ? groups.slice(0, 3).map((name) => h("span", { class: "server-group-tag", title: name }, name)) : [h("span", { class: "muted" }, "No group access")]),
      groups.length > 3 ? h("span", { class: "server-group-more" }, `+${groups.length - 3}`) : null);
    return h("tr", {},
      h("td", {}, h("div", { class: "server-user-name" }, h("b", {}, `@${user.username}`),
        user.is_admin ? h("span", { class: "server-role-tag" }, "Admin") : null,
        !user.is_active ? h("span", { class: "server-inactive-tag" }, "Inactive") : null),
        h("small", {}, user.display_name || "")),
      h("td", {}, h("b", {}, String(user.files_uploaded || 0)), h("small", {}, fmtSize(user.file_bytes || 0))),
      h("td", {}, groupCell),
      h("td", {}, h("span", { class: "server-activity " + (user.activity === "online" ? "online" : "offline") },
        h("i"), user.activity === "online" ? "Online" : "Offline")));
  });
  tbody.replaceChildren(...(rows.length ? rows : [h("tr", {}, h("td", { colspan: "4", class: "server-empty" }, "No user accounts found."))]));
}
function updateServerStorage(storage) {
  if (!storage) return;
  const total = Math.max(1, Number(storage.hard_limit_bytes));
  const quota = Number(storage.limit_bytes);
  const used = Number(storage.used_bytes);
  const normal = Math.min(used, quota);
  const reserve = Number(storage.reserve_used_bytes);
  setServerMetric("server-storage-physical-label", `${fmtSize(storage.physical_used_bytes)} used of ${fmtSize(storage.physical_total_bytes)}`);
  const track = document.querySelector(".server-storage-track");
  const normalFill = document.getElementById("server-storage-normal");
  const reserveFill = document.getElementById("server-storage-reserve");
  const boundary = document.getElementById("server-storage-boundary");
  if (track) track.style.setProperty("--server-quota-cut", `${quota / total * 100}%`);
  if (normalFill) normalFill.style.width = `${normal / total * 100}%`;
  if (reserveFill) {
    reserveFill.style.left = `${quota / total * 100}%`;
    reserveFill.style.width = `${reserve / total * 100}%`;
  }
  if (boundary) boundary.style.left = `${quota / total * 100}%`;
  setServerMetric("server-storage-used", fmtSize(used));
  setServerMetric("server-storage-limit", `${fmtSize(quota)} configured`);
  setServerMetric("server-storage-files", `${fmtSize(storage.file_bytes)} in stored files`);
  setServerMetric("server-storage-pending", `${storage.pending_upload_count} active uploads · ${fmtSize(storage.pending_upload_bytes)} reserved`);
  setServerMetric("server-storage-free", `${fmtSize(storage.free_to_limit_bytes)} free in configured quota`);
  setServerMetric("server-storage-physical", `${fmtSize(storage.physical_free_bytes)} free on host disk`);
  setServerMetric("server-storage-detail", `${fmtSize(used)} used of ${fmtSize(quota)} configured + ${fmtSize(storage.reserve_bytes)} emergency reserve`);
  const warning = document.getElementById("server-storage-warning");
  if (warning) {
    if (storage.over_limit) {
      warning.hidden = false;
      warning.textContent = "The configured quota and emergency reserve have both been exhausted. New uploads are blocked until the administrator frees storage.";
    } else if (storage.warning_active) {
      warning.hidden = false;
      warning.textContent = `Emergency reserve in use: ${fmtSize(storage.reserve_used_bytes)} of ${fmtSize(storage.reserve_bytes)} consumed. Clean up server files or increase the configured quota. New uploads stop when the reserve is exhausted.`;
    } else {
      warning.hidden = true;
      warning.textContent = "";
    }
  }
  const diskValue = document.getElementById("server-physical-fill");
  if (diskValue) diskValue.style.width = `${storage.physical_total_bytes ? (storage.physical_used_bytes / storage.physical_total_bytes) * 100 : 0}%`;
}
function updateServerMonitor(monitor) {
  if (!monitor?.available) {
    setServerMetric("server-monitor-status", monitor?.error || "System monitor unavailable");
    return;
  }
  const history = state.serverHistory;
  const cpu = Number(monitor.cpu_percent || 0);
  const ram = Number(monitor.ram_percent || 0);
  const gpu = monitor.gpu || {};
  const gpuUsage = gpu.available ? Number(gpu.utilization_percent || 0) : 0;
  const network = Number(monitor.network_rx_bytes_per_sec || 0) + Number(monitor.network_tx_bytes_per_sec || 0);
  const processMemory = Number(monitor.process_memory_bytes || 0);
  history.cpu.push(cpu); history.ram.push(ram); history.gpu.push(gpuUsage);
  history.network.push(network); history.processMemory.push(processMemory);
  for (const key of Object.keys(history)) if (history[key].length > 40) history[key].shift();
  setServerMetric("server-monitor-status", `Live · updated ${new Date(monitor.captured_at * 1000).toLocaleTimeString()}`);
  setServerMetric("server-cpu-value", `${cpu.toFixed(1)}%`);
  setServerMetric("server-cpu-sub", `XACIONA process ${Number(monitor.process_cpu_percent || 0).toFixed(1)}%`);
  setServerMeter("server-cpu-meter", cpu);
  updateServerSparkline(document.getElementById("server-cpu-chart"), history.cpu, 100);
  setServerMetric("server-ram-value", `${ram.toFixed(1)}%`);
  setServerMetric("server-ram-sub", `${fmtSize(monitor.ram_used_bytes)} used of ${fmtSize(monitor.ram_total_bytes)}`);
  setServerMeter("server-ram-meter", ram);
  updateServerSparkline(document.getElementById("server-ram-chart"), history.ram, 100);
  setServerMetric("server-memory-value", fmtSize(processMemory));
  setServerMetric("server-memory-sub", `Process RAM · Swap ${fmtSize(monitor.swap_used_bytes)} of ${fmtSize(monitor.swap_total_bytes)} (${Number(monitor.swap_percent || 0).toFixed(1)}%)`);
  updateServerSparkline(document.getElementById("server-memory-chart"), history.processMemory);
  setServerMetric("server-gpu-value", gpu.available ? `${gpuUsage.toFixed(1)}%` : "Unavailable");
  setServerMetric("server-gpu-sub", gpu.available ? `${gpu.name} · ${fmtSize(gpu.memory_used_bytes)} / ${fmtSize(gpu.memory_total_bytes)} VRAM` : "GPU metrics require a supported NVIDIA driver and nvidia-smi");
  setServerMeter("server-gpu-meter", gpuUsage);
  updateServerSparkline(document.getElementById("server-gpu-chart"), history.gpu, 100);
  setServerMetric("server-network-rx", `${fmtSize(monitor.network_rx_bytes_per_sec || 0)}/s`);
  setServerMetric("server-network-tx", `${fmtSize(monitor.network_tx_bytes_per_sec || 0)}/s`);
  setServerMetric("server-network-total", `Received ${fmtSize(monitor.network_rx_total_bytes)} · Sent ${fmtSize(monitor.network_tx_total_bytes)}`);
  updateServerSparkline(document.getElementById("server-network-chart"), history.network);
}
async function refreshServerDashboard(tbody, includeUsers = false) {
  try {
    const data = await api(includeUsers ? "/api/admin/server/dashboard" : "/api/admin/server/metrics");
    updateServerStorage(data.storage);
    updateServerMonitor(data.monitor);
    if (includeUsers) {
      const limitInput = document.getElementById("server-storage-limit-input");
      if (limitInput && document.activeElement !== limitInput) limitInput.value = String(data.max_storage_gb);
      renderServerUserRows(tbody, data.users || []);
    }
  } catch (error) {
    setServerMetric("server-monitor-status", error.message || "Unable to read server metrics");
  }
}
function countSecurityEvents(groups) {
  return Object.values(groups || {}).reduce((total, value) => total + Number(value || 0), 0);
}
function rateLimitWindowLabel(value) {
  const seconds = Math.max(1, Number(value || 60));
  if (seconds % 86400 === 0) return `${seconds / 86400} day${seconds === 86400 ? "" : "s"}`;
  if (seconds % 3600 === 0) return `${seconds / 3600} hr`;
  if (seconds % 60 === 0) return `${seconds / 60} min`;
  return `${seconds} sec`;
}
function renderRateLimitRows(tableBody, policies) {
  const entries = Object.entries(policies || {});
  if (!entries.length) {
    tableBody.replaceChildren(h("tr", {}, h("td", { colspan: "3", class: "server-empty" }, "No policy information is available.")));
    return;
  }
  tableBody.replaceChildren(
    ...entries.map(([key, policy]) => h("tr", {},
      h("td", {}, h("b", {}, policy.label || key), h("small", {}, policy.description || "")),
      h("td", {}, policy.kind === "failure" ? `${policy.limit} failures` : `${policy.limit} requests`),
      h("td", {}, rateLimitWindowLabel(policy.period))
    ))
  );
}

function renderSecurityEventRows(tableBody, events) {
  if (!events?.length) {
    tableBody.replaceChildren(h("tr", {}, h("td", { colspan: "5", class: "server-empty" }, "No rate-limit events recorded.")));
    return;
  }
  tableBody.replaceChildren(...events.map((event) => h("tr", {},
    h("td", {}, new Date(Number(event.created_at) * 1000).toLocaleString()),
    h("td", {}, event.event_type === "cooldown_started" ? "Cooldown started" : "Request throttled"),
    h("td", {}, event.scope),
    h("td", {}, event.source || "unknown"),
    h("td", {}, event.retry_after ? `${event.retry_after}s` : "—"))));
}
async function refreshRateLimitDashboard(nodes) {
  try {
    const data = await api("/api/admin/server/security");
    nodes.status.textContent = data.protection_active ? `Active · ${data.storage}` : "Unavailable";
    nodes.status.classList.toggle("server-security-status-off", !data.protection_active);
    nodes.cooldowns.textContent = String(data.active_cooldowns ?? 0);
    nodes.hour.textContent = String(countSecurityEvents(data.events_1h));
    nodes.day.textContent = String(countSecurityEvents(data.events_24h));
    nodes.storage.textContent = data.storage || "SQLite";
    nodes.cleanup.textContent = data.last_cleanup_at ? new Date(data.last_cleanup_at * 1000).toLocaleString() : "Startup / scheduled";
    renderRateLimitRows(nodes.policies, data.policies);
    renderSecurityEventRows(nodes.events, data.recent_events);
    if (nodes.cooldownRows) {
      const rows = data.active_cooldown_details || [];
      nodes.cooldownRows.replaceChildren(...(rows.length ? rows.map((entry) => h("tr", {},
        h("td", {}, entry.scope), h("td", {}, String(entry.fingerprint || "").slice(0, 10)),
        h("td", {}, `${entry.retry_after}s`), h("td", {}, `Level ${Number(entry.penalty_level || 0) + 1}`))) :
        [h("tr", {}, h("td", { colspan: "4", class: "server-empty" }, "No active cooldowns."))]));
    }
  } catch (error) {
    nodes.status.textContent = "Monitoring unavailable";
    nodes.status.classList.add("server-security-status-off");
  }
}
function renderServerSettings(root) {
  const intro = h("div", { class: "settings-section-title server-section-title" },
    h("h2", {}, "Server"),
    h("p", {}, "Storage capacity, live host performance, network traffic, and account activity."));

  const limitInput = h("input", {
    id: "server-storage-limit-input", class: "server-limit-input", type: "number",
    min: String(1), max: String(1048576), step: "1", value: "1",
    inputmode: "numeric", placeholder: "For example, 2048",
    "aria-label": "Maximum server storage limit in GB",
  });
  const saveLimit = h("button", { class: "btn primary", type: "button", onclick: async () => {
    const requestedLimit = Number(limitInput.value);
    if (!Number.isSafeInteger(requestedLimit) || requestedLimit < 1 || requestedLimit > 1048576) {
      toast("Enter a whole-number storage limit between 1 and 1,048,576 GB.");
      limitInput.focus();
      return;
    }
    saveLimit.disabled = true;
    try {
      const result = await apiWithStepUp("/api/admin/server/settings", { method: "PATCH", json: { max_storage_gb: requestedLimit } },
        "admin.server.settings.update", `Change the server's maximum uploaded-file storage limit to ${requestedLimit} GB.`);
      if (!result) return;
      updateServerStorage(result.storage);
      toast(`Server storage limit set to ${result.max_storage_gb} GB`);
      await refreshServerDashboard(userBody, true);
    } catch (error) { toast(error.message); }
    finally { saveLimit.disabled = false; }
  } }, "Save limit");
  const quotaCard = h("section", { class: "server-card server-storage-card" },
    h("div", { class: "server-card-heading" }, h("div", {}, h("h3", {}, "File storage"), h("p", {}, "The limit applies to stored files and reserved active uploads.")),
      h("span", { class: "server-live-tag" }, "Storage")),
    h("div", { class: "server-storage-summary" },
      h("div", {}, h("strong", { id: "server-storage-used" }, "—"), h("span", {}, "Occupied / reserved")),
      h("div", {}, h("strong", { id: "server-storage-limit" }, "—"), h("span", {}, "Configured limit"))),
    h("div", { class: "server-storage-track", role: "img", "aria-label": "Occupied and free storage across the configured quota and emergency reserve" },
      h("span", { id: "server-storage-normal", class: "server-storage-normal" }),
      h("span", { id: "server-storage-reserve", class: "server-storage-reserve" }),
      h("span", { id: "server-storage-boundary", class: "server-storage-boundary", "aria-hidden": "true" })),
    h("div", { class: "server-storage-legend" },
      h("span", {}, h("i", { class: "legend-normal" }), "Occupied"),
      h("span", {}, h("i", { class: "legend-free" }), "Free configured capacity"),
      h("span", {}, h("i", { class: "legend-reserve" }), "Emergency reserve usage")),
    h("p", { id: "server-storage-detail", class: "server-storage-detail" }, "Reading storage usage…"),
    h("div", { id: "server-storage-warning", class: "server-storage-warning", hidden: true }),
    h("div", { class: "server-storage-facts" },
      h("span", { id: "server-storage-files" }, "—"),
      h("span", { id: "server-storage-pending" }, "—"),
      h("span", { id: "server-storage-free" }, "—"),
      h("span", { id: "server-storage-physical" }, "—")),
    h("div", { class: "server-physical-row" },
      h("span", {}, "Host disk usage"), h("span", { id: "server-storage-physical-label" }, "Physical storage")),
    h("div", { class: "server-physical-track" }, h("span", { id: "server-physical-fill" })),
    h("div", { class: "server-limit-controls" },
      h("label", { for: "server-storage-limit-input" }, h("b", {}, "Max server storage limit (GB)"),
        h("small", {}, "Enter any whole-number limit from 1 to 1,048,576 GB. An additional 1 GB is reserved for emergency use.")),
      limitInput, saveLimit),
    h("p", { class: "server-storage-note" }, "XACIONA stores uploaded file contents in the server's data/files directory and keeps file metadata in SQLite. The quota applies to XACIONA-managed files, not the host disk's total capacity."));

  const cpuChart = serverSparkline(), ramChart = serverSparkline(), memoryChart = serverSparkline(), gpuChart = serverSparkline(), networkChart = serverSparkline();
  cpuChart.id = "server-cpu-chart"; ramChart.id = "server-ram-chart"; memoryChart.id = "server-memory-chart"; gpuChart.id = "server-gpu-chart"; networkChart.id = "server-network-chart";
  const monitorCard = h("section", { class: "server-card server-monitor-card" },
    h("div", { class: "server-card-heading" }, h("div", {}, h("h3", {}, "Live monitor"), h("p", {}, "System and XACIONA process metrics refresh automatically.")),
      h("span", { id: "server-monitor-status", class: "server-live-tag" }, "Connecting…")),
    h("div", { class: "server-metric-grid" },
      h("article", { class: "server-metric" }, h("span", {}, "CPU usage"), h("strong", { id: "server-cpu-value" }, "—"), h("small", { id: "server-cpu-sub" }, "System CPU"), h("div", { class: "server-meter" }, h("i", { id: "server-cpu-meter" })), cpuChart),
      h("article", { class: "server-metric" }, h("span", {}, "Memory usage"), h("strong", { id: "server-ram-value" }, "—"), h("small", { id: "server-ram-sub" }, "System memory"), h("div", { class: "server-meter" }, h("i", { id: "server-ram-meter" })), ramChart),
      h("article", { class: "server-metric" }, h("span", {}, "XACIONA memory (RSS)"), h("strong", { id: "server-memory-value" }, "—"), h("small", { id: "server-memory-sub" }, "Process RAM and swap"), memoryChart),
      h("article", { class: "server-metric" }, h("span", {}, "GPU usage"), h("strong", { id: "server-gpu-value" }, "—"), h("small", { id: "server-gpu-sub" }, "Hardware metrics"), h("div", { class: "server-meter" }, h("i", { id: "server-gpu-meter" })), gpuChart)),
    h("div", { class: "server-network-panel" },
      h("div", { class: "server-network-copy" }, h("b", {}, "Host network traffic"),
        h("span", { id: "server-network-total" }, "All host network interfaces · Waiting for network counters"),
        h("div", { class: "server-network-rates" }, h("span", {}, "↓ Download ", h("b", { id: "server-network-rx" }, "—")), h("span", {}, "↑ Upload ", h("b", { id: "server-network-tx" }, "—")))),
      networkChart));

  const userBody = h("tbody", {}, h("tr", {}, h("td", { colspan: "4", class: "server-empty" }, "Loading users…")));
  const usersCard = h("section", { class: "server-card server-users-card" },
    h("div", { class: "server-card-heading" }, h("div", {}, h("h3", {}, "Users"), h("p", {}, "Uploaded files, group access, and current connection activity.")),
      h("span", { class: "server-live-tag" }, "Admin only")),
    h("div", { class: "server-table-wrap" }, h("table", { class: "server-users-table" },
      h("thead", {}, h("tr", {}, h("th", {}, "Username"), h("th", {}, "Files uploaded"), h("th", {}, "Groups"), h("th", {}, "Activity"))), userBody)));

  const policyBody = h("tbody", {}, h("tr", {}, h("td", { colspan: "3", class: "server-empty" }, "Loading policies…")));
  const eventBody = h("tbody", {}, h("tr", {}, h("td", { colspan: "5", class: "server-empty" }, "Loading events…")));
  const cooldownBody = h("tbody", {}, h("tr", {}, h("td", { colspan: "4", class: "server-empty" }, "Loading cooldowns…")));
  const securityNodes = {
    status: h("span", { id: "server-security-status", class: "server-live-tag" }, "Connecting…"),
    cooldowns: h("strong", { id: "server-security-cooldowns" }, "—"),
    hour: h("strong", { id: "server-security-hour" }, "—"),
    day: h("strong", { id: "server-security-day" }, "—"),
    storage: h("span", { id: "server-security-storage" }, "—"),
    cleanup: h("span", { id: "server-security-cleanup" }, "—"),
    policies: policyBody, events: eventBody, cooldownRows: cooldownBody,
  };
  const securityCard = h("section", { class: "server-card server-security-card" },
    h("div", { class: "server-card-heading" },
      h("div", {}, h("h3", {}, "Security & Rate Limits"),
        h("p", {}, "Persistent protection against password guessing, verification abuse and excessive requests.")),
      securityNodes.status),
    h("div", { class: "server-security-stats" },
      h("article", {}, h("span", {}, "Active cooldowns"), securityNodes.cooldowns),
      h("article", {}, h("span", {}, "Events · last hour"), securityNodes.hour),
      h("article", {}, h("span", {}, "Events · last 24 hours"), securityNodes.day)),
    h("div", { class: "server-security-runtime" },
      h("span", {}, "State store: ", securityNodes.storage),
      h("span", {}, "Last cleanup: ", securityNodes.cleanup)),
    h("div", { class: "server-security-section" },
      h("div", { class: "server-security-subheading" }, h("b", {}, "Enforced protection policies"),
        h("small", {}, "Read-only defaults · enforced by the backend")),
      h("div", { class: "server-table-wrap" }, h("table", { class: "server-security-table" },
        h("thead", {}, h("tr", {}, h("th", {}, "Policy"), h("th", {}, "Threshold"), h("th", {}, "Window"))), policyBody))),
    h("div", { class: "server-security-section" },
      h("div", { class: "server-security-subheading" }, h("b", {}, "Active cooldowns"),
        h("small", {}, "Identifiers are pseudonymous fingerprints; no usernames or raw IP addresses are shown.")),
      h("div", { class: "server-table-wrap" }, h("table", { class: "server-security-table" },
        h("thead", {}, h("tr", {}, h("th", {}, "Policy"), h("th", {}, "Fingerprint"), h("th", {}, "Retry in"), h("th", {}, "Level"))), cooldownBody))),
    h("div", { class: "server-security-section" },
      h("div", { class: "server-security-subheading" }, h("b", {}, "Recent security events"),
        h("small", {}, "Only throttling and cooldown events are recorded. Event retention: 30 days.")),
      h("div", { class: "server-table-wrap" }, h("table", { class: "server-security-table server-security-events" },
        h("thead", {}, h("tr", {}, h("th", {}, "Time"), h("th", {}, "Event"), h("th", {}, "Policy"), h("th", {}, "Source"), h("th", {}, "Retry"))), eventBody))),
    h("p", { class: "server-security-note" }, "Core login and 2FA protections cannot be disabled. Default thresholds are fixed in this release; policy editing and manual cooldown clearing will be added only after operational validation. Keep data/rate_limit.key in the same protected backup set as the XACIONA database."));

  root.append(intro, quotaCard, monitorCard, usersCard, securityCard);
  state.serverHistory = { cpu: [], ram: [], gpu: [], network: [], processMemory: [] };
  refreshServerDashboard(userBody, true);
  refreshRateLimitDashboard(securityNodes);
  state.serverMonitorTimer = setInterval(() => refreshServerDashboard(userBody, false), 2000);
  state.serverUsersTimer = setInterval(() => refreshServerDashboard(userBody, true), 12000);
  state.serverSecurityTimer = setInterval(() => refreshRateLimitDashboard(securityNodes), 15000);
}

function renderProfileSettings(root, data) {
  const profile = data.profile || state.user;
  const err = h("p", { class: "error", role: "alert", "aria-live": "polite" });
  const file = h("input", { class: "settings-file-input", type: "file", accept: "image/png,image/jpeg,image/gif,image/webp", tabindex: "-1", "aria-label": "Change profile picture" });
  let avatarData = "";
  const picture = h("button", { class: "settings-photo", type: "button", title: "Change profile picture", onclick: () => file.click() },
    avatar(profile.display_name, profile.id, profile.avatar_url, profile.bio), h("span", { class: "settings-photo-edit" }, icon("edit")));
  file.addEventListener("change", async () => {
    const selected = file.files?.[0]; file.value = ""; if (!selected) return;
    if (!selected.type.startsWith("image/") || !["image/png", "image/jpeg", "image/gif", "image/webp"].includes(selected.type)) { toast("Choose a PNG, JPEG, GIF or WebP image"); return; }
    if (selected.size > 30 * 1024 * 1024) { toast("Profile pictures must be 30 MB or smaller"); return; }
    picture.disabled = true;
    try {
      avatarData = await cropProfilePicture(selected) || avatarData;
      if (avatarData) { picture.querySelector(".avatar")?.remove(); picture.prepend(h("span", { class: "avatar has-image" }, h("img", { src: avatarData, alt: "New profile picture preview" }))); toast("Profile picture preview updated. Save changes to apply it."); }
    } catch (e) { toast(e.message); } finally { picture.disabled = false; }
  });
  const name = h("input", { type: "text", maxlength: "20", required: true, value: profile.display_name || "", autocomplete: "name" });
  const username = h("input", { type: "text", maxlength: "32", minlength: "3", required: true, value: profile.username || "", autocapitalize: "off", spellcheck: "false", autocomplete: "username" });
  const bio = h("input", { type: "text", maxlength: "30", value: profile.bio || "", placeholder: "A few words about you" });
  const cooldown = data.username_change_after ? Math.max(0, data.username_change_after - Math.floor(Date.now() / 1000)) : 0;
  const currentUsername = profile.username || "";
  if (cooldown > 0) {
    username.disabled = true;
    const date = new Date(data.username_change_after * 1000).toLocaleDateString([], { day: "numeric", month: "long", year: "numeric" });
    username.setAttribute("title", `Username changes available on ${date}`);
  }
  const usernameHint = h("p", { class: "settings-hint" }, cooldown > 0 ? `You can change your username again on ${new Date(data.username_change_after * 1000).toLocaleDateString([], { day: "numeric", month: "long", year: "numeric" })}.` : "Usernames can be changed once every 12 days.");
  const save = h("button", { class: "btn primary settings-save", type: "button", onclick: async () => {
    err.textContent = "";
    if (!name.value.trim()) { err.textContent = "Name is required."; name.focus(); return; }
    if (!/^[A-Za-z0-9_.-]{3,32}$/.test(username.value.trim())) { err.textContent = "Username must be 3–32 characters: letters, numbers, dot, dash or underscore."; username.focus(); return; }
    const payload = { display_name: name.value.trim(), bio: bio.value.trim() };
    if (!username.disabled && username.value.trim().toLowerCase() !== currentUsername.toLowerCase()) payload.username = username.value.trim();
    if (avatarData) payload.avatar_data = avatarData;
    save.disabled = true;
    try { state.user = await api("/api/me/profile", { method: "PATCH", json: payload }); await reloadSettings(); toast("Profile updated"); }
    catch (e) { err.textContent = e.message; }
    finally { save.disabled = false; }
  } }, "Save changes");
  root.append(
    h("div", { class: "settings-section-title" }, h("h2", {}, "Profile"), h("p", {}, "The details people see when they chat with you.")),
    h("div", { class: "settings-profile-form" },
      h("div", { class: "settings-photo-row" }, picture, file, h("span", {}, "Profile picture")),
      h("label", { class: "field" }, h("span", {}, "Name"), name),
      h("label", { class: "field" }, h("span", {}, "Username"), username, usernameHint),
      h("label", { class: "field" }, h("span", {}, "Bio"), bio),
      err, save));
}
function renderPrivacySettings(root, data) {
  const privacy = data.privacy;
  const intro = h("div", { class: "settings-section-title" }, h("h2", {}, "Privacy"), h("p", {}, "Choose what other people can see about you."));
  const activity = h("div", { class: "privacy-toggle-row" },
    h("div", { class: "privacy-copy" }, h("b", {}, "Show active indicator"), h("span", {}, "When off, you also won't see other people's activity indicators.")),
    h("button", { class: "switch" + (privacy.show_activity ? " on" : ""), type: "button", role: "switch", "aria-checked": privacy.show_activity ? "true" : "false", "aria-label": "Show active indicator", onclick: () => savePrivacy({ show_activity: !privacy.show_activity }) }, h("span")));
  const rows = PRIVACY_FIELDS_UI.map(([field, label]) => {
    const isOpen = state.settingsAccordion === field;
    const current = privacy[field] || "everyone";
    const chosen = PRIVACY_CHOICES.find(([id]) => id === current)?.[1] || "Everyone";
    const drawer = h("div", { class: "privacy-drawer" + (isOpen ? " open" : ""), "aria-hidden": isOpen ? "false" : "true" });
    const optionList = h("div", { class: "privacy-options" }, ...PRIVACY_CHOICES.map(([value, title, desc]) =>
      h("button", { class: "privacy-option" + (current === value ? " selected" : ""), type: "button", onclick: () => {
        const exceptions = privacy.exceptions?.[field] || [];
        if (value === "except") {
          savePrivacy({ [field]: value, exceptions: { [field]: exceptions } });
        } else savePrivacy({ [field]: value });
      } }, h("span", {}, h("b", {}, title), h("small", {}, desc)), current === value && h("span", { class: "privacy-radio-dot", "aria-label": "Selected" }))));
    drawer.append(optionList);
    if (current === "except" && isOpen) {
      const contacts = contactUsers();
      const selected = new Set(privacy.exceptions?.[field] || []);
      const exceptionList = h("div", { class: "privacy-exception-list" },
        h("b", {}, "Hide from these contacts"),
        ...(contacts.length ? contacts.map((u) => h("label", { class: "privacy-exception" },
          h("input", { type: "checkbox", checked: selected.has(u.id), onchange: async (e) => {
            const ids = new Set(privacy.exceptions?.[field] || []);
            if (e.target.checked) ids.add(u.id); else ids.delete(u.id);
            await savePrivacy({ exceptions: { [field]: [...ids] } });
          } }), avatar(u.display_name, u.id, u.avatar_url, u.bio), h("span", {}, u.display_name)))
          : [h("p", { class: "muted" }, "Your contacts will appear here after you start a direct chat.")]));
      drawer.append(exceptionList);
    }
    return h("div", { class: "privacy-card" + (isOpen ? " expanded" : "") },
      h("button", { class: "privacy-row", type: "button", "aria-expanded": isOpen ? "true" : "false", onclick: (event) => {
        const card = event.currentTarget.closest(".privacy-card");
        const opening = !card.classList.contains("expanded");
        document.querySelectorAll(".privacy-card").forEach((other) => {
          other.classList.remove("expanded");
          other.querySelector(".privacy-drawer")?.classList.remove("open");
          other.querySelector(".privacy-row")?.setAttribute("aria-expanded", "false");
        });
        state.settingsAccordion = opening ? field : null;
        if (opening) { card.classList.add("expanded"); drawer.classList.add("open"); event.currentTarget.setAttribute("aria-expanded", "true"); }
      } },
        h("span", {}, h("b", {}, label), h("small", {}, chosen)), ),
      drawer);
  });
  const timerSeconds = privacy.default_disappearing_seconds || 0;
  const timerTitle = ({ 0: "Off", 86400: "24 hours", 604800: "7 days", 7776000: "90 days" })[timerSeconds] || "Off";
  const timerOpen = state.settingsAccordion === "disappearing";
  const timerDrawer = h("div", { class: "privacy-drawer" + (timerOpen ? " open" : ""), "aria-hidden": timerOpen ? "false" : "true" },
    h("div", { class: "privacy-options" }, ...[
      [0, "Off", "Messages stay available in the conversation."],
      [86400, "24 hours", "New direct chats clear messages after 24 hours."],
      [604800, "7 days", "New direct chats clear messages after 7 days."],
      [7776000, "90 days", "New direct chats clear messages after 90 days."],
    ].map(([value, title, desc]) => h("button", {
      class: "privacy-option" + (timerSeconds === value ? " selected" : ""), type: "button",
      onclick: () => savePrivacy({ default_disappearing_seconds: value }),
    }, h("span", {}, h("b", {}, title), h("small", {}, desc)), timerSeconds === value && h("span", { class: "privacy-radio-dot", "aria-label": "Selected" })))));
  const timerCard = h("div", { class: "privacy-card" + (timerOpen ? " expanded" : "") },
    h("button", { class: "privacy-row", type: "button", "aria-expanded": timerOpen ? "true" : "false", onclick: (event) => {
      const card = event.currentTarget.closest(".privacy-card");
      const opening = !card.classList.contains("expanded");
      document.querySelectorAll(".privacy-card").forEach((other) => {
        other.classList.remove("expanded");
        other.querySelector(".privacy-drawer")?.classList.remove("open");
        other.querySelector(".privacy-row")?.setAttribute("aria-expanded", "false");
      });
      state.settingsAccordion = opening ? "disappearing" : null;
      if (opening) { card.classList.add("expanded"); timerDrawer.classList.add("open"); event.currentTarget.setAttribute("aria-expanded", "true"); }
    } }, h("span", {}, h("b", {}, "Disappearing messages"), h("small", {}, timerTitle)), ), timerDrawer);
  root.append(intro, activity, h("div", { class: "privacy-fields" }, ...rows, timerCard),
    h("p", { class: "settings-hint disappearing-note" }, "This default applies only to new one-to-one chats. Existing chats are not changed. The selected timer applies to both participants; expired messages are hidden from both sides while retained in the server database."));
  renderBlockedSettings(root, data);
}
function renderBlockedSettings(root, data) {
  const blocked = data.blocked || [];
  const others = state.users.filter((u) => u.id !== state.user.id && !blocked.some((b) => b.id === u.id) && u.is_active !== false);
  const search = h("input", { type: "search", placeholder: "Find a person to block", autocomplete: "off" });
  const list = h("div", { class: "blocked-picker-list" });
  const draw = () => {
    const q = search.value.trim().toLowerCase();
    const matches = others.filter((u) => `${u.display_name} ${u.username}`.toLowerCase().includes(q));
    list.replaceChildren(...(matches.length ? matches.map((u) => h("div", { class: "blocked-picker-row" }, avatar(u.display_name, u.id, u.avatar_url), h("span", {}, h("b", {}, u.display_name), h("small", {}, "@" + u.username)), h("button", { class: "btn small", type: "button", onclick: async () => {
      if (!await confirmDialog("Block contact", `Block ${u.display_name}? They won't be able to start or send you direct messages.`, "Block", true)) return;
      try { await api("/api/me/blocked", { method: "POST", json: { user_id: u.id } }); await reloadSettings(); } catch (e) { toast(e.message); }
    } }, "Block"))) : [h("p", { class: "muted" }, "No people found.")]));
  };
  search.addEventListener("input", draw);
  const picker = h("div", { class: "blocked-picker-drawer" + (state.blockDrawerOpen ? " open" : "") },
    h("label", { class: "field" }, h("span", {}, "Find someone"), search), list);
  draw();
  const rows = blocked.map((u) => h("div", { class: "blocked-contact-row" }, avatar(u.display_name, u.id, u.avatar_url), h("span", {}, h("b", {}, u.display_name), h("small", {}, "@" + u.username)), h("button", { class: "btn small", type: "button", onclick: async () => {
    try { await api(`/api/me/blocked/${u.id}`, { method: "DELETE" }); await reloadSettings(); } catch (e) { toast(e.message); }
  } }, "Unblock")));
  root.append(
    h("div", { class: "settings-section-title blocked-section-title" }, h("h2", {}, "Blocked contacts"), h("p", {}, "People you block cannot start or send you direct messages.")),
    h("button", { class: "btn block-add", type: "button", onclick: (event) => { state.blockDrawerOpen = !state.blockDrawerOpen; picker.classList.toggle("open", state.blockDrawerOpen); event.currentTarget.setAttribute("aria-expanded", state.blockDrawerOpen ? "true" : "false"); } }, icon("plus"), "Block a contact"),
    picker,
    h("div", { class: "blocked-list" }, h("h3", {}, `Blocked (${blocked.length})`), ...(rows.length ? rows : [h("p", { class: "muted" }, "No blocked contacts.")])));
}

function formatSessionDate(value) {
  if (!value) return "Unknown";
  try { return new Date(Number(value) * 1000).toLocaleString(); }
  catch { return "Unknown"; }
}

async function loadActiveSessions(listRoot, countNode, revokeOthersButton) {
  if (!listRoot?.isConnected) return;
  listRoot.replaceChildren(h("p", { class: "muted session-empty" }, "Loading active sessions…"));
  if (revokeOthersButton) revokeOthersButton.disabled = true;
  try {
    const sessions = await api("/api/me/sessions");
    if (!listRoot.isConnected) return;
    if (countNode) countNode.textContent = `${sessions.length} active ${sessions.length === 1 ? "session" : "sessions"}`;
    const otherCount = sessions.filter((item) => !item.is_current).length;
    if (revokeOthersButton) revokeOthersButton.disabled = otherCount === 0;
    if (!sessions.length) {
      listRoot.replaceChildren(h("p", { class: "muted session-empty" }, "No active sessions found."));
      return;
    }
    listRoot.replaceChildren(...sessions.map((item) => {
      const details = h("div", { class: "session-details" },
        h("span", {}, `IP address: ${item.ip_address || "Unavailable"}`),
        h("span", {}, `Signed in: ${formatSessionDate(item.created_at)}`),
        h("span", {}, `Last active: ${formatSessionDate(item.last_seen_at)}`),
        h("span", {}, `Expires: ${formatSessionDate(item.expires_at)}`));
      const action = item.is_current
        ? h("span", { class: "session-current-badge" }, "Current device")
        : h("button", { class: "btn small danger", type: "button", onclick: () => confirmRevokeSession(item, () => loadActiveSessions(listRoot, countNode, revokeOthersButton)) }, "Sign out");
      return h("article", { class: "session-card" },
        h("div", { class: "session-card-head" },
          h("div", {}, h("b", {}, item.device || "Unknown device"),
            h("small", {}, item.is_current ? "This browser is using your current session." : "A browser or device signed in to your account.")),
          action),
        details);
    }));
  } catch (error) {
    if (listRoot.isConnected) listRoot.replaceChildren(h("p", { class: "error session-empty" }, error.message));
  }
}

function confirmRevokeSession(session, refresh) {
  dialog("Sign out device", (body, close) => {
    const error = h("p", { class: "error", role: "alert" });
    const submit = h("button", { class: "btn danger-btn", type: "button", onclick: async () => {
      submit.disabled = true; error.textContent = "";
      try {
        const result = await api(`/api/me/sessions/${encodeURIComponent(session.session_id)}`, { method: "DELETE" });
        close();
        if (result.is_current) await signedOut();
        else { toast("That device has been signed out."); refresh(); }
      } catch (ex) { error.textContent = ex.message; submit.disabled = false; }
    } }, "Sign out");
    body.append(h("p", {}, `Sign out ${session.device || "this device"}? It will lose access to XACIONA and will need to sign in again.`),
      error, h("div", { class: "dlg-actions" }, h("button", { class: "btn", type: "button", onclick: close }, "Cancel"), submit));
  });
}

async function openRevokeOtherSessions(refresh) {
  if (!await confirmDialog("Sign out other devices", "Every other signed-in browser and device will be disconnected. This device will remain signed in.", "Continue", true)) return;
  try {
    const result = await apiWithStepUp("/api/me/sessions/revoke-others", { method: "POST", json: {} },
      "account.sessions.revoke_others", "Sign out every other active device on your account.");
    if (!result) return;
    toast(`${result.revoked_count} other ${result.revoked_count === 1 ? "session was" : "sessions were"} signed out.`);
    refresh();
  } catch (error) { toast(error.message); }
}

function renderAccountSettings(root) {
  const sectionTitle = h("div", { class: "settings-section-title" },
    h("h2", {}, "Account"), h("p", {}, "Manage your password and account status."));
  const twoFactorRow = h("div", { class: "account-setting-row" },
    h("div", {}, h("b", {}, "Two-factor authentication"), h("small", {}, state.user?.is_admin ? "Required for all global administrators." : (state.user?.two_factor_enabled ? "Authenticator verification is enabled on sign-in." : "Add a rotating 30-second authenticator code to sign-in."))),
    h("button", { class: "btn", type: "button", onclick: manageTwoFactor }, state.user?.two_factor_enabled ? "Manage" : "Set up"));
  const passwordRow = h("div", { class: "account-setting-row" },
    h("div", {}, h("b", {}, "Change password"), h("small", {}, "Confirm your identity before changing your password.")),
    h("button", { class: "btn", type: "button", onclick: openPassword }, "Change"));
  const logoutRow = h("div", { class: "account-setting-row" },
    h("div", {}, h("b", {}, "Log out"), h("small", {}, "Sign out of this device.")),
    h("button", { class: "btn", type: "button", onclick: logoutCurrentUser }, "Log out"));

  const sessionsCount = h("span", { class: "muted session-count" }, "Loading sessions…");
  const sessionList = h("div", { class: "session-list" });
  const revokeOthersButton = h("button", { class: "btn danger", type: "button", onclick: () => openRevokeOtherSessions(() => loadActiveSessions(sessionList, sessionsCount, revokeOthersButton)) }, "Sign out all other devices");
  const refreshSessionsButton = h("button", { class: "btn small", type: "button", onclick: () => loadActiveSessions(sessionList, sessionsCount, revokeOthersButton) }, "Refresh");
  const sessionsPanel = h("section", { class: "account-sessions-panel" },
    h("div", { class: "sessions-panel-head" },
      h("div", {}, h("h3", {}, "Active Sessions"), h("p", {}, "Review the browsers and devices signed in to your account."), sessionsCount),
      refreshSessionsButton),
    sessionList,
    h("div", { class: "sessions-panel-actions" }, revokeOthersButton),
    h("p", { class: "session-security-note" }, "Session identifiers and authentication tokens are never displayed. IP addresses are informational and may show your server's network address when using a proxy."));

  const period = h("select", { "aria-label": "Deactivation period" },
    h("option", { value: "7_days" }, "7 days"),
    h("option", { value: "1_month" }, "1 month"),
    h("option", { value: "6_months" }, "6 months"),
    h("option", { value: "custom" }, "Choose a date"));
  const localDateValue = (value) => `${value.getFullYear()}-${String(value.getMonth() + 1).padStart(2, "0")}-${String(value.getDate()).padStart(2, "0")}`;
  const minDate = new Date(); minDate.setDate(minDate.getDate() + 1);
  const maxDate = new Date(); maxDate.setDate(maxDate.getDate() + 366);
  const customDate = h("input", { type: "date", min: localDateValue(minDate), max: localDateValue(maxDate), "aria-label": "Reactivate on" });
  const customField = h("label", { class: "field", hidden: true }, h("span", {}, "Reactivate on"), customDate);
  const error = h("p", { class: "error", role: "alert", "aria-live": "polite" });
  const submit = h("button", { class: "btn primary", type: "submit" }, "Deactivate account");
  const panel = h("div", { class: "account-dropdown" });
  const form = h("form", { class: "account-deactivate-form", onsubmit: async (event) => {
    event.preventDefault(); error.textContent = ""; submit.disabled = true;
    if (period.value === "custom" && !customDate.value) {
      error.textContent = "Choose a reactivation date."; submit.disabled = false; return;
    }
    try {
      const result = await apiWithStepUp("/api/me/deactivate", { method: "POST", json: {
        period: period.value,
        custom_until: period.value === "custom" ? Math.floor(new Date(`${customDate.value}T00:00:00`).getTime() / 1000) : null,
      } }, "account.deactivate", "Temporarily deactivate your XACIONA account.");
      if (!result) { submit.disabled = false; return; }
      await signedOut();
    } catch (ex) { error.textContent = ex.message; submit.disabled = false; }
  } },
    h("p", { class: "muted" }, "Your account will be hidden until the selected reactivation date. You can sign in again after that date."),
    h("label", { class: "field" }, h("span", {}, "Deactivate for"), period), customField,
    h("p", { class: "muted" }, "You will be asked to verify your identity before this change is applied."),
    error, h("div", { class: "dlg-actions" }, submit));
  panel.append(form);
  const resizePanel = () => { if (panel.classList.contains("open")) panel.style.maxHeight = `${panel.scrollHeight}px`; };
  period.addEventListener("change", () => { customField.hidden = period.value !== "custom"; resizePanel(); });
  const trigger = h("button", { class: "account-setting-row account-setting-trigger", type: "button", "aria-expanded": "false", onclick: () => {
    const opening = trigger.getAttribute("aria-expanded") !== "true";
    trigger.setAttribute("aria-expanded", opening ? "true" : "false");
    trigger.querySelector(".account-setting-action").textContent = opening ? "Close" : "Choose duration";
    panel.classList.toggle("open", opening);
    panel.style.maxHeight = opening ? `${panel.scrollHeight}px` : "0px";
    if (opening) period.focus({ preventScroll: true });
  } },
    h("div", {}, h("b", {}, "Deactivate account"), h("small", {}, "Temporarily disable your account and reactivate it automatically later.")),
    h("span", { class: "account-setting-action" }, "Choose duration"));
  const deactivateCard = h("div", { class: "account-deactivate-card" }, trigger, panel);
  const deleteRow = h("div", { class: "account-setting-row danger" },
    h("div", {}, h("b", {}, "Delete account"), h("small", {}, "Permanently remove your access and personal profile information.")),
    h("button", { class: "btn danger-btn", type: "button", onclick: openDeleteAccount }, "Delete account"));

  root.append(sectionTitle, h("div", { class: "account-settings-list" }, twoFactorRow, passwordRow, logoutRow, sessionsPanel, deactivateCard, deleteRow));
  loadActiveSessions(sessionList, sessionsCount, revokeOthersButton);
}

async function selectGroup(id, { openPane = true } = {}) {
  dismissMessageMenu();
  state.view = "chat";
  $("#app")?.classList.remove("settings-open");
  state.activeId = id;
  state.chatSearch = "";
  state.replyTo = null;
  state.unread.delete(id);
  if (openPane) $("#app").classList.add("chat-open");   // on phones this switches from the list to the chat
  renderRail();
  renderConvo();
  if (!state.msgs.has(id)) await loadHistory(id);
  loadMembers(id);
  if (state.activeId === id) { renderRows(); scrollDown(true); }
}

/* ---------------------------------------------------------------- conversation */
function renderConvo() {
  dismissMessageMenu();
  const g = activeGroup();
  const convo = $("#convo");
  if (!g) {
    convo.replaceChildren(h("div", { class: "empty" }, "Pick a conversation on the left, or start a new chat."));
    return;
  }
  const isNotice = g.kind === "announcement";
  const searchInput = h("input", { class: "chat-search-input hidden", type: "search", placeholder: "Search this chat", "aria-label": "Search this chat",
    oninput: (e) => { state.chatSearch = e.target.value; renderRows(); } });
  const searchButton = h("button", { class: "icon-btn", type: "button", title: "Search messages", "aria-label": "Search messages",
    onclick: () => { searchInput.classList.toggle("hidden"); if (searchInput.classList.contains("hidden")) { searchInput.value = ""; state.chatSearch = ""; renderRows(); } else searchInput.focus(); } }, icon("search"));
  const starredButton = h("button", { class: "icon-btn starred-shortcut", type: "button", title: "Starred items", "aria-label": "Starred items", onclick: openStarredItems }, icon("star"));
  const refreshButton = h("button", { class: "icon-btn convo-refresh", type: "button", title: "Refresh conversation", "aria-label": "Refresh conversation",
    onclick: (event) => refreshActiveConversation(event.currentTarget) }, icon("refresh"));
  const head = h("header", { class: "convo-head" + (isNotice ? " notice-head" : "") },
    h("button", { class: "icon-btn back", type: "button", title: "Back to chats", "aria-label": "Back to chats", onclick: () => $("#app").classList.remove("chat-open") }, icon("back")),
    h("div", { class: "head-avatar" }, conversationAvatar(g), g.kind === "dm" && h("i", { class: "presence-dot" + (state.online.has(g.other_id) ? " online" : ""), title: state.online.has(g.other_id) ? "Online" : "Offline" })),
    h("div", { class: "titles" }, h("h2", {}, g.title), h("div", { class: "sub", id: "sub" })),
    h("div", { class: "head-tools" }, searchInput, searchButton, starredButton, refreshButton,
      g.kind !== "dm" && h("button", { class: "icon-btn", id: "membersbtn", type: "button", title: "View members", "aria-label": "View members", onclick: toggleMembers }, icon("users"))));

  const messages = h("div", { class: "messages", id: "messages" },
    h("div", { class: "older", id: "older" }), h("div", { id: "rows" }));
  messages.addEventListener("contextmenu", (event) => {
    const row = event.target.closest("[data-message-id]");
    if (!row) return;
    event.preventDefault();
    const message = findMessage(Number(row.dataset.messageId));
    if (message) showMessageMenu(message, event.clientX, event.clientY);
  });
  messages.addEventListener("touchstart", (event) => {
    const touch = event.touches[0], row = event.target.closest("[data-message-id]");
    if (!touch || !row) return;
    clearTimeout(state.touchMenuTimer);
    const messageId = Number(row.dataset.messageId), x = touch.clientX, y = touch.clientY;
    state.touchMenuTimer = setTimeout(() => {
      const message = findMessage(messageId);
      if (message) showMessageMenu(message, x, y);
    }, 560);
  }, { passive: true });
  for (const type of ["touchend", "touchmove", "touchcancel"]) messages.addEventListener(type, () => clearTimeout(state.touchMenuTimer), { passive: true });
  messages.addEventListener("dragover", (e) => { if (g.can_post) { e.preventDefault(); messages.classList.add("dragging"); } });
  messages.addEventListener("dragleave", (e) => { if (e.target === messages) messages.classList.remove("dragging"); });
  messages.addEventListener("drop", (e) => {
    e.preventDefault(); messages.classList.remove("dragging");
    if (g.can_post && e.dataTransfer.files.length) uploadFiles([...e.dataTransfer.files], g.id);
  });

  const parts = [head, messages, h("div", { class: "uploads", id: "uploads" })];
  state.attachmentMenu = null;
  state.attachmentButton = null;
  if (g.can_post) {
    const ta = h("textarea", { rows: "1", placeholder: isNotice ? "Write an announcement" : "Write a message", "aria-label": "Message", maxlength: "4000" });
    const replyPreview = h("div", { class: "reply-composer-preview", hidden: true });
    state.replyPreviewElement = replyPreview;
    const updateReplyPreview = () => {
      if (!state.replyTo) { replyPreview.hidden = true; replyPreview.replaceChildren(); return; }
      replyPreview.hidden = false;
      replyPreview.replaceChildren(
        h("span", {}, h("b", {}, `Replying to @${state.replyTo.username || "user"}`),
          h("small", {}, (state.replyTo.body || state.replyTo.file?.name || "Attachment").slice(0, 100))),
        h("button", { class: "icon-btn", type: "button", title: "Cancel reply", onclick: () => { state.replyTo = null; updateReplyPreview(); } }, icon("close")));
    };
    updateReplyPreview();
    const makeFileInput = (accept = "*/*", directory = false) => h("input", {
      type: "file", multiple: true, class: "hidden", accept,
      ...(directory ? { webkitdirectory: true, directory: true } : {}),
      onchange: (event) => {
        const chosen = [...event.target.files];
        if (chosen.length) uploadFiles(chosen, g.id);
        event.target.value = "";
      },
    });
    const allFiles = makeFileInput();
    const pictures = makeFileInput("image/*");
    const documents = makeFileInput(".pdf,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.txt,.rtf,.odt,.ods,.csv,application/pdf,application/msword,application/vnd.openxmlformats-officedocument");
    const music = makeFileInput("audio/*,.mp3,.wav,.m4a,.aac,.flac,.ogg");
    const driveFolder = makeFileInput("*/*", true);

    const attachButton = h("button", {
      class: "icon-btn attach", type: "button", title: "Add an attachment", "aria-label": "Add an attachment",
      "aria-haspopup": "menu", "aria-expanded": "false", onclick: toggleAttachmentMenu,
    }, icon("plus"));
    const attachmentMenu = h("div", { class: "attachment-menu", role: "menu", "aria-hidden": "true" },
      h("button", { class: "attachment-option", type: "button", role: "menuitem", onclick: () => { closeAttachmentMenu(); allFiles.click(); } }, icon("file"), h("span", {}, "File")),
      h("button", { class: "attachment-option", type: "button", role: "menuitem", onclick: () => { closeAttachmentMenu(); pictures.click(); } }, icon("picture"), h("span", {}, "Picture")),
      h("button", { class: "attachment-option", type: "button", role: "menuitem", onclick: () => { closeAttachmentMenu(); documents.click(); } }, icon("document"), h("span", {}, "Document")),
      h("button", { class: "attachment-option", type: "button", role: "menuitem", onclick: () => { closeAttachmentMenu(); music.click(); } }, icon("music"), h("span", {}, "Music")),
      h("button", { class: "attachment-option", type: "button", role: "menuitem", title: "Choose a folder from this device", onclick: () => { closeAttachmentMenu(); driveFolder.click(); } }, icon("drive"), h("span", {}, "Drive")));
    const attachWrap = h("div", { class: "attach-wrap" }, attachButton, attachmentMenu, allFiles, pictures, documents, music, driveFolder);
    state.attachmentMenu = attachmentMenu;
    state.attachmentButton = attachButton;

    const send = () => {
      const text = ta.value.trim();
      if (!text) return;
      if (!state.ws || state.ws.readyState !== WebSocket.OPEN) { toast("Not connected yet. Your message wasn't sent."); return; }
      state.ws.send(JSON.stringify({ type: "send", group_id: g.id, body: text, reply_to_id: state.replyTo?.id || null }));
      ta.value = ""; ta.style.height = "auto";
      state.replyTo = null; updateReplyPreview();
    };
    ta.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); } });
    ta.addEventListener("input", () => { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight, 150) + "px"; });
    ta.addEventListener("focus", () => {
      window.setTimeout(() => {
        updateViewportMetrics();
        const viewport = window.visualViewport;
        if (viewport && ta.getBoundingClientRect().bottom > viewport.height) ta.scrollIntoView({ block: "nearest", behavior: "smooth" });
      }, 120);
    });
    const composerControls = h("div", { class: "composer-controls" },
      attachWrap, ta,
      h("button", { class: "send-btn", type: "submit", title: "Send message", "aria-label": "Send message" }, icon("send")));
    parts.push(h("form", { class: "composer", onsubmit: (e) => { e.preventDefault(); closeAttachmentMenu(); send(); } },
      replyPreview, composerControls));
    setTimeout(() => ta.focus(), 0);
  } else {
    parts.push(h("p", { class: "readonly-note" }, isNotice
      ? "Only group admins can post announcements. You'll see new ones here."
      : "You have read-only access to this group."));
  }
  convo.replaceChildren(...parts);
  renderSub();
  renderOlder();
}

function renderSub() {
  const g = activeGroup(), sub = $("#sub");
  if (!g || !sub) return;
  if (g.kind === "dm") sub.textContent = state.online.has(g.other_id) ? "Online now" : "Offline";
  else if (g.kind === "announcement") sub.textContent = "Announcements. Only group admins can post.";
  else {
    const m = state.members.get(g.id);
    sub.textContent = m ? `${m.length} ${m.length === 1 ? "member" : "members"}` : "";
  }
}

async function refreshActiveConversation(button) {
  const gid = state.activeId;
  if (!gid || button?.disabled) return;
  const originalScroll = $("#messages")?.scrollTop ?? 0;
  const draft = $(".composer textarea")?.value ?? "";
  if (button) { button.disabled = true; button.classList.add("is-refreshing"); }
  try {
    // Re-fetch both sides of the conversation metadata so profile changes,
    // group membership and media references are reflected for every participant.
    clearAvatarImageCache();
    await Promise.all([refreshUsers(), refreshGroups()]);
    if (!activeGroup() || state.activeId !== gid) return;
    await loadHistory(gid);
    if (activeGroup()?.kind !== "dm") await loadMembers(gid);
    renderConvo();
    const composer = $(".composer textarea");
    if (composer) composer.value = draft;
    renderRows();
    renderOlder();
    const scroller = $("#messages");
    if (scroller) scroller.scrollTop = Math.min(originalScroll, scroller.scrollHeight);
  } catch (error) {
    toast(error.message || "Couldn't refresh this conversation.");
  } finally {
    if (button?.isConnected) { button.disabled = false; button.classList.remove("is-refreshing"); }
  }
}

async function loadHistory(gid, before) {
  try {
    const q = before ? `?before=${before}&limit=50` : "?limit=50";
    const data = await api(`/api/groups/${gid}/messages${q}`);
    const existing = state.msgs.get(gid) || [];
    const merged = before ? [...data.messages, ...existing] : mergeById(existing, data.messages);
    state.msgs.set(gid, merged);
    if (before || !state.hasMore.has(gid)) state.hasMore.set(gid, data.has_more);
    scheduleDisappearingRefresh();
  } catch (e) { toast(e.message); }
}
function mergeById(a, b) {
  const map = new Map();
  for (const m of [...a, ...b]) map.set(m.id, m);
  return [...map.values()].sort((x, y) => x.id - y.id);
}

function renderOlder() {
  const box = $("#older");
  if (!box) return;
  if (state.hasMore.get(state.activeId)) {
    box.replaceChildren(h("button", { class: "btn small", onclick: async () => {
      const gid = state.activeId, list = state.msgs.get(gid) || [];
      const sc = $("#messages"), before = sc.scrollHeight;
      await loadHistory(gid, list[0] && list[0].id);
      renderRows(); renderOlder();
      sc.scrollTop = sc.scrollHeight - before;
    } }, "Load earlier messages"));
  } else box.replaceChildren();
}

function deletedAttachmentNote(m) {
  const note = h("div", { class: "deleted-attachment" });
  if (m.attachment_deletion_source === "user" && m.deleted_by_username) {
    note.append(h("span", { class: "deleted-attachment-attribution" }, `Deleted by @${m.deleted_by_username}`));
  } else {
    note.append(h("span", { class: "deleted-attachment-server-note" }, "This message is deleted from the server"));
  }
  return note;
}

function messageRows(m, prev, notice) {
  const rows = [];
  const sender = userById(m.user_id);
  const senderName = sender?.display_name || m.display_name || m.username || "Unknown user";
  const senderAvatarUrl = sender ? sender.avatar_url : (m.avatar_url || null);
  const senderBio = sender ? sender.bio : (m.bio || "");
  if (!prev || dayKey(prev.created_at) !== dayKey(m.created_at)) {
    rows.push(h("div", { class: "day" }, h("span", {}, dayLabel(m.created_at))));
  }
  const sentAt = fmtTime(m.created_at);
  const fileUrl = m.file ? `/api/files/${m.file.id}` : null;
  const content = [];

  if (m.message_deleted) {
    const actor = m.message_deleted_by_username ? `@${m.message_deleted_by_username}` : "A user";
    const noteText = Number(m.message_deleted_by_user_id) === Number(m.user_id)
      ? `${actor} deleted the message`
      : `Deleted by ${actor}`;
    content.push(h("div", { class: "message-deleted-note" }, noteText));
  } else {
    if (m.pinned_at) content.push(h("div", { class: "message-flag pinned-flag" }, "Pinned"));
    if (m.forwarded_from_id) content.push(h("div", { class: "message-flag forwarded-flag" }, "Forwarded"));
    if (m.reply_to_id) {
      const original = findMessage(m.reply_to_id);
      const previewText = original ? (original.body || original.file?.name || original.attachment_name || "Attachment") : "Original message";
      content.push(h("button", { class: "reply-quote", type: "button", onclick: () => jumpToMessage(m.reply_to_id) },
        h("b", {}, original ? `@${original.username}` : "Reply"), h("span", {}, previewText.slice(0, 140))));
    }
    if (m.moderation_label) {
      content.push(h("div", { class: "moderation-note" }, m.moderation_label));
    } else if (m.body) {
      content.push(h("div", { class: "bubble" },
        h("span", { class: "body" }, m.body),
        !m.file && h("time", { class: "message-time", datetime: new Date(m.created_at * 1000).toISOString() }, sentAt)));
    }

    let attachment = null;
    if (m.file?.image) {
      attachment = h("div", { class: "attachment-bubble image-attachment" },
        h("a", { class: "media-open", href: fileUrl, title: `Open ${m.file.name}` },
          h("img", { class: "thumb", loading: "lazy", src: `${fileUrl}?inline=1`, alt: m.file.name,
            onerror: (event) => {
              const bubble = event.currentTarget.closest(".image-attachment");
              const originalName = m.file?.name || m.attachment_name;
              m.file = null;
              m.attachment_deleted = true;
              m.attachment_name = originalName;
              m.attachment_deletion_source = "server_missing";
              m.deleted_by_username = null;
              if (bubble) bubble.replaceWith(deletedAttachmentNote(m));
            } })),
        h("a", { class: "media-download", href: fileUrl, download: m.file.name, title: `Download ${m.file.name}`, "aria-label": `Download ${m.file.name}` }, icon("download")),
        h("div", { class: "media-caption" }, h("span", { class: "media-filename", title: m.file.name }, m.file.name), h("span", { class: "fsize" }, fmtSize(m.file.size))),
        h("time", { class: "media-time", datetime: new Date(m.created_at * 1000).toISOString() }, sentAt));
    } else if (m.file) {
      attachment = h("div", { class: "attachment-bubble file-attachment" },
        h("span", { class: "file-symbol", "aria-hidden": "true" }, icon("file")),
        h("div", { class: "file-info" }, h("span", { class: "fname", title: m.file.name }, m.file.name), h("span", { class: "fsize" }, fmtSize(m.file.size))),
        h("a", { class: "media-download", href: fileUrl, download: m.file.name, title: `Download ${m.file.name}`, "aria-label": `Download ${m.file.name}` }, icon("download")),
        h("time", { class: "media-time", datetime: new Date(m.created_at * 1000).toISOString() }, sentAt));
    } else if (m.attachment_deleted) {
      content.push(deletedAttachmentNote(m));
    }
    if (attachment) content.push(attachment);
    const reactions = renderMessageReactions(m);
    if (reactions) content.push(reactions);
  }

  if (notice) {
    rows.push(h("article", { class: "notice-card", "data-message-id": String(m.id) },
      h("div", { class: "meta" }, h("b", {}, senderName)), ...content));
  } else {
    const cont = prev && prev.user_id === m.user_id && dayKey(prev.created_at) === dayKey(m.created_at)
      && m.created_at - prev.created_at < 300;
    const group = activeGroup();
    const showSenderName = group?.kind !== "dm";
    rows.push(h("div", { class: "msg" + (cont ? " cont" : "") + (m.user_id === state.user.id ? " mine" : "") + (!showSenderName ? " private-message" : ""),
      "data-message-id": String(m.id) },
      avatar(senderName, m.user_id, senderAvatarUrl, senderBio),
      h("div", { class: "msg-content" },
        showSenderName && !cont && h("div", { class: "meta" }, h("b", {}, senderName)),
        ...content)));
  }
  return rows;
}

function renderMessageReactions(m) {
  if (!m.reactions?.length) return null;
  return h("div", { class: "message-reactions" }, ...m.reactions.map((r) => h("button", {
    class: "reaction-pill" + (r.mine ? " mine-reaction" : ""), type: "button", title: `${r.count} reaction(s)`,
    onclick: async () => { try {
      if (r.mine) await api(`/api/messages/${m.id}/reactions?emoji=${encodeURIComponent(r.emoji)}`, { method: "DELETE" });
      else {
        await api(`/api/messages/${m.id}/reactions`, { method: "POST", json: { emoji: r.emoji } });
        rememberEmoji(r.emoji);
      }
      await refreshMessageData(m.group_id);
    } catch (e) { toast(e.message); } },
  }, `${r.emoji} ${r.count}`)));
}

function openImageGallery(messages, startIndex = 0) {
  const dlg = dialog("Shared images", (body, close) => {
    const grid = h("div", { class: "image-gallery-dialog-grid" }, ...messages.map((m) => h("a", {
      href: `/api/files/${m.file.id}?inline=1`, target: "_blank", rel: "noopener", class: "gallery-dialog-image"
      }, h("img", { src: `/api/files/${m.file.id}?inline=1`, alt: m.file.name, onerror: (e) => {
        const link = e.currentTarget.closest("a");
        if (!link) return;
        link.removeAttribute("href");
        link.removeAttribute("target");
        link.replaceChildren(h("span", { class: "gallery-deleted-note" }, "This message is deleted from the server"));
        link.classList.add("gallery-image-deleted");
      } }))));
    body.append(grid, h("div", { class: "dlg-actions" }, h("button", { class: "btn primary", type: "button", onclick: close }, "Close")));
    const target = grid.children[startIndex];
    target?.scrollIntoView({ block: "nearest" });
  });
  dlg.classList.add("image-gallery-dialog");
}

function renderRows() {
  dismissMessageMenu();
  const box = $("#rows"), g = activeGroup();
  if (!box || !g) return;
  const nowSeconds = Math.floor(Date.now() / 1000);
  const all = (state.msgs.get(g.id) || []).filter((m) => !m.expires_at || m.expires_at > nowSeconds);
  const query = state.chatSearch.trim().toLocaleLowerCase();
  const list = query ? all.filter((m) => `${m.body || ""} ${m.display_name || ""} ${m.file?.name || ""}`.toLocaleLowerCase().includes(query)) : all;
  if (!list.length) {
    if (query) { box.replaceChildren(h("div", { class: "empty" }, "No messages match your search.")); return; }
    box.replaceChildren(h("div", { class: "empty" }, g.kind === "announcement" ? "No announcements yet." : "No messages yet. Say hello."));
    return;
  }
  const rendered = [];
  for (let i = 0; i < list.length;) {
    const first = list[i];
    // Consecutive image uploads from one sender are presented as one gallery.
    if (first.file?.image) {
      let end = i + 1;
      while (end < list.length && list[end].user_id === first.user_id && list[end].file?.image &&
             list[end].created_at - list[end - 1].created_at <= 120) end++;
      const batch = list.slice(i, end);
      if (batch.length > 1) {
        const sender = userById(first.user_id);
        const name = sender?.display_name || first.display_name || first.username || "Unknown user";
        const gallery = h("div", { class: `msg gallery-message${first.user_id === state.user.id ? " mine" : ""}`, "data-message-id": String(first.id) },
          avatar(name, first.user_id, sender?.avatar_url || first.avatar_url, sender?.bio || first.bio),
          h("div", { class: "msg-content" },
            g.kind !== "dm" && h("div", { class: "meta" }, h("b", {}, name)),
            h("div", { class: "image-gallery", role: "group", "aria-label": `${batch.length} images` },
              ...batch.slice(0, 4).map((m, index) => h("button", { class: `gallery-tile gallery-tile-${Math.min(batch.length, 4)}${index === 0 && batch.length > 2 ? " gallery-wide" : ""}`, type: "button", "data-message-id": String(m.id), onclick: () => {
                const available = batch.filter((item) => item.file);
                const selected = available.findIndex((item) => item.id === m.id);
                if (available.length) openImageGallery(available, Math.max(0, selected));
              } },
                h("img", { loading: "lazy", src: `/api/files/${m.file.id}?inline=1`, alt: m.file.name, onerror: (e) => {
                  const tile = e.currentTarget.closest(".gallery-tile");
                  if (!tile) return;
                  m.attachment_name = m.file?.name || m.attachment_name;
                  m.attachment_mime = m.attachment_mime || "image/unknown";
                  m.file = null;
                  m.attachment_deleted = true;
                  m.attachment_deletion_source = "server_missing";
                  m.deleted_by_username = null;
                  tile.disabled = true;
                  tile.onclick = null;
                  tile.classList.add("gallery-image-deleted");
                  tile.replaceChildren(h("span", { class: "gallery-deleted-note" }, "This message is deleted from the server"));
                } }),
                index === 3 && batch.length > 4 && h("span", { class: "gallery-more" }, `+${batch.length - 4}`))))));
        rendered.push(gallery);
      } else rendered.push(...messageRows(first, list[i - 1], g.kind === "announcement"));
      i = end;
      continue;
    }
    rendered.push(...messageRows(first, list[i - 1], g.kind === "announcement"));
    i++;
  }
  box.replaceChildren(...rendered);
}

function findMessage(messageId) {
  for (const list of state.msgs.values()) {
    const found = list.find((m) => m.id === Number(messageId));
    if (found) return found;
  }
  return null;
}

async function refreshMessageData(gid) {
  await loadHistory(gid);
  if (state.activeId === gid) renderRows();
}

function jumpToMessage(messageId) {
  const node = $(`[data-message-id="${Number(messageId)}"]`, $("#rows"));
  if (node) {
    node.scrollIntoView({ behavior: "smooth", block: "center" });
    node.classList.add("message-highlight");
    setTimeout(() => node.classList.remove("message-highlight"), 1200);
  }
}

function setReplyTarget(m) {
  if (!$(".composer textarea")) { toast("You can't reply in this read-only conversation."); return; }
  state.replyTo = m;
  const preview = state.replyPreviewElement;
  if (!preview) return;
  preview.hidden = false;
  preview.replaceChildren(
    h("span", {}, h("b", {}, `Replying to @${m.username || "user"}`), h("small", {}, (m.body || m.file?.name || m.attachment_name || "Attachment").slice(0, 100))),
    h("button", { class: "icon-btn", type: "button", title: "Cancel reply", onclick: () => { state.replyTo = null; preview.hidden = true; preview.replaceChildren(); } }, icon("close")));
  $(".composer textarea")?.focus();
}

const EMOJI_DATA = window.XACIONA_EMOJI_DATA || ["👍","❤️","😂","😮","🙏"].map((emoji) => ({ emoji, name: emoji }));

const RECENT_EMOJI_KEY = "xaciona-recent-emojis";
function recentEmojis() {
  try {
    const stored = JSON.parse(localStorage.getItem(RECENT_EMOJI_KEY) || "[]");
    return [...new Set([...stored, "👍","❤️","😂","😮","🙏"])].slice(0, 5);
  } catch { return ["👍","❤️","😂","😮","🙏"]; }
}
function rememberEmoji(emoji) {
  const next = [emoji, ...recentEmojis().filter((x) => x !== emoji)].slice(0, 5);
  try { localStorage.setItem(RECENT_EMOJI_KEY, JSON.stringify(next)); } catch { /* storage can be disabled */ }
}

async function reactToMessage(m, emoji) {
  try {
    await api(`/api/messages/${m.id}/reactions`, { method: "POST", json: { emoji } });
    rememberEmoji(emoji);
    await refreshMessageData(m.group_id);
  } catch (error) { toast(error.message); }
}

function dismissMessageMenu() {
  if (state.contextMenuDismissListener) {
    document.removeEventListener("pointerdown", state.contextMenuDismissListener);
    state.contextMenuDismissListener = null;
  }
  state.contextMenu?.remove();
  state.contextMenu = null;
}

function showEmojiPicker(m) {
  dismissMessageMenu();
  dialog("Choose a reaction", (body, close, dlg) => {
    const search = h("input", { type: "search", class: "emoji-search", placeholder: "Search emojis", "aria-label": "Search emojis" });
    const grid = h("div", { class: "emoji-picker-grid" });
    const draw = () => {
      const query = search.value.trim().toLocaleLowerCase();
      const matching = query ? EMOJI_DATA.filter((item) => item.name.includes(query) || item.emoji.includes(query)) : EMOJI_DATA;
      grid.replaceChildren(...matching.map((item) => h("button", {
        type: "button", class: "emoji-choice", title: item.name, "aria-label": item.name,
        onclick: async () => { close(); await reactToMessage(m, item.emoji); },
      }, item.emoji)));
      if (!matching.length) grid.replaceChildren(h("p", { class: "muted emoji-no-results" }, "No matching emojis."));
    };
    search.addEventListener("input", draw);
    body.append(search, grid);
    draw();
    dlg.classList.add("emoji-picker-dialog");
    search.focus();
  });
}

function groupedImagesFor(m) {
  const items = (state.msgs.get(m.group_id) || []).slice().sort((a, b) => a.id - b.id);
  const index = items.findIndex((x) => x.id === m.id);
  if (index < 0 || !items[index].file?.image) return m.file?.image ? [m] : [];
  let left = index, right = index;
  while (left > 0 && items[left - 1].user_id === m.user_id && items[left - 1].file?.image && items[left].created_at - items[left - 1].created_at <= 120) left--;
  while (right + 1 < items.length && items[right + 1].user_id === m.user_id && items[right + 1].file?.image && items[right + 1].created_at - items[right].created_at <= 120) right++;
  const group = items.slice(left, right + 1);
  return group.length > 1 ? group : [m];
}

function downloadTextMessage(m) {
  const sender = m.display_name || m.username || "XACIONA user";
  const time = new Date(m.created_at * 1000).toLocaleString();
  const contents = `XACIONA message\nFrom: ${sender} (@${m.username || "unknown"})\nDate: ${time}\n\n${m.body || ""}`;
  const url = URL.createObjectURL(new Blob([contents], { type: "text/plain;charset=utf-8" }));
  const a = h("a", { href: url, download: `xaciona-message-${m.id}.txt` });
  document.body.append(a); a.click(); a.remove(); setTimeout(() => URL.revokeObjectURL(url), 1000);
}

async function downloadMessage(m) {
  dismissMessageMenu();
  const images = groupedImagesFor(m);
  if (images.length > 1) {
    const a = h("a", { href: `/api/messages/${m.id}/download`, download: `xaciona-images-${m.id}.zip` });
    document.body.append(a); a.click(); a.remove();
  } else if (m.file) {
    const a = h("a", { href: `/api/files/${m.file.id}`, download: m.file.name });
    document.body.append(a); a.click(); a.remove();
  } else downloadTextMessage(m);
}

function openForwardDialog(m) {
  dismissMessageMenu();
  const available = state.groups.filter((g) => g.can_post);
  if (!available.length) { toast("There isn't a conversation you can forward to."); return; }
  dialog("Forward message", (body, close) => {
    const select = h("select", { class: "forward-target" }, ...available.map((g) => h("option", { value: String(g.id) }, g.title || g.name)));
    body.append(h("p", {}, "Choose a conversation to forward this message to."), select,
      h("div", { class: "dlg-actions" },
        h("button", { class: "btn", type: "button", onclick: close }, "Cancel"),
        h("button", { class: "btn primary", type: "button", onclick: async () => {
          try {
            await api(`/api/groups/${Number(select.value)}/messages/forward`, { method: "POST", json: { message_id: m.id } });
            close(); toast("Message forwarded.");
          } catch (error) { toast(error.message); }
        } }, "Forward")));
  });
}

async function toggleStar(m) {
  dismissMessageMenu();
  try {
    await api(`/api/messages/${m.id}/star`, { method: m.is_starred ? "DELETE" : "POST" });
    m.is_starred = !m.is_starred;
    if (state.activeId === m.group_id) renderRows();
  } catch (error) { toast(error.message); }
}

async function togglePin(m) {
  dismissMessageMenu();
  try {
    await api(`/api/messages/${m.id}/pin`, { method: m.pinned_at ? "DELETE" : "POST" });
    await refreshMessageData(m.group_id);
  } catch (error) { toast(error.message); }
}

async function reportMessage(m) {
  dismissMessageMenu();
  if (!await confirmDialog("Report message", "Report this message to the administrators? Reports are counted across this conversation.", "Report", true)) return;
  try {
    const result = await api(`/api/messages/${m.id}/report`, { method: "POST", json: {} });
    await refreshMessageData(m.group_id);
    toast(result.status === "moderated" ? (result.label || "Message moderated.") : "Your report has been recorded.");
  } catch (error) { toast(error.message); }
}

async function deleteMessage(m) {
  dismissMessageMenu();
  const isOwn = Number(m.user_id) === Number(state.user.id);
  const isAdminActor = Boolean(state.user?.is_admin || activeGroup()?.can_manage);
  if (m.message_deleted || m.moderation_label) return;
  if (!isOwn && !isAdminActor) {
    toast("Only the sender or an administrator can delete this message.");
    return;
  }
  const description = isOwn
    ? "This will remove your message and its media for everyone. A deletion notice will remain in the conversation."
    : "As an administrator, you can remove this member's message for everyone. A deletion notice with your username will remain.";
  if (!await confirmDialog("Delete message", description, "Delete", true)) return;
  try {
    await api(`/api/messages/${m.id}`, { method: "DELETE" });
    await Promise.all([refreshMessageData(m.group_id), refreshGroups()]);
    toast("Message deleted for everyone.");
  } catch (error) { toast(error.message); }
}

async function deleteMessageAttachment(m) {
  dismissMessageMenu();
  if (!await confirmDialog("Delete attachment", `Remove ${m.file?.name || "this attachment"} from the message?`, "Delete", true)) return;
  try {
    await api(`/api/messages/${m.id}/attachment`, { method: "DELETE" });
    await refreshMessageData(m.group_id);
  } catch (error) { toast(error.message); }
}

function showMessageMenu(m, x, y) {
  dismissMessageMenu();
  const unavailable = Boolean(m.message_deleted || m.moderation_label);
  const menu = h("div", { class: "msg-context-menu", role: "menu", "aria-label": "Message actions" });

  if (!unavailable) {
    const quick = h("div", { class: "quick-reactions" }, ...recentEmojis().map((emoji) => h("button", {
      type: "button", class: "quick-emoji", title: `React ${emoji}`, onclick: async () => { dismissMessageMenu(); await reactToMessage(m, emoji); },
    }, emoji)), h("button", { type: "button", class: "quick-emoji more-emoji", title: "More emojis", onclick: () => showEmojiPicker(m) }, "+"));
    menu.append(quick);
  }

  const action = (label, handler, extraClass = "") => menu.append(h("button", {
    type: "button", class: `msg-menu-action${extraClass ? ` ${extraClass}` : ""}`, role: "menuitem", onclick: handler,
  }, label));

  const isOwnMessage = Number(m.user_id) === Number(state.user.id);
  const isAdminActor = Boolean(state.user?.is_admin || activeGroup()?.can_manage);
  const canDeleteMessage = !unavailable && (isOwnMessage || isAdminActor);

  if (!unavailable) {
    action("Reply", () => { dismissMessageMenu(); setReplyTarget(m); });
    action("Forward", () => openForwardDialog(m));
    if (activeGroup()?.can_manage) action(m.pinned_at ? "Unpin message" : "Pin message", () => togglePin(m));
    action(m.is_starred ? "Remove from Starred" : "Star message", () => toggleStar(m));
    action("Report", () => reportMessage(m));
    action("Download", () => downloadMessage(m));
    if (m.file && (isOwnMessage || isAdminActor)) {
      action("Delete attachment", () => deleteMessageAttachment(m));
    }
  }

  // Only the sender or an administrator may delete a message for everyone.
  // There is deliberately no viewer-only "Delete for me" action.
  if (canDeleteMessage) {
    menu.append(h("div", { class: "msg-menu-divider", role: "separator" }));
    action("Delete", () => deleteMessage(m), "danger-action");
  }

  document.body.append(menu);
  state.contextMenu = menu;
  const rect = menu.getBoundingClientRect();
  const viewportHeight = window.visualViewport?.height || window.innerHeight;
  const viewportWidth = window.visualViewport?.width || window.innerWidth;
  const viewportTop = window.visualViewport?.offsetTop || 0;
  menu.style.left = `${Math.max(8, Math.min(x, viewportWidth - rect.width - 8))}px`;
  menu.style.top = `${Math.max(8, Math.min(y, viewportHeight - rect.height - 8)) + viewportTop}px`;
  requestAnimationFrame(() => menu.classList.add("visible"));
  const outside = (event) => {
    if (!menu.contains(event.target)) dismissMessageMenu();
  };
  state.contextMenuDismissListener = outside;
  setTimeout(() => document.addEventListener("pointerdown", outside), 0);
}

async function openStarredItems() {
  try {
    const data = await api("/api/me/starred");
    dialog("Starred items", (body, close) => {
      if (!data.messages.length) { body.append(h("p", { class: "muted" }, "You haven't starred any messages yet.")); return; }
      const list = h("div", { class: "starred-list" });
      for (const item of data.messages) {
        const summary = item.moderation_label || (item.message_deleted ? "Deleted message" : null) || item.body || item.file?.name || item.attachment_name || "Attachment";
        list.append(h("button", { type: "button", class: "starred-item", onclick: async () => {
          close(); await selectGroup(item.group_id);
          await loadHistory(item.group_id, item.id + 1);
          renderRows(); jumpToMessage(item.id);
        } }, h("b", {}, item.group_title || "Conversation"), h("span", {}, `@${item.username} · ${summary.slice(0, 140)}`)));
      }
      body.append(list);
    });
  } catch (error) { toast(error.message); }
}

function scheduleDisappearingRefresh() {
  clearTimeout(state.disappearingRefreshTimer);
  const nowSeconds = Math.floor(Date.now() / 1000);
  const expiries = state.groups.map((g) => g.last_expires_at).filter((t) => t && t > nowSeconds);
  for (const messages of state.msgs.values()) {
    for (const message of messages) if (message.expires_at && message.expires_at > nowSeconds) expiries.push(message.expires_at);
  }
  if (!expiries.length) return;
  const next = Math.min(...expiries);
  state.disappearingRefreshTimer = setTimeout(async () => {
    renderRows();
    try { await refreshGroups(); } catch { /* next normal refresh will update previews */ }
  }, Math.max(50, (next - nowSeconds) * 1000 + 80));
}

function scrollDown(force) {
  const sc = $("#messages");
  if (!sc) return;
  if (force || sc.scrollHeight - sc.scrollTop - sc.clientHeight < 160) sc.scrollTop = sc.scrollHeight;
}

function onIncoming(m) {
  const list = state.msgs.get(m.group_id);
  const g = state.groups.find((x) => x.id === m.group_id);
  if (list) {
    if (list.some((x) => x.id === m.id)) return;
    list.push(m);
  }
  if (g) {
    g.last_message = m.body || (m.file ? "Shared a file" : "");
    g.last_at = m.created_at;
    g.last_user_id = m.user_id;
    g.last_expires_at = m.expires_at || null;
  }
  if (m.group_id === state.activeId && g) {
    renderRows();
    scrollDown(m.user_id === state.user.id);
  } else if (m.user_id !== state.user.id) {
    state.unread.set(m.group_id, (state.unread.get(m.group_id) || 0) + 1);
  }
  renderRail();
  scheduleDisappearingRefresh();
}

/* ---------------------------------------------------------------- members panel */
async function loadMembers(gid) {
  try {
    state.members.set(gid, await api(`/api/groups/${gid}/members`));
    if (gid === state.activeId) { renderSub(); renderMembers(); }
  } catch { /* group may have just been removed */ }
}

function toggleMembers() {
  state.membersOpen = !state.membersOpen;
  renderMembers();
}

function renderMembers() {
  const panel = $("#members"), app = $("#app"), g = activeGroup();
  if (!panel) return;
  const show = state.membersOpen && g && g.kind !== "dm";
  panel.classList.toggle("hidden", !show);
  app.classList.toggle("members-open", !!show);
  if (!show) return;
  const members = state.members.get(g.id) || [];
  const roleLabel = { admin: "Admin", member: "", readonly: "Read only" };
  const rows = members.map((m) => {
    const online = h("span", { class: "dot" + (state.online.has(m.id) ? " on" : ""), title: state.online.has(m.id) ? "Online" : "Offline" });
    if (!g.can_manage) {
      return h("div", { class: "mrow" }, online, h("span", { class: "mname" }, m.display_name), h("span", { class: "role" }, roleLabel[m.role]));
    }
    const sel = h("select", { "aria-label": "Role for " + m.display_name, onchange: () => setRole(g.id, m.id, sel.value) },
      ...["member", "admin", "readonly"].map((r) => h("option", { value: r, selected: r === m.role }, { member: "Member", admin: "Admin", readonly: "Read only" }[r])));
    return h("div", { class: "mrow" }, online, h("span", { class: "mname" }, m.display_name), sel,
      h("button", { class: "btn small danger", title: "Remove " + m.display_name, onclick: () => removeMember(g.id, m.id, m.display_name) }, "Remove"));
  });
  const parts = [h("h3", {}, `Members (${members.length})`, h("button", { class: "btn small", onclick: toggleMembers }, "Close")), ...rows];
  if (g.can_manage) {
    const inGroup = new Set(members.map((m) => m.id));
    const candidates = state.users.filter((u) => !inGroup.has(u.id) && u.is_active !== false);
    if (candidates.length) {
      const who = h("select", { "aria-label": "Person to add" }, ...candidates.map((u) => h("option", { value: u.id }, `${u.display_name} (@${u.username})`)));
      const role = h("select", { "aria-label": "Role" }, h("option", { value: "member" }, "Member"), h("option", { value: "readonly" }, "Read only"), h("option", { value: "admin" }, "Admin"));
      parts.push(h("div", { class: "addmember" }, who, role,
        h("button", { class: "btn primary small", onclick: () => setRole(g.id, Number(who.value), role.value) }, "Add to group")));
    }
  }
  parts.push(h("div", { class: "addmember" }, h("button", { class: "btn small danger", onclick: () => removeMember(g.id, state.user.id, "yourself", true) }, "Leave this group")));
  panel.replaceChildren(...parts);
}

async function setRole(gid, uid, role) {
  try { await api(`/api/groups/${gid}/members/${uid}`, { method: "PUT", json: { role } }); await loadMembers(gid); }
  catch (e) { toast(e.message); loadMembers(gid); }
}
async function removeMember(gid, uid, name, self = false) {
  const accepted = await confirmDialog(self ? "Leave group" : "Remove member",
    self ? "Leave this group? You'll need an admin to add you back." : `Remove ${name} from this group?`,
    self ? "Leave group" : "Remove", true);
  if (!accepted) return;
  try { await api(`/api/groups/${gid}/members/${uid}`, { method: "DELETE" }); if (!self) await loadMembers(gid); }
  catch (e) { toast(e.message); }
}

/* ---------------------------------------------------------------- uploads (8 MB pieces, resumable) */
async function uploadFiles(files, gid) {
  for (const f of files) await uploadFile(f, gid);
}

async function uploadFile(file, gid) {
  const box = $("#uploads");
  const bar = h("progress", { max: "1", value: "0" });
  const stateLabel = h("span", { class: "ustate" }, "Starting");
  const controller = new AbortController();
  let cancelled = false, uploadId = null;
  const cancel = h("button", { class: "btn small", onclick: async () => {
    cancelled = true; controller.abort();
    if (uploadId) { try { await api(`/api/uploads/${uploadId}`, { method: "DELETE" }); } catch { /* ignore */ } }
    row.remove();
  } }, "Cancel");
  const row = h("div", { class: "upload" }, h("span", { class: "uname", title: file.name }, file.name), h("div", {}, bar, stateLabel), cancel);
  if (box) box.append(row);
  try {
    const up = await api("/api/uploads", { method: "POST", json: { group_id: gid, name: file.name, size: file.size }, signal: controller.signal });
    uploadId = up.id;
    let offset = up.received, tries = 0;
    const started = performance.now();
    while (offset < file.size) {
      const end = Math.min(offset + up.chunk_size, file.size);
      try {
        const r = await api(`/api/uploads/${up.id}?offset=${offset}`, { method: "PUT", body: file.slice(offset, end), signal: controller.signal });
        offset = r.received; tries = 0;
        bar.value = offset / file.size;
        const mbs = (offset / 1048576) / Math.max((performance.now() - started) / 1000, 0.1);
        stateLabel.textContent = `${fmtSize(offset)} of ${fmtSize(file.size)} at ${mbs.toFixed(0)} MB/s`;
      } catch (e) {
        if (cancelled) return;
        if (e.status === 409 && e.data) { offset = e.data.received; continue; }   // server says where to resume
        if (++tries > 6 || (e.status && e.status < 500)) throw e;
        stateLabel.textContent = "Connection lost, retrying";
        await sleep(1000 * tries);
        try { offset = (await api(`/api/uploads/${up.id}`)).received; } catch { /* retry loop continues */ }
      }
    }
    await api(`/api/uploads/${up.id}/complete`, { method: "POST" });
    row.remove();
  } catch (e) {
    if (cancelled) return;
    row.classList.add("failed");
    stateLabel.textContent = e.message;
    cancel.textContent = "Dismiss";
    cancel.onclick = () => row.remove();
  }
}

/* ---------------------------------------------------------------- live connection */
function setNet(ok) {
  const n = $("#net");
  if (!n) return;
  n.classList.toggle("offline", !ok);
  n.textContent = ok ? "This network only" : "Reconnecting to the server";
}

function connectSocket() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  state.ws = ws;
  let ping = null;
  ws.onopen = async () => {
    state.retry = 0; setNet(true);
    ping = setInterval(() => ws.readyState === 1 && ws.send('{"type":"ping"}'), 25000);
    if (state.activeId) {                                   // catch up on anything missed while offline
      await loadHistory(state.activeId);
      renderRows(); scrollDown(false);
    }
    refreshGroups().catch(() => {});
  };
  ws.onmessage = (ev) => {
    let msg; try { msg = JSON.parse(ev.data); } catch { return; }
    if (msg.type === "message") onIncoming(msg.message);
    else if (msg.type === "message_refresh") {
      if (msg.group_id === state.activeId) refreshMessageData(msg.group_id).catch(() => {});
    }
    else if (msg.type === "error") toast(msg.message);
    else if (msg.type === "presence") { state.online = new Set(msg.online.filter((id) => userById(id)?.can_see_activity)); renderRail(); renderSub(); renderMembers(); }
    else if (msg.type === "groups_changed") refreshGroups().then(() => { if (!activeGroup()) { renderConvo(); } else renderMembers(); });
    else if (msg.type === "members_changed") { if (msg.group_id === state.activeId) loadMembers(msg.group_id); }
    else if (msg.type === "join_request" && state.user?.is_admin) {
      state.seenJoinRequestIds.delete(msg.request.id);
      queueJoinNotification(msg.request);
      syncAdminJoinRequests(false).catch(() => {});
    }
    else if (msg.type === "join_requests_changed" && state.user?.is_admin) {
      syncAdminJoinRequests(false).catch(() => {});
    }
    else if (msg.type === "users_changed") {
      clearAvatarImageCache();
      Promise.all([refreshUsers(), refreshGroups()]).then(() => {
        if (state.view === "settings") { renderRail(); renderSettingsMain(); }
        else if (activeGroup()) {
          const sc = $("#messages")?.scrollTop || 0;
          renderConvo(); renderRows();
          if ($("#messages")) $("#messages").scrollTop = sc;
        }
        renderMembers();
      });
    }
  };
  ws.onclose = async () => {
    clearInterval(ping);
    if (state.closing || state.ws !== ws || !state.user) return;
    setNet(false);
    try { await api("/api/me", { quiet401: true }); }       // still signed in? then it's just the network
    catch (e) { if (e.status === 401) { signedOut(); return; } }
    state.retry++;
    setTimeout(() => { if (!state.closing && state.user) connectSocket(); }, Math.min(1000 * state.retry, 10000));
  };
}

/* ---------------------------------------------------------------- dialogs: chats, groups, admin */
function openNewChat() {
  dialog("Start a chat", (body, close) => {
    const filter = h("input", { type: "text", placeholder: "Search by name", "aria-label": "Search people" });
    const list = h("div");
    const draw = () => {
      const q = filter.value.trim().toLowerCase();
      const people = state.users.filter((u) => u.id !== state.user.id && u.is_active !== false
        && (u.display_name + " " + u.username).toLowerCase().includes(q));
      list.replaceChildren(...(people.length ? people.map((u) => h("div", { class: "row" },
        avatar(u.display_name, u.id, u.avatar_url, u.bio),
        h("span", { class: "grow user-choice-copy" },
          h("span", { class: "user-choice-name" }, u.display_name, " ", h("span", { class: "muted" }, "@" + u.username)),
          u.bio && h("span", { class: "user-choice-bio" }, u.bio)),
        h("span", { class: "dot" + (state.online.has(u.id) ? " on" : "") }),
        h("button", { class: "btn small primary", onclick: async () => {
          try { const g = await api("/api/dm", { method: "POST", json: { user_id: u.id } }); close(); await refreshGroups(); selectGroup(g.id); }
          catch (e) { toast(e.message); }
        } }, "Chat")))
        : [h("p", { class: "muted" }, "No one matches that search.")]));
    };
    filter.addEventListener("input", draw);
    body.append(h("label", { class: "field" }, h("span", {}, "Who do you want to talk to?"), filter), list);
    draw(); setTimeout(() => filter.focus(), 0);
  });
}

function openNewGroup() {
  dialog("New group", (body, close) => {
    const err = h("p", { class: "error", role: "alert" });
    const name = h("input", { type: "text", required: true, maxlength: "60" });
    const kind = (value, title, text, checked) => h("label", {}, h("input", { type: "radio", name: "kind", value, checked }), h("span", {}, h("b", {}, title), h("br"), h("span", { class: "muted" }, text)));
    const picks = state.users.filter((u) => u.id !== state.user.id && u.is_active !== false).map((u) =>
      h("label", {}, h("input", { type: "checkbox", value: u.username }), `${u.display_name} (@${u.username})`));
    const form = h("form", { onsubmit: async (e) => {
      e.preventDefault(); err.textContent = "";
      try {
        const g = await apiWithStepUp("/api/groups", { method: "POST", json: {
          name: name.value, kind: form.elements.kind.value,
          members: [...form.querySelectorAll(".checklist input:checked")].map((i) => i.value) } },
          "admin.group.create", `Create the server group "${name.value.trim()}".`);
        if (!g) return;
        close(); await refreshGroups(); selectGroup(g.id);
      } catch (ex) { err.textContent = ex.message; }
    } },
    h("label", { class: "field" }, h("span", {}, "Group name"), name),
    h("div", { class: "choices" },
      kind("chat", "Chat group", "Everyone in the group can post.", true),
      kind("announcement", "Announcement channel", "Only group admins can post. Everyone else reads.", false)),
    h("div", { class: "field" }, h("span", {}, "Who's in it? (You can add people later.)"),
      h("div", { class: "checklist" }, picks.length ? picks : h("p", { class: "muted" }, "Add people first, then add them here."))),
    err, h("div", { class: "dlg-actions" }, h("button", { class: "btn", type: "button", onclick: close }, "Cancel"), h("button", { class: "btn primary", type: "submit" }, "Create group")));
    body.append(form); setTimeout(() => name.focus(), 0);
  });
}

function openPassword() {
  dialog("Change password", (body, close) => {
    const err = h("p", { class: "error", role: "alert" });
    const nw = h("input", { type: "password", autocomplete: "new-password", required: true, minlength: "8" });
    const again = h("input", { type: "password", autocomplete: "new-password", required: true, minlength: "8" });
    body.append(h("form", { onsubmit: async (event) => {
      event.preventDefault(); err.textContent = "";
      if (nw.value !== again.value) { err.textContent = "The new passwords don't match."; return; }
      try {
        const result = await apiWithStepUp("/api/me/password", { method: "POST", json: { new_password: nw.value } },
          "account.password.change", "Change your password and sign out your other active devices.");
        if (!result) return;
        close(); state.ws?.close(1000, "Session credentials refreshed");
        toast("Password changed. Other devices were signed out.");
      } catch (ex) { err.textContent = ex.message; }
    } },
      h("p", { class: "muted" }, "Changing your password will rotate this session and sign out every other device."),
      h("label", { class: "field" }, h("span", {}, "New password (8 characters or more)"), nw),
      h("label", { class: "field" }, h("span", {}, "New password again"), again),
      err, h("div", { class: "dlg-actions" }, h("button", { class: "btn", type: "button", onclick: close }, "Cancel"), h("button", { class: "btn primary", type: "submit" }, "Change password"))));
    nw.focus();
  });
}

async function logoutCurrentUser() {
  try { await api("/api/logout", { method: "POST" }); } catch { /* session may already be invalid */ }
  await signedOut();
}

function openDeleteAccount() {
  dialog("Delete account", (body, close) => {
    const warning = h("p", { class: "account-warning" },
      "This will sign you out and remove your profile details and account access. Historical chat messages remain in conversations as messages from Deleted User.");
    const confirmation = h("input", { type: "text", required: true, autocomplete: "off", autocapitalize: "characters", spellcheck: "false", placeholder: "Type DELETE" });
    const error = h("p", { class: "error", role: "alert", "aria-live": "polite" });
    const submit = h("button", { class: "btn danger-btn", type: "submit", disabled: true }, "CONFIRM");
    const validate = () => { submit.disabled = confirmation.value !== "DELETE"; };
    confirmation.addEventListener("input", validate);
    body.append(h("form", { onsubmit: async (event) => {
      event.preventDefault(); error.textContent = "";
      if (confirmation.value !== "DELETE") { error.textContent = 'Type "DELETE" exactly to continue.'; return; }
      submit.disabled = true;
      try {
        const result = await apiWithStepUp("/api/me/delete", { method: "POST", json: { confirmation: confirmation.value } },
          "account.delete", "Permanently delete your XACIONA account and sign out.");
        if (!result) { validate(); return; }
        close(); await signedOut();
      } catch (ex) { error.textContent = ex.message; validate(); }
    } }, warning,
    h("label", { class: "field" }, h("span", {}, 'Type "DELETE" to confirm'), confirmation),
    h("p", { class: "muted" }, "You will be asked to verify your current password and authenticator code if 2FA is enabled."),
    error, h("div", { class: "dlg-actions" }, h("button", { class: "btn", type: "button", onclick: close }, "Cancel"), submit)));
    confirmation.focus();
  });
}


function openAdmin() {
  dialog("People and groups", (body) => {
    const render = async () => {
      let users, groups;
      try { [users, groups] = await Promise.all([api("/api/users"), api("/api/admin/groups")]); } catch (e) { toast(e.message); return; }
      state.users = users;
      const patch = async (u, json, okText) => {
        try {
          const result = await apiWithStepUp(`/api/admin/users/${u.id}`, { method: "PATCH", json },
            `admin.account.update:${u.id}`, `Update the account settings for @${u.username}.`);
          if (!result) return;
          if (okText) toast(okText); await render();
        } catch (e) { toast(e.message); }
      };
      const err = h("p", { class: "error", role: "alert" });
      const un = h("input", { type: "text", required: true, autocapitalize: "off", spellcheck: "false" });
      const dn = h("input", { type: "text" });
      const pw = h("input", { type: "password", required: true, autocomplete: "new-password" });
      const add = h("form", { onsubmit: async (e) => {
        e.preventDefault(); err.textContent = "";
        try {
          const result = await apiWithStepUp("/api/admin/users", { method: "POST", json: { username: un.value, display_name: dn.value, password: pw.value, is_admin: false } },
            "admin.account.create", `Create the member account @${un.value.trim()}.`);
          if (!result) return;
          toast("Person added as a member. They must enable 2FA before you can promote them to administrator."); await render();
        } catch (ex) { err.textContent = ex.message; }
      } },
      h("label", { class: "field" }, h("span", {}, "Username"), un),
      h("label", { class: "field" }, h("span", {}, "Name shown in chat"), dn),
      h("label", { class: "field" }, h("span", {}, "Temporary password (8 characters or more)"), pw),
      h("p", { class: "muted" }, "New accounts are created as members. Enable authenticator 2FA on an account before promoting it to global administrator."),
      err, h("button", { class: "btn primary", type: "submit" }, "Add person"));

      const people = users.map((u) => h("div", { class: "row" },
        h("span", { class: "grow" }, u.display_name, " ", h("span", { class: "muted" }, "@" + u.username), " ",
          u.is_admin && h("span", { class: "tag" }, "Admin"),
          u.two_factor_enabled && h("span", { class: "tag" }, "2FA enabled"),
          u.is_active === false && h("span", { class: "tag warn" }, "Deactivated")),
        h("button", { class: "btn small", onclick: async () => {
          const pwd = await askText("Reset password for " + u.display_name, "New temporary password", { password: true, confirmLabel: "Reset password" });
          if (pwd) patch(u, { password: pwd }, "Password reset. They've been signed out.");
        } }, "Reset password"),
        u.id !== state.user.id && h("button", { class: "btn small", disabled: !u.is_admin && !u.two_factor_enabled, title: !u.is_admin && !u.two_factor_enabled ? "This member must enable 2FA first" : "Change administrator role", onclick: () => patch(u, { is_admin: !u.is_admin }) }, u.is_admin ? "Remove admin" : (u.two_factor_enabled ? "Make admin" : "Enable 2FA first")),
        u.id !== state.user.id && h("button", { class: "btn small danger", onclick: () => patch(u, { is_active: u.is_active === false }) }, u.is_active === false ? "Reactivate" : "Deactivate")));

      const groupRows = groups.map((g) => h("div", { class: "row" },
        h("span", { class: "grow" }, g.name, " ", h("span", { class: "muted" }, `${g.members} members`), " ", g.kind === "announcement" && h("span", { class: "tag warn" }, "Announcements")),
        g.name !== "General" && h("button", { class: "btn small danger", onclick: async () => {
          if (!await confirmDialog("Delete group", `Delete "${g.name}" with all its messages and files? This can't be undone.`, "Delete group", true)) return;
          try {
            const result = await apiWithStepUp(`/api/groups/${g.id}`, { method: "DELETE" },
              `admin.group.delete:${g.id}`, `Delete the server group "${g.name}" and its messages and files.`);
            if (!result) return;
            await refreshGroups(); renderConvo(); await render();
          } catch (e) { toast(e.message); }
        } }, "Delete")));

      body.replaceChildren(h("h3", {}, "Add a person"), add, h("h3", {}, "People"), ...people, h("h3", {}, "Groups"), ...groupRows);
    };
    render();
  });
}

boot();

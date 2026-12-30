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
  const appendChild = (kid) => {
    if (kid == null || typeof kid === "boolean") return;
    if (Array.isArray(kid)) {
      kid.forEach(appendChild);
      return;
    }
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  };
  kids.forEach(appendChild);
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
    poll: "M4 20V4M4 20h17M8 16v-4M12 16V7M16 16V10M20 16V5",
    download: "M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3",
    star: "m12 3 2.8 5.7 6.2.9-4.5 4.4 1.1 6.2L12 17.3l-5.6 2.9 1.1-6.2L3 9.6l6.2-.9Z",
    eye: "M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7-10-7-10-7ZM12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6Z",
    messages: "M4 5.5A2.5 2.5 0 0 1 6.5 3h11A2.5 2.5 0 0 1 20 5.5v8a2.5 2.5 0 0 1-2.5 2.5H10l-5 4v-4.2A2.5 2.5 0 0 1 4 13.5zM8 8h8M8 11.5h5",
    phone: "M7 3h3l1.2 4-2 1.4a15 15 0 0 0 6.4 6.4l1.4-2 4 1.2v3a2 2 0 0 1-2.2 2A16.8 16.8 0 0 1 5 5.2 2 2 0 0 1 7 3Z",
    community: "M16 21v-1.5a3.5 3.5 0 0 0-3.5-3.5h-5A3.5 3.5 0 0 0 4 19.5V21M10 12a4 4 0 1 0 0-8 4 4 0 0 0 0 8ZM17 8a3 3 0 1 1 0 6M18 16h1a3 3 0 0 1 3 3v2",
    archive: "M3 5h18v4H3zM5 9v11h14V9M10 13h4",
    media: "M3 4h18v16H3zM7.5 9a1.5 1.5 0 1 0 0-3 1.5 1.5 0 0 0 0 3ZM21 15l-5-5L5 20",
    link: "M10 13a5 5 0 0 0 7.1 0l3-3A5 5 0 0 0 13 2.9l-1.7 1.7M14 11a5 5 0 0 0-7.1 0l-3 3A5 5 0 0 0 11 21.1l1.7-1.7",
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
  user: null, groups: [], archivedGroups: [], archiveView: false, activeId: null, users: [],
  msgs: new Map(), hasMore: new Map(), members: new Map(), memberEvents: new Map(),
  online: new Set(), unread: new Map(), ws: null, membersOpen: false,
  railFilter: "all", railSearch: "",
  chatSearch: "",
  retry: 0, closing: false,
  themeMode: document.documentElement.dataset.theme || "system",
  attachmentMenu: null, attachmentButton: null,
  view: "chat", workspaceSection: "chats", mediaTab: "media", mediaRequestId: 0, mediaPages: {},
  settingsSection: "profile", settingsData: null, settingsAccordion: null,
  blockDrawerOpen: false,
  adminRequests: [], joinNotificationQueue: [], joinNoticeTimer: null, joinNoticeActive: false,
  seenJoinRequestIds: new Set(),
  serverMonitorTimer: null, serverUsersTimer: null, serverSecurityTimer: null, adminAccountsTimer: null,
  serverHistory: { cpu: [], ram: [], gpu: [], network: [] },
  replyTo: null, replyPreviewElement: null, contextMenu: null, contextMenuDismissListener: null, touchMenuTimer: null,
  chatLongPressTriggered: false, touchMenuOrigin: null,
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

function readCookie(name) {
  const prefix = `${name}=`;
  const item = document.cookie.split(";").map((part) => part.trim()).find((part) => part.startsWith(prefix));
  if (!item) return "";
  const raw = item.slice(prefix.length);
  try { return decodeURIComponent(raw); } catch { return raw; }
}

let csrfBootstrapPromise = null;
async function ensureCsrfSession() {
  if (csrfBootstrapPromise) return csrfBootstrapPromise;
  csrfBootstrapPromise = (async () => {
    const response = await fetch("/api/me/security/csrf", {
      method: "GET", credentials: "same-origin", cache: "no-store",
      headers: { "Accept": "application/json" },
    });
    let data = null;
    try { data = await response.json(); } catch { /* no body */ }
    if (!response.ok || !readCookie("oc_csrf")) {
      const message = data?.detail || "Could not initialize this session's security token. Sign in again.";
      throw Object.assign(new Error(message), { status: response.status, data });
    }
    return true;
  })().finally(() => { csrfBootstrapPromise = null; });
  return csrfBootstrapPromise;
}

async function api(path, opts = {}) {
  const method = String(opts.method || "GET").toUpperCase();
  const init = { method, headers: { ...(opts.headers || {}) }, credentials: "same-origin", signal: opts.signal };
  if (opts.json !== undefined) {
    init.body = JSON.stringify(opts.json);
    init.headers["Content-Type"] = "application/json";
  } else if (opts.body !== undefined) {
    init.body = opts.body;
  }
  const sameOriginApi = typeof path === "string" && path.startsWith("/api/");
  if (sameOriginApi && !["GET", "HEAD", "OPTIONS"].includes(method)) {
    let csrf = readCookie("oc_csrf");
    if (!csrf && state.user && path !== "/api/setup") {
      await ensureCsrfSession();
      csrf = readCookie("oc_csrf");
    }
    if (csrf && !Object.keys(init.headers).some((key) => key.toLowerCase() === "x-xaciona-csrf")) {
      init.headers["X-Xaciona-CSRF"] = csrf;
    }
  }
  const res = await fetch(path, init);
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (!res.ok) {
    if (res.status === 401 && state.user && !opts.quiet401) signedOut();
    if (res.status === 403 && data?.code === "CSRF_TOKEN_INVALID" && state.user) signedOut();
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
  const requireRecoveryAndCode = options.requireRecoveryAndCode === true;
  return new Promise((resolve) => {
    let settled = false;
    const finish = (value) => { if (settled) return; settled = true; resolve(value); };
    const dlg = dialog("Confirm your identity", (body, close, dialogEl) => {
      const password = h("input", { type: "password", required: true, autocomplete: "current-password", maxlength: "256" });
      const factor = state.user?.two_factor_enabled
        ? h("input", { type: "text", required: true, inputmode: "numeric", maxlength: "6", minlength: "6", autocomplete: "one-time-code", autocapitalize: "characters", spellcheck: "false", placeholder: "6-digit authenticator code" })
        : null;
      const recoveryFactor = requireRecoveryAndCode
        ? h("input", { type: "text", required: true, maxlength: "64", autocomplete: "off", autocapitalize: "characters", spellcheck: "false", placeholder: "XXXXXXXX-XXXXXXXX-XXXXXXXX-XXXXXXXX" })
        : null;
      const error = h("p", { class: "error", role: "alert", "aria-live": "polite" });
      const submit = h("button", { class: "btn primary", type: "submit" }, "Verify and continue");
      const form = h("form", { onsubmit: async (event) => {
        event.preventDefault(); error.textContent = ""; submit.disabled = true;
        const payload = { password: password.value, action_scope: actionScope };
        if (requireRecoveryAndCode) {
          const enteredCode = factor?.value.trim() || "";
          const enteredRecovery = recoveryFactor.value.trim();
          if (!/^\d{6}$/.test(enteredCode)) {
            error.textContent = "Enter a current six-digit authenticator code.";
            submit.disabled = false; factor?.focus(); return;
          }
          if (!/^(?:[A-Fa-f0-9]{32}|[A-Fa-f0-9]{8}(?:-[A-Fa-f0-9]{8}){3})$/.test(enteredRecovery)) {
            error.textContent = "Enter one unused 32-character recovery code.";
            submit.disabled = false; recoveryFactor.focus(); return;
          }
          payload.code = enteredCode;
          payload.recovery_code = enteredRecovery;
        } else if (factor) {
          const entered = factor.value.trim();
          if (/^\d{6}$/.test(entered)) payload.code = entered;
          else if (allowRecovery) payload.recovery_code = entered;
          else { error.textContent = "Enter a current six-digit authenticator code."; submit.disabled = false; factor.focus(); return; }
        }
        try {
          const result = await api("/api/me/security/verify", { method: "POST", json: payload });
          finish(result.grant);
          close();
        } catch (ex) { error.textContent = ex.message; submit.disabled = false; if (requireRecoveryAndCode) recoveryFactor.focus(); else if (factor) factor.select(); }
      } },
        h("p", { class: "muted step-up-description" }, description),
        h("label", { class: "field" }, h("span", {}, "Current password"), password),
        factor && h("label", { class: "field" }, h("span", {}, "Current authenticator code"), factor),
        recoveryFactor && h("label", { class: "field" }, h("span", {}, "One unused recovery code"), recoveryFactor),
        requireRecoveryAndCode && h("p", { class: "muted step-up-note" }, "Account deletion requires your current authenticator code and consumes one of your unused recovery codes."),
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
// Swap counters can be unavailable while the remaining system metrics are live.
function formatServerSwap(monitor) {
  if (monitor.swap_available === false || !Number.isFinite(monitor.swap_used_bytes) ||
      !Number.isFinite(monitor.swap_total_bytes) || !Number.isFinite(monitor.swap_percent)) {
    return "Process RAM · Swap unavailable";
  }
  return `Process RAM · Swap ${fmtSize(monitor.swap_used_bytes)} of ${fmtSize(monitor.swap_total_bytes)} (${monitor.swap_percent.toFixed(1)}%)`;
}

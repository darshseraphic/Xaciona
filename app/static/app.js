"use strict";
/* Xaciona browser app. All user text is inserted with textContent (never innerHTML). */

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
    bell: "M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9ZM10 21h4",
    more: "M5 12h.01M12 12h.01M19 12h.01",
    plus: "M12 5v14M5 12h14",
    edit: "M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L8 18l-4 1 1-4Z",
    clip: "m21.4 11.1-8.5 8.5a6 6 0 0 1-8.5-8.5l9.2-9.2a4 4 0 0 1 5.7 5.7l-9.2 9.2a2 2 0 0 1-2.8-2.8l8.5-8.5",
    send: "m22 2-7 20-4-9-9-4 20-7ZM22 2 11 13",
    users: "M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8ZM22 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75",
    back: "m15 18-6-6 6-6M9 12h12",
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
  if (notify) toast(`${THEME_META[mode].label} enabled`);
}

function cycleThemeMode() {
  const current = THEME_MODES.indexOf(state.themeMode);
  setThemeMode(THEME_MODES[(current + 1) % THEME_MODES.length], true);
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
  const init = { method: opts.method || "GET", headers: {}, credentials: "same-origin", signal: opts.signal };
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

function toast(text) {
  const t = $("#toast");
  t.textContent = text;
  t.classList.add("show");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.remove("show"), 3500);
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
function avatar(name, id) {
  const initials = name.trim().split(/\s+/).slice(0, 2).map((w) => w[0] || "").join("").toUpperCase() || "?";
  const a = h("span", { class: "avatar", "aria-hidden": "true" }, initials);
  a.style.setProperty("--avatar-tone", `${91 - (Math.abs(Number(id) || 0) % 4) * 5}%`);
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
  document.title = "Log into Xaciona";
  let mode = "login";
  const card = h("section", { class: "auth-card" });
  const render = () => {
    const signup = mode === "signup";
    const err = h("p", { class: "error", role: "alert" });
    const username = h("input", { type: "text", autocomplete: "username", required: true, autocapitalize: "off", spellcheck: "false", minlength: "3", maxlength: "32" });
    const password = h("input", { type: "password", autocomplete: signup ? "new-password" : "current-password", required: true });
    const confirm = signup ? h("input", { type: "password", autocomplete: "new-password", required: true }) : null;
    const submit = h("button", { class: "btn primary", type: "submit" }, signup ? "Sign up" : "Login");
    const form = h("form", { onsubmit: async (e) => {
      e.preventDefault(); err.textContent = ""; submit.disabled = true;
      try {
        state.user = await api(signup ? "/api/signup" : "/api/login", {
          method: "POST", quiet401: true,
          json: signup
            ? { username: username.value, password: password.value, confirm_password: confirm.value }
            : { username: username.value, password: password.value },
        });
        await startApp();
      } catch (ex) { err.textContent = ex.message; submit.disabled = false; }
    } },
      h("label", { class: "field" }, h("span", {}, "Username"), username),
      h("label", { class: "field" }, h("span", {}, signup ? "Set Password" : "Password"), password),
      signup && h("label", { class: "field password-field" }, h("span", {}, "Confirm Password"),
        h("span", { class: "password-control" }, confirm,
          h("button", { class: "icon-btn password-eye", type: "button", title: "Show password", "aria-label": "Show password", onclick: (e) => {
            const visible = confirm.type === "password"; confirm.type = visible ? "text" : "password";
            e.currentTarget.setAttribute("aria-label", visible ? "Hide password" : "Show password");
            e.currentTarget.title = visible ? "Hide password" : "Show password";
          } }, icon("eye")))),
      err, submit);
    card.replaceChildren(
      h("h1", { class: "auth-title" }, "Log into Xaciona"),
      form,
      h("div", { class: "auth-switch" },
        h("span", {}, signup ? "Already have an account?" : "New Here?"),
        h("button", { class: "auth-link", type: "button", onclick: () => { mode = signup ? "login" : "signup"; render(); } }, signup ? "Login" : "Sign up")));
  };
  render();
  $("#root").replaceChildren(h("main", { class: "auth" }, card));
  card.querySelector("input")?.focus();
}

async function signedOut() {
  state.closing = true;
  if (state.ws) { try { state.ws.close(); } catch { /* already closed */ } }
  Object.assign(state, { user: null, groups: [], activeId: null, users: [], membersOpen: false });
  state.msgs.clear(); state.hasMore.clear(); state.members.clear(); state.unread.clear(); state.online = new Set();
  document.title = "Xaciona";
  try { await api("/api/setup-status"); } catch { /* show sign-in regardless */ }
  renderAuth();
}

/* ---------------------------------------------------------------- app shell */
async function startApp() {
  state.closing = false;
  buildShell();
  await Promise.all([refreshGroups(), refreshUsers()]);
  connectSocket();
  const first = [...state.groups].sort((a, b) => (b.last_at || 0) - (a.last_at || 0))[0]
    || state.groups.find((g) => g.kind === "chat") || state.groups[0];
  if (first) await selectGroup(first.id, { openPane: false });
  else renderConvo();
}

function buildShell() {
  const root = h("div", { class: "app", id: "app" },
    h("aside", { class: "rail" },
      h("header", { class: "rail-head" },
        h("div", { class: "brand-row" },
          h("div", { class: "brand-lockup" }, h("span", { class: "brand-mark" }, "Z"),
            h("div", { class: "brand-copy" }, h("strong", { class: "brand" }, "Xaciona"), h("span", {}, "Private workspace"))),
          h("div", { class: "brand-actions" },
            h("button", { class: "icon-btn theme-toggle", id: "theme-toggle", type: "button", title: "System theme — click to change", "aria-label": "System theme. Click to change theme", onclick: cycleThemeMode }, icon(THEME_META[state.themeMode].icon)),
            h("button", { class: "icon-btn new-chat-icon", type: "button", title: "Start a new chat", "aria-label": "Start a new chat", onclick: openNewChat }, icon("edit")))),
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
    u.is_admin && h("button", { class: "btn small", onclick: openAdmin }, "People and groups"),
    h("button", { class: "btn small", onclick: openPassword }, "Password"),
    h("button", { class: "btn small", onclick: async () => { try { await api("/api/logout", { method: "POST" }); } catch { /* ignore */ } signedOut(); } }, "Sign out"));
  $("#railfoot").replaceChildren(
    h("div", { class: "me" }, avatar(u.display_name, u.id),
      h("div", { class: "who" }, h("b", {}, u.display_name), h("span", {}, u.is_admin ? "Administrator" : "@" + u.username)),
      h("span", { class: "account-status", title: "Signed in" })),
    h("button", { class: "btn primary start-chat", onclick: openNewChat }, icon("edit"), "Start a new chat"),
    actions);
}

async function refreshGroups() {
  state.groups = await api("/api/groups");
  if (state.activeId && !activeGroup()) state.activeId = null;
  renderRail();
}
async function refreshUsers() { state.users = await api("/api/users"); }

function renderRail() {
  const list = $("#grouplist");
  if (!list) return;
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
    h("span", { class: "gitem-avatar" }, avatar(g.title, g.id),
      online && h("i", { class: "presence-dot", title: "Online" })),
    h("span", { class: "gitem-copy" },
      h("span", { class: "gitem-top" }, h("span", { class: "name" }, g.title), h("time", { class: "stamp" }, fmtListTime(g.last_at))),
      h("span", { class: "preview" }, preview)),
    unread > 0 && h("span", { class: "badge" }, unread > 99 ? "99+" : unread));
  });
  list.replaceChildren(...(nodes.length ? nodes : [h("div", { class: "list-empty" }, query ? "No chats match your search." : "Nothing here yet. Start a new chat.")]));
  const total = [...state.unread.values()].reduce((a, b) => a + b, 0);
  document.title = (total ? `(${total}) ` : "") + "Xaciona";
}

async function selectGroup(id, { openPane = true } = {}) {
  state.activeId = id;
  state.chatSearch = "";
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
  const head = h("header", { class: "convo-head" + (isNotice ? " notice-head" : "") },
    h("button", { class: "icon-btn back", type: "button", title: "Back to chats", "aria-label": "Back to chats", onclick: () => $("#app").classList.remove("chat-open") }, icon("back")),
    h("div", { class: "head-avatar" }, avatar(g.title, g.id), g.kind === "dm" && h("i", { class: "presence-dot" + (state.online.has(g.other_id) ? " online" : ""), title: state.online.has(g.other_id) ? "Online" : "Offline" })),
    h("div", { class: "titles" }, h("h2", {}, g.title), h("div", { class: "sub", id: "sub" })),
    h("div", { class: "head-tools" }, searchInput, searchButton,
      g.kind !== "dm" && h("button", { class: "icon-btn", id: "membersbtn", type: "button", title: "View members", "aria-label": "View members", onclick: toggleMembers }, icon("users"))));

  const messages = h("div", { class: "messages", id: "messages" },
    h("div", { class: "older", id: "older" }), h("div", { id: "rows" }));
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
      state.ws.send(JSON.stringify({ type: "send", group_id: g.id, body: text }));
      ta.value = ""; ta.style.height = "auto";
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
    parts.push(h("form", { class: "composer", onsubmit: (e) => { e.preventDefault(); closeAttachmentMenu(); send(); } },
      attachWrap, ta,
      h("button", { class: "send-btn", type: "submit", title: "Send message", "aria-label": "Send message" }, icon("send"))));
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

async function loadHistory(gid, before) {
  try {
    const q = before ? `?before=${before}&limit=50` : "?limit=50";
    const data = await api(`/api/groups/${gid}/messages${q}`);
    const existing = state.msgs.get(gid) || [];
    const merged = before ? [...data.messages, ...existing] : mergeById(existing, data.messages);
    state.msgs.set(gid, merged);
    if (before || !state.hasMore.has(gid)) state.hasMore.set(gid, data.has_more);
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

function messageRows(m, prev, notice) {
  const rows = [];
  if (!prev || dayKey(prev.created_at) !== dayKey(m.created_at)) {
    rows.push(h("div", { class: "day" }, h("span", {}, dayLabel(m.created_at))));
  }

  const sentAt = fmtTime(m.created_at);
  const fileUrl = m.file ? `/api/files/${m.file.id}` : null;
  let attachment = null;
  if (m.file?.image) {
    attachment = h("div", { class: "attachment-bubble image-attachment" },
      h("a", { class: "media-open", href: fileUrl, title: `Open ${m.file.name}` },
        h("img", { class: "thumb", loading: "lazy", src: `${fileUrl}?inline=1`, alt: m.file.name })),
      h("a", {
        class: "media-download", href: fileUrl, download: m.file.name,
        title: `Download ${m.file.name}`, "aria-label": `Download ${m.file.name}`,
      }, icon("download")),
      h("div", { class: "media-caption" },
        h("span", { class: "media-filename", title: m.file.name }, m.file.name),
        h("span", { class: "fsize" }, fmtSize(m.file.size))),
      h("time", { class: "media-time", datetime: new Date(m.created_at * 1000).toISOString() }, sentAt));
  } else if (m.file) {
    attachment = h("div", { class: "attachment-bubble file-attachment" },
      h("span", { class: "file-symbol", "aria-hidden": "true" }, icon("file")),
      h("div", { class: "file-info" },
        h("span", { class: "fname", title: m.file.name }, m.file.name),
        h("span", { class: "fsize" }, fmtSize(m.file.size))),
      h("a", {
        class: "media-download", href: fileUrl, download: m.file.name,
        title: `Download ${m.file.name}`, "aria-label": `Download ${m.file.name}`,
      }, icon("download")),
      h("time", { class: "media-time", datetime: new Date(m.created_at * 1000).toISOString() }, sentAt));
  }

  const content = [];
  if (m.body) {
    content.push(h("div", { class: "bubble" },
      h("span", { class: "body" }, m.body),
      !m.file && h("time", { class: "message-time", datetime: new Date(m.created_at * 1000).toISOString() }, sentAt)));
  }
  if (attachment) content.push(attachment);

  if (notice) {
    rows.push(h("article", { class: "notice-card" },
      h("div", { class: "meta" }, h("b", {}, m.display_name)),
      ...content));
  } else {
    const cont = prev && prev.user_id === m.user_id && dayKey(prev.created_at) === dayKey(m.created_at)
      && m.created_at - prev.created_at < 300;
    rows.push(h("div", { class: "msg" + (cont ? " cont" : "") + (m.user_id === state.user.id ? " mine" : "") },
      avatar(m.display_name, m.user_id),
      h("div", { class: "msg-content" },
        h("div", { class: "meta" }, h("b", {}, m.display_name)),
        ...content)));
  }
  return rows;
}

function renderRows() {
  const box = $("#rows"), g = activeGroup();
  if (!box || !g) return;
  const all = state.msgs.get(g.id) || [];
  const query = state.chatSearch.trim().toLocaleLowerCase();
  const list = query ? all.filter((m) => `${m.body || ""} ${m.display_name || ""} ${m.file?.name || ""}`.toLocaleLowerCase().includes(query)) : all;
  if (!list.length) {
    if (query) { box.replaceChildren(h("div", { class: "empty" }, "No messages match your search.")); return; }
    box.replaceChildren(h("div", { class: "empty" }, g.kind === "announcement" ? "No announcements yet." : "No messages yet. Say hello."));
    return;
  }
  box.replaceChildren(...list.flatMap((m, i) => messageRows(m, list[i - 1], g.kind === "announcement")));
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
  }
  if (m.group_id === state.activeId && g) {
    const box = $("#rows");
    if (list.length === 1) renderRows();
    else box.append(...messageRows(m, list[list.length - 2], g.kind === "announcement"));
    scrollDown(m.user_id === state.user.id);
  } else if (m.user_id !== state.user.id) {
    state.unread.set(m.group_id, (state.unread.get(m.group_id) || 0) + 1);
  }
  renderRail();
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
  if (!confirm(self ? "Leave this group? You'll need an admin to add you back." : `Remove ${name} from this group?`)) return;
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
    else if (msg.type === "error") toast(msg.message);
    else if (msg.type === "presence") { state.online = new Set(msg.online); renderRail(); renderSub(); renderMembers(); }
    else if (msg.type === "groups_changed") refreshGroups().then(() => { if (!activeGroup()) { renderConvo(); } else renderMembers(); });
    else if (msg.type === "members_changed") { if (msg.group_id === state.activeId) loadMembers(msg.group_id); }
    else if (msg.type === "users_changed") refreshUsers().then(renderMembers);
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
        avatar(u.display_name, u.id),
        h("span", { class: "grow" }, u.display_name, " ", h("span", { class: "muted" }, "@" + u.username)),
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
        const g = await api("/api/groups", { method: "POST", json: {
          name: name.value, kind: form.elements.kind.value,
          members: [...form.querySelectorAll(".checklist input:checked")].map((i) => i.value) } });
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
    const old = h("input", { type: "password", autocomplete: "current-password", required: true });
    const nw = h("input", { type: "password", autocomplete: "new-password", required: true });
    const again = h("input", { type: "password", autocomplete: "new-password", required: true });
    body.append(h("form", { onsubmit: async (e) => {
      e.preventDefault(); err.textContent = "";
      if (nw.value !== again.value) { err.textContent = "The new passwords don't match."; return; }
      try { await api("/api/me/password", { method: "POST", json: { old_password: old.value, new_password: nw.value } }); close(); toast("Password changed. Other devices were signed out."); }
      catch (ex) { err.textContent = ex.message; }
    } },
    h("label", { class: "field" }, h("span", {}, "Current password"), old),
    h("label", { class: "field" }, h("span", {}, "New password (8 characters or more)"), nw),
    h("label", { class: "field" }, h("span", {}, "New password again"), again),
    err, h("div", { class: "dlg-actions" }, h("button", { class: "btn", type: "button", onclick: close }, "Cancel"), h("button", { class: "btn primary", type: "submit" }, "Change password"))));
    old.focus();
  });
}

function openAdmin() {
  dialog("People and groups", (body) => {
    const render = async () => {
      let users, groups;
      try { [users, groups] = await Promise.all([api("/api/users"), api("/api/admin/groups")]); } catch (e) { toast(e.message); return; }
      state.users = users;
      const patch = async (u, json, okText) => {
        try { await api(`/api/admin/users/${u.id}`, { method: "PATCH", json }); if (okText) toast(okText); await render(); }
        catch (e) { toast(e.message); }
      };
      const err = h("p", { class: "error", role: "alert" });
      const un = h("input", { type: "text", required: true, autocapitalize: "off", spellcheck: "false" });
      const dn = h("input", { type: "text" });
      const pw = h("input", { type: "password", required: true, autocomplete: "new-password" });
      const adm = h("input", { type: "checkbox" });
      const add = h("form", { onsubmit: async (e) => {
        e.preventDefault(); err.textContent = "";
        try {
          await api("/api/admin/users", { method: "POST", json: { username: un.value, display_name: dn.value, password: pw.value, is_admin: adm.checked } });
          toast("Person added. Tell them their temporary password."); await render();
        } catch (ex) { err.textContent = ex.message; }
      } },
      h("label", { class: "field" }, h("span", {}, "Username"), un),
      h("label", { class: "field" }, h("span", {}, "Name shown in chat"), dn),
      h("label", { class: "field" }, h("span", {}, "Temporary password (8 characters or more)"), pw),
      h("label", { class: "field" }, h("span", {}, adm, " Make this person an admin")),
      err, h("button", { class: "btn primary", type: "submit" }, "Add person"));

      const people = users.map((u) => h("div", { class: "row" },
        h("span", { class: "grow" }, u.display_name, " ", h("span", { class: "muted" }, "@" + u.username), " ",
          u.is_admin && h("span", { class: "tag" }, "Admin"), u.is_active === false && h("span", { class: "tag warn" }, "Deactivated")),
        h("button", { class: "btn small", onclick: async () => {
          const pwd = await askText("Reset password for " + u.display_name, "New temporary password", { password: true, confirmLabel: "Reset password" });
          if (pwd) patch(u, { password: pwd }, "Password reset. They've been signed out.");
        } }, "Reset password"),
        u.id !== state.user.id && h("button", { class: "btn small", onclick: () => patch(u, { is_admin: !u.is_admin }) }, u.is_admin ? "Remove admin" : "Make admin"),
        u.id !== state.user.id && h("button", { class: "btn small danger", onclick: () => patch(u, { is_active: u.is_active === false }) }, u.is_active === false ? "Reactivate" : "Deactivate")));

      const groupRows = groups.map((g) => h("div", { class: "row" },
        h("span", { class: "grow" }, g.name, " ", h("span", { class: "muted" }, `${g.members} members`), " ", g.kind === "announcement" && h("span", { class: "tag warn" }, "Announcements")),
        g.name !== "General" && h("button", { class: "btn small danger", onclick: async () => {
          if (!confirm(`Delete "${g.name}" with all its messages and files? This can't be undone.`)) return;
          try { await api(`/api/groups/${g.id}`, { method: "DELETE" }); await refreshGroups(); renderConvo(); await render(); } catch (e) { toast(e.message); }
        } }, "Delete")));

      body.replaceChildren(h("h3", {}, "Add a person"), add, h("h3", {}, "People"), ...people, h("h3", {}, "Groups"), ...groupRows);
    };
    render();
  });
}

boot();

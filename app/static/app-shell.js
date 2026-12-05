"use strict";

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
      h("button", { class: "settings-nav-back", type: "button", onclick: toggleSettings }, icon("back"), "Back to chats"),
      h("div", { class: "settings-nav-title" }, "Settings"),
      ...sections.map(([id, label, ico]) => h("button", { class: "settings-nav-item" + (state.settingsSection === id ? " active" : ""), type: "button", onclick: () => { state.settingsSection = id; state.settingsAccordion = null; renderRail(); renderSettingsMain(); } }, icon(ico), h("span", {}, label))));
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

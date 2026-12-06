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
      h("p", { class: "recovery-warning" }, "These twelve codes are displayed once. Each code can be used once if you lose access to your authenticator. Save them in a secure location before continuing."),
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
  await ensureCsrfSession();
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
    h("nav", { class: "app-nav", "aria-label": "Primary navigation" },
      h("div", { class: "app-nav-top" },
        h("button", { class: "app-nav-button active", id: "nav-messages", type: "button", title: "Messages", "aria-label": "Messages", "aria-current": "page", onclick: () => openChatsWorkspace(false) }, icon("messages")),
        h("button", { class: "app-nav-button coming-soon", type: "button", title: "Calls — coming soon", "aria-label": "Calls — coming soon", "aria-disabled": "true" }, icon("phone")),
        h("button", { class: "app-nav-button", id: "nav-groups", type: "button", title: "Groups", "aria-label": "Groups", onclick: () => openChatsWorkspace(true) }, icon("community")),
        h("button", { class: "app-nav-button", id: "nav-archive", type: "button", title: "Archived chats", "aria-label": "Archived chats", onclick: openArchivedWorkspace }, icon("archive"))),
      h("div", { class: "app-nav-spacer" }),
      h("button", { class: "app-nav-button", id: "nav-media", type: "button", title: "Media, documents and links", "aria-label": "Media, documents and links", onclick: openMediaWorkspace }, icon("media")),
      h("button", { class: "app-nav-profile", id: "nav-profile", type: "button", title: "Settings and profile", "aria-label": "Settings and profile", onclick: toggleSettings }, avatar(state.user.display_name, state.user.id, state.user.avatar_url, state.user.bio))),
    h("nav", { class: "app-mobile-nav", "aria-label": "Mobile navigation" },
      h("button", { class: "app-mobile-nav-button active", id: "mnav-messages", type: "button", title: "Messages", "aria-label": "Messages", "aria-current": "page", onclick: () => openChatsWorkspace(false) }, icon("messages")),
      h("button", { class: "app-mobile-nav-button coming-soon", id: "mnav-calls", type: "button", title: "Calls — coming soon", "aria-label": "Calls — coming soon", "aria-disabled": "true" }, icon("phone")),
      h("button", { class: "app-mobile-nav-button", id: "mnav-groups", type: "button", title: "Groups", "aria-label": "Groups", onclick: () => openChatsWorkspace(true) }, icon("community")),
      h("button", { class: "app-mobile-nav-button", id: "mnav-media", type: "button", title: "Media, documents and links", "aria-label": "Media, documents and links", onclick: openMediaWorkspace }, icon("media")),
      h("button", { class: "app-mobile-nav-profile", id: "mnav-profile", type: "button", title: "Settings and profile", "aria-label": "Settings and profile", onclick: toggleSettings }, avatar(state.user.display_name, state.user.id, state.user.avatar_url, state.user.bio))),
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
  renderAppNavigation();
}

function renderAppNavigation() {
  const mediaActive = state.workspaceSection === "media" && state.view !== "settings";
  const groupsActive = state.workspaceSection === "chats" && !state.archiveView && state.railFilter === "groups" && state.view !== "settings";
  const archiveActive = state.workspaceSection === "chats" && state.archiveView && state.view !== "settings";
  const settingsActive = state.view === "settings";
  const set = (id, active, current = false) => {
    const button = $(id);
    if (!button) return;
    button.classList.toggle("active", active);
    if (current && active) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  };
  set("#nav-messages", !mediaActive && !groupsActive && !archiveActive && !settingsActive, true);
  set("#nav-groups", groupsActive, true);
  set("#nav-archive", archiveActive, true);
  const archiveButton = $("#nav-archive");
  const archivedUnread = (state.archivedGroups || []).reduce((sum, group) => sum + Number(group.unread_count || 0), 0);
  if (archiveButton) {
    archiveButton.querySelector(".app-nav-badge")?.remove();
    if (archivedUnread > 0) archiveButton.append(h("span", { class: "app-nav-badge archive-unread-indicator", "aria-label": `${archivedUnread} unread archived messages` }, archivedUnread > 99 ? "99+" : archivedUnread));
  }
  set("#nav-media", mediaActive, true);
  set("#nav-profile", settingsActive, true);
  // A separate mobile navigation has exactly five direct grid children, avoiding
  // flex-width interference from the desktop top/spacer/profile grouping.
  set("#mnav-messages", !mediaActive && !groupsActive && !archiveActive && !settingsActive, true);
  set("#mnav-groups", groupsActive, true);
  set("#mnav-media", mediaActive, true);
  set("#mnav-profile", settingsActive, true);
}

function openChatsWorkspace(groupsOnly = false) {
  if (state.view === "settings") toggleSettings();
  state.workspaceSection = "chats";
  state.archiveView = false;
  state.railFilter = groupsOnly ? "groups" : "all";
  $("#app")?.classList.remove("chat-open", "media-workspace-open");
  renderAppNavigation();
  renderRail();
  renderConvo();
}

function openArchivedWorkspace() {
  if (state.view === "settings") toggleSettings();
  state.workspaceSection = "chats";
  state.archiveView = true;
  state.railFilter = "all";
  state.activeId = null;
  $("#app")?.classList.remove("chat-open", "media-workspace-open");
  renderAppNavigation();
  renderRail();
  renderConvo();
}

function openMediaWorkspace() {
  if (state.view === "settings") toggleSettings();
  state.workspaceSection = "media";
  state.mediaTab = "media";
  state.mediaPages = {};
  $("#app")?.classList.add("chat-open", "media-workspace-open");
  renderAppNavigation();
  renderMediaLibrary();
}

function renderFoot() {
  const u = state.user;
  const settingsOpen = state.view === "settings";
  const profile = h("div", { class: "me" }, avatar(u.display_name, u.id, u.avatar_url, u.bio),
    h("div", { class: "who" }, h("b", {}, u.display_name), h("span", {}, u.is_admin ? "Administrator" : "@" + u.username)),
    h("span", { class: "account-status", title: "Signed in" }));
  const startChat = h("button", {
    class: "btn primary start-chat" + (settingsOpen ? " start-chat-disabled" : ""),
    type: "button", disabled: settingsOpen,
    title: settingsOpen ? "Return to chats to start a new conversation" : "Start a new chat",
    "aria-disabled": settingsOpen ? "true" : "false",
    onclick: () => { if (!settingsOpen) openNewChat(); },
  }, icon("edit"), "Start a new chat");
  const footerItems = [profile, startChat];
  if (u.is_admin) footerItems.push(h("div", { class: "actions" },
    h("button", { class: "btn small", type: "button", onclick: openNewGroup }, "New group"),
    h("button", { class: "btn small", type: "button", onclick: openAdmin }, "People")));
  $("#railfoot").replaceChildren(...footerItems);
  const navProfile = $("#nav-profile");
  if (navProfile) navProfile.replaceChildren(avatar(u.display_name, u.id, u.avatar_url, u.bio));
  const mobileNavProfile = $("#mnav-profile");
  if (mobileNavProfile) mobileNavProfile.replaceChildren(avatar(u.display_name, u.id, u.avatar_url, u.bio));
}

function showConversationMenu(group, x, y) {
  dismissMessageMenu();
  const menu = h("div", { class: "msg-context-menu conversation-context-menu", role: "menu", "aria-label": `Actions for ${group.title}` });
  const action = (label, handler, extraClass = "") => menu.append(h("button", {
    type: "button", class: `msg-menu-action${extraClass ? ` ${extraClass}` : ""}`, role: "menuitem", onclick: async () => {
      dismissMessageMenu();
      try { await handler(); } catch (error) { toast(error.message || "The chat action could not be completed."); }
    },
  }, label));
  const currentlyArchived = Boolean(group.archived);
  const currentlyPinned = Boolean(group.pinned_at);
  const pinnedCount = [...state.groups, ...state.archivedGroups].filter((item) => item.pinned_at).length;
  action(currentlyArchived ? "Unarchive chat" : "Archive chat", async () => {
    await api(`/api/groups/${group.id}/archive`, { method: currentlyArchived ? "DELETE" : "POST" });
    if (state.activeId === group.id && !currentlyArchived) { state.activeId = null; state.msgs.delete(group.id); $("#app")?.classList.remove("chat-open"); renderConvo(); }
    await refreshGroups();
  });
  const pinAction = h("button", {
    type: "button", class: "msg-menu-action", role: "menuitem",
    disabled: !currentlyPinned && pinnedCount >= 4,
    title: !currentlyPinned && pinnedCount >= 4 ? "You can pin only four chats" : "",
    onclick: async () => {
      dismissMessageMenu();
      try {
        await api(`/api/groups/${group.id}/pin`, { method: currentlyPinned ? "DELETE" : "POST" });
        await refreshGroups();
      } catch (error) { toast(error.message); }
    },
  }, currentlyPinned ? "Unpin chat" : "Pin chat");
  menu.append(pinAction);
  action("Mark as unread", async () => {
    await api(`/api/groups/${group.id}/unread`, { method: "POST" });
    state.unread.set(group.id, Math.max(1, state.unread.get(group.id) || 0));
    await refreshGroups();
  });
  action(group.is_favorite ? "Remove from favourites" : "Add to favourites", async () => {
    await api(`/api/groups/${group.id}/favorite`, { method: group.is_favorite ? "DELETE" : "POST" });
    await refreshGroups();
  });
  menu.append(h("div", { class: "msg-menu-divider", role: "separator" }));
  action("Clear chat", async () => {
    const clearForEveryone = Boolean(state.user?.is_admin || group.role === "admin");
    const accepted = await confirmDialog(
      clearForEveryone ? "Clear chat for everyone" : "Clear chat",
      clearForEveryone
        ? "This permanently removes all messages, polls and attached files from this conversation for every participant. This cannot be undone. You will need to confirm your identity."
        : "This removes the conversation history only from your account. Other participants will keep their messages and files.",
      clearForEveryone ? "Clear for everyone" : "Clear for me", true);
    if (!accepted) return;
    const path = `/api/groups/${group.id}/clear`;
    if (clearForEveryone) {
      const cleared = await apiWithStepUp(path, { method: "POST", json: {} }, `admin.group.clear:${group.id}`,
        "Clear all messages and attached files from this conversation for every participant.");
      if (!cleared) return;
    } else {
      await api(path, { method: "POST", json: {} });
    }
    state.msgs.delete(group.id);
    state.unread.delete(group.id);
    if (state.activeId === group.id) { await loadHistory(group.id); renderRows(); scrollDown(true); }
    await refreshGroups();
  }, "danger-action");
  action("Delete chat", async () => {
    if (!await confirmDialog("Delete chat", "Remove this conversation from your chat list only? Other participants will not be affected. It can reappear when a new message arrives.", "Delete chat", true)) return;
    await api(`/api/groups/${group.id}/local`, { method: "DELETE" });
    state.unread.delete(group.id);
    if (state.activeId === group.id) { state.activeId = null; state.msgs.delete(group.id); $("#app")?.classList.remove("chat-open"); renderConvo(); }
    await refreshGroups();
  }, "danger-action");
  if (group.kind !== "dm") {
    menu.append(h("div", { class: "msg-menu-divider", role: "separator" }));
    action("Exit group", async () => {
      if (!await confirmDialog("Exit group", `Leave ${group.title}? The group's administrators can see that you left, but other members will not receive a departure message.`, "Exit group", true)) return;
      await api(`/api/groups/${group.id}/exit`, { method: "POST", json: {} });
      state.unread.delete(group.id);
      if (state.activeId === group.id) { state.activeId = null; state.msgs.delete(group.id); $("#app")?.classList.remove("chat-open"); renderConvo(); }
      await refreshGroups();
    }, "danger-action");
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
  const outside = (event) => { if (!menu.contains(event.target)) dismissMessageMenu(); };
  state.contextMenuDismissListener = outside;
  setTimeout(() => document.addEventListener("pointerdown", outside), 0);
}

async function refreshGroups() {
  const [groups, archived] = await Promise.all([api("/api/groups"), api("/api/groups?archived=true")]);
  state.groups = groups;
  state.archivedGroups = archived;
  if (state.activeId && !activeGroup()) state.activeId = null;
  renderRail();
  renderAppNavigation();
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
  return avatar(g.title, g.id, g.avatar_url, g.bio);
}

function toggleSettings() {
  state.view = state.view === "settings" ? "chat" : "settings";
  state.settingsSection = state.settingsSection || "profile";
  state.settingsAccordion = null;
  const app = $("#app");
  app?.classList.toggle("settings-open", state.view === "settings");
  if (state.view === "settings") app?.classList.remove("media-workspace-open");
  if (state.view === "settings") {
    if (!state.settingsData) api("/api/me/settings").then((data) => { state.settingsData = data; renderRail(); renderSettingsMain(); }).catch((e) => toast(e.message));
  } else {
    stopServerMonitor();
  }
  const button = $("#settings-toggle");
  if (button) { button.replaceChildren(icon(state.view === "settings" ? "back" : "settings")); button.title = state.view === "settings" ? "Back to chats" : "Settings"; button.setAttribute("aria-label", button.title); }
  renderFoot();
  renderRail();
  renderAppNavigation();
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
  const visibleGroups = state.archiveView ? state.archivedGroups : state.groups;
  const friends = visibleGroups.filter((g) => g.kind === "dm");
  const groups = visibleGroups.filter((g) => g.kind !== "dm");
  const tabs = [
    ["all", "All", visibleGroups.length],
    ["friends", "Friends", friends.length],
    ["groups", "Groups", groups.length],
  ];
  const tabNav = $("#rail-tabs");
  if (tabNav) {
    tabNav.classList.toggle("hidden", state.archiveView);
    tabNav.dataset.activeIndex = String(Math.max(0, tabs.findIndex(([id]) => id === state.railFilter)));
  }
  tabNav?.replaceChildren(...tabs.map(([id, label, count]) => h("button", {
    class: "filter-tab" + ((state.archiveView ? id === "archived" : state.railFilter === id) ? " active" : ""),
    type: "button", "aria-pressed": (state.archiveView ? id === "archived" : state.railFilter === id) ? "true" : "false",
    onclick: () => {
      if (id === "archived") state.archiveView = true;
      else { state.archiveView = false; state.railFilter = id; }
      if (id === "archived") state.railFilter = "all";
      renderRail(); renderAppNavigation();
    },
  }, label, h("span", { class: "tab-count" }, count))));

  const query = state.railSearch.trim().toLocaleLowerCase();
  const source = visibleGroups.filter((g) => {
    if (state.railFilter === "friends" && g.kind !== "dm") return false;
    if (state.railFilter === "groups" && g.kind === "dm") return false;
    return !query || `${g.title} ${g.last_message || ""}`.toLocaleLowerCase().includes(query);
  }).sort((a, b) => {
    const aPinned = a.pinned_at ? 1 : 0, bPinned = b.pinned_at ? 1 : 0;
    if (aPinned !== bPinned) return bPinned - aPinned;
    if (aPinned && bPinned && a.pinned_at !== b.pinned_at) return a.pinned_at - b.pinned_at;
    return (b.last_at || 0) - (a.last_at || 0) || a.title.localeCompare(b.title);
  });

  const nodes = source.map((g) => {
    const unread = Math.max(Number(g.unread_count || 0), state.unread.get(g.id) || 0);
    const online = g.kind === "dm" && state.online.has(g.other_id);
    const preview = g.last_message
      ? `${g.last_user_id === state.user.id ? "You: " : ""}${g.last_message}`
      : (g.kind === "dm" ? "Start a conversation" : (g.kind === "announcement" ? "Announcements" : "No messages yet"));
    return h("button", {
      class: "gitem" + (g.id === state.activeId ? " active" : "") + (g.kind === "announcement" ? " notice" : "") + (g.pinned_at ? " pinned" : ""),
      type: "button",
      onclick: () => {
        if (state.chatLongPressTriggered) { state.chatLongPressTriggered = false; return; }
        state.workspaceSection = "chats"; renderAppNavigation(); selectGroup(g.id);
      },
      oncontextmenu: (event) => { event.preventDefault(); showConversationMenu(g, event.clientX, event.clientY); },
      onpointerdown: (event) => {
        if (event.pointerType !== "touch") return;
        state.chatLongPressTriggered = false;
        clearTimeout(state.touchMenuTimer);
        const x = event.clientX, y = event.clientY;
        state.touchMenuOrigin = { x, y };
        state.touchMenuTimer = setTimeout(() => {
          state.chatLongPressTriggered = true;
          showConversationMenu(g, x, y);
          setTimeout(() => { state.chatLongPressTriggered = false; }, 1200);
        }, 560);
      },
      onpointermove: (event) => {
        const origin = state.touchMenuOrigin;
        if (event.pointerType === "touch" && origin
          && Math.hypot(event.clientX - origin.x, event.clientY - origin.y) > 10) {
          clearTimeout(state.touchMenuTimer);
          state.touchMenuOrigin = null;
        }
      },
      onpointerup: () => { clearTimeout(state.touchMenuTimer); state.touchMenuOrigin = null; },
      onpointerleave: () => { clearTimeout(state.touchMenuTimer); state.touchMenuOrigin = null; },
      onpointercancel: () => { clearTimeout(state.touchMenuTimer); state.touchMenuOrigin = null; },
      "aria-current": g.id === state.activeId ? "page" : null,
    },
    h("span", { class: "gitem-avatar" }, conversationAvatar(g),
      online && h("i", { class: "presence-dot", title: "Online" })),
    h("span", { class: "gitem-copy" },
      h("span", { class: "gitem-top" }, h("span", { class: "name" }, g.title), h("time", { class: "stamp" }, fmtListTime(g.last_at))),
      h("span", { class: "preview" }, preview)),
    h("span", { class: "gitem-trailing" },
      g.pinned_at && h("span", { class: "chat-pinned-mark", title: "Pinned chat", "aria-label": "Pinned" }, "⌖"),
      g.is_favorite && h("span", { class: "conversation-favorite-star", title: "Favourite", "aria-label": "Favourite" }, icon("star")),
      unread > 0 && h("span", { class: "badge" }, unread > 99 ? "99+" : unread)));
  });
  list.replaceChildren(...(nodes.length ? nodes : [h("div", { class: "list-empty" }, query ? "No chats match your search." : (state.archiveView ? "No archived chats." : "Nothing here yet. Start a new chat."))]));
  const total = [...state.unread.values()].reduce((a, b) => a + b, 0);
  document.title = (total ? `(${total}) ` : "") + "XACIONA";
}

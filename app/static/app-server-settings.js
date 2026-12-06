"use strict";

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
      h("p", {}, "This removes the account, profile, active sessions, pending uploads, uploaded files, and messages, polls, stars and reports created by this account."),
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
          { method: "DELETE", json: { confirmation: phrase.value } }, `admin.account.delete.v2:${account.id}`,
          `Permanently delete @${account.username} and the server data owned by this account. Verification requires your administrator password, a fresh authenticator code and one unused recovery code.`,
          { requireRecoveryAndCode: true, allowRecovery: false });
        if (!result) { validate(); return; }
        close();
        toast(`@${result.username} was permanently deleted. Removed ${result.files_deleted} files, ${result.messages_deleted} messages and ${result.direct_conversations_deleted} direct conversations.`);
        await refreshAccounts();
      } catch (ex) { error.textContent = ex.message; validate(); }
    } }, warning,
      h("label", { class: "field" }, h("span", {}, `Type ${requiredText} to confirm`), phrase),
      h("p", { class: "muted" }, "Deletion requires your administrator password, a fresh authenticator code and one unused recovery code. The recovery code will be consumed."),
      error,
      h("div", { class: "dlg-actions" },
        h("button", { class: "btn", type: "button", onclick: close }, "Cancel"), submit));
    body.append(form);
    phrase.focus();
  });
}

function openAdminResetPassword(account, onSuccess = null) {
  dialog(`Change password for @${account.username}`, (body, close) => {
    const nextPassword = h("input", { type: "password", required: true, minlength: "8", maxlength: "256", autocomplete: "new-password" });
    const confirmPassword = h("input", { type: "password", required: true, minlength: "8", maxlength: "256", autocomplete: "new-password" });
    const code = h("input", { type: "text", required: true, inputmode: "numeric", minlength: "6", maxlength: "6", autocomplete: "one-time-code", placeholder: "000000" });
    const error = h("p", { class: "error", role: "alert", "aria-live": "polite" });
    const submit = h("button", { class: "btn primary", type: "submit" }, "Change password");
    const form = h("form", { onsubmit: async (event) => {
      event.preventDefault(); error.textContent = "";
      if (nextPassword.value.length < 8) { error.textContent = "The new password must contain at least 8 characters."; nextPassword.focus(); return; }
      if (nextPassword.value !== confirmPassword.value) { error.textContent = "The new passwords do not match."; confirmPassword.focus(); return; }
      if (!/^\d{6}$/.test(code.value.trim())) { error.textContent = "Enter a current six-digit administrator authenticator code."; code.focus(); return; }
      submit.disabled = true;
      try {
        const result = await api(`/api/admin/accounts/${account.id}/password`, { method: "POST", json: {
          new_password: nextPassword.value, code: code.value.trim(),
        } });
        close();
        toast(`Password for @${result.username} was changed. ${result.sessions_revoked} active sessions were signed out.`);
        if (onSuccess) await onSuccess();
      } catch (ex) { error.textContent = ex.message; submit.disabled = false; code.select(); }
    } },
      h("p", { class: "muted" }, "Set a new password for this account. The user's previous password is not required. Your administrator authenticator code is required, and the user's active sessions will be revoked."),
      h("label", { class: "field" }, h("span", {}, "New password (8 characters or more)"), nextPassword),
      h("label", { class: "field" }, h("span", {}, "Confirm new password"), confirmPassword),
      h("label", { class: "field" }, h("span", {}, "Your administrator authenticator code"), code),
      error, h("div", { class: "dlg-actions" }, h("button", { class: "btn", type: "button", onclick: close }, "Cancel"), submit));
    body.append(form);
    nextPassword.focus();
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
          : h("div", { class: "admin-account-actions" },
            h("button", { class: "btn small danger-btn", type: "button", onclick: () => confirmAdminAccountDeletion(account, refreshAccounts) }, "Delete account"),
            h("button", { class: "btn small", type: "button", onclick: () => openAdminResetPassword(account, refreshAccounts) }, "Change password"));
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

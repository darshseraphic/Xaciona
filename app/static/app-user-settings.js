"use strict";


function renderFileApprovalRequests() {
  const count = h("span", { class: "server-live-tag" }, "Loading…");
  const list = h("div", { class: "admin-request-list" }, h("p", { class: "muted" }, "Loading restricted-file requests…"));
  const refresh = h("button", { class: "btn small", type: "button" }, "Refresh");
  const card = h("section", { class: "server-card server-file-approval-card" },
    h("div", { class: "server-card-heading" },
      h("div", {}, h("h3", {}, "Restricted file upload approvals"),
        h("p", {}, "Review file types that require approval before their contents can be transferred to this server.")),
      count),
    h("div", { class: "admin-request-toolbar" }, h("span", {}, "Pending requests"), refresh),
    h("p", { class: "server-storage-note" }, "This review contains metadata only. No file contents are uploaded before approval. Approval authorizes transfer only; it does not verify file contents or replace the upcoming malware-scanning checks."),
    list);

  const refreshRequests = async () => {
    if (refresh.disabled) return;
    refresh.disabled = true;
    try {
      const requests = await api("/api/admin/file-approvals");
      count.textContent = `${requests.length} pending`;
      list.replaceChildren(...(requests.length ? requests.map((request) => {
        const ownRequest = Number(request.user_id) === Number(state.user?.id);
        const actions = h("div", { class: "admin-request-actions" },
          h("button", { class: "btn small", type: "button",
            title: "Reject this request",
            onclick: () => decideFileUploadApproval(request, "reject", refreshRequests) }, "Reject"),
          h("button", { class: "btn small primary", type: "button",
            title: "Approve transfer of this file type",
            onclick: () => decideFileUploadApproval(request, "approve", refreshRequests) }, "Approve"));
        return h("article", { class: "admin-request-card file-approval-request-card" },
          avatar(request.display_name, request.user_id),
          h("div", { class: "admin-request-copy" },
            h("b", {}, request.name),
            h("span", {}, `@${request.username} → ${request.group_name}`),
            h("p", {}, request.reason),
            h("small", {}, `${request.extension} · ${fmtSize(request.size)} · Browser MIME: ${request.declared_mime || "not provided"} · ${new Date(request.created_at * 1000).toLocaleString()}`),
            ownRequest ? h("small", {}, "Your request · your administrator action will be recorded in Security Audit Logs.") : null),
          actions);
      }) : [h("div", { class: "admin-request-empty" }, "No restricted-file approval requests are pending.")]));
    } catch (error) {
      count.textContent = "Unavailable";
      list.replaceChildren(h("p", { class: "error" }, error.message));
    } finally { refresh.disabled = false; }
  };
  refresh.addEventListener("click", refreshRequests);
  refreshRequests();
  return card;
}

async function decideFileUploadApproval(request, decision, refreshRequests) {
  const action = decision === "approve" ? "Approve" : "Reject";
  const description = decision === "approve"
    ? `Approve transfer of ${request.name} (${request.extension}) to ${request.group_name}. This approval does not scan or certify the file contents.`
    : `Reject the pre-upload request for ${request.name} (${request.extension}). No file contents have been transferred.`;
  try {
    const result = await apiWithStepUp(
      `/api/admin/file-approvals/${request.id}/decision`,
      { method: "POST", json: { decision } },
      `admin.file_upload_approval:${request.id}`,
      description,
    );
    if (!result) return;
    toast(decision === "approve"
      ? "File transfer approved. The requester has 15 minutes to begin the upload."
      : "Restricted-file upload request rejected.");
    await refreshRequests();
  } catch (error) { toast(error.message); }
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
    h("p", { class: "server-storage-note" }, "XACIONA stores uploaded file contents in its configured file storage and keeps file metadata in the application database. The quota applies to XACIONA-managed files, not the host disk's total capacity."));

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

  const auditCard = renderSecurityAuditCard();
  const fileApprovalCard = renderFileApprovalRequests();
  root.append(intro, quotaCard, fileApprovalCard, monitorCard, usersCard, securityCard, auditCard);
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
        else refresh();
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

  const panel = h("div", { class: "account-dropdown" });
  const resizePanel = () => { if (panel.classList.contains("open")) panel.style.maxHeight = `${panel.scrollHeight}px`; };
  const schedule = createDeactivationSchedulePicker(resizePanel);
  const error = h("p", { class: "error", role: "alert", "aria-live": "polite" });
  const submit = h("button", { class: "btn primary", type: "submit" }, "Deactivate account");
  const form = h("form", { class: "account-deactivate-form", onsubmit: async (event) => {
    event.preventDefault(); error.textContent = ""; submit.disabled = true;
    if (!schedule.isValid()) {
      error.textContent = "Choose a reactivation date."; submit.disabled = false; return;
    }
    try {
      const result = await apiWithStepUp("/api/me/deactivate", { method: "POST", json: schedule.value() },
        "account.deactivate", "Temporarily deactivate your XACIONA account.");
      if (!result) { submit.disabled = false; return; }
      await signedOut();
    } catch (ex) { error.textContent = ex.message; submit.disabled = false; }
  } },
    h("p", { class: "muted" }, "Your account will be hidden until the selected reactivation date. You can sign in again after that date."),
    h("label", { class: "field" }, h("span", {}, "Deactivate for")), schedule.element,
    h("p", { class: "muted" }, "You will be asked to verify your identity before this change is applied."),
    error, h("div", { class: "dlg-actions" }, submit));
  panel.append(form);
  const trigger = h("button", { class: "account-setting-row account-setting-trigger", type: "button", "aria-expanded": "false", onclick: () => {
    const opening = trigger.getAttribute("aria-expanded") !== "true";
    trigger.setAttribute("aria-expanded", opening ? "true" : "false");
    trigger.querySelector(".account-setting-action").textContent = opening ? "Close" : "Choose duration";
    panel.classList.toggle("open", opening);
    panel.style.maxHeight = opening ? `${panel.scrollHeight}px` : "0px";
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
  if (state.archivedGroups.some((group) => group.id === id)) {
    await api(`/api/groups/${id}/archive`, { method: "DELETE" });
    await refreshGroups();
  }
  state.view = "chat";
  state.workspaceSection = "chats";
  state.archiveView = false;
  renderAppNavigation();
  $("#app")?.classList.remove("settings-open", "media-workspace-open");
  state.activeId = id;
  state.chatSearch = "";
  state.replyTo = null;
  state.unread.delete(id);
  if (openPane) $("#app").classList.add("chat-open");   // on phones this switches from the list to the chat
  renderRail();
  renderConvo();
  if (!state.msgs.has(id)) await loadHistory(id);
  await api(`/api/groups/${id}/read`, { method: "POST", json: {} }).catch(() => {});
  await refreshGroups().catch(() => {});
  loadMembers(id);
  if (state.activeId === id) { renderRows(); scrollDown(true); }
}

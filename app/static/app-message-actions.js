"use strict";

function dismissMessageMenu() {
  if (state.contextMenuDismissListener) {
    document.removeEventListener("pointerdown", state.contextMenuDismissListener);
    state.contextMenuDismissListener = null;
  }
  state.contextMenu?.remove();
  state.contextMenu = null;
}

function openPollDialog(groupId) {
  dialog("Create a poll", (body, close, dialogElement) => {
    dialogElement.classList.add("poll-dialog");
    const question = h("input", {
      type: "text", maxlength: "300", required: true,
      placeholder: "Ask a question", "aria-label": "Poll question",
    });
    const optionList = h("div", { class: "poll-option-inputs" });
    const optionInputs = [];
    const addOptionButton = h("button", { class: "btn small poll-add-option", type: "button" }, "Add more +");
    const error = h("p", { class: "error", role: "alert", "aria-live": "polite" });
    const allowMultiple = h("input", { type: "checkbox", class: "poll-switch-input", "aria-label": "Allow multiple votes" });
    const switchTrack = h("span", { class: "poll-switch-track", "aria-hidden": "true" });
    const allowMultipleRow = h("label", { class: "poll-toggle-row" },
      h("span", {}, "Allow multiple vote"),
      h("span", { class: "poll-switch" }, allowMultiple, switchTrack));
    const anonymousVote = h("input", { type: "checkbox", class: "poll-switch-input", "aria-label": "Anonymous vote" });
    const anonymousTrack = h("span", { class: "poll-switch-track", "aria-hidden": "true" });
    const anonymousVoteRow = h("label", { class: "poll-toggle-row" },
      h("span", {}, "Anonymous vote"),
      h("span", { class: "poll-switch" }, anonymousVote, anonymousTrack));
    const actions = h("div", { class: "dlg-actions" },
      h("button", { class: "btn", type: "button", onclick: close }, "Cancel"),
      h("button", { class: "btn primary", type: "submit" }, "Create poll"));

    const refreshOptionLabels = () => {
      [...optionList.children].forEach((row, index) => {
        const input = row.querySelector("input");
        const remove = row.querySelector("button");
        input.placeholder = `Option ${index + 1}`;
        input.setAttribute("aria-label", `Poll option ${index + 1}`);
        remove.disabled = optionInputs.length <= 3;
      });
      addOptionButton.disabled = optionInputs.length >= 20;
      addOptionButton.textContent = optionInputs.length >= 20 ? "Maximum 20 options" : "Add more +";
    };
    const addOption = (focus = false) => {
      if (optionInputs.length >= 20) return;
      const input = h("input", {
        type: "text", maxlength: "120", required: true,
        class: "poll-input", placeholder: `Option ${optionInputs.length + 1}`,
        "aria-label": `Poll option ${optionInputs.length + 1}`,
      });
      const row = h("div", { class: "poll-option-input-row" });
      const remove = h("button", {
        class: "poll-remove-option", type: "button", title: "Remove option",
        "aria-label": `Remove option ${optionInputs.length + 1}`,
        onclick: () => {
          if (optionInputs.length <= 3) return;
          const at = optionInputs.indexOf(input);
          if (at >= 0) optionInputs.splice(at, 1);
          row.remove();
          refreshOptionLabels();
        },
      }, icon("close"));
      row.append(input, remove);
      optionInputs.push(input);
      optionList.append(row);
      refreshOptionLabels();
      if (focus) input.focus();
    };
    addOptionButton.addEventListener("click", () => addOption(true));
    addOption(); addOption(); addOption();

    const form = h("form", { class: "poll-create-form", onsubmit: async (event) => {
      event.preventDefault();
      error.textContent = "";
      const cleanQuestion = question.value.trim();
      const options = optionInputs.map((input) => input.value.trim());
      if (!cleanQuestion) { error.textContent = "Enter a question for your poll."; question.focus(); return; }
      if (options.length < 3 || options.some((option) => !option)) {
        error.textContent = "Enter at least three non-empty options."; return;
      }
      if (new Set(options.map((option) => option.toLocaleLowerCase())).size !== options.length) {
        error.textContent = "Each poll option must be different."; return;
      }
      const targetGroupId = Number(groupId);
      if (!Number.isSafeInteger(targetGroupId) || targetGroupId <= 0) {
        error.textContent = "This conversation could not be identified. Close the dialog and reopen it from the correct chat.";
        return;
      }
      if (!state.groups.some((group) => Number(group.id) === targetGroupId)) {
        error.textContent = "This conversation is no longer available. Refresh the chat list and try again.";
        return;
      }
      const submit = actions.querySelector('button[type="submit"]');
      submit.disabled = true;
      try {
        const pollPayload = {
          group_id: targetGroupId, question: cleanQuestion,
          options, allow_multiple: allowMultiple.checked,
          anonymous_vote: anonymousVote.checked,
        };
        let result;
        try {
          result = await api("/api/polls/create", { method: "POST", json: pollPayload });
        } catch (routeError) {
          // Compatibility path for servers upgraded only partially: previous
          // builds exposed the group-scoped endpoint, so try it before failing.
          if (routeError.status !== 404) throw routeError;
          result = await api(`/api/groups/${targetGroupId}/polls`, {
            method: "POST", json: {
              question: cleanQuestion, options, allow_multiple: allowMultiple.checked,
              anonymous_vote: anonymousVote.checked,
            },
          });
        }
        close();
        toast("Poll created.");
        await refreshMessageData(targetGroupId);
        if (Number(state.activeId) === targetGroupId) {
          scrollDown(true);
          if (result.message_id) jumpToMessage(result.message_id);
        }
      } catch (ex) {
        const statusHint = ex.status === 404
          ? " The server did not find the poll-creation API. Stop the old XACIONA server process, install this version's backend files, and restart it."
          : "";
        error.textContent = (ex.message || "Couldn't create the poll.") + statusHint;
        submit.disabled = false;
      }
    } },
      h("label", { class: "field poll-question-field" }, h("span", {}, "Question"), question),
      h("div", { class: "field poll-options-field" }, h("span", {}, "Options"), optionList, addOptionButton),
      allowMultipleRow,
      anonymousVoteRow,
      error,
      actions);
    body.append(form);
    question.focus();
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
  const g = state.groups.find((x) => x.id === m.group_id) || state.archivedGroups.find((x) => x.id === m.group_id);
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
    if (g) g.unread_count = Number(g.unread_count || 0) + 1;
  }
  if (!g) refreshGroups().catch(() => {});
  renderRail();
  renderAppNavigation();
  scheduleDisappearingRefresh();
}

"use strict";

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

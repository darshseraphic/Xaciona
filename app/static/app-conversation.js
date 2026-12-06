"use strict";

function renderConvo() {
  if (state.workspaceSection === "media" && state.view !== "settings") {
    renderMediaLibrary();
    return;
  }
  dismissMessageMenu();
  const g = activeGroup();
  const convo = $("#convo");
  if (!g) {
    const empty = h("div", { class: "empty empty-conversation-state" },
      h("div", { class: "empty-conversation-icon" }, icon("messages")),
      h("h2", {}, "Your conversations belong here"),
      h("p", {}, "Pick a conversation on the left, or start a new chat."),
      h("button", { class: "btn primary empty-start-chat", type: "button", onclick: openNewChat }, icon("edit"), "Send a message"));
    convo.replaceChildren(empty);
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
        h("span", { class: "reply-composer-details" },
          h("b", {}, `Replying to @${state.replyTo.username || "user"}`),
          renderReplyMediaThumbnail(state.replyTo, "reply-composer-thumb"),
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
      h("button", { class: "attachment-option", type: "button", role: "menuitem", title: "Choose a folder from this device", onclick: () => { closeAttachmentMenu(); driveFolder.click(); } }, icon("drive"), h("span", {}, "Drive")),
      h("button", { class: "attachment-option", type: "button", role: "menuitem", title: "Create a poll in this conversation", onclick: () => { closeAttachmentMenu(); openPollDialog(g.id); } }, icon("poll"), h("span", {}, "Poll")));
    const attachWrap = h("div", { class: "attach-wrap" }, attachButton, attachmentMenu, allFiles, pictures, documents, music, driveFolder);
    state.attachmentMenu = attachmentMenu;
    state.attachmentButton = attachButton;

    const send = () => {
      const text = ta.value.trim();
      if (!text) return;
      if (!state.ws || state.ws.readyState !== WebSocket.OPEN) { toast("Not connected yet. Your message wasn't sent."); return; }
      if (state.replyTo && Number(state.replyTo.group_id) !== Number(g.id)) {
        toast("The image reply belongs to a different conversation. Reopen it from that conversation to reply.");
        state.replyTo = null; updateReplyPreview();
        return;
      }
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

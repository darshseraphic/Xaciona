"use strict";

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

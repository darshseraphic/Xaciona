"use strict";

function renderReplyMediaThumbnail(message, className = "reply-media-thumb") {
  if (!message?.file?.image || !message.file.id) return null;
  return h("img", {
    class: className,
    src: `/api/files/${message.file.id}?inline=1`,
    alt: "Image being replied to",
    loading: "lazy",
  });
}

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
        h("b", {}, original ? `@${original.username}` : "Reply"),
        h("span", { class: "reply-quote-content" }, renderReplyMediaThumbnail(original), h("span", {}, previewText.slice(0, 140)))));
    }
    if (m.moderation_label) {
      content.push(h("div", { class: "moderation-note" }, m.moderation_label));
    } else if (m.poll) {
      content.push(renderPollCard(m));
    } else if (m.body) {
      content.push(h("div", { class: "bubble" },
        h("span", { class: "body" }, m.body),
        !m.file && h("time", { class: "message-time", datetime: new Date(m.created_at * 1000).toISOString() }, sentAt)));
    }

    let attachment = null;
    if (m.file?.image) {
      attachment = h("div", { class: "attachment-bubble image-attachment" },
        h("a", { class: "media-open", href: fileUrl, title: `Open ${m.file.name}`, onclick: (event) => { event.preventDefault(); openImageGallery([m], 0); } },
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
    } else if (m.file?.mime?.startsWith("video/")) {
      attachment = h("div", { class: "attachment-bubble file-attachment video-attachment" },
        h("span", { class: "file-symbol", "aria-hidden": "true" }, icon("file")),
        h("div", { class: "file-info" }, h("span", { class: "fname", title: m.file.name }, m.file.name), h("span", { class: "fsize" }, fmtSize(m.file.size))),
        h("button", { class: "btn small", type: "button", onclick: () => openImageGallery([m], 0) }, "Open video"),
        h("a", { class: "media-download", href: fileUrl, download: m.file.name, title: `Download ${m.file.name}`, "aria-label": `Download ${m.file.name}` }, icon("download")),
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

function renderPollCard(message) {
  const poll = message.poll;
  const card = h("section", { class: "poll-card", "aria-label": "Poll" });
  const options = h("div", { class: "poll-results" });
  const status = h("div", { class: "poll-status" });
  const showVotesButton = poll.anonymous_vote ? null : h("button", {
    class: "btn small poll-show-votes", type: "button", "aria-expanded": "false",
  }, "Show Votes");
  const votePanel = h("section", { class: "poll-vote-panel", hidden: true, "aria-live": "polite" });
  let pending = new Set(poll.options.filter((option) => option.mine).map((option) => option.id));
  let saving = false;
  let loadingVoteDetails = false;

  const submitVotes = async (optionIds) => {
    if (saving) return;
    saving = true;
    try {
      await api(`/api/polls/${poll.id}/vote`, { method: "POST", json: { option_ids: optionIds } });
      await refreshMessageData(message.group_id);
    } catch (error) {
      toast(error.message || "Couldn't save your vote.");
    } finally {
      saving = false;
    }
  };

  const drawVoteDetails = (data) => {
    const ranked = [...(data.options || [])].sort((a, b) => b.votes - a.votes || a.position - b.position);
    votePanel.replaceChildren(
      h("div", { class: "poll-vote-panel-heading" },
        h("b", {}, "Vote results"),
        h("span", {}, `${data.total_voters} ${data.total_voters === 1 ? "voter" : "voters"}`)),
      ...ranked.map((option, index) => {
        const voters = option.voters.length
          ? h("div", { class: "poll-voters" }, ...option.voters.map((voter) =>
              h("span", { class: "poll-voter-chip", title: `@${voter.username}` }, `${voter.display_name || voter.username} · @${voter.username}`)))
          : h("p", { class: "poll-no-voters" }, "No one has voted for this option yet.");
        return h("article", { class: "poll-vote-detail" + (index === 0 && option.votes > 0 ? " poll-vote-leader" : "") },
          h("div", { class: "poll-vote-detail-title" },
            h("span", { class: "poll-vote-detail-label" }, option.label),
            h("strong", {}, `${option.votes} ${option.votes === 1 ? "vote" : "votes"}`)),
          voters);
      }),
    );
  };

  if (showVotesButton) {
    showVotesButton.addEventListener("click", async () => {
      if (!votePanel.hidden) {
        votePanel.hidden = true;
        showVotesButton.setAttribute("aria-expanded", "false");
        showVotesButton.textContent = "Show Votes";
        return;
      }
      if (loadingVoteDetails) return;
      loadingVoteDetails = true;
      showVotesButton.disabled = true;
      showVotesButton.textContent = "Loading…";
      votePanel.hidden = false;
      votePanel.replaceChildren(h("p", { class: "poll-loading" }, "Loading vote details…"));
      try {
        const data = await api(`/api/polls/${poll.id}/votes`);
        drawVoteDetails(data);
        showVotesButton.setAttribute("aria-expanded", "true");
        showVotesButton.textContent = "Hide Votes";
      } catch (error) {
        votePanel.replaceChildren(h("p", { class: "poll-vote-error" }, error.message || "Couldn't load vote details."));
        votePanel.hidden = false;
        showVotesButton.textContent = "Retry Show Votes";
      } finally {
        loadingVoteDetails = false;
        showVotesButton.disabled = false;
      }
    });
  }

  const draw = () => {
    options.replaceChildren(...poll.options.map((option) => {
      const selected = pending.has(option.id);
      const percent = poll.total_voters ? Math.min(100, Math.round(option.votes * 100 / poll.total_voters)) : 0;
      return h("button", {
        type: "button",
        class: "poll-choice" + (selected ? " is-selected" : ""),
        "aria-pressed": String(selected),
        disabled: saving,
        onclick: () => {
          if (poll.allow_multiple) {
            if (pending.has(option.id)) pending.delete(option.id); else pending.add(option.id);
            draw();
            submitVotes([...pending]);
          } else {
            const next = selected ? [] : [option.id];
            pending = new Set(next);
            submitVotes(next);
          }
        },
      },
        h("span", { class: "poll-choice-progress", "aria-hidden": "true" },
          h("span", { class: "poll-choice-fill", style: `width:${percent}%` })),
        h("span", { class: "poll-choice-label" }, option.label),
        h("span", { class: "poll-choice-count" }, String(option.votes)));
    }));
    status.textContent = `${poll.total_voters} ${poll.total_voters === 1 ? "vote" : "votes"}`;
  };

  const footer = h("footer", { class: "poll-card-footer" }, status);
  card.append(
    h("h3", { class: "poll-question" }, poll.question),
    h("p", { class: "poll-mode" }, poll.allow_multiple ? "Select one or more options" : "Select only one option"),
    h("h4", { class: "poll-options-title" }, "Polls"),
    options,
    footer,
  );
  if (showVotesButton) card.append(showVotesButton, votePanel);
  draw();
  return card;
}

function openImageGallery(messages, startIndex = 0) {
  const isMedia = (item) => Boolean(item?.file &&
    (item.file.image || item.file.mime?.startsWith("image/") || item.file.mime?.startsWith("video/")));
  const available = messages.filter(isMedia);
  if (!available.length) return;
  let index = Math.max(0, Math.min(startIndex, available.length - 1));
  let infoOpen = false;
  const oldHtmlOverflow = document.documentElement.style.overflow;
  const oldBodyOverflow = document.body.style.overflow;
  const activeElement = document.activeElement;

  const viewer = h("section", {
    class: "media-viewer image-viewer-dialog",
    role: "dialog",
    "aria-modal": "true",
    "aria-label": available.length > 1 ? "Media carousel" : "Media viewer",
    tabindex: "-1",
  });
  const toolbar = h("header", { class: "image-viewer-toolbar" });
  const stage = h("main", { class: "image-viewer-stage" });
  const info = h("aside", { class: "image-viewer-info", hidden: true });
  const footer = h("footer", { class: "image-viewer-footer" });

  const close = () => {
    if (!viewer.isConnected) return;
    document.removeEventListener("keydown", onKeyDown);
    viewer.removeEventListener("wheel", preventScroll);
    viewer.remove();
    document.documentElement.style.overflow = oldHtmlOverflow;
    document.body.style.overflow = oldBodyOverflow;
    if (activeElement?.isConnected) activeElement.focus({ preventScroll: true });
  };
  const preventScroll = (event) => event.preventDefault();
  const navigate = (delta) => {
    const next = index + delta;
    if (next < 0 || next >= available.length) return;
    index = next;
    render();
  };
  const onKeyDown = (event) => {
    if (event.key === "Escape") { event.preventDefault(); close(); }
    else if (event.key === "ArrowLeft") { event.preventDefault(); navigate(-1); }
    else if (event.key === "ArrowRight") { event.preventDefault(); navigate(1); }
  };

  const selectReplyTarget = async () => {
    const item = available[index];
    const targetGroupId = Number(item?.group_id);
    close();
    if (!Number.isSafeInteger(targetGroupId) || targetGroupId <= 0) {
      toast("This media is not linked to an available conversation.");
      return;
    }

    // A cached media viewer can outlive a conversation switch. Always bind
    // the reply target and composer to the message's actual group.
    state.workspaceSection = "chats";
    renderAppNavigation();
    const destination = state.groups.find((group) => Number(group.id) === targetGroupId);
    if (!destination) {
      toast("You are no longer a member of the conversation containing this image.");
      return;
    }
    if (Number(state.activeId) !== targetGroupId) await selectGroup(targetGroupId);
    const currentGroup = activeGroup();
    if (!currentGroup || Number(currentGroup.id) !== targetGroupId) {
      toast("Couldn't open the conversation containing this image.");
      return;
    }
    if (!currentGroup.can_post) {
      toast("You can't reply in this read-only conversation.");
      return;
    }

    state.replyTo = item;
    renderConvo();
    renderRows();
    setTimeout(() => $(".composer textarea")?.focus(), 0);
  };

  const render = () => {
    const item = available[index];
    const isVideo = item.file.mime?.startsWith("video/");
    const media = isVideo
      ? h("video", {
          class: "image-viewer-image",
          src: `/api/files/${item.file.id}?inline=1`,
          controls: true,
          autoplay: true,
          playsinline: true,
          preload: "metadata",
        })
      : h("img", {
          class: "image-viewer-image",
          src: `/api/files/${item.file.id}?inline=1`,
          alt: item.file.name,
          draggable: false,
        });
    const prev = h("button", {
      class: "image-viewer-nav image-viewer-prev",
      type: "button",
      title: "Previous media",
      "aria-label": "Previous media",
      disabled: index === 0,
      hidden: available.length < 2,
      onclick: () => navigate(-1),
    }, icon("back"));
    const next = h("button", {
      class: "image-viewer-nav image-viewer-next",
      type: "button",
      title: "Next media",
      "aria-label": "Next media",
      disabled: index >= available.length - 1,
      hidden: available.length < 2,
      onclick: () => navigate(1),
    }, icon("back"));
    stage.replaceChildren(media, prev, next);
    toolbar.replaceChildren(
      h("button", {
        class: "image-viewer-back",
        type: "button",
        title: "Back to chat",
        "aria-label": "Back to chat",
        onclick: close,
      }, icon("back")),
      h("span", { class: "image-viewer-title" }, item.file.name),
      h("span", { class: "image-viewer-count" }, `${index + 1} / ${available.length}`),
      h("button", {
        class: "icon-btn image-viewer-info-toggle",
        type: "button",
        title: "Media information",
        "aria-label": "Media information",
        "aria-expanded": String(infoOpen),
        onclick: () => { infoOpen = !infoOpen; info.hidden = !infoOpen; renderInfo(); },
      }, h("span", { class: "image-viewer-info-icon", "aria-hidden": "true" }, "i"))
    );
    renderInfo();
    const reply = h("input", {
      class: "image-viewer-reply-bubble",
      type: "text",
      placeholder: "Reply to this media…",
      readonly: true,
      "aria-label": "Reply to this media",
      onclick: selectReplyTarget,
      onkeydown: (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); selectReplyTarget(); } },
    });
    const download = h("a", {
      class: "image-viewer-download",
      href: `/api/messages/${item.id}/download`,
      download: "",
      title: available.length > 1 ? "Download all media in this group" : "Download media",
      "aria-label": available.length > 1 ? "Download all media" : "Download media",
    }, icon("download"), h("span", {}, available.length > 1 ? "Download all" : "Download"));
    footer.replaceChildren(reply, download);
  };
  const renderInfo = () => {
    const item = available[index];
    info.replaceChildren(
      h("b", {}, item.file.name),
      h("span", {}, `Type: ${item.file.mime || item.attachment_mime || "Media"}`),
      h("span", {}, `Size: ${fmtSize(item.file.size)}`),
      h("span", {}, `Sent: ${new Date(item.created_at * 1000).toLocaleString()}`),
      h("span", {}, `Sender: @${item.username || "unknown"}`)
    );
    info.hidden = !infoOpen;
  };

  viewer.append(toolbar, stage, info, footer);
  viewer.addEventListener("wheel", preventScroll, { passive: false });
  viewer.addEventListener("touchmove", (event) => {
    if (event.target === viewer || event.target === stage) event.preventDefault();
  }, { passive: false });
  document.addEventListener("keydown", onKeyDown);
  document.documentElement.style.overflow = "hidden";
  document.body.style.overflow = "hidden";
  document.body.append(viewer);
  render();
  viewer.focus({ preventScroll: true });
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
    // Consecutive images and videos from one sender are presented as one gallery.
    const isMedia = (item) => Boolean(item?.file &&
      (item.file.image || item.file.mime?.startsWith("image/") || item.file.mime?.startsWith("video/")));
    if (isMedia(first)) {
      let end = i + 1;
      while (end < list.length && list[end].user_id === first.user_id && isMedia(list[end]) &&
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
                (m.file.mime?.startsWith("video/")
                  ? h("video", { class: "gallery-tile-media", muted: true, playsinline: true, preload: "metadata", src: `/api/files/${m.file.id}?inline=1` })
                  : h("img", { class: "gallery-tile-media", loading: "lazy", src: `/api/files/${m.file.id}?inline=1`, alt: m.file.name, onerror: (e) => {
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
                    } })),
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

async function setReplyTarget(m) {
  const targetGroupId = Number(m?.group_id);
  if (!Number.isSafeInteger(targetGroupId) || targetGroupId <= 0) {
    toast("This message is not linked to an available conversation.");
    return;
  }
  if (Number(state.activeId) !== targetGroupId) {
    if (!state.groups.some((group) => Number(group.id) === targetGroupId)) {
      toast("You are no longer a member of the conversation containing this message.");
      return;
    }
    await selectGroup(targetGroupId);
  }
  const group = activeGroup();
  if (!group || Number(group.id) !== targetGroupId || !group.can_post) {
    toast("You can't reply in this read-only conversation.");
    return;
  }
  state.replyTo = m;
  renderConvo();
  renderRows();
  $(".composer textarea")?.focus();
}

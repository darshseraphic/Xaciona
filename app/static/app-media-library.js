"use strict";

async function renderMediaLibrary({ direction = 0 } = {}) {
  const pane = $("#convo");
  if (!pane) return;
  const requestId = ++state.mediaRequestId;
  const kind = state.mediaTab;
  const tabs = [
    ["media", "Media"],
    ["docs", "Docs"],
    ["links", "Links"],
  ];
  const activeIndex = Math.max(0, tabs.findIndex(([id]) => id === kind));
  const contentClass = ["media-library-content", direction > 0 ? "media-slide-from-right" : direction < 0 ? "media-slide-from-left" : ""].filter(Boolean).join(" ");
  const content = h("div", { class: contentClass, id: "media-library-content" },
    h("div", { class: "media-library-loading", role: "status" }, "Loading shared items…"));

  let view = pane.querySelector(".media-library-view");
  if (view) {
    // Keep the category capsule in the DOM so its active indicator can slide
    // smoothly between Media, Docs and Links.
    const tabNav = view.querySelector(".media-library-tabs");
    if (tabNav) {
      tabNav.dataset.activeIndex = String(activeIndex);
      [...tabNav.querySelectorAll(".media-library-tab")].forEach((button, index) => {
        const active = index === activeIndex;
        button.classList.toggle("active", active);
        button.setAttribute("aria-pressed", active ? "true" : "false");
      });
    }
    const oldContent = view.querySelector("#media-library-content");
    if (oldContent) oldContent.replaceWith(content);
  } else {
    const tabButtons = tabs.map(([id, label]) => h("button", {
      class: "filter-tab media-library-tab" + (kind === id ? " active" : ""),
      type: "button",
      "aria-pressed": kind === id ? "true" : "false",
      onclick: () => {
        if (state.mediaTab === id) return;
        const previousIndex = tabs.findIndex(([tabId]) => tabId === state.mediaTab);
        const nextIndex = tabs.findIndex(([tabId]) => tabId === id);
        state.mediaTab = id;
        renderAppNavigation();
        renderMediaLibrary({ direction: nextIndex > previousIndex ? 1 : -1 });
      },
    }, label));
    const tabNav = h("nav", {
      class: "filter-tabs media-library-tabs",
      "aria-label": "Shared content categories",
      "data-active-index": String(activeIndex),
    }, ...tabButtons);
    view = h("section", { class: "media-library-view", "aria-label": "Shared media and files" },
      h("header", { class: "media-library-head" },
        h("div", { class: "media-library-heading" },
          h("h1", {}, "Media"),
          h("p", {}, "Media from all chats")),
        tabNav),
      content);
    pane.replaceChildren(view);
  }

  let page = state.mediaPages?.[kind];
  if (!page?.loaded) {
    try {
      const data = await api(`/api/media?kind=${encodeURIComponent(kind)}&limit=200`);
      if (requestId !== state.mediaRequestId || state.workspaceSection !== "media" || state.view === "settings") return;
      page = state.mediaPages[kind] = {
        loaded: true,
        items: data.items || [],
        hasMore: Boolean(data.has_more),
        nextBefore: data.next_before || null,
        loading: false,
      };
    } catch (error) {
      if (requestId !== state.mediaRequestId) return;
      content.replaceChildren(
        h("div", { class: "media-library-empty" },
          h("b", {}, "Couldn't load shared items"),
          h("p", {}, error.message || "Please try again."),
          h("button", { class: "btn", type: "button", onclick: () => { state.mediaPages[kind] = null; renderMediaLibrary(); } }, "Retry")));
      return;
    }
  }
  if (requestId !== state.mediaRequestId || state.workspaceSection !== "media" || state.view === "settings") return;
  renderMediaLibraryPage(content, kind, page);
}

function renderMediaLibraryPage(container, kind, page) {
  if (kind === "media") renderMediaItems(container, page.items);
  else if (kind === "docs") renderDocumentItems(container, page.items);
  else renderLinkItems(container, page.items);
  if (page.hasMore) {
    const loadMore = h("button", {
      class: "btn media-library-load-more",
      type: "button",
      disabled: Boolean(page.loading),
      onclick: () => loadMoreMediaLibraryItems(kind),
    }, page.loading ? "Loading…" : "Load more");
    container.append(loadMore);
  }
}

async function loadMoreMediaLibraryItems(kind) {
  const page = state.mediaPages?.[kind];
  if (!page || !page.hasMore || page.loading || !page.nextBefore) return;
  page.loading = true;
  renderMediaLibrary();
  try {
    const data = await api(`/api/media?kind=${encodeURIComponent(kind)}&limit=200&before_id=${encodeURIComponent(page.nextBefore)}`);
    if (state.mediaPages[kind] !== page) return;
    page.loading = false;
    if (state.workspaceSection !== "media" || state.mediaTab !== kind) return;
    const existing = new Set(page.items.map((item) => `${item.id}:${item.file?.id || item.url || ""}`));
    for (const item of data.items || []) {
      const key = `${item.id}:${item.file?.id || item.url || ""}`;
      if (!existing.has(key)) page.items.push(item);
    }
    page.hasMore = Boolean(data.has_more);
    page.nextBefore = data.next_before || null;
    page.loading = false;
    renderMediaLibrary();
  } catch (error) {
    if (state.mediaPages[kind] !== page) return;
    page.loading = false;
    if (state.workspaceSection === "media" && state.mediaTab === kind && state.view !== "settings") {
      toast(error.message || "Couldn't load more shared items.");
      renderMediaLibrary();
    }
  }
}

function mediaDateLabel(timestamp) {
  return dayLabel(timestamp);
}

function renderMediaItems(container, items) {
  if (!items.length) {
    container.replaceChildren(h("div", { class: "media-library-empty" },
      h("span", { class: "media-library-empty-icon" }, icon("media")),
      h("b", {}, "No photos or videos yet"),
      h("p", {}, "Photos and videos shared in your conversations will appear here.")));
    return;
  }
  const groups = new Map();
  for (const item of items) {
    const label = mediaDateLabel(item.created_at);
    if (!groups.has(label)) groups.set(label, []);
    groups.get(label).push(item);
  }
  const sections = [];
  for (const [label, groupItems] of groups) {
    const tiles = groupItems.map((item) => {
      const index = items.findIndex((candidate) => candidate.id === item.id);
      const isVideo = String(item.file?.mime || "").startsWith("video/");
      const preview = isVideo
        ? h("video", { class: "media-library-thumb", src: `/api/files/${encodeURIComponent(item.file.id)}?inline=1`, muted: true, playsinline: true, preload: "metadata" })
        : h("img", { class: "media-library-thumb", src: `/api/files/${encodeURIComponent(item.file.id)}?inline=1`, alt: item.file.name, loading: "lazy", decoding: "async" });
      return h("button", {
        class: "media-library-tile",
        type: "button",
        title: `${item.file.name} · ${item.group_title}`,
        onclick: () => openImageGallery(items, index),
      },
        preview,
        isVideo && h("span", { class: "media-library-video-badge" }, "VIDEO"),
        h("span", { class: "media-library-tile-caption" },
          h("b", {}, item.display_name || `@${item.username || "user"}`),
          h("small", {}, item.group_title || "Conversation")));
    });
    sections.push(h("section", { class: "media-library-date-section" },
      h("h2", {}, label),
      h("div", { class: "media-library-grid" }, ...tiles)));
  }
  container.replaceChildren(...sections);
}

function documentBadge(item) {
  const filename = String(item.file?.name || "file");
  const extension = filename.includes(".") ? filename.split(".").pop().slice(0, 8).toUpperCase() : "FILE";
  return h("span", { class: "media-document-icon" }, icon("file"), h("small", {}, extension));
}

function renderDocumentItems(container, items) {
  if (!items.length) {
    container.replaceChildren(h("div", { class: "media-library-empty" },
      h("span", { class: "media-library-empty-icon" }, icon("file")),
      h("b", {}, "No documents or files yet"),
      h("p", {}, "Documents, archives, audio and other shared files will appear here.")));
    return;
  }
  const list = h("div", { class: "media-document-grid" }, ...items.map((item) => h("a", {
    class: "media-document-card",
    href: `/api/files/${encodeURIComponent(item.file.id)}`,
    download: item.file.name,
    title: `Download ${item.file.name}`,
  },
    documentBadge(item),
    h("span", { class: "media-document-details" },
      h("b", {}, item.file.name),
      h("small", {}, `${fmtSize(item.file.size)} · ${item.group_title || "Conversation"}`),
      h("small", {}, `${item.display_name || `@${item.username}`} · ${new Date(item.created_at * 1000).toLocaleDateString()}`)),
    h("span", { class: "media-document-download", "aria-hidden": "true" }, icon("download")))));
  container.replaceChildren(list);
}

function renderLinkItems(container, items) {
  if (!items.length) {
    container.replaceChildren(h("div", { class: "media-library-empty" },
      h("span", { class: "media-library-empty-icon" }, icon("link")),
      h("b", {}, "No links yet"),
      h("p", {}, "Links shared in your conversations will appear here.")));
    return;
  }
  const rows = items.map((item) => h("article", { class: "media-link-card" },
    h("span", { class: "media-link-icon" }, icon("link")),
    h("div", { class: "media-link-details" },
      h("a", { href: item.url, target: "_blank", rel: "noopener noreferrer", referrerpolicy: "no-referrer" }, item.url),
      h("small", {}, `${item.display_name || `@${item.username}`} · ${item.group_title || "Conversation"} · ${new Date(item.created_at * 1000).toLocaleDateString()}`))));
  container.replaceChildren(h("div", { class: "media-link-list" }, ...rows));
}

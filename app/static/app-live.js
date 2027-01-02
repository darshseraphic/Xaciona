"use strict";

function setNet(ok) {
  const n = $("#net");
  if (!n) return;
  n.classList.toggle("offline", !ok);
  n.textContent = ok ? "This network only" : "Reconnecting to the server";
}

// Pub/Sub can lose notifications during outages. Refresh the active history
// from its newest page through the oldest cached message, including deletions.
let liveSyncInProgress = false;
async function syncLiveState() {
  if (liveSyncInProgress || !state.user) return;
  liveSyncInProgress = true;
  try {
    const previousGroup = state.activeId;
    await Promise.all([refreshGroups(), refreshUsers()]);
    if (previousGroup && !state.activeId) {
      state.msgs.delete(previousGroup);
      state.hasMore.delete(previousGroup);
      renderConvo();
    }
    const gid = state.activeId;
    if (gid) {
      const cached = state.msgs.get(gid) || [];
      const cachedIds = new Set(cached.map(m => m.id));
      const oldest = cached[0]?.id || 0;
      const fresh = [];
      let before, more = true;
      while (more) {
        const query = before ? `?before=${before}&limit=200` : "?limit=200";
        const page = await api(`/api/groups/${gid}/messages${query}`);
        fresh.push(...page.messages);
        more = page.has_more && page.messages.length > 0;
        const first = page.messages[0]?.id;
        if (!more || !oldest || first <= oldest) break;
        before = first;
      }
      if (state.activeId !== gid) return;
      fresh.sort((a, b) => a.id - b.id);
      const low = more ? (fresh[0]?.id || 0) : 0;
      const high = fresh[fresh.length - 1]?.id || 0;
      const newer = (state.msgs.get(gid) || []).filter(m => (m.id > high && !cachedIds.has(m.id)) || m.id < low);
      state.msgs.set(gid, mergeById(newer, fresh));
      state.hasMore.set(gid, more);
      renderRows();
      await loadMembers(gid);
    }
    if (state.user?.is_admin) await syncAdminJoinRequests(false);
  } catch { /* Retry on the next interval or reconnect. */ }
  finally { liveSyncInProgress = false; }
}

function connectSocket() {
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  state.ws = ws;
  let ping = null, sync = null;
  ws.onopen = async () => {
    state.retry = 0; setNet(true);
    ping = setInterval(() => ws.readyState === 1 && ws.send('{"type":"ping"}'), 25000);
    if (state.activeId) {                                   // catch up on anything missed while offline
      await loadHistory(state.activeId);
      renderRows(); scrollDown(false);
    }
    refreshGroups().catch(() => {});
  };
  ws.onmessage = (ev) => {
    let msg; try { msg = JSON.parse(ev.data); } catch { return; }
    if (msg.type === "sync_enabled") {
      if (!sync) sync = setInterval(() => { if (!document.hidden) syncLiveState(); }, 30000);
      syncLiveState();
    }
    else if (msg.type === "message") onIncoming(msg.message);
    else if (msg.type === "message_refresh") {
      if (msg.group_id === state.activeId) refreshMessageData(msg.group_id).catch(() => {});
    }
    else if (msg.type === "error") toast(msg.message);
    else if (msg.type === "presence") { state.online = new Set(msg.online.filter((id) => userById(id)?.can_see_activity)); renderRail(); renderSub(); renderMembers(); }
    else if (msg.type === "groups_changed") refreshGroups().then(() => { if (!activeGroup()) { renderConvo(); } else renderMembers(); });
    else if (msg.type === "members_changed") { if (msg.group_id === state.activeId) loadMembers(msg.group_id); }
    else if (msg.type === "join_request" && state.user?.is_admin) {
      state.seenJoinRequestIds.delete(msg.request.id);
      queueJoinNotification(msg.request);
      syncAdminJoinRequests(false).catch(() => {});
    }
    else if (msg.type === "join_requests_changed" && state.user?.is_admin) {
      syncAdminJoinRequests(false).catch(() => {});
    }
    else if (msg.type === "users_changed") {
      clearAvatarImageCache();
      Promise.all([refreshUsers(), refreshGroups()]).then(() => {
        if (state.view === "settings") { renderRail(); renderSettingsMain(); }
        else if (activeGroup()) {
          const sc = $("#messages")?.scrollTop || 0;
          renderConvo(); renderRows();
          if ($("#messages")) $("#messages").scrollTop = sc;
        }
        renderMembers();
      });
    }
  };
  ws.onclose = async () => {
    clearInterval(ping);
    clearInterval(sync);
    if (state.closing || state.ws !== ws || !state.user) return;
    setNet(false);
    try { await api("/api/me", { quiet401: true }); }       // still signed in? then it's just the network
    catch (e) { if (e.status === 401) { signedOut(); return; } }
    state.retry++;
    setTimeout(() => { if (!state.closing && state.user) connectSocket(); }, Math.min(1000 * state.retry, 10000));
  };
}

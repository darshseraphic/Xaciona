"use strict";

async function loadMembers(gid) {
  try {
    state.members.set(gid, await api(`/api/groups/${gid}/members`));
    const group = state.groups.find((item) => item.id === gid);
    if (group?.can_manage) {
      try { state.memberEvents.set(gid, await api(`/api/groups/${gid}/member-events`)); }
      catch { state.memberEvents.set(gid, []); }
    } else state.memberEvents.set(gid, []);
    if (gid === state.activeId) { renderSub(); renderMembers(); }
  } catch { /* group may have just been removed */ }
}

function toggleMembers() {
  state.membersOpen = !state.membersOpen;
  renderMembers();
}

function renderMembers() {
  const panel = $("#members"), app = $("#app"), g = activeGroup();
  if (!panel) return;
  const show = state.membersOpen && g && g.kind !== "dm";
  panel.classList.toggle("hidden", !show);
  app.classList.toggle("members-open", !!show);
  if (!show) return;
  const members = state.members.get(g.id) || [];
  const roleLabel = { admin: "Admin", member: "", readonly: "Read only" };
  const rows = members.map((m) => {
    const online = h("span", { class: "dot" + (state.online.has(m.id) ? " on" : ""), title: state.online.has(m.id) ? "Online" : "Offline" });
    if (!g.can_manage) {
      return h("div", { class: "mrow" }, online, h("span", { class: "mname" }, m.display_name), h("span", { class: "role" }, roleLabel[m.role]));
    }
    const sel = h("select", { "aria-label": "Role for " + m.display_name, onchange: () => setRole(g.id, m.id, sel.value) },
      ...["member", "admin", "readonly"].map((r) => h("option", { value: r, selected: r === m.role }, { member: "Member", admin: "Admin", readonly: "Read only" }[r])));
    return h("div", { class: "mrow" }, online, h("span", { class: "mname" }, m.display_name), sel,
      h("button", { class: "btn small danger", title: "Remove " + m.display_name, onclick: () => removeMember(g.id, m.id, m.display_name) }, "Remove"));
  });
  const parts = [h("h3", {}, `Members (${members.length})`, h("button", { class: "btn small", onclick: toggleMembers }, "Close")), ...rows];
  if (g.can_manage) {
    const events = state.memberEvents.get(g.id) || [];
    if (events.length) {
      parts.push(h("section", { class: "group-member-events" },
        h("h4", {}, "Recent membership activity"),
        ...events.slice(0, 10).map((event) => h("div", { class: "group-member-event" },
          h("span", {}, `@${event.username_snapshot} ${event.event_type === "member_left" ? "left the group" : "was removed"}`),
          h("time", {}, new Date(event.created_at * 1000).toLocaleString())))));
    }
    const inGroup = new Set(members.map((m) => m.id));
    const candidates = state.users.filter((u) => !inGroup.has(u.id) && u.is_active !== false);
    if (candidates.length) {
      const who = h("select", { "aria-label": "Person to add" }, ...candidates.map((u) => h("option", { value: u.id }, `${u.display_name} (@${u.username})`)));
      const role = h("select", { "aria-label": "Role" }, h("option", { value: "member" }, "Member"), h("option", { value: "readonly" }, "Read only"), h("option", { value: "admin" }, "Admin"));
      parts.push(h("div", { class: "addmember" }, who, role,
        h("button", { class: "btn primary small", onclick: () => setRole(g.id, Number(who.value), role.value) }, "Add to group")));
    }
  }
  parts.push(h("div", { class: "addmember" }, h("button", { class: "btn small danger", onclick: () => removeMember(g.id, state.user.id, "yourself", true) }, "Leave this group")));
  panel.replaceChildren(...parts);
}

async function setRole(gid, uid, role) {
  try { await api(`/api/groups/${gid}/members/${uid}`, { method: "PUT", json: { role } }); await loadMembers(gid); }
  catch (e) { toast(e.message); loadMembers(gid); }
}
async function removeMember(gid, uid, name, self = false) {
  const accepted = await confirmDialog(self ? "Leave group" : "Remove member",
    self ? "Leave this group? You'll need an admin to add you back." : `Remove ${name} from this group?`,
    self ? "Leave group" : "Remove", true);
  if (!accepted) return;
  try {
    if (self) {
      await api(`/api/groups/${gid}/exit`, { method: "POST", json: {} });
      state.activeId = null; state.msgs.delete(gid); $("#app")?.classList.remove("chat-open"); renderConvo();
      await refreshGroups();
    } else {
      await api(`/api/groups/${gid}/members/${uid}`, { method: "DELETE" });
      await loadMembers(gid);
    }
  }
  catch (e) { toast(e.message); }
}

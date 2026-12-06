"use strict";

function openNewChat() {
  dialog("Start a chat", (body, close) => {
    const filter = h("input", { type: "text", placeholder: "Search by name", "aria-label": "Search people" });
    const list = h("div");
    const draw = () => {
      const q = filter.value.trim().toLowerCase();
      const people = state.users.filter((u) => u.id !== state.user.id && u.is_active !== false
        && (u.display_name + " " + u.username).toLowerCase().includes(q));
      list.replaceChildren(...(people.length ? people.map((u) => h("div", { class: "row" },
        avatar(u.display_name, u.id, u.avatar_url, u.bio),
        h("span", { class: "grow user-choice-copy" },
          h("span", { class: "user-choice-name" }, u.display_name, " ", h("span", { class: "muted" }, "@" + u.username)),
          u.bio && h("span", { class: "user-choice-bio" }, u.bio)),
        h("span", { class: "dot" + (state.online.has(u.id) ? " on" : "") }),
        h("button", {
          class: "btn small primary chat-start-button" + (u.can_start_chat === false ? " unavailable" : ""),
          type: "button",
          disabled: u.can_start_chat === false,
          title: u.can_start_chat === false ? "A direct chat is unavailable with this account" : "Start a direct chat",
          "aria-label": u.can_start_chat === false ? `Chat unavailable with ${u.display_name}` : `Start chat with ${u.display_name}`,
          onclick: async () => {
            try { const g = await api("/api/dm", { method: "POST", json: { user_id: u.id } }); close(); await refreshGroups(); selectGroup(g.id); }
            catch (e) { toast(e.message); }
          },
        }, "Chat")))
        : [h("p", { class: "muted" }, "No one matches that search.")]));
    };
    filter.addEventListener("input", draw);
    body.append(h("label", { class: "field" }, h("span", {}, "Who do you want to talk to?"), filter), list);
    draw(); setTimeout(() => filter.focus(), 0);
  });
}

function openNewGroup() {
  dialog("New group", (body, close) => {
    const err = h("p", { class: "error", role: "alert" });
    const name = h("input", { type: "text", required: true, maxlength: "60", placeholder: "Group name" });
    const bio = h("textarea", { rows: "4", maxlength: "30000", placeholder: "What is this group about? (Optional)" });
    const bioCount = h("small", { class: "group-bio-count muted" }, "0 / 500 words");
    const avatarPreview = h("span", { class: "group-image-preview" }, "G");
    const avatarData = { value: null };
    const imageInput = h("input", { type: "file", accept: "image/png,image/jpeg,image/gif,image/webp", hidden: true, "aria-label": "Choose group image" });
    const chooseImage = h("button", { class: "btn small", type: "button", onclick: () => imageInput.click() }, "Choose group image");
    const removeImage = h("button", { class: "btn small", type: "button", hidden: true }, "Remove image");
    imageInput.addEventListener("change", async () => {
      const file = imageInput.files?.[0];
      if (!file) return;
      if (file.size > 5 * 1024 * 1024) { err.textContent = "Group images must be 5 MB or smaller."; imageInput.value = ""; return; }
      try {
        const cropped = await cropProfilePicture(file);
        if (!cropped) { imageInput.value = ""; return; }
        avatarData.value = cropped;
        avatarPreview.replaceChildren(h("img", { src: cropped, alt: "Group image preview" }));
        removeImage.hidden = false; err.textContent = "";
      } catch (error) { err.textContent = error.message; }
      finally { imageInput.value = ""; }
    });
    removeImage.addEventListener("click", () => {
      avatarData.value = null; avatarPreview.textContent = "G"; removeImage.hidden = true;
    });
    const updateBioCount = () => {
      const count = bio.value.trim() ? bio.value.trim().split(/\s+/).length : 0;
      bioCount.textContent = `${count} / 500 words`;
      bioCount.classList.toggle("over-limit", count > 500);
      return count;
    };
    bio.addEventListener("input", updateBioCount);
    const kind = (value, title, text, checked) => h("label", {}, h("input", { type: "radio", name: "kind", value, checked }), h("span", {}, h("b", {}, title), h("br"), h("span", { class: "muted" }, text)));
    const picks = state.users.filter((u) => u.id !== state.user.id && u.is_active !== false).map((u) =>
      h("label", {}, h("input", { type: "checkbox", value: u.username }), `${u.display_name} (@${u.username})`));
    const submit = h("button", { class: "btn primary", type: "submit" }, "Create group");
    const form = h("form", { onsubmit: async (e) => {
      e.preventDefault(); err.textContent = "";
      if (updateBioCount() > 500) { err.textContent = "Group bio must be 500 words or fewer."; bio.focus(); return; }
      submit.disabled = true;
      try {
        const g = await apiWithStepUp("/api/groups", { method: "POST", json: {
          name: name.value, kind: form.elements.kind.value,
          members: [...form.querySelectorAll(".checklist input:checked")].map((i) => i.value),
          bio: bio.value.trim(), avatar_data: avatarData.value,
        } }, "admin.group.create", `Create the server group "${name.value.trim()}".`);
        if (!g) { submit.disabled = false; return; }
        close(); await refreshGroups(); selectGroup(g.id);
      } catch (ex) { err.textContent = ex.message; submit.disabled = false; }
    } },
    h("label", { class: "field" }, h("span", {}, "Group name"), name),
    h("div", { class: "group-image-field" }, h("span", {}, "Group image"), h("div", { class: "group-image-controls" }, avatarPreview, chooseImage, removeImage, imageInput)),
    h("label", { class: "field" }, h("span", {}, "Group bio (optional, up to 500 words)"), bio, bioCount),
    h("div", { class: "choices" },
      kind("chat", "Chat group", "Everyone in the group can post.", true),
      kind("announcement", "Announcement channel", "Only group admins can post. Everyone else reads.", false)),
    h("div", { class: "field" }, h("span", {}, "Who's in it? (You can add people later.)"),
      h("div", { class: "checklist" }, picks.length ? picks : h("p", { class: "muted" }, "Add people first, then add them here."))),
    err, h("div", { class: "dlg-actions" }, h("button", { class: "btn", type: "button", onclick: close }, "Cancel"), submit));
    body.append(form); setTimeout(() => name.focus(), 0);
  });
}

function openPassword() {
  if (!state.user?.two_factor_enabled) {
    toast("Enable authenticator-app two-factor authentication before changing your password.");
    openTwoFactorSetup();
    return;
  }
  dialog("Change password", (body, close) => {
    const err = h("p", { class: "error", role: "alert" });
    const nw = h("input", { type: "password", autocomplete: "new-password", required: true, minlength: "8" });
    const again = h("input", { type: "password", autocomplete: "new-password", required: true, minlength: "8" });
    body.append(h("form", { onsubmit: async (event) => {
      event.preventDefault(); err.textContent = "";
      if (nw.value !== again.value) { err.textContent = "The new passwords don't match."; return; }
      try {
        const result = await apiWithStepUp("/api/me/password", { method: "POST", json: { new_password: nw.value } },
          "account.password.change.v2", "Change your password and sign out your other active devices.", { allowRecovery: false });
        if (!result) return;
        close(); state.ws?.close(1000, "Session credentials refreshed");
        toast("Password changed. Other devices were signed out.");
      } catch (ex) { err.textContent = ex.message; }
    } },
      h("p", { class: "muted" }, "Changing your password will rotate this session and sign out every other device."),
      h("label", { class: "field" }, h("span", {}, "New password (8 characters or more)"), nw),
      h("label", { class: "field" }, h("span", {}, "New password again"), again),
      err, h("div", { class: "dlg-actions" }, h("button", { class: "btn", type: "button", onclick: close }, "Cancel"), h("button", { class: "btn primary", type: "submit" }, "Change password"))));
    nw.focus();
  });
}

async function logoutCurrentUser() {
  try { await api("/api/logout", { method: "POST" }); } catch { /* session may already be invalid */ }
  await signedOut();
}

function openDeleteAccount() {
  if (!state.user?.two_factor_enabled) {
    toast("Enable authenticator-app two-factor authentication before deleting your account.");
    openTwoFactorSetup();
    return;
  }
  dialog("Delete account", (body, close) => {
    const warning = h("p", { class: "account-warning" },
      "This will sign you out and remove your profile details and account access. Historical chat messages remain in conversations as messages from Deleted User.");
    const confirmation = h("input", { type: "text", required: true, autocomplete: "off", autocapitalize: "characters", spellcheck: "false", placeholder: "Type DELETE" });
    const error = h("p", { class: "error", role: "alert", "aria-live": "polite" });
    const submit = h("button", { class: "btn danger-btn", type: "submit", disabled: true }, "CONFIRM");
    const validate = () => { submit.disabled = confirmation.value !== "DELETE"; };
    confirmation.addEventListener("input", validate);
    body.append(h("form", { onsubmit: async (event) => {
      event.preventDefault(); error.textContent = "";
      if (confirmation.value !== "DELETE") { error.textContent = 'Type "DELETE" exactly to continue.'; return; }
      submit.disabled = true;
      try {
        const result = await apiWithStepUp("/api/me/delete", { method: "POST", json: { confirmation: confirmation.value } },
          "account.delete.v2", "Permanently delete your XACIONA account. Verification requires your password, current authenticator code and one unused recovery code.", { requireRecoveryAndCode: true, allowRecovery: false });
        if (!result) { validate(); return; }
        close(); await signedOut();
      } catch (ex) { error.textContent = ex.message; validate(); }
    } }, warning,
    h("label", { class: "field" }, h("span", {}, 'Type "DELETE" to confirm'), confirmation),
    h("p", { class: "muted" }, "Deletion requires your current password, a fresh authenticator code and one unused recovery code. One recovery code will be consumed."),
    error, h("div", { class: "dlg-actions" }, h("button", { class: "btn", type: "button", onclick: close }, "Cancel"), submit)));
    confirmation.focus();
  });
}


function openAdmin() {
  dialog("People and groups", (body) => {
    const render = async () => {
      let users, groups;
      try { [users, groups] = await Promise.all([api("/api/users"), api("/api/admin/groups")]); } catch (e) { toast(e.message); return; }
      state.users = users;
      const patch = async (u, json, okText) => {
        try {
          const result = await apiWithStepUp(`/api/admin/users/${u.id}`, { method: "PATCH", json },
            `admin.account.update:${u.id}`, `Update the account settings for @${u.username}.`);
          if (!result) return;
          if (okText) toast(okText); await render();
        } catch (e) { toast(e.message); }
      };
      const err = h("p", { class: "error", role: "alert" });
      const un = h("input", { type: "text", required: true, autocapitalize: "off", spellcheck: "false" });
      const dn = h("input", { type: "text" });
      const pw = h("input", { type: "password", required: true, autocomplete: "new-password" });
      const add = h("form", { onsubmit: async (e) => {
        e.preventDefault(); err.textContent = "";
        try {
          const result = await apiWithStepUp("/api/admin/users", { method: "POST", json: { username: un.value, display_name: dn.value, password: pw.value, is_admin: false } },
            "admin.account.create", `Create the member account @${un.value.trim()}.`);
          if (!result) return;
          toast("Person added as a member. They must enable 2FA before you can promote them to administrator."); await render();
        } catch (ex) { err.textContent = ex.message; }
      } },
      h("label", { class: "field" }, h("span", {}, "Username"), un),
      h("label", { class: "field" }, h("span", {}, "Name shown in chat"), dn),
      h("label", { class: "field" }, h("span", {}, "Temporary password (8 characters or more)"), pw),
      h("p", { class: "muted" }, "New accounts are created as members. Enable authenticator 2FA on an account before promoting it to global administrator."),
      err, h("button", { class: "btn primary", type: "submit" }, "Add person"));

      const people = users.map((u) => h("div", { class: "row" },
        h("span", { class: "grow" }, u.display_name, " ", h("span", { class: "muted" }, "@" + u.username), " ",
          u.is_admin && h("span", { class: "tag" }, "Admin"),
          u.two_factor_enabled && h("span", { class: "tag" }, "2FA enabled"),
          u.is_active === false && h("span", { class: "tag warn" }, "Deactivated")),
        h("button", { class: "btn small", type: "button", onclick: () => openAdminResetPassword(u, render) }, "Change password"),
        u.id !== state.user.id && h("button", { class: "btn small", disabled: !u.is_admin && !u.two_factor_enabled, title: !u.is_admin && !u.two_factor_enabled ? "This member must enable 2FA first" : "Change administrator role", onclick: () => patch(u, { is_admin: !u.is_admin }) }, u.is_admin ? "Remove admin" : (u.two_factor_enabled ? "Make admin" : "Enable 2FA first")),
        u.id !== state.user.id && h("button", { class: "btn small danger", onclick: () => patch(u, { is_active: u.is_active === false }) }, u.is_active === false ? "Reactivate" : "Deactivate")));

      const groupRows = groups.map((g) => h("div", { class: "row" },
        h("span", { class: "grow" }, g.name, " ", h("span", { class: "muted" }, `${g.members} members`), " ", g.kind === "announcement" && h("span", { class: "tag warn" }, "Announcements")),
        g.name !== "General" && h("button", { class: "btn small danger", onclick: async () => {
          if (!await confirmDialog("Delete group", `Delete "${g.name}" with all its messages and files? This can't be undone.`, "Delete group", true)) return;
          try {
            const result = await apiWithStepUp(`/api/groups/${g.id}`, { method: "DELETE" },
              `admin.group.delete:${g.id}`, `Delete the server group "${g.name}" and its messages and files.`);
            if (!result) return;
            await refreshGroups(); renderConvo(); await render();
          } catch (e) { toast(e.message); }
        } }, "Delete")));

      body.replaceChildren(h("h3", {}, "Add a person"), add, h("h3", {}, "People"), ...people, h("h3", {}, "Groups"), ...groupRows);
    };
    render();
  });
}

boot();

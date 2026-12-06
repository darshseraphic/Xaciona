"use strict";

async function boot() {
  let authenticatedUser;
  try {
    authenticatedUser = await api("/api/me", { quiet401: true });
  } catch (error) {
    // Only a definitive 401 means the user is signed out. A transient network,
    // server, or startup error must never redirect a valid session to signup.
    if (error?.status !== 401) {
      renderStartupRecovery(error);
      return;
    }
    try { await api("/api/setup-status"); } catch { /* auth screen remains available */ }
    renderAuth();
    return;
  }
  state.user = authenticatedUser;
  try { await startApp(); }
  catch (error) { renderStartupRecovery(error); }
}

function renderStartupRecovery(error) {
  document.title = "XACIONA · Reconnecting";
  const card = h("section", { class: "auth-card startup-recovery-card" },
    h("h1", { class: "auth-title" }, "Couldn't load XACIONA"),
    h("p", { class: "muted" }, error?.message || "Your sign-in session is still active. XACIONA could not finish loading."),
    h("button", { class: "btn primary", type: "button", onclick: () => boot() }, "Try again"),
    h("button", { class: "auth-link", type: "button", onclick: async () => {
      try { await api("/api/logout", { method: "POST" }); } catch { /* session may already be expired */ }
      await signedOut();
    } }, "Sign out"));
  $("#root").replaceChildren(h("main", { class: "auth" }, card));
}

function renderAuth() {
  document.title = "Log into XACIONA";
  let pendingToken = "";
  try { pendingToken = sessionStorage.getItem("xaciona-pending-request") || ""; } catch { /* storage can be disabled */ }
  let mode = pendingToken ? "pending" : "login";
  let signupStage = "credentials";
  let credentials = { username: "", password: "", confirm: "" };
  let avatarData = "";
  let pendingStatus = { status: "pending", denied_count: 0, data_purged: false };
  let pendingPollTimer = null;
  const card = h("section", { class: "auth-card" });

  const makePasswordControl = (input, label) => h("label", { class: "field password-field" },
    h("span", {}, label),
    h("span", { class: "password-control" }, input,
      h("button", { class: "icon-btn password-eye", type: "button", title: "Show password", "aria-label": "Show password", onclick: (e) => {
        const visible = input.type === "password";
        input.type = visible ? "text" : "password";
        e.currentTarget.setAttribute("aria-label", visible ? "Hide password" : "Show password");
        e.currentTarget.title = visible ? "Hide password" : "Show password";
      } }, icon("eye"))));

  const stopPendingPoll = () => { if (pendingPollTimer) clearTimeout(pendingPollTimer); pendingPollTimer = null; };
  const schedulePendingPoll = () => {
    stopPendingPoll();
    if (mode !== "pending" || !pendingToken) return;
    pendingPollTimer = setTimeout(async () => {
      try {
        const next = await api("/api/join-request/status", { method: "POST", quiet401: true, json: { request_token: pendingToken } });
        const changed = next.status !== pendingStatus.status || next.denied_count !== pendingStatus.denied_count || next.data_purged !== pendingStatus.data_purged;
        pendingStatus = next;
        if (changed) render(); else schedulePendingPoll();
      } catch (error) {
        pendingStatus = { ...pendingStatus, status: "missing", data_purged: true };
        render();
      }
    }, 4500);
  };

  const render = () => {
    stopPendingPoll();
    const err = h("p", { class: "error", role: "alert", "aria-live": "polite" });
    let title = mode === "signup" ? "Create your XACIONA account" : "Log into XACIONA";
    let form;

    if (mode === "pending") {
      const status = pendingStatus.status;
      if (status === "approved") {
        title = "Request approved";
        form = h("div", { class: "join-status-panel" },
          h("div", { class: "join-status-mark approved" }, "✓"),
          h("h2", {}, "You're approved!"),
          h("p", {}, "The administrator approved your request. You can now sign in with the username and password you created."),
          h("button", { class: "btn primary", type: "button", onclick: () => { try { sessionStorage.removeItem("xaciona-pending-request"); } catch {} pendingToken = ""; mode = "login"; render(); } }, "Go to Login"));
      } else if (pendingStatus.data_purged || status === "missing") {
        title = "Request closed";
        form = h("div", { class: "join-status-panel" },
          h("div", { class: "join-status-mark denied" }, "!"),
          h("h2", {}, "Your request was denied three times."),
          h("p", {}, "Your submitted profile picture and profile details have been removed. Please contact the server administrator for next steps."),
          h("button", { class: "btn", type: "button", onclick: () => { try { sessionStorage.removeItem("xaciona-pending-request"); } catch {} pendingToken = ""; mode = "login"; render(); } }, "Back to Login"));
      } else if (status === "denied") {
        title = "Request not approved";
        form = h("div", { class: "join-status-panel" },
          h("div", { class: "join-status-mark denied" }, "×"),
          h("h2", {}, "Sorry, the admin rejected your request :("),
          h("p", {}, `You can send the same request again. Rejections: ${pendingStatus.denied_count} of 3.`),
          h("button", { class: "btn primary", type: "button", onclick: async (event) => {
            const button = event.currentTarget; button.disabled = true;
            try { await api("/api/join-request/resubmit", { method: "POST", json: { request_token: pendingToken } }); pendingStatus = { ...pendingStatus, status: "pending" }; render(); }
            catch (ex) { err.textContent = ex.message; button.disabled = false; }
          } }, "Send Again?"), err);
      } else {
        title = "Request is sent";
        form = h("div", { class: "join-status-panel" },
          h("div", { class: "join-status-mark waiting" }, "…"),
          h("h2", {}, "Request is sent"),
          h("p", {}, "Your request is waiting for administrator review. You'll be able to log in after an admin approves it."),
          h("p", { class: "join-status-note" }, "You can leave this page open; XACIONA will check for an update automatically."),
          h("button", { class: "btn", type: "button", onclick: () => { stopPendingPoll(); mode = "login"; render(); } }, "Back to Login"));
      }
      card.replaceChildren(h("h1", { class: "auth-title auth-twofactor-title" }, title), form);
      schedulePendingPoll();
      return;
    }

    if (mode === "twofactor") {
      title = "Verify it's you";
      let recoveryMode = false;
      const code = h("input", { type: "text", inputmode: "numeric", autocomplete: "one-time-code", maxlength: "6", minlength: "6", pattern: "[0-9]{6}", required: true, placeholder: "000000", "aria-label": "6-digit authenticator code" });
      const factorLabel = h("span", {}, "Authenticator code");
      const toggleRecovery = h("button", { class: "auth-link auth-recovery-toggle", type: "button" }, "Use a recovery code instead");
      const submit = h("button", { class: "btn primary", type: "submit" }, "Verify and Sign In");
      toggleRecovery.addEventListener("click", () => {
        recoveryMode = !recoveryMode;
        factorLabel.textContent = recoveryMode ? "One-time recovery code" : "Authenticator code";
        code.type = "text"; code.inputMode = recoveryMode ? "text" : "numeric";
        code.maxLength = recoveryMode ? 40 : 6; code.minLength = recoveryMode ? 32 : 6;
        code.pattern = recoveryMode ? "[A-Fa-f0-9-]{32,40}" : "[0-9]{6}";
        code.placeholder = recoveryMode ? "Enter one saved recovery code" : "000000";
        code.value = ""; toggleRecovery.textContent = recoveryMode ? "Use an authenticator code instead" : "Use a recovery code instead";
      });
      form = h("form", { class: "auth-twofactor-form", onsubmit: async (event) => {
        event.preventDefault(); err.textContent = ""; submit.disabled = true;
        try {
          const payload = recoveryMode ? { recovery_code: code.value.trim() } : { code: code.value.trim() };
          state.user = await api("/api/login/2fa", { method: "POST", quiet401: true, json: payload }); await startApp();
        } catch (ex) { err.textContent = ex.message; submit.disabled = false; code.select(); }
      } },
        h("p", { class: "muted auth-helper" }, recoveryMode ? "Enter one unused recovery code you saved during authenticator setup." : "Enter the current 6-digit code from your authenticator app. Codes refresh every 30 seconds."),
        h("label", { class: "field auth-twofactor-field" }, factorLabel, code), toggleRecovery, err, submit,
        h("button", { class: "auth-link auth-back", type: "button", onclick: () => { mode = "login"; render(); } }, "Back to Login"));
    } else if (mode === "login") {
      const username = h("input", { type: "text", autocomplete: "username", required: true, autocapitalize: "off", spellcheck: "false", minlength: "3", maxlength: "32" });
      const password = h("input", { type: "password", autocomplete: "current-password", required: true });
      const submit = h("button", { class: "btn primary", type: "submit" }, "Login");
      form = h("form", { onsubmit: async (e) => {
        e.preventDefault(); err.textContent = ""; submit.disabled = true;
        try {
          const result = await api("/api/login", { method: "POST", quiet401: true, json: { username: username.value.trim(), password: password.value } });
          if (result.requires_2fa) { mode = "twofactor"; render(); return; }
          state.user = result; await startApp();
        } catch (ex) { err.textContent = ex.message; submit.disabled = false; }
      } },
        h("label", { class: "field" }, h("span", {}, "Username"), username),
        h("label", { class: "field" }, h("span", {}, "Password"), password), err, submit);
    } else if (signupStage !== "profile") {
      const username = h("input", { type: "text", autocomplete: "username", required: true, autocapitalize: "off", spellcheck: "false", minlength: "3", maxlength: "32", value: credentials.username });
      const password = h("input", { type: "password", autocomplete: "new-password", required: true, minlength: "8", value: credentials.password });
      const confirm = h("input", { type: "password", autocomplete: "new-password", required: true, value: credentials.confirm });
      const submit = h("button", { class: "btn primary", type: "submit" }, "Sign up");
      form = h("form", { onsubmit: (e) => {
        e.preventDefault(); err.textContent = "";
        credentials = { username: username.value.trim(), password: password.value, confirm: confirm.value };
        if (credentials.password !== credentials.confirm) { err.textContent = "Passwords do not match"; return; }
        if (credentials.password.length < 8) { err.textContent = "Password must be at least 8 characters"; return; }
        signupStage = "profile"; render();
      } },
        h("label", { class: "field" }, h("span", {}, "Username"), username),
        h("label", { class: "field" }, h("span", {}, "Set Password"), password),
        makePasswordControl(confirm, "Confirm Password"), err, submit);
    } else {
      const fileInput = h("input", { class: "profile-file-input", type: "file", accept: "image/png,image/jpeg,image/gif,image/webp", tabindex: "-1", "aria-label": "Choose profile picture" });
      const preview = h("span", { class: "profile-photo-preview" }, h("span", { class: "profile-photo-placeholder" }, "＋"));
      if (avatarData) preview.replaceChildren(h("img", { src: avatarData, alt: "Profile picture preview" }));
      const photoPicker = h("button", { class: "profile-photo-picker", type: "button", title: "Add profile picture", onclick: () => fileInput.click() },
        preview, h("span", { class: "profile-photo-edit", "aria-hidden": "true" }, icon("edit")));
      fileInput.addEventListener("change", async () => {
        const file = fileInput.files?.[0]; if (!file) return; err.textContent = "";
        if (!["image/png", "image/jpeg", "image/gif", "image/webp"].includes(file.type)) { err.textContent = "Choose a PNG, JPEG, GIF or WebP image"; fileInput.value = ""; return; }
        if (file.size > 30 * 1024 * 1024) { err.textContent = "Profile pictures must be 30 MB or smaller"; fileInput.value = ""; return; }
        photoPicker.disabled = true; photoPicker.classList.add("is-loading");
        try {
          const cropped = await cropProfilePicture(file);
          if (cropped) { avatarData = cropped; preview.replaceChildren(h("img", { src: avatarData, alt: "Cropped profile picture preview" })); photoHelp.textContent = "Profile picture ready · Tap to change"; }
        } catch (ex) { err.textContent = ex.message || "Could not open that picture"; }
        finally { photoPicker.disabled = false; photoPicker.classList.remove("is-loading"); fileInput.value = ""; }
      });
      const displayName = h("input", { type: "text", required: true, maxlength: "20", autocomplete: "name", placeholder: "Your name (up to 20 characters)" });
      const username = h("input", { type: "text", required: true, minlength: "3", maxlength: "32", autocapitalize: "off", spellcheck: "false", autocomplete: "username", value: credentials.username });
      const bio = h("input", { type: "text", maxlength: "30", placeholder: "Share a little about yourself" });
      const done = h("button", { class: "btn profile-done", type: "submit", disabled: true }, "Done");
      const validate = () => { const ready = displayName.value.trim().length > 0 && username.value.trim().length >= 3; done.disabled = !ready; done.classList.toggle("ready", ready); };
      displayName.addEventListener("input", validate); username.addEventListener("input", validate);
      const photoHelp = h("span", { class: "profile-photo-help" }, "Profile picture · Up to 30 MB");
      form = h("form", { class: "profile-form", onsubmit: async (e) => {
        e.preventDefault(); err.textContent = ""; if (!displayName.value.trim() || !username.value.trim()) { validate(); return; }
        done.disabled = true;
        try {
          const result = await api("/api/signup", { method: "POST", quiet401: true, json: {
            username: username.value.trim(), password: credentials.password, confirm_password: credentials.confirm,
            display_name: displayName.value.trim(), bio: bio.value.trim(), avatar_data: avatarData || null,
          } });
          pendingToken = result.request_token;
          try { sessionStorage.setItem("xaciona-pending-request", pendingToken); } catch { /* the current page can still track it */ }
          pendingStatus = { status: "pending", denied_count: 0, data_purged: false }; mode = "pending"; render();
        } catch (ex) { err.textContent = ex.message; validate(); }
      } },
        h("div", { class: "profile-photo-row" }, photoPicker, fileInput, photoHelp),
        h("label", { class: "field" }, h("span", {}, "Name · Required"), displayName),
        h("label", { class: "field" }, h("span", {}, "Username · Required"), username),
        h("label", { class: "field" }, h("span", {}, "Bio"), bio), err, done);
      validate();
    }

    if (mode === "twofactor") {
      card.replaceChildren(h("h1", { class: "auth-title auth-twofactor-title" }, title), form);
    } else if (mode === "login" || (mode === "signup" && signupStage !== "profile")) {
      card.replaceChildren(
        h("h1", { class: "auth-title" }, title), form,
        h("div", { class: "auth-switch" },
          h("span", {}, mode === "login" ? "New Here?" : "Already have an account?"),
          h("button", { class: "auth-link", type: "button", onclick: () => {
            mode = mode === "login" ? "signup" : "login"; signupStage = "credentials"; credentials = { username: "", password: "", confirm: "" }; avatarData = ""; render();
          } }, mode === "login" ? "Sign up" : "Login")));
    } else {
      card.replaceChildren(h("h1", { class: "auth-title" }, signupStage === "profile" ? "Complete your profile" : title), form,
        h("div", { class: "auth-switch" }, h("span", {}, "Already have an account?"),
          h("button", { class: "auth-link", type: "button", onclick: () => { mode = "login"; signupStage = "credentials"; render(); } }, "Login")));
    }
  };
  render();
  $("#root").replaceChildren(h("main", { class: "auth" }, card));
  card.querySelector("input")?.focus();
}

async function signedOut() {
  clearTimeout(state.disappearingRefreshTimer);
  clearAvatarImageCache();
  state.closing = true;
  if (state.ws) { try { state.ws.close(); } catch { /* already closed */ } }
  Object.assign(state, { user: null, groups: [], activeId: null, users: [], membersOpen: false, view: "chat", workspaceSection: "chats", mediaTab: "media", mediaPages: {}, settingsData: null, settingsAccordion: null, blockDrawerOpen: false });
  state.msgs.clear(); state.hasMore.clear(); state.members.clear(); state.memberEvents.clear(); state.archivedGroups = []; state.archiveView = false; state.unread.clear(); state.online = new Set();
  document.title = "XACIONA";
  try { await api("/api/setup-status"); } catch { /* show sign-in regardless */ }
  renderAuth();
}

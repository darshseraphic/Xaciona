"use strict";

function renderSecurityAuditCard() {
  const eventsBody = h("tbody", {}, h("tr", {}, h("td", { colspan: "6", class: "server-empty" }, "Loading audit events…")));
  const alertsRoot = h("div", { class: "audit-alert-list" }, h("p", { class: "muted" }, "Loading security alerts…"));
  const status = h("span", { class: "server-live-tag" }, "Checking integrity…");
  const integrityDetail = h("p", { class: "audit-integrity-detail" }, "Verifying the audit chain…");
  const total = h("strong", {}, "—"), high = h("strong", {}, "—"), critical = h("strong", {}, "—"), openAlerts = h("strong", {}, "—");
  const search = h("input", { type: "search", maxlength: "100", placeholder: "Search events, users or source", "aria-label": "Search audit events" });
  const severityOptions = [
    ["", "All severities"],
    ["critical", "Critical"],
    ["high", "High"],
    ["medium", "Medium"],
    ["low", "Low"],
    ["informational", "Informational"],
  ];
  let selectedSeverity = "";
  const severityLabel = h("span", {}, "All severities");
  const severityButton = h("button", {
    class: "btn small audit-severity-filter",
    type: "button",
    "aria-haspopup": "dialog",
    "aria-label": "Filter by severity: All severities",
    onclick: openSeverityDialog,
  }, severityLabel, h("span", { class: "audit-severity-filter-chevron", "aria-hidden": "true" }, "▾"));

  function openSeverityDialog() {
    const dlg = dialog("Filter by severity", (body, close) => {
      body.append(h("p", { class: "muted audit-filter-description" }, "Choose which audit events to display."));
      const options = h("div", { class: "audit-severity-options" }, ...severityOptions.map(([value, label]) => {
        const selected = selectedSeverity === value;
        return h("button", {
          class: `audit-severity-choice${selected ? " is-selected" : ""}`,
          type: "button",
          "aria-pressed": String(selected),
          onclick: () => {
            selectedSeverity = value;
            severityLabel.textContent = label;
            severityButton.setAttribute("aria-label", `Filter by severity: ${label}`);
            currentOffset = 0;
            close();
            refreshEvents();
          },
        }, h("span", {}, label), h("span", { class: "audit-severity-choice-indicator", "aria-hidden": "true" }, selected ? "✓" : ""));
      }));
      body.append(options);
    });
    dlg.classList.add("audit-severity-dialog");
    return dlg;
  }
  let currentOffset = 0;
  let currentRows = [];
  let busy = false;
  const previous = h("button", { class: "btn small", type: "button", disabled: true, onclick: () => { currentOffset = Math.max(0, currentOffset - 50); refreshEvents(); } }, "Previous");
  const next = h("button", { class: "btn small", type: "button", disabled: true, onclick: () => { currentOffset += 50; refreshEvents(); } }, "Next");
  const pageLabel = h("span", { class: "audit-page-label" }, "—");
  const card = h("section", { class: "server-card audit-card" },
    h("div", { class: "server-card-heading" },
      h("div", {}, h("h3", {}, "Security Audit Logs"), h("p", {}, "Review security activity, investigate alerts and verify audit-record integrity.")), status),
    h("div", { class: "audit-stats" },
      h("article", {}, h("span", {}, "Recorded events"), total),
      h("article", {}, h("span", {}, "High severity"), high),
      h("article", {}, h("span", {}, "Critical severity"), critical),
      h("article", {}, h("span", {}, "Open alerts"), openAlerts)),
    h("div", { class: "audit-integrity" },
      h("div", {}, h("b", {}, "Audit integrity"), integrityDetail),
      h("button", { class: "btn small", type: "button", onclick: refreshIntegrity }, "Verify now")),
    h("div", { class: "audit-toolbar" }, search, severityButton,
      h("button", { class: "btn small", type: "button", onclick: () => { currentOffset = 0; refreshEvents(); refreshAlerts(); refreshIntegrity(); } }, "Refresh"),
      h("button", { class: "btn small", type: "button", onclick: () => { window.location.href = "/api/admin/security/audit/export?format=csv"; } }, "Export CSV")),
    h("div", { class: "server-table-wrap" }, h("table", { class: "server-security-table audit-table" },
      h("thead", {}, h("tr", {}, h("th", {}, "Time"), h("th", {}, "Severity"), h("th", {}, "Event"), h("th", {}, "Actor → Target"), h("th", {}, "Result"), h("th", {}, "Source / Details"))), eventsBody)),
    h("div", { class: "audit-pagination" }, previous, pageLabel, next),
    h("div", { class: "server-security-section" },
      h("div", { class: "server-security-subheading" }, h("b", {}, "Security alerts"), h("small", {}, "High-risk and critical events requiring administrator review.")),
      alertsRoot),
    h("p", { class: "server-security-note" }, "Passwords, authenticator codes, recovery codes, session tokens, CSRF tokens and private message contents are excluded from audit metadata. Keep data/audit.key in the same protected backup set as the XACIONA database."));

  async function refreshIntegrity() {
    status.textContent = "Verifying…";
    status.classList.remove("audit-status-good", "audit-status-bad");
    try {
      const info = await api("/api/admin/security/audit/integrity");
      const verified = info.status === "verified";
      status.textContent = verified ? "Integrity verified" : "Integrity issue";
      status.classList.toggle("audit-status-good", verified);
      status.classList.toggle("audit-status-bad", !verified);
      integrityDetail.textContent = verified
        ? `${Number(info.checked_events || 0).toLocaleString()} chained events checked · ${Number(info.checkpoint_count || 0)} signed checkpoints · latest event #${info.last_event_id || 0}. Existing pre-Layer-6 records are covered by a migration baseline.`
        : `Verification failed: ${String(info.reason || "unknown").replaceAll("_", " ")}. Preserve the database and data/audit.key, then investigate before continuing retention cleanup.`;
    } catch (error) {
      status.textContent = "Unavailable";
      status.classList.add("audit-status-bad");
      integrityDetail.textContent = error.message;
    }
  }

  async function refreshEvents() {
    if (busy || !card.isConnected) return;
    busy = true;
    eventsBody.replaceChildren(h("tr", {}, h("td", { colspan: "6", class: "server-empty" }, "Loading audit events…")));
    try {
      const params = new URLSearchParams({ limit: "50", offset: String(currentOffset) });
      if (selectedSeverity) params.set("severity", selectedSeverity);
      if (search.value.trim()) params.set("search", search.value.trim());
      const data = await api(`/api/admin/security/audit?${params.toString()}`);
      currentRows = data.events || [];
      total.textContent = Number(data.total || 0).toLocaleString();
      high.textContent = Number(data.severity_counts?.high || 0).toLocaleString();
      critical.textContent = Number(data.severity_counts?.critical || 0).toLocaleString();
      openAlerts.textContent = Number(data.open_alerts || 0).toLocaleString();
      if (!currentRows.length) {
        eventsBody.replaceChildren(h("tr", {}, h("td", { colspan: "6", class: "server-empty" }, "No matching audit events.")));
      } else {
        eventsBody.replaceChildren(...currentRows.map((item) => {
          const actor = item.actor_username ? `@${item.actor_username}` : (item.actor_user_id ? `User #${item.actor_user_id}` : "System / unknown");
          const target = item.target_username ? `@${item.target_username}` : (item.target_user_id ? `User #${item.target_user_id}` : "—");
          const detail = h("details", { class: "audit-event-details" },
            h("summary", {}, "Details"),
            h("pre", {}, JSON.stringify({ scope: item.action_scope, reason: item.reason_code, correlation_id: item.correlation_id, resource: item.resource_type ? `${item.resource_type}:${item.resource_id || ""}` : null, metadata: item.metadata, integrity_protected: item.integrity_protected }, null, 2)));
          return h("tr", {},
            h("td", {}, new Date(Number(item.created_at) * 1000).toLocaleString()),
            h("td", {}, h("span", { class: `audit-severity audit-severity-${item.severity}` }, item.severity)),
            h("td", {}, item.event_type),
            h("td", {}, h("span", {}, actor), h("small", { class: "audit-target" }, `→ ${target}`)),
            h("td", {}, h("span", { class: `audit-result audit-result-${item.result}` }, item.result)),
            h("td", {}, h("span", {}, item.source_hint || "unknown"), detail));
        }));
      }
      previous.disabled = currentOffset <= 0;
      next.disabled = currentOffset + currentRows.length >= Number(data.total || 0);
      const first = data.total ? currentOffset + 1 : 0;
      const last = currentOffset + currentRows.length;
      pageLabel.textContent = `${first}–${last} of ${Number(data.total || 0).toLocaleString()}`;
    } catch (error) {
      eventsBody.replaceChildren(h("tr", {}, h("td", { colspan: "6", class: "server-empty error" }, error.message)));
    } finally { busy = false; }
  }

  async function refreshAlerts() {
    if (!card.isConnected) return;
    try {
      const alerts = await api("/api/admin/security/audit/alerts?status=open&limit=10");
      alertsRoot.replaceChildren(...(alerts.length ? alerts.map((alert) => h("article", { class: "audit-alert" },
        h("div", {}, h("span", { class: `audit-severity audit-severity-${alert.severity}` }, alert.severity),
          h("b", {}, alert.title),
          h("small", {}, `${new Date(alert.created_at * 1000).toLocaleString()}${alert.actor_username ? ` · @${alert.actor_username}` : ""}`)),
        h("button", { class: "btn small", type: "button", onclick: async (event) => {
          event.currentTarget.disabled = true;
          try { await api(`/api/admin/security/audit/alerts/${alert.id}/acknowledge`, { method: "POST", json: {} }); await refreshAlerts(); await refreshEvents(); }
          catch (error) { toast(error.message); event.currentTarget.disabled = false; }
        } }, "Acknowledge"))) : [h("p", { class: "muted" }, "No open security alerts.")]));
    } catch (error) { alertsRoot.replaceChildren(h("p", { class: "error" }, error.message)); }
  }

  let searchTimer = null;
  search.addEventListener("input", () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => { currentOffset = 0; refreshEvents(); }, 250); });
  refreshEvents(); refreshAlerts(); refreshIntegrity();
  return card;
}

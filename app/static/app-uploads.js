"use strict";

async function uploadFiles(files, gid) {
  for (const f of files) await uploadFile(f, gid);
}

function uploadApprovalDelay(ms, signal) {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) { reject(new DOMException("Upload cancelled", "AbortError")); return; }
    const timer = setTimeout(done, ms);
    function done() { signal?.removeEventListener("abort", abort); resolve(); }
    function abort() { clearTimeout(timer); signal?.removeEventListener("abort", abort); reject(new DOMException("Upload cancelled", "AbortError")); }
    signal?.addEventListener("abort", abort, { once: true });
  });
}

async function waitForFileApproval(requestId, stateLabel, signal) {
  const deadline = Date.now() + 10 * 60 * 1000;
  while (Date.now() < deadline) {
    if (signal?.aborted) throw new DOMException("Upload cancelled", "AbortError");
    const status = await api(`/api/uploads/preflight/${encodeURIComponent(requestId)}`, { signal });
    if (status.status === "approved") return requestId;
    if (status.status === "rejected") throw new Error(status.note || "A global administrator rejected this file type.");
    if (status.status === "expired") throw new Error("The file approval request expired. Select the file again to request a new review.");
    if (status.status === "consumed") throw new Error("This file approval has already been used. Select the file again to request a new review.");
    stateLabel.textContent = "Waiting for administrator approval before upload";
    await uploadApprovalDelay(5000, signal);
  }
  throw new Error("Administrator approval is still pending. Select the same file again later to check its status.");
}

async function uploadFile(file, gid) {
  const box = $("#uploads");
  const bar = h("progress", { max: "1", value: "0" });
  const stateLabel = h("span", { class: "ustate" }, "Checking file policy");
  const controller = new AbortController();
  let cancelled = false, uploadId = null, approvalRequestId = null;
  const row = h("div", { class: "upload" }, h("span", { class: "uname", title: file.name }, file.name), h("div", {}, bar, stateLabel));
  const cancel = h("button", { class: "btn small", onclick: async () => {
    cancelled = true; controller.abort();
    if (uploadId) { try { await api(`/api/uploads/${uploadId}`, { method: "DELETE" }); } catch { /* best-effort upload cleanup */ } }
    row.remove();
  } }, "Cancel");
  row.append(cancel);
  if (box) box.append(row);
  try {
    // This metadata-only preflight happens before POST /api/uploads and before
    // any file bytes are sent to XACIONA.
    const policy = await api("/api/uploads/preflight", {
      method: "POST",
      json: { group_id: gid, name: file.name, size: file.size, declared_mime: file.type || "" },
      signal: controller.signal,
    });
    if (policy.decision === "approval_required") {
      approvalRequestId = policy.request_id;
      if (!approvalRequestId) throw new Error("The server did not return a file approval request ID.");
      stateLabel.textContent = "Waiting for administrator approval before upload";
      await waitForFileApproval(approvalRequestId, stateLabel, controller.signal);
      if (cancelled) return;
      stateLabel.textContent = "Approved · preparing upload";
    }

    const uploadPayload = { group_id: gid, name: file.name, size: file.size };
    if (approvalRequestId) uploadPayload.approval_request_id = approvalRequestId;
    const up = await api("/api/uploads", { method: "POST", json: uploadPayload, signal: controller.signal });
    uploadId = up.id;
    let offset = up.received, tries = 0;
    const started = performance.now();
    while (offset < file.size) {
      const end = Math.min(offset + up.chunk_size, file.size);
      try {
        const r = await api(`/api/uploads/${up.id}?offset=${offset}`, { method: "PUT", body: file.slice(offset, end), signal: controller.signal });
        offset = r.received; tries = 0;
        bar.value = offset / file.size;
        const mbs = (offset / 1048576) / Math.max((performance.now() - started) / 1000, 0.1);
        stateLabel.textContent = `${fmtSize(offset)} of ${fmtSize(file.size)} at ${mbs.toFixed(0)} MB/s`;
      } catch (e) {
        if (cancelled) return;
        if (e.status === 409 && e.data) { offset = e.data.received; continue; }
        if (++tries > 6 || (e.status && e.status < 500)) throw e;
        stateLabel.textContent = "Connection lost, retrying";
        await sleep(1000 * tries);
        try { offset = (await api(`/api/uploads/${up.id}`)).received; } catch { /* retry loop continues */ }
      }
    }
    await api(`/api/uploads/${up.id}/complete`, { method: "POST" });
    row.remove();
  } catch (e) {
    if (cancelled || e.name === "AbortError") return;
    row.classList.add("failed");
    stateLabel.textContent = e.message;
    cancel.textContent = "Dismiss";
    cancel.onclick = () => row.remove();
  }
}

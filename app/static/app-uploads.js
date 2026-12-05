"use strict";

async function uploadFiles(files, gid) {
  for (const f of files) await uploadFile(f, gid);
}

async function uploadFile(file, gid) {
  const box = $("#uploads");
  const bar = h("progress", { max: "1", value: "0" });
  const stateLabel = h("span", { class: "ustate" }, "Starting");
  const controller = new AbortController();
  let cancelled = false, uploadId = null;
  const cancel = h("button", { class: "btn small", onclick: async () => {
    cancelled = true; controller.abort();
    if (uploadId) { try { await api(`/api/uploads/${uploadId}`, { method: "DELETE" }); } catch { /* ignore */ } }
    row.remove();
  } }, "Cancel");
  const row = h("div", { class: "upload" }, h("span", { class: "uname", title: file.name }, file.name), h("div", {}, bar, stateLabel), cancel);
  if (box) box.append(row);
  try {
    const up = await api("/api/uploads", { method: "POST", json: { group_id: gid, name: file.name, size: file.size }, signal: controller.signal });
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
        if (e.status === 409 && e.data) { offset = e.data.received; continue; }   // server says where to resume
        if (++tries > 6 || (e.status && e.status < 500)) throw e;
        stateLabel.textContent = "Connection lost, retrying";
        await sleep(1000 * tries);
        try { offset = (await api(`/api/uploads/${up.id}`)).received; } catch { /* retry loop continues */ }
      }
    }
    await api(`/api/uploads/${up.id}/complete`, { method: "POST" });
    row.remove();
  } catch (e) {
    if (cancelled) return;
    row.classList.add("failed");
    stateLabel.textContent = e.message;
    cancel.textContent = "Dismiss";
    cancel.onclick = () => row.remove();
  }
}

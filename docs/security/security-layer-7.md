# Security Layer 7 — File Validation and Malware Protection

**Priority:** High  
**Current implementation:** Phase 7.2 — file-type policy and pre-upload administrator approval  
**Status:** In progress; content validation, quarantine, and malware scanning are not yet implemented.

## Phase 7.2 scope

Phase 7.2 introduces a metadata-only policy decision before the browser begins transferring file contents. Standard allowlisted extensions proceed through the existing upload flow. Restricted, unknown, extensionless, and suspicious double-extension filenames require a global administrator decision first.

The approval request stores only metadata:

- Requesting user and destination conversation/group IDs.
- Sanitized filename, extension, and declared file size.
- Browser-declared MIME type (informational only; it is not trusted).
- Policy reason and request/decision timestamps.
- Approval status and approving administrator ID.

No file bytes, temporary upload reservation, or file record are created when the request is submitted. The browser does not call the existing upload-start endpoint or send chunks until approval is granted.

## Extension policy

### Standard allowlist

- Images: `.jpg`, `.jpeg`, `.png`, `.gif`, `.webp`
- Video: `.mp4`, `.webm`, `.mov`, `.m4v`, `.avi`, `.mpeg`, `.mpg`, `.ogv`, `.3gp`
- Audio: `.mp3`, `.wav`, `.m4a`, `.aac`, `.flac`, `.ogg`, `.opus`
- Documents/text: `.pdf`, `.docx`, `.xlsx`, `.pptx`, `.txt`, `.rtf`, `.odt`, `.ods`, `.csv`, `.md`

### Approval-required types

Executables/installers, scripts/command files, browser-active files and shortcuts, legacy or macro-capable Office formats, and archive formats require administrator approval. Examples include `.exe`, `.msi`, `.dll`, `.bat`, `.cmd`, `.ps1`, `.js`, `.py`, `.html`, `.svg`, `.docm`, `.xlsm`, `.zip`, `.rar`, and `.7z`.

Any extension not explicitly included in the standard allowlist also requires approval. Suspicious compound names such as `payload.exe.jpg` require approval even when the final extension is otherwise allowlisted.

The authoritative policy is implemented in `app/file_policy.py`.

## Approval workflow

1. The client sends a metadata-only preflight request.
2. The backend checks authentication, conversation membership, posting permission, declared size, filename policy, and rate limits.
3. For a restricted type, the backend creates a pending metadata request. It does not create an upload reservation or receive file contents.
4. A global administrator reviews the request in **Settings → Server → Restricted file upload approvals**.
5. Approve/reject actions require the existing administrator authentication controls and a fresh, session-bound step-up verification grant.
6. Approval is bound to the requesting user, destination, sanitized filename, declared size, and a short 15-minute upload window.
7. The approval is consumed atomically when the upload reservation is created and cannot be replayed.
8. The original Layer 1 upload limits, quota checks, chunk limits, and destination authorization remain in force.

A global administrator may approve their own request only after satisfying the same fresh step-up verification requirement. That action is recorded in Security Layer 6 audit logs with an explicit `requester_is_approver` indicator.

## Relevant API endpoints

- `POST /api/uploads/preflight` — submit a metadata-only policy request.
- `GET /api/uploads/preflight/{request_id}` — let the requesting user check its status.
- `GET /api/admin/file-approvals` — list pending requests for a global administrator.
- `POST /api/admin/file-approvals/{request_id}/decision` — approve or reject using a fresh step-up grant.
- `POST /api/uploads` — existing upload-start endpoint; it independently enforces the approval requirement for restricted types, so clients cannot bypass preflight.

## Security and privacy controls

- Preflight request bodies reject extra fields; file-content fields are not accepted.
- The browser sends no file bytes until approval is obtained.
- Requests are scoped to the authenticated uploader and destination group/conversation.
- Approvals are one-time, short-lived, and metadata-bound.
- Pending requests expire after 24 hours; approved upload grants expire after 15 minutes if unused.
- Per-user preflight and restricted-request rate limits apply.
- A user can see only their own request status; only global administrators can inspect the approval queue.
- Approval decisions and approval consumption are recorded through the existing centralized audit system.
- Browser-declared MIME is displayed as untrusted context only and is never used as proof of file type.

## Important limitations — later Layer 7 phases

Phase 7.2 is an extension-policy and authorization gate, not a content scanner. A client can disguise file contents under an allowed filename until content-based checks are implemented. Therefore:

- File signatures and actual MIME/content validation are planned for Phase 7.3.
- Quarantine and clean/rejected file states are planned for Phase 7.4.
- ClamAV malware scanning is planned for Phase 7.5.
- ZIP/archive inspection and expansion limits are planned for Phase 7.6.
- Secure release/download enforcement and broader avatar validation are planned for Phase 7.7.

Administrator approval authorizes transfer only. It does not certify that the file contents are safe, and it must never bypass later signature validation or malware scanning. Until those phases are complete, restricted-file approval should be granted sparingly.

## Files introduced or modified in Phase 7.2

- `app/file_policy.py` — deterministic extension policy and filename normalization.
- `app/routes/file_approvals.py` — metadata-only preflight, status, administrator queue, and decisions.
- `app/routes/uploads.py` — independent approval enforcement before upload reservation creation.
- `app/db.py` — additive `file_upload_approval_requests` table and indexes.
- `app/main.py` — register the approval router.
- `app/security_factors.py` — allow the request-bound step-up scope.
- `app/auth_context.py` — apply administrator mutation rate limiting to approval decisions.
- `app/static/app-uploads.js` — preflight and wait before transferring bytes.
- `app/static/app-user-settings.js` — administrator approval queue in Server settings.
- `app/static/index.html` — cache-bust the two updated JavaScript assets.
- `tests/test_17_file_upload_approvals.py` — policy, preflight, authorization, replay, and approval tests.

No existing upload limits, file storage quotas, messaging layout, Poll functionality, media workspace, or Security Layers 1–6 enforcement policies are intentionally replaced by this phase.

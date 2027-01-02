# XACIONA User and Administrator Guide

This guide covers everyday conversations and the tasks available to global server administrators. Group roles have a narrower scope. Start with the [README](../README.md) to install XACIONA.

For deployment, see the [native Windows guide](WINDOWS-NATIVE-POSTGRESQL.md) or [Docker Compose guide](DOCKER-DEPLOYMENT.md). For the product overview, see [`README.md`](../README.md). For security controls, see the [security policy](../SECURITY.md) and [WebSocket security guide](WEBSOCKET-SECURITY.md).

## Contents

- [Sign in and use conversations](#sign-in-and-use-conversations)
- [Share a file or create a poll](#share-a-file-or-create-a-poll)
- [First launch](#first-launch-and-mandatory-administrator-2fa)
- [Manage accounts](#create-and-manage-accounts)
- [Manage groups](#create-and-manage-groups)
- [Review restricted files](#review-restricted-file-upload-requests)
- [Server dashboard](#operate-the-server-dashboard)
- [Security audit logs](#use-security-audit-logs)
- [Moderation](#moderate-messages-and-manage-conversations)
- [Account security](#help-users-with-account-security)
- [Backups and updates](#backups-updates-and-recovery)
- [Limitations](#current-security-limitations)

## Sign in and use conversations

1. Open the address supplied by your administrator. Check the certificate
   warning with the administrator before signing in.
2. Sign in with your username and password. Complete the authenticator prompt
   when required. If you have no account, submit a join request and wait for
   an administrator to review it.
3. Open **Messages**. Use the new-chat button to find a person, then select
   **Chat**. Select an existing conversation to read its history.
4. Type in the message box and select Send. Use the message action menu to
   reply, react, star or report when those actions are available.
5. Use **Search messages** in the conversation header to filter loaded messages.
   Load earlier history when you need older messages.

## Share a file or create a poll

1. Open a conversation where you can post.
2. Select the plus button beside the message box. Choose **File**, **Picture**,
   **Document** or **Music**, then select the item on your device.
3. If approval is required, submit the request and wait for an administrator.
   Select the same file again if the upload prompt has closed and the approval
   is still valid.
4. To create a poll, choose **Poll**, enter the question and options, and
   follow the dialog. Open a poll in the conversation to vote.
5. Use **Media** to browse shared media, documents and links. Access still
   depends on conversation permissions.

## Administrator roles and responsibilities

XACIONA has a **global server administrator** role and group-level roles. They are not interchangeable.

| Role | Scope |
|---|---|
| Global server administrator | Manages server accounts, join requests, server-wide settings, creates/deletes groups, reviews restricted-file upload requests, and accesses security monitoring and audit tools. |
| Group admin | Manages membership and roles in their own group, can moderate messages in that group, and can perform group-level actions available to a manager. |
| Member | Can read and post in a normal chat group. |
| Read only | Can read group content but cannot post. |

For announcement channels, only group admins can post. A global administrator is not automatically a member of every private group; membership is still required to read that group's content.

Global server administrators must have authenticator-app TOTP enabled. The backend enforces this requirement; it is not just a UI preference.

## First launch and mandatory administrator 2FA

1. On native Windows, double-click `start.bat`. On first setup, the launcher
   prepares its Python environment and private PostgreSQL installation; this
   may require an internet connection to download and verify the database
   runtime. Follow the console prompts to create the first administrator.
   There is no default administrator password. On Docker Compose, follow the
   [deployment guide](DOCKER-DEPLOYMENT.md) and run the first-admin command
   for the installation's project name.
2. During native Windows setup, some prompts depend on the current machine and
   network:
   - The launcher may request Windows administrator consent to add the managed
     `xaciona.local` hosts entry.
   - It may display the installation CA fingerprint and ask you to type
     `TRUST` before the local certificate is trusted.
   - Windows Firewall may ask to allow access on a private network. Public
     network access requires separate, explicit consent; do not enable it
     unless that exposure is intended.
3. When setup completes, use the HTTPS address printed by the launcher. The
   native Windows addresses are:
   - `https://xaciona.local:8484/` — normal host address.
   - `https://xaciona.localhost:8484/` — local fallback address on the host.
   - `https://<LAN-IP>:8484/` — LAN address, when LAN verification succeeds.

   `http://xaciona.local:8484/` redirects to HTTPS when the wildcard listener
   is active. For a local Compose installation, use the loopback address in
   the deployment guide. Configure trusted HTTPS before remote use.
4. Sign in with the administrator credentials.
5. Complete authenticator enrollment when prompted. Scan the QR code with a
   TOTP-compatible authenticator, enter the current code, and store the
   one-time recovery codes in a protected offline location.
6. Keep a second active administrator available when practical. Recovery codes
   are single-use and are shown only once.

The Windows prompts are conditional: existing certificate trust, hostname
configuration and network/firewall state affect which ones appear. The launcher
prints the working address and, when available, the LAN URL and public CA
fingerprint. For onboarding another device, follow [Connect another device over
the LAN](#connect-another-device-over-the-lan).

See [administrator authentication controls](../SECURITY.md#6-mandatory-administrator-2fa-and-sensitive-actions) for mandatory enrollment, recovery-code handling and sensitive-action verification.

## Where administrator tools are located

Open **Settings** using the profile picture in the primary navigation. The settings sections are:

- **Profile:** the signed-in administrator's own profile details.
- **Privacy:** the administrator's own visibility, blocking, and disappearing-message defaults.
- **Account:** the administrator's own authenticator, password, active sessions, deactivation, and deletion controls.
- **Admin Management:** join requests and the Manage Accounts directory.
- **Server:** storage, restricted-file approvals, live monitoring, users, rate-limit monitoring, and Security Audit Logs.

There is also a **People** action in the administrator's conversation sidebar footer. It opens a dialog for adding a person and managing people and groups. **New group** creates a group or announcement channel.

On desktop, the primary rail is 80 pixels wide and includes Messages, Calls (placeholder), Groups, Archive, Media, and the profile/settings entry. The mobile bottom bar has five equal items—Messages, Calls (placeholder), Groups, Media, and Profile—and does not include an Archive destination in this revision.

## Review join requests

1. Open **Settings → Admin Management**.
2. Review the pending request's display name, username, bio, request time, and previous denial count.
3. Choose **Confirm** to approve or **Deny** to reject.
4. The decision opens the **Confirm your identity** step-up dialog. Complete the requested administrator identity checks.

Approved applicants become standard members and are added to the General group if it exists. Approval does not grant global administrator privileges. A submitted join request remains pending until approved. After the third denial, the request's submitted profile data and password hash are purged; the minimal status record remains to report the exhausted request state.

The administrator may also receive an in-app join-request notification while signed in.

## Create and manage accounts

### Add a person directly

1. Select **People** in the administrator sidebar footer.
2. Under **Add a person**, enter the username, display name, and a temporary password of at least eight characters.
3. Select **Add person** and complete the requested identity verification.
4. Provide the temporary password to the new member through a private channel.
5. Ask the member to sign in and enable authenticator-app 2FA before considering an administrator promotion.

New accounts are created as members. A member must enable 2FA before the People dialog allows promotion to global administrator.

### Change a role or account status

In **People**, the people list shows role and 2FA status. Use the available controls to:

- Promote a 2FA-enabled member to global administrator or remove their global administrator role.
- Deactivate or reactivate another account.
- Change another account's password.

Sensitive account mutations use step-up verification. A global administrator must retain TOTP. Avoid demoting or deleting the only active administrator.

### Manage Accounts directory

Open **Settings → Admin Management → Manage Accounts** to review the server account directory. It shows account role/status, creation date, uploaded-file count and size, authored-message count, accessible groups/chats, and online/offline connection activity. Use **Refresh** to reload the directory; it also refreshes periodically while the page is open.

The directory provides:

- **Change password:** set another account's new password. The target user's old password is not required. The acting administrator must provide their current administrator authenticator code. The target account's active sessions and login challenges are revoked.
- **Delete account:** permanently delete another account and its server-stored data. This is destructive and cannot be undone. The dialog explains the data-removal scope. The administrator must type `DELETE @username` and complete the required identity verification, including the administrator password, a fresh authenticator code, and one unused recovery code.

Before deleting an account, review the consequences described in [Manage Accounts](#manage-accounts-directory). In particular, direct conversations involving the deleted account are removed for both participants; the shared group conversations remain for other members, but messages authored by the deleted account and files uploaded by that account are removed.

## Create and manage groups

### Create a group or announcement channel

1. Select **New group** in the administrator sidebar footer.
2. Enter a unique group name.
3. Optionally choose a PNG, JPEG, GIF, or WebP group image up to 5 MB.
4. Optionally enter a description of up to 500 words.
5. Choose **Chat group** or **Announcement channel**.
6. Select initial members; additional members can be added later.
7. Select **Create group** and complete fresh identity verification.

A chat group allows members with the Member or Admin role to post. An announcement channel allows only group admins to post. Read-only members can read but cannot post.

### Manage group membership and roles

Open the group and use its member panel. Group admins can add/remove members and change roles in their own group. The available group roles are Admin, Member, and Read only. Global administrators can also manage groups from the People and groups dialog.

A global administrator can delete a non-DM group from People and groups. Deleting a group removes its messages and files. The General chat group is protected from deletion. Group deletion requires fresh identity verification.

A group admin who is the only group admin must promote another group admin before leaving the group.

## Review restricted-file upload requests

### What requires approval in Phase 7.2?

The current ordinary-attachment policy is based on filename extension. The policy in `app/file_policy.py` is authoritative.

**Standard allowlist (no approval request):**

- Images: `.jpg`, `.jpeg`, `.png`, `.gif`, `.webp`
- Video: `.mp4`, `.webm`, `.mov`, `.m4v`, `.avi`, `.mpeg`, `.mpg`, `.ogv`, `.3gp`
- Audio: `.mp3`, `.wav`, `.m4a`, `.aac`, `.flac`, `.ogg`, `.opus`
- Documents/text: `.pdf`, `.docx`, `.xlsx`, `.pptx`, `.txt`, `.rtf`, `.odt`, `.ods`, `.csv`, `.md`

**Administrator approval required:**

- Executables/installers and system packages, such as EXE, DLL, MSI, DMG, APK, ISO, and related formats.
- Scripts and command files, such as BAT, CMD, PowerShell, VBS, JavaScript, shell scripts, Python, Ruby, PHP, and related formats.
- Browser-active content and shortcuts, such as HTML, XHTML, SVG, LNK, URL, and related formats.
- Legacy or macro-capable Office formats, such as DOC, XLS, PPT, DOCM, XLSM, PPTM, DOTM, XLAM, and PPAM.
- Archives, such as ZIP, RAR, 7Z, TAR, GZ, CAB, and related formats.
- Unknown, extensionless, and suspicious double-extension filenames. For example, `payload.exe.jpg` requires approval even though its final extension is `.jpg`.

### Approval workflow

1. A user selects a restricted file in a conversation where they have permission to post.
2. The browser sends a **metadata-only preflight** containing the target conversation/group, filename, declared size, and browser-reported MIME value.
3. No file bytes are transferred, and no upload reservation/file record is created while the request is pending.
4. Open **Settings → Server → Restricted file upload approvals**.
5. Review the requester, target group/conversation, filename, extension, declared size, browser MIME string, policy reason, and request time.
6. Choose **Approve** or **Reject**. The decision requires the existing administrator step-up verification flow.
7. After approval, the user has 15 minutes to begin the upload. The approval is bound to the requesting user, destination, sanitized filename, and declared size; it is consumed once when the upload reservation is created.

Pending requests expire after 24 hours. Each user can have up to five pending restricted-file requests. The restricted-request limiter also applies. If the browser has stopped waiting before approval arrives, the user can select the same file again to resume the approved flow while the 15-minute authorization remains valid.

The approval interface may show an administrator's own request and marks it as such. The current route records whether the requester and approver are the same account. For separation of duties, use a different global administrator to review another administrator's request whenever possible; distinct-reviewer enforcement is not currently guaranteed by the decision route.

### What approval does—and does not—mean

Approval authorizes file transfer only. It is **not** a malware verdict or a statement that the file is safe. The browser-provided MIME value is untrusted context only. In this repository revision, the extension policy does not inspect the actual file signature or its contents. Quarantine, ClamAV scanning, ZIP expansion inspection, and malware-based rejection are not yet implemented. Those are planned for later Layer 7 phases. Administrators should approve restricted types sparingly and should not treat approval as a substitute for endpoint protection or safe handling by recipients.

Profile pictures and group images use separate image-specific routes and validation; they are not routed through the ordinary attachment preflight flow.

## Operate the Server dashboard

Open **Settings → Server**. The current page includes the following cards.

### File storage

- Shows stored attachment bytes, active upload reservations, configured quota, emergency-reserve use, and host disk capacity/free space.
- The configured XACIONA file quota accepts a whole number from 1 to 1,048,576 GB (1 PiB maximum).
- A separate 1 GiB emergency reserve exists above the configured quota.
- XACIONA preserves a 256 MiB physical free-disk safety margin.
- One attachment cannot exceed the 16 GiB application ceiling, subject to the configured quota and remaining reserve.
- Saving a quota change requires fresh identity verification. Lowering the quota does not delete existing files; it can prevent new uploads until usage is below the effective limit.

### Live monitor

The monitor reports host CPU and RAM, XACIONA process memory/CPU, swap, host-wide network throughput, and supported NVIDIA GPU metrics. It refreshes automatically. GPU measurements require a compatible NVIDIA driver and `nvidia-smi`; otherwise they are shown as unavailable. Network throughput describes the host's network interfaces, not only XACIONA traffic.

### Users

The Users table displays account file counts and total bytes, accessible groups/chats, and current WebSocket online/offline activity. Online means an active XACIONA WebSocket connection, not merely an unexpired session cookie.

### Security & Rate Limits

This is an observability panel, not a policy editor. It displays fixed backend request/failure policies, active cooldowns, recent throttling events, and rate-limit store status. Administrators cannot disable the core login/2FA protections, change thresholds, or manually clear cooldowns from this panel in this release. Rate-limit telemetry has a 30-day retention policy. This is separate from
internal rate-limit bucket retention, which is seven days.

See [rate-limit controls](../SECURITY.md#5-persistent-rate-limiting-and-brute-force-protection) for the enforced budgets and cooldown behavior.

## Use Security Audit Logs

In **Settings → Server → Security Audit Logs**, global administrators can:

- Review recent event totals, high-severity and critical-severity counts, and open-alert count.
- Search audit events by event, user, or masked source value.
- Filter by severity using the **All severities** dialog: All severities, Critical, High, Medium, Low, or Informational.
- Page through results (50 events per page) and expand event details.
- Review open high-risk/critical alerts and acknowledge an alert after review.
- Select **Verify now** to verify the audit key binding, checkpoints, and retained hash chain.
- Select **Export CSV** to download an audit export from the interface. The audit API also supports JSON export.

The central audit trail has a 365-day retention policy. New events are linked with an HMAC-SHA-256 chain and signed checkpoints. The audit console intentionally does not provide controls to edit or delete historical audit records. Audit generation, severity classification, privacy filtering, integrity checks, and retention are automated; administrators review, acknowledge, and export records.

Keep the audit key protected and back it up with the exact matching database snapshot. If the key is missing, replaced, or an integrity check fails, do not generate a new key to make the error disappear. Preserve the database and key files, stop the server if necessary, and restore the matched backup set or investigate the integrity incident. See [audit integrity controls](../SECURITY.md#audit-integrity).

The existing Layer 6 coverage is not exhaustive for all file and application events. Security Layer 7 file-validation outcomes are expected to expand that coverage as later phases are implemented.

## Moderate messages and manage conversations

### Message reports

Members can report another user's message from its message-action menu. Users cannot report their own messages. Community moderation uses the configured eligible-member threshold (60 percent, rounded up, minimum one report). A report from a group administrator or global administrator triggers immediate moderation under the current policy. Moderated message content and attachment references are removed and replaced with a moderation label.

### Delete messages and attachments

A sender may delete their own message. A group admin may delete messages in their group, and a global administrator can delete messages across conversations. Authorized message deletion removes the content and attachment for everyone and leaves a tombstone. Deleting an attachment alone keeps the text message and records the deletion attribution.

### Clear chat for everyone

From a conversation row, right-click on desktop or long-press on mobile and select **Clear chat**. A regular member clears history only from their own account. A group admin or global server admin can choose **Clear chat for everyone**; this removes messages, polls, and attached files for every participant and requires a fresh step-up verification grant. It is destructive and cannot be undone. The related action is recorded in the audit system.

### Delete chat and exit group

**Delete chat** is local-only even when performed by a global administrator. It removes the conversation from that user's list and does not delete content for other participants. A new message can make the conversation reappear, while the user's locally hidden messages remain hidden.

**Exit group** removes the current account from the group. The departure event is available to current group managers; other ordinary members do not receive a departure message or member-event details. A group admin who is the last group admin must promote another admin before leaving.

## Help users with account security

### Administrator 2FA and recovery codes

Global administrators must retain TOTP. When a user enables TOTP, XACIONA generates twelve one-time recovery codes. The codes are shown once; users should store them securely and never send them to an administrator. Recovery codes are stored as hashes.

For an administrator password reset, use **People** or **Manage Accounts**, set the new password, and enter the acting administrator's current six-digit authenticator code. The target account's sessions are revoked.

For permanent deletion of another account, the administrator must complete the stronger verification described above, including one unused recovery code. Recovery codes are consumed when used for operations that require them.

### Active sessions

Users manage their own sessions under **Settings → Account → Active Sessions**. They can sign out one device or all other devices. Administrators should direct the user to this owner-scoped control rather than attempting to read or disclose session tokens; tokens are never shown in the interface.

### Lost administrator authenticator and recovery codes

There is no remote 2FA reset endpoint. First check for an unused recovery code
or another functioning global administrator. If both factors are lost, stop
XACIONA and make a protected backup before any offline recovery.

For a **legacy SQLite** installation, an authorized operator can run the local
helper interactively from the project directory, replacing the placeholder
with the account username.

```sh
python tools/recover_admin_2fa.py --username <username>
```

The helper revokes the account's sessions and requires fresh enrollment.
For PostgreSQL installations, verify the supported recovery procedure and
database identity with the operator before attempting a reset. Do not run this
SQLite-oriented helper against a different installation or expose it over HTTP.

## Backups, updates, and recovery

### Back up a native Windows installation

1. From the XACIONA project directory, stop the application and confirm that
   the private database is stopped:

   ```powershell
   .\start.bat --stop
   .\start.bat --status
   ```

2. Back up the **entire native installation home as one matching set**. The
   default location is `%LOCALAPPDATA%\XACIONA\native-postgresql`. Include
   the PostgreSQL cluster, application storage, protected credentials, TLS
   material and installation metadata. If the installation uses a custom home,
   back up that complete home instead. Use protected, encrypted backup storage.
3. Preserve the matching Windows profile and its DPAPI recovery material
   through your approved recovery process. A copied credential bundle alone
   may not work under a different Windows identity.
4. Record the matching project checkout location as part of the recovery
   record. The native installation marker binds the installation to its
   expected paths.

### Restore a native Windows backup on the original PC

1. Preserve any existing installation separately before restoring files.
2. Restore the complete matching installation home to its original absolute
   path. Restore it under the original Windows profile, with the matching
   project checkout at its expected location.
3. From that project directory, run the preparation check:

   ```powershell
   .\start.bat --prepare-postgresql
   ```

4. Start XACIONA with `.\start.bat` and verify administrator sign-in, TOTP,
   messages, file access and audit integrity before reopening normal access.

Follow the [native recovery procedure](WINDOWS-NATIVE-POSTGRESQL.md) for the
installation-specific checks and recovery details.

**Restoring to a different PC is not an established portable procedure.** The
native installation marker is path-bound and protected credentials use Windows
CurrentUser DPAPI. Copying the installation directory to another computer is
not sufficient to guarantee recovery. A full-home restore to a different
physical PC has not been established by the documented tests; do not treat a
simple directory copy as a verified migration or recovery plan.

### Back up Compose or externally managed PostgreSQL

1. Arrange a maintenance window and stop application writes and background
   activity. Identify the database, file storage, matching security keys and
   protected configuration for the same recovery point.
2. Use the [PG-11 backup procedure](PG11-BACKUP-OPERATIONS.md) with a separately
   authorized backup identity and protected configuration. Use PostgreSQL-native
   backup tools for a running database. A copy of a live database directory
   is not a consistent backup.
3. Preserve the matching application volume and recovery material securely.
   For a legacy SQLite installation, stop the application and copy its complete
   data directory together.
4. Restore only to a new, isolated disposable target using the documented
   procedure. Verify database health, audit integrity, TOTP continuity and file
   references before considering a separately approved recovery or cutover.

Scheduling, retention, alert delivery and recovery ownership require explicit
operational configuration and approval. Do not assume backups run automatically.
Do not delete backups or regenerate keys to resolve a failure.

### Update the application

1. Stop writes and create a verified, matching backup as described above.
2. Update the source while preserving the installation's data and keys.
   For Compose, use the same project name and volumes when rebuilding.
3. Start the application using its original deployment method. Review startup
   and migration output.
4. Verify sign-in, 2FA, messaging and file access before reopening access.
5. If an upgrade fails, preserve the failed state. Review the
   [cutover and rollback procedure](PG10-CUTOVER-AND-ROLLBACK.md) before restoring
   or switching back, especially if the new database has accepted writes.

### Network and host configuration

For native Windows LAN access, follow the [network and certificate instructions](WINDOWS-NATIVE-POSTGRESQL.md#automatic-private-lan-access). Review the installation CA fingerprint before trusting it on another device. For Compose, configure a trusted HTTPS reverse proxy and restrict access as described in the [deployment guide](DOCKER-DEPLOYMENT.md).

#### Connect another device over the LAN

1. Start XACIONA on the Windows host and wait for the launcher to finish its
   LAN checks. Copy the HTTPS LAN URL printed by the launcher, for example
   `https://<LAN-IP>:8484/`.
2. On the phone or other PC, obtain the **public CA certificate** from
   `http://<LAN-IP>:8484/xaciona-ca.cer`, or transfer that public certificate
   through another trusted channel.
3. Compare the certificate's SHA-256 fingerprint with the fingerprint
   independently displayed by the XACIONA host. Do not install or trust the
   certificate unless the fingerprints match. Downloading a certificate over
   HTTP by itself does not prove that the certificate is authentic.
4. Install the public CA certificate using the device's certificate/trust
   settings. On iOS, enable full trust for the installed certificate when the
   device requires it.
5. Open the HTTPS LAN URL from step 1 and sign in.

Only the **public CA certificate** is distributed to client devices. Never
copy or transfer the CA private key, server private key, or credential bundle.
Some organization-managed Android and iOS devices prohibit user-installed
certificate authorities. Device-specific screens and compatibility vary and
have not been verified for every phone or operating-system version; follow the
device owner's security policy if certificate installation is blocked.

If using a reverse proxy, configure `XACIONA_ALLOWED_HOSTS` narrowly. Use
`XACIONA_TRUSTED_PROXY_IPS` for the Compose server proxy and
`XACIONA_TRUSTED_PROXY_CIDRS` for application-level client-address trust. Do not
trust arbitrary forwarded headers. See [request security controls](../SECURITY.md#7-host-origin-csrf-and-first-run-protections).

### Live delivery across workers

1. Keep one application worker for the recommended deployment.
2. If evaluating multiple workers, provision a dedicated Redis ACL account and
   configure `XACIONA_REDIS_ENABLED`, `XACIONA_REDIS_URL` and
   `XACIONA_WS_SHARED_CONNECTIONS` on every worker.
3. Cross-worker delivery is off by default. Enabling `XACIONA_WS_PUBSUB`
   also requires shared admission and the same database, Redis namespace and
   rate-limit key across workers. Keep credentials in protected configuration.
4. Test delivery and reconnection in an isolated environment. Redis admission
   fails closed during outages. Pub/Sub notifications can be missed, so clients
   refresh history. See [WebSocket security](WEBSOCKET-SECURITY.md) for setup,
   limits and the single-worker recommendation.
## Current security limitations

- XACIONA is not end-to-end encrypted. The server can access messages and uploaded files.
- Message content and ordinary file blobs are not application-encrypted at rest.
- Security Layer 7 is only at Phase 7.2 in this revision. The extension policy and admin approval do not validate file contents. Signature/MIME verification, quarantine, malware scanning, and archive inspection remain future phases.
- The Layer 6 HMAC chain is tamper-evident, not an absolute defense against an attacker who controls the host, database, and audit key.
- Layer 6 event coverage is still expanding; not every application or file event is currently audited.
- Calls, end-to-end encryption, cloud-drive integration, and external audit forwarding are not implemented.
- The mobile navigation has no dedicated Archive destination in this revision; Archive is available from the desktop rail.

Use the private vulnerability-reporting process in [`SECURITY.md`](../SECURITY.md) for suspected security issues. Do not place exploitable details in public tickets.

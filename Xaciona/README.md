# XACIONA

XACIONA is a self-hosted messaging application for a private office or local network. It is distributed under a source-available proprietary license; it is not an Open Source-licensed project. One computer runs the application server; other people connect to it using a web browser on the same network. The application serves its own interface assets and stores accounts, conversations, settings, and uploaded files on the host computer.

This document describes the code and features in this repository revision. It includes installation, first-run setup, account lifecycle, administration, messaging, storage, security, testing, and the purpose of each project file.

## Contents

1. [Project capabilities](#project-capabilities)
2. [Requirements](#requirements)
3. [Installation and startup](#installation-and-startup)
4. [First-run administrator setup](#first-run-administrator-setup)
5. [Creating and approving a user account](#creating-and-approving-a-user-account)
6. [Signing in and signing out](#signing-in-and-signing-out)
7. [Messaging and file sharing](#messaging-and-file-sharing)
8. [Groups, roles, and administration](#groups-roles-and-administration)
9. [Profile, privacy, and account management](#profile-privacy-and-account-management)
10. [Deleting an account](#deleting-an-account)
11. [Message retention, reports, and attachment removal](#message-retention-reports-and-attachment-removal)
12. [Security model and operational guidance](#security-model-and-operational-guidance)
13. [Configuration and persistent data](#configuration-and-persistent-data)
14. [Project file reference](#project-file-reference)
15. [API and real-time interface overview](#api-and-real-time-interface-overview)
16. [Tests](#tests)
17. [Known limitations](#known-limitations)
18. [License, contributions, and security reports](#license-contributions-and-security-reports)

## Project capabilities

### Accounts and authentication

- First-run creation of a server administrator from the server terminal.
- User registration through a join request that requires administrator approval.
- Administrator-created user accounts through the People and groups interface.
- Unique usernames containing letters, numbers, periods, hyphens, or underscores; usernames are 3 to 32 characters long.
- Passwords of at least 8 characters.
- Password hashing using Argon2.
- Login throttling after repeated failed attempts.
- Optional authenticator-app two-factor authentication using six-digit, time-based one-time passwords (TOTP).
- Session cookies with a 14-day maximum lifetime.

### Conversations and messages

- One-to-one direct messages.
- Chat groups and announcement channels.
- Live message delivery over WebSocket connections.
- Stored message history and loading of earlier messages.
- Message search within the open conversation and conversation-list search.
- Replies, message forwarding, emoji reactions, message pinning, and personal starred messages.
- A right-click message menu on desktop and a long-press menu on touch devices.
- A recently used emoji row and a searchable emoji picker. The recent emoji list is kept in the browser's local storage.
- Message reporting with a 60 percent eligible-member threshold and immediate administrator-report moderation.
- Message deletion restricted to the sender or an administrator, with server-side authorization and an attributed tombstone.
- Unread counts and online-presence indicators, subject to each user's privacy settings.

### Image and file sharing

- File uploads divided into 8 MiB chunks, with upload status and resumable transfer support.
- Drag-and-drop uploads and an attachment picker for files, pictures, documents, audio, and local folders.
- Inline previews for PNG, JPEG, GIF, and WebP images.
- Consecutive image messages from the same sender, sent within a 120-second interval, are displayed as a gallery. The gallery shows up to four tiles and indicates additional images with a count. Selecting a tile opens the gallery viewer.
- Individual attachment downloads.
- A grouped image download is packaged as a ZIP file. Text messages can be downloaded as TXT files.
- Attachment removal by the original sender or an administrator, with an immutable username snapshot and deletion timestamp retained on the message.
- Missing server-side media is distinguished from an attachment removed through XACIONA; the interface does not guess who deleted an externally missing file.

The attachment picker item labelled **Drive** currently opens the browser's local folder picker where supported. It is not connected to Google Drive, OneDrive, or another cloud storage provider.

### Interface and settings

- Light, dark, and system theme modes.
- Responsive, full-screen interface for desktop and mobile browsers.
- A single-row message composer with the attachment button, text field, and send button; the reply preview sits above that row.
- Centered settings pages for Profile, Privacy, Account, Admin Management, and the administrator-only Server dashboard.
- The Server dashboard reports XACIONA-managed file storage, active upload reservations, physical host-disk free space, live CPU and RAM use, XACIONA process memory, swap, host network throughput, and supported GPU metrics. CPU, RAM, process-memory, GPU, and network history are drawn as live-updating sparklines.
- Administrators can type a whole-number managed file-storage quota from 1 GB through 1,048,576 GB (1 PiB). A separate 1 GB emergency reserve is available above the configured quota; the dashboard raises a warning immediately when that reserve is used and blocks new uploads once the combined configured quota and reserve are exhausted.
- The quota applies to file blobs stored under `data/files` plus the sizes reserved by active uploads. SQLite stores file metadata, not the uploaded file contents. A separate host-disk check prevents an upload from consuming the final 256 MiB of physical free disk space.
- Uploads are transferred in 8 MiB chunks, with at most three active uploads per user and twenty across the server. The server streams and enforces the chunk-size limit even when a client omits or falsifies `Content-Length`. Abandoned uploads are cleaned up after 24 hours.
- An administrator-only Users table shows each account's count of currently stored uploads and their total bytes, group and direct-message access, and live online/offline WebSocket connection status. Group names are listed once even when a group has several members.
- GPU telemetry is read from `nvidia-smi` and is therefore available only when a supported NVIDIA driver and utility are installed. On other hardware, the dashboard explicitly shows GPU metrics as unavailable rather than reporting fabricated values. Network throughput is host-wide across the machine's network interfaces, not isolated to XACIONA's socket traffic.
- Animated in-app dialogs for confirmations, emoji selection, image galleries, and message actions.
- Rounded, squircle-style interface components and XACIONA branding.
- Browser-installable web app manifest and locally served branding assets.

## Requirements

- Python 3.10 or newer.
- A supported Windows, Linux, or macOS environment.
- A modern browser with JavaScript enabled.
- Network access between the server and client devices. The server computer must permit inbound connections on the selected port when other devices are expected to connect.

The launch scripts install Python dependencies from `requirements.txt`. An internet connection is normally required the first time dependencies are installed. Once dependencies are present, the application itself operates as a self-hosted service and does not require a cloud account or external messaging provider.

## Installation and startup

### Windows

1. Install Python 3.10 or newer. During installation, enable the option to add Python to `PATH`.
2. Extract the XACIONA project folder to a location where the Windows user account can write files.
3. Double-click `start.bat`.
4. On the first launch, the script creates a `.venv` virtual environment and installs the packages in `requirements.txt`. On later launches, it checks the requirements again so packages added by an update are installed into an existing environment.
5. Complete the administrator setup described below.
6. Open the local address printed in the terminal. With the default HTTPS launcher, this is normally `https://localhost:8484` on the server computer and `https://<server-LAN-address>:8484` from another device.

Keep the terminal window open while XACIONA is running. Closing it or pressing Ctrl+C stops the server.

### Linux and macOS

From a terminal, change to the extracted project directory and run:

```sh
chmod +x start.sh
./start.sh
```

The script creates `.venv` if it does not exist, installs or updates the packages in `requirements.txt`, and starts XACIONA with HTTPS enabled.

### Manual installation

Windows PowerShell:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run.py --https
```

Linux or macOS:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python run.py --https
```

For a local development run without HTTPS, use `python run.py`. Plain HTTP defaults to port `8000`; HTTPS defaults to port `8484`.

### Startup options

`run.py` supports the following command-line options:

| Option | Purpose |
|---|---|
| `--host ADDRESS` | Interface to bind. The default is `0.0.0.0`, which makes the service reachable from the LAN. Use `127.0.0.1` to restrict it to the local computer. |
| `--port PORT` | Override the default port: `8000` for HTTP or `8484` for HTTPS. |
| `--https` | Enable HTTPS and create a self-signed certificate in the data folder when a certificate has not been supplied. |
| `--cert FILE --key FILE` | Use a supplied TLS certificate and private key. Both options must be supplied together. |
| `--no-mdns` | Disable optional local network name discovery for `xaciona.local`. |

For example, to run HTTPS on port 9443 with a supplied certificate:

```sh
python run.py --port 9443 --cert server.pem --key server-key.pem
```

The optional `zeroconf` dependency advertises the service as `xaciona.local` on networks that support multicast DNS. If discovery is unavailable, use the IP address printed by the server.

### Connecting from other devices

Use the network URL printed by the server terminal. Both devices should be able to reach each other on the local network, and the server firewall must allow the configured port. A VPN or separate routed network may require additional firewall and routing configuration.

The default HTTPS certificate is self-signed. Browsers therefore show a certificate warning until the certificate is trusted. For a managed deployment, use a certificate issued by a trusted internal certificate authority or a tool such as `mkcert`, and pass the resulting certificate and key using `--cert` and `--key`. Do not treat a browser warning as proof that the server identity has been verified.

## First-run administrator setup

When the database contains no user accounts, `run.py` initializes the database and prompts in the terminal for:

- Administrator username.
- Administrator password.

The username must be 3 to 32 characters and may contain letters, numbers, periods, hyphens, and underscores. The password must contain at least 8 characters. The password is stored as an Argon2 hash, not as plaintext.

The first-run account becomes the server administrator. XACIONA also creates the default **General** chat group and gives the administrator the group-admin role in that group.

This prompt appears only when the configured database has no users. If an existing `data/officechat.db` is present and contains accounts, the first-run setup is skipped. Protect the data folder: it contains the database and other server-side secrets.

## Creating and approving a user account

There are two supported account-creation paths.

### User-submitted join request

1. Open the XACIONA sign-in page.
2. Select **New Here?**.
3. Enter a username, password, password confirmation, display name, and optional bio.
4. Optionally select a profile picture. The supported picture formats are PNG, JPEG, GIF, and WebP, with a maximum upload size of 30 MiB. The full signup JSON request is capped at 42 MiB; the server enforces this against the actual streamed body even if `Content-Length` is omitted.
5. Submit the request.
6. Wait for a server administrator to review it in **Settings → Admin Management**.

A submitted request is pending, not an active account. The person cannot sign in until the administrator approves the request. The server administrator receives an in-app notification when a request arrives. The applicant can check the request status and resubmit a rejected request while the rejection limit has not been reached.

After the third rejection, the submitted password hash and profile fields are erased from the join-request record. The minimal request-status record remains so that the old request token can report that the request was rejected and its submitted data was purged. A new request cannot be resubmitted using that exhausted request token.

Once approved, the user is created as a standard member and is added to the General group if it exists. Approval does not grant administrator privileges.

### Administrator-created account

A server administrator can create an account directly:

1. Open **People** from the application sidebar.
2. Use the **Add a person** form.
3. Enter the username, display name, and a temporary password of at least 8 characters.
4. Select the administrator option only when the new person should receive server-wide administrator privileges.
5. Select **Add person**.
6. Give the new user their temporary password through an appropriate private channel.

Administrator-created users do not need to pass through join-request approval. The administrator can later reset a password, change a user's administrator status, or deactivate/reactivate the account from the same People interface.

## Signing in and signing out

Approved users sign in with their username and password. If authenticator-app two-factor authentication is enabled, the sign-in flow asks for a six-digit code after the password has been accepted.

Sessions are represented by an opaque cookie. The session lifetime is 14 days. The cookie is configured as HttpOnly and SameSite Strict; the Secure attribute is enabled when the application is served over HTTPS.

To sign out, open **Settings → Account** and choose **Log out**. The server invalidates the current session, closes WebSocket connections attached to that exact session, and clears the browser cookie.

Open **Settings → Account → Active Sessions** to review the browsers and devices signed in to your account. Each entry shows a browser/operating-system label, the source IP address recorded at sign-in, creation time, last activity, expiry, and whether it is the current browser. You can sign out an individual remote session or choose **Sign out all other devices**. The bulk action requires the account password and, when two-factor authentication is enabled, a fresh authenticator code. A user can only inspect or revoke sessions belonging to their own account. Session identifiers shown in the interface are opaque management IDs; authentication tokens and token hashes are never returned.

## Messaging and file sharing

### Direct messages

Select **Start a new chat**, choose a person, and open the conversation. A direct conversation can only be created with an active, non-blocked user. Blocking between either participant makes the direct conversation unavailable for sending and downloading.

### Groups and announcement channels

Server administrators can create a group from **New group**. Choose a name, select either a chat group or an announcement channel, and optionally add members. Group membership and roles can later be managed from the group member panel by a group manager.

A chat group allows its members with the Member or Admin role to post. In an announcement channel, only group members with the Admin role can post; other members can read but cannot send messages. A Read only member cannot post in either group type.

### Message actions

Open a message's interaction menu by right-clicking it on desktop or pressing and holding it on a touch screen. The menu provides the actions available to the current user:

- **React:** choose one of the recent emojis or open the searchable emoji picker. Reactions are saved on the server and can be removed by the person who added them.
- **Reply:** quote the selected message in the composer and send a reply linked to the original message.
- **Forward:** copy a message to another conversation in which the user can post. Attachments are copied into the destination conversation.
- **Pin / Unpin:** available to group managers in non-DM groups. A server administrator can manage non-DM groups; a group admin can manage the group where they hold that role.
- **Star / Remove from Starred:** save a personal bookmark. The star icon beside conversation search opens **Starred items**. The server returns up to 200 starred messages for the signed-in user.
- **Report:** submit a message report to moderation. Reporting one's own message is not allowed.
- **Download:** download an individual file, a grouped image ZIP, or a TXT representation of a text message.
- **Delete:** available for the sender's own message, a group administrator in that group, or a global administrator. A regular member cannot delete another member's message and does not see a Delete action for it. The server independently enforces this authorization and rejects unauthorized delete requests. An authorized deletion removes the message content and attachment for everyone and leaves a tombstone identifying the actor. When the sender deletes their own message the tombstone reads **@username deleted the message**. When an administrator removes another member's message it reads **Deleted by @admin**.
- **Delete attachment:** available to the sender, a group administrator in that group, or a global administrator when the message contains an attachment. This removes only the media reference while keeping any text in the message. If a user deletes the attachment through XACIONA, the media placeholder reads **Deleted by @username**. If the file disappears outside XACIONA, only the media placeholder reads **This message is deleted from the server**. A regular member cannot remove another member's attachment.

Consecutive image messages from the same sender are combined into a gallery when each adjacent upload is no more than 120 seconds apart. The gallery displays a maximum of four preview tiles and overlays a remaining-image count when more images belong to the group. Selecting a tile opens the gallery dialog. The grouped download endpoint builds a ZIP archive for the image sequence.

### File upload behavior

Files are transferred in chunks of up to 8 MiB. The server streams each request body and enforces the chunk bound even when a client omits or falsifies the Content-Length header. The server records upload progress so a client can resume a transfer after a connection interruption. A user can have at most three unfinished uploads, the server enforces a global cap of 20 unfinished uploads, and no more than eight chunk request bodies are read concurrently. Abandoned uploads are removed after 24 hours by the hourly maintenance task, or during server startup.

The administrator sets the managed storage quota in **Settings → Server** by entering a whole number from 1 to 1,048,576 GB. Values are stored in binary GiB-sized units (1 GB in the interface is 1,024³ bytes). This supports enterprise-scale quotas such as 2,048 GB and provides a maximum configured quota of 1 PiB. XACIONA permits a separate fixed 1 GiB emergency reserve above the selected quota. When occupied storage and active upload reservations exceed the selected quota, the dashboard warns administrators that the reserve is being consumed. New uploads are rejected once the configured quota plus the reserve is exhausted. The server also checks physical disk space and keeps a 256 MiB free-space safety margin. A single file cannot exceed the absolute 16 GiB application ceiling, even when the aggregate server quota is larger, and the active server quota may impose a lower effective maximum.

The storage bar includes stored file sizes and the full sizes reserved by unfinished uploads. XACIONA stores file contents in `data/files/` and in-progress upload content in `data/uploads_tmp/`; SQLite stores the file metadata and upload reservations. The configured quota is an application-managed file-storage limit, not a reservation of the host disk's entire capacity. The dashboard separately displays host disk capacity and free space.

## Groups, roles, and administration

XACIONA has a server-wide administrator role and three group membership roles.

| Capability | Server administrator | Group admin | Member | Read only |
|---|---:|---:|---:|---:|
| Create accounts and manage server-wide users | Yes | No | No | No |
| Create or delete non-DM groups | Yes | No | No | No |
| Add/remove group members and change group roles | Yes, in groups they can manage | Yes, in their group | No | No |
| Post in a chat group | When a member with posting permission | Yes | Yes | No |
| Post in an announcement channel | When a group admin member | Yes | No | No |
| Read or download group content | Only if a member | Yes | Yes | Yes |
| Pin or unpin messages | In groups they can manage | In their group | No | No |

Server administrators can use **People** to add accounts, reset passwords, grant or remove server-admin status, deactivate or reactivate accounts, and inspect group membership counts. The **Admin Management** settings page contains both pending join requests and a **Manage Accounts** directory directly below them. The directory lists every server account with its username, role, creation date, uploaded-file count and size, authored-message count, group/direct-message access, and online/offline activity. It refreshes automatically every 12 seconds while the Admin Management page remains open, and also provides a manual refresh action.

### Manage Accounts and permanent deletion

The **Manage Accounts** directory is available only to server administrators. Administrators can refresh the directory and permanently delete another account. The current administrator account is shown but cannot be deleted from its own session. Deleting an active administrator is blocked if it would leave the server without an active administrator.

Permanent deletion requires the administrator's current password and the exact typed phrase `DELETE @username`. Administrators with two-factor authentication enabled must also provide a fresh, non-replayed authenticator code. The server checks these requirements and the administrator role independently of the client interface.

The deletion operation removes the target account and its profile/avatar, credentials, 2FA secrets, sessions, login challenges, settings, privacy exceptions, blocks, pending uploads, uploaded files, authored messages, reactions, stars, reports, and message-deletion records. The account's approved join-request record and request-token hash are also removed. Active WebSocket connections are revoked immediately and presence/group views are refreshed.

Direct-message conversations involving the deleted account are permanently removed for both participants, including the other participant's messages and files in those direct conversations. In shared group conversations, the group remains for its other members; messages authored by the deleted account are removed. All files uploaded by the deleted account are removed even when referenced by another member's message; the other member's text remains and the missing-media notice is shown. A group with no remaining members is removed. If the deleted account was the only group administrator, an active remaining member is promoted so the group is not left without an administrator. Shared group creator attribution is cleared when the creator account is removed.

This is a destructive server-side purge, not the user's self-service account deletion flow. Back up the full `data/` directory before using it in production. The confirmation dialog describes the scope, and the action cannot be undone.

The administrator-only **Server** settings section contains three operational views:

- **File storage:** occupied file bytes, active upload reservations, configured quota, the additional 1 GiB emergency reserve, and actual free space on the host disk. The administrator can enter a configured quota from 1 GB to 1,048,576 GB (1 PiB) in the Server settings text field. A warning appears while the emergency reserve is in use. Lowering the quota does not delete existing content, but it may block new uploads until usage returns below the new quota plus reserve.
- **Live monitor:** host CPU and RAM use, XACIONA process CPU and resident memory, swap use, and inbound/outbound network throughput with live trend lines. NVIDIA GPU utilization and VRAM are shown when `nvidia-smi` and a supported NVIDIA driver are installed. If those tools are not available, GPU metrics are explicitly marked unavailable; other metrics continue to work.
- **Users:** account username, number and total size of uploaded files, accessible groups and direct conversations, and online/offline status. Online status indicates an active XACIONA WebSocket connection, not merely an unexpired login session.

Only a signed-in global administrator can read the dashboard or change its storage quota. Both endpoints enforce this permission on the server.

A server administrator does not automatically become a member of every private group. Group membership is required to read that group's messages and files.

## Profile, privacy, and account management

Open **Settings** from the application toolbar. The settings workspace contains Profile, Privacy, Account, and, for server administrators, Admin Management. Settings pages use a centered layout on desktop and mobile.

### Profile

- Display name: required, up to 20 characters.
- Username: unique, 3 to 32 characters; once changed successfully, it cannot be changed again for 12 days.
- Bio: optional, up to 30 characters.
- Profile picture: PNG, JPEG, GIF, or WebP; maximum upload size 30 MiB. The interface includes a circular cropper.

The current profile editing screen centers the Name, Username, and Bio labels and their input text. The Profile picture label appears below the circular picture.

### Privacy

The user can configure visibility for the profile picture, About/bio, and activity indicator. Each visibility field supports:

- Everyone.
- My Contacts.
- My Contacts Except.
- Nobody.

A contact is a user with whom a direct conversation exists. The exception controls can exclude selected contacts from a visibility category. The **Show active indicator** setting controls whether the user's activity is shared and also opts the user out of seeing other users' online indicators when disabled.

The blocked-contacts area lists blocked accounts and provides controls to block or unblock users. A block prevents starting a new direct message and prevents messaging/file access in an existing direct conversation. It also hides presence and private profile fields between the two users.

### Disappearing-message defaults

The Privacy settings page can set a default duration for newly created one-to-one chats:

- Off.
- 24 hours.
- 7 days.
- 90 days.

The person who creates a new direct conversation supplies the default that is stored on that conversation and applies to both participants. Changing the preference later does not alter existing conversations. The current setting is a default for new direct messages, not a per-message timer control for existing groups.

### Account

The Account section provides:

- Authenticator-app two-factor authentication setup and disable controls.
- Password change after confirming the current password. The current session token is rotated, its expiry is renewed for the normal 14-day session period, and all other sessions are revoked.
- Active Sessions management, including individual remote sign-out and signing out all other devices.
- Log out of the current device.
- Temporary deactivation for 7 days, 1 month, 6 months, or a custom date within the next year.
- Permanent account deletion with password verification and typed confirmation.

When a password is changed, other active sessions and outstanding two-factor login challenges for that user are removed. The current browser receives a newly generated session token, while its old WebSocket connections are closed after the updated cookie has been delivered so they can reconnect using the rotated credential.

### Two-factor authentication setup

1. Open **Settings → Account** and begin authenticator setup.
2. Scan the displayed QR code with a TOTP-compatible authenticator application, or enter the displayed secret manually.
3. Enter the current six-digit authenticator code to confirm enrollment.
4. After enrollment, future sign-ins require a code that changes every 30 seconds.

To disable two-factor authentication, the user must provide both their account password and a valid authenticator code. TOTP secrets are encrypted on the server using the local `data/totp.key` key file. This key must be included in secure backups. If it is lost or replaced while encrypted TOTP secrets remain in the database, those secrets cannot be decrypted and users may be unable to complete two-factor sign-in.

## Deleting an account

A user can delete their own account from **Settings → Account → Delete account**:

1. Open the Delete account dialog.
2. Enter the current account password.
3. Type `DELETE` exactly into the confirmation field.
4. Confirm the operation.

The server signs the user out, removes the active sessions and login challenges, clears the personal profile data and avatar, disables two-factor authentication, removes the user's privacy settings and block relationships, and replaces the account identity with the **Deleted User** display name. The account can no longer be used to sign in.

Historical messages are retained in conversations and attributed to **Deleted User**. Account deletion is therefore not a request to erase every historical message or attachment previously shared by the account. Group membership records and message history may remain to preserve conversation history.

The only active server administrator cannot delete or deactivate their account. Another active server administrator must be added first. The same safeguard applies to self-deactivation of the only active server administrator.

Temporary deactivation is different from deletion. A deactivated account is signed out and cannot sign in until its configured reactivation time. After that time, it becomes active again when the account next attempts to sign in or is checked by an authenticated request.

## Message retention, reports, and attachment removal

### Reports and moderation

A user cannot report their own message. Reports are recorded once per user per message. The server calculates a community threshold equal to 60 percent of eligible non-admin group members, rounded up with a minimum threshold of one report. Group administrators and global administrators are excluded from the community threshold. When the threshold is reached, the message body and attachment reference are removed and the message is replaced with the label **Mass report take placed**.

A server administrator's report or a group administrator's report triggers immediate moderation. The replacement label identifies the reporter as **Reported by @username**. If a moderated attachment is not referenced by another message, its file record and server-side blob are deleted.

### Attachment removal and deleted-file attribution

The sender or a group manager can remove an attachment from a message. The message row and any text remain, while only the attachment is removed. XACIONA records the deleting user's ID, a snapshot of the username at the time of deletion, the deletion timestamp, and the deletion source. The username snapshot preserves accurate historical attribution if the account is later deleted or the username changes. The media placeholder displays **Deleted by @username** for an in-app deletion; it does not also display the server-missing notice.

XACIONA also detects an attachment whose file record or physical server-side blob is missing even though the message retains its attachment metadata. Those cases are classified as **server_missing** and display **This message is deleted from the server** without assigning responsibility to the sender or another user. If an image disappears after the conversation has already loaded, its preview or gallery tile is replaced with the same server-deletion notice. Moderated attachments are represented by their moderation label rather than by an attachment-deletion attribution.

Existing databases are migrated without discarding message history. For rows created by earlier XACIONA builds, the migration recovers the deleting username from the prior `deleted_by_user_id` field where possible and snapshots it into the new attachment-attribution fields. Older externally missing files for which no actor was recorded remain unattributed rather than being assigned to the message sender.

### Message deletion

Message deletion is restricted by both the interface and the server API. A regular member may delete only messages they sent. They do not see a Delete option on another member's message, and a direct API request to delete another member's message is rejected with HTTP 403. There is no viewer-only **Delete for me** action in this version. Messages previously hidden locally by an earlier application version are included in history again; the legacy per-viewer deletion records are no longer used to filter conversation history or Starred Items.

The sender can delete their own message for everyone. A group administrator can delete another member's message in the group they administer, and a global administrator can delete another member's message. XACIONA soft-deletes the message content and media, removes its reactions and pin state, retains the deletion actor's username snapshot, and displays a tombstone. A sender deleting their own message is shown as **@username deleted the message**. When an administrator deletes another member's message, the notice is **Deleted by @admin**. Already deleted or moderated notices cannot be deleted again; they remain visible as conversation context.

### Disappearing messages and server cleanup

Expired messages are filtered from the conversation history and are permanently deleted from the database when the server's expiry-cleanup routine runs. That routine runs during application startup and when message history or grouped-message download is requested. Files that are no longer referenced by any message are removed from the file table and server-side file directory.

The browser also schedules a UI refresh for the next message expiry. This refresh is a presentation behavior; server-side cleanup remains responsible for database and file removal. If the application is idle after a message expires, the database cleanup may wait until the next startup or applicable history/download request.

## Security model and operational guidance

XACIONA includes application-level security controls, but it is not an end-to-end encrypted messenger and should be deployed as a service whose server computer and administrators are trusted.

### Authentication and sessions

- Passwords are hashed with Argon2 through `argon2-cffi`.
- Session tokens are generated from cryptographically secure random bytes. Only SHA-256 hashes of session tokens are stored in SQLite.
- Session cookies are HttpOnly and SameSite Strict. The Secure cookie attribute is enabled for HTTPS requests.
- Sessions expire after 14 days. The database stores an independent opaque session ID, creation and last-activity timestamps, a bounded user-agent string, and the direct client IP address for account-owner session review. Existing session rows receive these metadata fields through a forward-only migration without changing their token hashes or expiry times.
- The **Settings → Account → Active Sessions** interface is owner-scoped. Session-list responses are marked `Cache-Control: no-store`; API responses never include cookie values or token hashes.
- Individual session revocation removes only the selected session and closes WebSockets authenticated by that session. Other devices remain connected.
- **Sign out all other devices** requires the current password and, when TOTP is enabled, a non-replayed current authenticator code. The current session is preserved.
- Password changes rotate the current session token, remove all other session rows, and close the old WebSocket connections. Administrator password resets and account deactivation continue to revoke all sessions for the affected user.
- Every WebSocket is checked against its exact database session when it connects, before processing inbound events, and on a server-side revalidation timer (20 seconds). Revoked or expired sessions are closed and cannot reconnect with the old cookie.
- `last_seen_at` is updated at a bounded interval rather than on every request. Device labels are display-only values derived from the supplied browser user-agent. IP addresses are informational and are captured from the direct network peer; X-Forwarded-For is not trusted unless a deployment deliberately configures a trusted proxy.
- Online presence is based on live WebSocket connections across all of a user's sessions. Revoking one device does not show the user offline while another session remains connected.
- Personal session controls are located under **Account**. The **Server** section remains dedicated to infrastructure metrics and storage. Existing administrator password-reset and account-deactivation actions revoke every session of the affected account; a separate global session console is not part of this layer.
- The launcher uses a single Uvicorn process. The WebSocket Hub is process-local; if multiple workers are deliberately used with a shared database, other workers detect revocation on their next 20-second session revalidation rather than receiving an immediate cross-worker event. Immediate multi-worker revocation would require a shared event bus.
- Five failed password attempts for the same client-address and username key trigger a 60-second login lockout. The failed-attempt counters are held in server memory and reset when the server restarts.
- Two-factor authentication uses time-based six-digit codes. The server prevents reuse of an already accepted time-step counter and limits attempts for a pending login challenge.
- TOTP secrets are encrypted at rest with a Fernet key stored in `data/totp.key`.

For the implementation details, session schema, API behavior, WebSocket lifecycle, and deployment assumptions, see [`docs/SECURITY_LAYER_2.md`](docs/SECURITY_LAYER_2.md).

### Request and browser protections

- Cross-origin write requests are blocked when the supplied Origin host does not match the request host.
- WebSocket connections apply the same origin-host check and require an unexpired database session. Each live socket is bound to the exact session that authenticated it and is periodically revalidated even when a backgrounded browser does not send heartbeat pings.
- The application sets `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and `X-Frame-Options: DENY` response headers.
- A Content Security Policy restricts script and connection sources to the application origin, disallows plugin objects, prevents base-URL changes, and prevents framing. File responses use a separate sandbox policy.
- File and avatar access checks the signed-in user's group membership and relevant privacy/blocking rules.
- Profile-picture uploads are restricted to PNG, JPEG, GIF, and WebP, and the server checks the content signature as well as the declared image type.
- The API documentation and OpenAPI schema endpoints are disabled in the FastAPI application configuration.

These controls reduce common risks but do not replace secure network configuration, server patching, backups, operating-system access controls, or a security review before exposing the service beyond a trusted LAN.

### Transport security

Use HTTPS for real accounts and confidential conversations. Plain HTTP does not encrypt usernames, passwords, session cookies, message content, or file transfers in transit. The default `--https` mode creates a self-signed certificate for the server computer and its LAN address. A self-signed certificate encrypts the connection but is not automatically trusted by client browsers. For a managed installation, provision and trust an appropriate certificate and private key.

Do not expose the default server directly to the public internet without additional deployment controls, network protection, monitoring, and a security assessment.

### Data at rest and server trust

Messages, ordinary uploaded files, profile pictures, and the SQLite database are stored on the server without application-level encryption at rest. The server administrator and anyone who obtains access to the server filesystem or database may be able to read this information. TOTP seeds are separately encrypted using `data/totp.key`.

Use full-disk encryption such as BitLocker, FileVault, or LUKS on the server computer. Restrict filesystem permissions for the project and data directories. Protect backups as confidential data. Keep the database, files directory, and TOTP key in consistent backups; losing `totp.key` can make existing encrypted authenticator secrets unusable. TLS certificate private keys should also be protected.

### Deployment and availability

- XACIONA runs as one application server process and uses SQLite for persistent storage.
- First-run administrator setup, password login, 2FA, signup, join-request, sensitive-account (including individual session revocation), selected administrator operations, and upload initiation use persistent SQLite-backed rate limits. Failed-verification cooldowns survive restarts and progressively increase from 60 seconds up to a maximum of 60 minutes. Account-wide risk cooldowns throttle incorrect credentials while allowing valid credentials to complete sign-in from another source.
- Signup requests are capped at 42 MiB based on bytes actually streamed, even when `Content-Length` is omitted. Up to three signup bodies are buffered concurrently to bound memory use before profile-image validation.
- Rate-limit events are privacy-preserving: limiter keys use HMAC-SHA-256 fingerprints and event source hints are masked. The administrator-only **Settings → Server → Security & Rate Limits** panel displays fixed policies, aggregate event counts, recent trigger events, and active cooldowns. The first release is read-only.
- `data/rate_limit.key` is a dedicated 32-byte HMAC key. Back it up together with `data/officechat.db`; XACIONA refuses to start if the key is missing or replaced while its database integrity marker exists. Do not commit or share this key.
- Uploads have an 8 MiB enforced request-chunk cap, up to three unfinished uploads per user, a global unfinished-upload cap, a 24-hour stale-upload cleanup period, a disk free-space safety margin, and a quota reservation check. These limits reduce accidental or abusive resource exhaustion but are not a substitute for operating-system quotas, a reverse-proxy request limit, firewall controls, backups, and monitoring.
- The live monitor uses `psutil` for host and process metrics. GPU telemetry currently supports NVIDIA systems exposing `nvidia-smi`; GPU metrics are unavailable on unsupported hardware or when the NVIDIA utility is not installed.
- Large-file performance depends on the server's disk, memory, browser, and network resources. Test the intended file sizes and user load before relying on the service for production workloads.
- The server process must remain running for users to connect and exchange live messages.
- Startup now defers disk-directory scans and expired-record cleanup to a background maintenance task. The HTTP listener can become ready before housekeeping walks a large upload directory or prunes old messages. Maintenance begins shortly after startup and repeats hourly.
- A minimal readiness endpoint is available at `GET /healthz` and returns only `{"status":"ok"}`. It is intended to distinguish an app/listener problem from `.local` name resolution or a firewall/port problem.
- `run.py` verifies `data/rate_limit.key` before launching Uvicorn and prints a direct recovery error if the key is missing, invalid, or does not match the database. Uvicorn startup/bind messages are shown in the console.
- When using the default HTTPS launcher, open the exact URL shown in the terminal, normally `https://xaciona.local:8484` or `https://localhost:8484`. Do not omit `:8484`: `.local` name discovery resolves the server address but does not make a browser automatically use XACIONA's non-default port. Check `https://localhost:8484/healthz` on the server computer to separate application readiness from mDNS or LAN firewall problems.

## Configuration and persistent data

Configuration is read from environment variables in `app/config.py`.

| Variable | Default | Description |
|---|---|---|
| `XACIONA_DATA` | `./data` | Root directory for the SQLite database, uploaded files, temporary uploads, certificates, TOTP key, and rate-limit key. The legacy `OFFICECHAT_DATA` variable is accepted when `XACIONA_DATA` is not set. |
| `XACIONA_TRUSTED_PROXY_CIDRS` | Empty | Comma-separated proxy IPs/CIDRs allowed to supply the client address through forwarded headers. Leave empty for direct deployments. Configure only narrowly scoped proxies you control. |
| `XACIONA_MAX_FILE_GB` | Not used | The old environment-based single-file limit has been replaced by the administrator-managed Server storage quota. The absolute application ceiling for one file is 16 GiB, subject to the current managed quota and remaining emergency reserve. |

The default data directory contains:

| Path | Purpose |
|---|---|
| `data/officechat.db` | SQLite database containing users, credentials hashes, groups, membership, message metadata, settings, reactions, stars, reports, sessions, and upload records. |
| `data/files/` | Uploaded file contents. File metadata is stored in the database. |
| `data/uploads_tmp/` | In-progress and temporary upload content. Abandoned upload records and temporary content are cleaned up after 24 hours by hourly maintenance or during startup. |
| `data/totp.key` | Server-local Fernet key used to encrypt authenticator secrets. Keep this file private and include it in protected backups. |
| `data/rate_limit.key` | Dedicated 32-byte HMAC key for pseudonymous rate-limit identifiers. Back it up with the database; a missing or replaced key causes startup to fail rather than silently resetting persistent protection state. |
| `data/cert.pem` and `data/key.pem` | Default self-signed HTTPS certificate and private key, generated when starting with `--https` and no custom certificate. |

The data folder is excluded from source-control commits by `.gitignore`. Do not delete it when updating the application if existing accounts, messages, files, certificates, or TOTP setup must be preserved.

Example custom data directory:

Windows PowerShell:

```powershell
$env:XACIONA_DATA = "D:\XACIONA-data"
.\start.bat
```

Linux or macOS:

```sh
XACIONA_DATA=/srv/xaciona-data ./start.sh
```

Before performing an update, stop the server and make a backup of the entire data directory. For a consistent backup, do not copy a live SQLite database and its related files while the server is actively writing to them.

## License, contributions, and security reports

XACIONA is distributed under the **XACIONA Proprietary Software License, Version 1.1**, available in [`LICENSE.md`](LICENSE.md). The license permits personal and educational use, local evaluation and modification, and internal deployment in a Private Environment. It also permits a commercial organization to run XACIONA for its own internal employee and contractor communication. It does not authorize public redistribution, resale, external paid hosting, or public SaaS use without prior written permission. XACIONA is source-available proprietary software and is not licensed as Open Source software.

Contributions are governed by [`CONTRIBUTING.md`](CONTRIBUTING.md). Contributors retain ownership of their original contributions while granting the Licensor the rights described in that document. A first contribution must include the explicit acceptance statement required there before it can be merged. Third-party libraries and assets remain subject to their own licenses; review those terms before adding or redistributing them.

To report a suspected security vulnerability, use the private reporting instructions in [`SECURITY.md`](SECURITY.md). Do not publish exploitable details in a public issue or pull request. Security reports should be sent to **Darsh.seraphic@gmail.com**.

The license and contribution terms are project documents, not legal advice. The Licensor should obtain qualified Indian intellectual-property counsel review before relying on the documents for enforcement, commercial licensing, or dispute resolution.

## Project file reference

The repository is organized as follows:

```text
Xaciona/
├── README.md
├── LICENSE.md
├── CONTRIBUTING.md
├── SECURITY.md
├── .gitignore
├── requirements.txt
├── requirements-dev.txt
├── run.py
├── make_cert.py
├── start.bat
├── start.sh
├── docs/
│   ├── ADMIN_ACCOUNT_MANAGEMENT.md
│   ├── SECURITY_LAYER_2.md
│   └── SECURITY_LAYER_2_ARCHITECTURE_PLAN.md
├── app/
│   ├── __init__.py
│   ├── config.py
│   ├── db.py
│   ├── hub.py
│   ├── main.py
│   ├── security.py
│   └── static/
│       ├── app.js
│       ├── brand-logo.png
│       ├── emoji-data.js
│       ├── icon.svg
│       ├── index.html
│       ├── manifest.webmanifest
│       ├── style.css
│       └── theme-init.js
└── tests/
    └── test_api.py
```

| File or directory | Contents and responsibility |
|---|---|
| `README.md` | Project overview, feature guide, installation, account workflows, security notes, configuration, and maintenance documentation. |
| `LICENSE.md` | XACIONA Proprietary Software License, Version 1.1, including permitted personal and internal organizational use, restrictions, third-party notices, disclaimers, and licensing contact. |
| `CONTRIBUTING.md` | Contribution workflow, pull-request expectations, contributor representations, and the ownership-preserving license grant required for submitted contributions. |
| `SECURITY.md` | Private vulnerability-reporting instructions, coordinated-disclosure expectations, authorized-testing guidance, scope, and security limitations. |
| `docs/ADMIN_ACCOUNT_MANAGEMENT.md` | Administrator account directory, permanent deletion safeguards, data-erasure scope, notifications, and operational notes. |
| `docs/SECURITY_LAYER_2.md` | Implemented Security Layer 2 reference for session metadata, owner-scoped session APIs, WebSocket revocation, lifecycle rules, privacy, deployment assumptions, and automated verification. |
| `docs/SECURITY_LAYER_2_ARCHITECTURE_PLAN.md` | Original Security Layer 2 architecture baseline. |
| `docs/SECURITY_LAYER_3.md` | Implemented persistent request/failure budgets, progressive cooldowns, HMAC key protection, trusted-proxy configuration, dashboard behavior, retention, operational limits, and verification. |
| `docs/SECURITY_LAYER_3_ARCHITECTURE_PLAN.md` | Security Layer 3 design baseline, updated to reference the completed implementation. |
| `.gitignore` | Excludes the runtime `data/` directory, Python virtual environments, bytecode caches, and pytest caches from source control. |
| `requirements.txt` | Runtime Python dependencies: FastAPI, Uvicorn, WebSocket support, Argon2, cryptography, optional local network discovery, QR-code generation, and `psutil` for live server monitoring. |
| `requirements-dev.txt` | Includes runtime requirements plus HTTPX and pytest for development and automated tests. |
| `run.py` | Command-line entry point. Initializes the database, prompts for the first administrator when needed, repairs the `qrcode` dependency if it is missing, configures HTTP/HTTPS, prints connection addresses, and starts Uvicorn. |
| `make_cert.py` | Generates a self-signed HTTPS certificate with localhost, hostname, and detected LAN IP subject alternative names. Also detects the LAN IP address used by the launcher. |
| `start.bat` | Windows launcher. Creates `.venv` when missing, installs or updates dependencies on each run, and starts XACIONA with HTTPS. |
| `start.sh` | Linux/macOS launcher. Creates `.venv` when missing, installs or updates dependencies, and starts XACIONA with HTTPS. |
| `app/__init__.py` | Marks `app` as a Python package. |
| `app/config.py` | Reads environment variables and defines data paths, 8 MiB upload chunk limits, 16 GiB absolute per-file ceiling, configurable storage quota range, 1 GiB emergency reserve, active upload limits, free-disk safety margin, stale-upload retention, session duration, message length, and minimum password length. |
| `app/db.py` | Defines the SQLite schema, connection context manager, data-directory initialization, and forward-only migrations, including session IDs and device/activity metadata, persisted server storage settings, and message attachment/deletion metadata. |
| `app/security.py` | Password hashing and verification with Argon2, cryptographically secure session-token generation, and token hashing before storage. |
| `app/rate_limit.py` | Persistent SQLite-backed request and failed-verification rate limits, HMAC pseudonymous identifiers, progressive cooldowns, key-integrity checking, event retention, and administrator-safe summaries. |
| `app/hub.py` | Tracks authenticated WebSocket connections by user and exact session, broadcasts live messages and user-state events, filters online presence per recipient, and supports per-session or per-user connection revocation. |
| `app/main.py` | FastAPI application. Implements authentication, sessions, TOTP, signup and approval, profile and privacy settings, blocking, account management and permanent administrator account-data purging, user and group administration, roles, direct messages, message history, reactions, pins, stars, reports, sender and administrator message deletion, attachment deletion, quota-reserved and bounded chunked uploads, downloads, expiry cleanup, administrator server storage and metrics APIs, WebSocket messaging, security middleware, and static-file delivery. |
| `app/static/index.html` | HTML shell for the single-page application. Loads the theme initializer, web-app manifest, stylesheet, emoji data, and main JavaScript bundle. Also defines asset cache-version query strings. |
| `app/static/app.js` | Client-side application logic: sign-in and registration screens, layout rendering, navigation, chat and group controls, settings views, administrator Server dashboard with live storage, performance charts and Users table, Admin Management join-request review and Manage Accounts directory with guarded permanent deletion, message composer, WebSocket handling, galleries, attachment uploads, message menus, reactions, emoji picker, replies, forwarding, starring, pinning, reporting, sender-only and administrator message deletion, deletion tombstones, downloads, account dialogs, and admin interfaces. |
| `app/static/style.css` | Visual system and responsive layout: monochrome themes, typography, controls, dialogs, chat bubbles, gallery layout, message interaction menus, composer alignment, settings centering, Admin Management account cards and deletion warning, mobile behavior, and animation. |
| `app/static/theme-init.js` | Applies the saved light, dark, or system theme before the main stylesheet is painted to reduce theme flicker. |
| `app/static/emoji-data.js` | Locally bundled emoji catalogue and searchable emoji names used by the reaction picker. |
| `app/static/brand-logo.png` | Official XACIONA raster logo used by the interface, browser icon, and installable app manifest. |
| `app/static/icon.svg` | Vector XACIONA icon asset. |
| `app/static/manifest.webmanifest` | Web application metadata for browser installation, standalone display, theme colors, and application icon. |
| `tests/test_api.py` | Automated API and application tests for users, groups, roles, authentication, lockout, live messaging, session migration/listing/revocation, WebSocket invalidation, idle revalidation and session isolation, password rotation, TOTP reauthentication, resumable uploads, direct messages, registration approvals, TOTP, profile/privacy, blocking, disappearing messages, account deletion/deactivation, reactions, stars, pins, forwarding, community/admin reporting, local/global message deletion, deletion actor attribution, grouped image downloads, deleted attachment attribution, and administrator account-data purging. |

## API and real-time interface overview

The API is implemented in `app/main.py`. It requires a valid session for protected operations. The main route families are:

| Route family | Purpose |
|---|---|
| `/api/setup*` | First-run setup status and initial administrator creation. |
| `/api/signup`, `/api/join-request/*` | Submit, inspect, and resubmit account join requests. |
| `/api/login`, `/api/login/2fa`, `/api/logout`, `/api/me` | Authentication, second-factor challenge, sign-out, and current-user profile. |
| `/api/me/sessions`, `/api/me/sessions/{session_id}`, `/api/me/sessions/revoke-others` | List the current user's sessions, revoke one owned session, or sign out all other devices with password and optional TOTP reauthentication. |
| `/api/me/profile`, `/api/me/privacy`, `/api/me/blocked*`, `/api/me/password`, `/api/me/delete`, `/api/me/deactivate`, `/api/me/totp/*` | User profile, privacy, block list, password/session rotation, account lifecycle, and TOTP management. |
| `/api/admin/*` | Join-request decisions, account directory and permanent account-data purge, group administration, server storage dashboard, live metrics, user activity overview, and storage quota changes. |
| `/api/admin/server/security` | Global-administrator-only, read-only summary of persistent rate-limit policies, cooldowns, and recent security events. |
| `/api/admin/accounts`, `/api/admin/accounts/{id}` | Administrator-only account inventory and irreversible account/data deletion with password and optional TOTP reauthentication. |
| `/api/users`, `/api/groups`, `/api/dm`, `/api/groups/{id}/members/*` | User directory, group and direct-message discovery, and group membership. |
| `/api/groups/{id}/messages` | Authorized conversation history with pagination. |
| `/api/messages/{id}`, `/api/messages/{id}/reactions`, `/pin`, `/star`, `/report`, `/attachment`, `/download` | Local or global message deletion, reactions, pin, star, moderation report, attachment removal, and download operations. |
| `/api/uploads/*`, `/api/files/*` | Chunked upload lifecycle and authorized file retrieval. |
| `/ws` | Authenticated WebSocket connection for live messages, message refresh events, group/user updates, join-request notifications, and presence. |

The automatic FastAPI Swagger and ReDoc pages are disabled in the application configuration. The route table above is a maintainer overview, not an externally versioned API contract.

## Tests

Install development dependencies and run the test suite from the project root:

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

The current test module contains coverage for the major authentication, authorization, account, messaging, file-transfer, moderation, and server administration behaviors, including attachment attribution, externally missing blobs, message deletion permissions, report labels, storage quota settings and emergency-reserve warnings, administrator-only dashboard access, user/group visibility, and upload chunk-size enforcement. Tests use a temporary test database and should not be run against a live production data directory.

## Known limitations

- XACIONA is not end-to-end encrypted. The server can access message content and uploaded files.
- Message content and ordinary file blobs are not encrypted at rest by the application.
- A regular member cannot delete another member's message or attachment. The sender may delete their own message; group administrators may delete messages in their groups, and global administrators may delete messages across conversations. The server checks these permissions independently of the client menu.
- Disappearing-message defaults apply to newly created direct messages, not retroactively to existing chats or groups.
- Expired messages are permanently removed when the server expiry-cleanup routine is invoked at startup or by applicable history/download requests. An idle server may therefore retain expired rows until the next cleanup trigger.
- The item labelled Drive is a local folder picker, not a cloud storage integration.
- Video calls, voice calls, cloud-drive integrations, and end-to-end encryption are not implemented in this repository revision.
- Login failure counters are held in process memory and are reset when the server restarts.
- SQLite and a single server process are suitable for modest deployments, but capacity should be tested with the expected user count, file sizes, and message volume.

For security-sensitive or public-facing use, review the source, harden the host and network, install a trusted TLS certificate, and perform an independent security assessment before deployment.

## Startup troubleshooting

See [`docs/STARTUP_TROUBLESHOOTING.md`](docs/STARTUP_TROUBLESHOOTING.md) for URL, health-check, port, firewall, and startup-key diagnostics.

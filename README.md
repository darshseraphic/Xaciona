# XACIONA

XACIONA is a self-hosted messaging application for a private office or local network. It is distributed under a source-available proprietary license; it is not an Open Source-licensed project. One computer runs the application server; other people connect to it using a web browser on the same network. The application serves its own interface assets and stores accounts, conversations, settings, and uploaded files on the host computer.

This document describes the current user-facing workflows and the code in this repository revision. It covers installation, first-run setup, everyday messaging, media, polls, account settings, file-upload approval, security, testing, and project organization. Server operators should also use the step-by-step [Administrator Guide](GUIDE.md).

## Contents

1. [Project capabilities](#project-capabilities)
2. [Navigation and conversation-list workflows](#navigation-and-conversation-list-workflows)
3. [Requirements](#requirements)
4. [Installation and startup](#installation-and-startup)
5. [First-run administrator setup](#first-run-administrator-setup)
6. [Creating and approving a user account](#creating-and-approving-a-user-account)
7. [Signing in and signing out](#signing-in-and-signing-out)
8. [Messaging and file sharing](#messaging-and-file-sharing)
9. [Groups, roles, and administration](#groups-roles-and-administration)
10. [Profile, privacy, and account management](#profile-privacy-and-account-management)
11. [Deleting an account](#deleting-an-account)
12. [Message retention, reports, and attachment removal](#message-retention-reports-and-attachment-removal)
13. [Security model and operational guidance](#security-model-and-operational-guidance)
14. [Configuration and persistent data](#configuration-and-persistent-data)
15. [Project file reference](#project-file-reference)
16. [API and real-time interface overview](#api-and-real-time-interface-overview)
17. [Tests](#tests)
18. [Known limitations](#known-limitations)
19. [License, contributions, and security reports](#license-contributions-and-security-reports)
20. [Administrator guide](GUIDE.md)

## Project capabilities

### Accounts and authentication

- First-run creation of a server administrator from the server terminal.
- User registration through a join request that requires administrator approval.
- Administrator-created user accounts through the People and groups interface.
- Unique usernames containing letters, numbers, periods, hyphens, or underscores; usernames are 3 to 32 characters long.
- Passwords of at least 8 characters.
- Password hashing using Argon2.
- Login throttling after repeated failed attempts.
- Mandatory authenticator-app TOTP for every global server administrator; optional TOTP remains available to ordinary members.
- Session cookies with a 14-day maximum lifetime.

### Conversations and messages

- One-to-one direct messages.
- Chat groups and announcement channels.
- Live message delivery over WebSocket connections.
- Stored message history and loading of earlier messages.
- Message search within the open conversation and conversation-list search.
- Replies, message forwarding, message pinning, personal starred messages, and group polls.
- A right-click message menu on desktop and a long-press menu on touch devices.
- Message reporting with a 60 percent eligible-member threshold and immediate administrator-report moderation.
- Message deletion restricted to the sender or an administrator, with server-side authorization and an attributed tombstone.
- Unread counts and online-presence indicators, subject to each user's privacy settings.
- Per-user conversation actions: archive/unarchive, pin up to four chats, mark unread, add/remove favourites, clear history, locally delete a chat, or leave a group. Desktop uses right-click; touch devices use a long press.
- A desktop primary rail and a five-item equal-width mobile bottom navigation. Calls are a visual placeholder and are not implemented.
- A shared Media workspace with capsule tabs for Media (photos/videos), Docs (non-image/video attachments), and Links (HTTP/HTTPS links found in accessible conversations).

### Image and file sharing

- File uploads divided into 8 MiB chunks, with upload status and resumable transfer support.
- Drag-and-drop uploads and an attachment picker for files, pictures, documents, audio, and local folders.
- Inline previews for PNG, JPEG, GIF, and WebP images.
- Consecutive image messages from the same sender, sent within a 120-second interval, are displayed as a gallery. The gallery shows up to four tiles and indicates additional images with a count. Selecting a tile opens the full-screen media viewer and carousel.
- Individual attachment downloads.
- A grouped image download is packaged as a ZIP file. Text messages can be downloaded as TXT files.
- Attachment removal by the original sender or an administrator, with an immutable username snapshot and deletion timestamp retained on the message.
- Metadata-only preflight and administrator approval for restricted, unknown, extensionless, and suspicious double-extension filenames (Security Layer 7, Phase 7.2). The file bytes are not transferred before approval. This is an extension policy only; content-signature checks, quarantine, and malware scanning are later phases and are not yet implemented.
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
- Animated in-app dialogs for confirmations, poll creation, media galleries, and message actions.
- Rounded, squircle-style interface components and XACIONA branding. The Media, Docs, and Links tabs use the same capsule-style selection UI as the conversation filters.
- Browser-installable web app manifest and locally served branding assets.

## Navigation and conversation-list workflows

### Desktop navigation

The desktop layout has an 80-pixel primary navigation rail on the far left, followed by the conversation sidebar and the main workspace. The rail contains:

- **Messages:** return to the normal conversation list.
- **Calls:** a visual placeholder; calling is not implemented in this revision.
- **Groups:** filter the conversation list to group conversations.
- **Archive:** open the signed-in user's archived conversations. The icon can show an unread count for archived chats.
- **Media:** open the shared Media, Docs, and Links workspace.
- **Profile picture:** open Settings.

The conversation sidebar has **All**, **Friends**, and **Groups** capsules. Archived conversations are not mixed into these lists; they are returned by the dedicated Archive view. The list search filters the currently displayed conversations. Pinned conversations are ordered above unpinned conversations.

### Mobile navigation

The mobile bottom navigation has five equally sized destinations: **Messages**, **Calls**, **Groups**, **Media**, and **Profile/Settings**. Calls remains a non-functional placeholder. The mobile bar intentionally does not include an Archive button in this revision; the dedicated Archive entry is available in the desktop rail.

On a phone, opening a chat, Media, or Settings uses the available screen rather than keeping the desktop side-by-side layout visible.

### Conversation-list actions

Open a conversation's action menu by right-clicking its row on desktop or pressing and holding the row on a touch screen. The actions are scoped to the signed-in user unless explicitly described otherwise:

- **Archive / Unarchive:** move the conversation into or out of that user's archive. Archiving does not delete the chat or its messages. New unread activity in an archived chat contributes to the desktop Archive badge.
- **Pin / Unpin:** keep a chat at the top of the list. A user can pin at most four conversations at a time.
- **Mark as unread:** set a manual unread marker for that user.
- **Add to favourites / Remove from favourites:** toggle a star shown on the conversation row.
- **Clear chat:** a regular member clears the history only from their own view. A group administrator or global server administrator can choose to clear the conversation and its attached files for every participant; that operation requires fresh identity verification and is destructive.
- **Delete chat:** hide the conversation from the current user's list only, including when the current user is a global administrator. Other participants are not affected. A new message can cause the conversation to reappear, but messages hidden by the local delete remain hidden for that user.
- **Exit group:** leave a group and remove it from the current user's list. Group managers can see the departure event; ordinary members do not receive a departure message or its event details. A group administrator must promote another group administrator before leaving if they are the last group admin.

The server enforces these actions independently of the browser menu. Per-user archive, pin, favourite, unread, and local-hide state is stored separately for each account. See [`docs/architecture/conversation-actions.md`](docs/architecture/conversation-actions.md).

### Shared Media workspace

Select **Media** in the primary navigation. The conversation sidebar remains available on desktop, while the main workspace shows three capsule tabs:

- **Media:** photos and videos shared in conversations the signed-in user can access. Select an item to open the in-app full-screen viewer/carousel.
- **Docs:** attachments whose stored MIME type is not an image or video. This can include office documents, PDFs, audio, archives, and other uploaded file types.
- **Links:** HTTP and HTTPS links extracted from message text in accessible conversations.

The workspace loads results in pages and offers **Load more** when additional items are available. Results respect membership and visibility rules; the workspace is not a global view of conversations the user cannot access.

## Requirements

- CPython 3.10–3.14 (64-bit) on Windows; `start.bat` installs the pinned CPython runtime when a compatible version is not already available. Linux and macOS require Python 3.10 or newer.
- A supported Windows, Linux, or macOS environment.
- A modern browser with JavaScript enabled.
- Network access between the server and client devices. The server computer must permit inbound connections on the selected port when other devices are expected to connect.

The Windows launcher automatically installs a compatible per-user Python runtime when needed and installs Python dependencies from `requirements.txt` on first launch or after the dependency list changes. An internet connection is normally required for first-time setup. Linux and macOS users continue to create the Python environment with their system Python. Once dependencies are present, the application itself operates as a self-hosted service and does not require a cloud account or external messaging provider.

## Installation and startup

### Windows

1. Extract the XACIONA project folder to a location where the Windows user account can write files (do not extract it into `C:\Program Files`).
2. Double-click `start.bat`. No separate Python installation or PowerShell command is required.
3. On the first launch, the one-click bootstrap checks for a compatible 64-bit CPython runtime (3.10 through 3.14). If none is available, it downloads the pinned CPython 3.14.11 installer from `python.org`, verifies its SHA-256 and Authenticode signature, and installs it for the current Windows user without changing `PATH`.
4. The launcher creates an isolated `.venv`, installs `requirements.txt`, verifies required imports and package consistency, and records a hash of the requirements file. Later launches skip dependency installation when the hash and health checks still match. If project dependencies change, the launcher installs the updated requirements automatically.
5. Complete the administrator setup described below.
6. Open the local address printed in the terminal. With the default HTTPS launcher, this is normally `https://localhost:8484` on the server computer and `https://<server-LAN-address>:8484` from another device.

The first launch requires an internet connection to acquire a missing Python runtime and Python packages. Subsequent launches normally reuse the verified runtime and virtual environment. The launcher does not add Python to the machine-wide `PATH`.

**PostgreSQL note:** PG-2 has built the PostgreSQL provisioning workflow, but this release still runs the application on SQLite until the PostgreSQL application backend and schema migration are delivered. PostgreSQL is therefore not installed as an unused service during normal `start.bat` startup. Administrators may explicitly prepare it for integration testing with `start.bat --prepare-postgresql`; Windows UAC may be requested. This does not switch the application away from SQLite.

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
4. Create the account as a standard member. New accounts cannot be created directly as global administrators.
5. Select **Add person**.
6. Give the new user their temporary password through an appropriate private channel.
7. Before promotion, the user must sign in and enable authenticator-app 2FA under **Settings → Account**. After enrollment, return to People/Manage Accounts and promote the enrolled account.

Administrator-created users do not need to pass through join-request approval. The administrator can later reset a password, change a user's administrator status, or deactivate/reactivate the account from the same People interface.

## Signing in and signing out

Approved users sign in with their username and password. Accounts with authenticator-app two-factor authentication enabled then verify a six-digit TOTP code or an unused recovery code. Global server administrators must enable TOTP: administrators who have not enrolled are restricted to the enrollment and logout flow until setup is complete.

Sessions are represented by an opaque cookie. The session lifetime is 14 days. The cookie is configured as HttpOnly and SameSite Strict; the Secure attribute is enabled when the application is served over HTTPS.

To sign out, open **Settings → Account** and choose **Log out**. The server invalidates the current session, closes WebSocket connections attached to that exact session, and clears the browser cookie.

Open **Settings → Account → Active Sessions** to review the browsers and devices signed in to your account. Each entry shows a browser/operating-system label, the source IP address recorded at sign-in, creation time, last activity, expiry, and whether it is the current browser. You can sign out an individual remote session or choose **Sign out all other devices**. That bulk action requires a fresh identity-verification grant using your current password and, when TOTP is enabled, either a fresh authenticator code or one unused recovery code. The two codes are alternatives for this action; both are not required. A user can only inspect or revoke sessions belonging to their own account. Session identifiers shown in the interface are opaque management IDs; authentication tokens and token hashes are never returned.

### Everyday user workflow

1. Open **Messages** to see conversations available to your account. Use **All**, **Friends**, or **Groups** to filter the conversation list, or search for a conversation.
2. To start a direct conversation, choose **Start a new chat**, select an available person, and open the conversation. A blocked or unavailable contact cannot be messaged.
3. Type in the composer and send a message. Use the message action menu to reply, forward, pin or star a message, report it, download an attachment, or perform an allowed delete action. On desktop, open the menu with a right-click; on a touch screen, press and hold the message.
4. Use the attachment button to share supported files or create a group poll. Some restricted file types require a server administrator to approve the metadata request before the browser transfers the file.
5. Select **Media** in the primary navigation to browse shared **Media**, **Docs**, and **Links** using the capsule tabs. Results are limited to conversations your account can access.
6. Open **Settings → Profile**, **Privacy**, or **Account** to update your profile, visibility, authenticator, password, active sessions, or account lifecycle settings.

Group creation and server-wide account management are administrator functions. Group members can use the groups to which they have been added, subject to their group role.

## Messaging and file sharing

### Direct messages

Select **Start a new chat**, choose a person, and open the conversation. A direct conversation can only be created with an active, non-blocked user. When either participant has blocked the other, the Chat button remains visible but is disabled and shown in a muted gray style. The server independently rejects attempts to create that direct conversation. Blocking between either participant also makes an existing direct conversation unavailable for sending and downloading.

### Groups and announcement channels

Server administrators can create a group from **New group**. Choose a name, optionally upload a PNG, JPEG, GIF or WebP group image (up to 5 MB), add an optional description of up to 500 words, select either a chat group or an announcement channel, and optionally add members. Group profile images are available only to authenticated members. Group membership and roles can later be managed from the group member panel by a group manager.

A chat group allows its members with the Member or Admin role to post. In an announcement channel, only group members with the Admin role can post; other members can read but cannot send messages. A Read only member cannot post in either group type.

### Message actions

Open a message's interaction menu by right-clicking it on desktop or pressing and holding it on a touch screen. The menu provides the actions available to the current user:

- **Reply:** quote the selected message in the composer and send a reply linked to the original message.
- **Forward:** copy a message to another conversation in which the user can post. Attachments are copied into the destination conversation.
- **Pin / Unpin:** available to group managers in non-DM groups. A server administrator can manage non-DM groups; a group admin can manage the group where they hold that role.
- **Star / Remove from Starred:** save a personal bookmark. The star icon beside conversation search opens **Starred items**. The server returns up to 200 starred messages for the signed-in user.
- **Report:** submit a message report to moderation. Reporting one's own message is not allowed.
- **Download:** download an individual file, a grouped image ZIP, or a TXT representation of a text message.
- **Delete:** available for the sender's own message, a group administrator in that group, or a global administrator. A regular member cannot delete another member's message and does not see a Delete action for it. The server independently enforces this authorization and rejects unauthorized delete requests. An authorized deletion removes the message content and attachment for everyone and leaves a tombstone identifying the actor. When the sender deletes their own message the tombstone reads **@username deleted the message**. When an administrator removes another member's message it reads **Deleted by @admin**.
- **Delete attachment:** available to the sender, a group administrator in that group, or a global administrator when the message contains an attachment. This removes only the media reference while keeping any text in the message. If a user deletes the attachment through XACIONA, the media placeholder reads **Deleted by @username**. If the file disappears outside XACIONA, only the media placeholder reads **This message is deleted from the server**. A regular member cannot remove another member's attachment.

Consecutive image messages from the same sender are combined into a gallery when each adjacent upload is no more than 120 seconds apart. The gallery displays a maximum of four preview tiles and overlays a remaining-image count when more images belong to the group. Selecting a tile opens the full-screen media viewer and carousel. The grouped download endpoint builds a ZIP archive for the image sequence.

### Group polls

Open the attachment menu and select **Poll** to create a poll in the current group. Enter a question and at least three options, then choose whether members may select multiple options and whether voting is anonymous. Both switches default to OFF. Selecting an option submits or updates the current user's vote without a separate Vote button. The full-width **Show Votes** control is available for non-anonymous polls and displays options ranked by vote count with the members who selected each option. Anonymous polls keep voter identities hidden while retaining aggregate totals.

### File upload behavior

Files are transferred in chunks of up to 8 MiB. The server streams each request body and enforces the chunk bound even when a client omits or falsifies the Content-Length header. The server records upload progress so a client can resume a transfer after a connection interruption. A user can have at most three unfinished uploads, the server enforces a global cap of 20 unfinished uploads, and no more than eight chunk request bodies are read concurrently. Abandoned uploads are removed after 24 hours by the hourly maintenance task, or during server startup.

The administrator sets the managed storage quota in **Settings → Server** by entering a whole number from 1 to 1,048,576 GB. Values are stored in binary GiB-sized units (1 GB in the interface is 1,024³ bytes). This supports enterprise-scale quotas such as 2,048 GB and provides a maximum configured quota of 1 PiB. XACIONA permits a separate fixed 1 GiB emergency reserve above the selected quota. When occupied storage and active upload reservations exceed the selected quota, the dashboard warns administrators that the reserve is being consumed. New uploads are rejected once the configured quota plus the reserve is exhausted. The server also checks physical disk space and keeps a 256 MiB free-space safety margin. A single file cannot exceed the absolute 16 GiB application ceiling, even when the aggregate server quota is larger, and the active server quota may impose a lower effective maximum.

The storage bar includes stored file sizes and the full sizes reserved by unfinished uploads. XACIONA stores file contents in `data/files/` and in-progress upload content in `data/uploads_tmp/`; SQLite stores the file metadata and upload reservations. The configured quota is an application-managed file-storage limit, not a reservation of the host disk's entire capacity. The dashboard separately displays host disk capacity and free space.

### Restricted-file approval (Security Layer 7, Phase 7.2)

Before the browser starts transferring an ordinary chat attachment, it sends a metadata-only preflight request containing the destination, filename, declared size, and browser-reported MIME string. No file bytes are sent during this preflight.

The current extension policy allows these common attachment extensions to proceed without an administrator approval request:

- Images: `.jpg`, `.jpeg`, `.png`, `.gif`, `.webp`
- Video: `.mp4`, `.webm`, `.mov`, `.m4v`, `.avi`, `.mpeg`, `.mpg`, `.ogv`, `.3gp`
- Audio: `.mp3`, `.wav`, `.m4a`, `.aac`, `.flac`, `.ogg`, `.opus`
- Documents/text: `.pdf`, `.docx`, `.xlsx`, `.pptx`, `.txt`, `.rtf`, `.odt`, `.ods`, `.csv`, `.md`

Executable and installer formats, scripts, command files, browser-active content, shortcuts, legacy/macro-capable Office formats, archive formats, unknown extensions, and filenames containing suspicious restricted double extensions require review by a global server administrator. Examples include `.exe`, `.msi`, `.dll`, `.bat`, `.cmd`, `.ps1`, `.py`, `.js`, `.html`, `.svg`, `.docm`, `.xlsm`, `.zip`, `.rar`, and `.7z`. The authoritative list is in [`app/file_policy.py`](app/file_policy.py).

For a restricted type, XACIONA creates a metadata-only request visible under **Settings → Server → Restricted file upload approvals**. The user's browser waits for a decision; the file content is not transferred before approval. Pending requests expire after 24 hours. After approval, the user has 15 minutes to begin the upload; the approval is consumed once when the upload reservation is created. A user can have up to five pending restricted-file requests. If approval arrives after the browser has stopped waiting, select the same file again while its approval window is still valid.

Approval only authorizes the transfer of that file name/size to the selected conversation. The browser-declared MIME type is informational and is not trusted as evidence of content. **Phase 7.2 does not inspect the actual file signature or scan for malware.** Signature/content validation, quarantine, ClamAV scanning, and archive inspection remain planned Layer 7 phases. Do not treat an approved file or an allowlisted extension as certified safe. Profile and group pictures use their separate image-only upload paths and are not part of this ordinary attachment preflight workflow.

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

The **Manage Accounts** directory is available only to server administrators. Administrators can refresh the directory, set a new password for another account, and permanently delete another account. Password reset asks the administrator for the new password twice and a fresh six-digit authenticator code; the target user's old password is not needed. The reset revokes the target account's sessions and login challenges. The current administrator account is shown but cannot be deleted from its own session. Deleting an active administrator is blocked if it would leave the server without an active administrator.

Permanent deletion requires the acting administrator's current password, a fresh non-replayed authenticator code, one unused recovery code from the administrator's twelve-code set, and the exact typed phrase `DELETE @username`. The authenticator code and recovery code are both required; neither can replace the other. The server checks these requirements and the administrator role independently of the client interface.

The deletion operation removes the target account and its profile/avatar, credentials, 2FA secrets, sessions, login challenges, settings, privacy exceptions, blocks, pending uploads, uploaded files, authored messages, legacy reaction records, stars, reports, and message-deletion records. The account's approved join-request record and request-token hash are also removed. Active WebSocket connections are revoked immediately and presence/group views are refreshed.

Direct-message conversations involving the deleted account are permanently removed for both participants, including the other participant's messages and files in those direct conversations. In shared group conversations, the group remains for its other members; messages authored by the deleted account are removed. All files uploaded by the deleted account are removed even when referenced by another member's message; the other member's text remains and the missing-media notice is shown. A group with no remaining members is removed. If the deleted account was the only group administrator, an active remaining member is promoted so the group is not left without an administrator. Shared group creator attribution is cleared when the creator account is removed.

This is a destructive server-side purge, not the user's self-service account deletion flow. Back up the full `data/` directory before using it in production. The confirmation dialog describes the scope, and the action cannot be undone.

The administrator-only **Server** settings section contains three operational views:

- **File storage:** occupied file bytes, active upload reservations, configured quota, the additional 1 GiB emergency reserve, and actual free space on the host disk. The administrator can enter a configured quota from 1 GB to 1,048,576 GB (1 PiB) in the Server settings text field. A warning appears while the emergency reserve is in use. Lowering the quota does not delete existing content, but it may block new uploads until usage returns below the new quota plus reserve.
- **Live monitor:** host CPU and RAM use, XACIONA process CPU and resident memory, swap use, and inbound/outbound network throughput with live trend lines. NVIDIA GPU utilization and VRAM are shown when `nvidia-smi` and a supported NVIDIA driver are installed. If those tools are not available, GPU metrics are explicitly marked unavailable; other metrics continue to work.
- **Users:** account username, number and total size of uploaded files, accessible groups and direct conversations, and online/offline status. Online status indicates an active XACIONA WebSocket connection, not merely an unexpired login session.

Only a signed-in global administrator can read the dashboard or change its storage quota. Both endpoints enforce this permission on the server. For the operating procedure for the Server dashboard, restricted-file approvals, rate-limit monitoring, audit review, and backups, see [GUIDE.md](GUIDE.md).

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

- Authenticator-app TOTP enrollment and recovery-code management. TOTP is mandatory for global administrators and optional for ordinary members generally; global administrators cannot disable it while they retain that role. Members must enroll TOTP before changing their password or deleting their account.
- Password change after confirming the current password and a fresh six-digit authenticator code. Members must enroll authenticator-app 2FA before changing their password; recovery codes are not accepted for password changes. The current session token is rotated, its expiry is renewed for the normal 14-day session period, and all other sessions are revoked.
- Active Sessions management, including individual remote sign-out and signing out all other devices.
- Log out of the current device.
- Temporary deactivation for 7 days, 1 month, 6 months, or a custom date within the next year.
- Permanent account deletion with typed confirmation, current password, a fresh authenticator code, and one unused recovery code. Members must enroll TOTP first; both codes are required for deletion.
- A shared confirmation prompt for sensitive account changes. It requires the current password and a fresh authenticator code for password changes; account deletion additionally consumes one unused recovery code. Other step-up-protected actions follow their individual factor policy. Verification grants expire after two minutes and are bound to one session and one action.
- A read-only recovery-code balance and a fresh-TOTP-protected recovery-code regeneration action.

When a password is changed, other active sessions and outstanding two-factor login challenges for that user are removed. The current browser receives a newly generated session token, while its old WebSocket connections are closed after the updated cookie has been delivered so they can reconnect using the rotated credential.

### Two-factor authentication setup

1. Open **Settings → Account** and begin authenticator setup.
2. Scan the displayed QR code with a TOTP-compatible authenticator application, or enter the displayed secret manually.
3. Enter the current six-digit authenticator code to confirm enrollment.
4. After enrollment, future sign-ins require a code that changes every 30 seconds.

TOTP setup requires the current account password and a fresh authenticator code. Enabling TOTP generates twelve one-time recovery codes; only their hashes are stored, and the plaintext codes are displayed once. Members may disable TOTP after fresh identity verification; a global administrator must first be demoted by another administrator before TOTP can be disabled. TOTP secrets are encrypted on the server using the local `data/totp.key` key file. This key must be included in secure backups. If it is lost or replaced while encrypted TOTP secrets remain in the database, those secrets cannot be decrypted and users may be unable to complete two-factor sign-in. See [`docs/security/security-layer-4.md`](docs/security/security-layer-4.md) for mandatory administrator enrollment, recovery, and action verification.

## Deleting an account

A user can delete their own account from **Settings → Account → Delete account**:

1. Open the Delete account dialog.
2. Type `DELETE` exactly into the confirmation field.
3. Confirm the operation and complete the **Confirm your identity** prompt with the current password and a fresh authenticator code plus one unused recovery code. Both factors are required; a recovery code cannot replace the authenticator code.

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

The sender can delete their own message for everyone. A group administrator can delete another member's message in the group they administer, and a global administrator can delete another member's message. XACIONA soft-deletes the message content and media, removes legacy reaction records and pin state, retains the deletion actor's username snapshot, and displays a tombstone. A sender deleting their own message is shown as **@username deleted the message**. When an administrator deletes another member's message, the notice is **Deleted by @admin**. Already deleted or moderated notices cannot be deleted again; they remain visible as conversation context.

### Disappearing messages and server cleanup

Expired messages are filtered from the conversation history and are permanently deleted from the database when the server's expiry-cleanup routine runs. That routine runs during application startup and when message history or grouped-message download is requested. Files that are no longer referenced by any message are removed from the file table and server-side file directory.

The browser also schedules a UI refresh for the next message expiry. This refresh is a presentation behavior; server-side cleanup remains responsible for database and file removal. If the application is idle after a message expires, the database cleanup may wait until the next startup or applicable history/download request.

## Security model and operational guidance

XACIONA includes application-level security controls, but it is not an end-to-end encrypted messenger and should be deployed as a service whose server computer and administrators are trusted. Security Layer 4 requires authenticator-app TOTP for every global administrator, provides twelve one-time recovery codes, and requires short-lived, single-use, session- and action-scoped step-up verification for sensitive account and administrator changes. See [`docs/security/security-layer-4.md`](docs/security/security-layer-4.md).

Security Layer 5 validates incoming Host headers for HTTP and WebSocket requests, enforces same-origin Origin/Referer checks on unsafe requests, and requires session-bound CSRF cookie/header pairs for authenticated state changes. The default terminal first-admin setup remains the supported path; optional API bootstrap requires an operator-supplied high-entropy token and is loopback-only unless remote access is explicitly enabled. See [`docs/security/security-layer-5.md`](docs/security/security-layer-5.md) for deployment configuration, migration behavior, CSRF lifecycle, and reverse-proxy requirements.

Security Layer 6 centralizes privacy-conscious security audit events, classifies event severity, masks network-source information, fingerprints session identifiers, and protects new audit records with an HMAC-SHA-256 hash chain and signed retention checkpoints. Global administrators can search audit activity, review and acknowledge high-risk alerts, verify chain integrity, and export CSV/JSON records from **Settings → Server → Security Audit Logs**. Back up `data/audit.key` together with the matching database; do not regenerate it after an integrity error. See [`docs/security/security-layer-6.md`](docs/security/security-layer-6.md) for the implementation scope, API, key handling, privacy rules, retention behavior, and limitations.

Security Layer 7 is in progress. Phase 7.2 adds a metadata-only file-extension policy and pre-upload global-administrator approval for restricted, unknown, extensionless, and suspicious double-extension names. The approval gate runs before file bytes are transferred and is enforced by the backend upload-start endpoint as well as the frontend. It does **not** yet perform actual MIME/signature validation, quarantine, malware scanning, or archive inspection. See [`docs/security/security-layer-7.md`](docs/security/security-layer-7.md).

### Authentication and sessions

- Passwords are hashed with Argon2 through `argon2-cffi`.
- Session tokens are generated from cryptographically secure random bytes. Only SHA-256 hashes of session tokens are stored in SQLite.
- Session cookies are HttpOnly and SameSite Strict. The Secure cookie attribute is enabled for HTTPS requests.
- Sessions expire after 14 days. The database stores an independent opaque session ID, creation and last-activity timestamps, a bounded user-agent string, and the direct client IP address for account-owner session review. Existing session rows receive these metadata fields through a forward-only migration without changing their token hashes or expiry times.
- The **Settings → Account → Active Sessions** interface is owner-scoped. Session-list responses are marked `Cache-Control: no-store`; API responses never include cookie values or token hashes.
- Individual session revocation removes only the selected session and closes WebSockets authenticated by that session. Other devices remain connected.
- **Sign out all other devices** requires a fresh step-up grant. The user confirms the current password and, when TOTP is enabled, supplies either a fresh authenticator code or one unused recovery code. These are alternatives for this action; the current session is preserved.
- Password changes rotate the current session token, remove all other session rows, and close the old WebSocket connections. Administrator password resets and account deactivation continue to revoke all sessions for the affected user.
- Every WebSocket is checked against its exact database session when it connects, before processing inbound events, and on a server-side revalidation timer (20 seconds). Revoked or expired sessions are closed and cannot reconnect with the old cookie.
- `last_seen_at` is updated at a bounded interval rather than on every request. Device labels are display-only values derived from the supplied browser user-agent. IP addresses are informational and are captured from the direct network peer; X-Forwarded-For is not trusted unless a deployment deliberately configures a trusted proxy.
- Online presence is based on live WebSocket connections across all of a user's sessions. Revoking one device does not show the user offline while another session remains connected.
- Personal session controls are located under **Account**. The **Server** section remains dedicated to infrastructure metrics and storage. Existing administrator password-reset and account-deactivation actions revoke every session of the affected account; a separate global session console is not part of this layer.
- The launcher uses a single Uvicorn process. The WebSocket Hub is process-local; if multiple workers are deliberately used with a shared database, other workers detect revocation on their next 20-second session revalidation rather than receiving an immediate cross-worker event. Immediate multi-worker revocation would require a shared event bus.
- Two-factor authentication uses time-based six-digit codes. The server prevents reuse of an already accepted time-step counter, applies persistent rate limits across login challenges, and supports one-time hashed recovery codes.
- TOTP secrets are encrypted at rest with a Fernet key stored in `data/totp.key`. Global administrators are forced to enroll TOTP before normal access; recovery codes are single-use and stored as hashes.
- Sensitive account and global-administrator changes require short-lived, single-use verification grants bound to the user, active session, and exact operation scope. These grants are stored by hash and require a fresh password plus the operation-specific second factor. Password changes require TOTP; account deletion requires both TOTP and one unused recovery code.
- The backend rejects privileged operations for administrators without TOTP, including direct API requests and WebSocket access. Global administrators cannot disable TOTP while retaining the administrator role.

For the implementation details, session schema, API behavior, WebSocket lifecycle, and deployment assumptions, see [`docs/security/security-layer-2.md`](docs/security/security-layer-2.md).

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

Database configuration is resolved centrally in `app/database/config.py`; other application settings remain in `app/config.py`.

| Variable | Default | Description |
|---|---|---|
| `XACIONACHAT_DATA` | `./data` | Preferred root directory for the SQLite database, uploaded files, temporary uploads, certificates, TOTP key, and rate-limit key. Existing `XACIONA_DATA` settings remain supported. `OFFICECHAT_DATA` is retained temporarily as a deprecated fallback for older installations. |
| `XACIONA_DB_BACKEND` | `sqlite` | Database backend selector. PG-1.2 supports only `sqlite`; selecting PostgreSQL fails explicitly until its backend is implemented in a later migration phase. |
| `XACIONA_DB_TIMEOUT` | `15` | SQLite connection lock-wait timeout in seconds (0–300). |
| `XACIONA_TRUSTED_PROXY_CIDRS` | Empty | Comma-separated proxy IPs/CIDRs allowed to supply the client address through forwarded headers. Leave empty for direct deployments. Configure only narrowly scoped proxies you control. |
| `XACIONA_ALLOWED_HOSTS` | `localhost,127.0.0.1,::1,xaciona.local` | Comma-separated Host header allowlist, without schemes or ports. The standard `run.py` launcher adds its detected LAN IP before importing the app. Direct ASGI/container deployments must list their custom hostname(s); restart after changes. A global `*` is rejected. |
| `XACIONA_SETUP_TOKEN` | Unset | Optional high-entropy first-run API bootstrap secret. Must contain at least 32 bytes. Leave unset for normal terminal-first setup; browser/API bootstrap is disabled without it. Generate a value with `python -c "import secrets; print(secrets.token_urlsafe(48))"` and keep it out of source control and browser code. |
| `XACIONA_SETUP_ALLOW_REMOTE` | `false` | Must be explicitly enabled (`true`) to permit API first-run setup from a non-loopback client. Enable only temporarily on a trusted management network and remove the setup token after the first administrator is created. |
| `XACIONA_MAX_FILE_GB` | Not used | The old environment-based single-file limit has been replaced by the administrator-managed Server storage quota. The absolute application ceiling for one file is 16 GiB, subject to the current managed quota and remaining emergency reserve. |

The default data directory contains:

| Path | Purpose |
|---|---|
| `data/officechat.db` | SQLite database containing users, credentials hashes, groups, membership, message metadata, settings, legacy reaction records, stars, reports, sessions, and upload records. |
| `data/files/` | Uploaded file contents. File metadata is stored in the database. |
| `data/uploads_tmp/` | In-progress and temporary upload content. Abandoned upload records and temporary content are cleaned up after 24 hours by hourly maintenance or during startup. |
| `data/totp.key` | Server-local Fernet key used to encrypt authenticator secrets. Keep this file private and include it in protected backups. |
| `data/rate_limit.key` | Dedicated 32-byte HMAC key for pseudonymous rate-limit identifiers. Back it up with the database; a missing or replaced key causes startup to fail rather than silently resetting persistent protection state. |
| `data/audit.key` | Dedicated 32-byte HMAC key for the Security Layer 6 audit chain and integrity checkpoints. Back it up with the exact matching database snapshot; do not regenerate it to bypass an integrity error. |
| `data/cert.pem` and `data/key.pem` | Default self-signed HTTPS certificate and private key, generated when starting with `--https` and no custom certificate. |

The data folder is excluded from source-control commits by `.gitignore`. Do not delete it when updating the application if existing accounts, messages, files, certificates, or TOTP setup must be preserved.

Example custom data directory:

Windows PowerShell:

```powershell
$env:XACIONACHAT_DATA = "D:\XACIONA-data"
.\start.bat
```

Linux or macOS:

```sh
XACIONACHAT_DATA=/srv/xaciona-data ./start.sh
```

Before performing an update, stop the server and make a backup of the entire data directory. Preserve `officechat.db`, `files/`, `uploads_tmp/`, `totp.key`, `rate_limit.key`, `audit.key`, and any TLS certificate/key files. The database and each integrity key must be restored from the same backup generation. For a consistent backup, do not copy a live SQLite database and its related files while the server is actively writing to them. See [GUIDE.md](GUIDE.md) for the administrator backup and recovery checklist.

## License, contributions, and security reports

XACIONA is distributed under the **XACIONA Proprietary Software License, Version 1.1**, available in [`LICENSE.md`](LICENSE.md). The license permits personal and educational use, local evaluation and modification, and internal deployment in a Private Environment. It also permits a commercial organization to run XACIONA for its own internal employee and contractor communication. It does not authorize public redistribution, resale, external paid hosting, or public SaaS use without prior written permission. XACIONA is source-available proprietary software and is not licensed as Open Source software.

Contributions are governed by [`CONTRIBUTING.md`](CONTRIBUTING.md). Contributors retain ownership of their original contributions while granting the Licensor the rights described in that document. A first contribution must include the explicit acceptance statement required there before it can be merged. Third-party libraries and assets remain subject to their own licenses; review those terms before adding or redistributing them.

To report a suspected security vulnerability, use the private reporting instructions in [`SECURITY.md`](SECURITY.md). Do not publish exploitable details in a public issue or pull request. Security reports should be sent to **Darsh.seraphic@gmail.com**.

The license and contribution terms are project documents, not legal advice. The Licensor should obtain qualified Indian intellectual-property counsel review before relying on the documents for enforcement, commercial licensing, or dispute resolution.

## Project file reference

The repository is organized as follows:

```text
XACIONA/
├── app/
│   ├── routes/
│   │   ├── __init__.py
│   │   ├── account_lifecycle.py
│   │   ├── account_profile.py
│   │   ├── account_sessions.py
│   │   ├── admin_accounts.py
│   │   ├── admin_join_requests.py
│   │   ├── admin_server.py
│   │   ├── audit.py
│   │   ├── auth.py
│   │   ├── file_approvals.py
│   │   ├── groups.py
│   │   ├── messages.py
│   │   ├── polls.py
│   │   ├── security.py
│   │   ├── uploads.py
│   │   └── websocket.py
│   ├── static/
│   │   ├── app-admin-dialogs.js
│   │   ├── app-auth.js
│   │   ├── app-conversation.js
│   │   ├── app-deactivation-calendar.js
│   │   ├── app-dialogs.js
│   │   ├── app-foundation.js
│   │   ├── app-live.js
│   │   ├── app-media-library.js
│   │   ├── app-members.js
│   │   ├── app-message-actions.js
│   │   ├── app-message-rendering.js
│   │   ├── app-server-audit.js
│   │   ├── app-server-settings.js
│   │   ├── app-shell.js
│   │   ├── app-uploads.js
│   │   ├── app-user-settings.js
│   │   ├── app.js
│   │   ├── brand-logo.png
│   │   ├── icon.svg
│   │   ├── index.html
│   │   ├── manifest.webmanifest
│   │   ├── style-account-controls.css
│   │   ├── style-base.css
│   │   ├── style-panels.css
│   │   ├── style-security.css
│   │   ├── style-settings.css
│   │   ├── style-theme.css
│   │   ├── style-workspace-nav.css
│   │   ├── style-workspace-responsive.css
│   │   ├── style.css
│   │   └── theme-init.js
│   ├── __init__.py
│   ├── audit.py
│   ├── auth_context.py
│   ├── chat_services.py
│   ├── config.py
│   ├── db.py
│   ├── file_policy.py
│   ├── hub.py
│   ├── lifecycle.py
│   ├── main.py
│   ├── middleware.py
│   ├── privacy.py
│   ├── rate_limit.py
│   ├── rate_limit_helpers.py
│   ├── request_security.py
│   ├── security.py
│   ├── security_factors.py
│   ├── server_monitor.py
│   └── sql.py
├── data/
│   └── .gitkeep
├── docs/
│   ├── account-management/
│   │   ├── account-security-and-group-profile-update.md
│   │   └── admin-account-management.md
│   ├── architecture/
│   │   ├── conversation-actions.md
│   │   └── maintainability-refactor.md
│   ├── polls/
│   │   ├── poll-api-troubleshooting.md
│   │   └── poll-voter-visibility.md
│   └── security/
│       ├── security-layer-2.md
│       ├── security-layer-3.md
│       ├── security-layer-4.md
│       ├── security-layer-5.md
│       ├── security-layer-6.md
│       └── security-layer-7.md
├── tests/
│   ├── __init__.py
│   ├── conftest.py
│   ├── helpers.py
│   ├── test_01_accounts.py
│   ├── test_02_messaging.py
│   ├── test_03_server_uploads.py
│   ├── test_04_sessions.py
│   ├── test_05_rate_limits.py
│   ├── test_06_admin_2fa.py
│   ├── test_07_security_hygiene.py
│   ├── test_08_host_csrf.py
│   ├── test_09_first_run_setup.py
│   ├── test_10_static_delivery.py
│   ├── test_11_sidebar_layout.py
│   ├── test_12_account_controls.py
│   ├── test_13_polls.py
│   ├── test_14_security_audit.py
│   ├── test_15_media_library.py
│   ├── test_16_conversation_actions.py
│   ├── test_17_file_upload_approvals.py
│   └── test_api.py
├── tools/
│   ├── __init__.py
│   └── recover_admin_2fa.py
├── .gitignore
├── CONTRIBUTING.md
├── GUIDE.md
├── LICENSE.md
├── make_cert.py
├── README.md
├── requirements-dev.txt
├── requirements.txt
├── run.py
├── SECURITY.md
├── start.bat
└── start.sh
```

| File or directory | Contents and responsibility |
|---|---|
| `README.md` | Project overview, installation, user workflows, navigation, messaging, polls, media, file approval behavior, security notes, configuration, and maintenance documentation. |
| `GUIDE.md` | Global server administrator guide for account approvals, group administration, file-upload approvals, server operations, security monitoring, and backups. |
| `LICENSE.md` | XACIONA Proprietary Software License, Version 1.1, including permitted personal and internal organizational use, restrictions, third-party notices, disclaimers, and licensing contact. |
| `CONTRIBUTING.md` | Contribution workflow, pull-request expectations, contributor representations, and the ownership-preserving license grant required for submitted contributions. |
| `SECURITY.md` | Private vulnerability-reporting instructions, coordinated-disclosure expectations, authorized-testing guidance, scope, and security limitations. |
| `docs/security/security-layer-2.md` | Implemented Security Layer 2 reference for session metadata, owner-scoped session APIs, WebSocket revocation, lifecycle rules, privacy, deployment assumptions, and automated verification. |
| `docs/security/security-layer-3.md` | Implemented persistent request/failure budgets, progressive cooldowns, HMAC key protection, trusted-proxy configuration, dashboard behavior, retention, operational limits, and verification. |
| `docs/security/security-layer-4.md` | Mandatory global-administrator TOTP, one-time recovery codes, scoped step-up grants, privileged-action enforcement, audit records, and offline administrator recovery. |
| `docs/security/security-layer-5.md` | Host allowlisting, strict Origin/Referer validation, per-session CSRF tokens, first-run API bootstrap protection, reverse-proxy requirements, and regression coverage. |
| `docs/security/security-layer-6.md` | Central audit logging, event severity and privacy controls, HMAC hash chain, integrity checkpoints, administrator audit console, alerting, retention, key handling, and current limitations. |
| `docs/security/security-layer-7.md` | Current Layer 7 status: Phase 7.2 extension policy and pre-upload administrator approval, with later content validation, quarantine, and malware-scanning phases clearly marked as not yet implemented. |
| `docs/architecture/conversation-actions.md` | Per-user archive, pin, unread, favourite, clear, local-delete, and group-exit behavior and authorization boundaries. |
| `docs/architecture/maintainability-refactor.md` | Backend/frontend module boundaries, consolidated helpers, SQL hardening, test-suite organization, and validation commands. |
| `docs/account-management/account-security-and-group-profile-update.md` | Authenticator-verified administrator password resets, personal password security, account deletion safeguards, recovery codes, group profiles, and deactivation calendar behavior. |
| `docs/account-management/admin-account-management.md` | Administrator account directory, permanent deletion safeguards, data-erasure scope, notifications, and operational notes. |
| `docs/polls/poll-api-troubleshooting.md` | Poll API endpoints, common routing and startup problems, and poll-creation troubleshooting. |
| `docs/polls/poll-voter-visibility.md` | Poll voter visibility, anonymous-vote behavior, and backend privacy enforcement. |
| `.gitignore` | Excludes the runtime `data/` directory, Python virtual environments, bytecode caches, and pytest caches from source control. |
| `requirements.txt` | Runtime Python dependencies: FastAPI, Uvicorn, WebSocket support, Argon2, cryptography, optional local network discovery, QR-code generation, and `psutil` for live server monitoring. |
| `requirements-dev.txt` | Includes runtime requirements plus HTTPX and pytest for development and automated tests. |
| `run.py` | Command-line entry point. Initializes the database, prompts for the first administrator when needed, repairs the `qrcode` dependency if it is missing, configures HTTP/HTTPS, prints connection addresses, and starts Uvicorn. |
| `make_cert.py` | Generates a self-signed HTTPS certificate with localhost, hostname, and detected LAN IP subject alternative names. Also detects the LAN IP address used by the launcher. |
| `start.bat` | Windows one-click launcher. Checks or installs a compatible per-user CPython runtime, creates or reuses `.venv`, installs runtime dependencies only when the requirements hash or health checks require it, and starts XACIONA with HTTPS. |
| `start.sh` | Linux/macOS launcher. Creates `.venv` when missing, installs or updates dependencies, and starts XACIONA with HTTPS. |
| `app/__init__.py` | Marks `app` as a Python package. |
| `app/config.py` | Reads environment variables and defines data paths, 8 MiB upload chunk limits, 16 GiB absolute per-file ceiling, configurable storage quota range, 1 GiB emergency reserve, active upload limits, free-disk safety margin, stale-upload retention, session duration, message length, and minimum password length. |
| `app/request_security.py` | Host header allowlisting, same-origin validation, CSRF token hashing/cookie helpers, and first-run API bootstrap policy. |
| `app/db.py` | Defines the SQLite schema, connection context manager, data-directory initialization, and forward-only migrations, including session metadata, server storage settings, audit records/checkpoints/alerts, restricted-file approval requests, polls, and message attachment/deletion metadata. |
| `app/audit.py` | Central Security Layer 6 audit writer, event classification and sanitization, HMAC event chain, integrity checkpoints, retention, and verification. |
| `app/file_policy.py` | Deterministic filename-extension allowlist and restricted/unknown extension classification used by the Phase 7.2 preflight. It does not inspect file contents. |
| `app/security.py` | Password hashing and verification with Argon2, cryptographically secure session-token generation, and token hashing before storage. |
| `app/rate_limit.py` | Persistent SQLite-backed request and failed-verification rate limits, HMAC pseudonymous identifiers, progressive cooldowns, key-integrity checking, event retention, and administrator-safe summaries. |
| `tools/recover_admin_2fa.py` | Interactive, local-only recovery helper that clears a locked-out global administrator's 2FA enrollment state, revokes sessions, audits the operation, and forces normal mandatory re-enrollment. |
| `app/hub.py` | Tracks authenticated WebSocket connections by user and exact session, broadcasts live messages and user-state events, filters online presence per recipient, and supports per-session or per-user connection revocation. |
| `app/main.py` | Small FastAPI composition root. Creates the application, installs the allowed-Host ASGI middleware, exposes compatibility imports used by route modules, mounts static files, and registers the routers. Business logic is delegated to `app/routes/` and focused service modules. |
| `app/auth_context.py` | Resolves authenticated users and session context, device labels, request IP addresses, user-agent metadata, trusted proxy chains, and administrator dependencies. |
| `app/chat_services.py` | Shared chat domain operations: username/password validation, user/group lookup, membership and role checks, message serialization/storage, and safe orphan-file cleanup. |
| `app/privacy.py` | User visibility defaults, privacy settings, contact/block relationships, and recipient-specific online-presence filtering. |
| `app/security_factors.py` | TOTP encryption and validation, session creation/rotation, recovery-code generation and consumption, scoped step-up verification, and security audit helpers. |
| `app/rate_limit_helpers.py` | Route-facing helpers for request budgets, failure-window policies, reauthentication rules, and consistent HTTP 429 responses. |
| `app/server_monitor.py` | Server storage snapshots, CPU/memory/network/GPU readings, and administrator-only user storage/activity summaries. |
| `app/middleware.py` | Same-origin Origin/Referer and session-bound CSRF enforcement, mandatory administrator-2FA gating, source-level rate limits, bounded signup-body streaming, response security headers, and long-lived caching for versioned static assets. |
| `app/lifecycle.py` | FastAPI lifespan setup, database and rate-limit key initialization, semaphore setup, and scheduled background maintenance. |
| `app/sql.py` | Safe dynamic UPDATE helper. Table and column identifiers must pass explicit allowlists; all values are supplied through bound SQL parameters. |
| `app/routes/auth.py` | First-run setup, signup/join-request submission and status, login, 2FA challenge verification, and logout endpoints. |
| `app/routes/security.py` | Authenticated one-time CSRF-verifier bootstrap for pre-Layer-5 sessions. |
| `app/routes/account_sessions.py` | Active-session listing/revocation, password and TOTP verification, authenticator enrollment, recovery-code management, and scoped step-up grants. |
| `app/routes/account_profile.py` | Profile and privacy updates, avatar management, public profile visibility, and blocked-contact operations. |
| `app/routes/account_lifecycle.py` | Password rotation, account deactivation, and self-service account deletion with session revocation. |
| `app/routes/admin_accounts.py` | Administrator account directory, guarded account creation/updates, password resets, deactivation, and permanent account/data deletion. |
| `app/routes/admin_join_requests.py` | Administrator review, approval, and denial of signup/join requests. |
| `app/routes/audit.py` | Global-administrator audit search, integrity verification, alert review/acknowledgement, export, and a backend endpoint for the signed-in user's own security events. |
| `app/routes/file_approvals.py` | Metadata-only upload preflight, request status, global-administrator approval queue, step-up-protected decisions, expiry, and one-time approval handling. |
| `app/routes/admin_server.py` | Administrator server storage configuration, health/performance metrics, and Security & Rate Limits dashboard APIs. |
| `app/routes/groups.py` | Group creation, membership, role management, and group lifecycle endpoints. |
| `app/routes/messages.py` | Direct/group message history, message creation, replies, forwarding, pins, stars, reporting, and deletion/moderation behavior. |
| `app/routes/polls.py` | Group poll creation, single- and multiple-choice voting, ranked results, voter visibility, and anonymous-vote privacy enforcement. |
| `app/routes/uploads.py` | Upload reservations and chunks, storage/disk quota checks, file downloads, attachment deletion, and expired/orphan media cleanup. |
| `app/routes/websocket.py` | Authenticated WebSocket lifecycle, per-session revalidation, message/event handling, and revocation-aware disconnects. |
| `app/static/index.html` | HTML shell for the single-page application. Links the five ordered CSS files directly for parallel loading, applies the theme before first paint, and loads deferred JavaScript in dependency order. Defines immutable asset cache-version query strings. |
| `app/static/app-media-library.js` | Shared Media, Docs, and Links workspace, category capsules, item rendering, pagination, and media navigation. |
| `app/static/app-server-audit.js` | Global administrator Security Audit Logs dashboard, severity dialog, search, paging, alerts, integrity verification, and CSV export. |
| `app/static/app-foundation.js` through `app/static/app-admin-dialogs.js` | Client-side application logic split into ordered classic scripts: shared state and utilities, dialogs, authentication, app shell, Server settings, user settings, conversations, message rendering/actions, members, uploads, live updates, and administrator dialogs. The scripts share globals and must remain in the order declared by `index.html`. |
| `app/static/style.css` | Legacy ordered CSS entry point retained for compatibility. The active `index.html` links the five focused stylesheets directly in cascade order so the browser fetches them in parallel. |
| `app/static/theme-init.js` | Applies the saved light, dark, or system theme before the main stylesheet is painted to reduce theme flicker. |
| `app/static/brand-logo.png` | Official XACIONA raster logo used by the interface, browser icon, and installable app manifest. |
| `app/static/icon.svg` | Vector XACIONA icon asset. |
| `app/static/manifest.webmanifest` | Web application metadata for browser installation, standalone display, theme colors, and application icon. |
| `tests/` | Split regression suites for account/authentication, messaging, server and uploads, sessions, rate limits, administrator 2FA, security hygiene, account controls, and polls. Shared fixtures and TestClient helpers live in `conftest.py` and `helpers.py`. |
| `tests/conftest.py` | Test data isolation, shared application initialization, fixtures, and cleanup between tests. |
| `tests/helpers.py` | Reusable TestClient construction and account/session/message helper routines. |
| `tests/test_01_accounts.py` | Signup, login, profile, privacy, and account lifecycle tests. |
| `tests/test_02_messaging.py` | Direct/group messaging, membership, moderation, deletion, and related workflows. |
| `tests/test_03_server_uploads.py` | Server dashboard, storage policy, upload streaming, chunk reservations, and file-serving tests. |
| `tests/test_04_sessions.py` | Session migration, active-session management, WebSocket revocation, and password/session rotation tests. |
| `tests/test_05_rate_limits.py` | Persistent request budgets, failed-verification cooldowns, concurrency, and proxy/rate-limit behavior. |
| `tests/test_06_admin_2fa.py` | Mandatory administrator 2FA, recovery codes, scoped step-up grants, administrator promotion, and offline recovery tests. |
| `tests/test_07_security_hygiene.py` | SQL binding/injection regressions, hardcoded-secret pattern checks, function-definition checks, and source-module size limits. |
| `tests/test_08_host_csrf.py` | Host allowlisting, duplicate Host rejection, same-origin checks, and session-bound CSRF validation. |
| `tests/test_09_first_run_setup.py` | First-run setup authorization, setup-token checks, and one-way bootstrap completion. |
| `tests/test_10_static_delivery.py` | Static asset delivery, cache/version references, and frontend script/style ordering. |
| `tests/test_11_sidebar_layout.py` | Desktop/mobile navigation layout, sidebar sizing, and responsive workspace rules. |
| `tests/test_12_account_controls.py` | Administrator password resets, account controls, group profile behavior, and authentication-factor safeguards. |
| `tests/test_13_polls.py` | Poll creation, voting modes, vote replacement, group authorization, anonymous voting, and frontend poll controls. |
| `tests/test_14_security_audit.py` | Central audit logging, integrity chain/checkpoints, privacy sanitization, and administrator audit endpoints. |
| `tests/test_15_media_library.py` | Media, Docs, and Links listing, authorization, and pagination. |
| `tests/test_16_conversation_actions.py` | Per-user archive, pin, favourite, unread, clear, local-delete, and group-exit semantics. |
| `tests/test_17_file_upload_approvals.py` | File extension policy, metadata-only preflight, admin step-up decisions, approval binding, expiry, and upload enforcement. |
| `tests/test_api.py` | End-to-end login, session, role/permission, messaging, and file-sharing API workflows. |

## Code organization and maintenance boundaries

The backend is organized by responsibility rather than keeping all endpoints in one file:

- `app/main.py` composes the FastAPI application and registers routers.
- `app/routes/` contains endpoint groups for authentication, account sessions/profile/lifecycle, administrator accounts and join requests, server settings, groups, messages, polls, uploads, and WebSockets.
- `app/auth_context.py`, `app/privacy.py`, `app/chat_services.py`, `app/security_factors.py`, `app/rate_limit_helpers.py`, and `app/server_monitor.py` hold reusable services shared by route handlers.
- `app/middleware.py` enforces request-level security controls; `app/lifecycle.py` manages startup and background maintenance.
- `app/sql.py` centralizes allowlisted dynamic row updates. Values are bound as SQL parameters; dynamic identifiers must pass explicit allowlists.
- `app/static/` keeps browser logic in ordered classic scripts and CSS in ordered imported files. The script order in `index.html` is intentional because the scripts share the same browser global scope.
- `tests/` is divided into focused suites so security-sensitive flows can be run and diagnosed independently.

Avoid adding new route handlers to `app/main.py`. Put the handler in the matching router and place reusable non-HTTP logic in a service module. Keep source modules below 550 lines where practical, and preserve the classic-script/CSS import order when changing frontend assets.

## API and real-time interface overview

The FastAPI application is composed in `app/main.py`, which registers the endpoint routers under `app/routes/`. Protected operations require a valid session and enforce the applicable role, conversation, and security checks. The main route families are:

| Route family | Purpose |
|---|---|
| `/api/setup*` | First-run setup status and initial administrator creation. |
| `/api/signup`, `/api/join-request/*` | Submit, inspect, and resubmit account join requests. |
| `/api/login`, `/api/login/2fa`, `/api/logout`, `/api/me` | Authentication, second-factor challenge, sign-out, and current-user profile. |
| `/api/me/sessions`, `/api/me/sessions/{session_id}`, `/api/me/sessions/revoke-others` | List the current user's sessions, revoke one owned session, or sign out all other devices with password and fresh TOTP/recovery reauthentication when enabled. |
| `/api/me/profile`, `/api/me/privacy`, `/api/me/blocked*`, `/api/me/password`, `/api/me/delete`, `/api/me/deactivate`, `/api/me/totp/*` | User profile, privacy, block list, password/session rotation, account lifecycle, authenticator enrollment, disable, and recovery-code management. |
| `/api/me/security/status`, `/api/me/security/verify` | Read the current account's 2FA/enrollment/recovery-code status and issue a two-minute single-use action-scoped verification grant. |
| `/api/me/security/csrf` | Validate or initialize the CSRF verifier for the authenticated session, including a one-time migration path for sessions created before Security Layer 5. |
| `/api/admin/*` | Join-request decisions, account directory and permanent account-data purge, group administration, server storage dashboard, live metrics, user activity overview, and storage quota changes. |
| `/api/admin/server/security` | Global-administrator-only, read-only summary of persistent rate-limit policies, cooldowns, and recent security events. |
| `/api/admin/accounts`, `/api/admin/accounts/{id}` | Administrator-only account inventory and irreversible account/data deletion protected by fresh identity verification. |
| `/api/users`, `/api/groups`, `/api/dm`, `/api/groups/{id}/members/*` | User directory, group and direct-message discovery, and group membership. |
| `/api/groups/{id}/messages` | Authorized conversation history with pagination. |
| `/api/messages/{id}`, `/pin`, `/star`, `/report`, `/attachment`, `/download` | Local or global message deletion, pin, star, moderation report, attachment removal, and download operations. |
| `/api/polls/create`, `/api/polls/{poll_id}/vote`, poll results | Create group polls, submit or replace selections, and retrieve ranked results with voter details when the poll is not anonymous. |
| `/api/uploads/preflight*` | Metadata-only file policy preflight and the requesting user's restricted-file approval status. |
| `/api/admin/file-approvals*` | Global-administrator restricted-file approval queue and step-up-protected decisions. |
| `/api/uploads/*`, `/api/files/*` | Chunked upload lifecycle and authorized file retrieval. |
| `/api/media` | Paginated Media, Docs, and Links results limited to conversations the signed-in user can access. |
| `/api/admin/security/audit*`, `/api/me/security/activity` | Global-administrator audit search, integrity, alerts and export; the personal activity endpoint is backend-only in this revision. |
| `/ws` | Authenticated WebSocket connection for live messages, message refresh events, group/user updates, join-request notifications, and presence. |

The automatic FastAPI Swagger and ReDoc pages are disabled in the application configuration. The route table above is a maintainer overview, not an externally versioned API contract.

## Tests

Install development dependencies and run the test suite from the project root:

```sh
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

The split test suites cover authentication, authorization, account lifecycle, messaging, file transfer, moderation, administrator 2FA, session revocation, rate limiting, server administration, audit integrity, Media/Docs/Links access, conversation actions, and restricted-file approval. The suite changes as features are added, so no fixed test count is promised. Tests use temporary test data and must not be run against a live production data directory.

## Known limitations

- XACIONA is not end-to-end encrypted. The server can access message content and uploaded files.
- Message content and ordinary file blobs are not encrypted at rest by the application.
- A regular member cannot delete another member's message or attachment. The sender may delete their own message; group administrators may delete messages in their groups, and global administrators may delete messages across conversations. The server checks these permissions independently of the client menu.
- Disappearing-message defaults apply to newly created direct messages, not retroactively to existing chats or groups.
- Expired messages are permanently removed when the server expiry-cleanup routine is invoked at startup or by applicable history/download requests. An idle server may therefore retain expired rows until the next cleanup trigger.
- The item labelled Drive is a local folder picker, not a cloud storage integration.
- Security Layer 7 is currently at Phase 7.2. File-type approval is based on filename extension and metadata; actual file signatures/MIME, quarantine, malware scanning, and archive inspection are not implemented yet. An approved or allowlisted filename is not proof that file contents are safe.
- The mobile bottom navigation does not currently expose a dedicated Archive destination; the Archive entry is in the desktop navigation rail. The mobile bar intentionally keeps five equal-width destinations.
- Video calls, voice calls, cloud-drive integrations, and end-to-end encryption are not implemented in this repository revision.
- Authentication and reauthentication failure counters are stored persistently in SQLite and survive application restarts. See [`docs/security/security-layer-3.md`](docs/security/security-layer-3.md).
- SQLite and a single server process are suitable for modest deployments, but capacity should be tested with the expected user count, file sizes, and message volume.

For security-sensitive or public-facing use, review the source, harden the host and network, install a trusted TLS certificate, and perform an independent security assessment before deployment.

## Startup troubleshooting

On the server computer, confirm that XACIONA responds at `https://localhost:8484/healthz`. If that works but another device cannot connect, check the LAN address printed by the launcher and allow the XACIONA Python process through the host firewall on the selected TCP port. If startup reports a rate-limit key integrity error, restore `data/rate_limit.key` and the database from the same backup; do not regenerate the key to bypass the check.


## Account security and group profiles

See [`docs/account-management/account-security-and-group-profile-update.md`](docs/account-management/account-security-and-group-profile-update.md) for authenticator-verified administrator password resets, mandatory authenticator checks for personal password changes, two-factor plus recovery-code account deletion, twelve-code recovery sets, group image/bio support, and the custom deactivation calendar.

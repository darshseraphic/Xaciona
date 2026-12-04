# XACIONA (MVP)

Private chat for an office network. One computer runs the server; everyone else opens it in a browser.
No internet needed, nothing is sent to any outside service, and no fonts, scripts or images load from the web.

## Brand assets

The official XACIONA mark is `app/static/brand-logo.png`; the sidebar, browser icon, Apple touch icon, and installable app manifest all use the same artwork.

## What's in this MVP

- Sign-in with username and password (passwords stored with Argon2, locked for a minute after 5 wrong tries)
- Profile sign-up requests with a required 20-character display name, unique username, optional 30-character bio, and optional profile picture (up to 30 MB, with an interactive circular cropper); a server administrator must approve each request before the account can sign in
- Channels, announcement channels (only group admins can post), and direct messages; sender names appear in group chats but stay hidden above messages in one-to-one chats; profile pictures stay visible beside each message in both, with the other participant's picture also shown in DM lists and headers
- Roles per group: **admin**, **member**, **read only**. Server admins create people and groups
- Live messages over WebSocket, with history kept on the server so people who were offline catch up
- File sharing in 8 MB pieces that **resume** after a dropped connection. Drag and drop, images preview inline, and a quick picker for files, pictures, documents, music, and folders
- Light, dark, and system theme modes, saved between visits
- Theme-aware login fields that remain readable when focused or autofilled on phones
- Compact message bubbles with tighter spacing inside consecutive message groups
- Message times sit at the lower-right of each bubble or media preview; attachment downloads use a compact icon button at the upper-right
- Online dots, unread counts, and a responsive full-screen layout that fills the browser viewport and responds to mobile keyboard resizing
- Squircle-style 28px inner corners and 43px outer/login-card corners
- Optional disappearing-message defaults for newly-created one-to-one chats: Off, 24 hours, 7 days, or 90 days
- Account controls for password changes, sign-out, temporary deactivation, confirmed account deletion, and optional authenticator-app two-factor authentication using rotating 30-second TOTP codes
- Installable as an app from the browser menu
- Optional HTTPS and the name `xaciona.local` so nobody types an IP address

The **Drive** attachment picker currently selects a local folder from the device (browser support required); a cloud Drive provider is not connected.

Not in this MVP yet: video and voice calls, message edit/delete, end-to-end encryption, notifications, and cloud-drive integrations.

## Start it

Needs Python 3.10 or newer.

**Windows:** double-click `start.bat`. **Linux/macOS:** run `./start.sh`.
The launcher checks `requirements.txt` each time and installs any missing or newly-added packages (including the authenticator QR-code component). It then prints the addresses to share, for example
`https://192.168.1.20:8484`.

On the first launch, the server terminal prompts for the administrator **Username** and **Password**. This creates the server admin account before the app starts. Keep this terminal window open while XACIONA is running.

People can then open the address and use **New Here?** to submit a standard member join request, or **Login** if they already have an approved account. The account is not created or allowed to sign in until an administrator approves it from **Settings → Admin Management**. Administrators receive in-app join-request alerts; pending applicants can see their request status and resend it after a rejection. After three rejections, the submitted password hash and profile fields (including the picture and bio) are erased. Approved users receive standard member privileges only. The server admin can also manage people and groups from *People*.

Manual start instead: `pip install -r requirements.txt`, then `python run.py --https`
(or `python run.py` for plain HTTP on port 8000).

### If start.bat seems stuck

- **Missing `qrcode` / `ModuleNotFoundError`**: run `start.bat` again; it now checks dependencies even when `.venv` already exists. Starting `run.py` directly also attempts to install this component automatically.

- **"Setting up XACIONA for the first time"**: it's downloading about 30 MB. This needs internet **once**, and you'll see
  progress lines. After that it starts instantly and works offline. On a computer with no internet, run the first setup
  elsewhere and copy the whole folder (including `.venv`) to the server computer, which must have the same Windows and Python version.
- **"XACIONA is running. Leave this window open."**: that's the normal finished state. The window shows nothing more because
  the server is running. Open the printed address in a browser. Closing the window stops XACIONA.
- **"Python 3.10 or newer was not found"**: install Python from python.org and tick "Add python.exe to PATH".
- **Setup failed**: scroll up for the reason, fix it, and run `start.bat` again. It cleans up after a failed setup.

### HTTPS (recommended for anything confidential)

Without HTTPS, passwords cross the network in plain text. `--https` creates a self-signed certificate,
so each person sees a browser warning once and clicks through it. To avoid the warning, use
[mkcert](https://github.com/FiloSottile/mkcert): install its root certificate on each office computer, then run
`mkcert 192.168.1.20 xaciona.local localhost` and start with `python run.py --cert <file>.pem --key <file>-key.pem`.

Camera and microphone (for the future calls feature) only work on HTTPS pages, so set this up now.

## Who can do what

| | Server admin | Group admin | Member | Read only |
|---|---|---|---|---|
| Add people, reset passwords, deactivate | yes | | | |
| Create or delete groups | yes | | | |
| Add/remove members, change roles | yes | yes | | |
| Post in a chat group | if member | yes | yes | |
| Post in an announcement channel | if group admin | yes | | |
| Read and download files | members only | members only | members only | members only |

A group you aren't in looks like it doesn't exist. Server admins can manage a group without being able to read it
until they add themselves.

## Account and privacy settings

Open **Settings** from the top-left toolbar. The left conversation list becomes the settings navigation,
and the main panel displays the selected settings page.

- **Profile:** update your profile picture (30 MB upload maximum, with a circular cropper), display name
  (20 characters maximum), username, and About bio (30 characters maximum). Usernames are unique and can
  be changed once every 12 days after a successful change.
- **Privacy:** control who can see your profile picture, About, and activity: Everyone, My Contacts,
  My contacts except, or Nobody. Contacts are people with whom you have an existing direct chat.
  The exception drawer lets you choose individual contacts to exclude. Turning off **Show active indicator**
  also opts you out of seeing other users' online indicators. Block and unblock contacts from the same
  Privacy page; a blocked relationship prevents new direct chats and
  message/file sending in an existing one, and hides each person's presence and private profile fields
  from the other. **Disappearing messages** sets the default for new one-to-one conversations only;
  existing chats are not changed. The person who creates the new DM sets its timer, which applies to both
  participants. Expired messages disappear from both participants' visible history but are retained in
  the server database; files are not automatically purged from server storage.
- **Account:** optionally enable authenticator-app two-factor authentication (standard TOTP: six digits, refresh every 30 seconds), change your password after confirming the current password, log out, temporarily deactivate for 7 days, 1 month, 6 months or until a chosen date, or delete your account after password and typed-word confirmation. Deactivated accounts become available for sign-in again after their reactivation date. When 2FA is enabled, sign-in requires the six-digit code after the password. Compatible apps include Google Authenticator, Microsoft Authenticator, Authy, 2FAS, 1Password and other TOTP apps.
  Deleting an account removes its credentials and personal profile fields; historical messages remain and
  are attributed to **Deleted User**.

These preferences are stored server-side in SQLite and are preserved when the server restarts. TOTP seeds are encrypted at rest using the server-local `data/totp.key`; include this file in secure backups alongside the database. If that key is lost, enabled authenticator seeds cannot be decrypted.

## Settings (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `XACIONA_DATA` | `./data` | Where the database and shared files live. Back this folder up. The previous `OFFICECHAT_DATA` name is still accepted. |
| `XACIONA_MAX_FILE_GB` | `1024` | Largest single file accepted. The previous `OFFICECHAT_MAX_FILE_GB` name is still accepted. |

## Be aware

- The server can read everything stored on it. Files and messages are **not encrypted on disk**; use BitLocker or
  similar on the server computer and limit who can log in to it.
- Large files are written straight to disk in pieces, so memory use stays small, but this MVP has only been tested
  with files up to a few MB. Try your real workload before relying on 100 GB+ transfers. At gigabit speed, expect
  roughly 100 MB/s, so 1 TB takes about 3 hours.
- It's one server process with SQLite, which is comfortable for an office of a few hundred people.
- Login lockouts are kept in memory and reset when the server restarts.

## Tests

`pip install -r requirements-dev.txt`, then `python -m pytest tests`. They cover login, lockout, roles, announcement
rules, live chat, resumable upload and download, direct messages, profile registration and avatars, account profile edits,
username cooldown, privacy visibility, online presence filtering, contact blocking, disappearing-message expiry,
account deletion, timed deactivation and cross-site request blocking, pending join approvals and rejection cleanup, TOTP enrollment, QR generation, authenticator sign-in challenges and replay prevention.

## Layout

```
run.py            start script (HTTP/HTTPS, xaciona.local)
make_cert.py      self-signed certificate helper
start.bat / .sh   one-click launchers
app/main.py       API, WebSocket, permissions, uploads
app/db.py         database schema
app/hub.py        live connections and online status
app/security.py   password and token hashing
app/static/       the web app (HTML, CSS, JavaScript)
tests/            automated tests
```

## Interface feedback dialogs

Transient top/bottom toast notifications have been replaced with centered, theme-aware XACIONA dialog boxes. Success and error messages now require an explicit **OK** acknowledgement. Destructive confirmations (such as blocking a contact, leaving/removing a group member, or deleting a group) use matching in-app confirmation dialogs instead of native JavaScript `confirm()` popups.

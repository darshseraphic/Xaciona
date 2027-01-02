<div align="center">
  <img src="assets/logo.png" alt="XACIONA logo" width="120">
  <h1>XACIONA</h1>
  <p><strong>Self-hosted messaging and file sharing for teams that want to run their own workspace.</strong></p>
</div>

<div align="center">

<p>XACIONA brings direct messages, group chats, announcements, file sharing and polls into one browser app. You run the server, so you decide who gets an account and where data is kept. It suits households, classrooms, labs and organizations on networks they control.</p>

<p>
  <strong>Quick links:</strong><br>
  <a href="#quick-start">Quick start</a> ·
  <a href="docs/GUIDE.md">Guide</a> ·
  <a href="#backup-restore-and-updates">Backup</a> ·
  <a href="#security">Security</a> ·
  <a href="#troubleshooting">Troubleshooting</a> ·
  <a href="#license">License</a>
</p>

</div>

## Contents

1. [Why XACIONA](#why-xaciona)
2. [Features](#features)
3. [Requirements](#requirements)
4. [Quick start](#quick-start)
5. [Launcher options](#launcher-options-windows)
6. [Using XACIONA](#using-xaciona)
7. [Administering XACIONA](#administering-xaciona)
8. [Where your data lives](#where-your-data-lives)
9. [Backup, restore and updates](#backup-restore-and-updates)
10. [Configuration](#configuration)
11. [Security](#security)
12. [How it works](#how-it-works)
13. [Troubleshooting](#troubleshooting)
14. [Project status](#project-status)
15. [Development](#development)
16. [License](#license)

## Why XACIONA

- **Your server, your data.** Messages and files stay on infrastructure you operate.
- **Simple start on Windows.** `start.bat` sets up a private PostgreSQL database for you.
  No Docker or system PostgreSQL is needed.
- **Nothing to install for members.** They use a web browser.
- **Administration built in.** Accounts, groups, approvals, monitoring and audit logs are in the app.

## Features

### Messaging
- Direct messages, group chats and announcement channels.
- Replies, forwards, reactions and starred messages.
- Disappearing messages, blocking and visibility settings.
- Message reports for community moderation.

Voice and video calls are **not available**. The Calls tab is a placeholder.

### Groups and roles
- Chat groups, where members can post.
- Announcement channels, where only group admins can post.
- Admin, Member and Read only roles in each group.

### Files and polls
- Chunked uploads up to 16 GiB per file, within the server's storage quota.
- A media view for shared files, documents and links.
- Administrator approval for restricted file types such as programs, scripts and archives.
- Polls in conversations.

### Administration and security
- Join requests, account management and session controls.
- Authenticator-app two-factor sign-in, required for server administrators.
- Storage, server activity and rate-limit monitoring.
- A security audit log with tamper detection.

## Requirements

| Setup | You need |
|---|---|
| Windows (recommended) | 64-bit Windows, Windows PowerShell 5.1, internet access for first setup |
| Docker Compose | Docker Engine or Docker Desktop with Compose v2.20 or later |
| Development | Python (CI tests 3.13 and 3.14) |

## Quick start

### Windows

1. Download or clone the project into a folder you can write to.
2. Double-click `start.bat`. The first run provisions a private PostgreSQL 18.7 cluster,
   so it takes longer. Docker and a system PostgreSQL installation are unnecessary.
3. Create the first administrator when the console asks.
4. Review the request to trust the web certificate for this installation.
5. Open the HTTPS address the console prints.
6. Sign in, set up your authenticator app and **save the recovery codes** somewhere safe.

Stop XACIONA with `Ctrl+C` or `start.bat --stop`.

Use `start.bat --prepare-postgresql` to prepare or verify the cluster without starting
the application.

### Docker Compose

On Windows:

```powershell
.\start.bat --compose
```

On Linux or macOS:

```sh
sh scripts/deploy/setup.sh
```

Setup prints a project name. Use it in place of `PROJECT` to create the first administrator
on a new installation:

```sh
docker compose -p PROJECT ps
docker compose -p PROJECT run --rm migrate python -m deployment.create_admin
```

Then open <http://127.0.0.1:8000>. The port is only reachable from the same computer.
For remote access, set up a trusted HTTPS reverse proxy first. See
[Docker deployment](docs/DOCKER-DEPLOYMENT.md).

> **Warning:** `docker compose down --volumes` deletes the installation's data and secrets.

### Invite your team

Add people from **People** in the administrator sidebar, or approve their requests under
**Settings → Admin Management**. To reach XACIONA from other devices, see the
[LAN guide](docs/WINDOWS-NATIVE-POSTGRESQL.md#automatic-private-lan-access).

## Launcher options (Windows)

| Command | What it does |
|---|---|
| `start.bat` | Set up if needed, then start |
| `start.bat --help` | Show the options |
| `start.bat --status` | Show the state of the private instance |
| `start.bat --stop` | Stop the app and its private database |
| `start.bat --no-browser` | Start without opening a browser |
| `start.bat --lan` | Allow access from your local network |
| `start.bat --no-lan` | Start without local network access |
| `start.bat --disable-lan` | Remove managed firewall rules (stop the app first) |
| `start.bat --network-diagnostics` | Help diagnose connection problems |
| `start.bat --prepare-postgresql` | Set up or check the database only |
| `start.bat --create-admin` | Create the first administrator if none exists |
| `start.bat --sqlite-only` | Run a legacy SQLite installation |
| `start.bat --compose` | Use Docker Compose |

## Using XACIONA

### Signing in and joining

There are two ways to get an account:

- **An administrator adds you** and gives you a temporary password (at least eight characters).
- **You send a join request** and wait for approval. Approved people become ordinary members
  and join the General group if it exists. After a third denial, the submitted profile data and
  password hash are deleted.

### Your settings

Select your profile picture to open **Settings**.

| Section | What you can change |
|---|---|
| Profile | Your profile details |
| Privacy | Visibility, blocking and disappearing-message defaults |
| Account | Authenticator, password, active sessions, deactivation and deletion |

Under **Account → Active Sessions** you can sign out one device or all other devices.

### Two-factor sign-in

Members can turn on an authenticator app. Server administrators must use one. When you turn it
on you receive **twelve one-time recovery codes**, shown only once. Store them safely and never
send them to anyone, including an administrator.

### Removing messages and chats

| Action | Effect |
|---|---|
| Delete your message | Removes it for everyone and leaves a deletion marker |
| Delete an attachment only | Keeps the text and records who removed the file |
| Clear chat | Clears the history from your account only |
| Clear chat for everyone | Group or server admins only. Permanently removes messages, polls and files |
| Delete chat | Removes the conversation from your list only; new messages can bring it back |
| Exit group | Removes you from the group. The only group admin must promote someone first |

On desktop, right-click a conversation. On mobile, press and hold it.

### Reporting a message

Use the message menu to report another person's message. Moderation happens when 60% of eligible members report it (rounded up, at least one), or immediately when a group or server administrator reports it. The content and attachment are replaced with a moderation label.

## Administering XACIONA

### Roles

| Role | Can do |
|---|---|
| Server administrator | Manage accounts, join requests, server settings, groups, approvals, monitoring and audit logs |
| Group admin | Manage members and roles in their group and moderate its messages |
| Member | Read and post in chat groups |
| Read only | Read but not post |

In announcement channels only group admins can post. A server administrator is **not**
automatically a member of private groups and cannot read one without joining it.

Keep a second active administrator, so that one lost device does not lock you out.

### Accounts

- **Add a person:** select **People**, then **Add a person**. Send the temporary password privately.
- **Promote or demote:** a member needs two-factor sign-in before becoming an administrator.
- **Directory:** **Settings → Admin Management → Manage Accounts** shows role, status, files,
  messages, groups and online state.
- **Reset a password:** enter your own authenticator code. The person's sessions are signed out.
- **Delete an account:** permanent. It needs typing `DELETE @username`, your password, a fresh
  authenticator code and one recovery code.

Deleting an account removes its direct conversations **for both people**, and removes its
messages and files from group chats. Deactivate instead if you may need them.

### Groups

Select **New group**, choose a unique name and whether it is a chat group or an announcement
channel, then add members. A group image can be PNG, JPEG, GIF or WebP up to 5 MB, and the
description up to 500 words. Deleting a group removes its messages and files. The General group
cannot be deleted.

### File approval

Common images, video, audio and documents upload directly. For example: JPG, PNG, MP4, MP3,
PDF, DOCX, XLSX, PPTX, TXT, CSV and Markdown.

These need an administrator's approval first:

- Programs and installers, such as EXE, MSI, DMG and APK.
- Scripts, such as BAT, PowerShell, JavaScript, shell and Python.
- HTML, SVG and shortcuts.
- Older or macro-enabled Office files, such as DOC, XLS and DOCM.
- Archives, such as ZIP, RAR and 7Z.
- Unknown types, files without an extension and double extensions such as `file.exe.jpg`.

Review requests under **Settings → Server → Restricted file upload approvals**. No file data is
sent while a request is waiting. After approval the person has **15 minutes** to start the upload.
Pending requests expire after 24 hours, with up to five per person.

The check uses the **file name only**. It does not inspect contents.

### Storage and monitoring

**Settings → Server** shows:

| Card | Shows |
|---|---|
| File storage | Used space, quota, reserve and free disk space |
| Live monitor | CPU, memory, network and supported NVIDIA GPU use |
| Users | Files, storage, groups and online state for each account |
| Security & Rate Limits | Limits, active cooldowns and recent throttling |

You can set the file quota. A 1 GiB emergency reserve sits above it, and 256 MiB of free disk
space is protected. Lowering the quota does not delete files. Rate-limit thresholds cannot be
changed here.

### Security audit log

Under **Security Audit Logs** you can search and filter events, acknowledge alerts, **Verify now**
to check the log's integrity, and **Export CSV**. Events are kept for 365 days.

### Recovering a locked-out administrator

If both the authenticator and all recovery codes are lost, someone with access to the server
must stop XACIONA, make a backup and run:

```sh
python tools/recover_admin_2fa.py --username USERNAME
```

Read the [Guide](docs/GUIDE.md) first, including how it applies to your database setup.

## Where your data lives

| Setup | Location |
|---|---|
| Windows | `%LOCALAPPDATA%\XACIONA\native-postgresql` (change with `XACIONA_NATIVE_HOME`) |
| Docker Compose | Docker volumes for the installation |
| Legacy SQLite | The project's `data` folder |

The data includes messages, uploaded files and security keys. **Never commit, share or
regenerate the keys.** A replaced key can make existing data unreadable or fail integrity checks.

## Backup, restore and updates

**XACIONA does not set up scheduled backups for you.** Plan and test them yourself.

### Back up (Windows)

1. Run `start.bat --stop`.
2. Copy the complete installation folder to a protected, encrypted location.
3. Record which XACIONA version it came from.

Database credentials are protected by your Windows account. A copy restored under another
account or PC may not open, so do not rely on a folder copy alone for disaster recovery.
For database backups and restore testing, see [backup operations](docs/PG11-BACKUP-OPERATIONS.md).

### Back up (SQLite)

Stop the server and copy the whole `data` folder, so the database and keys match.

### Update

1. Back up first.
2. Stop XACIONA.
3. Replace the application files. Keep your data.
4. Start XACIONA and read the console for migration errors.
5. Check sign-in, messaging, upload and download.

### Moving from SQLite

PostgreSQL 18 is the default application database for new installations.
Existing SQLite data is preserved and is **not imported automatically**. Use
`start.bat --sqlite-only` for the legacy installation or follow the
[migration procedure](docs/SQLITE-TO-POSTGRESQL.md).

Production cutover requires separate owner authorization. A successful disposable migration or
test does not authorize switching a production installation.

## Configuration

The Windows launcher and Docker setup configure these for you. Change them only for a custom
deployment, and keep passwords out of source control.

### Database

Each `XACIONA_DB_*` name also has a `DATABASE_*` alias. The `XACIONA_` name wins.

| Variable | Purpose |
|---|---|
| `XACIONA_DB_BACKEND` | `sqlite` or `postgresql` |
| `XACIONA_DB_HOST`, `XACIONA_DB_PORT` | PostgreSQL address; port defaults to 5432 |
| `XACIONA_DB_NAME` | Database name, default `xaciona` |
| `XACIONA_DB_USER`, `XACIONA_DB_PASSWORD` | Restricted application login |
| `XACIONA_DB_SSL_MODE` | TLS mode; use `verify-full` for remote servers |
| `XACIONA_DB_POOL_MIN`, `XACIONA_DB_POOL_MAX` | Connection pool, default 2 and 10 |
| `XACIONA_DB_POOL_TIMEOUT` | Seconds to wait for a connection, default 10 |

### Storage and network

| Variable | Purpose |
|---|---|
| `XACIONACHAT_DATA` | Application data folder (`XACIONA_DATA` also works) |
| `XACIONA_POSTGRES_DATA` | Separate data folder for PostgreSQL mode |
| `XACIONA_NATIVE_HOME` | Location of the Windows private installation |
| `XACIONA_ALLOWED_HOSTS` | Allowed host names and addresses, comma-separated |
| `XACIONA_TRUSTED_PROXY_CIDRS` | Proxies whose client addresses are trusted; empty by default |
| `XACIONA_SETUP_TOKEN` | Optional token for first-time setup through the API |
| `XACIONA_SETUP_ALLOW_REMOTE` | Allow that setup from another computer |

### Redis and workers

| Variable | Purpose |
|---|---|
| `XACIONA_REDIS_ENABLED` | Turn Redis on; off by default |
| `XACIONA_REDIS_URL` | Redis address; use `rediss://` when it is not on this computer |
| `XACIONA_WS_SHARED_CONNECTIONS` | Share connection limits across workers |
| `XACIONA_WS_PUBSUB` | Deliver live messages across workers; off by default |
| `XACIONA_WS_SEND_TIMEOUT_SECONDS` | Drop slow clients, default 5 (0.1 to 30) |

## Security

XACIONA uses Argon2 password hashing, revocable sessions, two-factor sign-in, extra
verification for sensitive actions, host, origin and CSRF checks, rate limits and an
HMAC-chained audit log.

Know the limits:

- **Messages and files are not end-to-end encrypted.** The server can read them.
- **Uploads are not scanned for malware.** File approval is a permission step, not a safety check.
- The audit log cannot protect against someone who controls both the server and its key.
- You are responsible for the computer, network, certificates and backups.

Read [SECURITY.md](SECURITY.md). Report vulnerabilities privately, as described there.

## How it works

```text
Browser --HTTPS / WebSocket--> FastAPI application
                                 |-- PostgreSQL 18   accounts, messages, permissions
                                 |-- File storage    uploaded files and security keys
                                 `-- Redis           optional, temporary data only
```

The application checks who you are and what you may access before it reads or changes data.

### Multiple workers

A **single application worker is recommended**. Delivering live messages between workers is  optional and off by default. It needs Redis, shared WebSocket connection limits and `XACIONA_WS_PUBSUB=1` on every worker. See [WebSocket security and configuration](docs/WEBSOCKET-SECURITY.md).

### Limits

| Limit | Value |
|---|---|
| File size | 16 GiB, also limited by the quota |
| Upload chunk size | 8 MiB |
| Active uploads | 3 per user, 20 for the server |
| Connections | 5 per user, 3 per session |
| Incoming WebSocket message | 32 KiB |
| Waiting outgoing messages | 100 messages or 4 MiB per connection |
| Unfinished upload cleanup | After 24 hours |

These are configured limits, **not a tested capacity**. No supported number of users is claimed.

### Startup and maintenance

On start, the application prepares the database, applies migrations, checks database health and verifies its security keys. It refuses to start if these fail, and PostgreSQL never falls back to SQLite silently. While running it removes expired messages and sessions, unfinished uploads
and old security records.

## Troubleshooting

| Problem | What to check |
|---|---|
| It does not start | Read the **first** error in the console. Check the database and data folder. |
| Certificate warning | Check the address, the computer clock and the certificate trust step. |
| Other devices cannot connect | Check LAN mode, the firewall and the printed address. |
| Upload fails | Check free space, the storage quota and pending file approvals. |
| Live messages arrive late | Reopen the conversation and check your worker and Redis setup. |
| Lost administrator authenticator | Use a recovery code, or see the [Guide](docs/GUIDE.md). |

Do not delete data or create new keys to get past a startup error.

## Project status

XACIONA is under active development and **is not fully production-validated**. Some PostgreSQL operational acceptance steps are still open, and longer load tests showed latency that is still being investigated. SQLite support remains. See the [migration roadmap](docs/POSTGRESQL-MIGRATION-ROADMAP.md).

## Development

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest tests/ -q
```

Tests need the SQLite backend or a configured PostgreSQL target. To use SQLite in the current
PowerShell window:

```powershell
$env:DATABASE_BACKEND = "sqlite"
$env:XACIONA_DB_BACKEND = "sqlite"
```

| Folder | Contents |
|---|---|
| `app/` | Server and browser application |
| `deployment/` | Windows and container setup |
| `scripts/`, `tools/` | Database and operator utilities |
| `tests/` | Automated tests |
| `docs/` | Guides and operational records |

See the [documentation index](docs/README.md), [contributing guide](CONTRIBUTING.md) and
[CI runs](https://github.com/darshseraphic/Xaciona/actions/workflows/ci.yml).

The public CI workflow runs Python, browser, disposable database and deployment checks.
Python jobs publish JUnit and coverage reports as artifacts. The
[Docker Compose deployment](docs/DOCKER-DEPLOYMENT.md) is also checked in disposable CI.

PostgreSQL application runtime acceptance for the designated staging host, operator identity
checks and production cutover authorization are not run by public CI. These require separate
operational evidence and approval.

## License

XACIONA is **source-available proprietary software, not open source**. It permits personal and internal organizational use, but not public redistribution or offering it as a service to customers or the public. Read [LICENSE.md](LICENSE.md) for the exact terms.

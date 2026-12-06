# Administrator Account Management

## Location and access

The account directory appears in **Settings → Admin Management**, directly below the Join requests section. It is served by administrator-only endpoints and is not part of the regular People picker.

The directory lists username, display name, administrator/member role, active/deactivated state, online/offline activity, account creation time, number and total size of uploaded files, number of authored messages, and group/direct-message access. Account inventory responses use `Cache-Control: no-store`.

## Permanent deletion safeguards

The `DELETE /api/admin/accounts/{uid}` endpoint requires:

1. An authenticated, active server administrator.
2. The administrator's current password.
3. The exact confirmation phrase `DELETE @username`.
4. A fresh six-digit TOTP code when the administrator has two-factor authentication enabled. The accepted TOTP counter is updated transactionally to prevent replay.
5. The target account must not be the administrator's own account.
6. Deleting an active administrator is blocked if it would remove the last active administrator.

The endpoint rechecks the current administrator record and password hash inside a `BEGIN IMMEDIATE` transaction. The client-side visibility of the Delete button is not treated as an authorization boundary.

## Data removed

The purge removes the account row and dependent data: sessions, login challenges, member records, account settings, privacy exceptions, block relationships, reactions, stars, reports, local message-deletion records, TOTP secrets, profile/avatar data, uploads, uploaded file metadata and physical file blobs, plus the account's authored messages. The related approved join-request row and hashed request token are also deleted. WebSocket connections belonging to the deleted account are disconnected after the database transaction commits.

Direct-message groups involving the account are deleted in full. This includes message history and attachments from both participants in those direct conversations.

Shared group containers remain for the other members. Messages authored by the deleted account are removed. All files uploaded by the deleted account are removed, even if another member's message references one; the other member's text remains, with the missing-media state displayed for the attachment. Empty groups are deleted. If the removed account was the only group administrator, an active remaining member is promoted. Group creator attribution is cleared through the existing `ON DELETE SET NULL` relationship.

Filesystem cleanup occurs after the SQLite transaction commits. If an operating-system file lock temporarily prevents physical removal, the orphan cleanup job can remove the leftover blob later; the database no longer provides a route to access it.

## Notifications

The server immediately kicks all sockets for the deleted account, broadcasts the updated user directory/presence, refreshes groups for affected members, and refreshes message history in surviving shared groups.

## Operational notes

This is a permanent, irreversible server-admin action. Back up the complete `data/` directory before production use. The README describes the data-erasure boundaries and user-visible confirmation text. Tests cover authorization, self-delete prevention, typed confirmation, direct-message deletion, preservation of other group members' text, media detachment, interaction-data cleanup, upload-temp cleanup, session invalidation, and account-directory removal.

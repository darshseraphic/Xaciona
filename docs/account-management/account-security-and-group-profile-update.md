# Account Security and Group Profile Update

## Administrator password reset

Global administrators can reset another account's password from **Settings → Admin Management → Manage Accounts → Change password**. The administrator supplies a new password, confirmation, and a fresh six-digit authenticator-app code. The target user's previous password is not required. The operation is protected by persistent reauthentication rate limits, consumes a non-replayed TOTP counter, records an audit event, revokes the target account's sessions and login challenges, and disconnects its active WebSocket connections. Administrators cannot use this workflow to reset their own password.

The generic account-patch endpoint rejects password changes; password reset is available only through the dedicated authenticator-verified endpoint.

## Administrator account deletion

Permanent deletion from **Settings → Admin Management → Manage Accounts** requires the acting administrator's current password, a fresh six-digit authenticator code, and one unused recovery code from the administrator's twelve-code set. The recovery code is consumed atomically when the one-time, target-specific deletion grant is issued. The grant is bound to the active administrator session and exact account ID. The target user's password is not requested.

## Group profile

When creating a server group, an administrator can optionally add a group image and a description. Images must be PNG, JPEG, GIF, or WebP and no larger than 5 MB. Group descriptions are limited to 500 words. Group profile images are served only to authenticated members of that group.

## Personal password changes

Every account must have authenticator-app 2FA enabled before changing its password. Members who have not enrolled are directed to the authenticator setup flow. Password change requires the current account password and a fresh six-digit authenticator code; recovery codes are not accepted for this operation. Successful change rotates the current session, revokes other sessions, and disconnects the previous session's WebSocket connections.

## Personal account deletion

Account deletion requires the current password, a fresh authenticator code, and one unused recovery code from the account's twelve-code set. The recovery code is consumed atomically when the one-time deletion grant is issued. Both the authenticator code and recovery code are required; one cannot replace the other. The final deletion request also requires the typed confirmation phrase.

## Deactivation date selection

The Account settings deactivation duration selector is rendered as a custom expandable drawer. Choosing a custom date opens an application calendar instead of a browser-native date input. The calendar body remains white in both themes; its top bar is black in light theme and gray in dark theme. The calendar limits choices to a future date within the allowed one-year window.

## Session sign-out feedback

Successful remote-device sign-out silently refreshes the Active Sessions list. When another account's sessions are revoked by an administrator, the server closes the affected WebSockets without a user-facing close reason. The signed-out browser returns to authentication without a separate “That device has been signed out” notice dialog.

## Recovery-code display

The Account security panel displays the remaining count as **Unused recovery codes: 0 codes.** The numeric count is a separate bold element. Newly generated codes use four groups of eight hexadecimal characters separated by hyphens; the step-up dialog accepts this displayed format or the same 32 characters without separators.

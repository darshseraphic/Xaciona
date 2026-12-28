# PG-9.1 Remediation — Scoped Administrator Account Operations

**Status:** Migration `0005` applied and included in accepted PG-9.1 evidence.  
**Migration:** `0005` — `pg91_scoped_administrator_account_operations`  
**Current follow-up:** PG-9.2 has exposed a route-integration gap in administrator deletion; see below.

## Finding addressed

PG-9.1 identified that migration `0004` intentionally leaves `xaciona_app` with `SELECT` and a small set of authentication-lifecycle column updates on `xaciona.users`. Administrator account routes also need account creation, account deletion, administrator-role changes, display-name updates and password resets. Those operations were therefore rejected by PostgreSQL.

## Design

Migration `0005` adds four application-facing `SECURITY DEFINER` functions:

- `xaciona.pg9_create_member_for_admin(...)`
- `xaciona.pg9_admin_update_account(...)`
- `xaciona.pg9_admin_reset_account_password(...)`
- `xaciona.pg9_admin_delete_account(...)`

They share a private actor validator, `xaciona.pg9_require_admin_actor(...)`.

The functions are created while the migration runner has `SET LOCAL ROLE xaciona_owner`, use a fixed `search_path` (`pg_catalog, xaciona`), set `row_security = off`, and check that `session_user` is `xaciona_app`. `EXECUTE` is granted only to `xaciona_app`; the private helper is not executable by the application role. The application role receives no direct users-table `INSERT`, `DELETE`, identity-sequence `USAGE`, or privileged-column `UPDATE` grants.

The actor validator requires an existing active administrator with TOTP enabled and an encrypted TOTP secret. Application routes continue to enforce session authorization and their existing password/TOTP step-up checks; the SQL functions are not a replacement for application authentication.

## Operations

- Member creation always creates a non-admin active member. It validates username, display name, password-hash shape, profile MIME type and avatar size.
- Administrator profile/role/activation updates are restricted to the requested columns. Promotion requires the target account to have completed TOTP enrollment.
- Password reset changes only the target password hash; the existing route continues to revoke sessions, challenges and verification grants and write its audit event in the same transaction.
- The administrator deletion function validates the actor and target, protects the last active administrator, and deletes the target user. The later migration `0006` adds registration-request cleanup inside the scoped function.
- The function boundary does not grant the application role broad direct users-table DML privileges.

## Application integration and current PG-9.2 finding

The PostgreSQL branch of member creation and administrator update/reset routes uses scoped functions. SQLite continues using its existing SQLite SQL paths.

The latest PG-9.2 runtime test `test_pg92_scoped_admin_operations_work_without_broad_user_table_writes` fails when the administrator deletion route directly executes `DELETE FROM join_requests` as `xaciona_app`. Migration `0006` already defines `xaciona.pg9_admin_delete_account(BIGINT,BIGINT)` with the matching registration-request cleanup and final user deletion. Inspect the full route's transaction and prior relationship/file cleanup, then integrate that existing function for the final privileged deletion. Do not add direct table privileges or duplicate the function without need.

Migrations `0001`–`0005` are immutable. Migration `0006` is also applied in staging and must remain immutable. If further schema behavior is required, use a new forward-only migration.

## Historical apply and acceptance record

Migration `0005` was part of the accepted PG-9.1 sequence. The user's historical cross-system report is:

`%LOCALAPPDATA%\XACIONA\PG9-Reports\PG91-cross-system-20261225-193939-661-c8d93baf8f.json`

It recorded `status=passed` and ledger current version `0005`. The staging database later advanced to `0006`; do not rerun the old apply instructions or modify the old report. PG-9.2 runtime application acceptance remains blocked until the direct-delete route integration is corrected.

## Acceptance boundaries

- Do not grant unrestricted `INSERT`, `UPDATE` or `DELETE` on `users` to solve application permission failures.
- Do not grant broad DELETE privileges on `join_requests` or other tables to `xaciona_app`.
- Full HTTP workflow testing belongs to PG-9.2 and must use a generated disposable staging clone.
- SQLite remains production. PostgreSQL remains isolated staging. Production cutover is not authorized.

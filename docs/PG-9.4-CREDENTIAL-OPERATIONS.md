# PG-9.4.3 – BLOCKED: Credential, DPAPI and Key Operations

**Status: implementation/documentation prepared; host identity verification and owner approval pending.**

This runbook defines safe operating procedures for PostgreSQL credentials and XACIONA cryptographic keys. It does not rotate, create, revoke or reset any credential. It does not change PostgreSQL roles, grants, services, application configuration or key files.

## 1. Credential model and role boundaries

| PostgreSQL role | Intended use | Operational rule |
|---|---|---|
| `xaciona_app` | Normal application database connection | Runtime identity only; must not own schema objects, perform migrations or receive elevated role memberships. |
| `xaciona_migrator` | Reviewed schema migrations and approved owner-scoped migration operations | Use only during a controlled migration/change window; do not use as the normal application login. |
| `xaciona_owner` | Non-login owner of application schema objects and privileged fixed-search-path routines | No password-bearing interactive login; object ownership stays separate from application runtime. |
| `postgres` | Provisioning and controlled database administration | Break-glass/administrative use only; do not configure it as the app login. |

The credential module stores DPAPI-protected `SecureString` values under the calling Windows identity's `%LOCALAPPDATA%\XACIONA\Secrets` directory. The `postgres` and `xaciona_migrator` role files may exist only in separately controlled administrator/migration profiles; the normal application runtime profile must contain only `xaciona_app`. The DPAPI protection scope is `CurrentUser`. The module applies protected ACLs for the current Windows user and `SYSTEM`; its `Get-OrCreate-XacionaProtectedCredential` helper reuses an existing credential and deliberately does not rotate an existing password in place.

The DPAPI identity is a material deployment dependency. A credential successfully decrypted by an interactive operator does not prove that a Windows service, scheduled task or different application identity can decrypt it. The final application-runtime Windows identity and its user-profile loading behavior must be confirmed by the operator. Do not copy DPAPI files to another account or host and assume they remain decryptable.

## 2. Read-only credential-store verification

Run the verifier on the intended Windows host. For a definitive application check, run it under the exact Windows identity and loaded profile that will run the XACIONA application. Supply the expected identity from the approved identity register:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
& ".\scripts\database\windows\PG94-Test-CredentialStore.ps1" `
    -ExpectedWindowsIdentity "DOMAIN\approved-app-identity"
```

Replace the example identity only with the operator-approved Windows account. Do not run the command under a different account and treat it as service validation.

The script checks:

- The secrets directory exists and is not a reparse point.
- Directory and credential-file ACLs are protected from inheritance and grant FullControl only to the current user and `SYSTEM`.
- The `xaciona_app` credential is a regular file, not a reparse point, and can be converted by Windows CurrentUser DPAPI into a `SecureString` of the minimum expected length.
- The current execution identity matches the operator-supplied expected application identity.
- The `xaciona_migrator` and `postgres` credentials are not present in the application runtime user's profile. These elevated credentials must remain in separately controlled migration/administrator profiles, not be exposed to the normal application process.

It reports role names, status, modification time and encrypted file size. It never emits plaintext, DPAPI payload text, password values or keys. It performs no database connection or PostgreSQL authentication test. The existing PG-9.4.1 wrapper independently resolves the `xaciona_app` credential and connects to local staging; that host execution remains a separate acceptance requirement.

Expected result for application-runtime verification: `credential_store_verified`. This result requires the `xaciona_app` credential to pass DPAPI and ACL checks, the supplied Windows identity to match, and the `xaciona_migrator` and `postgres` credentials to be absent from the application runtime profile. `review_required` means the expected identity does not match or an elevated credential is exposed to the application runtime profile. `blocked` means the required application credential, secrets directory, ACL or DPAPI verification failed. Do not copy migration or superuser credentials into the application profile to make a verifier pass.

### Verify the two privileged role profiles separately

Run the following verifier under the dedicated Windows identity that owns the matching protected file. The command is read-only; it does not create a file, rotate a credential, connect to PostgreSQL or change roles/grants:

```powershell
# Run as the approved XacionaMigration Windows identity.
& ".\scripts\database\windows\PG94-Test-RoleCredentialStore.ps1" `
    -RoleName "xaciona_migrator" `
    -ExpectedWindowsIdentity "DOMAIN\approved-migration-identity"

# Run separately as the approved XacionaDBAdmin Windows identity.
& ".\scripts\database\windows\PG94-Test-RoleCredentialStore.ps1" `
    -RoleName "postgres" `
    -ExpectedWindowsIdentity "DOMAIN\approved-dba-identity"
```

Expected result for each run: `role_credential_store_verified`. Each profile must contain its designated credential and no other PostgreSQL-role credential file. The verifier confirms the protected file is regular, its ACL is restricted to the current Windows user and `SYSTEM`, and CurrentUser DPAPI can decrypt it into a temporary `SecureString` that is disposed immediately. Reports include the Windows identity and pass/fail metadata only; no protected payload or secret is written.

The migration and DBA reports are generated under each account's own `%LOCALAPPDATA%\XACIONA\PG9-Reports` directory. Transfer only the sanitized JSON report files to the restricted PG-9.4 acceptance evidence directory; never copy the credential files or DPAPI payloads. The acceptance runner receives the two report paths explicitly. The policy register's `runtime_identity`, `migration_identity`, and `admin_identity` values must match the three observed identities, and the consolidated validator rejects duplicate identities.

Reports are written under `%LOCALAPPDATA%\XACIONA\PG9-Reports` by default. They contain the current Windows identity and local metadata, so keep them local and do not commit or broadly share them.

## 3. Rotation procedure — controlled change only

No rotation interval has been approved in the repository. The operator must complete `docs/templates/PG-9.4.3-credential-ownership.template.json` and approve owners, service identities, rotation intervals, change authority and recovery ownership before a rotation is scheduled.

For any future rotation:

1. Open an approved change record and identify the exact PostgreSQL role. Confirm that the target is the isolated staging system unless a separate production authorization exists.
2. Confirm that the paired database backup and required recovery material are current and verified. Keep the current protected credential available for rollback until the new credential has been proven.
3. Use an interactive, secret-safe administrative workflow. Never place a password in a command-line argument, shell history, source file, environment dump, transcript, ticket, log or report.
4. Coordinate the database role password change and protected DPAPI credential replacement as one controlled change. The replacement DPAPI file must be created for the intended Windows identity and protected with the repository ACL policy. Do not overwrite or delete the existing credential before a tested replacement and rollback path are available.
5. Validate the new credential under the actual application/migration/admin identity using an authenticated connection appropriate to that role. For `xaciona_app`, repeat the guarded PG-9.4.1 staging check. For `xaciona_migrator` and `postgres`, use an approved least-exposure connection validation without printing the secret.
6. Confirm that the old credential is rejected, where the approved revocation sequence requires it, and record sanitized evidence and timestamps.
7. Retain or securely dispose of the old DPAPI material according to the approved retention and incident policy. Do not leave temporary plaintext copies.

The current project does not include an automated atomic password/DPAPI rotation command. Do not repurpose `Get-OrCreate-XacionaProtectedCredential` as a rotation mechanism; it intentionally reuses existing credentials.

## 4. Revocation and suspected compromise

1. Declare the incident and notify the approved incident authority and credential owner.
2. Determine the affected role and scope. Revoke or disable only that role's access under an approved DBA change; do not disable `xaciona_app` without coordinating application outage and recovery.
3. Replace the credential through the controlled rotation procedure. Verify grants and memberships remain least-privilege; do not solve an authentication issue by granting broader privileges.
4. Remove stale protected copies only after the replacement is verified and rollback/forensic-retention requirements are satisfied.
5. Review PostgreSQL authentication logs and XACIONA security/audit events. Do not copy secrets, connection strings or raw user data into the incident record.
6. Record what was revoked, by whom, when, the verification evidence, and any affected sessions/processes. Password changes alone do not prove already-established database sessions have been terminated.

## 5. Recovery of CurrentUser DPAPI credentials

DPAPI credential files are tied to the Windows CurrentUser protection context used to create them. A recovery plan must retain access to the intended Windows identity/profile or use an explicitly approved re-provisioning process. Restoring the encrypted file to an unrelated user account is not a valid recovery procedure.

If DPAPI decryption fails:

- Do not delete, replace, regenerate or re-encrypt the credential automatically.
- Do not reset the PostgreSQL role password as an exploratory fix.
- Confirm the host, Windows identity, profile availability, file integrity and ACLs.
- Recover the original identity/profile and protected credential where possible.
- If re-provisioning is unavoidable, open an approved change, create a new secret for the intended identity, coordinate the matching PostgreSQL role change, prove authentication, and preserve the existing recovery/rollback evidence until sign-off.

## 6. Cryptographic key continuity

The application data directory contains three independent 32-byte keys:

| File | Purpose | Continuity rule |
|---|---|---|
| `audit.key` | HMAC integrity for the security audit chain | Restore the exact key paired with the database; a replacement causes audit verification failure. |
| `rate_limit.key` | HMAC fingerprints and persisted rate-limit integrity marker | Restore the exact key paired with the database and limiter state. |
| `totp.key` | Encryption/decryption of stored TOTP seeds | Restore the exact key paired with encrypted TOTP ciphertexts. |

The data directory is selected by the application's configured `DATA_DIR` (the database settings resolver accepts `XACIONACHAT_DATA`, `XACIONA_DATA`, the deprecated `OFFICECHAT_DATA` fallback, or the `data` default). Do not assume the default path if an override is configured.

These keys are not PostgreSQL passwords and must not be rotated independently of the database state that they protect. PG-9.3 recovery already demonstrated that the database, these three key files and the durable `files/` tree must be handled as a consistent set. Transient `uploads_tmp/` remains excluded from durable backup as incomplete-upload state.

If a key is missing, has an invalid size, or fails its database integrity marker/decryption check, stop the affected startup/recovery operation and restore the original paired material. Never generate a replacement to bypass a verification failure. Never print key bytes or include them in reports. Key changes require a separately designed and approved cryptographic migration, not routine credential rotation.

## 7. Ownership and approval register

Complete `docs/templates/PG-9.4.3-credential-ownership.template.json` with:

- credential owner and service-identity owner;
- application runtime, PostgreSQL service and migration operator Windows identities;
- break-glass administrator group;
- role-specific credential owner, rotation interval, revocation authority and recovery owner;
- audit/rate-limit/TOTP key owners and backup/recovery owners;
- approver, UTC approval time and change reference.

Do not use personal names or account identifiers in source control where a role/group alias is sufficient. Keep machine-specific identity evidence in the local PG9 report directory.

## 8. Acceptance gates

PG-9.4.3 is not accepted until:

- the `xaciona_app` credential and its ACL/DPAPI checks pass on the real Windows host;
- the application process identity is confirmed to match the DPAPI CurrentUser identity;
- `xaciona_migrator` and `postgres` credentials are not exposed in the application runtime profile;
- the ownership register is completed and approved;
- rotation, revocation, compromise and recovery owners are assigned;
- the three cryptographic-key continuity owners and recovery process are assigned;
- sanitized evidence is retained locally and the operator signs off.

This runbook does not authorize PG-10 production cutover.

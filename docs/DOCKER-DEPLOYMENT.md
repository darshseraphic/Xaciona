# PostgreSQL Docker deployment

PostgreSQL 18 is the default for new Compose installations. Docker is optional for native Windows installations. Existing SQLite data requires explicit migration.

## New installation

Install Docker Engine or Docker Desktop with Compose v2.20 or later. From a
fresh clone run `sh scripts/deploy/setup.sh` on Unix or
`start.bat --compose` on Windows. The default Windows launcher uses the
[native PostgreSQL deployment](WINDOWS-NATIVE-POSTGRESQL.md).
Setup generates a stable, unique project name and records it in
the ignored `deployment-state` directory when none is configured. Use the
project name printed by setup for subsequent commands. On Windows it is also
available in `deployment-state/compose-install.json` as `project`.
On Unix it is in `deployment-state/compose-install-unix`.
Substitute that name for `PROJECT` below.

```sh
docker compose -p PROJECT config --quiet
docker compose -p PROJECT up --build -d --wait --wait-timeout 240
```

Open http://127.0.0.1:8000. Create the first administrator explicitly in an
interactive terminal

```sh
docker compose -p PROJECT run --rm migrate python -m deployment.create_admin
```

The command prompts for a username and password and refuses a nonempty user
table. Complete the required administrator two-factor setup after login.
There is no default administrator or password. For remote use, configure a
trusted HTTPS reverse proxy before exposing the application. Set
`XACIONA_ALLOWED_HOSTS` to the exact public hostnames and keep the published
port on loopback. Set `XACIONA_TRUSTED_PROXY_IPS` to the exact proxy IPs or
CIDRs observed by the container before relying on forwarded HTTPS headers.
Forwarding is disabled by default. Restrict network access so only the
trusted proxy can reach the listener. Browser
session cookies must be secure on the public HTTPS endpoint.

The optional `.env.example` contains non-secret port and host settings.
Copy it to `.env` only if customization is needed. Use a unique
`XACIONA_PROJECT_NAME` for each installation on the same Docker host.

## What is provisioned

Compose creates a private network, PostgreSQL 18 and separate persistent
volumes for PostgreSQL, application storage and installation secrets.
The initialization container generates random credentials and a local CA and
server certificate once. The server certificate identifies the internal
hostname `db`. The CA private key is discarded after issuance. The server
key is accessible to PostgreSQL, and the application receives only its own
database password and the public CA.

No Windows PostgreSQL service, host certificate, or DPAPI credential is used.
The database connection uses hostname verification for `db` with
`sslmode=verify-full` and GSS encryption disabled. Externally managed
servers require their own approved CA and matching hostname.

The database health check precedes the one-shot migration service. That
service creates the restricted roles, applies the PG-3 baseline and the
existing versioned migrations, and initializes the security markers for a
new installation. The application starts after successful migration, using
only `xaciona_app`. It checks the database identity, negotiated TLS and
required key material before startup. The application lifecycle verifies
the audit chain and rate-limit marker. Missing keys or mismatched markers
cause failure. The migrator and administrator credentials are never mounted
in the application container.

The application image is non-root, read-only apart from its data volume and
temporary filesystem. PostgreSQL accepts only TLS/SCRAM over TCP on its
private network. PostgreSQL is not published to the host. `verify-full`
validates the CA and hostname; GSS encryption substitution is disabled.

Check status with `docker compose -p PROJECT ps`. Use `docker compose -p PROJECT logs xaciona`
or `docker compose -p PROJECT logs migrate` for service diagnostics. Preserve
all volumes if initialization fails. Partial initialization deliberately
fails closed and may require recovery from a matching backup or a new,
separately named installation. Never regenerate security keys over an
existing database.

## Updates and certificates

Back up the database, application storage and matching keys before upgrading.
Build and start the new image with the same project name and volumes.
Migrations run with the migrator role under the existing migration ledger
and transaction lock. Review the migration result before allowing traffic.
Application restart closes its pool and background tasks through the
FastAPI lifespan. Database interruption can temporarily fail requests while
the pool reconnects.

The generated server certificate expires after one year. Arrange certificate
rotation before expiry. Since the local CA private key is not retained,
rotation requires an approved replacement CA and matching server certificate
and key, or an externally managed CA. Coordinate the server TLS volume and
public CA volume together, preserve a protected recovery copy, and verify
`verify-full` after the change. Never disable verification to recover.

## Externally managed PostgreSQL

Use `compose.external.yaml` with a dedicated PostgreSQL 18 database named
`xaciona`. An administrator must authorize creation of the three cluster
roles and schema. The provisioner requires a protected administrator
credential for initial role creation and refuses inconsistent role sets.
Existing role passwords must match the supplied files. Never point this
fresh-install provisioner at an existing application database.

Set `XACIONA_EXTERNAL_HOST` to the certificate-matching hostname,
`XACIONA_EXTERNAL_PORT` if needed, and the following absolute directory
references in the Compose environment

| Variable | Required file |
|---|---|
| `XACIONA_EXTERNAL_SECRET_DIR` | `password` for the authorized PostgreSQL administrator |
| `XACIONA_EXTERNAL_MIGRATOR_DIR` | `password` for `xaciona_migrator` |
| `XACIONA_EXTERNAL_APP_DIR` | `password` for `xaciona_app` |
| `XACIONA_EXTERNAL_CA_DIR` | `ca.crt` with the trusted CA |

Supply these files through the approved secret manager with restrictive host
permissions. The container's UID 10001 must be able to read the mounted
files. Keep administrator and migrator directories separate. Arrange
`hostssl` SCRAM authentication and reject unencrypted connections for
these roles on the server. The app role must not own the database or schema.
Run `docker compose -f compose.external.yaml up --build -d --wait` and use
the same file option with the administrator command above. Remove the
administrator secret mount from the deployment once provisioning and
authorized upgrades no longer require it, using a reviewed override.

## Existing installations

An existing SQLite directory does not block a separate PostgreSQL installation.
Setup leaves it untouched and never imports it. PostgreSQL uses the named
`xaciona-data` volume for files, upload state and keys and the separate
`postgres-data` volume for server data. The containers do not mount the legacy
directory. Use `start.bat --sqlite-only` to run the legacy Windows installation.
To transfer data, use the explicit migration procedure.

For a separately managed native PostgreSQL runtime, set
`XACIONA_POSTGRES_DATA` to a dedicated absolute application-data directory.
SQLite continues to use `XACIONACHAT_DATA` (or its existing legacy aliases).
The PostgreSQL runtime and provisioner reject a directory containing
`officechat.db` or its SQLite sidecars. The native Windows launcher remains
available for explicit SQLite use; the standard PostgreSQL launcher uses Compose.

The setup marker binds the project to its directory and volume creation
identities. If a volume is missing, replaced, or owned by another project,
preserve the marker and volumes. Restore matching state from a protected backup
or investigate the original project before retrying. Do not use
`down --volumes` to repair an installation. An older unmarked Compose project
can be recognized when all expected volumes and containers identify the same
directory. If those containers were removed, ownership cannot be established
automatically and setup stops for operator recovery.
See [SQLite migration](SQLITE-TO-POSTGRESQL.md) and
[backup and recovery](PG11-BACKUP-OPERATIONS.md).

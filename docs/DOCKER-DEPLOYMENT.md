# Docker Compose deployment

This is an additional cross-platform packaging path. It does not replace the
existing Windows bootstrap or change the current database migration/cutover gate.

## Scope and database safety

The supplied `compose.yaml` explicitly selects SQLite and persists application
state in the named Docker volume `xaciona-data`. It does not define or start a
PostgreSQL service. PostgreSQL remains an isolated migration/validation target;
PG-10 production cutover is not authorized.

The container listens on port `8000`. Compose binds that port to `127.0.0.1`
by default so it is not exposed to other machines unless the operator opts in.
The image runs as an unprivileged UID, drops Linux capabilities, uses a
read-only container root filesystem, and retains write access only to the
persistent data volume and a temporary filesystem.

## Requirements

- Docker Engine with Docker Compose v2 (`docker compose`).
- A terminal for first-run administrator creation.

## First startup

From the repository root:

```sh
docker compose build
docker compose up
```

Keep the terminal attached. On the first run, XACIONA prompts for the initial
administrator username and password. Complete that setup; the database, keys,
certificates and file objects are written to the persistent `xaciona-data`
volume. After the server reports that it is running, press `Ctrl+C` to stop it.

Subsequent starts can run detached:

```sh
docker compose up -d
docker compose logs -f xaciona
```

Stop the service without deleting its data:

```sh
docker compose down
```

**Do not use `docker compose down --volumes` unless you intentionally want to
delete the persistent XACIONA data volume.**

## Host and network access

The default port binding is loopback-only. To change the host-side port, set
`XACIONA_PORT` in the shell or a local, uncommitted `.env` file. To expose the
service on a LAN interface, set `XACIONA_BIND_ADDRESS` to the required interface
address and add the host/IP used by browsers to `XACIONA_ALLOWED_HOSTS`.

Do not expose the container's plain HTTP port directly to an untrusted network.
For network deployments, put a TLS-terminating reverse proxy in front of XACIONA,
configure its exact peer address/CIDR in `XACIONA_TRUSTED_PROXY_CIDRS`, and include
only expected browser hostnames in `XACIONA_ALLOWED_HOSTS`. Avoid trusting an
entire network when a narrower proxy address is possible.

The application data volume contains the SQLite database, uploaded file bytes,
cryptographic key files and possibly local TLS material. Back it up as a
consistent recovery set using the application's backup guidance. Do not commit
volume exports, database files, keys, or uploads.

## Build and inspect

```sh
docker compose config
docker compose build --no-cache
docker compose ps
```

The GitHub Actions CI workflow validates the Python test suite on Ubuntu and
Windows, checks the Compose configuration, and builds the container image. It
does not publish an image, deploy a server, switch the database backend, access
staging/production data, or perform a production cutover. PostgreSQL runtime and
recovery acceptance remain controlled operator procedures.

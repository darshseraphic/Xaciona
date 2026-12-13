# XACIONA

XACIONA is a self-hosted, HTTPS-enabled messaging and collaboration server with account management, groups, polls, file sharing, and security controls.

## Windows quick start

1. Install or use a supported 64-bit Windows environment with Windows PowerShell 5.1.
2. Extract the project so `start.bat`, `run.py`, `app/`, `scripts/`, and `requirements.txt` are in the same project root.
3. Double-click `start.bat`.

The launcher bootstraps a compatible Python runtime and project-local `.venv`, verifies/installs the declared dependencies, and automatically detects and prepares PostgreSQL 18 through the PostgreSQL preparation workflow. PostgreSQL preparation includes installer verification, safe service detection/provisioning, database and role initialization, schema/migration checks, and compatibility checks. It does not import application records or switch the active application backend to PostgreSQL. The application remains on SQLite until the later migration and cutover gates are complete.

The bootstrap uses the project-local Python environment and does not add Python to the machine-wide `PATH`. Initial PostgreSQL service installation or repair can request Windows UAC approval. Use the same Windows account that owns XACIONA's DPAPI-protected credentials.

### Windows launcher options

```powershell
.\start.bat --help
.\start.bat --download-postgresql
.\start.bat --prepare-postgresql
.\start.bat --sqlite-only
```

- `--help` shows launcher options.
- `--download-postgresql` downloads and verifies the pinned PostgreSQL installer without installing it or starting the app.
- `--prepare-postgresql` runs PostgreSQL preparation without starting XACIONA.
- `--sqlite-only` explicitly skips PostgreSQL preparation and starts the existing SQLite application.

Ordinary startup stops if required PostgreSQL preparation fails; it does not silently bypass the setup. `--sqlite-only` is the explicit recovery/startup path when PostgreSQL preparation should be skipped.

## Other platforms / manual start

On systems where the Windows provisioning workflow is not available, use the platform guidance in `start.sh` and the installation instructions in [`GUIDE.md`](GUIDE.md). The Windows PostgreSQL provisioning scripts require 64-bit Windows and Windows PowerShell 5.1.

## Database migration status

The repository contains both SQLite and PostgreSQL database backends. PostgreSQL schema setup, versioned migration infrastructure, SQL compatibility, connection pooling, and database-role separation have been implemented and verified. Full PostgreSQL application lifecycle acceptance, SQLite-to-PostgreSQL data migration, reconciliation, backup/recovery validation, and production cutover remain separate milestones. Keep SQLite as the active application backend until those milestones are accepted.

## Development and tests

Create a virtual environment and install the development dependencies:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

The runtime dependencies are listed in `requirements.txt`; test and development dependencies are listed in `requirements-dev.txt`.

## Documentation

- [`GUIDE.md`](GUIDE.md): administrator guide and current product workflows.
- [`codex.md`](codex.md): project architecture, file responsibilities, migration roadmap, and current engineering status.
- [`docs/`](docs/): architecture, database modernization, and security implementation notes.
- [`SECURITY.md`](SECURITY.md): security reporting and project security policy.

## Runtime data and secrets

Do not commit local databases, user uploads, generated certificates/private keys, DPAPI credential material, environment files, logs, or backups. These are local runtime state and must be backed up and managed separately from source code. See `.gitignore` and `SECURITY.md`.

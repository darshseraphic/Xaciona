# XACIONA Windows runtime bootstrap (PG-2.9)

End users run `start.bat`; they do not run the scripts in this directory
manually.

- `windows/ensure-python.ps1` discovers a compatible CPython runtime or obtains
  the exact pinned per-user Python installer, verifies its SHA-256 and
  Authenticode publisher, and verifies the installed interpreter.
- `windows/bootstrap-xaciona.ps1` creates/reuses `.venv`, installs the
  application requirements only when the requirements hash or package-health
  checks require it, and returns a verified runtime path to the launcher.
- `common/python-installer-manifest.json` pins the supported Python installer
  version, URL, filename, hash and expected publisher.

The bootstrap currently supports Windows x64 and CPython 3.10–3.14. It uses
Python 3.14.11 as the managed fallback. It does not change machine `PATH` or
require administrator privileges to install Python for the current user.

PostgreSQL is not installed during normal startup while SQLite is still the
active application backend. Administrators can explicitly prepare PostgreSQL
with `start.bat --prepare-postgresql` during the PG-2 integration period. The
PostgreSQL application backend and automatic PostgreSQL-first production
startup are later migration milestones.

# PG-2 download command dispatch fix

The previous Fix V3 archive had a containing directory (`xaciona_pg_installer_fix_v3/`)
inside the ZIP. Extracting it into the project root created a nested copy instead of
overwriting the active project `start.bat`. The user's command therefore fell through
to the default startup branch, bootstrapped Python, and passed `--download-postgresql`
to `run.py`, which rejected it.

This corrected archive has project-relative paths at the ZIP root. The active `start.bat`
checks `--download-postgresql` and `--prepare-postgresql` before normal bootstrap and
before the `run.py` invocation.

Static verification: command dispatch appears before normal startup; download-only
calls `resolve-installer.ps1`; the download branch exits without executing `run.py`.

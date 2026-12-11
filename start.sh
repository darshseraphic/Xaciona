#!/usr/bin/env sh
# XACIONA launcher. Re-sync dependencies every time so existing environments
# also receive packages added by later app updates.
cd "$(dirname "$0")" || exit 1

# PostgreSQL provisioning in PG-2 is implemented for supported Windows hosts.
# On Linux/macOS, detect an existing client utility and provide guidance only;
# never invoke a package manager or mutate an existing PostgreSQL installation.
if [ "${1:-}" = "--prepare-postgresql" ]; then
  echo "XACIONA PostgreSQL automated provisioning is currently supported on 64-bit Windows only."
  if command -v pg_ctl >/dev/null 2>&1; then
    echo "A PostgreSQL control utility was found: $(command -v pg_ctl)"
    pg_ctl --version 2>/dev/null || true
  elif command -v psql >/dev/null 2>&1; then
    echo "A PostgreSQL client was found: $(command -v psql)"
    psql --version 2>/dev/null || true
  else
    echo "No PostgreSQL command-line utility was detected on PATH."
  fi
  echo "No installation, service, database, credential, or application configuration was changed."
  echo "Install and administer PostgreSQL using your platform's supported procedure; XACIONA's Linux/macOS provisioning support is not part of PG-2."
  exit 2
fi
if [ ! -x .venv/bin/python ]; then
  echo "Setting up XACIONA's Python environment..."
  python3 -m venv .venv || { echo "Could not create .venv. Install Python 3.10+ and try again."; exit 1; }
fi

# pip does not download packages that already satisfy requirements.txt.
echo "Checking and installing required components..."
.venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt \
  || { echo "Dependency installation failed. Check your internet connection and try again."; exit 1; }

exec .venv/bin/python run.py --https "$@"

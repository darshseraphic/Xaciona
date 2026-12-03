#!/usr/bin/env sh
# Start Xaciona on Linux or macOS. First run installs what it needs (needs internet once).
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv/bin/python ]; then
  echo "Setting up Xaciona for the first time (about 30 MB, internet needed this one time)..."
  python3 -m venv .venv && .venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt \
    || { echo "Setup failed. Scroll up to see why."; rm -rf .venv; exit 1; }
fi
exec .venv/bin/python run.py --https "$@"

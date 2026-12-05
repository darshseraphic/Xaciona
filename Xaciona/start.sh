#!/usr/bin/env sh
# XACIONA launcher. Re-sync dependencies every time so existing environments
# also receive packages added by later app updates.
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv/bin/python ]; then
  echo "Setting up XACIONA's Python environment..."
  python3 -m venv .venv || { echo "Could not create .venv. Install Python 3.10+ and try again."; exit 1; }
fi

# pip does not download packages that already satisfy requirements.txt.
echo "Checking and installing required components..."
.venv/bin/python -m pip install --disable-pip-version-check -r requirements.txt \
  || { echo "Dependency installation failed. Check your internet connection and try again."; exit 1; }

exec .venv/bin/python run.py --https "$@"

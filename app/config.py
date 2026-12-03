"""Settings. Override with environment variables."""
import os
from pathlib import Path

# XACIONA_* is the current name. OFFICECHAT_* remains accepted for existing installs.
DATA_DIR = Path(os.environ.get("XACIONA_DATA", os.environ.get("OFFICECHAT_DATA", "data"))).resolve()
FILES_DIR = DATA_DIR / "files"
TMP_DIR = DATA_DIR / "uploads_tmp"
DB_PATH = DATA_DIR / "officechat.db"

# Largest single file the server accepts (default 1 TB).
MAX_FILE_BYTES = int(float(os.environ.get("XACIONA_MAX_FILE_GB", os.environ.get("OFFICECHAT_MAX_FILE_GB", "1024"))) * 1024**3)
CHUNK_SIZE = 8 * 1024 * 1024          # browser sends files in 8 MB pieces
SESSION_SECONDS = 14 * 24 * 3600      # stay signed in for 14 days
MAX_MESSAGE_CHARS = 4000
MIN_PASSWORD_CHARS = 8

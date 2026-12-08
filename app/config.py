"""Settings. Override with environment variables."""
import os
from .database.config import DATABASE_SETTINGS

# Database and application data paths are resolved centrally.
DATABASE_BACKEND = DATABASE_SETTINGS.backend
DATABASE_TIMEOUT = DATABASE_SETTINGS.sqlite_timeout
DATA_DIR = DATABASE_SETTINGS.data_dir
FILES_DIR = DATA_DIR / "files"
TMP_DIR = DATA_DIR / "uploads_tmp"
DB_PATH = DATABASE_SETTINGS.sqlite_path

# Application storage is quota-managed in the Server settings. The aggregate
# quota may be configured up to 1 PiB; individual uploads remain capped at 16 GiB.
MAX_FILE_BYTES = 16 * 1024**3
SERVER_STORAGE_MIN_GB = 1
SERVER_STORAGE_MAX_GB = 1_048_576
SERVER_STORAGE_STEP_GB = 1
SERVER_STORAGE_RESERVE_GB = 1
SERVER_STORAGE_RESERVE_BYTES = SERVER_STORAGE_RESERVE_GB * 1024**3
UPLOAD_CHUNK_BYTES = 8 * 1024 * 1024
CHUNK_SIZE = UPLOAD_CHUNK_BYTES       # browser sends files in 8 MiB pieces
MAX_ACTIVE_UPLOADS_PER_USER = 3
MAX_ACTIVE_UPLOADS_SERVER = 20
MAX_CONCURRENT_CHUNK_REQUESTS = 8
MIN_FREE_DISK_BYTES = 256 * 1024**2
UPLOAD_STALE_SECONDS = 24 * 60 * 60
SESSION_SECONDS = 14 * 24 * 3600      # stay signed in for 14 days
MAX_MESSAGE_CHARS = 4000
MIN_PASSWORD_CHARS = 8

# Only trust forwarded client-address headers from explicitly configured proxy networks.
# Keep empty by default so direct peer addresses remain authoritative.
TRUSTED_PROXY_CIDRS = os.environ.get("XACIONA_TRUSTED_PROXY_CIDRS", "").strip()

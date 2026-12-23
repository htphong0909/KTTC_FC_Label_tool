import os
import sys
from pathlib import Path

if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent.parent.parent

if (BASE_DIR / "VIDEO").exists() or getattr(sys, "frozen", False):
    DEFAULT_VIDEO_DIR = BASE_DIR / "VIDEO"
elif (BASE_DIR / "VIDEO_TRAIN").exists():
    DEFAULT_VIDEO_DIR = BASE_DIR / "VIDEO_TRAIN"
else:
    DEFAULT_VIDEO_DIR = BASE_DIR / "VIDEO"

ANNOTATION_DIR = BASE_DIR / "KET_QUA"
CUT_CLIPS_DIR = BASE_DIR / "outputs" / "cut_clips"
PROXY_CACHE_DIR = BASE_DIR / "outputs" / "playback_proxies"
SERVER_MODE = os.environ.get("LABELER_SERVER_MODE", "").strip().lower() in ("1", "true", "yes")
PROXY_QUALITY = os.environ.get("LABELER_PROXY_QUALITY", "720p" if SERVER_MODE else "original").strip().lower()
try:
    PROXY_MAX_CACHE_BYTES = int(float(os.environ.get("LABELER_PROXY_CACHE_GB", "20" if SERVER_MODE else "0.5")) * 1024 * 1024 * 1024)
except ValueError:
    PROXY_MAX_CACHE_BYTES = (20 if SERVER_MODE else 0) * 1024 * 1024 * 1024 or 512 * 1024 * 1024
MAX_TRANSCODE_CONCURRENCY = max(1, int(os.environ.get("LABELER_MAX_TRANSCODES", "2")))
REMOTE_CONFIG_PATH = BASE_DIR / "remote_config.json"
REMOTE_QUEUE_DIR = DEFAULT_VIDEO_DIR / "remote_queue"
REMOTE_MANIFEST_PATH = REMOTE_QUEUE_DIR / "remote_manifest.json"
DEFAULT_REMOTE_TIMEOUT_SEC = 30
DEFAULT_PORT = 5055
ALLOWED_VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}

ANNOTATION_DIR.mkdir(parents=True, exist_ok=True)
DEFAULT_VIDEO_DIR.mkdir(parents=True, exist_ok=True)

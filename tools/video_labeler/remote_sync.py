import json
import os
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable, Dict, List, Optional

from tools.video_labeler import config
from tools.video_labeler.slicer import validate_events

_CONFIG_LOCK = threading.Lock()
_MANIFEST_LOCK = threading.Lock()
_CHUNK_SIZE = 256 * 1024
_USER_AGENT = "KTTC-CutVideo-Labeler/1.0"
BROKEN_REASONS = ("BLACK_SCREEN_CODEC", "CORRUPTED_FILE", "WRONG_CONTENT", "OTHER")


def _atomic_write_json(target: Path, payload: Dict) -> None:
    """Write JSON atomically via a sibling temp file."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(f"{target}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
    tmp.replace(target)


def safe_annotator_slug(name: str, default: str = "annotator") -> str:
    """Convert an annotator or category display name into an ASCII filesystem-safe slug."""
    # NFKD does not decompose Vietnamese đ/Đ, so map them before ASCII folding.
    raw = str(name or "").replace("đ", "d").replace("Đ", "D")
    norm = unicodedata.normalize("NFKD", raw)
    ascii_str = norm.encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", ascii_str).strip("_").lower()
    return slug or default


def _load_remote_config_unlocked(target: Path) -> Dict:
    data: Dict = {
        "server_url": os.environ.get("KTTC_LABELER_SERVER_URL", "").strip().rstrip("/"),
        "api_key": os.environ.get("KTTC_LABELER_API_KEY", "").strip(),
        "selected_annotator_id": "",
        "cleanup_after_upload": False,
    }
    if target.exists():
        try:
            with open(target, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                if saved.get("server_url"):
                    data["server_url"] = str(saved["server_url"]).strip().rstrip("/")
                if saved.get("api_key"):
                    data["api_key"] = str(saved["api_key"]).strip()
                if saved.get("selected_annotator_id"):
                    data["selected_annotator_id"] = str(saved["selected_annotator_id"])
                if "cleanup_after_upload" in saved:
                    data["cleanup_after_upload"] = bool(saved["cleanup_after_upload"])
        except Exception:
            pass
    return data


def load_remote_config(config_path: Optional[Path] = None) -> Dict:
    """Load remote sync config from disk with environment-variable defaults."""
    target = Path(config_path) if config_path else config.REMOTE_CONFIG_PATH
    with _CONFIG_LOCK:
        return _load_remote_config_unlocked(target)


def save_remote_config(patch: Dict, config_path: Optional[Path] = None) -> Dict:
    """Merge config updates into disk config, preserving API key on '__KEEP__'."""
    target = Path(config_path) if config_path else config.REMOTE_CONFIG_PATH
    with _CONFIG_LOCK:
        current = _load_remote_config_unlocked(target)
        if "server_url" in patch:
            current["server_url"] = str(patch["server_url"] or "").strip().rstrip("/")
        if "api_key" in patch and str(patch["api_key"] or "").strip() not in ("", "__KEEP__"):
            current["api_key"] = str(patch["api_key"]).strip()
        if "selected_annotator_id" in patch:
            current["selected_annotator_id"] = str(patch["selected_annotator_id"] or "").strip()
        if "cleanup_after_upload" in patch:
            current["cleanup_after_upload"] = bool(patch["cleanup_after_upload"])

        _atomic_write_json(target, current)
        return current


def get_masked_config(config_path: Optional[Path] = None) -> Dict:
    """Return remote config with the raw API key redacted for UI/API responses."""
    cfg = load_remote_config(config_path)
    key = cfg.get("api_key", "")
    masked = f"{key[:4]}***{key[-4:]}" if len(key) > 8 else ("***" if key else "")
    return {
        "server_url": cfg["server_url"],
        "has_api_key": bool(key),
        "api_key_masked": masked,
        "selected_annotator_id": cfg["selected_annotator_id"],
        "cleanup_after_upload": cfg["cleanup_after_upload"],
    }


def load_manifest(manifest_path: Optional[Path] = None) -> Dict:
    """Thread-safely load the local remote-queue manifest."""
    target = Path(manifest_path) if manifest_path else config.REMOTE_MANIFEST_PATH
    with _MANIFEST_LOCK:
        if not target.exists():
            return {"clips": {}}
        try:
            with open(target, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("clips"), dict):
                return data
        except Exception:
            pass
        return {"clips": {}}


def save_manifest(manifest: Dict, manifest_path: Optional[Path] = None) -> None:
    """Thread-safely persist the local remote-queue manifest atomically."""
    target = Path(manifest_path) if manifest_path else config.REMOTE_MANIFEST_PATH
    with _MANIFEST_LOCK:
        _atomic_write_json(target, manifest)


def validate_for_remote_upload(
    events: List[Dict],
    duration_sec: float,
    confirm_incomplete: bool = False,
) -> Dict:
    """Validate annotation events and enforce confirmation if fewer than 8 steps are labeled."""
    errors = validate_events(events, duration_sec)
    active_events = (
        [e for e in events if isinstance(e, dict) and e.get("label") != "B0"]
        if isinstance(events, list)
        else []
    )
    if len(active_events) == 0:
        errors.append("Cần ít nhất 1 bước thao tác (B1..B9) trước khi upload lên Web.")

    if errors:
        return {"ok": False, "needs_confirmation": False, "errors": errors, "active_count": len(active_events)}

    if len(active_events) < 8 and not confirm_incomplete:
        return {
            "ok": False,
            "needs_confirmation": True,
            "active_count": len(active_events),
            "errors": [],
            "message": f"Video mới gán {len(active_events)}/9 bước. Xác nhận video thực tế thiếu bước và vẫn upload hoàn tất?",
        }

    return {"ok": True, "needs_confirmation": False, "active_count": len(active_events), "errors": []}


class HttpSyncError(RuntimeError):
    """HTTP error raised by RemoteSyncClient preserving the HTTP status code."""

    def __init__(self, status_code: int, message: str, error_code: Optional[str] = None):
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code


class RemoteSyncClient:
    """Standard-library HTTP client for the KTTC_FC remote labeling API."""

    def __init__(self, server_url: str, api_key: str, timeout_sec: int = config.DEFAULT_REMOTE_TIMEOUT_SEC):
        self.server_url = (server_url or "").strip().rstrip("/")
        self.api_key = (api_key or "").strip()
        self.timeout_sec = timeout_sec
        if not self.server_url or not self.api_key:
            raise RuntimeError("Chưa cấu hình Server URL hoặc API Key kết nối Web KTTC_FC.")

    def _request_json(self, method: str, path: str, payload: Optional[Dict] = None) -> Dict:
        url = f"{self.server_url}{path}"
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {
            "x-labeler-key": self.api_key,
            "Accept": "application/json",
            "User-Agent": _USER_AGENT,
        }
        if body is not None:
            headers["Content-Type"] = "application/json"

        try:
            req = urllib.request.Request(url, data=body, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                raw = resp.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except ValueError as err:
            raise RuntimeError(f"URL server Web không hợp lệ: {err}") from err
        except urllib.error.HTTPError as err:
            raw_err = err.read().decode("utf-8", errors="ignore")
            error_code: Optional[str] = None
            try:
                parsed = json.loads(raw_err)
                if isinstance(parsed, dict):
                    msg = parsed.get("error") or raw_err or str(err)
                    raw_code = parsed.get("errorCode")
                    if raw_code is not None and str(raw_code).strip():
                        error_code = str(raw_code).strip()
                else:
                    msg = raw_err or str(err)
            except Exception:
                msg = raw_err or str(err)
            raise HttpSyncError(err.code, f"HTTP {err.code}: {msg}", error_code=error_code) from err
        except urllib.error.URLError as err:
            raise RuntimeError(f"Không thể kết nối server Web: {err.reason}") from err

    def fetch_annotators(self) -> List[Dict]:
        """Fetch active annotators and their queue quotas from the Web hub."""
        res = self._request_json("GET", "/api/labeling/annotators")
        return res.get("annotators", [])

    def pull_batch(self, annotator_id: str, local_clip_ids: Optional[List[str]] = None) -> Dict:
        """Pull assigned and newly leased clips for an annotator."""
        return self._request_json(
            "POST",
            "/api/labeling/pull",
            {"annotatorId": annotator_id, "localClipIds": list(local_clip_ids or [])},
        )

    def download_clip(
        self,
        clip: Dict,
        dest_file: Path,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        max_retries: int = 3,
    ) -> int:
        """Download a clip atomically via a .part file with HTTP Range resume and retries."""
        dest_file = Path(dest_file)
        download_path = clip.get("downloadPath") or f"/api/labeling/clips/{clip['id']}/video"
        parsed_dl = urllib.parse.urlparse(download_path)
        if parsed_dl.scheme or parsed_dl.netloc:
            url = download_path
        else:
            rel = download_path if download_path.startswith("/") else f"/{download_path}"
            url = f"{self.server_url}{rel}"

        src_origin = urllib.parse.urlparse(self.server_url)
        dst_origin = urllib.parse.urlparse(url)
        if not dst_origin.scheme or (dst_origin.scheme, dst_origin.netloc) != (src_origin.scheme, src_origin.netloc):
            raise RuntimeError("Từ chối tải video từ domain ngoài để bảo vệ API Key.")

        expected_size = int(clip.get("fileSizeBytes") or 0)

        if dest_file.exists() and (expected_size == 0 or dest_file.stat().st_size == expected_size):
            size = dest_file.stat().st_size
            if progress_cb:
                progress_cb(size, expected_size or size)
            return size

        dest_file.parent.mkdir(parents=True, exist_ok=True)
        part_file = Path(f"{dest_file}.part")

        last_err: Optional[Exception] = None
        for attempt in range(1, max_retries + 1):
            try:
                existing_bytes = part_file.stat().st_size if part_file.exists() else 0
                if expected_size > 0 and existing_bytes >= expected_size:
                    # Stale or oversized .part would trigger HTTP 416 on a Range request.
                    part_file.unlink(missing_ok=True)
                    existing_bytes = 0

                headers = {"x-labeler-key": self.api_key, "User-Agent": _USER_AGENT}
                if existing_bytes > 0:
                    headers["Range"] = f"bytes={existing_bytes}-"

                req = urllib.request.Request(url, headers=headers, method="GET")
                with urllib.request.urlopen(req, timeout=max(self.timeout_sec, 120)) as resp:
                    status_code = getattr(resp, "status", 200)
                    mode = "ab" if status_code == 206 and existing_bytes > 0 else "wb"
                    written = existing_bytes if mode == "ab" else 0
                    total_hdr = resp.headers.get("Content-Length")
                    total_bytes = expected_size or (written + int(total_hdr) if total_hdr else 0)

                    with open(part_file, mode) as out:
                        while True:
                            chunk = resp.read(_CHUNK_SIZE)
                            if not chunk:
                                break
                            out.write(chunk)
                            written += len(chunk)
                            if progress_cb:
                                progress_cb(written, total_bytes)

                if expected_size > 0 and part_file.stat().st_size != expected_size:
                    raise RuntimeError(
                        f"Kích thước tải về không khớp ({part_file.stat().st_size}/{expected_size} bytes)."
                    )

                os.replace(part_file, dest_file)
                return dest_file.stat().st_size
            except urllib.error.HTTPError as exc:
                code = exc.code
                try:
                    exc.close()
                except Exception:
                    pass
                if code in (401, 403, 404):
                    raise RuntimeError(
                        f"Tải video {clip.get('fileName')} thất bại (HTTP {code})."
                    ) from exc
                if code == 416 and part_file.exists():
                    part_file.unlink(missing_ok=True)
                last_err = exc
            except Exception as exc:
                last_err = exc
            if attempt < max_retries:
                time.sleep(attempt)

        raise RuntimeError(f"Tải video {clip.get('fileName')} thất bại: {last_err}") from last_err

    def upload_label(
        self,
        clip_id: str,
        annotator_id: str,
        annotation: Dict,
        cleanup_local: bool = False,
        local_video_path: Optional[Path] = None,
    ) -> Dict:
        """Upload validated annotations for a clip and optionally remove the local video on 200 OK."""
        quoted_id = urllib.parse.quote(clip_id, safe="")
        res = self._request_json(
            "POST",
            f"/api/labeling/clips/{quoted_id}/label",
            {"annotatorId": annotator_id, "annotation": annotation},
        )
        if cleanup_local and local_video_path:
            local_path = Path(local_video_path)
            if local_path.exists():
                try:
                    local_path.unlink()
                except OSError:
                    pass
        return res

    def release_clip(self, clip_id: str, annotator_id: str) -> Dict:
        """Release a leased clip back to the remote unassigned queue."""
        quoted_id = urllib.parse.quote(clip_id, safe="")
        return self._request_json(
            "POST",
            f"/api/labeling/clips/{quoted_id}/release",
            {"annotatorId": annotator_id},
        )

    def report_broken_clip(
        self,
        clip_id: str,
        annotator_id: str,
        reason: str,
        note: str = "",
        cleanup_local: bool = False,
        local_video_path: Optional[Path] = None,
    ) -> Dict:
        """Report a clip as broken/unusable and optionally remove the local video on 200 OK."""
        clean_reason = str(reason or "").strip()
        if clean_reason not in BROKEN_REASONS:
            raise ValueError(f"Lý do báo lỗi không hợp lệ: {clean_reason}")
        quoted_id = urllib.parse.quote(clip_id, safe="")
        res = self._request_json(
            "POST",
            f"/api/labeling/clips/{quoted_id}/report-broken",
            {
                "annotatorId": annotator_id,
                "reason": clean_reason,
                "note": (note or "").strip()[:1000],
            },
        )
        if cleanup_local and local_video_path:
            local_path = Path(local_video_path)
            if local_path.exists():
                try:
                    local_path.unlink()
                except OSError:
                    pass
        return res

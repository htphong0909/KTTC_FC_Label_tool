import json
import math
import mimetypes
import os
import re
import sys
import threading
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import quote
from flask import Flask, Response, jsonify, render_template, request, send_file

from tools.video_labeler import config
from tools.video_labeler.remote_sync import (
    BROKEN_REASONS,
    HttpSyncError,
    RemoteSyncClient,
    get_masked_config,
    load_manifest,
    load_remote_config,
    safe_annotator_slug,
    save_manifest,
    save_remote_config,
    validate_for_remote_upload,
)
from tools.video_labeler.slicer import (
    batch_slice_video,
    compute_annotation_status,
    generate_annotation_json,
    get_video_info,
    validate_events,
)
from tools.video_labeler.video_proxy import (
    get_proxy_path,
    probe_video_codec,
    remove_proxy_for_video,
    transcode_playback_proxy,
)

slicing_jobs: Dict[str, Dict] = {}
pull_jobs: Dict[str, Dict] = {}
proxy_jobs: Dict[str, Dict] = {}
_ACTIVE_PROXY_JOBS: Dict[str, str] = {}
executor = ThreadPoolExecutor(max_workers=6)
_CACHE_LOCK = threading.Lock()
_JOBS_LOCK = threading.Lock()
_MANIFEST_UPDATE_LOCK = threading.Lock()
_VIDEO_INFO_CACHE: "OrderedDict[tuple, Dict]" = OrderedDict()
_PROXY_PROBE_CACHE: "OrderedDict[tuple, Dict]" = OrderedDict()
_MAX_INFO_CACHE = 200
_MAX_JOBS_HISTORY = 50
_STREAM_CHUNK_BYTES = 64 * 1024


def _trim_jobs_history(jobs_map: Dict[str, Dict]) -> None:
    """Evict oldest completed jobs before inserting so size stays <= _MAX_JOBS_HISTORY."""
    if len(jobs_map) < _MAX_JOBS_HISTORY:
        return
    removable = [k for k, v in list(jobs_map.items()) if v.get("status") in ("finished", "failed")]
    to_remove = len(jobs_map) - _MAX_JOBS_HISTORY + 1
    for k in removable[: max(0, to_remove)]:
        jobs_map.pop(k, None)


def _get_cached_video_info(full_p: Path) -> Dict:
    """Return cached OpenCV metadata keyed by (resolved path, size, mtime_ns)."""
    st = full_p.stat()
    cache_key = (str(full_p.resolve()), st.st_size, st.st_mtime_ns)
    with _CACHE_LOCK:
        if cache_key in _VIDEO_INFO_CACHE:
            _VIDEO_INFO_CACHE.move_to_end(cache_key)
            return _VIDEO_INFO_CACHE[cache_key]

    info = get_video_info(str(full_p))
    with _CACHE_LOCK:
        _VIDEO_INFO_CACHE[cache_key] = info
        _VIDEO_INFO_CACHE.move_to_end(cache_key)
        if len(_VIDEO_INFO_CACHE) > _MAX_INFO_CACHE:
            _VIDEO_INFO_CACHE.popitem(last=False)
    return info


def _get_cached_probe(full_p: Path, quality: str = "original") -> Dict:
    """Return cached ffmpeg codec probe keyed by (resolved path, size, mtime_ns, quality)."""
    st = full_p.stat()
    cache_key = (str(full_p.resolve()), st.st_size, st.st_mtime_ns, quality)
    with _CACHE_LOCK:
        if cache_key in _PROXY_PROBE_CACHE:
            _PROXY_PROBE_CACHE.move_to_end(cache_key)
            return _PROXY_PROBE_CACHE[cache_key]

    probe = probe_video_codec(full_p, quality=quality)
    with _CACHE_LOCK:
        _PROXY_PROBE_CACHE[cache_key] = probe
        _PROXY_PROBE_CACHE.move_to_end(cache_key)
        if len(_PROXY_PROBE_CACHE) > _MAX_INFO_CACHE:
            _PROXY_PROBE_CACHE.popitem(last=False)
    return probe


def _stream_file_with_range(full_p: Path, cache_control: str = "public, max-age=86400"):
    file_size = full_p.stat().st_size
    range_header = request.headers.get("Range", None)
    mime_type, _ = mimetypes.guess_type(str(full_p))
    mime_type = mime_type or "video/mp4"

    if not range_header or file_size == 0:
        resp = send_file(full_p, mimetype=mime_type, conditional=True)
        resp.headers["Accept-Ranges"] = "bytes"
        resp.headers["Cache-Control"] = cache_control
        return resp

    byte1, byte2 = 0, None
    match = re.search(r"bytes=(\d+)-(\d*)", range_header)
    if match:
        g = match.groups()
        byte1 = int(g[0])
        if g[1]:
            byte2 = int(g[1])

    if byte2 is not None and byte1 > byte2:
        return Response(status=416)
    if byte1 >= file_size:
        rv = Response(status=416)
        rv.headers.add("Content-Range", f"bytes */{file_size}")
        return rv

    if byte2 is None:
        byte2 = min(byte1 + 2 * 1024 * 1024 - 1, file_size - 1)
    else:
        byte2 = min(byte2, file_size - 1)

    length = byte2 - byte1 + 1

    def generate_chunks():
        remaining = length
        with open(full_p, "rb") as f:
            f.seek(byte1)
            while remaining > 0:
                chunk = f.read(min(_STREAM_CHUNK_BYTES, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    rv = Response(generate_chunks(), 206, mimetype=mime_type, direct_passthrough=True)
    rv.headers.add("Content-Range", f"bytes {byte1}-{byte2}/{file_size}")
    rv.headers.add("Accept-Ranges", "bytes")
    rv.headers.add("Content-Length", str(length))
    rv.headers.add("Cache-Control", cache_control)
    return rv


def get_resource_dir(folder_name: str) -> str:
    """Resolve directory path for templates/static both in dev and PyInstaller bundle."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        base_dir = Path(sys._MEIPASS)
        candidate = base_dir / folder_name
        if candidate.exists():
            return str(candidate)
        candidate = base_dir / "tools" / "video_labeler" / folder_name
        if candidate.exists():
            return str(candidate)
    return str(Path(__file__).resolve().parent / folder_name)


def create_app(test_config=None) -> Flask:
    template_dir = get_resource_dir("templates")
    static_dir = get_resource_dir("static")
    app = Flask(__name__, template_folder=template_dir, static_folder=static_dir)
    if test_config:
        app.config.update(test_config)

    ann_dir = Path(app.config.get("ANNOTATION_DIR", config.ANNOTATION_DIR))
    cuts_dir = Path(app.config.get("CUT_CLIPS_DIR", config.CUT_CLIPS_DIR))
    proxy_cache_dir = Path(app.config.get("PROXY_CACHE_DIR", config.PROXY_CACHE_DIR))
    server_mode = bool(app.config.get("SERVER_MODE", config.SERVER_MODE))
    proxy_quality = str(app.config.get("PROXY_QUALITY", config.PROXY_QUALITY) or "original").strip().lower()
    proxy_max_cache_bytes = int(app.config.get("PROXY_MAX_CACHE_BYTES", config.PROXY_MAX_CACHE_BYTES))
    default_video_dir = Path(app.config.get("DEFAULT_VIDEO_DIR", config.DEFAULT_VIDEO_DIR))
    remote_config_path = Path(app.config.get("REMOTE_CONFIG_PATH", config.REMOTE_CONFIG_PATH))
    remote_manifest_path = Path(app.config.get("REMOTE_MANIFEST_PATH", config.REMOTE_MANIFEST_PATH))
    remote_queue_dir = default_video_dir / "remote_queue"
    ann_dir.mkdir(parents=True, exist_ok=True)

    def _capture_proxy_path(local_video: Optional[Path]) -> Optional[Path]:
        if not local_video:
            return None
        try:
            proxy_p = get_proxy_path(local_video, proxy_cache_dir, quality=proxy_quality).resolve()
            if proxy_p.is_relative_to(proxy_cache_dir.resolve()):
                return proxy_p
        except OSError:
            pass
        return None

    def _unlink_captured_proxy(proxy_p: Optional[Path]) -> None:
        if not proxy_p:
            return
        try:
            if proxy_p.resolve().is_relative_to(proxy_cache_dir.resolve()):
                proxy_p.unlink(missing_ok=True)
        except OSError:
            pass

    def _resolve_video_path(raw_path: str) -> Optional[Path]:
        if not raw_path:
            return None
        p = Path(raw_path)
        if p.is_absolute():
            resolved = p.resolve()
            if server_mode and not resolved.is_relative_to(config.BASE_DIR.resolve()):
                return None
            return resolved
        base_root = config.BASE_DIR.resolve()
        resolved = (base_root / p).resolve()
        if not resolved.is_relative_to(base_root):
            return None
        return resolved

    def _is_safe_remote_queue_file(target: Path) -> bool:
        try:
            resolved = target.resolve()
            queue_root = remote_queue_dir.resolve()
            manifest_resolved = remote_manifest_path.resolve()
            if resolved == queue_root or resolved == manifest_resolved:
                return False
            if not resolved.is_relative_to(queue_root):
                return False
            if resolved.exists() and resolved.is_dir():
                return False
            return len(resolved.relative_to(queue_root).parts) >= 2
        except Exception:
            return False

    def _cleanup_empty_category_dir(local_video: Optional[Path]) -> None:
        if not local_video or not _is_safe_remote_queue_file(local_video):
            return
        if local_video.exists():
            return
        try:
            queue_root = remote_queue_dir.resolve()
            parent = local_video.parent.resolve()
            if (
                parent != queue_root
                and parent.is_relative_to(queue_root)
                and len(parent.relative_to(queue_root).parts) >= 2
                and parent.is_dir()
                and not any(parent.iterdir())
            ):
                parent.rmdir()
        except OSError:
            pass

    def _find_manifest_item(
        raw_path: str, resolved_video: Optional[Path], manifest: Dict
    ) -> Optional[Tuple[str, Dict]]:
        clips = manifest.get("clips", {}) if isinstance(manifest, dict) else {}
        if not isinstance(clips, dict) or not clips:
            return None
        raw_norm = str(raw_path).replace("\\", "/")
        resolved_abs = str(resolved_video) if resolved_video is not None else None
        resolved_rel: Optional[str] = None
        if resolved_video is not None:
            try:
                resolved_rel = str(resolved_video.relative_to(config.BASE_DIR.resolve())).replace("\\", "/")
            except ValueError:
                resolved_rel = None
        for key, entry in clips.items():
            if not isinstance(entry, dict):
                continue
            entry_rel = entry.get("rel_path")
            if entry_rel:
                entry_rel_norm = str(entry_rel).replace("\\", "/")
                if entry_rel_norm == raw_norm or (resolved_rel and entry_rel_norm == resolved_rel):
                    return key, entry
            entry_abs = entry.get("abs_path")
            if entry_abs and resolved_abs:
                try:
                    if str(Path(entry_abs).resolve()) == resolved_abs:
                        return key, entry
                except Exception:
                    pass
        return None

    def _find_manifest_clip(
        raw_path: str, resolved_video: Optional[Path], manifest: Dict
    ) -> Optional[Dict]:
        found = _find_manifest_item(raw_path, resolved_video, manifest)
        return found[1] if found else None

    def _resolve_manifest_storage_key(clips_map: Dict, clip_id: str, annotator_id: str) -> str:
        for k, entry in clips_map.items():
            if (
                isinstance(entry, dict)
                and entry.get("clip_id") == clip_id
                and str(entry.get("annotator_id") or "") == annotator_id
            ):
                return k
        if clip_id not in clips_map:
            return clip_id
        existing = clips_map.get(clip_id)
        if isinstance(existing, dict) and str(existing.get("annotator_id") or "") in ("", annotator_id):
            return clip_id
        return f"{annotator_id}::{clip_id}"

    def _matching_manifest_entries(
        clips_map: Dict,
        clip_id: str,
        annotator_id: Optional[str] = None,
        video_path: Optional[str] = None,
    ) -> List[Tuple[str, Dict]]:
        if not isinstance(clips_map, dict) or not clip_id:
            return []
        candidates = [
            (k, entry)
            for k, entry in clips_map.items()
            if isinstance(entry, dict) and str(entry.get("clip_id") or k) == clip_id
        ]
        if not candidates:
            return []

        if video_path:
            raw_norm = str(video_path).replace("\\", "/")
            resolved_video = _resolve_video_path(video_path)
            resolved_abs = str(resolved_video) if resolved_video is not None else None
            resolved_rel: Optional[str] = None
            if resolved_video is not None:
                try:
                    resolved_rel = str(resolved_video.relative_to(config.BASE_DIR.resolve())).replace("\\", "/")
                except ValueError:
                    resolved_rel = None

            path_matches: List[Tuple[str, Dict]] = []
            for k, entry in candidates:
                matched_path = False
                entry_rel = entry.get("rel_path")
                if entry_rel:
                    entry_rel_norm = str(entry_rel).replace("\\", "/")
                    if entry_rel_norm == raw_norm or (resolved_rel and entry_rel_norm == resolved_rel):
                        matched_path = True
                entry_abs = entry.get("abs_path")
                if not matched_path and entry_abs and resolved_abs:
                    try:
                        if str(Path(entry_abs).resolve()) == resolved_abs:
                            matched_path = True
                    except Exception:
                        pass
                if matched_path:
                    path_matches.append((k, entry))
            if path_matches:
                return path_matches
            return [
                (k, entry)
                for k, entry in candidates
                if not entry.get("rel_path")
                and not entry.get("abs_path")
                and (not annotator_id or str(entry.get("annotator_id") or "") in ("", annotator_id))
            ]

        if annotator_id:
            return [
                (k, entry)
                for k, entry in candidates
                if str(entry.get("annotator_id") or "") in ("", annotator_id)
            ]

        return candidates

    def _resolve_annotation_paths(
        video_path: str, manifest: Optional[Dict] = None
    ) -> Tuple[Path, List[Path]]:
        stem = Path(video_path).stem
        if not stem or stem in (".", ".."):
            raise ValueError("Đường dẫn video không hợp lệ.")

        resolved_video = _resolve_video_path(video_path)
        in_remote_queue = bool(resolved_video and _is_safe_remote_queue_file(resolved_video))

        if manifest is None:
            manifest = load_manifest(remote_manifest_path)
        matched = _find_manifest_clip(video_path, resolved_video, manifest)

        annotator_slug: Optional[str] = None
        if matched:
            raw_ann_slug = str(matched.get("annotator_slug") or "").strip()
            raw_ann_name = str(matched.get("annotator_name") or "").strip()
            if raw_ann_slug:
                annotator_slug = safe_annotator_slug(raw_ann_slug)
            elif raw_ann_name:
                annotator_slug = safe_annotator_slug(raw_ann_name)
        if not annotator_slug and in_remote_queue and resolved_video is not None:
            rel_parts = resolved_video.relative_to(remote_queue_dir.resolve()).parts
            if len(rel_parts) >= 2:
                annotator_slug = safe_annotator_slug(rel_parts[0])

        raw_cat_slug = str(matched.get("category_slug") or "").strip() if matched else ""

        category_slug: Optional[str] = None
        if raw_cat_slug:
            category_slug = safe_annotator_slug(raw_cat_slug, default="uncategorized")
        elif in_remote_queue and resolved_video is not None:
            rel_parts = resolved_video.relative_to(remote_queue_dir.resolve()).parts
            if len(rel_parts) >= 3:
                category_slug = safe_annotator_slug(rel_parts[1], default="uncategorized")

        if annotator_slug:
            if category_slug:
                write_path = ann_dir / annotator_slug / category_slug / f"{stem}.json"
            else:
                write_path = ann_dir / annotator_slug / f"{stem}.json"
            if not write_path.resolve().is_relative_to(ann_dir.resolve()):
                raise ValueError("Đường dẫn nhãn không hợp lệ.")
            return write_path, [write_path]

        legacy_path = ann_dir / f"{stem}.json"
        if category_slug:
            write_path = ann_dir / category_slug / f"{stem}.json"
            if not write_path.resolve().is_relative_to(ann_dir.resolve()):
                raise ValueError("Đường dẫn nhãn không hợp lệ.")
            return write_path, [write_path, legacy_path]
        return legacy_path, [legacy_path]

    def _to_rel_folder(target_dir: Path) -> str:
        try:
            return str(target_dir.resolve().relative_to(config.BASE_DIR.resolve())).replace("\\", "/")
        except ValueError:
            return str(target_dir.resolve()).replace("\\", "/")

    def _resolve_entry_video(entry: Dict) -> Optional[Path]:
        rel_p = str(entry.get("rel_path") or "").strip()
        abs_p = str(entry.get("abs_path") or "").strip()
        cand = _resolve_video_path(rel_p or abs_p)
        if (cand is None or not cand.exists()) and rel_p and abs_p:
            alt = _resolve_video_path(abs_p)
            if alt is not None and alt.exists():
                return alt
        return cand

    def _build_remote_client() -> RemoteSyncClient:
        cfg = load_remote_config(remote_config_path)
        return RemoteSyncClient(cfg["server_url"], cfg["api_key"])

    def _mutate_manifest(mutator: Callable[[Dict], None]) -> None:
        with _MANIFEST_UPDATE_LOCK:
            manifest = load_manifest(remote_manifest_path)
            mutator(manifest)
            save_manifest(manifest, remote_manifest_path)

    def _update_manifest_sync_states(
        uploaded_targets: Optional[List[Tuple[str, Optional[str], Optional[str]]]] = None,
        rejected_targets: Optional[List[Tuple[str, Optional[str], Optional[str], str]]] = None,
    ) -> None:
        if not uploaded_targets and not rejected_targets:
            return

        def _apply(manifest: Dict) -> None:
            clips_map = manifest.get("clips", {})
            for cid, ann_id, vpath in (uploaded_targets or []):
                for _, entry in _matching_manifest_entries(
                    clips_map, cid, annotator_id=ann_id, video_path=vpath
                ):
                    entry["sync_status"] = "uploaded"
            for cid, ann_id, vpath, err_msg in (rejected_targets or []):
                for _, entry in _matching_manifest_entries(
                    clips_map, cid, annotator_id=ann_id, video_path=vpath
                ):
                    entry["sync_status"] = "rejected_owner"
                    entry["owner_error"] = err_msg

        _mutate_manifest(_apply)

    def _read_job_snapshot(jobs_map: Dict[str, Dict], job_id: Optional[str]) -> Optional[Dict]:
        if not job_id:
            return None
        with _JOBS_LOCK:
            job = jobs_map.get(job_id)
            if job is None:
                return None
            snapshot = dict(job)
            for list_key in ("clips", "errors", "current_files"):
                if list_key in snapshot and isinstance(snapshot[list_key], list):
                    snapshot[list_key] = list(snapshot[list_key])
            return snapshot

    def _parse_json_object() -> Optional[Dict]:
        raw = request.get_json(silent=True)
        if raw is None:
            return {}
        return raw if isinstance(raw, dict) else None

    def _load_and_validate_annotation(
        video_path: str, confirm_incomplete: bool, manifest: Optional[Dict] = None
    ) -> Tuple[Optional[Dict], Optional[Dict], Optional[Dict]]:
        try:
            _, read_candidates = _resolve_annotation_paths(video_path, manifest=manifest)
        except ValueError:
            return None, None, {"status": "error", "code": 400, "message": "Đường dẫn video không hợp lệ."}
        ann_file = next((cand for cand in read_candidates if cand.exists()), None)
        if ann_file is None:
            return None, None, {
                "status": "skipped",
                "code": 400,
                "message": "Chưa lưu file JSON cho video này. Vui lòng Lưu JSON trước.",
            }
        try:
            with open(ann_file, "r", encoding="utf-8") as f:
                annotation_data = json.load(f)
            if not isinstance(annotation_data, dict):
                raise ValueError("Annotation JSON phải là object.")
            events = annotation_data.get("events", [])
            if not isinstance(events, list):
                raise ValueError("Trường events phải là danh sách.")
            duration_sec = float(annotation_data.get("duration_sec", 0.0))
            if not math.isfinite(duration_sec):
                raise ValueError("duration_sec phải là số hữu hạn.")
            gate = validate_for_remote_upload(
                events,
                duration_sec,
                confirm_incomplete=confirm_incomplete,
            )
        except Exception as exc:
            return None, None, {"status": "error", "code": 400, "message": f"File JSON nhãn không hợp lệ: {exc}"}

        return annotation_data, gate, None

    @app.route("/api/health")
    def health():
        return jsonify({
            "ok": True,
            "server_mode": server_mode,
            "proxy_quality": proxy_quality,
        })

    @app.route("/")
    def index():
        try:
            return render_template(
                "index.html",
                default_folder=default_video_dir.name,
                server_mode=server_mode,
            )
        except Exception:
            return "Video Labeler API Ready", 200

    @app.route("/api/videos")
    def list_videos():
        folder_str = request.args.get("folder", str(default_video_dir))
        raw_folder = Path(folder_str)
        base_root = config.BASE_DIR.resolve()
        if raw_folder.is_absolute():
            folder_path = raw_folder.resolve()
            if server_mode and not folder_path.is_relative_to(base_root):
                return jsonify({"error": f"Thư mục không hợp lệ: {folder_str}", "videos": []}), 403
        else:
            folder_path = (base_root / raw_folder).resolve()
            if not folder_path.is_relative_to(base_root):
                return jsonify({"error": f"Thư mục không hợp lệ: {folder_str}", "videos": []}), 404

        if not folder_path.exists():
            return jsonify({"error": f"Thư mục không tồn tại: {folder_str}", "videos": []}), 404

        manifest = load_manifest(remote_manifest_path)
        manifest_by_rel = {}
        manifest_by_abs = {}
        for clip_entry in manifest.get("clips", {}).values():
            if clip_entry.get("rel_path"):
                manifest_by_rel[str(clip_entry["rel_path"]).replace("\\", "/")] = clip_entry
            if clip_entry.get("abs_path"):
                manifest_by_abs[str(Path(clip_entry["abs_path"]).resolve())] = clip_entry

        video_files = []
        for root, _, files in os.walk(folder_path):
            for file in files:
                ext = Path(file).suffix.lower()
                if ext in config.ALLOWED_VIDEO_EXTS:
                    full_p = Path(root) / file
                    try:
                        rel_p = str(full_p.relative_to(config.BASE_DIR)).replace("\\", "/")
                    except ValueError:
                        rel_p = str(full_p).replace("\\", "/")

                    _, read_candidates = _resolve_annotation_paths(str(full_p), manifest=manifest)
                    ann_file = next((cand for cand in read_candidates if cand.exists()), None)
                    has_ann = ann_file is not None

                    status = "not_annotated"
                    active_count = 0
                    confirmed = False
                    if has_ann:
                        try:
                            with open(ann_file, "r", encoding="utf-8") as f:
                                d = json.load(f)
                                status, active_count, confirmed = compute_annotation_status(d)
                        except Exception:
                            status = "in_progress"
                            confirmed = False

                    abs_norm = str(full_p.resolve())
                    remote_meta = manifest_by_rel.get(rel_p) or manifest_by_abs.get(abs_norm)

                    video_files.append({
                        "name": file,
                        "rel_path": rel_p,
                        "abs_path": str(full_p).replace("\\", "/"),
                        "size_bytes": full_p.stat().st_size,
                        "status": status,
                        "active_count": active_count,
                        "confirmed": confirmed,
                        "remote_meta": remote_meta,
                    })

        video_files.sort(key=lambda x: (x["name"], x["rel_path"]))
        return jsonify({"folder": str(folder_path), "videos": video_files, "total": len(video_files)})

    @app.route("/api/video_info")
    def video_info():
        p = request.args.get("path")
        if not p:
            return jsonify({"error": "Thiếu tham số path"}), 400
        full_p = _resolve_video_path(p)
        if not full_p or not full_p.exists():
            return jsonify({"error": "File không tồn tại"}), 404
        try:
            return jsonify(_get_cached_video_info(full_p))
        except Exception as e:
            return jsonify({"error": f"Lỗi đọc video: {str(e)}"}), 500

    @app.route("/api/stream_video")
    def stream_video():
        p = request.args.get("path")
        if not p:
            return "Thiếu path", 400
        full_p = _resolve_video_path(p)
        if not full_p or not full_p.exists():
            return "File không tồn tại", 404
        return _stream_file_with_range(full_p)

    def _schedule_proxy_job(
        full_p: Path,
        video_path: str,
        force: bool = False,
        rebuild: bool = False,
    ) -> Dict:
        probe = _get_cached_probe(full_p, quality=proxy_quality)
        encoded_path = quote(video_path, safe="")
        if not force and not rebuild and not probe.get("needs_proxy"):
            return {
                "status": "direct",
                "stream_url": f"/api/stream_video?path={encoded_path}",
                "probe": probe,
            }

        proxy_path = get_proxy_path(full_p, proxy_cache_dir, quality=proxy_quality)
        resolved_proxy = proxy_path.resolve()
        if not resolved_proxy.is_relative_to(proxy_cache_dir.resolve()):
            raise ValueError("Đường dẫn proxy không hợp lệ.")

        if not rebuild and resolved_proxy.is_file() and resolved_proxy.stat().st_size > 0:
            return {
                "status": "ready",
                "stream_url": f"/api/stream_proxy?path={encoded_path}",
                "probe": probe,
            }

        proxy_key = str(resolved_proxy)
        stream_proxy_url = f"/api/stream_proxy?path={encoded_path}"
        with _JOBS_LOCK:
            existing_id = _ACTIVE_PROXY_JOBS.get(proxy_key)
            if existing_id and proxy_jobs.get(existing_id, {}).get("status") == "running":
                return {
                    "status": "processing",
                    "job_id": existing_id,
                    "probe": probe,
                }
            if rebuild:
                try:
                    resolved_proxy.unlink(missing_ok=True)
                except OSError:
                    pass
            _trim_jobs_history(proxy_jobs)
            job_id = str(uuid.uuid4())
            proxy_jobs[job_id] = {
                "status": "running",
                "progress": 0,
                "message": "Đang chuẩn bị chuyển mã 720p..." if proxy_quality == "720p" else "Đang chuẩn bị chuyển mã H.264...",
                "stream_url": stream_proxy_url,
                "error": "",
            }
            _ACTIVE_PROXY_JOBS[proxy_key] = job_id

        try:
            duration_sec = float(_get_cached_video_info(full_p).get("duration_sec") or 0.0)
        except Exception:
            duration_sec = 0.0
        if duration_sec <= 0.0:
            duration_sec = float(probe.get("duration_sec") or 0.0)
        is_hdr = bool(probe.get("is_hdr"))

        def run_proxy():
            def cb(pct: int, msg: str) -> None:
                with _JOBS_LOCK:
                    job = proxy_jobs.get(job_id)
                    if job is not None:
                        job["progress"] = max(0, min(100, int(pct)))
                        job["message"] = msg

            try:
                transcode_playback_proxy(
                    full_p,
                    resolved_proxy,
                    is_hdr=is_hdr,
                    duration_sec=duration_sec,
                    progress_cb=cb,
                    quality=proxy_quality,
                    max_cache_bytes=proxy_max_cache_bytes,
                )
                if not full_p.exists():
                    _unlink_captured_proxy(resolved_proxy)
                    with _JOBS_LOCK:
                        job = proxy_jobs.get(job_id)
                        if job is not None:
                            job["status"] = "failed"
                            job["error"] = "File video gốc đã bị xóa."
                            job["message"] = "File video gốc đã bị xóa."
                        if _ACTIVE_PROXY_JOBS.get(proxy_key) == job_id:
                            _ACTIVE_PROXY_JOBS.pop(proxy_key, None)
                    return
                with _JOBS_LOCK:
                    job = proxy_jobs.get(job_id)
                    if job is not None:
                        job["status"] = "finished"
                        job["progress"] = 100
                        job["message"] = "Sẵn sàng phát"
                        job["stream_url"] = stream_proxy_url
                    if _ACTIVE_PROXY_JOBS.get(proxy_key) == job_id:
                        _ACTIVE_PROXY_JOBS.pop(proxy_key, None)
            except Exception as ex:
                with _JOBS_LOCK:
                    job = proxy_jobs.get(job_id)
                    if job is not None:
                        job["status"] = "failed"
                        job["error"] = str(ex)
                        job["message"] = f"Lỗi chuyển mã: {ex}"
                    if _ACTIVE_PROXY_JOBS.get(proxy_key) == job_id:
                        _ACTIVE_PROXY_JOBS.pop(proxy_key, None)

        executor.submit(run_proxy)
        return {
            "status": "processing",
            "job_id": job_id,
            "probe": probe,
        }

    @app.route("/api/prepare_playback", methods=["POST"])
    def prepare_playback():
        payload = _parse_json_object()
        if payload is None:
            return jsonify({"error": "Payload JSON phải là object."}), 400
        video_path = str(payload.get("video_path") or "").strip()
        if not video_path:
            return jsonify({"error": "Thiếu video_path."}), 400
        force = bool(payload.get("force", False))
        rebuild = bool(payload.get("rebuild", False))

        full_p = _resolve_video_path(video_path)
        if not full_p or not full_p.exists() or not full_p.is_file():
            return jsonify({"error": "File video không tồn tại."}), 404

        try:
            result = _schedule_proxy_job(full_p, video_path, force=force, rebuild=rebuild)
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        except OSError as exc:
            return jsonify({"error": f"Không thể truy cập file video: {exc}"}), 404
        return jsonify(result)

    @app.route("/api/prepare_playback_progress")
    def prepare_playback_progress():
        job_id = request.args.get("job_id")
        snapshot = _read_job_snapshot(proxy_jobs, job_id)
        if snapshot is None:
            return jsonify({"status": "not_found"}), 404
        return jsonify(snapshot)

    @app.route("/api/stream_proxy")
    def stream_proxy():
        p = request.args.get("path")
        if not p:
            return "Thiếu path", 400
        full_p = _resolve_video_path(p)
        if not full_p or not full_p.exists() or not full_p.is_file():
            return "File không tồn tại", 404
        try:
            proxy_path = get_proxy_path(full_p, proxy_cache_dir, quality=proxy_quality).resolve()
        except OSError:
            return "File không tồn tại", 404
        if not proxy_path.is_relative_to(proxy_cache_dir.resolve()) or not proxy_path.is_file():
            return "Proxy không tồn tại", 404
        return _stream_file_with_range(proxy_path, cache_control="no-cache")

    @app.route("/api/annotation", methods=["GET", "POST"])
    def handle_annotation():
        if request.method == "GET":
            p = request.args.get("path")
            if not p:
                return jsonify({"error": "Thiếu path"}), 400
            try:
                _, read_candidates = _resolve_annotation_paths(p)
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400
            ann_file = next((cand for cand in read_candidates if cand.exists()), None)
            if ann_file is None:
                return jsonify({"status": "not_found", "annotation": None})
            with open(ann_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            ann_status, active_count, is_confirmed = compute_annotation_status(data)
            return jsonify({
                "status": "ok",
                "annotation": data,
                "annotation_status": ann_status,
                "active_count": active_count,
                "confirmed": is_confirmed,
            })

        payload = _parse_json_object()
        if payload is None:
            return jsonify({"status": "error", "errors": ["Payload JSON phải là object."]}), 400
        video_path = payload.get("video_path")
        if not video_path:
            return jsonify({"error": "Thiếu video_path"}), 400

        try:
            ann_file, _ = _resolve_annotation_paths(str(video_path))
        except ValueError as exc:
            return jsonify({"status": "error", "errors": [str(exc)]}), 400

        video_name = Path(video_path).name
        try:
            fps = float(payload.get("fps", 30.0))
            duration_sec = float(payload.get("duration_sec", 0.0))
            if not math.isfinite(fps) or not math.isfinite(duration_sec):
                raise ValueError("Non-finite float")
        except (ValueError, TypeError):
            return jsonify({"status": "error", "errors": ["fps hoặc duration_sec không hợp lệ (phải là số)"]}), 400
        events = payload.get("events", [])
        if not isinstance(events, list):
            return jsonify({"status": "error", "errors": ["events phải là danh sách"]}), 400

        errors = validate_events(events, duration_sec)
        if errors:
            return jsonify({"status": "error", "errors": errors}), 400

        confirmed = payload.get("confirmed") is True
        data = generate_annotation_json(video_name, fps, duration_sec, events, confirmed=confirmed)
        ann_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_file = ann_file.parent / f"{ann_file.stem}.{threading.get_ident()}.json.tmp"
        with open(tmp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        tmp_file.replace(ann_file)

        ann_status, active_count, is_confirmed = compute_annotation_status(data)
        return jsonify({
            "status": "ok",
            "saved_path": str(ann_file),
            "annotation_status": ann_status,
            "active_count": active_count,
            "confirmed": is_confirmed,
        })

    @app.route("/api/slice", methods=["POST"])
    def trigger_slice():
        payload = _parse_json_object()
        if payload is None:
            return jsonify({"error": "Payload JSON phải là object."}), 400
        video_path = payload.get("video_path")
        if not video_path:
            return jsonify({"error": "Thiếu video_path"}), 400

        events = payload.get("events", [])
        if not isinstance(events, list):
            return jsonify({"status": "error", "errors": ["events phải là danh sách"]}), 400
        slice_b0 = bool(payload.get("slice_b0", False))
        fast_copy = bool(payload.get("fast_copy", False))

        full_p = _resolve_video_path(video_path)
        if not full_p or not full_p.exists():
            return jsonify({"error": "File video không tồn tại"}), 404

        job_id = str(uuid.uuid4())
        with _JOBS_LOCK:
            _trim_jobs_history(slicing_jobs)
            slicing_jobs[job_id] = {
                "status": "running",
                "progress": 0,
                "total": len(events),
                "message": "Đang khởi tạo...",
                "clips": [],
            }

        def run_slice():
            def cb(curr, total, msg):
                with _JOBS_LOCK:
                    slicing_jobs[job_id]["progress"] = int((curr / max(1, total)) * 100)
                    slicing_jobs[job_id]["message"] = msg

            try:
                cuts_dir.mkdir(parents=True, exist_ok=True)
                clips = batch_slice_video(
                    str(full_p),
                    events,
                    str(cuts_dir),
                    slice_b0=slice_b0,
                    fast_copy=fast_copy,
                    progress_callback=cb,
                )
                with _JOBS_LOCK:
                    slicing_jobs[job_id]["status"] = "finished"
                    slicing_jobs[job_id]["progress"] = 100
                    slicing_jobs[job_id]["clips"] = list(clips)
                    slicing_jobs[job_id]["message"] = f"Đã cắt thành công {len(clips)} clips!"
            except Exception as ex:
                with _JOBS_LOCK:
                    slicing_jobs[job_id]["status"] = "failed"
                    slicing_jobs[job_id]["message"] = f"Lỗi: {str(ex)}"

        executor.submit(run_slice)
        return jsonify({"status": "started", "job_id": job_id})

    @app.route("/api/slice_progress")
    def slice_progress():
        job_id = request.args.get("job_id")
        snapshot = _read_job_snapshot(slicing_jobs, job_id)
        if snapshot is None:
            return jsonify({"status": "not_found"}), 404
        return jsonify(snapshot)

    # =========================================================================
    # REMOTE SYNC ENDPOINTS (KTTC_FC WEB LABELING HUB)
    # =========================================================================

    @app.route("/api/remote/config", methods=["GET", "POST"])
    def remote_config_route():
        if request.method == "GET":
            masked = get_masked_config(remote_config_path)
            masked["server_mode"] = server_mode
            masked["proxy_quality"] = proxy_quality
            return jsonify(masked)
        payload = _parse_json_object()
        if payload is None:
            return jsonify({"error": "Payload JSON phải là object."}), 400
        if server_mode:
            if "server_url" in payload or ("api_key" in payload and str(payload.get("api_key") or "").strip() not in ("", "__KEEP__")):
                return jsonify({"error": "Chế độ Server Web không cho phép thay đổi Server URL hoặc API Key từ trình duyệt."}), 403
            masked = get_masked_config(remote_config_path)
            masked["server_mode"] = server_mode
            masked["proxy_quality"] = proxy_quality
            return jsonify({"status": "ok", "config": masked})
        save_remote_config(payload, remote_config_path)
        masked = get_masked_config(remote_config_path)
        masked["server_mode"] = server_mode
        masked["proxy_quality"] = proxy_quality
        return jsonify({"status": "ok", "config": masked})

    @app.route("/api/remote/annotators")
    def remote_annotators_route():
        try:
            client = _build_remote_client()
            rows = client.fetch_annotators()
            return jsonify({"annotators": rows})
        except Exception as exc:
            return jsonify({"error": str(exc), "annotators": []}), 400

    @app.route("/api/remote/annotator_folder", methods=["POST"])
    def remote_annotator_folder_route():
        payload = _parse_json_object()
        if payload is None:
            return jsonify({"error": "Payload JSON phải là object."}), 400
        annotator_id = str(payload.get("annotator_id") or "").strip()
        if not annotator_id:
            return jsonify({"error": "Thiếu annotator_id."}), 400
        display_name = str(payload.get("display_name") or "").strip()

        slug = safe_annotator_slug(display_name or annotator_id)
        queue_root = remote_queue_dir.resolve()
        target_dir = (queue_root / slug).resolve()
        if target_dir == queue_root or not target_dir.is_relative_to(queue_root):
            return jsonify({"error": "Thư mục người gán nhãn không hợp lệ."}), 400
        target_dir.mkdir(parents=True, exist_ok=True)
        if not server_mode:
            save_remote_config({"selected_annotator_id": annotator_id}, remote_config_path)
        return jsonify({"ok": True, "folder": _to_rel_folder(target_dir), "slug": slug})

    @app.route("/api/remote/pull", methods=["POST"])
    def remote_pull_route():
        payload = _parse_json_object()
        if payload is None:
            return jsonify({"error": "Payload JSON phải là object."}), 400
        annotator_id = str(payload.get("annotator_id") or "").strip()
        if not annotator_id:
            return jsonify({"error": "Vui lòng chọn tên người gán nhãn."}), 400
        display_name = str(payload.get("display_name") or "").strip()

        queue_root = remote_queue_dir.resolve()
        manifest = load_manifest(remote_manifest_path)
        candidate_target_dirs = set()
        if display_name:
            cand = (queue_root / safe_annotator_slug(display_name)).resolve()
            if cand != queue_root and cand.is_relative_to(queue_root):
                candidate_target_dirs.add(cand)
        else:
            cand = (queue_root / safe_annotator_slug(annotator_id)).resolve()
            if cand != queue_root and cand.is_relative_to(queue_root):
                candidate_target_dirs.add(cand)
        for existing in manifest.get("clips", {}).values():
            if isinstance(existing, dict) and str(existing.get("annotator_id") or "").strip() == annotator_id:
                known_slug = str(existing.get("annotator_slug") or existing.get("annotator_name") or "").strip()
                if known_slug:
                    cand = (queue_root / safe_annotator_slug(known_slug)).resolve()
                    if cand != queue_root and cand.is_relative_to(queue_root):
                        candidate_target_dirs.add(cand)

        local_clip_ids: List[str] = []
        for cid, entry in manifest.get("clips", {}).items():
            if not isinstance(entry, dict) or entry.get("sync_status") in ("rejected_owner", "reported_broken"):
                continue
            clip_id = str(entry.get("clip_id") or cid or "").strip()
            if not clip_id:
                continue
            local_p = _resolve_entry_video(entry)
            if local_p is None or not local_p.exists() or not local_p.is_file() or local_p.name.endswith(".part"):
                continue
            entry_ann = str(entry.get("annotator_id") or "").strip()
            resolved_local = local_p.resolve()
            under_target = any(resolved_local.is_relative_to(d) for d in candidate_target_dirs)
            if entry_ann == annotator_id or (under_target and entry_ann in ("", annotator_id)):
                local_clip_ids.append(clip_id)

        try:
            client = _build_remote_client()
            pull_res = client.pull_batch(annotator_id, local_clip_ids=local_clip_ids)
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400

        revoked_clips = pull_res.get("revokedClips") or []
        if revoked_clips:
            def _mark_revoked(m: Dict) -> None:
                clips_map = m.setdefault("clips", {})
                for rc in revoked_clips:
                    if isinstance(rc, dict):
                        rc_id = str(rc.get("id") or rc.get("clipId") or rc.get("clip_id") or "").strip()
                        rc_status = str(rc.get("status") or "").strip().upper()
                        assigned_name = str(rc.get("assignedAnnotatorName") or "").strip()
                        broken_reason = str(rc.get("brokenReason") or "").strip()
                    else:
                        rc_id = str(rc or "").strip()
                        rc_status = ""
                        assigned_name = ""
                        broken_reason = ""
                    if rc_id:
                        for _, entry in _matching_manifest_entries(
                            clips_map, rc_id, annotator_id=annotator_id
                        ):
                            if rc_status == "BROKEN":
                                entry["sync_status"] = "reported_broken"
                                entry["broken_reason"] = broken_reason
                                entry["owner_error"] = "Video đã được đánh dấu báo lỗi trên Web."
                            else:
                                entry["sync_status"] = "rejected_owner"
                                entry["owner_error"] = (
                                    f"Video đã thuộc người khác ({assigned_name})"
                                    if assigned_name
                                    else "Video đã bị thu hồi khỏi danh sách của bạn."
                                )

            _mutate_manifest(_mark_revoked)

        annotator = pull_res.get("annotator", {})
        slug = safe_annotator_slug(annotator.get("displayName") or annotator_id)
        target_dir = (queue_root / slug).resolve()
        if target_dir == queue_root or not target_dir.is_relative_to(queue_root):
            return jsonify({"error": "Thư mục người gán nhãn không hợp lệ."}), 400
        target_dir.mkdir(parents=True, exist_ok=True)
        rel_folder = _to_rel_folder(target_dir)

        clips = pull_res.get("clips", [])
        total_bytes_expected = sum(max(0, int(c.get("fileSizeBytes") or 0)) for c in clips)
        job_id = str(uuid.uuid4())
        with _JOBS_LOCK:
            _trim_jobs_history(pull_jobs)
            pull_jobs[job_id] = {
                "status": "finished" if len(clips) == 0 else "running",
                "progress": 100 if len(clips) == 0 else 0,
                "total": len(clips),
                "completed": 0,
                "downloaded_bytes": 0,
                "total_bytes": total_bytes_expected,
                "current_files": [],
                "revoked_count": len(revoked_clips),
                "folder": rel_folder,
                "quota_full": bool(pull_res.get("quotaFull")),
                "newly_assigned": int(pull_res.get("newlyAssignedCount", 0)),
                "active_count": int(pull_res.get("activeCount", len(clips))),
                "max_concurrent": int(annotator.get("maxConcurrent", 5)),
                "message": (
                    (
                        f"Không có video mới; đã thu hồi {len(revoked_clips)} video."
                        if revoked_clips
                        else "Hàng đợi trên Web đang trống hoặc không có video chưa gán."
                    )
                    if len(clips) == 0
                    else f"Đang tải 0/{len(clips)} video..."
                ),
                "errors": [],
            }

        if len(clips) == 0:
            return jsonify({"status": "started", "job_id": job_id, "folder": rel_folder})

        def run_pull():
            progress_lock = threading.Lock()
            completed = 0
            errors: List[str] = []
            downloaded_entries: Dict[str, Dict] = {}
            clip_progress: Dict[str, Tuple[int, int]] = {
                str(c.get("id") or c.get("fileName")): (0, max(0, int(c.get("fileSizeBytes") or 0)))
                for c in clips
            }
            active_files: Dict[str, str] = {}

            def _sync_job_progress() -> None:
                with progress_lock:
                    comp_snap = completed
                    dl_bytes = sum(max(0, w) for w, _ in clip_progress.values())
                    tot_bytes = max(
                        total_bytes_expected,
                        sum(max(w, t) for w, t in clip_progress.values()),
                    )
                    cur_files = list(active_files.values())
                if tot_bytes > 0:
                    pct = min(100, int((dl_bytes / tot_bytes) * 100))
                else:
                    pct = min(100, int((comp_snap / max(1, len(clips))) * 100))
                msg = (
                    f"Đang tải {comp_snap}/{len(clips)} video ({', '.join(cur_files[:2])})..."
                    if cur_files
                    else f"Đang tải {comp_snap}/{len(clips)} video..."
                )
                with _JOBS_LOCK:
                    pull_jobs[job_id]["downloaded_bytes"] = dl_bytes
                    pull_jobs[job_id]["total_bytes"] = tot_bytes
                    pull_jobs[job_id]["progress"] = pct
                    pull_jobs[job_id]["completed"] = comp_snap
                    pull_jobs[job_id]["current_files"] = cur_files
                    pull_jobs[job_id]["message"] = msg

            def download_one(clip):
                safe_name = Path(str(clip.get("fileName") or "")).name
                if not safe_name or safe_name in (".", ".."):
                    raise RuntimeError(f"Đường dẫn file không hợp lệ: {clip.get('fileName')}")
                cat_id = str(clip.get("categoryId") or "").strip()
                cat_name = str(clip.get("categoryName") or "").strip()
                cat_slug = (
                    safe_annotator_slug(cat_name, default="uncategorized")
                    if cat_name
                    else "uncategorized"
                )
                dest_dir = (target_dir / cat_slug).resolve()
                if dest_dir == target_dir or not dest_dir.is_relative_to(target_dir):
                    raise RuntimeError(f"Thư mục danh mục không hợp lệ: {cat_name}")
                dest_file = (dest_dir / safe_name).resolve()
                if dest_file.parent != dest_dir or not _is_safe_remote_queue_file(dest_file):
                    raise RuntimeError(f"Đường dẫn file không hợp lệ: {clip.get('fileName')}")

                cid_key = str(clip.get("id") or clip.get("fileName"))

                def on_progress(written: int, total: int) -> None:
                    with progress_lock:
                        prev_w, prev_t = clip_progress.get(cid_key, (0, 0))
                        new_w = max(0, int(written))
                        new_t = max(prev_t, int(total or 0), new_w)
                        clip_progress[cid_key] = (new_w, new_t)
                    _sync_job_progress()

                with progress_lock:
                    active_files[cid_key] = safe_name
                _sync_job_progress()
                try:
                    written_bytes = client.download_clip(clip, dest_file, progress_cb=on_progress)
                    with progress_lock:
                        prev_w, prev_t = clip_progress.get(cid_key, (0, 0))
                        final_w = max(prev_w, int(written_bytes or 0))
                        clip_progress[cid_key] = (final_w, max(prev_t, final_w))
                finally:
                    with progress_lock:
                        active_files.pop(cid_key, None)

                # Pre-populate existing annotation only after clip download succeeds
                if clip.get("hasLabel") and clip.get("annotationJson"):
                    cat_ann_dir = (ann_dir / slug / cat_slug).resolve()
                    if not cat_ann_dir.is_relative_to(ann_dir.resolve()):
                        raise RuntimeError(f"Thư mục nhãn không hợp lệ: {cat_slug}")
                    cat_ann_dir.mkdir(parents=True, exist_ok=True)
                    ann_target = cat_ann_dir / f"{dest_file.stem}.json"
                    if not ann_target.exists():
                        tmp_ann = cat_ann_dir / f"{dest_file.stem}.{threading.get_ident()}.json.tmp"
                        with open(tmp_ann, "w", encoding="utf-8") as f:
                            json.dump(clip["annotationJson"], f, indent=2, ensure_ascii=False)
                        tmp_ann.replace(ann_target)

                try:
                    rel_path = str(dest_file.relative_to(config.BASE_DIR)).replace("\\", "/")
                except ValueError:
                    rel_path = str(dest_file).replace("\\", "/")

                return clip["id"], {
                    "clip_id": clip["id"],
                    "file_name": dest_file.name,
                    "rel_path": rel_path,
                    "abs_path": str(dest_file).replace("\\", "/"),
                    "annotator_id": annotator.get("id", annotator_id),
                    "annotator_name": annotator.get("displayName", ""),
                    "annotator_slug": slug,
                    "category_id": cat_id,
                    "category_name": cat_name,
                    "category_slug": cat_slug,
                    "sync_status": "pulled",
                    "pulled_at": clip.get("pulledAt"),
                }

            with ThreadPoolExecutor(max_workers=3) as dl_pool:
                future_map = {dl_pool.submit(download_one, c): c for c in clips}
                for fut in as_completed(future_map):
                    c = future_map[fut]
                    try:
                        cid, entry = fut.result()
                        downloaded_entries[cid] = entry
                        with progress_lock:
                            completed += 1
                    except Exception as ex:
                        errors.append(f"{c.get('fileName')}: {ex}")
                    _sync_job_progress()

            if downloaded_entries:
                def _merge_pulled(manifest: Dict) -> None:
                    clips_map = manifest.setdefault("clips", {})
                    for cid, entry in downloaded_entries.items():
                        storage_key = _resolve_manifest_storage_key(
                            clips_map, cid, str(entry.get("annotator_id") or "")
                        )
                        clips_map[storage_key] = entry

                _mutate_manifest(_merge_pulled)

                # Pre-transcode lightweight 720p H.264 proxies in the background on server mode
                if server_mode and proxy_quality != "original":
                    for entry in downloaded_entries.values():
                        try:
                            local_p = _resolve_entry_video(entry)
                            if local_p and local_p.is_file():
                                _schedule_proxy_job(local_p, str(entry.get("rel_path") or local_p))
                        except Exception:
                            pass

            with _JOBS_LOCK:
                pull_jobs[job_id]["errors"] = list(errors)
                pull_jobs[job_id]["current_files"] = []
                if errors and completed == 0:
                    pull_jobs[job_id]["status"] = "failed"
                    pull_jobs[job_id]["message"] = errors[0]
                else:
                    pull_jobs[job_id]["status"] = "finished"
                    pull_jobs[job_id]["progress"] = 100
                    pull_jobs[job_id]["message"] = (
                        f"Đã đồng bộ {completed}/{len(clips)} video!"
                        + (f" ({len(errors)} lỗi)" if errors else "")
                    )

        executor.submit(run_pull)
        return jsonify({"status": "started", "job_id": job_id, "folder": rel_folder})

    @app.route("/api/remote/pull_progress")
    def remote_pull_progress():
        job_id = request.args.get("job_id")
        snapshot = _read_job_snapshot(pull_jobs, job_id)
        if snapshot is None:
            return jsonify({"status": "not_found"}), 404
        return jsonify(snapshot)

    @app.route("/api/remote/upload", methods=["POST"])
    def remote_upload_route():
        payload = _parse_json_object()
        if payload is None:
            return jsonify({"error": "Payload JSON phải là object."}), 400
        clip_id = str(payload.get("clip_id") or "").strip()
        annotator_id = str(payload.get("annotator_id") or "").strip()
        video_path = str(payload.get("video_path") or "").strip()
        confirm_incomplete = bool(payload.get("confirm_incomplete", False))
        cleanup_local = bool(payload.get("cleanup_local", False))

        if not clip_id or not annotator_id or not video_path:
            return jsonify({"error": "Thiếu clip_id, annotator_id hoặc video_path."}), 400

        annotation_data, gate, load_err = _load_and_validate_annotation(video_path, confirm_incomplete)
        if load_err is not None:
            return jsonify({"error": load_err["message"]}), load_err["code"]
        assert annotation_data is not None and gate is not None

        if not gate["ok"]:
            if gate.get("needs_confirmation"):
                return jsonify(gate), 200
            return jsonify({"error": gate["errors"][0], "errors": gate["errors"]}), 400

        local_video = _resolve_video_path(video_path)
        allow_cleanup = bool(cleanup_local and local_video and _is_safe_remote_queue_file(local_video))
        proxy_to_remove = _capture_proxy_path(local_video) if allow_cleanup else None

        try:
            client = _build_remote_client()
            res = client.upload_label(
                clip_id,
                annotator_id,
                annotation_data,
                cleanup_local=allow_cleanup,
                local_video_path=local_video,
            )
            actually_cleaned = bool(allow_cleanup and local_video and not local_video.exists())
            if actually_cleaned:
                _unlink_captured_proxy(proxy_to_remove)
                _cleanup_empty_category_dir(local_video)
        except HttpSyncError as exc:
            if exc.status_code == 409:
                err_msg = str(exc)
                _update_manifest_sync_states(
                    rejected_targets=[(clip_id, annotator_id, video_path, err_msg)]
                )
                return jsonify({"error": err_msg, "rejected_owner": True}), 409
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400

        _update_manifest_sync_states(uploaded_targets=[(clip_id, annotator_id, video_path)])
        return jsonify({"ok": True, "cleaned_local": actually_cleaned, "clip": res.get("clip")})

    @app.route("/api/remote/upload_batch", methods=["POST"])
    def remote_upload_batch_route():
        payload = _parse_json_object()
        if payload is None:
            return jsonify({"error": "Payload JSON phải là object."}), 400
        annotator_id = str(payload.get("annotator_id") or "").strip()
        items = payload.get("items") or []
        cleanup_local = bool(payload.get("cleanup_local", False))
        confirm_incomplete = bool(payload.get("confirm_incomplete", False))

        if not isinstance(items, list) or len(items) == 0:
            return jsonify({"error": "Thiếu danh sách video upload."}), 400

        try:
            client = _build_remote_client()
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400

        manifest_snapshot = load_manifest(remote_manifest_path)
        results = []
        uploaded_targets: List[Tuple[str, Optional[str], Optional[str]]] = []
        rejected_targets: List[Tuple[str, Optional[str], Optional[str], str]] = []
        for it in items:
            if not isinstance(it, dict):
                results.append({"clip_id": "", "status": "error", "message": "Mục upload không hợp lệ."})
                continue
            cid = str(it.get("clip_id") or "").strip()
            vpath = str(it.get("video_path") or "").strip()
            item_annotator_id = str(it.get("annotator_id") or annotator_id).strip()
            if not cid or not vpath or not item_annotator_id:
                results.append({"clip_id": cid, "status": "error", "message": "Thiếu clip_id, video_path hoặc annotator_id."})
                continue

            ann_data, gate, load_err = _load_and_validate_annotation(
                vpath, confirm_incomplete, manifest=manifest_snapshot
            )
            if load_err is not None:
                msg = "Chưa có file JSON" if load_err["status"] == "skipped" else load_err["message"]
                results.append({"clip_id": cid, "status": load_err["status"], "message": msg})
                continue
            assert ann_data is not None and gate is not None

            if not gate["ok"]:
                results.append({
                    "clip_id": cid,
                    "status": "needs_confirmation" if gate.get("needs_confirmation") else "error",
                    "message": gate.get("message") or gate["errors"][0],
                })
                continue

            local_video = _resolve_video_path(vpath)
            allow_cleanup = bool(cleanup_local and local_video and _is_safe_remote_queue_file(local_video))
            proxy_to_remove = _capture_proxy_path(local_video) if allow_cleanup else None
            try:
                client.upload_label(cid, item_annotator_id, ann_data, cleanup_local=allow_cleanup, local_video_path=local_video)
                actually_cleaned = bool(allow_cleanup and local_video and not local_video.exists())
                if actually_cleaned:
                    _unlink_captured_proxy(proxy_to_remove)
                    _cleanup_empty_category_dir(local_video)
                uploaded_targets.append((cid, item_annotator_id, vpath))
                results.append({
                    "clip_id": cid,
                    "video_path": vpath,
                    "status": "uploaded",
                    "cleaned_local": actually_cleaned,
                })
            except HttpSyncError as exc:
                if exc.status_code == 409:
                    err_msg = str(exc)
                    rejected_targets.append((cid, item_annotator_id, vpath, err_msg))
                    results.append({
                        "clip_id": cid,
                        "video_path": vpath,
                        "status": "rejected_owner",
                        "message": err_msg,
                    })
                else:
                    results.append({"clip_id": cid, "status": "error", "message": str(exc)})
            except Exception as exc:
                results.append({"clip_id": cid, "status": "error", "message": str(exc)})

        _update_manifest_sync_states(
            uploaded_targets=uploaded_targets, rejected_targets=rejected_targets
        )

        return jsonify({"results": results})

    @app.route("/api/remote/cleanup_local", methods=["POST"])
    def remote_cleanup_local_route():
        payload = _parse_json_object()
        if payload is None:
            return jsonify({"error": "Payload JSON phải là object."}), 400
        clip_id = str(payload.get("clip_id") or "").strip()
        video_path = str(payload.get("video_path") or "").strip()
        annotator_id = str(payload.get("annotator_id") or "").strip()
        if not clip_id and not video_path:
            return jsonify({"error": "Thiếu clip_id hoặc video_path."}), 400

        manifest = load_manifest(remote_manifest_path)
        clips_map = manifest.get("clips", {}) if isinstance(manifest, dict) else {}
        local_video: Optional[Path] = _resolve_video_path(video_path) if video_path else None
        matches: List[Tuple[str, Dict]] = []
        if clip_id:
            matches = _matching_manifest_entries(
                clips_map,
                clip_id,
                annotator_id=annotator_id or None,
                video_path=video_path or None,
            )
            if not video_path and matches:
                local_video = _resolve_entry_video(matches[0][1])
        elif video_path:
            matched_item = _find_manifest_item(video_path, local_video, manifest)
            if matched_item:
                matches = [matched_item]

        deleted = False
        if local_video and _is_safe_remote_queue_file(local_video) and local_video.exists():
            try:
                remove_proxy_for_video(local_video, proxy_cache_dir)
                local_video.unlink()
                deleted = True
                _cleanup_empty_category_dir(local_video)
            except OSError as exc:
                return jsonify({"error": f"Không thể xóa file video local: {exc}"}), 400

        if clip_id or matches:
            matched_keys = [k for k, _ in matches]

            def _remove_cleaned(m: Dict) -> None:
                cmap = m.get("clips", {})
                if clip_id:
                    for k, _ in _matching_manifest_entries(
                        cmap,
                        clip_id,
                        annotator_id=annotator_id or None,
                        video_path=video_path or None,
                    ):
                        cmap.pop(k, None)
                else:
                    for k in matched_keys:
                        cmap.pop(k, None)

            _mutate_manifest(_remove_cleaned)

        return jsonify({"ok": True, "deleted": deleted})

    @app.route("/api/remote/release", methods=["POST"])
    def remote_release_route():
        payload = _parse_json_object()
        if payload is None:
            return jsonify({"error": "Payload JSON phải là object."}), 400
        clip_id = str(payload.get("clip_id") or "").strip()
        annotator_id = str(payload.get("annotator_id") or "").strip()
        video_path = str(payload.get("video_path") or "").strip()
        if not clip_id or not annotator_id:
            return jsonify({"error": "Thiếu clip_id hoặc annotator_id."}), 400

        try:
            client = _build_remote_client()
            res = client.release_clip(clip_id, annotator_id)
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400

        local_video = _resolve_video_path(video_path) if video_path else None
        if local_video and _is_safe_remote_queue_file(local_video) and local_video.exists():
            try:
                remove_proxy_for_video(local_video, proxy_cache_dir)
                local_video.unlink()
                _cleanup_empty_category_dir(local_video)
            except OSError:
                pass

        def _remove_released(manifest: Dict) -> None:
            clips_map = manifest.get("clips", {})
            for k, _ in _matching_manifest_entries(
                clips_map,
                clip_id,
                annotator_id=annotator_id,
                video_path=video_path or None,
            ):
                clips_map.pop(k, None)

        _mutate_manifest(_remove_released)
        return jsonify({"ok": True, "clip": res.get("clip")})

    @app.route("/api/remote/report_broken", methods=["POST"])
    def remote_report_broken_route():
        payload = _parse_json_object()
        if payload is None:
            return jsonify({"error": "Payload JSON phải là object."}), 400
        clip_id = str(payload.get("clip_id") or "").strip()
        annotator_id = str(payload.get("annotator_id") or "").strip()
        video_path = str(payload.get("video_path") or "").strip()
        reason = str(payload.get("reason") or "").strip()
        note = str(payload.get("note") or "").strip()[:1000]
        cleanup_local = bool(payload.get("cleanup_local", False))

        if not clip_id or not annotator_id or not video_path:
            return jsonify({"error": "Thiếu clip_id, annotator_id hoặc video_path."}), 400
        if reason not in BROKEN_REASONS:
            return jsonify({"error": f"Lý do báo lỗi không hợp lệ: {reason}"}), 400

        local_video = _resolve_video_path(video_path)
        allow_cleanup = bool(cleanup_local and local_video and _is_safe_remote_queue_file(local_video))
        proxy_to_remove = _capture_proxy_path(local_video) if allow_cleanup else None

        try:
            client = _build_remote_client()
            res = client.report_broken_clip(
                clip_id,
                annotator_id,
                reason,
                note=note,
                cleanup_local=allow_cleanup,
                local_video_path=local_video,
            )
        except HttpSyncError as exc:
            if exc.status_code == 409:
                err_msg = str(exc)
                code = exc.error_code
                if code == "CLIP_ALREADY_LABELED":
                    return jsonify({
                        "error": err_msg,
                        "error_code": code,
                        "rejected_owner": False,
                    }), 409
                if code == "CLIP_ALREADY_BROKEN":
                    return jsonify({
                        "error": err_msg,
                        "error_code": code,
                        "already_broken": True,
                        "rejected_owner": False,
                    }), 409
                _update_manifest_sync_states(
                    rejected_targets=[(clip_id, annotator_id, video_path, err_msg)]
                )
                return jsonify({
                    "error": err_msg,
                    "error_code": code,
                    "rejected_owner": True,
                }), 409
            return jsonify({"error": str(exc)}), 400
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400

        actually_cleaned = bool(allow_cleanup and local_video and not local_video.exists())
        if actually_cleaned:
            _unlink_captured_proxy(proxy_to_remove)
            _cleanup_empty_category_dir(local_video)

            def _remove_broken(manifest: Dict) -> None:
                clips_map = manifest.get("clips", {})
                for k, _ in _matching_manifest_entries(
                    clips_map,
                    clip_id,
                    annotator_id=annotator_id,
                    video_path=video_path,
                ):
                    clips_map.pop(k, None)

            _mutate_manifest(_remove_broken)
        else:
            def _mark_broken(manifest: Dict) -> None:
                clips_map = manifest.get("clips", {})
                for _, entry in _matching_manifest_entries(
                    clips_map,
                    clip_id,
                    annotator_id=annotator_id,
                    video_path=video_path,
                ):
                    entry["sync_status"] = "reported_broken"
                    entry["broken_reason"] = reason
                    entry["broken_note"] = note

            _mutate_manifest(_mark_broken)

        return jsonify({"ok": True, "cleaned_local": actually_cleaned, "clip": res.get("clip")})

    return app


if __name__ == "__main__":
    app = create_app()
    app.run(host="0.0.0.0", port=config.DEFAULT_PORT, debug=True)

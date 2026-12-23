import hashlib
import os
import re
import struct
import subprocess
import threading
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from tools.video_labeler.slicer import get_ffmpeg_path

_ZSCALE_LOCK = threading.Lock()
_ZSCALE_CACHE: Dict[str, bool] = {}

_DST_LOCKS_GUARD = threading.Lock()
_DST_LOCKS: Dict[str, threading.Lock] = {}
_TRANSCODE_SEMAPHORE = threading.Semaphore(max(1, int(os.environ.get("LABELER_MAX_TRANSCODES", "2"))))

_HDR_TRANSFERS = ("arib-std-b67", "smpte2084")
_KNOWN_TRANSFERS = {
    "arib-std-b67",
    "smpte2084",
    "bt709",
    "bt470m",
    "bt470bg",
    "smpte170m",
    "smpte240m",
    "linear",
    "iec61966-2-1",
    "bt2020-10",
    "bt2020-12",
}
_SDR_VF = "scale=trunc(iw/2)*2:trunc(ih/2)*2,format=yuv420p"
_HDR_ZSCALE_VF = (
    "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
    "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,"
    "format=yuv420p,scale=trunc(iw/2)*2:trunc(ih/2)*2"
)
_720P_SCALE_EXPR = (
    "scale='if(gte(iw,ih),min(1280,iw),min(720,iw))':"
    "'if(gte(iw,ih),min(720,ih),min(1280,ih))':force_original_aspect_ratio=decrease,"
    "scale=trunc(iw/2)*2:trunc(ih/2)*2"
)
_720P_SDR_VF = f"{_720P_SCALE_EXPR},format=yuv420p"
_720P_HDR_ZSCALE_VF = (
    "zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
    "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,"
    f"format=yuv420p,{_720P_SCALE_EXPR}"
)
_NO_WINDOW_FLAG = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_MAX_MP4_BOX_WALK = 4096
_STDERR_TAIL_LIMIT = 4096


def _get_dst_lock(dst: Path) -> threading.Lock:
    key = str(dst.resolve())
    with _DST_LOCKS_GUARD:
        lock = _DST_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _DST_LOCKS[key] = lock
        return lock


def detect_moov_position(video_path: Path) -> str:
    """Walk top-level MP4 boxes via seek to report 'faststart', 'tail', or 'unknown'."""
    path = Path(video_path)
    try:
        with open(path, "rb") as f:
            file_size = os.fstat(f.fileno()).st_size
            offset = 0
            seen_mdat = False
            for _ in range(_MAX_MP4_BOX_WALK):
                if offset + 8 > file_size:
                    break
                f.seek(offset)
                header = f.read(8)
                if len(header) < 8:
                    break
                size32, box_type_raw = struct.unpack(">I4s", header)
                box_type = box_type_raw.decode("latin1", errors="ignore")

                if size32 == 1:
                    if offset + 16 > file_size:
                        return "unknown"
                    large_raw = f.read(8)
                    if len(large_raw) < 8:
                        return "unknown"
                    (box_size,) = struct.unpack(">Q", large_raw)
                    if box_size < 16:
                        return "unknown"
                elif size32 == 0:
                    box_size = file_size - offset
                else:
                    if size32 < 8:
                        return "unknown"
                    box_size = size32

                if box_type == "moov":
                    return "tail" if seen_mdat else "faststart"
                if box_type == "mdat":
                    seen_mdat = True

                next_offset = offset + box_size
                if next_offset <= offset or next_offset > file_size:
                    break
                offset = next_offset
    except OSError:
        return "unknown"
    return "unknown"


def _split_top_level_commas(text: str) -> List[str]:
    parts: List[str] = []
    buf: List[str] = []
    depth = 0
    for ch in text:
        if ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf).strip())
    return parts


def _extract_video_stream_fields(stderr_text: str) -> Dict:
    codec_name = ""
    codec_tag = ""
    profile = ""
    pix_fmt = ""
    color_transfer = ""
    width = 0
    height = 0

    video_lines = re.findall(r"Stream\s+#\d+:\d+[^\r\n]*?\bVideo:\s*([^\r\n]+)", stderr_text or "")
    chosen = ""
    for line in video_lines:
        if "(attached pic)" not in line.lower():
            chosen = line
            break
    if not chosen and video_lines:
        chosen = video_lines[0]
    if not chosen:
        return {
            "codec_name": codec_name,
            "codec_tag": codec_tag,
            "profile": profile,
            "pix_fmt": pix_fmt,
            "color_transfer": color_transfer,
            "width": width,
            "height": height,
        }

    parts = _split_top_level_commas(chosen)
    if parts:
        head = parts[0]
        m_codec = re.match(r"^\s*([A-Za-z0-9_.-]+)", head)
        if m_codec:
            codec_name = m_codec.group(1).lower()
        for grp in re.findall(r"\(([^)]*)\)", head):
            g = grp.strip()
            if re.match(r"^[A-Za-z0-9_.+-]+\s*/\s*0x[0-9a-fA-F]+$", g):
                codec_tag = g.split("/", 1)[0].strip()
            elif not profile:
                profile = g

    if len(parts) >= 2:
        pix_part = parts[1]
        m_pix = re.match(r"^\s*([A-Za-z0-9_]+)", pix_part)
        if m_pix:
            pix_fmt = m_pix.group(1).lower()
        for grp in re.findall(r"\(([^)]*)\)", pix_part):
            for tok in grp.split(","):
                t = tok.strip().lower()
                if "/" in t:
                    slashes = [s.strip() for s in t.split("/")]
                    if len(slashes) >= 3 and slashes[2] in _KNOWN_TRANSFERS:
                        color_transfer = slashes[2]
                        break
                    for s in slashes:
                        if s in _HDR_TRANSFERS:
                            color_transfer = s
                            break
                elif t in _KNOWN_TRANSFERS and not color_transfer:
                    color_transfer = t
            if color_transfer in _HDR_TRANSFERS:
                break

    for part in parts[2:]:
        m_res = re.search(r"\b(\d{2,5})x(\d{2,5})\b", part)
        if m_res:
            width = int(m_res.group(1))
            height = int(m_res.group(2))
            break

    return {
        "codec_name": codec_name,
        "codec_tag": codec_tag,
        "profile": profile,
        "pix_fmt": pix_fmt,
        "color_transfer": color_transfer,
        "width": width,
        "height": height,
    }


def _extract_duration_sec(stderr_text: str) -> float:
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", stderr_text or "")
    if not m:
        return 0.0
    hours = int(m.group(1))
    minutes = int(m.group(2))
    seconds = float(m.group(3))
    return round(max(0.0, hours * 3600.0 + minutes * 60.0 + seconds), 3)


def probe_video_codec(video_path: Path, quality: str = "original") -> Dict:
    """Inspect video codec/color/moov metadata using ffmpeg stderr (no ffprobe)."""
    path = Path(video_path)
    moov_position = detect_moov_position(path)
    stderr_text = ""
    try:
        ffmpeg_exe = get_ffmpeg_path()
        proc = subprocess.run(
            [ffmpeg_exe, "-hide_banner", "-i", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=_NO_WINDOW_FLAG,
        )
        stderr_text = proc.stderr or ""
    except Exception:
        stderr_text = ""

    fields = _extract_video_stream_fields(stderr_text)
    codec_name = fields["codec_name"]
    profile = fields["profile"]
    pix_fmt = fields["pix_fmt"]
    color_transfer = fields["color_transfer"]

    reasons: List[str] = []
    if quality != "direct":
        if codec_name and codec_name != "h264":
            reasons.append(f"codec:{codec_name}")
        if pix_fmt and pix_fmt not in ("yuv420p", "yuvj420p"):
            reasons.append(f"pix_fmt:{pix_fmt}")
        if profile and any(tok in profile for tok in ("10", "4:2:2", "4:4:4")):
            reasons.append(f"profile:{profile}")
        if color_transfer in _HDR_TRANSFERS:
            reasons.append(f"color_transfer:{color_transfer}")
        if quality == "720p":
            reasons.append("quality:720p")

    needs_proxy = bool(reasons)
    is_hdr = color_transfer in _HDR_TRANSFERS
    duration_sec = _extract_duration_sec(stderr_text)

    return {
        "needs_proxy": needs_proxy,
        "is_hdr": is_hdr,
        "quality": quality,
        "reasons": reasons,
        "codec_name": codec_name,
        "codec_tag": fields["codec_tag"],
        "profile": profile,
        "pix_fmt": pix_fmt,
        "color_transfer": color_transfer,
        "width": fields["width"],
        "height": fields["height"],
        "duration_sec": duration_sec,
        "moov_position": moov_position,
    }


def get_proxy_path(video_path: Path, cache_dir: Path, quality: str = "original") -> Path:
    """Compute deterministic cache filename keyed by (resolved path, size, mtime_ns[, quality])."""
    path = Path(video_path)
    st = path.stat()
    if quality and quality not in ("original", "direct"):
        raw = f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}|{quality}".encode("utf-8")
    else:
        raw = f"{path.resolve()}|{st.st_size}|{st.st_mtime_ns}".encode("utf-8")
    key = hashlib.sha256(raw).hexdigest()[:16]
    return Path(cache_dir) / f"{key}.mp4"


def remove_proxy_for_video(video_path: Path, cache_dir: Path) -> None:
    """Best-effort unlink of cached playback proxies (original & 720p) for a video file."""
    for q in ("original", "720p"):
        try:
            proxy_path = get_proxy_path(video_path, cache_dir, quality=q)
            proxy_path.unlink(missing_ok=True)
        except OSError:
            pass


def prune_proxy_cache(cache_dir: Path, max_bytes: int = 512 * 1024 * 1024) -> None:
    """Evict oldest-mtime .mp4 proxies (ignoring .part.mp4 temp files) down to max_bytes."""
    root = Path(cache_dir)
    if not root.exists():
        return

    entries: List[Tuple[int, str, int, Path]] = []
    total_bytes = 0
    try:
        for item in root.iterdir():
            name = item.name
            if not name.endswith(".mp4") or name.endswith(".part.mp4"):
                continue
            try:
                if not item.is_file():
                    continue
                st = item.stat()
                entries.append((st.st_mtime_ns, name, st.st_size, item))
                total_bytes += st.st_size
            except OSError:
                continue
    except OSError:
        return

    if total_bytes <= max_bytes:
        return

    entries.sort(key=lambda x: (x[0], x[1]))
    for _, _, size, item in entries:
        if total_bytes <= max_bytes:
            break
        try:
            item.unlink(missing_ok=True)
            total_bytes -= size
        except OSError:
            continue


def supports_zscale(ffmpeg_exe: str) -> bool:
    """Check and cache whether the given ffmpeg binary includes the zscale filter."""
    with _ZSCALE_LOCK:
        cached = _ZSCALE_CACHE.get(ffmpeg_exe)
        if cached is not None:
            return cached

    supported = False
    try:
        proc = subprocess.run(
            [ffmpeg_exe, "-hide_banner", "-filters"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            creationflags=_NO_WINDOW_FLAG,
        )
        output = f"{proc.stdout or ''}\n{proc.stderr or ''}"
        supported = bool(re.search(r"\bzscale\b", output))
    except Exception:
        supported = False

    with _ZSCALE_LOCK:
        _ZSCALE_CACHE[ffmpeg_exe] = supported
    return supported


def _parse_ffmpeg_time_sec(line: str) -> Optional[float]:
    stripped = line.strip()
    if stripped.startswith("out_time_us="):
        val = stripped.split("=", 1)[1].strip()
        if val and val != "N/A":
            try:
                return max(0.0, int(val) / 1_000_000.0)
            except ValueError:
                return None
    m = re.search(r"(?:out_time|time)=(\d+):(\d+):(\d+(?:\.\d+)?)", stripped)
    if m:
        hours = int(m.group(1))
        minutes = int(m.group(2))
        seconds = float(m.group(3))
        return max(0.0, hours * 3600.0 + minutes * 60.0 + seconds)
    return None


def _run_ffmpeg_transcode(
    ffmpeg_exe: str,
    src: Path,
    tmp: Path,
    vf: str,
    duration_sec: float,
    progress_cb: Optional[Callable[[int, str], None]],
    quality: str = "original",
) -> Tuple[int, str]:
    if quality == "720p":
        encode_args = [
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", "24",
            "-maxrate", "1500k",
            "-bufsize", "3000k",
            "-g", "15",
            "-keyint_min", "15",
            "-sc_threshold", "0",
            "-profile:v", "main",
            "-level", "3.1",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            "-c:a", "aac",
            "-b:a", "96k",
        ]
    else:
        encode_args = [
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-crf", "23",
            "-profile:v", "high",
            "-level", "4.1",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            "-c:a", "aac",
            "-b:a", "96k",
        ]
    cmd = [
        ffmpeg_exe,
        "-hide_banner",
        "-y",
        "-i", str(src),
        "-vf", vf,
        *encode_args,
        "-progress", "pipe:1",
        "-nostats",
        str(tmp),
    ]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_NO_WINDOW_FLAG,
    )

    stderr_chunks: List[str] = []

    def _drain_stderr() -> None:
        if proc.stderr is None:
            return
        total = 0
        try:
            for line in proc.stderr:
                stderr_chunks.append(line)
                total += len(line)
                while total > _STDERR_TAIL_LIMIT and stderr_chunks:
                    removed = stderr_chunks.pop(0)
                    total -= len(removed)
        except Exception:
            pass

    err_thread = threading.Thread(target=_drain_stderr, daemon=True)
    err_thread.start()

    last_pct = -1
    try:
        if proc.stdout is not None:
            for line in proc.stdout:
                if progress_cb and duration_sec > 0:
                    cur_sec = _parse_ffmpeg_time_sec(line)
                    if cur_sec is not None:
                        pct = min(99, max(0, int((cur_sec / duration_sec) * 100)))
                        if pct != last_pct:
                            last_pct = pct
                            progress_cb(pct, f"Đang chuyển mã H.264... {pct}%")
    finally:
        ret = proc.wait()
        err_thread.join(timeout=5)
        if proc.stdout is not None:
            proc.stdout.close()
        if proc.stderr is not None:
            proc.stderr.close()

    return ret, "".join(stderr_chunks).strip()


def transcode_playback_proxy(
    src: Path,
    dst: Path,
    is_hdr: bool = False,
    duration_sec: float = 0.0,
    progress_cb: Optional[Callable[[int, str], None]] = None,
    quality: str = "original",
    max_cache_bytes: int = 512 * 1024 * 1024,
) -> Path:
    """Transcode a browser-compatible H.264 faststart proxy atomically with per-dst locking."""
    src_path = Path(src)
    dst_path = Path(dst)
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    lock = _get_dst_lock(dst_path)

    with lock:
        if dst_path.exists() and dst_path.stat().st_size > 0:
            if progress_cb:
                progress_cb(100, "Sẵn sàng phát")
            return dst_path

        ffmpeg_exe = get_ffmpeg_path()
        tmp_path = Path(f"{dst_path}.{threading.get_ident()}.part.mp4")

        use_hdr_filter = bool(is_hdr and supports_zscale(ffmpeg_exe))
        if quality == "720p":
            vf_candidates = [_720P_HDR_ZSCALE_VF, _720P_SDR_VF] if use_hdr_filter else [_720P_SDR_VF]
        else:
            vf_candidates = [_HDR_ZSCALE_VF, _SDR_VF] if use_hdr_filter else [_SDR_VF]

        last_err = ""
        try:
            with _TRANSCODE_SEMAPHORE:
                if dst_path.exists() and dst_path.stat().st_size > 0:
                    if progress_cb:
                        progress_cb(100, "Sẵn sàng phát")
                    return dst_path
                for idx, vf in enumerate(vf_candidates):
                    tmp_path.unlink(missing_ok=True)
                    if progress_cb:
                        label = "720p" if quality == "720p" else "H.264"
                        msg = (
                            f"Đang chuyển mã HDR -> SDR ({label})..."
                            if idx == 0 and use_hdr_filter
                            else (
                                f"Chuyển mã HDR lỗi, thử lại chế độ tương thích ({label})..."
                                if idx > 0
                                else f"Đang chuyển mã tương thích ({label})..."
                            )
                        )
                        progress_cb(0, msg)

                    ret, stderr_tail = _run_ffmpeg_transcode(
                        ffmpeg_exe,
                        src_path,
                        tmp_path,
                        vf,
                        duration_sec=duration_sec,
                        progress_cb=progress_cb,
                        quality=quality,
                    )
                    if ret == 0 and tmp_path.exists() and tmp_path.stat().st_size > 0:
                        os.replace(tmp_path, dst_path)
                        prune_proxy_cache(dst_path.parent, max_bytes=max_cache_bytes)
                        if progress_cb:
                            progress_cb(100, "Sẵn sàng phát")
                        return dst_path
                    last_err = stderr_tail or f"ffmpeg exited with code {ret}"
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

        tmp_path.unlink(missing_ok=True)
        raise RuntimeError(f"Chuyển mã video thất bại: {last_err}")

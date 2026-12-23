import io
import os
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.video_labeler.app import create_app
from tools.video_labeler.video_proxy import (
    detect_moov_position,
    get_proxy_path,
    probe_video_codec,
    prune_proxy_cache,
    remove_proxy_for_video,
    supports_zscale,
    transcode_playback_proxy,
)


def _mp4_box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), box_type) + payload


def _mp4_box_64(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4sQ", 1, box_type, 16 + len(payload)) + payload


class _FakeProc:
    def __init__(self, stdout_lines, stderr_lines, returncode=0):
        self.stdout = io.StringIO("".join(stdout_lines))
        self.stderr = io.StringIO("".join(stderr_lines))
        self._returncode = returncode

    def wait(self):
        return self._returncode


class VideoProxyUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_detect_moov_position_faststart_tail_and_64bit(self):
        faststart = self.root / "fast.mp4"
        faststart.write_bytes(_mp4_box(b"ftyp", b"isom") + _mp4_box(b"moov", b"xxxx") + _mp4_box(b"mdat", b"yyyy"))
        self.assertEqual(detect_moov_position(faststart), "faststart")

        tail = self.root / "tail.mp4"
        tail.write_bytes(_mp4_box(b"ftyp", b"isom") + _mp4_box(b"mdat", b"yyyyyyyy") + _mp4_box(b"moov", b"xxxx"))
        self.assertEqual(detect_moov_position(tail), "tail")

        tail64 = self.root / "tail64.mp4"
        tail64.write_bytes(_mp4_box(b"ftyp", b"isom") + _mp4_box_64(b"mdat", b"z" * 64) + _mp4_box(b"moov", b"xxxx"))
        self.assertEqual(detect_moov_position(tail64), "tail")

        unknown = self.root / "unknown.mp4"
        unknown.write_bytes(b"NOT_AN_MP4")
        self.assertEqual(detect_moov_position(unknown), "unknown")

        self.assertEqual(detect_moov_position(self.root / "missing.mp4"), "unknown")

    def test_probe_video_codec_parses_ffmpeg_stderr(self):
        vid_tail = self.root / "hevc_hdr.mp4"
        vid_tail.write_bytes(_mp4_box(b"ftyp", b"isom") + _mp4_box(b"mdat", b"data") + _mp4_box(b"moov", b"meta"))

        hevc_8bit_stderr = (
            "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'hevc.mp4':\n"
            "  Duration: 00:01:11.12, start: 0.000000, bitrate: 5000 kb/s\n"
            "  Stream #0:0[0x1](und): Video: hevc (Main) (hvc1 / 0x31637668), "
            "yuv420p(tv, bt709), 1920x1080 [SAR 1:1 DAR 16:9], 5000 kb/s, 30 fps\n"
        )
        hevc_hdr_stderr = (
            "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'hdr.mp4':\n"
            "  Duration: 00:00:12.50, start: 0.000000, bitrate: 12000 kb/s\n"
            "  Stream #0:0[0x1](und): Video: hevc (Main 10) (hvc1 / 0x31637668), "
            "yuv420p10le(tv, bt2020nc/bt2020/arib-std-b67), 1920x1080, 12000 kb/s, 30 fps\n"
        )
        sdr_10bit_stderr = (
            "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'sdr10.mp4':\n"
            "  Stream #0:0[0x1](und): Video: h264 (High 10) (avc1 / 0x31637661), "
            "yuv420p10le(tv, bt709), 1280x720, 4000 kb/s, 30 fps\n"
        )
        h264_direct_stderr = (
            "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'ok.mp4':\n"
            "  Stream #0:0[0x1](und): Video: h264 (High) (avc1 / 0x31637661), "
            "yuv420p(tv, bt709, progressive), 1280x720 [SAR 1:1 DAR 16:9], 2500 kb/s, 30 fps\n"
        )

        class _FakeCompleted:
            def __init__(self, stderr):
                self.returncode = 1
                self.stdout = ""
                self.stderr = stderr

        with patch("tools.video_labeler.video_proxy.get_ffmpeg_path", return_value="ffmpeg"):
            with patch("tools.video_labeler.video_proxy.subprocess.run", return_value=_FakeCompleted(hevc_8bit_stderr)):
                p1 = probe_video_codec(vid_tail)
            self.assertTrue(p1["needs_proxy"])
            self.assertFalse(p1["is_hdr"])
            self.assertEqual(p1["codec_name"], "hevc")
            self.assertEqual(p1["codec_tag"], "hvc1")
            self.assertEqual(p1["profile"], "Main")
            self.assertEqual(p1["pix_fmt"], "yuv420p")
            self.assertEqual(p1["width"], 1920)
            self.assertEqual(p1["height"], 1080)
            self.assertEqual(p1["duration_sec"], 71.12)
            self.assertEqual(p1["moov_position"], "tail")

            with patch("tools.video_labeler.video_proxy.subprocess.run", return_value=_FakeCompleted(hevc_hdr_stderr)):
                p2 = probe_video_codec(vid_tail)
            self.assertTrue(p2["needs_proxy"])
            self.assertTrue(p2["is_hdr"])
            self.assertEqual(p2["codec_name"], "hevc")
            self.assertEqual(p2["codec_tag"], "hvc1")
            self.assertEqual(p2["profile"], "Main 10")
            self.assertEqual(p2["pix_fmt"], "yuv420p10le")
            self.assertEqual(p2["color_transfer"], "arib-std-b67")
            self.assertEqual(p2["duration_sec"], 12.5)

            with patch("tools.video_labeler.video_proxy.subprocess.run", return_value=_FakeCompleted(hevc_hdr_stderr)):
                p2_direct = probe_video_codec(vid_tail, quality="direct")
            self.assertFalse(p2_direct["needs_proxy"])
            self.assertTrue(p2_direct["is_hdr"])
            self.assertEqual(p2_direct["reasons"], [])
            self.assertEqual(p2_direct["codec_name"], "hevc")
            self.assertEqual(p2_direct["quality"], "direct")

            with patch("tools.video_labeler.video_proxy.subprocess.run", return_value=_FakeCompleted(sdr_10bit_stderr)):
                p_sdr10 = probe_video_codec(vid_tail)
            self.assertTrue(p_sdr10["needs_proxy"])
            self.assertFalse(p_sdr10["is_hdr"])
            self.assertEqual(p_sdr10["duration_sec"], 0.0)

            with patch("tools.video_labeler.video_proxy.subprocess.run", return_value=_FakeCompleted(h264_direct_stderr)):
                p3 = probe_video_codec(vid_tail)
            self.assertFalse(p3["needs_proxy"])
            self.assertFalse(p3["is_hdr"])
            self.assertEqual(p3["reasons"], [])
            self.assertEqual(p3["codec_name"], "h264")
            self.assertEqual(p3["codec_tag"], "avc1")
            self.assertEqual(p3["width"], 1280)
            self.assertEqual(p3["height"], 720)
            self.assertEqual(p3["duration_sec"], 0.0)

    def test_get_proxy_path_remove_and_prune_proxy_cache(self):
        cache_dir = self.root / "proxies"
        cache_dir.mkdir(parents=True, exist_ok=True)
        src = self.root / "clip.mp4"
        src.write_bytes(b"ABC")

        p1 = get_proxy_path(src, cache_dir)
        self.assertEqual(p1.parent, cache_dir)
        self.assertEqual(p1.suffix, ".mp4")
        self.assertEqual(len(p1.stem), 16)
        self.assertEqual(p1, get_proxy_path(src, cache_dir))
        self.assertEqual(p1, get_proxy_path(src, cache_dir, quality="direct"))

        p1.write_bytes(b"PROXY_DATA")
        remove_proxy_for_video(src, cache_dir)
        self.assertFalse(p1.exists())
        remove_proxy_for_video(self.root / "missing.mp4", cache_dir)

        old_f = cache_dir / "old.mp4"
        mid_f = cache_dir / "mid.mp4"
        new_f = cache_dir / "new.mp4"
        part_f = cache_dir / "active.mp4.123.part.mp4"
        for idx, (f, content) in enumerate([(old_f, b"A" * 100), (mid_f, b"B" * 100), (new_f, b"C" * 100), (part_f, b"P" * 500)]):
            f.write_bytes(content)
            ts = 1_700_000_000 + idx * 10
            os.utime(f, (ts, ts))

        prune_proxy_cache(cache_dir, max_bytes=200)
        self.assertFalse(old_f.exists())
        self.assertTrue(mid_f.exists())
        self.assertTrue(new_f.exists())
        self.assertTrue(part_f.exists())

    def test_supports_zscale_cached(self):
        from tools.video_labeler import video_proxy

        class _Done:
            stdout = " T. zscale  N/A\n"
            stderr = ""

        fake_bin = "fake-ffmpeg-cache-test"
        with video_proxy._ZSCALE_LOCK:
            video_proxy._ZSCALE_CACHE.pop(fake_bin, None)
        with patch("tools.video_labeler.video_proxy.subprocess.run", return_value=_Done()) as mock_run:
            self.assertTrue(supports_zscale(fake_bin))
            self.assertTrue(supports_zscale(fake_bin))
            self.assertEqual(mock_run.call_count, 1)

    def test_transcode_playback_proxy_hdr_fallback_and_progress(self):
        src = self.root / "src.mp4"
        src.write_bytes(b"SRC")
        dst = self.root / "cache" / "out.mp4"
        seen_cmds = []
        progress_events = []

        def fake_popen(cmd, **kwargs):
            seen_cmds.append(cmd)
            tmp_out = Path(cmd[-1])
            if len(seen_cmds) == 1:
                tmp_out.write_bytes(b"PARTIAL")
                return _FakeProc([], ["zscale failed\n"], returncode=1)
            tmp_out.write_bytes(b"VALID_H264_PROXY")
            return _FakeProc(
                ["out_time_us=5000000\n", "out_time=00:00:08.00\n", "progress=end\n"],
                [],
                returncode=0,
            )

        with patch("tools.video_labeler.video_proxy.get_ffmpeg_path", return_value="ffmpeg"), patch(
            "tools.video_labeler.video_proxy.supports_zscale", return_value=True
        ), patch("tools.video_labeler.video_proxy.subprocess.Popen", side_effect=fake_popen):
            out = transcode_playback_proxy(
                src,
                dst,
                is_hdr=True,
                duration_sec=10.0,
                progress_cb=lambda pct, msg: progress_events.append((pct, msg)),
            )

        self.assertEqual(out, dst)
        self.assertTrue(dst.exists())
        self.assertEqual(dst.read_bytes(), b"VALID_H264_PROXY")
        self.assertEqual(list(dst.parent.glob("*.part.mp4")), [])
        self.assertEqual(len(seen_cmds), 2)
        self.assertIn("zscale=", seen_cmds[0][seen_cmds[0].index("-vf") + 1])
        self.assertNotIn("zscale=", seen_cmds[1][seen_cmds[1].index("-vf") + 1])
        self.assertNotIn("-vsync", seen_cmds[1])
        pcts = [p for p, _ in progress_events]
        self.assertIn(50, pcts)
        self.assertIn(80, pcts)
        self.assertEqual(pcts[-1], 100)


class PlaybackEndpointsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.video_dir = self.root / "VIDEO"
        self.cache_dir = self.root / "proxies"
        self.video_dir.mkdir(parents=True, exist_ok=True)
        self.sample = self.video_dir / "clip.mp4"
        self.sample.write_bytes(b"0123456789" * 50)

        self.app = create_app({
            "TESTING": True,
            "ANNOTATION_DIR": str(self.root / "KET_QUA"),
            "CUT_CLIPS_DIR": str(self.root / "cuts"),
            "PROXY_CACHE_DIR": str(self.cache_dir),
            "DEFAULT_VIDEO_DIR": str(self.video_dir),
            "REMOTE_CONFIG_PATH": str(self.root / "remote_config.json"),
            "REMOTE_MANIFEST_PATH": str(self.root / "remote_manifest.json"),
        })
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def test_prepare_playback_direct_processing_dedup_ready_and_stream_proxy(self):
        # Bad payloads
        self.assertEqual(
            self.client.post("/api/prepare_playback", json=["bad"]).status_code,
            400,
        )
        self.assertEqual(self.client.post("/api/prepare_playback", json={}).status_code, 400)
        self.assertEqual(
            self.client.post("/api/prepare_playback", json={"video_path": str(self.root / "nope.mp4")}).status_code,
            404,
        )

        # Direct H.264 + probe caching
        h264_probe = {
            "needs_proxy": False,
            "is_hdr": False,
            "reasons": [],
            "codec_name": "h264",
            "codec_tag": "avc1",
            "profile": "High",
            "pix_fmt": "yuv420p",
            "color_transfer": "bt709",
            "width": 1280,
            "height": 720,
            "moov_position": "faststart",
        }
        with patch("tools.video_labeler.app.probe_video_codec", return_value=h264_probe) as mock_probe:
            r1 = self.client.post("/api/prepare_playback", json={"video_path": str(self.sample)})
            r2 = self.client.post("/api/prepare_playback", json={"video_path": str(self.sample)})
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r1.get_json()["status"], "direct")
            self.assertIn("/api/stream_video?path=", r1.get_json()["stream_url"])
            self.assertEqual(r2.get_json()["status"], "direct")
            self.assertEqual(mock_probe.call_count, 1)

        # HEVC triggers background proxy job, concurrent call reuses job_id
        hevc_video = self.video_dir / "hevc.mp4"
        hevc_video.write_bytes(b"HEVC_SOURCE")
        hevc_probe = {
            "needs_proxy": True,
            "is_hdr": True,
            "reasons": ["codec:hevc"],
            "codec_name": "hevc",
            "codec_tag": "hvc1",
            "profile": "Main 10",
            "pix_fmt": "yuv420p10le",
            "color_transfer": "arib-std-b67",
            "width": 1920,
            "height": 1080,
            "moov_position": "tail",
        }
        gate = threading.Event()

        def fake_transcode(src, dst, is_hdr=False, duration_sec=0.0, progress_cb=None, **kwargs):
            if progress_cb:
                progress_cb(35, "Đang chuyển mã...")
            gate.wait(timeout=5)
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(b"ABCDEFGHIJ" * 20)
            if progress_cb:
                progress_cb(100, "Sẵn sàng phát")
            return dst

        with patch("tools.video_labeler.app.probe_video_codec", return_value=hevc_probe), patch(
            "tools.video_labeler.app.get_video_info",
            return_value={"fps": 30.0, "duration_sec": 10.0, "total_frames": 300, "width": 1920, "height": 1080},
        ), patch("tools.video_labeler.app.transcode_playback_proxy", side_effect=fake_transcode):
            p1 = self.client.post("/api/prepare_playback", json={"video_path": str(hevc_video)})
            p2 = self.client.post("/api/prepare_playback", json={"video_path": str(hevc_video)})
            self.assertEqual(p1.status_code, 200)
            self.assertEqual(p1.get_json()["status"], "processing")
            jid = p1.get_json()["job_id"]
            self.assertEqual(p2.get_json()["job_id"], jid)
            gate.set()

            prog = {}
            for _ in range(50):
                prog = self.client.get(f"/api/prepare_playback_progress?job_id={jid}").get_json()
                if prog.get("status") in ("finished", "failed"):
                    break
                time.sleep(0.05)

            self.assertEqual(prog["status"], "finished")
            self.assertEqual(prog["progress"], 100)
            self.assertIn("/api/stream_proxy?path=", prog["stream_url"])

            # Subsequent request hits ready cache immediately
            p_ready = self.client.post("/api/prepare_playback", json={"video_path": str(hevc_video)})
            self.assertEqual(p_ready.get_json()["status"], "ready")

        # Range 206 streaming from proxy
        r_proxy = self.client.get(
            f"/api/stream_proxy?path={hevc_video}",
            headers={"Range": "bytes=0-9"},
        )
        self.assertEqual(r_proxy.status_code, 206)
        self.assertEqual(r_proxy.headers.get("Content-Range"), "bytes 0-9/200")
        self.assertEqual(r_proxy.data, b"ABCDEFGHIJ")

        # Missing job & missing proxy & path traversal
        self.assertEqual(self.client.get("/api/prepare_playback_progress?job_id=unknown").status_code, 404)
        self.assertEqual(self.client.get(f"/api/stream_proxy?path={self.sample}").status_code, 404)

        ws_dir = self.root / "ws"
        ws_dir.mkdir(parents=True, exist_ok=True)
        outside = self.root / "outside.mp4"
        outside.write_bytes(b"SECRET")
        with patch("tools.video_labeler.app.config.BASE_DIR", ws_dir):
            self.assertEqual(self.client.get("/api/stream_proxy?path=../outside.mp4").status_code, 404)

    def test_prepare_playback_rebuild_duration_fallback_and_orphan_proxy_cleanup(self):
        vid = self.video_dir / "corrupt_cache.mp4"
        vid.write_bytes(b"SRC_DATA")
        proxy_p = get_proxy_path(vid, self.cache_dir)
        proxy_p.parent.mkdir(parents=True, exist_ok=True)
        proxy_p.write_bytes(b"CORRUPT_PROXY_BYTES")

        probe = {
            "needs_proxy": True,
            "is_hdr": False,
            "reasons": ["codec:hevc"],
            "codec_name": "hevc",
            "codec_tag": "hvc1",
            "profile": "Main",
            "pix_fmt": "yuv420p",
            "color_transfer": "bt709",
            "width": 1280,
            "height": 720,
            "duration_sec": 42.5,
            "moov_position": "tail",
        }
        seen_durations = []

        def fake_transcode_rebuild(src, dst, is_hdr=False, duration_sec=0.0, progress_cb=None, **kwargs):
            seen_durations.append(duration_sec)
            dst.write_bytes(b"REBUILT_H264_PROXY")
            return dst

        with patch("tools.video_labeler.app.probe_video_codec", return_value=probe), patch(
            "tools.video_labeler.app.get_video_info",
            side_effect=ValueError("OpenCV failed"),
        ), patch("tools.video_labeler.app.transcode_playback_proxy", side_effect=fake_transcode_rebuild):
            # force without rebuild still hits existing cache
            r_force = self.client.post("/api/prepare_playback", json={"video_path": str(vid), "force": True})
            self.assertEqual(r_force.get_json()["status"], "ready")
            self.assertEqual(proxy_p.read_bytes(), b"CORRUPT_PROXY_BYTES")

            # rebuild=True bypasses corrupt cache and falls back to probe duration_sec
            r_reb = self.client.post(
                "/api/prepare_playback",
                json={"video_path": str(vid), "force": True, "rebuild": True},
            )
            self.assertEqual(r_reb.get_json()["status"], "processing")
            jid = r_reb.get_json()["job_id"]
            prog = {}
            for _ in range(40):
                prog = self.client.get(f"/api/prepare_playback_progress?job_id={jid}").get_json()
                if prog.get("status") in ("finished", "failed"):
                    break
                time.sleep(0.05)

            self.assertEqual(prog["status"], "finished")
            self.assertEqual(seen_durations, [42.5])
            self.assertEqual(proxy_p.read_bytes(), b"REBUILT_H264_PROXY")

        # Source deleted during transcode removes orphan proxy and marks job failed
        vid_del = self.video_dir / "vanishing.mp4"
        vid_del.write_bytes(b"TEMP_SRC")
        vanish_proxy = get_proxy_path(vid_del, self.cache_dir)

        def fake_transcode_and_vanish(src, dst, is_hdr=False, duration_sec=0.0, progress_cb=None, **kwargs):
            dst.write_bytes(b"ORPHAN_PROXY")
            Path(src).unlink()
            return dst

        with patch("tools.video_labeler.app.probe_video_codec", return_value=probe), patch(
            "tools.video_labeler.app.get_video_info",
            return_value={"fps": 30.0, "duration_sec": 0.0, "total_frames": 0, "width": 0, "height": 0},
        ), patch("tools.video_labeler.app.transcode_playback_proxy", side_effect=fake_transcode_and_vanish):
            r_v = self.client.post("/api/prepare_playback", json={"video_path": str(vid_del)})
            jid_v = r_v.get_json()["job_id"]
            prog_v = {}
            for _ in range(40):
                prog_v = self.client.get(f"/api/prepare_playback_progress?job_id={jid_v}").get_json()
                if prog_v.get("status") in ("finished", "failed"):
                    break
                time.sleep(0.05)

            self.assertEqual(prog_v["status"], "failed")
            self.assertFalse(vanish_proxy.exists())

        # /api/stream_proxy rejects directory at proxy path
        dir_vid = self.video_dir / "dir_proxy.mp4"
        dir_vid.write_bytes(b"DIR_SRC")
        get_proxy_path(dir_vid, self.cache_dir).mkdir(parents=True, exist_ok=True)
        self.assertEqual(self.client.get(f"/api/stream_proxy?path={dir_vid}").status_code, 404)

    def test_prepare_playback_direct_quality_skips_hevc_transcode(self):
        direct_app = create_app({
            "TESTING": True,
            "PROXY_QUALITY": "direct",
            "SERVER_MODE": True,
            "ANNOTATION_DIR": str(self.root / "KET_QUA_DIRECT"),
            "CUT_CLIPS_DIR": str(self.root / "cuts_direct"),
            "PROXY_CACHE_DIR": str(self.root / "proxies_direct"),
            "DEFAULT_VIDEO_DIR": str(self.video_dir),
            "REMOTE_CONFIG_PATH": str(self.root / "remote_config_direct.json"),
            "REMOTE_MANIFEST_PATH": str(self.root / "remote_manifest_direct.json"),
        })
        client = direct_app.test_client()
        hevc_vid = self.video_dir / "direct_hevc.mp4"
        hevc_vid.write_bytes(_mp4_box(b"ftyp", b"isom") + _mp4_box(b"mdat", b"data") + _mp4_box(b"moov", b"meta"))

        class _FakeCompleted:
            returncode = 1
            stdout = ""
            stderr = (
                "Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'hdr.mp4':\n"
                "  Duration: 00:00:12.50, start: 0.000000, bitrate: 12000 kb/s\n"
                "  Stream #0:0[0x1](und): Video: hevc (Main 10) (hvc1 / 0x31637668), "
                "yuv420p10le(tv, bt2020nc/bt2020/arib-std-b67), 1920x1080, 12000 kb/s, 30 fps\n"
            )

        with patch("tools.video_labeler.app.config.BASE_DIR", self.root), patch(
            "tools.video_labeler.video_proxy.get_ffmpeg_path", return_value="ffmpeg"
        ), patch(
            "tools.video_labeler.video_proxy.subprocess.run", return_value=_FakeCompleted()
        ), patch("tools.video_labeler.app.transcode_playback_proxy") as mock_transcode:
            resp = client.post("/api/prepare_playback", json={"video_path": str(hevc_vid)})
            self.assertEqual(resp.status_code, 200)
            payload = resp.get_json()
            self.assertEqual(payload["status"], "direct")
            self.assertIn("/api/stream_video?path=", payload["stream_url"])
            self.assertFalse(payload["probe"]["needs_proxy"])
            self.assertEqual(payload["probe"]["quality"], "direct")
            mock_transcode.assert_not_called()

        health = client.get("/api/health").get_json()
        self.assertTrue(health["ok"])
        self.assertTrue(health["server_mode"])
        self.assertEqual(health["proxy_quality"], "direct")


if __name__ == "__main__":
    unittest.main()

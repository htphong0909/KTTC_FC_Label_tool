import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from tools.video_labeler import config
from tools.video_labeler.remote_sync import (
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


class MockServerState:
    def __init__(self):
        self.pull_calls = 0
        self.pull_payloads = []
        self.upload_calls = 0
        self.release_calls = 0
        self.report_broken_calls = 0
        self.report_broken_payloads = []
        self.report_broken_conflict_code = None
        self.report_broken_conflict_msg = None
        self.fail_upload = False
        self.upload_conflict = False
        self.revoked_clips = []
        self.video_bytes = b"FAKE_MP4_DATA_1234567890" * 100


def make_handler(state: MockServerState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _check_key(self):
            return self.headers.get("x-labeler-key") == "test-key"

        def do_GET(self):
            if not self._check_key():
                self.send_response(401)
                self.end_headers()
                return
            if self.path == "/api/labeling/annotators":
                body = json.dumps({
                    "annotators": [
                        {
                            "id": "ann-1",
                            "displayName": "Nguyễn Văn A",
                            "activeCount": 1,
                            "maxConcurrent": 5,
                            "missingCount": 3,
                            "completedCount": 7,
                        }
                    ]
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/api/labeling/clips/clip-1/video":
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(state.video_bytes)))
                self.end_headers()
                self.wfile.write(state.video_bytes)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            if not self._check_key():
                self.send_response(401)
                self.end_headers()
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                parsed_body = json.loads(raw_body.decode("utf-8"))
            except Exception:
                parsed_body = {}

            if self.path == "/api/labeling/pull":
                state.pull_calls += 1
                state.pull_payloads.append(parsed_body)
                body = json.dumps({
                    "annotator": {"id": "ann-1", "displayName": "Nguyễn Văn A", "maxConcurrent": 5},
                    "newlyAssignedCount": 1,
                    "activeCount": 1,
                    "quotaFull": False,
                    "revokedClips": list(state.revoked_clips),
                    "clips": [
                        {
                            "id": "clip-1",
                            "fileName": "demo_fc.mp4",
                            "normalizedStem": "demo_fc",
                            "fileSizeBytes": len(state.video_bytes),
                            "downloadPath": "/api/labeling/clips/clip-1/video",
                            "hasLabel": True,
                            "annotationJson": {
                                "video_name": "demo_fc.mp4",
                                "fps": 30.0,
                                "duration_sec": 20.0,
                                "events": [{"label": "B1", "start_sec": 1.0, "key_sec": 2.0, "end_sec": 3.0}],
                            },
                        }
                    ],
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)
                return

            if self.path == "/api/labeling/clips/clip-1/label":
                state.upload_calls += 1
                if state.upload_conflict:
                    self.send_response(409)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "Video thuộc Nguyễn Văn B"}).encode("utf-8"))
                    return
                if state.fail_upload:
                    self.send_response(500)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "Server error"}).encode("utf-8"))
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"clip": {"id": "clip-1", "labelingStatus": "LABELED"}}).encode("utf-8"))
                return

            if self.path == "/api/labeling/clips/clip-1/release":
                state.release_calls += 1
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"clip": {"id": "clip-1", "labelingStatus": "UNLABELED"}}).encode("utf-8"))
                return

            if self.path == "/api/labeling/clips/clip-1/report-broken":
                state.report_broken_calls += 1
                state.report_broken_payloads.append(parsed_body)
                if state.report_broken_conflict_code:
                    self.send_response(409)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(
                        json.dumps({
                            "error": state.report_broken_conflict_msg or "Conflict",
                            "errorCode": state.report_broken_conflict_code,
                        }).encode("utf-8")
                    )
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(
                    json.dumps({
                        "clip": {
                            "id": "clip-1",
                            "labelingStatus": "BROKEN",
                            "brokenReason": parsed_body.get("reason"),
                        }
                    }).encode("utf-8")
                )
                return

            self.send_response(404)
            self.end_headers()

    return Handler


class RemoteSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = MockServerState()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.state))
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        port = self.server.server_port
        self.client = RemoteSyncClient(f"http://127.0.0.1:{port}", "test-key")

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def test_config_roundtrip(self):
        cfg_path = self.root / "remote_config.json"
        save_remote_config({"server_url": "http://localhost:3000/", "api_key": "secret123"}, cfg_path)
        loaded = load_remote_config(cfg_path)
        self.assertEqual(loaded["server_url"], "http://localhost:3000")
        self.assertEqual(loaded["api_key"], "secret123")

        # __KEEP__ preserves existing API key and masks properly
        save_remote_config({"server_url": "http://localhost:4000/", "api_key": "__KEEP__"}, cfg_path)
        masked = get_masked_config(cfg_path)
        self.assertEqual(masked["server_url"], "http://localhost:4000")
        self.assertTrue(masked["has_api_key"])
        self.assertEqual(masked["api_key_masked"], "secr***t123")
        self.assertNotIn("secret123", json.dumps(masked))

    def test_safe_annotator_slug_and_config_paths(self):
        self.assertEqual(safe_annotator_slug("Nguyễn Văn A"), "nguyen_van_a")
        self.assertEqual(safe_annotator_slug(""), "annotator")
        self.assertEqual(safe_annotator_slug("!!!"), "annotator")
        self.assertEqual(safe_annotator_slug("!!!", default="uncategorized"), "uncategorized")
        self.assertEqual(safe_annotator_slug("", default="uncategorized"), "uncategorized")
        self.assertEqual(config.REMOTE_CONFIG_PATH.name, "remote_config.json")
        self.assertEqual(config.REMOTE_QUEUE_DIR.name, "remote_queue")
        self.assertEqual(config.REMOTE_MANIFEST_PATH.name, "remote_manifest.json")
        self.assertEqual(config.DEFAULT_REMOTE_TIMEOUT_SEC, 30)

    def test_validate_for_remote_upload_gates_under_8_steps(self):
        events = [{"label": "B1", "start_sec": 1.0, "key_sec": 2.0, "end_sec": 3.0}]
        gate = validate_for_remote_upload(events, 20.0, confirm_incomplete=False)
        self.assertFalse(gate["ok"])
        self.assertTrue(gate["needs_confirmation"])

        ok_gate = validate_for_remote_upload(events, 20.0, confirm_incomplete=True)
        self.assertTrue(ok_gate["ok"])
        self.assertFalse(ok_gate["needs_confirmation"])

        # Empty or B0-only events are hard errors (cannot confirm)
        empty_gate = validate_for_remote_upload([{"label": "B0", "start_sec": 0.0, "end_sec": 2.0}], 20.0, confirm_incomplete=True)
        self.assertFalse(empty_gate["ok"])
        self.assertFalse(empty_gate["needs_confirmation"])
        self.assertTrue(len(empty_gate["errors"]) > 0)

        # 8 active valid steps pass without confirmation
        full_events = [
            {"label": f"B{i}", "start_sec": float(i), "key_sec": float(i) + 0.5, "end_sec": float(i) + 0.9}
            for i in range(1, 9)
        ]
        full_gate = validate_for_remote_upload(full_events, 20.0, confirm_incomplete=False)
        self.assertTrue(full_gate["ok"])
        self.assertFalse(full_gate["needs_confirmation"])

    def test_client_requires_credentials_and_handles_auth_error(self):
        with self.assertRaises(RuntimeError):
            RemoteSyncClient("", "key")
        with self.assertRaises(RuntimeError):
            RemoteSyncClient("http://127.0.0.1:3000", "")

        bad_client = RemoteSyncClient(self.client.server_url, "wrong-key")
        with self.assertRaises(RuntimeError) as ctx:
            bad_client.fetch_annotators()
        self.assertIn("HTTP 401", str(ctx.exception))

    def test_pull_downloads_atomic_and_upload_cleans_only_on_200(self):
        annotators = self.client.fetch_annotators()
        self.assertEqual(len(annotators), 1)

        pull_res = self.client.pull_batch("ann-1")
        clip = pull_res["clips"][0]
        dest_dir = self.root / "remote_queue" / "nguyen_van_a"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_file = dest_dir / clip["fileName"]
        written = self.client.download_clip(clip, dest_file)
        self.assertEqual(written, len(self.state.video_bytes))
        self.assertTrue(dest_file.exists())
        self.assertFalse(Path(str(dest_file) + ".part").exists())

        manifest_path = self.root / "remote_manifest.json"
        manifest = {"clips": {"clip-1": {"clip_id": "clip-1", "abs_path": str(dest_file), "sync_status": "pulled"}}}
        save_manifest(manifest, manifest_path)
        self.assertEqual(load_manifest(manifest_path)["clips"]["clip-1"]["sync_status"], "pulled")

        # Failure should preserve local video
        self.state.fail_upload = True
        with self.assertRaises(RuntimeError):
            self.client.upload_label(
                "clip-1",
                "ann-1",
                {"fps": 30.0, "duration_sec": 20.0, "events": clip["annotationJson"]["events"]},
            )
        self.assertTrue(dest_file.exists())

        # Success removes local file only when cleanup_local=True
        self.state.fail_upload = False
        self.client.upload_label(
            "clip-1",
            "ann-1",
            {"fps": 30.0, "duration_sec": 20.0, "events": clip["annotationJson"]["events"]},
            cleanup_local=True,
            local_video_path=dest_file,
        )
        self.assertFalse(dest_file.exists())

        self.client.release_clip("clip-1", "ann-1")
        self.assertEqual(self.state.release_calls, 1)

    def test_download_clip_rejects_cross_origin_and_invalid_scheme(self):
        from unittest.mock import patch

        dest = self.root / "evil.mp4"
        with patch("urllib.request.urlopen") as mock_urlopen:
            for bad_path in ["https://evil.example.com/clip.mp4", "//evil.example.com/clip.mp4", "file:///etc/passwd"]:
                with self.assertRaises(RuntimeError) as ctx:
                    self.client.download_clip(
                        {"id": "clip-evil", "fileName": "evil.mp4", "downloadPath": bad_path},
                        dest,
                    )
                self.assertIn("domain ngoài", str(ctx.exception))
            mock_urlopen.assert_not_called()

        no_scheme_client = RemoteSyncClient("localhost:3000", "test-key")
        with self.assertRaises(RuntimeError):
            no_scheme_client.fetch_annotators()

    def test_client_sends_custom_user_agent_header(self):
        captured_headers = []
        original_urlopen = __import__("urllib.request").request.urlopen

        def spying_urlopen(req, *args, **kwargs):
            captured_headers.append(dict(req.header_items()))
            return original_urlopen(req, *args, **kwargs)

        from unittest.mock import patch

        with patch("urllib.request.urlopen", side_effect=spying_urlopen):
            self.client.fetch_annotators()
            dest = self.root / "ua_test.mp4"
            self.client.download_clip(
                {
                    "id": "clip-1",
                    "fileName": "ua_test.mp4",
                    "fileSizeBytes": len(self.state.video_bytes),
                    "downloadPath": "/api/labeling/clips/clip-1/video",
                },
                dest,
            )

        self.assertGreaterEqual(len(captured_headers), 2)
        for hdrs in captured_headers:
            ua = hdrs.get("User-agent") or hdrs.get("User-Agent") or ""
            self.assertTrue(ua.startswith("KTTC-CutVideo-Labeler/"), f"Unexpected User-Agent: {ua!r}")

    def test_http_sync_error_and_pull_batch_local_clip_ids(self):
        bad_client = RemoteSyncClient(self.client.server_url, "wrong-key")
        with self.assertRaises(HttpSyncError) as ctx:
            bad_client.fetch_annotators()
        self.assertIsInstance(ctx.exception, RuntimeError)
        self.assertEqual(ctx.exception.status_code, 401)

        self.client.pull_batch("ann-1")
        self.client.pull_batch("ann-1", local_clip_ids=["clip-a", "clip-b"])
        self.assertEqual(self.state.pull_payloads[0], {"annotatorId": "ann-1", "localClipIds": []})
        self.assertEqual(
            self.state.pull_payloads[1],
            {"annotatorId": "ann-1", "localClipIds": ["clip-a", "clip-b"]},
        )

        self.state.upload_conflict = True
        dest_file = self.root / "kept.mp4"
        dest_file.write_bytes(b"KEEP")
        with self.assertRaises(HttpSyncError) as err_ctx:
            self.client.upload_label(
                "clip-1",
                "ann-1",
                {"fps": 30.0, "duration_sec": 20.0, "events": []},
                cleanup_local=True,
                local_video_path=dest_file,
            )
        self.assertEqual(err_ctx.exception.status_code, 409)
        self.assertIsNone(err_ctx.exception.error_code)
        self.assertIn("Nguyễn Văn B", str(err_ctx.exception))
        self.assertTrue(dest_file.exists())

    def test_report_broken_clip_and_http_sync_error_code(self):
        dest_file = self.root / "broken.mp4"
        dest_file.write_bytes(b"BROKEN")

        with self.assertRaises(ValueError):
            self.client.report_broken_clip("clip-1", "ann-1", "INVALID_REASON")

        # 409 conflict parses errorCode and keeps local file
        self.state.report_broken_conflict_code = "CLIP_ALREADY_LABELED"
        self.state.report_broken_conflict_msg = "Video đã hoàn tất gán nhãn"
        with self.assertRaises(HttpSyncError) as ctx:
            self.client.report_broken_clip(
                "clip-1",
                "ann-1",
                "BLACK_SCREEN_CODEC",
                note="man hinh den",
                cleanup_local=True,
                local_video_path=dest_file,
            )
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.error_code, "CLIP_ALREADY_LABELED")
        self.assertTrue(dest_file.exists())

        # 200 OK without cleanup preserves file and truncates note to 1000 chars
        self.state.report_broken_conflict_code = None
        long_note = "  " + ("x" * 1200) + "  "
        res = self.client.report_broken_clip(
            "clip-1",
            "ann-1",
            "CORRUPTED_FILE",
            note=long_note,
            cleanup_local=False,
            local_video_path=dest_file,
        )
        self.assertEqual(res["clip"]["labelingStatus"], "BROKEN")
        self.assertTrue(dest_file.exists())
        self.assertEqual(self.state.report_broken_payloads[-1]["annotatorId"], "ann-1")
        self.assertEqual(self.state.report_broken_payloads[-1]["reason"], "CORRUPTED_FILE")
        self.assertEqual(len(self.state.report_broken_payloads[-1]["note"]), 1000)

        # 200 OK with cleanup removes local file
        self.client.report_broken_clip(
            "clip-1",
            "ann-1",
            "OTHER",
            note="",
            cleanup_local=True,
            local_video_path=dest_file,
        )
        self.assertFalse(dest_file.exists())


if __name__ == "__main__":
    unittest.main()

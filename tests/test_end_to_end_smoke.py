import json
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from tests.test_remote_sync import MockServerState, make_handler
from tools.video_labeler.app import create_app
from tools.video_labeler.remote_sync import RemoteSyncClient


class EndToEndSmokeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = MockServerState()
        self.mock_server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.state))
        threading.Thread(target=self.mock_server.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self.mock_server.server_port}"

        self.app = create_app({
            "TESTING": True,
            "ANNOTATION_DIR": str(self.root / "KET_QUA"),
            "CUT_CLIPS_DIR": str(self.root / "cuts"),
            "PROXY_CACHE_DIR": str(self.root / "proxies"),
            "DEFAULT_VIDEO_DIR": str(self.root / "VIDEO"),
            "REMOTE_CONFIG_PATH": str(self.root / "remote_config.json"),
            "REMOTE_MANIFEST_PATH": str(self.root / "VIDEO" / "remote_queue" / "remote_manifest.json"),
        })
        self.client = self.app.test_client()
        self.client.post("/api/remote/config", json={"server_url": self.base_url, "api_key": "test-key"})

    def tearDown(self):
        self.mock_server.shutdown()
        self.mock_server.server_close()
        self.tmp.cleanup()

    def _pull_and_wait(self):
        pull_resp = self.client.post("/api/remote/pull", json={"annotator_id": "ann-1"})
        self.assertEqual(pull_resp.status_code, 200)
        job_id = pull_resp.get_json()["job_id"]

        prog = {}
        for _ in range(40):
            prog = self.client.get(f"/api/remote/pull_progress?job_id={job_id}").get_json()
            if prog.get("status") == "finished":
                break
            time.sleep(0.05)

        self.assertEqual(prog.get("status"), "finished")
        return prog["folder"]

    def test_pull_save_and_upload_cycle(self):
        folder = self._pull_and_wait()
        vids = self.client.get(f"/api/videos?folder={folder}").get_json()["videos"]
        self.assertEqual(len(vids), 1)
        rel_path = vids[0]["rel_path"]

        # Upload with < 8 steps first triggers confirmation gate
        up1 = self.client.post(
            "/api/remote/upload",
            json={"clip_id": "clip-1", "annotator_id": "ann-1", "video_path": rel_path},
        )
        self.assertEqual(up1.status_code, 200)
        self.assertTrue(up1.get_json()["needs_confirmation"])

        # Confirm upload succeeds
        up2 = self.client.post(
            "/api/remote/upload",
            json={
                "clip_id": "clip-1",
                "annotator_id": "ann-1",
                "video_path": rel_path,
                "confirm_incomplete": True,
                "cleanup_local": True,
            },
        )
        self.assertEqual(up2.status_code, 200)
        self.assertTrue(up2.get_json()["ok"])
        self.assertTrue(up2.get_json()["cleaned_local"])
        self.assertFalse(Path(vids[0]["abs_path"]).exists())
        self.assertTrue((self.root / "KET_QUA" / "nguyen_van_a" / "uncategorized" / "demo_fc.json").exists())
        self.assertFalse((self.root / "KET_QUA" / "demo_fc.json").exists())
        self.assertFalse((self.root / "KET_QUA" / "uncategorized" / "demo_fc.json").exists())

    def test_pull_save_annotation_upload_batch_and_release_cycle(self):
        folder = self._pull_and_wait()
        vids = self.client.get(f"/api/videos?folder={folder}").get_json()["videos"]
        self.assertEqual(len(vids), 1)
        rel_path = vids[0]["rel_path"]
        abs_path = Path(vids[0]["abs_path"])

        events = [
            {"label": f"B{i}", "start_sec": float(i), "key_sec": float(i) + 0.5, "end_sec": float(i) + 0.9}
            for i in range(1, 9)
        ]
        save_resp = self.client.post(
            "/api/annotation",
            json={"video_path": rel_path, "fps": 30.0, "duration_sec": 20.0, "events": events},
        )
        self.assertEqual(save_resp.status_code, 200)
        self.assertTrue((self.root / "KET_QUA" / "nguyen_van_a" / "uncategorized" / "demo_fc.json").exists())

        batch_resp = self.client.post(
            "/api/remote/upload_batch",
            json={
                "annotator_id": "ann-1",
                "cleanup_local": True,
                "items": [{"clip_id": "clip-1", "video_path": rel_path}],
            },
        )
        self.assertEqual(batch_resp.status_code, 200)
        self.assertEqual(batch_resp.get_json()["results"][0]["status"], "uploaded")
        self.assertFalse(abs_path.exists())

        rel_resp = self.client.post(
            "/api/remote/release",
            json={"clip_id": "clip-1", "annotator_id": "ann-1", "video_path": rel_path},
        )
        self.assertEqual(rel_resp.status_code, 200)
        self.assertTrue(rel_resp.get_json()["ok"])
        self.assertEqual(self.state.release_calls, 1)

    def test_non_object_json_and_non_finite_duration_rejected_cleanly(self):
        for route in [
            "/api/annotation",
            "/api/slice",
            "/api/remote/config",
            "/api/remote/annotator_folder",
            "/api/remote/pull",
            "/api/remote/upload",
            "/api/remote/upload_batch",
            "/api/remote/cleanup_local",
            "/api/remote/release",
            "/api/remote/report_broken",
            "/api/prepare_playback",
        ]:
            resp = self.client.post(route, data=json.dumps(["not", "an", "object"]), content_type="application/json")
            self.assertEqual(resp.status_code, 400, f"Expected 400 for non-object JSON on {route}")

        # Non-finite duration on /api/annotation returns 400
        bad_ann_post = self.client.post(
            "/api/annotation",
            json={"video_path": "demo.mp4", "fps": 30.0, "duration_sec": "NaN", "events": []},
        )
        self.assertEqual(bad_ann_post.status_code, 400)

        # Non-finite duration in stored JSON returns 400 on upload and per-item error on upload_batch
        (self.root / "KET_QUA" / "nan_clip.json").write_text(
            json.dumps({"video_name": "nan_clip.mp4", "fps": 30.0, "duration_sec": "inf", "events": []}),
            encoding="utf-8",
        )
        up_resp = self.client.post(
            "/api/remote/upload",
            json={"clip_id": "clip-1", "annotator_id": "ann-1", "video_path": "nan_clip.mp4"},
        )
        self.assertEqual(up_resp.status_code, 400)

        batch_resp = self.client.post(
            "/api/remote/upload_batch",
            json={"annotator_id": "ann-1", "items": [{"clip_id": "clip-1", "video_path": "nan_clip.mp4"}]},
        )
        self.assertEqual(batch_resp.status_code, 200)
        self.assertEqual(batch_resp.get_json()["results"][0]["status"], "error")

    def test_download_clip_fast_fails_on_404_without_retry_sleep(self):
        client = RemoteSyncClient(self.base_url, "test-key")
        dest = self.root / "missing.mp4"
        with patch("tools.video_labeler.remote_sync.time.sleep") as mock_sleep:
            with self.assertRaises(RuntimeError) as ctx:
                client.download_clip(
                    {"id": "missing", "fileName": "missing.mp4", "downloadPath": "/api/labeling/clips/missing/video"},
                    dest,
                    max_retries=3,
                )
        self.assertIn("HTTP 404", str(ctx.exception))
        mock_sleep.assert_not_called()

    def test_strict_assignment_409_and_cleanup_local_cycle(self):
        folder = self._pull_and_wait()
        vids = self.client.get(f"/api/videos?folder={folder}").get_json()["videos"]
        rel_path = vids[0]["rel_path"]
        abs_path = Path(vids[0]["abs_path"])
        ann_path = self.root / "KET_QUA" / "nguyen_van_a" / "uncategorized" / "demo_fc.json"
        self.assertTrue(ann_path.exists())

        self.state.upload_conflict = True
        up_resp = self.client.post(
            "/api/remote/upload",
            json={
                "clip_id": "clip-1",
                "annotator_id": "ann-1",
                "video_path": rel_path,
                "confirm_incomplete": True,
                "cleanup_local": True,
            },
        )
        self.assertEqual(up_resp.status_code, 409)
        self.assertTrue(up_resp.get_json()["rejected_owner"])
        self.assertTrue(abs_path.exists())
        self.assertTrue(ann_path.exists())

        vids_after = self.client.get(f"/api/videos?folder={folder}").get_json()["videos"]
        self.assertEqual(vids_after[0]["remote_meta"]["sync_status"], "rejected_owner")

        clean_resp = self.client.post(
            "/api/remote/cleanup_local",
            json={"clip_id": "clip-1", "video_path": rel_path},
        )
        self.assertEqual(clean_resp.status_code, 200)
        self.assertTrue(clean_resp.get_json()["deleted"])
        self.assertFalse(abs_path.exists())
        self.assertTrue(ann_path.exists())
        self.assertTrue((self.root / "VIDEO" / "remote_queue" / "nguyen_van_a").exists())

    def test_report_broken_e2e_keep_skip_pull_and_cleanup_cycle(self):
        from tools.video_labeler.video_proxy import get_proxy_path

        folder = self._pull_and_wait()
        vids = self.client.get(f"/api/videos?folder={folder}").get_json()["videos"]
        rel_path = vids[0]["rel_path"]
        abs_path = Path(vids[0]["abs_path"])

        # Report broken without cleanup marks reported_broken and skips clip in next pull's localClipIds
        rb1 = self.client.post(
            "/api/remote/report_broken",
            json={
                "clip_id": "clip-1",
                "annotator_id": "ann-1",
                "video_path": rel_path,
                "reason": "BLACK_SCREEN_CODEC",
                "note": "HEVC den",
                "cleanup_local": False,
            },
        )
        self.assertEqual(rb1.status_code, 200)
        self.assertTrue(rb1.get_json()["ok"])
        self.assertFalse(rb1.get_json()["cleaned_local"])
        self.assertTrue(abs_path.exists())

        vids_after = self.client.get(f"/api/videos?folder={folder}").get_json()["videos"]
        self.assertEqual(vids_after[0]["remote_meta"]["sync_status"], "reported_broken")
        self.assertEqual(vids_after[0]["remote_meta"]["broken_reason"], "BLACK_SCREEN_CODEC")

        # Next pull skips reported_broken clip in localClipIds
        self.state.revoked_clips = [{"id": "clip-1", "status": "BROKEN", "brokenReason": "BLACK_SCREEN_CODEC"}]
        self._pull_and_wait()
        self.assertEqual(self.state.pull_payloads[-1]["localClipIds"], [])

        # Report broken with cleanup removes video, cached proxy, empty category dir, and manifest entry
        px = get_proxy_path(abs_path, self.root / "proxies")
        px.parent.mkdir(parents=True, exist_ok=True)
        px.write_bytes(b"CACHED_PROXY")
        rb2 = self.client.post(
            "/api/remote/report_broken",
            json={
                "clip_id": "clip-1",
                "annotator_id": "ann-1",
                "video_path": rel_path,
                "reason": "CORRUPTED_FILE",
                "cleanup_local": True,
            },
        )
        self.assertEqual(rb2.status_code, 200)
        self.assertTrue(rb2.get_json()["cleaned_local"])
        self.assertFalse(abs_path.exists())
        self.assertFalse(px.exists())
        self.assertFalse(abs_path.parent.exists())
        manifest = json.loads((self.root / "VIDEO" / "remote_queue" / "remote_manifest.json").read_text(encoding="utf-8"))
        self.assertNotIn("clip-1", manifest["clips"])


if __name__ == "__main__":
    unittest.main()

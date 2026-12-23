import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from tests.test_remote_sync import MockServerState, make_handler
from tools.video_labeler.app import create_app


class AppOptimizationsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ann_dir = self.root / "KET_QUA"
        self.cuts_dir = self.root / "cuts"
        self.video_dir = self.root / "VIDEO"
        self.ann_dir.mkdir(parents=True, exist_ok=True)
        self.video_dir.mkdir(parents=True, exist_ok=True)
        self.sample_video = self.video_dir / "sample.mp4"
        self.sample_video.write_bytes(b"0123456789" * 100)

        self.app = create_app({
            "TESTING": True,
            "ANNOTATION_DIR": str(self.ann_dir),
            "CUT_CLIPS_DIR": str(self.cuts_dir),
            "PROXY_CACHE_DIR": str(self.root / "proxies"),
            "DEFAULT_VIDEO_DIR": str(self.video_dir),
            "REMOTE_CONFIG_PATH": str(self.root / "remote_config.json"),
            "REMOTE_MANIFEST_PATH": str(self.root / "remote_manifest.json"),
        })
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def test_video_info_cache_avoids_repeat_decode(self):
        calls = 0

        def fake_info(_path):
            nonlocal calls
            calls += 1
            return {"fps": 30.0, "duration_sec": 12.0, "total_frames": 360, "width": 1280, "height": 720}

        with patch("tools.video_labeler.app.get_video_info", side_effect=fake_info):
            r1 = self.client.get(f"/api/video_info?path={self.sample_video}")
            r2 = self.client.get(f"/api/video_info?path={self.sample_video}")
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(calls, 1)

    def test_stream_video_range_206(self):
        resp = self.client.get(
            f"/api/stream_video?path={self.sample_video}",
            headers={"Range": "bytes=0-19"},
        )
        self.assertEqual(resp.status_code, 206)
        self.assertEqual(resp.headers.get("Content-Range"), "bytes 0-19/1000")
        self.assertEqual(len(resp.data), 20)

    def test_remote_config_masks_api_key(self):
        r_post = self.client.post(
            "/api/remote/config",
            json={"server_url": "http://127.0.0.1:3000", "api_key": "supersecretkey123"},
        )
        self.assertEqual(r_post.status_code, 200)
        r_get = self.client.get("/api/remote/config")
        data = r_get.get_json()
        self.assertTrue(data["has_api_key"])
        self.assertNotIn("supersecretkey123", json.dumps(data))

    def test_trim_jobs_history_caps_completed_jobs(self):
        from tools.video_labeler.app import _MAX_JOBS_HISTORY, _trim_jobs_history

        self.assertEqual(_MAX_JOBS_HISTORY, 50)
        jobs = {f"job-{i}": {"status": "finished"} for i in range(60)}
        jobs["active-job"] = {"status": "running"}
        _trim_jobs_history(jobs)
        self.assertLessEqual(len(jobs), 50)
        self.assertIn("active-job", jobs)

        # Exactly 50 finished jobs -> trimming before adding 1 keeps dict <= 50
        exact_50 = {f"job-{i}": {"status": "finished"} for i in range(50)}
        _trim_jobs_history(exact_50)
        exact_50["new-job"] = {"status": "running"}
        self.assertLessEqual(len(exact_50), 50)

    def test_relative_path_traversal_rejected(self):
        ws_dir = self.root / "workspace"
        ws_dir.mkdir(parents=True, exist_ok=True)
        outside_file = self.root / "secret.mp4"
        outside_file.write_bytes(b"SECRET_VIDEO")

        with patch("tools.video_labeler.app.config.BASE_DIR", ws_dir):
            with patch("tools.video_labeler.app.get_video_info") as mock_info:
                r_info = self.client.get("/api/video_info?path=../secret.mp4")
                self.assertEqual(r_info.status_code, 404)
                mock_info.assert_not_called()

            r_stream = self.client.get("/api/stream_video?path=../secret.mp4")
            self.assertEqual(r_stream.status_code, 404)

            # Absolute paths continue working for user-selected folders
            r_abs = self.client.get(f"/api/stream_video?path={self.sample_video}")
            self.assertEqual(r_abs.status_code, 200)
            r_abs.close()

    def test_local_folder_endpoints_preserved_and_attach_remote_meta(self):
        manifest_path = self.root / "remote_manifest.json"
        manifest_path.write_text(
            json.dumps({
                "clips": {
                    "clip-1": {
                        "clip_id": "clip-1",
                        "abs_path": str(self.sample_video.resolve()).replace("\\", "/"),
                        "sync_status": "pulled",
                    }
                }
            }),
            encoding="utf-8",
        )

        save_resp = self.client.post(
            "/api/annotation",
            json={
                "video_path": str(self.sample_video),
                "fps": 30.0,
                "duration_sec": 20.0,
                "events": [{"label": "B1", "start_sec": 1.0, "key_sec": 2.0, "end_sec": 3.0}],
            },
        )
        self.assertEqual(save_resp.status_code, 200)

        get_ann = self.client.get(f"/api/annotation?path={self.sample_video}")
        self.assertEqual(get_ann.status_code, 200)
        self.assertEqual(get_ann.get_json()["status"], "ok")

        vids_resp = self.client.get("/api/videos")
        self.assertEqual(vids_resp.status_code, 200)
        vids = vids_resp.get_json()["videos"]
        self.assertEqual(len(vids), 1)
        self.assertEqual(vids[0]["status"], "in_progress")
        self.assertEqual(vids[0]["active_count"], 1)
        self.assertEqual(vids[0]["remote_meta"]["clip_id"], "clip-1")

    def test_remote_routes_and_safe_cleanup_boundary(self):
        state = MockServerState()
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            base_url = f"http://127.0.0.1:{server.server_port}"
            self.client.post("/api/remote/config", json={"server_url": base_url, "api_key": "test-key"})

            ann_resp = self.client.get("/api/remote/annotators")
            self.assertEqual(ann_resp.status_code, 200)
            self.assertEqual(len(ann_resp.get_json()["annotators"]), 1)

            # Save annotation for local non-queue video; cleanup_local=True must NOT delete it
            (self.ann_dir / "sample.json").write_text(
                json.dumps({
                    "video_name": "sample.mp4",
                    "fps": 30.0,
                    "duration_sec": 20.0,
                    "events": [{"label": "B1", "start_sec": 1.0, "key_sec": 2.0, "end_sec": 3.0}],
                }),
                encoding="utf-8",
            )
            up_local = self.client.post(
                "/api/remote/upload",
                json={
                    "clip_id": "clip-1",
                    "annotator_id": "ann-1",
                    "video_path": str(self.sample_video),
                    "confirm_incomplete": True,
                    "cleanup_local": True,
                },
            )
            self.assertEqual(up_local.status_code, 200)
            self.assertFalse(up_local.get_json()["cleaned_local"])
            self.assertTrue(self.sample_video.exists())

            # File inside default_video_dir/remote_queue IS eligible for cleanup and release deletion
            queued_dir = self.video_dir / "remote_queue" / "nguyen_van_a"
            queued_dir.mkdir(parents=True, exist_ok=True)
            queued_video = queued_dir / "queued_clip.mp4"
            queued_video.write_bytes(b"QUEUED_DATA")
            ann_q_dir = self.ann_dir / "nguyen_van_a"
            ann_q_dir.mkdir(parents=True, exist_ok=True)
            (ann_q_dir / "queued_clip.json").write_text(
                json.dumps({
                    "video_name": "queued_clip.mp4",
                    "fps": 30.0,
                    "duration_sec": 20.0,
                    "events": [{"label": "B1", "start_sec": 1.0, "key_sec": 2.0, "end_sec": 3.0}],
                }),
                encoding="utf-8",
            )
            manifest_path = self.root / "remote_manifest.json"
            manifest_path.write_text(
                json.dumps({"clips": {"clip-1": {"clip_id": "clip-1", "sync_status": "pulled"}}}),
                encoding="utf-8",
            )

            up_batch = self.client.post(
                "/api/remote/upload_batch",
                json={
                    "annotator_id": "ann-1",
                    "items": [{"clip_id": "clip-1", "video_path": str(queued_video)}],
                    "confirm_incomplete": True,
                    "cleanup_local": True,
                },
            )
            self.assertEqual(up_batch.status_code, 200)
            self.assertEqual(up_batch.get_json()["results"][0]["status"], "uploaded")
            self.assertFalse(queued_video.exists())

            # Release removes queued file if present and deletes clip from manifest
            queued_video.write_bytes(b"QUEUED_DATA")
            rel_resp = self.client.post(
                "/api/remote/release",
                json={"clip_id": "clip-1", "annotator_id": "ann-1", "video_path": str(queued_video)},
            )
            self.assertEqual(rel_resp.status_code, 200)
            self.assertTrue(rel_resp.get_json()["ok"])
            self.assertFalse(queued_video.exists())
            updated_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertNotIn("clip-1", updated_manifest["clips"])
        finally:
            server.shutdown()
            server.server_close()

    def test_remote_pull_and_progress_routes(self):
        import time

        state = MockServerState()
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            base_url = f"http://127.0.0.1:{server.server_port}"
            self.client.post("/api/remote/config", json={"server_url": base_url, "api_key": "test-key"})

            pull_resp = self.client.post("/api/remote/pull", json={"annotator_id": "ann-1"})
            self.assertEqual(pull_resp.status_code, 200)
            job_id = pull_resp.get_json()["job_id"]

            prog = {}
            for _ in range(40):
                prog = self.client.get(f"/api/remote/pull_progress?job_id={job_id}").get_json()
                if prog.get("status") in ("finished", "failed"):
                    break
                time.sleep(0.05)

            self.assertEqual(prog.get("status"), "finished")
            self.assertEqual(prog.get("completed"), 1)
            self.assertEqual(prog.get("downloaded_bytes"), len(state.video_bytes))
            self.assertEqual(prog.get("total_bytes"), len(state.video_bytes))
            self.assertEqual(prog.get("revoked_count"), 0)
            self.assertTrue((self.video_dir / "remote_queue" / "nguyen_van_a" / "uncategorized" / "demo_fc.mp4").exists())
            self.assertTrue((self.ann_dir / "nguyen_van_a" / "uncategorized" / "demo_fc.json").exists())
            self.assertFalse((self.ann_dir / "uncategorized" / "demo_fc.json").exists())
            manifest = json.loads((self.root / "remote_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["clips"]["clip-1"]["sync_status"], "pulled")
            self.assertEqual(manifest["clips"]["clip-1"]["annotator_slug"], "nguyen_van_a")
            self.assertEqual(manifest["clips"]["clip-1"]["category_slug"], "uncategorized")
        finally:
            server.shutdown()
            server.server_close()

    def test_remote_upload_batch_handles_errors_and_preserves_concurrent_manifest(self):
        manifest_path = self.root / "remote_manifest.json"
        manifest_path.write_text(
            json.dumps({"clips": {"clip-1": {"clip_id": "clip-1", "sync_status": "pulled"}}}),
            encoding="utf-8",
        )
        (self.ann_dir / "good.json").write_text(
            json.dumps({
                "video_name": "good.mp4",
                "fps": 30.0,
                "duration_sec": 20.0,
                "events": [{"label": "B1", "start_sec": 1.0, "key_sec": 2.0, "end_sec": 3.0}],
            }),
            encoding="utf-8",
        )
        (self.ann_dir / "bad_json.json").write_text("{not valid json", encoding="utf-8")
        (self.ann_dir / "bad_dur.json").write_text(
            json.dumps({"video_name": "bad_dur.mp4", "fps": 30.0, "duration_sec": "nan_str", "events": []}),
            encoding="utf-8",
        )

        self.client.post("/api/remote/config", json={"server_url": "http://127.0.0.1:9999", "api_key": "test-key"})

        # Malformed JSON / invalid duration on single upload returns 400 cleanly
        r_bad_single = self.client.post(
            "/api/remote/upload",
            json={"clip_id": "clip-x", "annotator_id": "ann-1", "video_path": str(self.video_dir / "bad_json.mp4")},
        )
        self.assertEqual(r_bad_single.status_code, 400)

        def fake_upload(self_client, clip_id, annotator_id, annotation, cleanup_local=False, local_video_path=None):
            # Simulate concurrent pull writing clip-concurrent while upload loop runs
            cur = json.loads(manifest_path.read_text(encoding="utf-8"))
            cur["clips"]["clip-concurrent"] = {"clip_id": "clip-concurrent", "sync_status": "pulled"}
            manifest_path.write_text(json.dumps(cur), encoding="utf-8")
            return {"clip": {"id": clip_id, "labelingStatus": "LABELED"}}

        with patch("tools.video_labeler.app.RemoteSyncClient.upload_label", new=fake_upload):
            resp = self.client.post(
                "/api/remote/upload_batch",
                json={
                    "annotator_id": "ann-1",
                    "confirm_incomplete": True,
                    "items": [
                        {"clip_id": "clip-missing-path", "video_path": ""},
                        {"clip_id": "clip-bad-json", "video_path": str(self.video_dir / "bad_json.mp4")},
                        {"clip_id": "clip-bad-dur", "video_path": str(self.video_dir / "bad_dur.mp4")},
                        {"clip_id": "clip-1", "video_path": str(self.video_dir / "good.mp4")},
                    ],
                },
            )

        self.assertEqual(resp.status_code, 200)
        results = {r["clip_id"]: r for r in resp.get_json()["results"]}
        self.assertEqual(results["clip-missing-path"]["status"], "error")
        self.assertEqual(results["clip-bad-json"]["status"], "error")
        self.assertEqual(results["clip-bad-dur"]["status"], "error")
        self.assertEqual(results["clip-1"]["status"], "uploaded")

        final_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(final_manifest["clips"]["clip-1"]["sync_status"], "uploaded")
        self.assertIn("clip-concurrent", final_manifest["clips"])

    def test_remote_pull_does_not_leave_orphan_json_when_download_fails(self):
        import time

        self.client.post("/api/remote/config", json={"server_url": "http://127.0.0.1:9999", "api_key": "test-key"})
        pull_payload = {
            "annotator": {"id": "ann-1", "displayName": "Nguyễn Văn A", "maxConcurrent": 5},
            "newlyAssignedCount": 1,
            "activeCount": 1,
            "quotaFull": False,
            "clips": [
                {
                    "id": "clip-fail",
                    "fileName": "fail_clip.mp4",
                    "hasLabel": True,
                    "annotationJson": {"video_name": "fail_clip.mp4", "fps": 30.0, "duration_sec": 10.0, "events": []},
                }
            ],
        }
        with patch("tools.video_labeler.app.RemoteSyncClient.pull_batch", return_value=pull_payload), patch(
            "tools.video_labeler.app.RemoteSyncClient.download_clip", side_effect=RuntimeError("network drop")
        ):
            pull_resp = self.client.post("/api/remote/pull", json={"annotator_id": "ann-1"})
            self.assertEqual(pull_resp.status_code, 200)
            job_id = pull_resp.get_json()["job_id"]
            prog = {}
            for _ in range(30):
                prog = self.client.get(f"/api/remote/pull_progress?job_id={job_id}").get_json()
                if prog.get("status") in ("finished", "failed"):
                    break
                time.sleep(0.05)

        self.assertEqual(prog.get("status"), "failed")
        self.assertFalse((self.ann_dir / "fail_clip.json").exists())
        self.assertFalse((self.ann_dir / "uncategorized" / "fail_clip.json").exists())
        self.assertFalse((self.ann_dir / "nguyen_van_a" / "uncategorized" / "fail_clip.json").exists())

    def test_upload_batch_per_item_annotator_cleaned_local_and_malformed_events(self):
        queued_dir = self.video_dir / "remote_queue" / "ann_a"
        queued_dir.mkdir(parents=True, exist_ok=True)
        q1 = queued_dir / "q1.mp4"
        q1.write_bytes(b"Q1_DATA")
        ann_a_dir = self.ann_dir / "ann_a"
        ann_a_dir.mkdir(parents=True, exist_ok=True)
        (ann_a_dir / "q1.json").write_text(
            json.dumps({
                "video_name": "q1.mp4",
                "fps": 30.0,
                "duration_sec": 20.0,
                "events": [{"label": "B1", "start_sec": 1.0, "key_sec": 2.0, "end_sec": 3.0}],
            }),
            encoding="utf-8",
        )
        (self.ann_dir / "bad_ev_list.json").write_text(
            json.dumps({"video_name": "bad_ev_list.mp4", "fps": 30.0, "duration_sec": 20.0, "events": ["bad"]}),
            encoding="utf-8",
        )
        (self.ann_dir / "bad_ev_num.json").write_text(
            json.dumps({
                "video_name": "bad_ev_num.mp4",
                "fps": 30.0,
                "duration_sec": 20.0,
                "events": [{"label": "B1", "start_sec": "abc", "key_sec": 2.0, "end_sec": 3.0}],
            }),
            encoding="utf-8",
        )

        seen_calls = []

        def fake_upload(self_client, clip_id, annotator_id, annotation, cleanup_local=False, local_video_path=None):
            seen_calls.append((clip_id, annotator_id, cleanup_local))
            if cleanup_local and local_video_path and Path(local_video_path).exists():
                Path(local_video_path).unlink()
            return {"clip": {"id": clip_id, "labelingStatus": "LABELED"}}

        self.client.post("/api/remote/config", json={"server_url": "http://127.0.0.1:9999", "api_key": "test-key"})

        # Malformed events on single upload and /api/annotation return 400 (never 500)
        r_single_bad = self.client.post(
            "/api/remote/upload",
            json={"clip_id": "c-bad", "annotator_id": "ann-1", "video_path": str(self.video_dir / "bad_ev_list.mp4")},
        )
        self.assertEqual(r_single_bad.status_code, 400)

        r_ann_bad = self.client.post(
            "/api/annotation",
            json={
                "video_path": "bad_ev_num.mp4",
                "fps": 30.0,
                "duration_sec": 20.0,
                "events": [{"label": "B1", "start_sec": "abc", "key_sec": 2.0, "end_sec": 3.0}],
            },
        )
        self.assertEqual(r_ann_bad.status_code, 400)

        with patch("tools.video_labeler.app.RemoteSyncClient.upload_label", new=fake_upload):
            resp = self.client.post(
                "/api/remote/upload_batch",
                json={
                    "annotator_id": "",
                    "confirm_incomplete": True,
                    "cleanup_local": True,
                    "items": [
                        {"clip_id": "c-no-ann", "video_path": str(q1)},
                        {"clip_id": "c-bad-elem", "annotator_id": "ann-1", "video_path": str(self.video_dir / "bad_ev_list.mp4")},
                        {"clip_id": "c-bad-num", "annotator_id": "ann-1", "video_path": str(self.video_dir / "bad_ev_num.mp4")},
                        {"clip_id": "c-q1", "annotator_id": "ann-item-9", "video_path": str(q1)},
                    ],
                },
            )

        self.assertEqual(resp.status_code, 200)
        results = {r["clip_id"]: r for r in resp.get_json()["results"]}
        self.assertEqual(results["c-no-ann"]["status"], "error")
        self.assertEqual(results["c-bad-elem"]["status"], "error")
        self.assertEqual(results["c-bad-num"]["status"], "error")
        self.assertEqual(results["c-q1"]["status"], "uploaded")
        self.assertEqual(results["c-q1"]["video_path"], str(q1))
        self.assertTrue(results["c-q1"]["cleaned_local"])
        self.assertEqual(seen_calls, [("c-q1", "ann-item-9", True)])
        self.assertFalse(q1.exists())

    def test_remote_pull_and_annotation_isolate_same_filename_across_categories(self):
        import time
        from http.server import BaseHTTPRequestHandler

        clip_a_bytes = b"VIDEO_BYTES_DOT_CU_" * 10
        clip_b_bytes = b"VIDEO_BYTES_FTEL_30_" * 10
        uploaded_payloads = []
        released_ids = []

        class CategoryHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                if self.path == "/api/labeling/clips/clip-a/video":
                    body = clip_a_bytes
                elif self.path == "/api/labeling/clips/clip-b/video":
                    body = clip_b_bytes
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                data = json.loads(raw.decode("utf-8"))

                if self.path == "/api/labeling/pull":
                    body = json.dumps({
                        "annotator": {"id": "ann-phong", "displayName": "Phong", "maxConcurrent": 5},
                        "newlyAssignedCount": 2,
                        "activeCount": 2,
                        "quotaFull": False,
                        "clips": [
                            {
                                "id": "clip-a",
                                "categoryId": "cat-dot-cu",
                                "categoryName": "ĐỢT CŨ",
                                "fileName": "1.mp4",
                                "normalizedStem": "1",
                                "fileSizeBytes": len(clip_a_bytes),
                                "downloadPath": "/api/labeling/clips/clip-a/video",
                                "hasLabel": True,
                                "annotationJson": {
                                    "video_name": "1.mp4",
                                    "fps": 30.0,
                                    "duration_sec": 20.0,
                                    "events": [{"label": "B1", "start_sec": 1.0, "key_sec": 1.5, "end_sec": 2.0}],
                                },
                            },
                            {
                                "id": "clip-b",
                                "categoryId": "cat-ftel-30",
                                "categoryName": "FTEL 30",
                                "fileName": "1.mp4",
                                "normalizedStem": "1",
                                "fileSizeBytes": len(clip_b_bytes),
                                "downloadPath": "/api/labeling/clips/clip-b/video",
                                "hasLabel": False,
                                "annotationJson": None,
                            },
                        ],
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                    return

                if self.path.startswith("/api/labeling/clips/") and self.path.endswith("/label"):
                    cid = self.path.split("/")[-2]
                    uploaded_payloads.append((cid, data))
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"clip": {"id": cid, "labelingStatus": "LABELED"}}).encode("utf-8"))
                    return

                if self.path.startswith("/api/labeling/clips/") and self.path.endswith("/release"):
                    cid = self.path.split("/")[-2]
                    released_ids.append(cid)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(json.dumps({"clip": {"id": cid, "labelingStatus": "UNLABELED"}}).encode("utf-8"))
                    return

                self.send_response(404)
                self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), CategoryHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            base_url = f"http://127.0.0.1:{server.server_port}"
            self.client.post("/api/remote/config", json={"server_url": base_url, "api_key": "test-key"})

            pull_resp = self.client.post("/api/remote/pull", json={"annotator_id": "ann-phong"})
            self.assertEqual(pull_resp.status_code, 200)
            job_id = pull_resp.get_json()["job_id"]

            prog = {}
            for _ in range(40):
                prog = self.client.get(f"/api/remote/pull_progress?job_id={job_id}").get_json()
                if prog.get("status") in ("finished", "failed"):
                    break
                time.sleep(0.05)

            self.assertEqual(prog.get("status"), "finished")
            self.assertEqual(prog.get("completed"), 2)

            path_a = self.video_dir / "remote_queue" / "phong" / "dot_cu" / "1.mp4"
            path_b = self.video_dir / "remote_queue" / "phong" / "ftel_30" / "1.mp4"
            self.assertTrue(path_a.exists())
            self.assertTrue(path_b.exists())
            self.assertEqual(path_a.read_bytes(), clip_a_bytes)
            self.assertEqual(path_b.read_bytes(), clip_b_bytes)

            # Pre-populated pulled annotation for clip-a lives in KET_QUA/phong/dot_cu/1.json
            ann_a_file = self.ann_dir / "phong" / "dot_cu" / "1.json"
            ann_b_file = self.ann_dir / "phong" / "ftel_30" / "1.json"
            self.assertTrue(ann_a_file.exists())
            self.assertFalse(ann_b_file.exists())

            # Manifest records annotator & category metadata for both clips
            manifest = json.loads((self.root / "remote_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["clips"]["clip-a"]["annotator_slug"], "phong")
            self.assertEqual(manifest["clips"]["clip-a"]["category_id"], "cat-dot-cu")
            self.assertEqual(manifest["clips"]["clip-a"]["category_name"], "ĐỢT CŨ")
            self.assertEqual(manifest["clips"]["clip-a"]["category_slug"], "dot_cu")
            self.assertEqual(manifest["clips"]["clip-b"]["category_slug"], "ftel_30")

            # Playlist lists both clips distinctly with isolated annotation status and category metadata
            vids_resp = self.client.get(f"/api/videos?folder={prog['folder']}")
            self.assertEqual(vids_resp.status_code, 200)
            vids = vids_resp.get_json()["videos"]
            self.assertEqual(len(vids), 2)
            by_cid = {v["remote_meta"]["clip_id"]: v for v in vids}
            self.assertEqual(by_cid["clip-a"]["active_count"], 1)
            self.assertEqual(by_cid["clip-a"]["status"], "in_progress")
            self.assertEqual(by_cid["clip-b"]["active_count"], 0)
            self.assertEqual(by_cid["clip-b"]["status"], "not_annotated")

            # Saving distinct annotations via /api/annotation isolates KET_QUA/dot_cu/1.json vs KET_QUA/ftel_30/1.json
            save_a = self.client.post(
                "/api/annotation",
                json={
                    "video_path": by_cid["clip-a"]["rel_path"],
                    "fps": 30.0,
                    "duration_sec": 20.0,
                    "events": [{"label": "B1", "start_sec": 1.0, "key_sec": 1.5, "end_sec": 2.0}],
                },
            )
            self.assertEqual(save_a.status_code, 200)
            save_b = self.client.post(
                "/api/annotation",
                json={
                    "video_path": by_cid["clip-b"]["rel_path"],
                    "fps": 30.0,
                    "duration_sec": 20.0,
                    "events": [
                        {"label": "B1", "start_sec": 2.0, "key_sec": 2.5, "end_sec": 3.0},
                        {"label": "B2", "start_sec": 4.0, "key_sec": 4.5, "end_sec": 5.0},
                    ],
                },
            )
            self.assertEqual(save_b.status_code, 200)
            self.assertTrue(ann_a_file.exists())
            self.assertTrue(ann_b_file.exists())

            get_a = self.client.get(f"/api/annotation?path={by_cid['clip-a']['rel_path']}").get_json()
            get_b = self.client.get(f"/api/annotation?path={by_cid['clip-b']['rel_path']}").get_json()
            active_a = [e for e in get_a["annotation"]["events"] if e["label"] != "B0"]
            active_b = [e for e in get_b["annotation"]["events"] if e["label"] != "B0"]
            self.assertEqual(len(active_a), 1)
            self.assertEqual(len(active_b), 2)
            self.assertEqual(active_a[0]["start_sec"], 1.0)
            self.assertEqual(active_b[0]["start_sec"], 2.0)

            # Uploading clip-a with cleanup_local=True uploads clip-a's events and prunes empty dot_cu dir while keeping phong dir
            up_a = self.client.post(
                "/api/remote/upload",
                json={
                    "clip_id": "clip-a",
                    "annotator_id": "ann-phong",
                    "video_path": by_cid["clip-a"]["rel_path"],
                    "confirm_incomplete": True,
                    "cleanup_local": True,
                },
            )
            self.assertEqual(up_a.status_code, 200)
            self.assertTrue(up_a.get_json()["cleaned_local"])
            self.assertFalse(path_a.exists())
            self.assertFalse((self.video_dir / "remote_queue" / "phong" / "dot_cu").exists())
            self.assertTrue((self.video_dir / "remote_queue" / "phong").exists())
            self.assertTrue(path_b.exists())
            self.assertEqual(uploaded_payloads[0][0], "clip-a")
            uploaded_active = [e for e in uploaded_payloads[0][1]["annotation"]["events"] if e["label"] != "B0"]
            self.assertEqual(uploaded_active[0]["start_sec"], 1.0)

            # Releasing clip-b deletes file and prunes empty ftel_30 dir while keeping phong dir
            rel_b = self.client.post(
                "/api/remote/release",
                json={
                    "clip_id": "clip-b",
                    "annotator_id": "ann-phong",
                    "video_path": by_cid["clip-b"]["rel_path"],
                },
            )
            self.assertEqual(rel_b.status_code, 200)
            self.assertFalse(path_b.exists())
            self.assertFalse((self.video_dir / "remote_queue" / "phong" / "ftel_30").exists())
            self.assertTrue((self.video_dir / "remote_queue" / "phong").exists())
            self.assertEqual(released_ids, ["clip-b"])
        finally:
            server.shutdown()
            server.server_close()

    def test_annotator_isolation_no_shared_fallback_and_non_empty_category_dir_cleanup(self):
        # 1. 2-part queue path without category_slug reads & writes KET_QUA/<annotator_slug>/<stem>.json
        legacy_dir = self.video_dir / "remote_queue" / "phong"
        legacy_dir.mkdir(parents=True, exist_ok=True)
        legacy_flat = legacy_dir / "legacy_flat.mp4"
        legacy_flat.write_bytes(b"LEGACY_FLAT")

        save_flat = self.client.post(
            "/api/annotation",
            json={
                "video_path": str(legacy_flat),
                "fps": 30.0,
                "duration_sec": 20.0,
                "events": [{"label": "B1", "start_sec": 1.0, "key_sec": 1.5, "end_sec": 2.0}],
            },
        )
        self.assertEqual(save_flat.status_code, 200)
        self.assertTrue((self.ann_dir / "phong" / "legacy_flat.json").exists())
        self.assertFalse((self.ann_dir / "legacy_flat.json").exists())

        # 2. Annotator A and Annotator B remain strictly isolated even with shared category & filename,
        #    and do NOT fall back to shared KET_QUA/<stem>.json or KET_QUA/<category_slug>/<stem>.json.
        cat_dir_a = legacy_dir / "dot_cu"
        cat_dir_b = self.video_dir / "remote_queue" / "minh" / "dot_cu"
        cat_dir_a.mkdir(parents=True, exist_ok=True)
        cat_dir_b.mkdir(parents=True, exist_ok=True)
        c1 = cat_dir_a / "shared_name.mp4"
        c2 = cat_dir_a / "second_clip.mp4"
        b1 = cat_dir_b / "shared_name.mp4"
        c1.write_bytes(b"C1")
        c2.write_bytes(b"C2")
        b1.write_bytes(b"B1")

        # Shared files must NOT be read by remote_queue clips
        (self.ann_dir / "shared_name.json").write_text(
            json.dumps({
                "video_name": "shared_name.mp4",
                "fps": 30.0,
                "duration_sec": 20.0,
                "events": [{"label": "B1", "start_sec": 3.0, "key_sec": 3.5, "end_sec": 4.0}],
            }),
            encoding="utf-8",
        )
        (self.ann_dir / "dot_cu").mkdir(parents=True, exist_ok=True)
        (self.ann_dir / "dot_cu" / "shared_name.json").write_text(
            json.dumps({
                "video_name": "shared_name.mp4",
                "fps": 30.0,
                "duration_sec": 20.0,
                "events": [{"label": "B1", "start_sec": 3.0, "key_sec": 3.5, "end_sec": 4.0}],
            }),
            encoding="utf-8",
        )
        self.assertEqual(self.client.get(f"/api/annotation?path={c1}").get_json()["status"], "not_found")
        self.assertEqual(self.client.get(f"/api/annotation?path={b1}").get_json()["status"], "not_found")

        # Save distinct annotations for phong and minh
        save_c1 = self.client.post(
            "/api/annotation",
            json={
                "video_path": str(c1),
                "fps": 30.0,
                "duration_sec": 20.0,
                "events": [{"label": "B1", "start_sec": 5.0, "key_sec": 5.5, "end_sec": 6.0}],
            },
        )
        self.assertEqual(save_c1.status_code, 200)
        self.assertTrue((self.ann_dir / "phong" / "dot_cu" / "shared_name.json").exists())
        self.assertEqual(self.client.get(f"/api/annotation?path={b1}").get_json()["status"], "not_found")

        save_b1 = self.client.post(
            "/api/annotation",
            json={
                "video_path": str(b1),
                "fps": 30.0,
                "duration_sec": 20.0,
                "events": [
                    {"label": "B1", "start_sec": 1.0, "key_sec": 1.5, "end_sec": 2.0},
                    {"label": "B2", "start_sec": 2.5, "key_sec": 3.0, "end_sec": 3.5},
                ],
            },
        )
        self.assertEqual(save_b1.status_code, 200)
        self.assertTrue((self.ann_dir / "minh" / "dot_cu" / "shared_name.json").exists())

        vids_a = {v["name"]: v for v in self.client.get(f"/api/videos?folder={legacy_dir}").get_json()["videos"]}
        vids_b = {v["name"]: v for v in self.client.get(f"/api/videos?folder={self.video_dir / 'remote_queue' / 'minh'}").get_json()["videos"]}
        self.assertEqual(vids_a["shared_name.mp4"]["active_count"], 1)
        self.assertEqual(vids_b["shared_name.mp4"]["active_count"], 2)

        # 3. Uploading c1 with cleanup_local keeps dot_cu dir because c2 still resides inside it
        self.client.post("/api/remote/config", json={"server_url": "http://127.0.0.1:9999", "api_key": "test-key"})

        def fake_upload(self_client, clip_id, annotator_id, annotation, cleanup_local=False, local_video_path=None):
            if cleanup_local and local_video_path and Path(local_video_path).exists():
                Path(local_video_path).unlink()
            return {"clip": {"id": clip_id, "labelingStatus": "LABELED"}}

        with patch("tools.video_labeler.app.RemoteSyncClient.upload_label", new=fake_upload):
            up1 = self.client.post(
                "/api/remote/upload",
                json={
                    "clip_id": "c1",
                    "annotator_id": "ann-1",
                    "video_path": str(c1),
                    "confirm_incomplete": True,
                    "cleanup_local": True,
                },
            )
        self.assertEqual(up1.status_code, 200)
        self.assertFalse(c1.exists())
        self.assertTrue(cat_dir_a.exists())
        self.assertTrue(c2.exists())

        # 4. Invalid stems rejected on /api/annotation
        self.assertEqual(self.client.get("/api/annotation?path=..").status_code, 400)
        self.assertEqual(
            self.client.post(
                "/api/annotation",
                json={"video_path": "..", "fps": 30.0, "duration_sec": 20.0, "events": []},
            ).status_code,
            400,
        )

    def test_remote_pull_punctuation_only_category_name_folds_to_uncategorized(self):
        import time

        self.client.post("/api/remote/config", json={"server_url": "http://127.0.0.1:9999", "api_key": "test-key"})
        pull_payload = {
            "annotator": {"id": "ann-1", "displayName": "Nguyễn Văn A", "maxConcurrent": 5},
            "newlyAssignedCount": 1,
            "activeCount": 1,
            "quotaFull": False,
            "clips": [
                {
                    "id": "clip-punct",
                    "fileName": "punct_clip.mp4",
                    "categoryId": "cat-punct",
                    "categoryName": "!!!",
                    "hasLabel": True,
                    "annotationJson": {"video_name": "punct_clip.mp4", "fps": 30.0, "duration_sec": 10.0, "events": []},
                }
            ],
        }

        def fake_download(_self_client, _clip, dest_file, progress_cb=None):
            dest_file.parent.mkdir(parents=True, exist_ok=True)
            dest_file.write_bytes(b"PUNCT_VIDEO")
            if progress_cb:
                progress_cb(11, 11)
            return 11

        with patch("tools.video_labeler.app.RemoteSyncClient.pull_batch", return_value=pull_payload), patch(
            "tools.video_labeler.app.RemoteSyncClient.download_clip", new=fake_download
        ):
            pull_resp = self.client.post("/api/remote/pull", json={"annotator_id": "ann-1"})
            self.assertEqual(pull_resp.status_code, 200)
            job_id = pull_resp.get_json()["job_id"]
            prog = {}
            for _ in range(30):
                prog = self.client.get(f"/api/remote/pull_progress?job_id={job_id}").get_json()
                if prog.get("status") in ("finished", "failed"):
                    break
                time.sleep(0.05)

        self.assertEqual(prog.get("status"), "finished")
        self.assertTrue((self.video_dir / "remote_queue" / "nguyen_van_a" / "uncategorized" / "punct_clip.mp4").exists())
        self.assertTrue((self.ann_dir / "nguyen_van_a" / "uncategorized" / "punct_clip.json").exists())
        manifest = json.loads((self.root / "remote_manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["clips"]["clip-punct"]["category_slug"], "uncategorized")

    def test_annotator_folder_endpoint_creates_dir_and_persists_selection(self):
        bad = self.client.post("/api/remote/annotator_folder", json={"annotator_id": ""})
        self.assertEqual(bad.status_code, 400)

        resp = self.client.post(
            "/api/remote/annotator_folder",
            json={"annotator_id": "ann-42", "display_name": "Phạm Thị Đ"},
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["slug"], "pham_thi_d")
        self.assertNotIn("\\", data["folder"])
        self.assertTrue((self.video_dir / "remote_queue" / "pham_thi_d").is_dir())

        cfg = self.client.get("/api/remote/config").get_json()
        self.assertEqual(cfg["selected_annotator_id"], "ann-42")

    def test_pull_sends_local_clip_ids_tracks_bytes_and_marks_revoked_clips(self):
        import time

        q_a = self.video_dir / "remote_queue" / "nguyen_van_a" / "dot_cu"
        q_b = self.video_dir / "remote_queue" / "tran_van_b" / "dot_cu"
        q_a.mkdir(parents=True, exist_ok=True)
        q_b.mkdir(parents=True, exist_ok=True)

        f_keep = q_a / "keep.mp4"
        f_keep.write_bytes(b"KEEP")
        f_revoked = q_a / "already_revoked.mp4"
        f_revoked.write_bytes(b"REVOKED")
        f_part_only = q_a / "partial.mp4.part"
        f_part_only.write_bytes(b"PART")
        f_other = q_b / "other.mp4"
        f_other.write_bytes(b"OTHER")

        manifest_path = self.root / "remote_manifest.json"
        manifest_path.write_text(
            json.dumps({
                "clips": {
                    "clip-keep": {
                        "clip_id": "clip-keep",
                        "abs_path": str(f_keep).replace("\\", "/"),
                        "annotator_id": "ann-1",
                        "annotator_slug": "nguyen_van_a",
                        "sync_status": "pulled",
                    },
                    "clip-already-revoked": {
                        "clip_id": "clip-already-revoked",
                        "abs_path": str(f_revoked).replace("\\", "/"),
                        "annotator_id": "ann-1",
                        "annotator_slug": "nguyen_van_a",
                        "sync_status": "rejected_owner",
                    },
                    "clip-missing": {
                        "clip_id": "clip-missing",
                        "abs_path": str(q_a / "missing.mp4").replace("\\", "/"),
                        "annotator_id": "ann-1",
                        "annotator_slug": "nguyen_van_a",
                        "sync_status": "pulled",
                    },
                    "clip-part": {
                        "clip_id": "clip-part",
                        "abs_path": str(f_part_only).replace("\\", "/"),
                        "annotator_id": "ann-1",
                        "annotator_slug": "nguyen_van_a",
                        "sync_status": "pulled",
                    },
                    "clip-other": {
                        "clip_id": "clip-other",
                        "abs_path": str(f_other).replace("\\", "/"),
                        "annotator_id": "ann-2",
                        "annotator_slug": "tran_van_b",
                        "sync_status": "pulled",
                    },
                }
            }),
            encoding="utf-8",
        )

        self.client.post("/api/remote/config", json={"server_url": "http://127.0.0.1:9999", "api_key": "test-key"})
        seen_pull_args = []

        def fake_pull(_self_client, annotator_id, local_clip_ids=None):
            seen_pull_args.append((annotator_id, list(local_clip_ids or [])))
            return {
                "annotator": {"id": "ann-1", "displayName": "Nguyễn Văn A", "maxConcurrent": 5},
                "newlyAssignedCount": 1,
                "activeCount": 1,
                "quotaFull": False,
                "revokedClips": [
                    {"id": "clip-keep", "assignedAnnotatorName": "Trần Văn B"},
                ],
                "clips": [
                    {
                        "id": "clip-new",
                        "fileName": "new.mp4",
                        "categoryId": "cat-1",
                        "categoryName": "ĐỢT CŨ",
                        "fileSizeBytes": 200,
                        "hasLabel": False,
                    }
                ],
            }

        def fake_dl(_self_client, _clip, dest_file, progress_cb=None):
            dest_file.parent.mkdir(parents=True, exist_ok=True)
            if progress_cb:
                progress_cb(100, 200)
                progress_cb(200, 200)
            dest_file.write_bytes(b"X" * 200)
            return 200

        with patch("tools.video_labeler.app.RemoteSyncClient.pull_batch", new=fake_pull), patch(
            "tools.video_labeler.app.RemoteSyncClient.download_clip", new=fake_dl
        ):
            pull_resp = self.client.post(
                "/api/remote/pull",
                json={"annotator_id": "ann-1", "display_name": "Nguyễn Văn A"},
            )
            self.assertEqual(pull_resp.status_code, 200)
            job_id = pull_resp.get_json()["job_id"]
            prog = {}
            for _ in range(40):
                prog = self.client.get(f"/api/remote/pull_progress?job_id={job_id}").get_json()
                if prog.get("status") in ("finished", "failed"):
                    break
                time.sleep(0.05)

        self.assertEqual(seen_pull_args, [("ann-1", ["clip-keep"])])
        self.assertEqual(prog["status"], "finished")
        self.assertEqual(prog["revoked_count"], 1)
        self.assertEqual(prog["total_bytes"], 200)
        self.assertEqual(prog["downloaded_bytes"], 200)

        final_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(final_manifest["clips"]["clip-keep"]["sync_status"], "rejected_owner")
        self.assertEqual(final_manifest["clips"]["clip-keep"]["owner_error"], "Video đã thuộc người khác (Trần Văn B)")
        self.assertEqual(final_manifest["clips"]["clip-new"]["annotator_slug"], "nguyen_van_a")

    def test_upload_and_batch_handle_409_rejected_owner_and_cleanup_local_keeps_json(self):
        from tools.video_labeler.remote_sync import HttpSyncError

        q_dir = self.video_dir / "remote_queue" / "phong" / "dot_cu"
        q_dir.mkdir(parents=True, exist_ok=True)
        v1 = q_dir / "v1.mp4"
        v2 = q_dir / "v2.mp4"
        v1.write_bytes(b"V1")
        v2.write_bytes(b"V2")

        ann_sub = self.ann_dir / "phong" / "dot_cu"
        ann_sub.mkdir(parents=True, exist_ok=True)
        j1 = ann_sub / "v1.json"
        j2 = ann_sub / "v2.json"
        for j, name in [(j1, "v1.mp4"), (j2, "v2.mp4")]:
            j.write_text(
                json.dumps({
                    "video_name": name,
                    "fps": 30.0,
                    "duration_sec": 20.0,
                    "events": [{"label": "B1", "start_sec": 1.0, "key_sec": 2.0, "end_sec": 3.0}],
                }),
                encoding="utf-8",
            )

        manifest_path = self.root / "remote_manifest.json"
        manifest_path.write_text(
            json.dumps({
                "clips": {
                    "c-1": {
                        "clip_id": "c-1",
                        "abs_path": str(v1).replace("\\", "/"),
                        "annotator_id": "ann-phong",
                        "annotator_slug": "phong",
                        "category_slug": "dot_cu",
                        "sync_status": "pulled",
                    },
                    "c-2": {
                        "clip_id": "c-2",
                        "abs_path": str(v2).replace("\\", "/"),
                        "annotator_id": "ann-phong",
                        "annotator_slug": "phong",
                        "category_slug": "dot_cu",
                        "sync_status": "pulled",
                    },
                }
            }),
            encoding="utf-8",
        )
        self.client.post("/api/remote/config", json={"server_url": "http://127.0.0.1:9999", "api_key": "test-key"})

        def fake_upload(_self_client, clip_id, annotator_id, annotation, cleanup_local=False, local_video_path=None):
            if clip_id == "c-1":
                raise HttpSyncError(409, "HTTP 409: Video đã thuộc người khác")
            if cleanup_local and local_video_path and Path(local_video_path).exists():
                Path(local_video_path).unlink()
            return {"clip": {"id": clip_id, "labelingStatus": "LABELED"}}

        with patch("tools.video_labeler.app.RemoteSyncClient.upload_label", new=fake_upload):
            r_single = self.client.post(
                "/api/remote/upload",
                json={
                    "clip_id": "c-1",
                    "annotator_id": "ann-phong",
                    "video_path": str(v1),
                    "confirm_incomplete": True,
                    "cleanup_local": True,
                },
            )
            self.assertEqual(r_single.status_code, 409)
            self.assertTrue(r_single.get_json()["rejected_owner"])
            self.assertTrue(v1.exists())
            self.assertTrue(j1.exists())

            r_batch = self.client.post(
                "/api/remote/upload_batch",
                json={
                    "annotator_id": "ann-phong",
                    "confirm_incomplete": True,
                    "cleanup_local": True,
                    "items": [
                        {"clip_id": "c-1", "video_path": str(v1)},
                        {"clip_id": "c-2", "video_path": str(v2)},
                    ],
                },
            )
            self.assertEqual(r_batch.status_code, 200)
            res_map = {r["clip_id"]: r for r in r_batch.get_json()["results"]}
            self.assertEqual(res_map["c-1"]["status"], "rejected_owner")
            self.assertEqual(res_map["c-2"]["status"], "uploaded")
            self.assertFalse(v2.exists())
            self.assertTrue(v1.exists())
            self.assertTrue(j1.exists())

        manifest_mid = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest_mid["clips"]["c-1"]["sync_status"], "rejected_owner")
        self.assertIn("409", manifest_mid["clips"]["c-1"]["owner_error"])
        self.assertEqual(manifest_mid["clips"]["c-2"]["sync_status"], "uploaded")

        # Cleanup local with clip_id only deletes v1, removes empty dot_cu dir, keeps phong root and j1
        r_clean = self.client.post("/api/remote/cleanup_local", json={"clip_id": "c-1"})
        self.assertEqual(r_clean.status_code, 200)
        self.assertTrue(r_clean.get_json()["deleted"])
        self.assertFalse(v1.exists())
        self.assertFalse(q_dir.exists())
        self.assertTrue((self.video_dir / "remote_queue" / "phong").exists())
        self.assertTrue(j1.exists())
        manifest_final = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertNotIn("c-1", manifest_final["clips"])

        # Cleanup local refuses deleting non-queue files
        r_safe = self.client.post(
            "/api/remote/cleanup_local",
            json={"clip_id": "local-x", "video_path": str(self.sample_video)},
        )
        self.assertEqual(r_safe.status_code, 200)
        self.assertFalse(r_safe.get_json()["deleted"])
        self.assertTrue(self.sample_video.exists())

    def test_same_machine_transfer_a_to_b_preserves_both_manifest_entries(self):
        import time
        from tools.video_labeler.remote_sync import HttpSyncError

        self.client.post("/api/remote/config", json={"server_url": "http://127.0.0.1:9999", "api_key": "test-key"})

        def fake_pull(_self_client, annotator_id, local_clip_ids=None):
            display = "Nguyễn Văn A" if annotator_id == "ann-a" else "Trần Văn B"
            return {
                "annotator": {"id": annotator_id, "displayName": display, "maxConcurrent": 5},
                "newlyAssignedCount": 1,
                "activeCount": 1,
                "quotaFull": False,
                "clips": [
                    {
                        "id": "clip-shared",
                        "fileName": "shared.mp4",
                        "categoryId": "cat-dot-cu",
                        "categoryName": "ĐỢT CŨ",
                        "fileSizeBytes": 120,
                        "hasLabel": False,
                    }
                ],
            }

        def fake_dl(_self_client, _clip, dest_file, progress_cb=None):
            dest_file.parent.mkdir(parents=True, exist_ok=True)
            if progress_cb:
                progress_cb(120, 120)
            dest_file.write_bytes(b"X" * 120)
            return 120

        def pull_and_wait(ann_id, disp_name):
            resp = self.client.post("/api/remote/pull", json={"annotator_id": ann_id, "display_name": disp_name})
            self.assertEqual(resp.status_code, 200)
            jid = resp.get_json()["job_id"]
            prog = {}
            for _ in range(40):
                prog = self.client.get(f"/api/remote/pull_progress?job_id={jid}").get_json()
                if prog.get("status") in ("finished", "failed"):
                    break
                time.sleep(0.05)
            self.assertEqual(prog.get("status"), "finished")
            return prog["folder"]

        with patch("tools.video_labeler.app.RemoteSyncClient.pull_batch", new=fake_pull), patch(
            "tools.video_labeler.app.RemoteSyncClient.download_clip", new=fake_dl
        ):
            folder_a = pull_and_wait("ann-a", "Nguyễn Văn A")
            folder_b = pull_and_wait("ann-b", "Trần Văn B")

        manifest_path = self.root / "remote_manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertIn("clip-shared", manifest["clips"])
        self.assertIn("ann-b::clip-shared", manifest["clips"])
        self.assertEqual(manifest["clips"]["clip-shared"]["annotator_id"], "ann-a")
        self.assertEqual(manifest["clips"]["ann-b::clip-shared"]["annotator_id"], "ann-b")

        vids_a = self.client.get(f"/api/videos?folder={folder_a}").get_json()["videos"]
        vids_b = self.client.get(f"/api/videos?folder={folder_b}").get_json()["videos"]
        self.assertEqual(len(vids_a), 1)
        self.assertEqual(len(vids_b), 1)
        self.assertEqual(vids_a[0]["remote_meta"]["annotator_id"], "ann-a")
        self.assertEqual(vids_b[0]["remote_meta"]["annotator_id"], "ann-b")

        path_a = vids_a[0]["rel_path"]
        path_b = vids_b[0]["rel_path"]
        self.client.post(
            "/api/annotation",
            json={
                "video_path": path_a,
                "fps": 30.0,
                "duration_sec": 20.0,
                "events": [{"label": "B1", "start_sec": 1.0, "key_sec": 1.5, "end_sec": 2.0}],
            },
        )
        self.client.post(
            "/api/annotation",
            json={
                "video_path": path_b,
                "fps": 30.0,
                "duration_sec": 20.0,
                "events": [{"label": "B1", "start_sec": 2.0, "key_sec": 2.5, "end_sec": 3.0}],
            },
        )

        # Annotator A gets 409 on upload -> ONLY A's entry is marked rejected_owner while B stays pulled
        def fake_upload_409(_self_client, clip_id, annotator_id, annotation, cleanup_local=False, local_video_path=None):
            raise HttpSyncError(409, "HTTP 409: Video thuộc Trần Văn B")

        with patch("tools.video_labeler.app.RemoteSyncClient.upload_label", new=fake_upload_409):
            up_a = self.client.post(
                "/api/remote/upload",
                json={
                    "clip_id": "clip-shared",
                    "annotator_id": "ann-a",
                    "video_path": path_a,
                    "confirm_incomplete": True,
                },
            )
        self.assertEqual(up_a.status_code, 409)
        manifest_after_409 = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest_after_409["clips"]["clip-shared"]["sync_status"], "rejected_owner")
        self.assertEqual(manifest_after_409["clips"]["ann-b::clip-shared"]["sync_status"], "pulled")

        # Cleanup local for A removes ONLY A's video and A's manifest entry, leaving B intact
        clean_a = self.client.post(
            "/api/remote/cleanup_local",
            json={"clip_id": "clip-shared", "video_path": path_a},
        )
        self.assertEqual(clean_a.status_code, 200)
        self.assertTrue(clean_a.get_json()["deleted"])
        self.assertFalse(Path(vids_a[0]["abs_path"]).exists())
        self.assertTrue(Path(vids_b[0]["abs_path"]).exists())

        manifest_after_clean = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertNotIn("clip-shared", manifest_after_clean["clips"])
        self.assertIn("ann-b::clip-shared", manifest_after_clean["clips"])
        self.assertEqual(manifest_after_clean["clips"]["ann-b::clip-shared"]["sync_status"], "pulled")

        vids_b_after = self.client.get(f"/api/videos?folder={folder_b}").get_json()["videos"]
        self.assertEqual(len(vids_b_after), 1)
        self.assertEqual(vids_b_after[0]["remote_meta"]["annotator_id"], "ann-b")
        self.assertEqual(vids_b_after[0]["remote_meta"]["sync_status"], "pulled")

    def test_annotation_autosave_vs_manual_confirm_status_rules(self):
        # 1. Auto-save (confirmed=False) with 1 step -> in_progress
        r_auto1 = self.client.post(
            "/api/annotation",
            json={
                "video_path": str(self.sample_video),
                "fps": 30.0,
                "duration_sec": 30.0,
                "confirmed": False,
                "events": [{"label": "B1", "start_sec": 1.0, "key_sec": 1.5, "end_sec": 2.0}],
            },
        )
        self.assertEqual(r_auto1.status_code, 200)
        d_auto1 = r_auto1.get_json()
        self.assertFalse(d_auto1["confirmed"])
        self.assertEqual(d_auto1["annotation_status"], "in_progress")
        self.assertEqual(d_auto1["active_count"], 1)

        saved_json = json.loads((self.ann_dir / "sample.json").read_text(encoding="utf-8"))
        self.assertIs(saved_json["confirmed"], False)

        vids1 = self.client.get("/api/videos").get_json()["videos"]
        self.assertEqual(vids1[0]["status"], "in_progress")
        self.assertFalse(vids1[0]["confirmed"])

        get1 = self.client.get(f"/api/annotation?path={self.sample_video}").get_json()
        self.assertFalse(get1["confirmed"])
        self.assertEqual(get1["annotation_status"], "in_progress")

        # 2. Auto-save (confirmed=False) with 9 steps -> STILL in_progress (must NOT become annotated)
        nine_events = [
            {"label": f"B{i}", "start_sec": float(i * 2), "key_sec": float(i * 2) + 0.5, "end_sec": float(i * 2) + 1.0}
            for i in range(1, 10)
        ]
        r_auto9 = self.client.post(
            "/api/annotation",
            json={
                "video_path": str(self.sample_video),
                "fps": 30.0,
                "duration_sec": 30.0,
                "confirmed": False,
                "events": nine_events,
            },
        )
        self.assertEqual(r_auto9.status_code, 200)
        self.assertFalse(r_auto9.get_json()["confirmed"])
        self.assertEqual(r_auto9.get_json()["annotation_status"], "in_progress")
        vids9 = self.client.get("/api/videos").get_json()["videos"]
        self.assertEqual(vids9[0]["status"], "in_progress")

        # 3. Manual confirm (confirmed=True) with only 1 step -> annotated!
        r_conf1 = self.client.post(
            "/api/annotation",
            json={
                "video_path": str(self.sample_video),
                "fps": 30.0,
                "duration_sec": 30.0,
                "confirmed": True,
                "events": [{"label": "B1", "start_sec": 1.0, "key_sec": 1.5, "end_sec": 2.0}],
            },
        )
        self.assertEqual(r_conf1.status_code, 200)
        d_conf1 = r_conf1.get_json()
        self.assertTrue(d_conf1["confirmed"])
        self.assertEqual(d_conf1["annotation_status"], "annotated")
        self.assertEqual(d_conf1["active_count"], 1)

        vids_conf = self.client.get("/api/videos").get_json()["videos"]
        self.assertEqual(vids_conf[0]["status"], "annotated")
        self.assertTrue(vids_conf[0]["confirmed"])

        get_conf = self.client.get(f"/api/annotation?path={self.sample_video}").get_json()
        self.assertTrue(get_conf["confirmed"])
        self.assertEqual(get_conf["annotation_status"], "annotated")

        # 4. Manual confirm with 0 active steps -> confirmed=False, not_annotated
        r_conf0 = self.client.post(
            "/api/annotation",
            json={
                "video_path": str(self.sample_video),
                "fps": 30.0,
                "duration_sec": 30.0,
                "confirmed": True,
                "events": [],
            },
        )
        self.assertEqual(r_conf0.status_code, 200)
        self.assertFalse(r_conf0.get_json()["confirmed"])
        self.assertEqual(r_conf0.get_json()["annotation_status"], "not_annotated")
        self.assertEqual(self.client.get("/api/videos").get_json()["videos"][0]["status"], "not_annotated")

        # 5. Confirm then subsequent auto-save (confirmed=False) -> reverts back to in_progress
        self.client.post(
            "/api/annotation",
            json={
                "video_path": str(self.sample_video),
                "fps": 30.0,
                "duration_sec": 30.0,
                "confirmed": True,
                "events": [{"label": "B1", "start_sec": 1.0, "key_sec": 1.5, "end_sec": 2.0}],
            },
        )
        self.assertEqual(self.client.get("/api/videos").get_json()["videos"][0]["status"], "annotated")
        self.client.post(
            "/api/annotation",
            json={
                "video_path": str(self.sample_video),
                "fps": 30.0,
                "duration_sec": 30.0,
                "confirmed": False,
                "events": [
                    {"label": "B1", "start_sec": 1.0, "key_sec": 1.5, "end_sec": 2.0},
                    {"label": "B2", "start_sec": 3.0, "key_sec": 3.5, "end_sec": 4.0},
                ],
            },
        )
        vids_reverted = self.client.get("/api/videos").get_json()["videos"]
        self.assertEqual(vids_reverted[0]["status"], "in_progress")
        self.assertFalse(vids_reverted[0]["confirmed"])

        # 6. Legacy JSON files without "confirmed" key -> >=8 steps annotated, 1..7 steps in_progress
        (self.ann_dir / "sample.json").write_text(
            json.dumps({"video_name": "sample.mp4", "fps": 30.0, "duration_sec": 30.0, "events": nine_events[:8]}),
            encoding="utf-8",
        )
        vids_leg8 = self.client.get("/api/videos").get_json()["videos"]
        self.assertEqual(vids_leg8[0]["status"], "annotated")
        self.assertTrue(vids_leg8[0]["confirmed"])

        (self.ann_dir / "sample.json").write_text(
            json.dumps({"video_name": "sample.mp4", "fps": 30.0, "duration_sec": 30.0, "events": nine_events[:2]}),
            encoding="utf-8",
        )
        vids_leg2 = self.client.get("/api/videos").get_json()["videos"]
        self.assertEqual(vids_leg2[0]["status"], "in_progress")
        self.assertFalse(vids_leg2[0]["confirmed"])

    def test_report_broken_conflicts_cleanup_and_proxy_removal(self):
        from tools.video_labeler.remote_sync import HttpSyncError
        from tools.video_labeler.video_proxy import get_proxy_path

        cache_dir = self.root / "proxies"
        q_dir = self.video_dir / "remote_queue" / "phong" / "dot_cu"
        q_dir.mkdir(parents=True, exist_ok=True)
        v_broken = q_dir / "broken.mp4"
        v_broken.write_bytes(b"BROKEN_VIDEO")
        proxy_broken = get_proxy_path(v_broken, cache_dir)
        proxy_broken.parent.mkdir(parents=True, exist_ok=True)
        proxy_broken.write_bytes(b"PROXY_BROKEN")

        manifest_path = self.root / "remote_manifest.json"
        manifest_path.write_text(
            json.dumps({
                "clips": {
                    "c-broken": {
                        "clip_id": "c-broken",
                        "abs_path": str(v_broken).replace("\\", "/"),
                        "annotator_id": "ann-phong",
                        "annotator_slug": "phong",
                        "category_slug": "dot_cu",
                        "sync_status": "pulled",
                    }
                }
            }),
            encoding="utf-8",
        )
        self.client.post("/api/remote/config", json={"server_url": "http://127.0.0.1:9999", "api_key": "test-key"})

        # Validation errors
        self.assertEqual(self.client.post("/api/remote/report_broken", json={}).status_code, 400)
        self.assertEqual(
            self.client.post(
                "/api/remote/report_broken",
                json={"clip_id": "c-broken", "annotator_id": "ann-phong", "video_path": str(v_broken), "reason": "BAD"},
            ).status_code,
            400,
        )

        # 200 without cleanup marks reported_broken and keeps video + proxy
        with patch(
            "tools.video_labeler.app.RemoteSyncClient.report_broken_clip",
            return_value={"clip": {"id": "c-broken", "labelingStatus": "BROKEN"}},
        ):
            r_keep = self.client.post(
                "/api/remote/report_broken",
                json={
                    "clip_id": "c-broken",
                    "annotator_id": "ann-phong",
                    "video_path": str(v_broken),
                    "reason": "BLACK_SCREEN_CODEC",
                    "note": "den man hinh",
                    "cleanup_local": False,
                },
            )
        self.assertEqual(r_keep.status_code, 200)
        self.assertFalse(r_keep.get_json()["cleaned_local"])
        self.assertTrue(v_broken.exists())
        self.assertTrue(proxy_broken.exists())
        m_after = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(m_after["clips"]["c-broken"]["sync_status"], "reported_broken")
        self.assertEqual(m_after["clips"]["c-broken"]["broken_reason"], "BLACK_SCREEN_CODEC")
        self.assertEqual(m_after["clips"]["c-broken"]["broken_note"], "den man hinh")

        # 409 CLIP_ALREADY_LABELED does NOT mark rejected_owner
        with patch(
            "tools.video_labeler.app.RemoteSyncClient.report_broken_clip",
            side_effect=HttpSyncError(409, "HTTP 409: Đã gán", error_code="CLIP_ALREADY_LABELED"),
        ):
            r_labeled = self.client.post(
                "/api/remote/report_broken",
                json={
                    "clip_id": "c-broken",
                    "annotator_id": "ann-phong",
                    "video_path": str(v_broken),
                    "reason": "CORRUPTED_FILE",
                },
            )
        self.assertEqual(r_labeled.status_code, 409)
        self.assertEqual(r_labeled.get_json()["error_code"], "CLIP_ALREADY_LABELED")
        self.assertFalse(r_labeled.get_json()["rejected_owner"])
        m_lab = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(m_lab["clips"]["c-broken"]["sync_status"], "reported_broken")

        # 409 CLIP_ALREADY_BROKEN returns already_broken=True
        with patch(
            "tools.video_labeler.app.RemoteSyncClient.report_broken_clip",
            side_effect=HttpSyncError(409, "HTTP 409: Đã báo lỗi", error_code="CLIP_ALREADY_BROKEN"),
        ):
            r_ab = self.client.post(
                "/api/remote/report_broken",
                json={
                    "clip_id": "c-broken",
                    "annotator_id": "ann-phong",
                    "video_path": str(v_broken),
                    "reason": "CORRUPTED_FILE",
                },
            )
        self.assertEqual(r_ab.status_code, 409)
        self.assertTrue(r_ab.get_json()["already_broken"])
        self.assertFalse(r_ab.get_json()["rejected_owner"])

        # 409 CLIP_OWNED_BY_OTHER marks rejected_owner
        with patch(
            "tools.video_labeler.app.RemoteSyncClient.report_broken_clip",
            side_effect=HttpSyncError(409, "HTTP 409: Người khác giữ", error_code="CLIP_OWNED_BY_OTHER"),
        ):
            r_own = self.client.post(
                "/api/remote/report_broken",
                json={
                    "clip_id": "c-broken",
                    "annotator_id": "ann-phong",
                    "video_path": str(v_broken),
                    "reason": "CORRUPTED_FILE",
                },
            )
        self.assertEqual(r_own.status_code, 409)
        self.assertTrue(r_own.get_json()["rejected_owner"])
        self.assertEqual(r_own.get_json()["error_code"], "CLIP_OWNED_BY_OTHER")
        m_own = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(m_own["clips"]["c-broken"]["sync_status"], "rejected_owner")

        # 200 with cleanup deletes local video, cached proxy, empty category dir, and manifest entry
        def fake_report_clean(_self, clip_id, annotator_id, reason, note="", cleanup_local=False, local_video_path=None):
            if cleanup_local and local_video_path and Path(local_video_path).exists():
                Path(local_video_path).unlink()
            return {"clip": {"id": clip_id, "labelingStatus": "BROKEN"}}

        with patch("tools.video_labeler.app.RemoteSyncClient.report_broken_clip", new=fake_report_clean):
            r_clean = self.client.post(
                "/api/remote/report_broken",
                json={
                    "clip_id": "c-broken",
                    "annotator_id": "ann-phong",
                    "video_path": str(v_broken),
                    "reason": "WRONG_CONTENT",
                    "cleanup_local": True,
                },
            )
        self.assertEqual(r_clean.status_code, 200)
        self.assertTrue(r_clean.get_json()["cleaned_local"])
        self.assertFalse(v_broken.exists())
        self.assertFalse(proxy_broken.exists())
        self.assertFalse(q_dir.exists())
        m_clean = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertNotIn("c-broken", m_clean["clips"])

        # Proxy cleanup on cleanup_local, release, upload, upload_batch
        for idx, action in enumerate(("cleanup_local", "release", "upload", "upload_batch")):
            q_dir.mkdir(parents=True, exist_ok=True)
            vp = q_dir / f"{action}_{idx}.mp4"
            vp.write_bytes(f"VID_{action}".encode("utf-8"))
            px = get_proxy_path(vp, cache_dir)
            px.write_bytes(b"PROXY")
            if action in ("upload", "upload_batch"):
                ann_sub = self.ann_dir / "phong" / "dot_cu"
                ann_sub.mkdir(parents=True, exist_ok=True)
                (ann_sub / f"{action}_{idx}.json").write_text(
                    json.dumps({
                        "video_name": vp.name,
                        "fps": 30.0,
                        "duration_sec": 20.0,
                        "events": [{"label": "B1", "start_sec": 1.0, "key_sec": 1.5, "end_sec": 2.0}],
                    }),
                    encoding="utf-8",
                )
            if action == "cleanup_local":
                self.client.post("/api/remote/cleanup_local", json={"clip_id": f"c-{idx}", "video_path": str(vp)})
            elif action == "release":
                with patch("tools.video_labeler.app.RemoteSyncClient.release_clip", return_value={"clip": {}}):
                    self.client.post(
                        "/api/remote/release",
                        json={"clip_id": f"c-{idx}", "annotator_id": "ann-phong", "video_path": str(vp)},
                    )
            else:
                def _fake_up(_self, cid, aid, ann, cleanup_local=False, local_video_path=None):
                    if cleanup_local and local_video_path and Path(local_video_path).exists():
                        Path(local_video_path).unlink()
                    return {"clip": {"id": cid}}

                with patch("tools.video_labeler.app.RemoteSyncClient.upload_label", new=_fake_up):
                    if action == "upload":
                        self.client.post(
                            "/api/remote/upload",
                            json={
                                "clip_id": f"c-{idx}",
                                "annotator_id": "ann-phong",
                                "video_path": str(vp),
                                "confirm_incomplete": True,
                                "cleanup_local": True,
                            },
                        )
                    else:
                        self.client.post(
                            "/api/remote/upload_batch",
                            json={
                                "annotator_id": "ann-phong",
                                "confirm_incomplete": True,
                                "cleanup_local": True,
                                "items": [{"clip_id": f"c-{idx}", "video_path": str(vp)}],
                            },
                        )
            self.assertFalse(vp.exists(), action)
            self.assertFalse(px.exists(), action)

    def test_pull_revoked_clips_marks_broken_separately_from_rejected_owner(self):
        import time

        q_a = self.video_dir / "remote_queue" / "nguyen_van_a" / "dot_cu"
        q_a.mkdir(parents=True, exist_ok=True)
        f_broken = q_a / "b.mp4"
        f_other = q_a / "o.mp4"
        f_broken.write_bytes(b"B")
        f_other.write_bytes(b"O")

        manifest_path = self.root / "remote_manifest.json"
        manifest_path.write_text(
            json.dumps({
                "clips": {
                    "clip-b": {
                        "clip_id": "clip-b",
                        "abs_path": str(f_broken).replace("\\", "/"),
                        "annotator_id": "ann-1",
                        "annotator_slug": "nguyen_van_a",
                        "sync_status": "pulled",
                    },
                    "clip-o": {
                        "clip_id": "clip-o",
                        "abs_path": str(f_other).replace("\\", "/"),
                        "annotator_id": "ann-1",
                        "annotator_slug": "nguyen_van_a",
                        "sync_status": "pulled",
                    },
                }
            }),
            encoding="utf-8",
        )
        self.client.post("/api/remote/config", json={"server_url": "http://127.0.0.1:9999", "api_key": "test-key"})

        def fake_pull(_self, annotator_id, local_clip_ids=None):
            return {
                "annotator": {"id": "ann-1", "displayName": "Nguyễn Văn A", "maxConcurrent": 5},
                "newlyAssignedCount": 0,
                "activeCount": 0,
                "quotaFull": False,
                "revokedClips": [
                    {"id": "clip-b", "status": "BROKEN", "brokenReason": "CORRUPTED_FILE"},
                    {"id": "clip-o", "assignedAnnotatorName": "Trần Văn B"},
                ],
                "clips": [],
            }

        with patch("tools.video_labeler.app.RemoteSyncClient.pull_batch", new=fake_pull):
            resp = self.client.post("/api/remote/pull", json={"annotator_id": "ann-1"})
            self.assertEqual(resp.status_code, 200)
            jid = resp.get_json()["job_id"]
            prog = self.client.get(f"/api/remote/pull_progress?job_id={jid}").get_json()
            self.assertEqual(prog["status"], "finished")

        final_m = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(final_m["clips"]["clip-b"]["sync_status"], "reported_broken")
        self.assertEqual(final_m["clips"]["clip-b"]["broken_reason"], "CORRUPTED_FILE")
        self.assertEqual(final_m["clips"]["clip-b"]["owner_error"], "Video đã được đánh dấu báo lỗi trên Web.")
        self.assertEqual(final_m["clips"]["clip-o"]["sync_status"], "rejected_owner")
        self.assertEqual(final_m["clips"]["clip-o"]["owner_error"], "Video đã thuộc người khác (Trần Văn B)")

    def test_locked_file_cleanup_local_keeps_manifest_and_reports_false(self):
        from tools.video_labeler.video_proxy import get_proxy_path

        cache_dir = self.root / "proxies"
        q_dir = self.video_dir / "remote_queue" / "phong" / "dot_cu"
        q_dir.mkdir(parents=True, exist_ok=True)
        locked_v = q_dir / "locked.mp4"
        locked_v.write_bytes(b"LOCKED_BYTES")
        locked_px = get_proxy_path(locked_v, cache_dir)
        locked_px.parent.mkdir(parents=True, exist_ok=True)
        locked_px.write_bytes(b"LOCKED_PROXY")

        ann_sub = self.ann_dir / "phong" / "dot_cu"
        ann_sub.mkdir(parents=True, exist_ok=True)
        (ann_sub / "locked.json").write_text(
            json.dumps({
                "video_name": "locked.mp4",
                "fps": 30.0,
                "duration_sec": 20.0,
                "events": [{"label": "B1", "start_sec": 1.0, "key_sec": 1.5, "end_sec": 2.0}],
            }),
            encoding="utf-8",
        )
        manifest_path = self.root / "remote_manifest.json"
        manifest_path.write_text(
            json.dumps({
                "clips": {
                    "c-lock": {
                        "clip_id": "c-lock",
                        "abs_path": str(locked_v).replace("\\", "/"),
                        "annotator_id": "ann-phong",
                        "annotator_slug": "phong",
                        "category_slug": "dot_cu",
                        "sync_status": "pulled",
                    }
                }
            }),
            encoding="utf-8",
        )
        self.client.post("/api/remote/config", json={"server_url": "http://127.0.0.1:9999", "api_key": "test-key"})

        # Simulate Windows PermissionError swallowed during unlink -> file still exists
        with patch(
            "tools.video_labeler.app.RemoteSyncClient.report_broken_clip",
            return_value={"clip": {"id": "c-lock", "labelingStatus": "BROKEN"}},
        ):
            r_rb = self.client.post(
                "/api/remote/report_broken",
                json={
                    "clip_id": "c-lock",
                    "annotator_id": "ann-phong",
                    "video_path": str(locked_v),
                    "reason": "BLACK_SCREEN_CODEC",
                    "note": "dang mo",
                    "cleanup_local": True,
                },
            )
        self.assertEqual(r_rb.status_code, 200)
        self.assertFalse(r_rb.get_json()["cleaned_local"])
        self.assertTrue(locked_v.exists())
        self.assertTrue(locked_px.exists())
        m_rb = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertIn("c-lock", m_rb["clips"])
        self.assertEqual(m_rb["clips"]["c-lock"]["sync_status"], "reported_broken")
        self.assertEqual(m_rb["clips"]["c-lock"]["broken_reason"], "BLACK_SCREEN_CODEC")

        with patch(
            "tools.video_labeler.app.RemoteSyncClient.upload_label",
            return_value={"clip": {"id": "c-lock", "labelingStatus": "LABELED"}},
        ):
            r_up = self.client.post(
                "/api/remote/upload",
                json={
                    "clip_id": "c-lock",
                    "annotator_id": "ann-phong",
                    "video_path": str(locked_v),
                    "confirm_incomplete": True,
                    "cleanup_local": True,
                },
            )
            r_batch = self.client.post(
                "/api/remote/upload_batch",
                json={
                    "annotator_id": "ann-phong",
                    "confirm_incomplete": True,
                    "cleanup_local": True,
                    "items": [{"clip_id": "c-lock", "video_path": str(locked_v)}],
                },
            )
        self.assertEqual(r_up.status_code, 200)
        self.assertFalse(r_up.get_json()["cleaned_local"])
        self.assertEqual(r_batch.status_code, 200)
        self.assertFalse(r_batch.get_json()["results"][0]["cleaned_local"])
        self.assertTrue(locked_v.exists())
        self.assertTrue(locked_px.exists())
        m_up = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(m_up["clips"]["c-lock"]["sync_status"], "uploaded")

    def test_server_mode_isolation_and_720p_proxy_defaults(self):
        from tools.video_labeler.video_proxy import get_proxy_path, probe_video_codec

        cfg_path = self.root / "srv_remote_config.json"
        cfg_path.write_text(
            json.dumps({
                "server_url": "https://kttcfc.io.vn",
                "api_key": "server-secret-123",
                "selected_annotator_id": "",
                "cleanup_after_upload": False,
            }),
            encoding="utf-8",
        )
        srv_app = create_app({
            "TESTING": True,
            "SERVER_MODE": True,
            "PROXY_QUALITY": "720p",
            "ANNOTATION_DIR": str(self.ann_dir),
            "CUT_CLIPS_DIR": str(self.cuts_dir),
            "PROXY_CACHE_DIR": str(self.root / "proxies"),
            "DEFAULT_VIDEO_DIR": str(self.video_dir),
            "REMOTE_CONFIG_PATH": str(cfg_path),
            "REMOTE_MANIFEST_PATH": str(self.root / "srv_manifest.json"),
        })
        srv_client = srv_app.test_client()

        # 1. Health endpoint exposes mode & quality
        r_health = srv_client.get("/api/health")
        self.assertEqual(r_health.status_code, 200)
        self.assertEqual(r_health.get_json(), {"ok": True, "server_mode": True, "proxy_quality": "720p"})

        # 2. Config GET returns masked key + server_mode; POST rejects changing server_url/api_key
        r_cfg = srv_client.get("/api/remote/config")
        self.assertEqual(r_cfg.status_code, 200)
        d_cfg = r_cfg.get_json()
        self.assertTrue(d_cfg["server_mode"])
        self.assertEqual(d_cfg["proxy_quality"], "720p")
        self.assertNotIn("server-secret-123", json.dumps(d_cfg))

        self.assertEqual(
            srv_client.post("/api/remote/config", json={"server_url": "http://evil"}).status_code,
            403,
        )
        self.assertEqual(
            srv_client.post("/api/remote/config", json={"api_key": "hijacked"}).status_code,
            403,
        )

        # 3. annotator_folder does NOT persist selected_annotator_id into shared remote_config.json
        r_dir = srv_client.post(
            "/api/remote/annotator_folder",
            json={"annotator_id": "ann-1", "display_name": "Anh Nhân"},
        )
        self.assertEqual(r_dir.status_code, 200)
        saved_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        self.assertEqual(saved_cfg["selected_annotator_id"], "")

        # 4. /api/videos rejects absolute paths outside BASE_DIR in server mode
        r_outside = srv_client.get(f"/api/videos?folder={self.root}")
        self.assertEqual(r_outside.status_code, 403)

        # 5. 720p proxy cache key differs from original, and probe marks needs_proxy=True for 720p
        p_orig = get_proxy_path(self.sample_video, self.root / "proxies", quality="original")
        p_720 = get_proxy_path(self.sample_video, self.root / "proxies", quality="720p")
        self.assertNotEqual(p_orig, p_720)
        fake_stderr = "Stream #0:0(und): Video: h264 (High) (avc1 / 0x31637661), yuv420p(tv, bt709), 1280x720, 30 fps\n"
        with patch("tools.video_labeler.video_proxy.subprocess.run") as mock_run:
            mock_run.return_value.stderr = fake_stderr
            probe_720 = probe_video_codec(self.sample_video, quality="720p")
        self.assertTrue(probe_720["needs_proxy"])
        self.assertIn("quality:720p", probe_720["reasons"])


if __name__ == "__main__":
    unittest.main()

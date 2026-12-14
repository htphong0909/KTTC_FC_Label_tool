import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "tools" / "video_labeler"


class FrontendContractsTests(unittest.TestCase):
    def test_templates_and_js_expose_remote_sync_and_safe_playlist(self):
        html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        app_js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
        remote_js = (ROOT / "static" / "js" / "remote_sync.js").read_text(encoding="utf-8")

        for token in [
            "remoteAnnotatorSelect",
            "remoteQuotaBadge",
            "btnRemotePull",
            "btnRemoteUploadAll",
            "chkCleanupAfterUpload",
            "btnSaveAndUploadRemote",
            "remoteSettingsModal",
            "remoteConfirmModal",
            "remotePullLockModal",
            "remotePullLockBar",
            "remotePullLockPct",
            "remotePullLockStats",
            "remotePullLockMessage",
            "remotePullLockError",
            "btnClosePullLockModal",
            "/static/js/remote_sync.js",
            "value=\"{{ default_folder or 'VIDEO' }}\"",
            "placeholder=\"{{ default_folder or 'VIDEO' }}\"",
        ]:
            self.assertIn(token, html)

        self.assertIn("createDocumentFragment", app_js)
        self.assertNotIn("item.innerHTML = `", app_js)
        self.assertNotIn("this.videoList.innerHTML =", app_js)
        self.assertIn("video.remote_meta?.category_name", app_js)
        self.assertIn("catBadge.textContent = categoryName", app_js)
        self.assertNotIn("catBadge.innerHTML", app_js)
        self.assertIn("window.remoteSync?.onVideoSelected(video)", app_js)
        self.assertIn('this.folderInput?.value.trim() || "VIDEO"', app_js)
        self.assertIn("closeConfirmModal", app_js)
        self.assertIn("_playlistReqSeq", app_js)
        self.assertIn("isPullLocked", app_js)
        self.assertIn("rejected_owner", app_js)
        self.assertIn("cleanupLocalClip", app_js)
        self.assertIn("⚠️ Đã chuyển/Thu hồi", app_js)
        self.assertIn("return true;", app_js)
        self.assertIn("return false;", app_js)
        self.assertNotIn("releaseVideo", app_js)
        self.assertNotIn("↩️", app_js)

        for token in [
            "RemoteSyncController",
            "/api/remote/config",
            "/api/remote/annotators",
            "/api/remote/annotator_folder",
            "/api/remote/pull",
            "/api/remote/upload",
            "/api/remote/upload_batch",
            "/api/remote/cleanup_local",
            "isPullLocked",
            "setPullButtonsEnabled",
            "switchAnnotatorFolder",
            "lockAppForPull",
            "unlockAppForPull",
            "cleanupLocalClip",
            "rejected_owner",
            "missingCount",
            "completedCount",
            "onVideoSelected",
            "resetCurrentPlayerAndSelection",
            'removeAttribute("src")',
            "closeConfirmModal",
        ]:
            self.assertIn(token, remote_js)
        self.assertNotIn("releaseVideo", remote_js)
        self.assertNotIn("/api/remote/release", remote_js)
        self.assertNotIn("↩️", remote_js)

        gitignore = (ROOT.parent.parent / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("VIDEO/remote_queue/", gitignore)
        self.assertIn("VIDEO_TRAIN/remote_queue/", gitignore)


if __name__ == "__main__":
    unittest.main()

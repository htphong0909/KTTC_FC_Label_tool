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

    def test_simplified_ui_hotkeys_and_installer_contracts(self):
        html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        app_js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
        iss_text = (ROOT.parent.parent / "installer" / "KTTC_FC_Labeler.iss").read_text(encoding="utf-8-sig")
        build_py = (ROOT.parent.parent / "build_tool.py").read_text(encoding="utf-8")

        # Duplicate guidance strip and duplicate right-panel box must be removed
        self.assertNotIn("curStepQuickGuide", html)
        self.assertNotIn("guideMomentsBox", html)
        self.assertNotIn("QUY CHUẨN KHOẢNH KHẮC GÁN NHÃN CHO BƯỚC NÀY", html)

        # Hotkey button, hotkey modal, photo lightbox, and new ergonomic hotkeys must exist
        for token in ["btnOpenHelp", "helpModal", "photoLightboxModal", "F1"]:
            self.assertIn(token, html)
        for token in ["switchStepRelative", "cyclePlaybackSpeed", "openPhotoLightbox", "F1"]:
            self.assertIn(token, app_js)

        # Windows Setup (.exe) installer contracts
        for token in [
            "PrivilegesRequired=lowest",
            "KTTC_FC_Labeler_Setup",
            "Chay_app_gan_nhan.exe",
            "uninsneveruninstall",
            "desktopicon",
        ]:
            self.assertIn(token, iss_text)
        for token in ["find_iscc", "build_installer", "KTTC_FC_Labeler_Setup.exe"]:
            self.assertIn(token, build_py)

    def test_one_step_confirm_autosave_and_ctrls_note_contracts(self):
        html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        app_js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
        remote_js = (ROOT / "static" / "js" / "remote_sync.js").read_text(encoding="utf-8")

        self.assertIn("confirmCtrlSNote", html)
        self.assertIn("Ctrl+S", html)
        self.assertIn("Xác nhận xong", html)

        for token in ["autoSaveAnnotation", "collectEvents", "updateConfirmNote", "confirmed:"]:
            self.assertIn(token, app_js)

        self.assertIn('v.status === "annotated"', remote_js)

    def test_report_broken_and_proxy_playback_contracts(self):
        html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
        css = (ROOT / "static" / "css" / "style.css").read_text(encoding="utf-8")
        app_js = (ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
        remote_js = (ROOT / "static" / "js" / "remote_sync.js").read_text(encoding="utf-8")

        for token in [
            "videoPlaybackOverlay",
            "videoPlaybackSpinner",
            "videoPlaybackTitle",
            "videoPlaybackDetail",
            "videoPlaybackProgressWrap",
            "videoPlaybackProgressBar",
            "videoPlaybackProgressPct",
            "videoPlaybackActions",
            "btnRetryProxy",
            "btnOverlayReportBroken",
            "btnReportBroken",
            "reportBrokenModal",
            "btnCloseReportBrokenModal",
            "reportBrokenVideoName",
            "reportBrokenReason",
            "reportBrokenNote",
            "btnCancelReportBroken",
            "btnConfirmReportBroken",
            "BLACK_SCREEN_CODEC",
            "CORRUPTED_FILE",
            "WRONG_CONTENT",
            "OTHER",
        ]:
            self.assertIn(token, html)

        self.assertIn(".badge-status-broken", css)
        self.assertIn("#videoPlaybackOverlay", css)

        for token in [
            "prepareAndLoadVideo",
            "pollPlaybackProgress",
            "cancelPlaybackPrepare",
            "handleVideoError",
            "_playbackReqSeq",
            "_selectReqSeq",
            "playbackPollTimer",
            "_usingProxy",
            "_triedForceProxy",
            "rebuild = false",
            "rebuild: true",
            "rebuild: Boolean(rebuild)",
            "firstSelectable",
            "/api/prepare_playback",
            "/api/prepare_playback_progress",
            "reported_broken",
            "⚠️ Đã báo lỗi",
            "badge-status-broken",
            "00:00.000 / 00:00.000",
            "Frame 0 / 0",
            "Đang tải...",
            "closeReportBrokenModal",
            "reportBrokenModal",
            "loadedmetadata",
            "loadeddata",
        ]:
            self.assertIn(token, app_js)

        self.assertIn("createDocumentFragment", app_js)
        self.assertNotIn("item.innerHTML = `", app_js)
        self.assertNotIn("this.videoList.innerHTML =", app_js)

        for token in [
            "/api/remote/report_broken",
            "openReportBrokenModal",
            "closeReportBrokenModal",
            "submitReportBroken",
            "CLIP_OWNED_BY_OTHER",
            "CLIP_UNASSIGNED",
            "CLIP_ALREADY_LABELED",
            "CLIP_ALREADY_BROKEN",
            "reported_broken",
            "cleanup_local",
            "cancelPlaybackPrepare",
            "videoPlaybackOverlay",
        ]:
            self.assertIn(token, remote_js)


if __name__ == "__main__":
    unittest.main()

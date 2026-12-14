/**
 * RemoteSyncController - Integrates CutVideo with KTTC_FC Web Labeling Hub.
 */
class RemoteSyncController {
  constructor(app) {
    this.app = app;
    this.annotators = [];
    this.selectedAnnotatorId = "";
    this.cleanupAfterUpload = false;
    this.pullPollTimer = null;
    this.pendingConfirmCallback = null;
    this.isPullLocked = false;

    this.initElements();
    this.bindEvents();
    this.initState();
  }

  initElements() {
    this.selectAnnotator = document.getElementById("remoteAnnotatorSelect");
    this.quotaBadge = document.getElementById("remoteQuotaBadge");
    this.btnRefresh = document.getElementById("btnRemoteRefresh");
    this.btnSettings = document.getElementById("btnRemoteSettings");
    this.btnPull = document.getElementById("btnRemotePull");
    this.btnUploadAll = document.getElementById("btnRemoteUploadAll");
    this.btnSaveAndUpload = document.getElementById("btnSaveAndUploadRemote");
    this.chkCleanup = document.getElementById("chkCleanupAfterUpload");

    this.pullProgressBox = document.getElementById("remotePullProgressBox");
    this.pullMessage = document.getElementById("remotePullMessage");
    this.pullPct = document.getElementById("remotePullPct");
    this.pullBar = document.getElementById("remotePullBar");

    this.settingsModal = document.getElementById("remoteSettingsModal");
    this.inputServerUrl = document.getElementById("inputRemoteServerUrl");
    this.inputApiKey = document.getElementById("inputRemoteApiKey");
    this.keyHint = document.getElementById("remoteKeyHint");
    this.btnSaveSettings = document.getElementById("btnSaveRemoteSettings");
    this.btnCloseSettings = document.getElementById("btnCloseRemoteSettings");
    this.btnCancelSettings = document.getElementById("btnCancelRemoteSettings");

    this.confirmModal = document.getElementById("remoteConfirmModal");
    this.confirmMessage = document.getElementById("remoteConfirmMessage");
    this.btnConfirmOk = document.getElementById("btnRemoteConfirmOk");
    this.btnConfirmCancel = document.getElementById("btnRemoteConfirmCancel");

    this.pullLockModal = document.getElementById("remotePullLockModal");
    this.pullLockBar = document.getElementById("remotePullLockBar");
    this.pullLockPct = document.getElementById("remotePullLockPct");
    this.pullLockStats = document.getElementById("remotePullLockStats");
    this.pullLockMessage = document.getElementById("remotePullLockMessage");
    this.pullLockError = document.getElementById("remotePullLockError");
    this.btnClosePullLockModal = document.getElementById("btnClosePullLockModal");
  }

  bindEvents() {
    this.btnSettings?.addEventListener("click", () => this.openSettings());
    this.btnCloseSettings?.addEventListener("click", () => this.closeSettings());
    this.btnCancelSettings?.addEventListener("click", () => this.closeSettings());
    this.btnSaveSettings?.addEventListener("click", () => this.saveSettings());
    this.btnRefresh?.addEventListener("click", () => this.loadAnnotators());

    this.selectAnnotator?.addEventListener("change", async (e) => {
      this.selectedAnnotatorId = e.target.value;
      const found = this.annotators.find((a) => a.id === this.selectedAnnotatorId);
      this.updateQuotaBadge();
      this.setPullButtonsEnabled(Boolean(this.selectedAnnotatorId));
      if (this.selectedAnnotatorId) {
        await this.switchAnnotatorFolder(this.selectedAnnotatorId, found?.displayName || "");
      } else {
        await fetch("/api/remote/config", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ selected_annotator_id: "" }),
        }).catch(() => {});
        if (this.app?.isDirty && this.app?.currentVideo) {
          this.app.saveLocalDraft();
        }
        this.resetCurrentPlayerAndSelection();
        if (this.app) {
          if (this.app.folderInput) this.app.folderInput.value = "VIDEO";
          this.app.currentFolder = "VIDEO";
          await this.app.loadPlaylist("VIDEO");
        }
      }
    });

    this.chkCleanup?.addEventListener("change", async (e) => {
      this.cleanupAfterUpload = e.target.checked;
      await fetch("/api/remote/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cleanup_after_upload: this.cleanupAfterUpload }),
      }).catch(() => {});
    });

    this.btnPull?.addEventListener("click", () => this.pullBatch());
    this.btnUploadAll?.addEventListener("click", () => this.uploadAllReady());
    this.btnSaveAndUpload?.addEventListener("click", () => this.saveAndUploadCurrent());
    this.btnClosePullLockModal?.addEventListener("click", () => this.unlockAppForPull());

    this.btnConfirmCancel?.addEventListener("click", () => {
      this.closeConfirmModal();
    });
    this.btnConfirmOk?.addEventListener("click", () => {
      const cb = this.pendingConfirmCallback;
      this.closeConfirmModal();
      if (cb) cb();
    });
  }

  setPullButtonsEnabled(enabled) {
    const canUse = Boolean(enabled && this.selectedAnnotatorId && !this.isPullLocked);
    if (this.btnPull) {
      this.btnPull.disabled = !canUse;
      this.btnPull.classList.toggle("opacity-50", !canUse);
      this.btnPull.classList.toggle("cursor-not-allowed", !canUse);
    }
    if (this.btnUploadAll) {
      this.btnUploadAll.disabled = !canUse;
      this.btnUploadAll.classList.toggle("opacity-50", !canUse);
      this.btnUploadAll.classList.toggle("cursor-not-allowed", !canUse);
    }
  }

  async switchAnnotatorFolder(annotatorId, displayName = "") {
    if (!annotatorId) return;
    if (this.app?.isDirty && this.app?.currentVideo) {
      this.app.saveLocalDraft();
    }
    try {
      const res = await fetch("/api/remote/annotator_folder", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ annotator_id: annotatorId, display_name: displayName }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Không mở được thư mục người gán nhãn");
      if (this.app) {
        if (this.app.folderInput) this.app.folderInput.value = data.folder;
        this.app.currentFolder = data.folder;
        this.resetCurrentPlayerAndSelection();
        await this.app.loadPlaylist(data.folder);
      }
    } catch (err) {
      this.app?.showToast(err.message || "Không mở được thư mục người gán nhãn", "❌");
    }
  }

  async initState() {
    this.setPullButtonsEnabled(false);
    try {
      const res = await fetch("/api/remote/config");
      if (res.ok) {
        const cfg = await res.json();
        this.selectedAnnotatorId = cfg.selected_annotator_id || "";
        this.cleanupAfterUpload = Boolean(cfg.cleanup_after_upload);
        if (this.chkCleanup) this.chkCleanup.checked = this.cleanupAfterUpload;
        if (cfg.server_url && cfg.has_api_key) {
          await this.loadAnnotators();
          const found = this.annotators.find((a) => a.id === this.selectedAnnotatorId);
          if (found) {
            this.setPullButtonsEnabled(true);
            await this.switchAnnotatorFolder(found.id, found.displayName);
          } else {
            this.selectedAnnotatorId = "";
            this.updateQuotaBadge();
            this.setPullButtonsEnabled(false);
          }
        } else {
          this.updateQuotaBadge();
          this.setPullButtonsEnabled(false);
        }
      }
    } catch (_) {
      this.setPullButtonsEnabled(false);
    }
  }

  async openSettings() {
    try {
      const res = await fetch("/api/remote/config");
      if (res.ok) {
        const cfg = await res.json();
        if (this.inputServerUrl) this.inputServerUrl.value = cfg.server_url || "";
        if (this.inputApiKey) this.inputApiKey.value = "";
        if (this.keyHint) {
          this.keyHint.textContent = cfg.has_api_key
            ? `Key hiện tại: ${cfg.api_key_masked} (để trống nếu giữ nguyên)`
            : "Chưa cấu hình API Key.";
        }
      }
    } catch (_) {}
    this.settingsModal?.classList.remove("hidden");
  }

  closeSettings() {
    this.settingsModal?.classList.add("hidden");
  }

  closeConfirmModal() {
    this.confirmModal?.classList.add("hidden");
    this.pendingConfirmCallback = null;
  }

  resetCurrentPlayerAndSelection() {
    if (!this.app) return;
    this.app.currentVideo = null;
    this.onVideoSelected(null);
    if (this.app.videoPlayer) {
      this.app.videoPlayer.pause?.();
      this.app.videoPlayer.removeAttribute("src");
      this.app.videoPlayer.load?.();
    }
  }

  async saveSettings() {
    const server_url = this.inputServerUrl?.value.trim() || "";
    const api_key = this.inputApiKey?.value.trim() || "__KEEP__";
    try {
      const res = await fetch("/api/remote/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ server_url, api_key }),
      });
      if (!res.ok) {
        const errData = await res.json().catch(() => ({}));
        throw new Error(errData.error || "Không lưu được cấu hình");
      }
      this.closeSettings();
      this.app.showToast("Đã lưu cấu hình Web KTTC_FC", "✅");
      await this.loadAnnotators();
    } catch (err) {
      this.app.showToast(err.message, "❌");
    }
  }

  async loadAnnotators() {
    try {
      const res = await fetch("/api/remote/annotators");
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Không tải được danh sách người gán");
      this.annotators = data.annotators || [];
      if (this.selectAnnotator) {
        this.selectAnnotator.textContent = "";
        const emptyOpt = document.createElement("option");
        emptyOpt.value = "";
        emptyOpt.textContent = "-- Chọn người gán nhãn --";
        this.selectAnnotator.appendChild(emptyOpt);

        for (const a of this.annotators) {
          const opt = document.createElement("option");
          opt.value = a.id;
          const missing = a.missingCount ?? a.activeCount ?? 0;
          const completed = a.completedCount ?? 0;
          opt.textContent = `${a.displayName} (Thiếu: ${missing} • Đã gán: ${completed})`;
          if (a.id === this.selectedAnnotatorId) opt.selected = true;
          this.selectAnnotator.appendChild(opt);
        }
      }
      this.updateQuotaBadge();
      this.setPullButtonsEnabled(Boolean(this.selectedAnnotatorId && this.annotators.some((a) => a.id === this.selectedAnnotatorId)));
    } catch (err) {
      this.app.showToast(err.message, "⚠️");
    }
  }

  updateQuotaBadge() {
    if (!this.quotaBadge) return;
    const found = this.annotators.find((a) => a.id === this.selectedAnnotatorId);
    if (!found) {
      this.quotaBadge.textContent = "--";
      this.quotaBadge.className =
        "text-[10px] font-mono bg-slate-800 border border-slate-700 px-1.5 py-0.5 rounded text-slate-300";
      return;
    }
    const missing = found.missingCount ?? 0;
    const completed = found.completedCount ?? 0;
    this.quotaBadge.textContent = `Thiếu ${missing} | Đã gán ${completed}`;
    this.quotaBadge.className =
      missing === 0
        ? "text-[10px] font-mono bg-emerald-500/20 border border-emerald-500/40 px-1.5 py-0.5 rounded text-emerald-300 font-bold"
        : "text-[10px] font-mono bg-slate-800 border border-slate-700 px-1.5 py-0.5 rounded text-sky-300 font-bold";
  }

  lockAppForPull() {
    this.isPullLocked = true;
    this.setPullButtonsEnabled(false);
    if (this.btnSaveAndUpload) this.btnSaveAndUpload.disabled = true;
    if (this.pullLockBar) this.pullLockBar.style.width = "0%";
    if (this.pullLockPct) this.pullLockPct.textContent = "0%";
    if (this.pullLockStats) this.pullLockStats.textContent = "0 / 0 video • 0.0 / 0.0 MB";
    if (this.pullLockMessage) this.pullLockMessage.textContent = "Đang yêu cầu video từ Web KTTC_FC...";
    if (this.pullLockError) {
      this.pullLockError.textContent = "";
      this.pullLockError.classList.add("hidden");
    }
    this.btnClosePullLockModal?.classList.add("hidden");
    this.pullLockModal?.classList.remove("hidden");
  }

  unlockAppForPull() {
    this.isPullLocked = false;
    this.pullLockModal?.classList.add("hidden");
    this.btnClosePullLockModal?.classList.add("hidden");
    if (this.btnSaveAndUpload) this.btnSaveAndUpload.disabled = false;
    this.setPullButtonsEnabled(Boolean(this.selectedAnnotatorId));
  }

  showPullLockError(message) {
    if (this.pullLockMessage) this.pullLockMessage.textContent = "Tải video thất bại";
    if (this.pullLockError) {
      this.pullLockError.textContent = message || "Không thể tải video từ Web.";
      this.pullLockError.classList.remove("hidden");
    }
    this.btnClosePullLockModal?.classList.remove("hidden");
  }

  async pullBatch() {
    if (!this.selectedAnnotatorId) {
      this.app.showToast("Vui lòng chọn Tên người gán nhãn trước khi Pull!", "⚠️");
      return;
    }
    const found = this.annotators.find((a) => a.id === this.selectedAnnotatorId);
    this.app?.videoPlayer?.pause?.();
    this.lockAppForPull();
    this.pullProgressBox?.classList.remove("hidden");
    if (this.pullMessage) this.pullMessage.textContent = "Đang yêu cầu video từ Web...";

    try {
      const res = await fetch("/api/remote/pull", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          annotator_id: this.selectedAnnotatorId,
          display_name: found?.displayName || "",
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Pull thất bại");

      if (this.pullPollTimer) clearInterval(this.pullPollTimer);
      let pollErrors = 0;
      this.pullPollTimer = setInterval(async () => {
        try {
          const pr = await fetch(`/api/remote/pull_progress?job_id=${encodeURIComponent(data.job_id)}`);
          if (!pr.ok) {
            if (pr.status === 404 || ++pollErrors >= 5) {
              clearInterval(this.pullPollTimer);
              this.pullPollTimer = null;
              this.showPullLockError(`Không thể theo dõi tiến trình tải (HTTP ${pr.status}).`);
            }
            return;
          }
          pollErrors = 0;
          const job = await pr.json();
          const pct = Math.max(0, Math.min(100, Number(job.progress || 0)));
          const completed = Number(job.completed || 0);
          const total = Number(job.total || 0);
          const dlMb = (Number(job.downloaded_bytes || 0) / (1024 * 1024)).toFixed(1);
          const totMb = (Number(job.total_bytes || 0) / (1024 * 1024)).toFixed(1);

          if (this.pullPct) this.pullPct.textContent = `${pct}%`;
          if (this.pullBar) this.pullBar.style.width = `${pct}%`;
          if (this.pullMessage) this.pullMessage.textContent = job.message || "";

          if (this.pullLockPct) this.pullLockPct.textContent = `${pct}%`;
          if (this.pullLockBar) this.pullLockBar.style.width = `${pct}%`;
          if (this.pullLockStats) this.pullLockStats.textContent = `${completed} / ${total} video • ${dlMb} / ${totMb} MB`;
          if (this.pullLockMessage) this.pullLockMessage.textContent = job.message || "";

          if (job.status === "finished") {
            clearInterval(this.pullPollTimer);
            this.pullPollTimer = null;
            this.unlockAppForPull();
            let toastMsg = job.message || "Đã đồng bộ video!";
            const revokedCount = Number(job.revoked_count || 0);
            if (revokedCount > 0) {
              toastMsg += ` (⚠️ Đã thu hồi ${revokedCount} video)`;
            }
            this.app.showToast(toastMsg, revokedCount > 0 ? "⚠️" : "✅", 4500);
            await this.loadAnnotators();
            if (job.folder && this.app.folderInput) {
              this.app.folderInput.value = job.folder;
              this.app.currentFolder = job.folder;
              this.resetCurrentPlayerAndSelection();
              await this.app.loadPlaylist(job.folder);
            }
          } else if (job.status === "failed") {
            clearInterval(this.pullPollTimer);
            this.pullPollTimer = null;
            this.showPullLockError(job.message || "Pull thất bại");
            this.app.showToast(job.message || "Pull thất bại", "❌", 4000);
            await this.loadAnnotators();
          }
        } catch (_) {
          if (++pollErrors >= 5) {
            clearInterval(this.pullPollTimer);
            this.pullPollTimer = null;
            this.showPullLockError("Mất kết nối tới máy chủ cục bộ trong lúc tải video.");
          }
        }
      }, 600);
    } catch (err) {
      this.showPullLockError(err.message || "Pull thất bại");
      this.app.showToast(err.message, "❌");
    }
  }

  _setUploadBusy(busy) {
    if (this.btnUploadAll) {
      const disabled = busy || !this.selectedAnnotatorId || this.isPullLocked;
      this.btnUploadAll.disabled = disabled;
      this.btnUploadAll.classList.toggle("opacity-50", disabled);
      this.btnUploadAll.classList.toggle("cursor-not-allowed", disabled);
    }
    if (this.btnSaveAndUpload) this.btnSaveAndUpload.disabled = busy || this.isPullLocked;
  }

  async uploadVideo(video, confirmIncomplete = false) {
    const meta = video?.remote_meta;
    if (!meta) return;
    const annotatorId = meta.annotator_id || this.selectedAnnotatorId;
    this._setUploadBusy(true);
    try {
      const res = await fetch("/api/remote/upload", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          clip_id: meta.clip_id,
          annotator_id: annotatorId,
          video_path: video.rel_path,
          confirm_incomplete: confirmIncomplete,
          cleanup_local: this.cleanupAfterUpload,
        }),
      });
      const data = await res.json();
      if (data.needs_confirmation) {
        this.pendingConfirmCallback = () => this.uploadVideo(video, true);
        if (this.confirmMessage) this.confirmMessage.textContent = data.message;
        this.confirmModal?.classList.remove("hidden");
        return;
      }
      if (res.status === 409 || data.rejected_owner) {
        this.app.showToast(data.error || "Video không còn thuộc người gán này.", "❌", 5000);
        await this.loadAnnotators();
        await this.app.loadPlaylist(this.app.currentFolder);
        return;
      }
      if (!res.ok) {
        this.app.showToast(data.error || "Upload thất bại", "❌");
        return;
      }
      this.app.showToast("☁️ Đã upload nhãn lên Web & chuyển Đã gán!", "✅");
      if (data.cleaned_local && this.app.currentVideo?.rel_path === video.rel_path) {
        this.resetCurrentPlayerAndSelection();
      }
      await this.loadAnnotators();
      await this.app.loadPlaylist(this.app.currentFolder);
    } catch (err) {
      this.app.showToast(err.message || "Upload thất bại", "❌");
    } finally {
      this._setUploadBusy(false);
    }
  }

  async saveAndUploadCurrent() {
    if (!this.app.currentVideo?.remote_meta) return;
    this._setUploadBusy(true);
    try {
      const saved = await this.app.saveAnnotation();
      if (saved) {
        await this.uploadVideo(this.app.currentVideo, false);
      }
    } finally {
      this._setUploadBusy(false);
    }
  }

  async uploadAllReady(confirmIncomplete = false) {
    const ready = (this.app.videos || []).filter(
      (v) =>
        v.remote_meta &&
        v.remote_meta.sync_status !== "uploaded" &&
        v.remote_meta.sync_status !== "rejected_owner" &&
        v.status !== "not_annotated"
    );
    if (ready.length === 0) {
      this.app.showToast("Không có video nào đã lưu nhãn sẵn sàng upload.", "ℹ️");
      return;
    }
    const annotatorId = this.selectedAnnotatorId || ready[0].remote_meta.annotator_id;
    this._setUploadBusy(true);
    try {
      const res = await fetch("/api/remote/upload_batch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          annotator_id: annotatorId,
          confirm_incomplete: confirmIncomplete,
          cleanup_local: this.cleanupAfterUpload,
          items: ready.map((v) => ({
            clip_id: v.remote_meta.clip_id,
            video_path: v.rel_path,
            annotator_id: v.remote_meta.annotator_id || this.selectedAnnotatorId,
          })),
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        this.app.showToast(data.error || "Upload batch thất bại", "❌");
        return;
      }
      const results = data.results || [];
      const uploadedItems = results.filter((r) => r.status === "uploaded");
      const uploadedCount = uploadedItems.length;
      const rejectedItems = results.filter((r) => r.status === "rejected_owner");
      const needsConfirm = results.filter((r) => r.status === "needs_confirmation");
      const errorItems = results.filter((r) => r.status === "error");

      if (
        this.app.currentVideo &&
        uploadedItems.some((r) => r.cleaned_local === true && r.video_path === this.app.currentVideo.rel_path)
      ) {
        this.resetCurrentPlayerAndSelection();
      }
      if (uploadedCount > 0 && rejectedItems.length > 0) {
        this.app.showToast(
          `☁️ Đã upload ${uploadedCount}/${ready.length} video; ⚠️ ${rejectedItems.length} video đã chuyển/thu hồi.`,
          "⚠️",
          5000
        );
        await this.loadAnnotators();
        await this.app.loadPlaylist(this.app.currentFolder);
      } else if (uploadedCount > 0) {
        this.app.showToast(`☁️ Đã upload ${uploadedCount}/${ready.length} video lên Web!`, "✅");
        await this.loadAnnotators();
        await this.app.loadPlaylist(this.app.currentFolder);
      } else if (rejectedItems.length > 0) {
        this.app.showToast(
          rejectedItems[0].message || `Có ${rejectedItems.length} video đã thuộc người khác/bị thu hồi.`,
          "⚠️",
          5000
        );
        await this.loadAnnotators();
        await this.app.loadPlaylist(this.app.currentFolder);
      }
      if (errorItems.length > 0) {
        this.app.showToast(errorItems[0].message || "Có lỗi khi upload video.", "❌", 5000);
      }
      if (needsConfirm.length > 0 && !confirmIncomplete) {
        this.pendingConfirmCallback = () => this.uploadAllReady(true);
        if (this.confirmMessage) {
          this.confirmMessage.textContent = `Có ${needsConfirm.length} video chưa đủ 8 bước. Xác nhận vẫn upload các video thiếu bước lên Web?`;
        }
        this.confirmModal?.classList.remove("hidden");
        return;
      }
      if (uploadedCount === 0 && rejectedItems.length === 0 && errorItems.length === 0) {
        this.app.showToast(`☁️ Đã upload 0/${ready.length} video lên Web.`, "ℹ️");
      }
    } catch (err) {
      this.app.showToast(err.message || "Upload batch thất bại", "❌");
    } finally {
      this._setUploadBusy(false);
    }
  }

  async cleanupLocalClip(video) {
    const meta = video?.remote_meta;
    if (!meta) return;
    try {
      const res = await fetch("/api/remote/cleanup_local", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          clip_id: meta.clip_id,
          video_path: video.rel_path,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        this.app.showToast(data.error || "Không thể dọn file video khỏi máy", "❌");
        return;
      }
      this.app.showToast("🗑️ Đã dọn file video khỏi máy (giữ lại JSON).", "✅");
      if (this.app.currentVideo?.rel_path === video.rel_path) {
        this.resetCurrentPlayerAndSelection();
      }
      await this.app.loadPlaylist(this.app.currentFolder);
    } catch (err) {
      this.app.showToast(err.message || "Không thể dọn file video khỏi máy", "❌");
    }
  }

  onVideoSelected(video) {
    if (!this.btnSaveAndUpload) return;
    if (video?.remote_meta && video.remote_meta.sync_status !== "rejected_owner") {
      this.btnSaveAndUpload.classList.remove("hidden");
      this.btnSaveAndUpload.classList.add("flex");
    } else {
      this.btnSaveAndUpload.classList.add("hidden");
      this.btnSaveAndUpload.classList.remove("flex");
    }
  }
}

if (typeof document !== "undefined") {
  document.addEventListener("DOMContentLoaded", () => {
    if (window.app) {
      window.remoteSync = new RemoteSyncController(window.app);
    }
  });
}

if (typeof module !== "undefined" && module.exports) {
  module.exports = { RemoteSyncController };
}

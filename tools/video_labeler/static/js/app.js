/**
 * KTTC_FC Video Labeler & Slicer - Application Controller
 * Manages playlist, HTML5 video player, 3-point marking (S-K-E),
 * dynamic guideline companion, auto-save, timeline synchronization,
 * hotkey shortcuts, and FFmpeg video slicing.
 */

class AppController {
  constructor() {
    this.currentFolder = "VIDEO";
    this.videos = [];
    this.filteredVideos = [];
    this.currentVideo = null;
    this.currentVideoIndex = -1;
    this.videoInfo = { fps: 30.0, duration_sec: 0, total_frames: 0, width: 0, height: 0 };

    this.activeStep = "B1";
    this.eventsByStep = {
      "B1": null,
      "B2": null,
      "B3": null,
      "B4": null,
      "B5": null,
      "B6a": null,
      "B6b": null,
      "B7": null,
      "B8": null,
      "B9": null
    };

    this.statusFilter = "all";
    this.searchQuery = "";
    this.isDirty = false;
    this.isConfirmed = false;
    this._mutationSeq = 0;
    this._saveChain = Promise.resolve();
    this._playlistReqSeq = 0;
    this._selectReqSeq = 0;
    this.autoSaveTimer = null;
    this.sliceJobId = null;
    this.slicePollInterval = null;

    // Smart playback proxy state
    this.playbackPollTimer = null;
    this._playbackReqSeq = 0;
    this._usingProxy = false;
    this._triedForceProxy = false;
    this._playbackErrorActive = false;

    // Auto-advance step state (persisted in localStorage, default: true)
    this.isAutoAdvanceEnabled = typeof localStorage !== "undefined"
      ? localStorage.getItem("kttc_auto_advance") !== "false"
      : true;
    this.autoAdvanceTimer = null;

    // Decoupled Seek Queue state
    this.isSeeking = false;
    this.pendingSeekTime = null;
    this.wasPlayingBeforeDrag = false;
    this.wasMutedBeforeDrag = false;

    this.initElements();
    this.currentFolder = this.folderInput?.value.trim() || "VIDEO";
    this.initTimeline();
    this.bindEvents();
    this.initAutoSave();
    this.applyInitialPanelState();

    // Initial load
    this.loadPlaylist(this.currentFolder);
    this.updateGuidePanel(this.activeStep);
  }

  /**
   * Cache all DOM element references
   */
  initElements() {
    // Top Bar
    this.headerVideoMeta = document.getElementById("headerVideoMeta");
    this.saveStatusIndicator = document.getElementById("saveStatusIndicator");
    this.btnOpenHelp = document.getElementById("btnOpenHelp");

    // Left Panel - Playlist & Filter
    this.folderInput = document.getElementById("folderInput");
    this.btnConfirmFolder = document.getElementById("btnConfirmFolder");
    this.btnLoadFolder = document.getElementById("btnLoadFolder");
    this.progressStatsText = document.getElementById("progressStatsText");
    this.batchProgressBar = document.getElementById("batchProgressBar");
    this.videoSearchInput = document.getElementById("videoSearchInput");
    this.filterTabs = document.querySelectorAll(".filter-tab");
    this.videoList = document.getElementById("videoList");

    // Center Panel - Video Player
    this.videoPlayer = document.getElementById("videoPlayer");
    this.currentVideoTitle = document.getElementById("currentVideoTitle");
    this.videoStatusBadge = document.getElementById("videoStatusBadge");
    this.timeDisplay = document.getElementById("timeDisplay");
    this.frameDisplay = document.getElementById("frameDisplay");
    this.videoEmptyPrompt = document.getElementById("videoEmptyPrompt");
    this.videoPlaybackOverlay = document.getElementById("videoPlaybackOverlay");
    this.videoPlaybackSpinner = document.getElementById("videoPlaybackSpinner");
    this.videoPlaybackErrorIcon = document.getElementById("videoPlaybackErrorIcon");
    this.videoPlaybackTitle = document.getElementById("videoPlaybackTitle");
    this.videoPlaybackDetail = document.getElementById("videoPlaybackDetail");
    this.videoPlaybackProgressWrap = document.getElementById("videoPlaybackProgressWrap");
    this.videoPlaybackProgressBar = document.getElementById("videoPlaybackProgressBar");
    this.videoPlaybackProgressPct = document.getElementById("videoPlaybackProgressPct");
    this.videoPlaybackActions = document.getElementById("videoPlaybackActions");
    this.btnRetryProxy = document.getElementById("btnRetryProxy");
    this.btnOverlayReportBroken = document.getElementById("btnOverlayReportBroken");

    // Player Transport Controls
    this.btnBack1s = document.getElementById("btnBack1s");
    this.btnPrevFrame = document.getElementById("btnPrevFrame");
    this.btnPlayPause = document.getElementById("btnPlayPause");
    this.playIcon = document.getElementById("playIcon");
    this.playText = document.getElementById("playText");
    this.btnNextFrame = document.getElementById("btnNextFrame");
    this.btnFwd1s = document.getElementById("btnFwd1s");
    this.speedBtns = document.querySelectorAll(".speed-btn");
    this.btnMute = document.getElementById("btnMute");

    // Step Navigation Pills & Prev/Next buttons
    this.stepPills = document.querySelectorAll(".step-pill");
    this.btnPrevStep = document.getElementById("btnPrevStep");
    this.btnNextStep = document.getElementById("btnNextStep");
    this.btnPrevStepQuick = document.getElementById("btnPrevStepQuick");
    this.btnNextStepQuick = document.getElementById("btnNextStepQuick");

    // 3-Point Action Buttons & Readout
    this.btnSetStart = document.getElementById("btnSetStart");
    this.btnSetKey = document.getElementById("btnSetKey");
    this.btnSetEnd = document.getElementById("btnSetEnd");
    this.btnClearStep = document.getElementById("btnClearStep");
    this.btnSetStartSub = document.getElementById("btnSetStartSub");
    this.btnSetKeySub = document.getElementById("btnSetKeySub");
    this.btnSetEndSub = document.getElementById("btnSetEndSub");

    this.curStepLabel = document.getElementById("curStepLabel");
    this.curStepStart = document.getElementById("curStepStart");
    this.curStepKey = document.getElementById("curStepKey");
    this.curStepEnd = document.getElementById("curStepEnd");
    this.curStepDuration = document.getElementById("curStepDuration");
    this.stepValidationAlert = document.getElementById("stepValidationAlert");
    this.stepValidationMsg = document.getElementById("stepValidationMsg");

    // Auto-advance toggle
    this.chkAutoAdvance = document.getElementById("chkAutoAdvance");
    if (this.chkAutoAdvance) {
      this.chkAutoAdvance.checked = this.isAutoAdvanceEnabled;
      this.chkAutoAdvance.addEventListener("change", (e) => {
        this.isAutoAdvanceEnabled = e.target.checked;
        if (typeof localStorage !== "undefined") {
          try {
            localStorage.setItem("kttc_auto_advance", String(this.isAutoAdvanceEnabled));
          } catch (_) {}
        }
        this.showToast(
          this.isAutoAdvanceEnabled ? "Đã BẬT tự động chuyển bước" : "Đã TẮT tự động chuyển bước",
          "⚡"
        );
      });
    }

    // Timeline Controls & Canvas
    this.cursorTimeDisplay = document.getElementById("cursorTimeDisplay");
    this.timelineZoom = document.getElementById("timelineZoom");
    this.btnZoomIn = document.getElementById("btnZoomIn");
    this.btnZoomOut = document.getElementById("btnZoomOut");
    this.btnZoomFit = document.getElementById("btnZoomFit");
    this.timelineCanvas = document.getElementById("timelineCanvas");

    // Bottom Action Bar
    this.btnSaveAnnotation = document.getElementById("btnSaveAnnotation");
    this.btnReportBroken = document.getElementById("btnReportBroken");
    this.btnOpenSliceModal = document.getElementById("btnOpenSliceModal");
    this.btnPrevVideo = document.getElementById("btnPrevVideo");
    this.btnNextVideo = document.getElementById("btnNextVideo");
    this.confirmCtrlSNote = document.getElementById("confirmCtrlSNote");
    this.confirmCtrlSNoteDot = document.getElementById("confirmCtrlSNoteDot");
    this.confirmCtrlSNoteText = document.getElementById("confirmCtrlSNoteText");

    // Right Panel - Dynamic Guideline Companion
    this.guideStepDuration = document.getElementById("guideStepDuration");
    this.guideStepTitle = document.getElementById("guideStepTitle");
    this.guideImgStart = document.getElementById("guideImgStart");
    this.guideCaptionStart = document.getElementById("guideCaptionStart");
    this.guideImgKey = document.getElementById("guideImgKey");
    this.guideCaptionKey = document.getElementById("guideCaptionKey");
    this.guideImgEnd = document.getElementById("guideImgEnd");
    this.guideCaptionEnd = document.getElementById("guideCaptionEnd");
    this.guideToolName = document.getElementById("guideToolName");
    this.guideCriteria = document.getElementById("guideCriteria");
    this.guideWarning = document.getElementById("guideWarning");

    // Photo Lightbox Modal
    this.photoLightboxModal = document.getElementById("photoLightboxModal");
    this.lightboxImg = document.getElementById("lightboxImg");
    this.lightboxCaption = document.getElementById("lightboxCaption");

    // Slicing Modal
    this.sliceModal = document.getElementById("sliceModal");
    this.btnCloseSliceModal = document.getElementById("btnCloseSliceModal");
    this.btnCancelSlice = document.getElementById("btnCancelSlice");
    this.btnConfirmSlice = document.getElementById("btnConfirmSlice");
    this.chkFastCopy = document.getElementById("chkFastCopy");
    this.chkSliceB0 = document.getElementById("chkSliceB0");
    this.sliceProgressContainer = document.getElementById("sliceProgressContainer");
    this.sliceStatusMsg = document.getElementById("sliceStatusMsg");
    this.sliceProgressPct = document.getElementById("sliceProgressPct");
    this.sliceProgressBar = document.getElementById("sliceProgressBar");
    this.sliceClipsList = document.getElementById("sliceClipsList");

    // Help Modal
    this.helpModal = document.getElementById("helpModal");
    this.btnCloseHelpModal = document.getElementById("btnCloseHelpModal");
    this.btnDismissHelp = document.getElementById("btnDismissHelp");

    // Toast
    this.toastNotification = document.getElementById("toastNotification");
    this.toastIcon = document.getElementById("toastIcon");
    this.toastMessage = document.getElementById("toastMessage");

    // Collapsible Sidebars (Left Playlist & Right Handbook)
    this.leftSidebar = document.getElementById("leftSidebar");
    this.guideCompanionPanel = document.getElementById("guideCompanionPanel");
    this.btnToggleLeftPanel = document.getElementById("btnToggleLeftPanel");
    this.btnToggleRightPanel = document.getElementById("btnToggleRightPanel");
    this.btnCollapseLeft = document.getElementById("btnCollapseLeft");
    this.btnCollapseRight = document.getElementById("btnCollapseRight");
    this.btnExpandLeft = document.getElementById("btnExpandLeft");
    this.btnExpandRight = document.getElementById("btnExpandRight");

    // Load persisted collapse state from localStorage
    this.isLeftCollapsed = typeof localStorage !== "undefined" && localStorage.getItem("kttc_left_collapsed") === "true";
    this.isRightCollapsed = typeof localStorage !== "undefined" && localStorage.getItem("kttc_right_collapsed") === "true";

    // Decoupled Seek Queue state
    this.isSeeking = false;
    this.pendingSeekTime = null;
    this.wasPlayingBeforeDrag = false;
    this.wasMutedBeforeDrag = false;
  }

  /**
   * Initialize Timeline Controller
   */
  initTimeline() {
    if (!this.timelineCanvas) return;

    this.timeline = new TimelineController(this.timelineCanvas, {
      onSeekStart: (time) => this.handleSeekStart(time),
      onSeekMove: (time) => this.handleSeekMove(time),
      onSeekEnd: (time) => this.handleSeekEnd(time),
      onSeek: (time) => {
        this.handleSeekMove(time);
        this.handleSeekEnd(time);
      },
      onHover: (time) => {
        if (this.cursorTimeDisplay) {
          this.cursorTimeDisplay.textContent = `Con trỏ: ${this.formatTime(time)}`;
        }
      },
      onSelectStep: (step) => {
        this.setActiveStep(step);
      }
    });
  }

  /**
   * Bind all event listeners
   */
  bindEvents() {
    // Folder loading
    this.btnConfirmFolder?.addEventListener("click", () => {
      this.currentFolder = this.folderInput.value.trim() || "VIDEO";
      this.loadPlaylist(this.currentFolder);
    });

    this.btnLoadFolder?.addEventListener("click", () => {
      this.currentFolder = this.folderInput.value.trim() || "VIDEO";
      this.loadPlaylist(this.currentFolder);
    });

    this.folderInput?.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        this.currentFolder = this.folderInput.value.trim() || "VIDEO";
        this.loadPlaylist(this.currentFolder);
      }
    });

    // Playlist Search & Filter
    this.videoSearchInput?.addEventListener("input", (e) => {
      this.searchQuery = e.target.value.toLowerCase().trim();
      this.filterAndRenderPlaylist();
    });

    this.filterTabs.forEach((tab) => {
      tab.addEventListener("click", () => {
        this.filterTabs.forEach((t) => t.classList.remove("active"));
        tab.classList.add("active");
        this.statusFilter = tab.dataset.filter || "all";
        this.filterAndRenderPlaylist();
      });
    });

    // Video Player events
    this.videoPlayer?.addEventListener("timeupdate", () => {
      if (!this.timeline || !this.timeline.isDragging) {
        this.updateHUD();
        this.timeline?.setCurrentTime(this.videoPlayer.currentTime);
      }
    });

    this.videoPlayer?.addEventListener("play", () => this.updatePlayPauseButton());
    this.videoPlayer?.addEventListener("pause", () => this.updatePlayPauseButton());
    this.videoPlayer?.addEventListener("ended", () => this.updatePlayPauseButton());
    this.videoPlayer?.addEventListener("seeked", () => this.handleVideoSeeked());
    this.videoPlayer?.addEventListener("loadedmetadata", () => {
      if (!this.currentVideo) return;
      if (
        (!this.videoInfo.duration_sec || this.videoInfo.duration_sec <= 0) &&
        Number.isFinite(this.videoPlayer.duration) &&
        this.videoPlayer.duration > 0
      ) {
        this.videoInfo.duration_sec = this.videoPlayer.duration;
        this.timeline?.setDuration(this.videoPlayer.duration);
      }
      this.updateHUD();
    });
    this.videoPlayer?.addEventListener("loadeddata", () => {
      if (this.currentVideo && !this._playbackErrorActive) this.hidePlaybackOverlay();
    });
    this.videoPlayer?.addEventListener("error", () => this.handleVideoError());

    // Playback proxy overlay actions & Report Broken button
    this.btnRetryProxy?.addEventListener("click", () => {
      if (!this.currentVideo) return;
      this._triedForceProxy = true;
      this.prepareAndLoadVideo(this.currentVideo, { force: true, rebuild: true });
    });
    this.btnOverlayReportBroken?.addEventListener("click", () => {
      if (!this.currentVideo) return;
      window.remoteSync?.openReportBrokenModal?.(this.currentVideo, "BLACK_SCREEN_CODEC");
    });
    this.btnReportBroken?.addEventListener("click", () => {
      if (!this.currentVideo) return;
      window.remoteSync?.openReportBrokenModal?.(this.currentVideo, "CORRUPTED_FILE");
    });

    // Transport buttons
    this.btnPlayPause?.addEventListener("click", () => this.togglePlayPause());
    this.btnPrevFrame?.addEventListener("click", () => this.stepFrame(-1));
    this.btnNextFrame?.addEventListener("click", () => this.stepFrame(1));
    this.btnBack1s?.addEventListener("click", () => this.stepSeconds(-1.0));
    this.btnFwd1s?.addEventListener("click", () => this.stepSeconds(1.0));

    // Playback Speed buttons
    this.speedBtns.forEach((btn) => {
      btn.addEventListener("click", () => {
        const speed = parseFloat(btn.dataset.speed) || 1.0;
        this.setPlaybackSpeed(speed);
      });
    });

    // Mute toggle
    this.btnMute?.addEventListener("click", () => this.toggleMute());

    // Reference Photo Lightbox
    this.guideImgStart?.addEventListener("click", () => {
      this.openPhotoLightbox(this.guideImgStart.src, `START · ${this.guideCaptionStart?.textContent || ""}`);
    });
    this.guideImgKey?.addEventListener("click", () => {
      this.openPhotoLightbox(this.guideImgKey.src, `KEY · ${this.guideCaptionKey?.textContent || ""}`);
    });
    this.guideImgEnd?.addEventListener("click", () => {
      this.openPhotoLightbox(this.guideImgEnd.src, `END · ${this.guideCaptionEnd?.textContent || ""}`);
    });
    this.photoLightboxModal?.addEventListener("click", () => this.closePhotoLightbox());

    // Step Navigation Pills
    this.stepPills.forEach((pill) => {
      pill.addEventListener("click", () => {
        const step = pill.dataset.step;
        if (step) {
          this.setActiveStep(step);
        }
      });
    });

    // Step Previous / Next Buttons (, and .)
    this.btnPrevStep?.addEventListener("click", () => this.stepRelative(-1));
    this.btnNextStep?.addEventListener("click", () => this.stepRelative(1));
    this.btnPrevStepQuick?.addEventListener("click", () => this.stepRelative(-1));
    this.btnNextStepQuick?.addEventListener("click", () => this.stepRelative(1));

    // 3-Point Action Buttons
    this.btnSetStart?.addEventListener("click", () => this.setMark("start"));
    this.btnSetKey?.addEventListener("click", () => this.setMark("key"));
    this.btnSetEnd?.addEventListener("click", () => this.setMark("end"));
    this.btnClearStep?.addEventListener("click", () => this.clearActiveStep());

    // Click on readout timestamp to jump directly to that point without re-triggering parent card
    this.curStepStart?.addEventListener("click", (ev) => {
      const s = this.eventsByStep[this.activeStep]?.start_sec;
      if (s !== null && s !== undefined && !isNaN(s) && this.videoPlayer) {
        ev.stopPropagation();
        this.videoPlayer.currentTime = s;
        this.showToast(`Nhảy tới mốc START: ${this.formatTime(s)}`, "🟢");
      }
    });

    this.curStepKey?.addEventListener("click", (ev) => {
      const k = this.eventsByStep[this.activeStep]?.key_sec;
      if (k !== null && k !== undefined && !isNaN(k) && this.videoPlayer) {
        ev.stopPropagation();
        this.videoPlayer.currentTime = k;
        this.showToast(`Nhảy tới mốc KEY_TIME: ${this.formatTime(k)}`, "⭐");
      }
    });

    this.curStepEnd?.addEventListener("click", (ev) => {
      const e = this.eventsByStep[this.activeStep]?.end_sec;
      if (e !== null && e !== undefined && !isNaN(e) && this.videoPlayer) {
        ev.stopPropagation();
        this.videoPlayer.currentTime = e;
        this.showToast(`Nhảy tới mốc END: ${this.formatTime(e)}`, "🔴");
      }
    });

    // Timeline Zoom controls
    this.timelineZoom?.addEventListener("input", (e) => {
      const zoom = parseFloat(e.target.value) || 1.0;
      this.timeline?.setZoom(zoom);
    });

    this.btnZoomIn?.addEventListener("click", () => {
      const cur = parseFloat(this.timelineZoom.value) || 1.0;
      const next = Math.min(10.0, cur + 0.5);
      this.timelineZoom.value = next;
      this.timeline?.setZoom(next);
    });

    this.btnZoomOut?.addEventListener("click", () => {
      const cur = parseFloat(this.timelineZoom.value) || 1.0;
      const next = Math.max(1.0, cur - 0.5);
      this.timelineZoom.value = next;
      this.timeline?.setZoom(next);
    });

    this.btnZoomFit?.addEventListener("click", () => {
      this.timelineZoom.value = 1.0;
      this.timeline?.setZoom(1.0);
    });

    // Bottom Action Buttons
    this.btnSaveAnnotation?.addEventListener("click", () => this.saveAnnotation());
    this.btnOpenSliceModal?.addEventListener("click", () => this.openSliceModal());
    this.btnPrevVideo?.addEventListener("click", () => this.switchVideoRelative(-1));
    this.btnNextVideo?.addEventListener("click", () => this.switchVideoRelative(1));

    // Modals
    this.btnOpenHelp?.addEventListener("click", () => this.openHelpModal());
    this.btnCloseHelpModal?.addEventListener("click", () => this.closeHelpModal());
    this.btnDismissHelp?.addEventListener("click", () => this.closeHelpModal());

    this.btnCloseSliceModal?.addEventListener("click", () => this.closeSliceModal());
    this.btnCancelSlice?.addEventListener("click", () => this.closeSliceModal());
    this.btnConfirmSlice?.addEventListener("click", () => this.startSlicing());

    // Collapsible Sidebar Toggles
    this.btnToggleLeftPanel?.addEventListener("click", () => this.toggleLeftPanel());
    this.btnCollapseLeft?.addEventListener("click", () => this.toggleLeftPanel(true));
    this.btnExpandLeft?.addEventListener("click", () => this.toggleLeftPanel(false));

    this.btnToggleRightPanel?.addEventListener("click", () => this.toggleRightPanel());
    this.btnCollapseRight?.addEventListener("click", () => this.toggleRightPanel(true));
    this.btnExpandRight?.addEventListener("click", () => this.toggleRightPanel(false));

    // Global Keyboard Shortcuts
    window.addEventListener("keydown", (e) => this.handleGlobalKeyDown(e));
  }

  /**
   * Apply persisted sidebar visibility states on application launch
   */
  applyInitialPanelState() {
    if (this.isLeftCollapsed) {
      this.toggleLeftPanel(true, false);
    }
    if (this.isRightCollapsed) {
      this.toggleRightPanel(true, false);
    }
  }

  /**
   * Toggle Left Playlist Sidebar (expand / collapse)
   */
  toggleLeftPanel(forceCollapse = null, save = true) {
    if (!this.leftSidebar) return;
    const shouldCollapse = forceCollapse !== null ? forceCollapse : !this.leftSidebar.classList.contains("hidden");

    if (shouldCollapse) {
      this.leftSidebar.classList.add("hidden");
      this.btnExpandLeft?.classList.remove("hidden");
      this.btnToggleLeftPanel?.classList.add("bg-slate-700", "text-sky-400");
    } else {
      this.leftSidebar.classList.remove("hidden");
      this.btnExpandLeft?.classList.add("hidden");
      this.btnToggleLeftPanel?.classList.remove("bg-slate-700", "text-sky-400");
    }

    this.isLeftCollapsed = shouldCollapse;
    if (save && typeof localStorage !== "undefined") {
      try {
        localStorage.setItem("kttc_left_collapsed", shouldCollapse ? "true" : "false");
      } catch (_) {}
    }

    // Recalibrate timeline canvas width when viewport changes
    if (typeof requestAnimationFrame !== "undefined") {
      requestAnimationFrame(() => this.timeline?.resize());
    } else {
      this.timeline?.resize();
    }
  }

  /**
   * Toggle Right Guideline Companion Sidebar (expand / collapse)
   */
  toggleRightPanel(forceCollapse = null, save = true) {
    if (!this.guideCompanionPanel) return;
    const shouldCollapse = forceCollapse !== null ? forceCollapse : !this.guideCompanionPanel.classList.contains("hidden");

    if (shouldCollapse) {
      this.guideCompanionPanel.classList.add("hidden");
      this.btnExpandRight?.classList.remove("hidden");
      this.btnToggleRightPanel?.classList.add("bg-slate-700", "text-amber-400");
    } else {
      this.guideCompanionPanel.classList.remove("hidden");
      this.btnExpandRight?.classList.add("hidden");
      this.btnToggleRightPanel?.classList.remove("bg-slate-700", "text-amber-400");
    }

    this.isRightCollapsed = shouldCollapse;
    if (save && typeof localStorage !== "undefined") {
      try {
        localStorage.setItem("kttc_right_collapsed", shouldCollapse ? "true" : "false");
      } catch (_) {}
    }

    // Recalibrate timeline canvas width when viewport changes
    if (typeof requestAnimationFrame !== "undefined") {
      requestAnimationFrame(() => this.timeline?.resize());
    } else {
      this.timeline?.resize();
    }
  }

  /**
   * Load Video Playlist from Backend REST API
   */
  async loadPlaylist(folder) {
    const reqId = ++this._playlistReqSeq;
    if (this.videoList) {
      this.videoList.textContent = "";
      const loadingEl = document.createElement("div");
      loadingEl.className = "p-6 text-center text-xs text-slate-500 italic";
      loadingEl.textContent = `Đang tải danh sách video từ "${folder}"...`;
      this.videoList.appendChild(loadingEl);
    }

    try {
      const res = await fetch(`/api/videos?folder=${encodeURIComponent(folder)}`);
      if (reqId !== this._playlistReqSeq) return;
      if (!res.ok) {
        throw new Error(`Không thể tải thư mục (HTTP ${res.status})`);
      }
      const data = await res.json();
      if (reqId !== this._playlistReqSeq) return;
      this.videos = data.videos || [];
      this.filterAndRenderPlaylist();
      this.updateProgressStats();

      // If videos found and none selected yet, select first active (non-broken/non-revoked) video
      if (this.videos.length > 0 && !this.currentVideo) {
        const firstSelectable = this.videos.find((v) => {
          const syncStatus = v.remote_meta?.sync_status;
          return syncStatus !== "reported_broken" && syncStatus !== "rejected_owner";
        });
        if (firstSelectable) {
          this.selectVideo(firstSelectable);
        }
      }
    } catch (err) {
      if (reqId !== this._playlistReqSeq) return;
      if (this.videoList) {
        this.videoList.textContent = "";
        const errEl = document.createElement("div");
        errEl.className = "p-6 text-center text-xs text-rose-400";
        errEl.textContent = `❌ Lỗi: ${err.message}`;
        this.videoList.appendChild(errEl);
      }
      this.showToast(`Lỗi tải playlist: ${err.message}`, "❌");
    }
  }

  /**
   * Filter videos and render Left Panel list
   */
  filterAndRenderPlaylist() {
    this.filteredVideos = this.videos.filter((v) => {
      // Filter by search query (match video name or remote category name)
      const nameMatch = v.name.toLowerCase().includes(this.searchQuery);
      const categoryMatch = (v.remote_meta?.category_name || "").toLowerCase().includes(this.searchQuery);
      if (this.searchQuery && !nameMatch && !categoryMatch) {
        return false;
      }
      // Filter by status tab
      if (this.statusFilter !== "all" && v.status !== this.statusFilter) {
        return false;
      }
      return true;
    });

    this.renderPlaylist();
  }

  /**
   * Render DOM items safely for video items in Playlist
   */
  renderPlaylist() {
    if (!this.videoList) return;
    this.videoList.textContent = "";

    if (this.filteredVideos.length === 0) {
      const emptyEl = document.createElement("div");
      emptyEl.className = "p-6 text-center text-xs text-slate-500 italic";
      emptyEl.textContent = "Không tìm thấy video phù hợp";
      this.videoList.appendChild(emptyEl);
      return;
    }

    const fragment = document.createDocumentFragment();
    this.filteredVideos.forEach((video) => {
      const isActive = this.currentVideo && this.currentVideo.rel_path === video.rel_path;
      const item = document.createElement("div");
      item.className = `video-item px-3 py-2.5 cursor-pointer flex items-center justify-between gap-2 text-sm select-none ${
        isActive ? "active" : ""
      }`;

      let badgeClass = "badge-status-not_annotated";
      let statusText = "Chưa gán";
      if (video.status === "annotated") {
        badgeClass = "badge-status-annotated";
        statusText = "Xong";
      } else if (video.status === "in_progress") {
        badgeClass = "badge-status-in_progress";
        statusText = "Đang gán";
      }

      const leftCol = document.createElement("div");
      leftCol.className = "min-w-0 flex-1 pr-1";

      const titleEl = document.createElement("div");
      titleEl.className = `text-sm font-semibold truncate ${isActive ? "text-blue-300" : "text-slate-100"}`;
      titleEl.textContent = video.name;

      const metaEl = document.createElement("div");
      metaEl.className = "text-xs text-slate-400 font-mono mt-0.5 flex flex-wrap items-center gap-1.5";
      const sizeMB = (video.size_bytes / (1024 * 1024)).toFixed(1);
      const syncStatus = video.remote_meta?.sync_status;
      const isRejectedOwner = syncStatus === "rejected_owner";
      const isReportedBroken = syncStatus === "reported_broken";
      const metaText = document.createElement("span");
      if (video.remote_meta) {
        metaText.textContent = (isRejectedOwner || isReportedBroken)
          ? `${sizeMB} MB`
          : `${sizeMB} MB · ${syncStatus === "uploaded" ? "Đã Upload" : "Chờ Upload"}`;
      } else {
        metaText.textContent = `${sizeMB} MB`;
      }
      metaEl.appendChild(metaText);

      if (isRejectedOwner) {
        const ownerBadge = document.createElement("span");
        ownerBadge.className = "px-1.5 py-0.5 rounded bg-rose-500/20 border border-rose-500/40 text-rose-300 font-sans font-semibold text-[11px]";
        ownerBadge.textContent = "⚠️ Đã chuyển/Thu hồi";
        ownerBadge.title = video.remote_meta.owner_error || "Video không còn thuộc người gán này";
        metaEl.appendChild(ownerBadge);
      } else if (isReportedBroken) {
        const brokenBadge = document.createElement("span");
        brokenBadge.className = "badge-status-broken px-1.5 py-0.5 rounded font-sans font-semibold text-[11px]";
        brokenBadge.textContent = "⚠️ Đã báo lỗi";
        const brokenReason = video.remote_meta.broken_reason ? String(video.remote_meta.broken_reason).trim() : "";
        const brokenNote = video.remote_meta.broken_note ? String(video.remote_meta.broken_note).trim() : "";
        const titleParts = [];
        if (brokenReason) titleParts.push(brokenReason);
        if (brokenNote) titleParts.push(brokenNote);
        brokenBadge.title = titleParts.length > 0 ? titleParts.join(" — ") : "Video đã được báo lỗi";
        metaEl.appendChild(brokenBadge);
      }

      const categoryName = video.remote_meta?.category_name
        ? String(video.remote_meta.category_name).trim()
        : "";
      if (categoryName) {
        const catBadge = document.createElement("span");
        catBadge.className = "px-1.5 py-0.5 rounded bg-sky-500/15 border border-sky-500/30 text-sky-300 font-sans font-medium text-[11px] truncate max-w-[140px]";
        catBadge.textContent = categoryName;
        catBadge.title = categoryName;
        metaEl.appendChild(catBadge);
      }

      leftCol.appendChild(titleEl);
      leftCol.appendChild(metaEl);

      const rightCol = document.createElement("div");
      rightCol.className = "flex items-center gap-1.5 shrink-0";

      const statusBadge = document.createElement("span");
      statusBadge.className = `${badgeClass} px-2 py-0.5 text-xs font-semibold rounded-full`;
      statusBadge.textContent = statusText;
      if (video.status === "in_progress") {
        statusBadge.title = "Đã lưu tạm — mở video và nhấn Ctrl+S để xác nhận Xong";
      } else if (video.status === "annotated") {
        statusBadge.title = "Đã xác nhận Xong";
      }
      rightCol.appendChild(statusBadge);

      if (video.remote_meta && window.remoteSync) {
        if (isRejectedOwner || isReportedBroken) {
          const cleanBtn = document.createElement("button");
          cleanBtn.type = "button";
          cleanBtn.title = "Dọn file video khỏi máy (giữ lại JSON)";
          cleanBtn.className = "px-2 py-1 rounded-md bg-[#1b212e] hover:bg-rose-600 text-slate-300 hover:text-white border border-[#262f40] text-xs font-semibold";
          cleanBtn.textContent = "Dọn";
          cleanBtn.addEventListener("click", (ev) => {
            ev.stopPropagation();
            window.remoteSync.cleanupLocalClip(video);
          });
          rightCol.appendChild(cleanBtn);
        } else {
          const upBtn = document.createElement("button");
          upBtn.type = "button";
          upBtn.title = "Upload nhãn lên Web";
          upBtn.className = "px-2 py-1 rounded-md bg-blue-600/80 hover:bg-blue-500 text-white text-xs font-semibold";
          upBtn.textContent = "Up";
          upBtn.addEventListener("click", (ev) => {
            ev.stopPropagation();
            window.remoteSync.uploadVideo(video, false);
          });
          rightCol.appendChild(upBtn);
        }
      }

      item.appendChild(leftCol);
      item.appendChild(rightCol);
      item.addEventListener("click", () => this.selectVideo(video));
      fragment.appendChild(item);
    });
    this.videoList.appendChild(fragment);
  }

  /**
   * Update Progress Stats in Left Panel
   */
  updateProgressStats() {
    const total = this.videos.length;
    const completed = this.videos.filter((v) => v.status === "annotated").length;
    const pct = total > 0 ? Math.round((completed / total) * 100) : 0;

    if (this.progressStatsText) {
      this.progressStatsText.textContent = `${completed} / ${total} (${pct}%)`;
    }
    if (this.batchProgressBar) {
      this.batchProgressBar.style.width = `${pct}%`;
    }
  }

  /**
   * Cancel any active playback proxy request/poll
   */
  cancelPlaybackPrepare() {
    this._playbackReqSeq += 1;
    if (this.playbackPollTimer) {
      clearInterval(this.playbackPollTimer);
      this.playbackPollTimer = null;
    }
  }

  hidePlaybackOverlay() {
    this._playbackErrorActive = false;
    if (this.videoPlaybackOverlay) {
      this.videoPlaybackOverlay.classList.add("hidden");
      this.videoPlaybackOverlay.classList.remove("is-error");
    }
  }

  showPlaybackProgress(title, detail = "", pct = null) {
    this._playbackErrorActive = false;
    if (this.videoPlaybackOverlay) {
      this.videoPlaybackOverlay.classList.remove("hidden");
      this.videoPlaybackOverlay.classList.remove("is-error");
    }
    this.videoPlaybackSpinner?.classList.remove("hidden");
    this.videoPlaybackErrorIcon?.classList.add("hidden");
    this.videoPlaybackActions?.classList.add("hidden");
    if (this.videoPlaybackTitle) this.videoPlaybackTitle.textContent = title;
    if (this.videoPlaybackDetail) this.videoPlaybackDetail.textContent = detail;

    if (pct !== null && pct !== undefined && !isNaN(Number(pct))) {
      const clamped = Math.max(0, Math.min(100, Math.round(Number(pct))));
      this.videoPlaybackProgressWrap?.classList.remove("hidden");
      if (this.videoPlaybackProgressBar) this.videoPlaybackProgressBar.style.width = `${clamped}%`;
      if (this.videoPlaybackProgressPct) this.videoPlaybackProgressPct.textContent = `${clamped}%`;
    } else {
      this.videoPlaybackProgressWrap?.classList.add("hidden");
    }
  }

  showPlaybackError(title, detail = "") {
    this._playbackErrorActive = true;
    if (this.videoPlaybackOverlay) {
      this.videoPlaybackOverlay.classList.remove("hidden");
      this.videoPlaybackOverlay.classList.add("is-error");
    }
    this.videoPlaybackSpinner?.classList.add("hidden");
    this.videoPlaybackErrorIcon?.classList.remove("hidden");
    this.videoPlaybackProgressWrap?.classList.add("hidden");
    if (this.videoPlaybackTitle) this.videoPlaybackTitle.textContent = title;
    if (this.videoPlaybackDetail) this.videoPlaybackDetail.textContent = detail;
    this.videoPlaybackActions?.classList.remove("hidden");

    if (this.btnOverlayReportBroken) {
      const syncStatus = this.currentVideo?.remote_meta?.sync_status;
      const canReport = Boolean(
        this.currentVideo?.remote_meta &&
        syncStatus !== "rejected_owner" &&
        syncStatus !== "reported_broken"
      );
      this.btnOverlayReportBroken.classList.toggle("hidden", !canReport);
    }
  }

  _setVideoStream(streamUrl, { usingProxy = false } = {}) {
    if (!this.videoPlayer) return;
    this._usingProxy = Boolean(usingProxy);
    this._playbackErrorActive = false;
    this.videoPlayer.src = streamUrl;
    this.videoPlayer.load?.();
    this.videoPlayer.currentTime = 0;
  }

  async prepareAndLoadVideo(video, { force = false, rebuild = false } = {}) {
    if (!video) return;
    this.cancelPlaybackPrepare();
    const reqId = this._playbackReqSeq;
    const targetRelPath = video.rel_path;
    const directUrl = `/api/stream_video?path=${encodeURIComponent(targetRelPath)}`;

    if (force || rebuild) {
      this.showPlaybackProgress(
        "Đang chuyển mã H.264...",
        "Đang chuẩn bị bản phát tương thích cho trình duyệt.",
        null
      );
    }

    try {
      const res = await fetch("/api/prepare_playback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          video_path: targetRelPath,
          force: Boolean(force),
          rebuild: Boolean(rebuild)
        })
      });
      if (reqId !== this._playbackReqSeq || this.currentVideo?.rel_path !== targetRelPath) return;

      if (!res.ok) {
        if (force || rebuild) {
          let errMsg = `HTTP ${res.status}`;
          try {
            const errData = await res.json();
            if (errData?.error) errMsg = errData.error;
          } catch (_) {}
          this.showPlaybackError(
            "Không thể chuyển mã video",
            `Lỗi tạo bản phát tương thích (${errMsg}). Bạn có thể thử lại hoặc báo lỗi video.`
          );
          return;
        }
        this.hidePlaybackOverlay();
        this._setVideoStream(directUrl, { usingProxy: false });
        return;
      }

      const data = await res.json();
      if (reqId !== this._playbackReqSeq || this.currentVideo?.rel_path !== targetRelPath) return;

      if (data.status === "direct") {
        this.hidePlaybackOverlay();
        this._setVideoStream(data.stream_url || directUrl, { usingProxy: false });
        return;
      }

      if (data.status === "ready") {
        this.hidePlaybackOverlay();
        this._setVideoStream(data.stream_url, { usingProxy: true });
        return;
      }

      if (data.status === "processing" && data.job_id) {
        const codecLabel = data.probe?.codec_name
          ? String(data.probe.codec_name).toUpperCase()
          : "khó tương thích";
        const hdrSuffix = data.probe?.is_hdr ? " (HDR)" : "";
        this.showPlaybackProgress(
          "Đang chuyển mã H.264 để phát mượt...",
          `Video chuẩn ${codecLabel}${hdrSuffix} — đang chuyển mã H.264 để phát mượt trên trình duyệt.`,
          0
        );
        this.pollPlaybackProgress(data.job_id, targetRelPath, reqId);
        return;
      }

      if (force || rebuild) {
        this.showPlaybackError(
          "Không thể phát video",
          "Phản hồi chuyển mã không hợp lệ. Bạn có thể thử lại hoặc báo lỗi video."
        );
      } else {
        this.hidePlaybackOverlay();
        this._setVideoStream(directUrl, { usingProxy: false });
      }
    } catch (err) {
      if (reqId !== this._playbackReqSeq || this.currentVideo?.rel_path !== targetRelPath) return;
      if (force || rebuild) {
        this.showPlaybackError(
          "Không thể chuyển mã video",
          `Lỗi kết nối khi chuẩn bị bản phát H.264: ${err.message || "Không rõ nguyên nhân"}.`
        );
      } else {
        this.hidePlaybackOverlay();
        this._setVideoStream(directUrl, { usingProxy: false });
      }
    }
  }

  pollPlaybackProgress(jobId, targetRelPath, reqId) {
    if (this.playbackPollTimer) {
      clearInterval(this.playbackPollTimer);
      this.playbackPollTimer = null;
    }
    let pollErrors = 0;

    this.playbackPollTimer = setInterval(async () => {
      if (reqId !== this._playbackReqSeq || this.currentVideo?.rel_path !== targetRelPath) {
        if (this.playbackPollTimer) {
          clearInterval(this.playbackPollTimer);
          this.playbackPollTimer = null;
        }
        return;
      }

      try {
        const res = await fetch(`/api/prepare_playback_progress?job_id=${encodeURIComponent(jobId)}`);
        if (reqId !== this._playbackReqSeq || this.currentVideo?.rel_path !== targetRelPath) return;

        if (!res.ok) {
          if (res.status === 404 || ++pollErrors >= 5) {
            this.cancelPlaybackPrepare();
            this.showPlaybackError(
              "Không thể theo dõi chuyển mã",
              `Máy chủ không trả về tiến trình chuyển mã (HTTP ${res.status}). Bạn có thể thử lại hoặc báo lỗi video.`
            );
          }
          return;
        }

        pollErrors = 0;
        const job = await res.json();
        if (reqId !== this._playbackReqSeq || this.currentVideo?.rel_path !== targetRelPath) return;

        const pct = Math.max(0, Math.min(100, Number(job.progress || 0)));
        if (job.status === "finished") {
          this.cancelPlaybackPrepare();
          this.hidePlaybackOverlay();
          this._setVideoStream(job.stream_url, { usingProxy: true });
          return;
        }

        if (job.status === "failed") {
          this.cancelPlaybackPrepare();
          this.showPlaybackError(
            "Chuyển mã video thất bại",
            job.error || job.message || "Không thể chuyển mã sang H.264. Bạn có thể thử lại hoặc báo lỗi video."
          );
          return;
        }

        this.showPlaybackProgress(
          "Đang chuyển mã H.264 để phát mượt...",
          job.message || "Đang xử lý video bằng FFmpeg...",
          pct
        );
      } catch (_) {
        if (reqId !== this._playbackReqSeq || this.currentVideo?.rel_path !== targetRelPath) return;
        if (++pollErrors >= 5) {
          this.cancelPlaybackPrepare();
          this.showPlaybackError(
            "Mất kết nối khi chuyển mã",
            "Không thể kết nối tới máy chủ cục bộ để theo dõi tiến trình chuyển mã."
          );
        }
      }
    }, 500);
  }

  handleVideoError() {
    if (!this.currentVideo || !this.videoPlayer) return;
    const rawSrc = typeof this.videoPlayer.getAttribute === "function"
      ? this.videoPlayer.getAttribute("src")
      : this.videoPlayer.src;
    if (!rawSrc) return;

    if (!this._usingProxy && !this._triedForceProxy) {
      this._triedForceProxy = true;
      this.prepareAndLoadVideo(this.currentVideo, { force: true, rebuild: false });
      return;
    }

    const detail = this._usingProxy
      ? "Trình duyệt không giải mã được cả bản chuyển mã H.264. Video có thể bị hỏng hoặc sai định dạng."
      : "Trình duyệt không giải mã được video này. Bạn có thể thử chuyển mã tương thích (H.264) hoặc báo lỗi video.";
    this.showPlaybackError("Không phát được video", detail);
  }

  /**
   * Select and load a video
   */
  async selectVideo(video) {
    if (!video) return;

    // Check if previous video had unsaved changes, save to local draft
    if (this.isDirty && this.currentVideo) {
      this.saveLocalDraft(true);
    }

    this._mutationSeq += 1;
    const selectReqId = ++this._selectReqSeq;
    this.cancelPlaybackPrepare();
    this._usingProxy = false;
    this._triedForceProxy = false;
    this._playbackErrorActive = false;

    this.currentVideo = video;
    this.currentVideoIndex = this.videos.findIndex((v) => v.rel_path === video.rel_path);

    // Immediately clear previous video source & stale HUD before awaiting metadata
    if (this.videoPlayer) {
      this.videoPlayer.pause?.();
      this.videoPlayer.removeAttribute("src");
      this.videoPlayer.load?.();
    }
    this.videoInfo = { fps: 30.0, duration_sec: 0, total_frames: 0, width: 0, height: 0 };
    if (this.timeDisplay) this.timeDisplay.textContent = "00:00.000 / 00:00.000";
    if (this.frameDisplay) this.frameDisplay.textContent = "Frame 0 / 0";
    if (this.headerVideoMeta) this.headerVideoMeta.textContent = "Đang tải...";
    this.timeline?.setDuration(0);
    this.timeline?.setCurrentTime(0);
    this.hidePlaybackOverlay();

    // Update Header Title
    if (this.currentVideoTitle) this.currentVideoTitle.textContent = video.name;
    if (this.videoEmptyPrompt) this.videoEmptyPrompt.classList.add("hidden");

    this.updateVideoStatusBadge(video.status);
    window.remoteSync?.onVideoSelected(video);
    this.renderPlaylist();

    // Reset in-memory annotations
    this.resetEvents();
    this.isDirty = false;
    this.isConfirmed = false;

    // Fetch video metadata (fps, duration, resolution)
    try {
      const res = await fetch(`/api/video_info?path=${encodeURIComponent(video.rel_path)}`);
      if (selectReqId !== this._selectReqSeq || this.currentVideo?.rel_path !== video.rel_path) return;
      if (res.ok) {
        this.videoInfo = await res.json();
        if (selectReqId !== this._selectReqSeq || this.currentVideo?.rel_path !== video.rel_path) return;
      } else {
        this.videoInfo = { fps: 30.0, duration_sec: 0, total_frames: 0, width: 1920, height: 1080 };
      }
    } catch {
      if (selectReqId !== this._selectReqSeq || this.currentVideo?.rel_path !== video.rel_path) return;
      this.videoInfo = { fps: 30.0, duration_sec: 0, total_frames: 0, width: 1920, height: 1080 };
    }

    // Update video specs in header
    if (this.headerVideoMeta) {
      const fpsVal = Number(this.videoInfo.fps) || 30.0;
      this.headerVideoMeta.textContent = `${this.videoInfo.width}×${this.videoInfo.height} · ${fpsVal.toFixed(1)} FPS`;
    }

    // Configure Timeline
    if (this.timeline) {
      this.timeline.setDuration(this.videoInfo.duration_sec);
      this.timeline.setFps(this.videoInfo.fps);
      this.timeline.setCurrentTime(0);
    }
    this.updateHUD(0);

    // Prepare playback (direct stream or H.264 proxy)
    this.prepareAndLoadVideo(video, { force: false });

    // Load Annotation (Remote JSON or Local Draft)
    await this.loadAnnotation(video, selectReqId);
    if (selectReqId !== this._selectReqSeq || this.currentVideo?.rel_path !== video.rel_path) return;

    this.updateConfirmNote();
    this.updateStepReadout();
    this.updateStepDots();
    this.renderPlaylist();
    this.updateProgressStats();
  }

  /**
   * Reset events map for fresh video
   */
  resetEvents() {
    this.eventsByStep = {
      "B1": null,
      "B2": null,
      "B3": null,
      "B4": null,
      "B5": null,
      "B6a": null,
      "B6b": null,
      "B7": null,
      "B8": null,
      "B9": null
    };
  }

  /**
   * Load Annotation from Backend API or Local Draft
   */
  async loadAnnotation(video, selectReqId = this._selectReqSeq) {
    // 1. Try local draft first
    const draftKey = `kttc_draft_${video.rel_path}`;
    const localDraft = localStorage.getItem(draftKey);

    let loaded = false;

    // 2. Fetch server annotation
    try {
      const res = await fetch(`/api/annotation?path=${encodeURIComponent(video.rel_path)}`);
      if (selectReqId !== this._selectReqSeq || this.currentVideo?.rel_path !== video.rel_path) return;
      if (res.ok) {
        const data = await res.json();
        if (selectReqId !== this._selectReqSeq || this.currentVideo?.rel_path !== video.rel_path) return;
        if (data.status === "ok" && data.annotation && Array.isArray(data.annotation.events)) {
          // Parse events
          let countedActive = 0;
          data.annotation.events.forEach((ev) => {
            let label = ev.label;
            if (label === "B6_clean") label = "B6a";
            if (label === "B6_cut") label = "B6b";

            if (this.eventsByStep.hasOwnProperty(label)) {
              countedActive += 1;
              this.eventsByStep[label] = {
                start_sec: ev.start_sec !== undefined ? Number(ev.start_sec) : null,
                key_sec: ev.key_sec !== undefined ? Number(ev.key_sec) : null,
                end_sec: ev.end_sec !== undefined ? Number(ev.end_sec) : null
              };
            }
          });
          loaded = true;

          const activeCount = typeof data.active_count === "number" ? data.active_count : countedActive;
          let serverConfirmed = false;
          if (activeCount > 0) {
            if (typeof data.confirmed === "boolean") {
              serverConfirmed = data.confirmed;
            } else if (typeof data.annotation.confirmed === "boolean") {
              serverConfirmed = data.annotation.confirmed;
            } else {
              serverConfirmed = activeCount >= 8;
            }
          }
          const serverStatus = data.annotation_status || (
            activeCount === 0 ? "not_annotated" : (serverConfirmed ? "annotated" : "in_progress")
          );

          video.status = serverStatus;
          video.active_count = activeCount;
          video.confirmed = serverConfirmed;
          this.isConfirmed = serverConfirmed;
          this.isDirty = false;
          this.updateVideoStatusBadge(serverStatus);

          if (serverConfirmed) {
            this.updateSaveStatus("Đã xác nhận Xong");
          } else if (activeCount > 0) {
            this.updateSaveStatus("Đã tự động lưu · Cần Ctrl+S xác nhận");
          } else {
            this.updateSaveStatus("Chưa gán");
          }
        }
      }
    } catch (err) {
      console.warn("Could not fetch remote annotation:", err);
    }

    if (selectReqId !== this._selectReqSeq || this.currentVideo?.rel_path !== video.rel_path) return;

    // 3. Fallback to local draft if remote had no annotation
    if (!loaded && localDraft) {
      try {
        const parsed = JSON.parse(localDraft);
        if (parsed.events) {
          this.eventsByStep = parsed.events;
          this.isDirty = true;
          this.isConfirmed = false;
          this.updateSaveStatus("Bản nháp cục bộ · Cần Ctrl+S xác nhận");
        }
      } catch (err) {
        console.error("Failed to parse local draft:", err);
      }
    } else if (!loaded) {
      this.isConfirmed = false;
      this.updateSaveStatus("Chưa gán");
    }

    // Sync with timeline
    if (this.timeline) {
      this.timeline.setEvents(this.eventsByStep, this.activeStep);
    }
  }

  /**
   * Update HUD video time & frame display
   */
  updateHUD(explicitTime = null) {
    if (!this.videoPlayer) return;

    const curTime = (explicitTime !== null && explicitTime !== undefined)
      ? Math.max(0, Number(explicitTime) || 0)
      : (this.videoPlayer.currentTime || 0);
    const durTime = Number(this.videoInfo.duration_sec) ||
      (Number.isFinite(this.videoPlayer.duration) ? this.videoPlayer.duration : 0);
    const fps = this.videoInfo.fps || 30.0;

    const curFrame = Math.floor(curTime * fps);
    const totalFrames = this.videoInfo.total_frames || Math.floor(durTime * fps);

    if (this.timeDisplay) {
      this.timeDisplay.textContent = `${this.formatTime(curTime)} / ${this.formatTime(durTime)}`;
    }
    if (this.frameDisplay) {
      this.frameDisplay.textContent = `Frame ${curFrame} / ${totalFrames}`;
    }
  }

  /**
   * Play / Pause toggle
   */
  togglePlayPause() {
    if (!this.videoPlayer) return;
    if (this.videoPlayer.paused) {
      this.videoPlayer.play();
    } else {
      this.videoPlayer.pause();
    }
    this.updatePlayPauseButton();
  }

  updatePlayPauseButton() {
    if (!this.videoPlayer) return;
    const isPlaying = !this.videoPlayer.paused;
    if (this.playIcon) this.playIcon.textContent = isPlaying ? "❚❚" : "▶";
    if (this.playText) this.playText.textContent = isPlaying ? "Tạm dừng" : "Phát";
  }

  /**
   * Step backward or forward by 1 frame
   */
  stepFrame(direction = 1) {
    if (!this.videoPlayer) return;
    this.videoPlayer.pause();

    const fps = this.videoInfo.fps || 30.0;
    const frameDur = 1 / fps;
    const dur = this.videoInfo.duration_sec || this.videoPlayer.duration || 0;

    const newTime = Math.max(0, Math.min(dur, this.videoPlayer.currentTime + direction * frameDur));
    this.videoPlayer.currentTime = newTime;
    this.updateHUD();
    this.timeline?.setCurrentTime(newTime);
  }

  /**
   * Step backward or forward by seconds
   */
  stepSeconds(deltaSec = 1.0) {
    if (!this.videoPlayer) return;
    const dur = this.videoInfo.duration_sec || this.videoPlayer.duration || 0;
    const newTime = Math.max(0, Math.min(dur, this.videoPlayer.currentTime + deltaSec));
    this.videoPlayer.currentTime = newTime;
    this.updateHUD();
    this.timeline?.setCurrentTime(newTime);
  }

  /**
   * Set Playback Speed
   */
  setPlaybackSpeed(speed) {
    if (this.videoPlayer) {
      this.videoPlayer.playbackRate = speed;
    }
    this.speedBtns.forEach((btn) => {
      const s = parseFloat(btn.dataset.speed);
      btn.classList.toggle("active", s === speed);
    });
  }

  /**
   * Toggle Mute
   */
  toggleMute() {
    if (!this.videoPlayer) return;
    this.videoPlayer.muted = !this.videoPlayer.muted;
    if (this.btnMute) {
      this.btnMute.classList.toggle("text-rose-400", this.videoPlayer.muted);
      this.btnMute.title = this.videoPlayer.muted ? "Đã tắt tiếng (bấm để bật)" : "Bật / Tắt tiếng";
      this.showToast(this.videoPlayer.muted ? "Đã tắt tiếng video" : "Đã bật tiếng video", "🔊", 1500);
    }
  }

  /**
   * Decoupled Seek Queue & Fast-Seek Scrubbing
   */
  handleSeekStart(time) {
    if (!this.videoPlayer) return;
    this.wasPlayingBeforeDrag = !this.videoPlayer.paused;
    if (this.wasPlayingBeforeDrag) {
      this.videoPlayer.pause();
    }
    this.wasMutedBeforeDrag = this.videoPlayer.muted;
    this.videoPlayer.muted = true;
    this.dispatchVideoSeek(time, true);
  }

  handleSeekMove(time) {
    if (!this.videoPlayer) return;
    this.updateHUD(time);
    this.dispatchVideoSeek(time, true);
  }

  handleSeekEnd(time) {
    if (!this.videoPlayer) return;
    this.dispatchVideoSeek(time, false);
    this.videoPlayer.muted = this.wasMutedBeforeDrag;
    if (this.wasPlayingBeforeDrag) {
      const playPromise = this.videoPlayer.play();
      if (playPromise && typeof playPromise.catch === "function") {
        playPromise.catch(() => {});
      }
    }
  }

  dispatchVideoSeek(time, isFast = true) {
    if (!this.videoPlayer) return;
    const target = Math.max(0, Number(time) || 0);

    if (this.isSeeking) {
      this.pendingSeekTime = { time: target, isFast };
      return;
    }

    this.isSeeking = true;
    if (isFast && typeof this.videoPlayer.fastSeek === "function") {
      this.videoPlayer.fastSeek(target);
    } else {
      this.videoPlayer.currentTime = target;
    }
  }

  handleVideoSeeked() {
    this.isSeeking = false;
    if (this.pendingSeekTime !== null) {
      const { time, isFast } = this.pendingSeekTime;
      this.pendingSeekTime = null;
      this.dispatchVideoSeek(time, isFast);
    } else {
      this.updateHUD();
    }
  }

  /**
   * Switch Active Step (B1..B9, B0)
   */
  setActiveStep(step) {
    if (step === "B0") {
      this.showToast("B0 là khoảng nghỉ được tự động điền trong các khoảng trống.", "ℹ️");
      return;
    }

    if (this.autoAdvanceTimer) {
      clearTimeout(this.autoAdvanceTimer);
      this.autoAdvanceTimer = null;
    }

    this.activeStep = step;

    // Update step pills UI
    this.stepPills.forEach((pill) => {
      pill.classList.toggle("active", pill.dataset.step === step);
    });

    // Update Right Panel Guide
    this.updateGuidePanel(step);

    // Update Readout & Timeline
    this.updateStepReadout();
    this.timeline?.setActiveStep(step);
  }

  /**
   * Switch to relative step (-1 for previous, +1 for next)
   */
  stepRelative(delta) {
    const steps = ["B1", "B2", "B3", "B4", "B5", "B6a", "B6b", "B7", "B8", "B9"];
    let idx = steps.indexOf(this.activeStep);
    if (idx === -1) {
      this.setActiveStep(delta > 0 ? steps[0] : steps[steps.length - 1]);
      return;
    }
    const targetIdx = idx + delta;
    if (targetIdx < 0) {
      this.showToast("Đang ở bước đầu tiên (B1)", "ℹ️");
      return;
    }
    if (targetIdx >= steps.length) {
      this.showToast("Đang ở bước cuối cùng (B9)", "ℹ️");
      return;
    }
    this.setActiveStep(steps[targetIdx]);
  }

  /**
   * Check if a step has all 3 valid marks: start < key < end
   */
  isStepCompleted(step) {
    const data = this.eventsByStep[step];
    if (!data) return false;
    const { start_sec, key_sec, end_sec } = data;
    return (
      start_sec !== null &&
      key_sec !== null &&
      end_sec !== null &&
      end_sec > start_sec &&
      key_sec > start_sec &&
      key_sec < end_sec
    );
  }

  /**
   * Automatically advance to next step in sequence if enabled
   */
  triggerAutoAdvance(currentStep) {
    if (!this.isAutoAdvanceEnabled) return;

    const steps = ["B1", "B2", "B3", "B4", "B5", "B6a", "B6b", "B7", "B8", "B9"];
    const idx = steps.indexOf(currentStep);
    if (idx === -1) return;

    if (this.autoAdvanceTimer) {
      clearTimeout(this.autoAdvanceTimer);
      this.autoAdvanceTimer = null;
    }

    if (idx < steps.length - 1) {
      const nextStep = steps[idx + 1];
      this.showToast(`[${currentStep}] Đã gán xong & tự động lưu! ➔ Chuyển sang ${nextStep}...`, "⚡");
      this.autoAdvanceTimer = setTimeout(() => {
        this.autoAdvanceTimer = null;
        this.setActiveStep(nextStep);
      }, 450);
    } else {
      this.showToast(`🎉 Hoàn thành ${currentStep} & tự động lưu! Nhấn Ctrl+S để xác nhận Xong.`, "✅");
    }
  }

  /**
   * Set 3-Point Mark: 'start', 'key', 'end'
   */
  setMark(type) {
    if (!this.currentVideo || !this.videoPlayer) {
      this.showToast("Vui lòng chọn video trước khi đặt mốc!", "⚠️");
      return;
    }

    const t = Math.round(this.videoPlayer.currentTime * 1000) / 1000;
    const step = this.activeStep;

    const wasCompleted = this.isStepCompleted(step);

    if (!this.eventsByStep[step]) {
      this.eventsByStep[step] = { start_sec: null, key_sec: null, end_sec: null };
    }

    const cur = this.eventsByStep[step];
    const s = cur.start_sec !== null && cur.start_sec !== undefined && !isNaN(cur.start_sec) ? Number(cur.start_sec) : null;
    const k = cur.key_sec !== null && cur.key_sec !== undefined && !isNaN(cur.key_sec) ? Number(cur.key_sec) : null;
    const e = cur.end_sec !== null && cur.end_sec !== undefined && !isNaN(cur.end_sec) ? Number(cur.end_sec) : null;

    if (type === "start") {
      // START validation:
      // Không cho đặt START sau END
      if (e !== null && t >= e) {
        this.showToast(`[${step}] Không thể đặt: START (${this.formatTime(t)}) phải trước END (${this.formatTime(e)})!`, "⚠️");
        return;
      }
      // Không cho đặt START sau KEY_TIME
      if (k !== null && t >= k) {
        this.showToast(`[${step}] Không thể đặt: START (${this.formatTime(t)}) phải trước KEY_TIME (${this.formatTime(k)})!`, "⚠️");
        return;
      }
      this.eventsByStep[step].start_sec = t;
      this.showToast(`[${step}] Đã đặt START: ${this.formatTime(t)}`, "🟢");
    } else if (type === "key") {
      // KEY validation:
      // Luồng bắt buộc: S -> K -> E (phải có START trước)
      if (s === null) {
        this.showToast(`[${step}] Vui lòng đặt START (S) trước khi đặt KEY_TIME (K)!`, "⚠️");
        return;
      }
      // Không cho đặt KEY trước hoặc bằng START
      if (t <= s) {
        this.showToast(`[${step}] Không thể đặt: KEY_TIME (${this.formatTime(t)}) phải sau START (${this.formatTime(s)})!`, "⚠️");
        return;
      }
      // Không cho đặt KEY sau hoặc bằng END (nếu đã có END)
      if (e !== null && t >= e) {
        this.showToast(`[${step}] Không thể đặt: KEY_TIME (${this.formatTime(t)}) phải trước END (${this.formatTime(e)})!`, "⚠️");
        return;
      }
      this.eventsByStep[step].key_sec = t;
      this.showToast(`[${step}] Đã đặt KEY_TIME: ${this.formatTime(t)}`, "⭐");
    } else if (type === "end") {
      // END validation:
      // Luồng bắt buộc: S -> K -> E (phải có START và KEY_TIME trước)
      if (s === null) {
        this.showToast(`[${step}] Vui lòng đặt START (S) trước khi đặt END (E)!`, "⚠️");
        return;
      }
      if (k === null) {
        this.showToast(`[${step}] Vui lòng đặt KEY_TIME (K) trước khi đặt END (E)! (Luồng chuẩn: S ➔ K ➔ E)`, "⚠️");
        return;
      }
      // Không cho đặt END trước hoặc bằng START
      if (t <= s) {
        this.showToast(`[${step}] Không thể đặt: END (${this.formatTime(t)}) phải sau START (${this.formatTime(s)})!`, "⚠️");
        return;
      }
      // Không cho đặt END trước hoặc bằng KEY
      if (t <= k) {
        this.showToast(`[${step}] Không thể đặt: END (${this.formatTime(t)}) phải sau KEY_TIME (${this.formatTime(k)})!`, "⚠️");
        return;
      }
      this.eventsByStep[step].end_sec = t;
      this.showToast(`[${step}] Đã đặt END: ${this.formatTime(t)}`, "🔴");
    }

    this._mutationSeq += 1;
    this.isDirty = true;
    this.isConfirmed = false;
    this.updateSaveStatus("Chưa lưu");
    this.updateStepReadout();
    this.updateStepDots();
    this.timeline?.setEvents(this.eventsByStep, this.activeStep);

    // Auto-save whenever a step is completed, and auto-advance if enabled
    const isNowCompleted = this.isStepCompleted(step);
    if (isNowCompleted) {
      this.autoSaveAnnotation();
      if (this.isAutoAdvanceEnabled) {
        if (!wasCompleted || type === "end") {
          this.triggerAutoAdvance(step);
        }
      } else {
        this.showToast(`[${step}] Đã gán xong & tự động lưu! (Nhấn Ctrl+S để xác nhận Xong)`, "💾");
      }
    } else {
      this.updateConfirmNote();
    }
  }

  /**
   * Clear active step marks
   */
  clearActiveStep() {
    const step = this.activeStep;
    if (this.eventsByStep[step]) {
      const wasCompleted = this.isStepCompleted(step);
      this.eventsByStep[step] = null;
      this._mutationSeq += 1;
      this.updateStepReadout();
      this.updateStepDots();
      this.timeline?.setEvents(this.eventsByStep, this.activeStep);
      this.showToast(`Đã xóa mốc của bước ${step}`, "🗑️");

      if (wasCompleted) {
        this.isConfirmed = false;
        this.autoSaveAnnotation();
      } else {
        this.isDirty = true;
        this.updateSaveStatus("Chưa lưu");
        this.updateConfirmNote();
      }
    }
  }

  /**
   * Update Step Readout Box & Validation Alert
   */
  updateStepReadout() {
    const step = this.activeStep;
    const data = this.eventsByStep[step];

    const guide = window.getGuideStep ? window.getGuideStep(step) : null;
    const stepName = guide ? `${guide.step_num} · ${guide.name}` : step;

    if (this.curStepLabel) this.curStepLabel.textContent = stepName;

    const s = data ? data.start_sec : null;
    const k = data ? data.key_sec : null;
    const e = data ? data.end_sec : null;

    if (this.curStepStart) {
      this.curStepStart.textContent = s !== null ? this.formatTime(s) : "--:--.---";
      this.curStepStart.className = s !== null
        ? "text-[15px] font-mono font-bold text-emerald-300 tabular-nums cursor-pointer hover:underline"
        : "text-[15px] font-mono font-bold text-slate-300 tabular-nums";
      this.curStepStart.title = s !== null ? `Nhảy tới mốc START (${this.formatTime(s)})` : "";
    }

    if (this.curStepKey) {
      this.curStepKey.textContent = k !== null ? this.formatTime(k) : "--:--.---";
      this.curStepKey.className = k !== null
        ? "text-[15px] font-mono font-bold text-amber-300 tabular-nums cursor-pointer hover:underline"
        : "text-[15px] font-mono font-bold text-slate-300 tabular-nums";
      this.curStepKey.title = k !== null ? `Nhảy tới mốc KEY_TIME (${this.formatTime(k)})` : "";
    }

    if (this.curStepEnd) {
      this.curStepEnd.textContent = e !== null ? this.formatTime(e) : "--:--.---";
      this.curStepEnd.className = e !== null
        ? "text-[15px] font-mono font-bold text-rose-300 tabular-nums cursor-pointer hover:underline"
        : "text-[15px] font-mono font-bold text-slate-300 tabular-nums";
      this.curStepEnd.title = e !== null ? `Nhảy tới mốc END (${this.formatTime(e)})` : "";
    }

    if (this.btnSetStart) {
      this.btnSetStart.classList.toggle("is-set", s !== null);
    }
    if (this.btnSetKey) {
      this.btnSetKey.classList.toggle("is-set", k !== null);
      this.btnSetKey.classList.toggle("opacity-60", s === null);
      this.btnSetKey.title = s === null ? "Cần đặt mốc START (S) trước (Luồng: S ➔ K ➔ E)" : "Đặt KEY_TIME (Phím K)";
    }
    if (this.btnSetEnd) {
      this.btnSetEnd.classList.toggle("is-set", e !== null);
      const canSetE = s !== null && k !== null;
      this.btnSetEnd.classList.toggle("opacity-60", !canSetE);
      this.btnSetEnd.title = !canSetE ? "Cần đặt mốc START (S) và KEY_TIME (K) trước (Luồng: S ➔ K ➔ E)" : "Đặt END (Phím E)";
    }

    let durText = "-- s";
    if (s !== null && e !== null && e > s) {
      durText = `${(e - s).toFixed(2)} s`;
    }
    if (this.curStepDuration) this.curStepDuration.textContent = durText;

    // Validation Alert check
    if (this.stepValidationAlert && this.stepValidationMsg) {
      let errorMsg = null;

      if (s !== null && k !== null && k <= s) {
        errorMsg = "Mốc không hợp lệ: KEY_TIME phải lớn hơn START.";
      } else if (s !== null && e !== null && e <= s) {
        errorMsg = "Mốc thời gian không hợp lệ: START phải nhỏ hơn END.";
      } else if (k !== null && e !== null && e <= k) {
        errorMsg = "Mốc không hợp lệ: END phải lớn hơn KEY_TIME.";
      }

      if (errorMsg) {
        this.stepValidationMsg.textContent = errorMsg;
        this.stepValidationAlert.classList.remove("hidden");
      } else {
        this.stepValidationAlert.classList.add("hidden");
      }
    }
  }

  /**
   * Update Status Dots in Step Pills
   */
  updateStepDots() {
    this.stepPills.forEach((pill) => {
      const step = pill.dataset.step;
      const dot = pill.querySelector(".step-dot");
      if (!dot || !step) return;

      dot.className = "step-dot";
      const data = this.eventsByStep[step];

      if (!data || (data.start_sec === null && data.key_sec === null && data.end_sec === null)) {
        dot.classList.add("empty");
      } else if (
        data.start_sec !== null &&
        data.end_sec !== null &&
        data.key_sec !== null &&
        data.end_sec > data.start_sec &&
        data.key_sec > data.start_sec &&
        data.key_sec < data.end_sec
      ) {
        dot.classList.add("completed");
      } else {
        dot.classList.add("partial");
      }
    });
  }

  /**
   * Update Dynamic Guideline Companion (Right Panel) & Button Subtext Cues
   */
  updateGuidePanel(stepId) {
    const guide = window.getGuideStep ? window.getGuideStep(stepId) : null;
    if (!guide) return;

    if (this.guideStepDuration) {
      this.guideStepDuration.textContent = (guide.duration || "").replace(/^⏱️\s*/, "");
    }
    if (this.guideStepTitle) this.guideStepTitle.textContent = `${guide.step_num} · ${guide.name}`;

    // 1. Action Buttons Subtext Hints (concise 1-line cue)
    if (guide.moments) {
      const getShortHint = (txt) => {
        if (!txt) return "";
        let clean = txt.replace(/^(kho\u1ea3nh kh\u1eafc|k\u1ef9 thu\u1eadt vi\u00ean|ktv)\s*/gi, "").trim();
        clean = clean.replace(/^(kho\u1ea3nh kh\u1eafc|k\u1ef9 thu\u1eadt vi\u00ean|ktv)\s*/gi, "").trim();
        return clean.charAt(0).toUpperCase() + clean.slice(1);
      };

      if (this.btnSetStartSub) {
        this.btnSetStartSub.textContent = getShortHint(guide.moments.S);
      }
      if (this.btnSetKeySub) {
        this.btnSetKeySub.textContent = getShortHint(guide.moments.Key);
      }
      if (this.btnSetEndSub) {
        this.btnSetEndSub.textContent = getShortHint(guide.moments.E);
      }
    }

    // 2. Update Reference Images & Unified Captions
    if (guide.images) {
      if (this.guideImgStart && guide.images.start) {
        this.guideImgStart.src = guide.images.start.url;
      }
      if (this.guideImgKey && guide.images.key) {
        this.guideImgKey.src = guide.images.key.url;
      }
      if (this.guideImgEnd && guide.images.end) {
        this.guideImgEnd.src = guide.images.end.url;
      }
    }

    if (guide.moments) {
      if (this.guideCaptionStart) this.guideCaptionStart.textContent = guide.moments.S || "";
      if (this.guideCaptionKey) this.guideCaptionKey.textContent = guide.moments.Key || "";
      if (this.guideCaptionEnd) this.guideCaptionEnd.textContent = guide.moments.E || "";
    }

    if (this.guideToolName) this.guideToolName.textContent = guide.tool_name || "";
    if (this.guideCriteria) this.guideCriteria.textContent = guide.criteria || "";
    if (this.guideWarning) this.guideWarning.textContent = guide.warning || "";
  }

  /**
   * Collect and validate events from in-memory map
   */
  collectEvents({ allowPartial = false } = {}) {
    const eventsList = [];
    const validationErrors = [];
    let hasPartialSteps = false;

    for (const [step, data] of Object.entries(this.eventsByStep)) {
      if (!data) continue;

      const rawS = data.start_sec;
      const rawK = data.key_sec;
      const rawE = data.end_sec;

      const hasS = rawS !== null && rawS !== undefined && rawS !== "" && !isNaN(Number(rawS));
      const hasK = rawK !== null && rawK !== undefined && rawK !== "" && !isNaN(Number(rawK));
      const hasE = rawE !== null && rawE !== undefined && rawE !== "" && !isNaN(Number(rawE));

      const s = hasS ? Number(rawS) : null;
      const k = hasK ? Number(rawK) : null;
      const e = hasE ? Number(rawE) : null;

      // Skip empty steps
      if (s === null && k === null && e === null) continue;

      let label = step;
      if (label === "B6a") label = "B6_clean";
      if (label === "B6b") label = "B6_cut";

      // Validate completeness
      if (s === null || e === null) {
        hasPartialSteps = true;
        if (!allowPartial) validationErrors.push(`Bước ${step}: Thiếu mốc START hoặc END`);
        continue;
      }
      if (k === null) {
        hasPartialSteps = true;
        if (!allowPartial) validationErrors.push(`Bước ${step}: Thiếu mốc then chốt KEY_TIME`);
        continue;
      }
      if (s >= e) {
        hasPartialSteps = true;
        if (!allowPartial) validationErrors.push(`Bước ${step}: START (${s}s) >= END (${e}s)`);
        continue;
      }
      if (k <= s || k >= e) {
        hasPartialSteps = true;
        if (!allowPartial) {
          validationErrors.push(`Bước ${step}: KEY_TIME (${k}s) phải nằm giữa START (${s}s) và END (${e}s)`);
        }
        continue;
      }

      eventsList.push({
        label: label,
        start_sec: s,
        key_sec: k,
        end_sec: e
      });
    }

    return { eventsList, validationErrors, hasPartialSteps };
  }

  /**
   * Serialize save requests so auto-save and manual Ctrl+S confirm never race out of order
   */
  _enqueueSave(taskFn) {
    const next = this._saveChain.then(taskFn, taskFn);
    this._saveChain = next.then(() => {}, () => {});
    return next;
  }

  /**
   * Auto-save completed steps without confirming video as 'annotated'
   */
  autoSaveAnnotation() {
    return this.saveAnnotation({ confirm: false, isAutoSave: true });
  }

  /**
   * Save Annotation via POST /api/annotation
   */
  async saveAnnotation(options = {}) {
    const { confirm = true, isAutoSave = false } = options;
    if (!this.currentVideo) {
      if (!isAutoSave) {
        this.showToast("Chưa chọn video để lưu!", "⚠️");
      }
      return false;
    }

    const { eventsList, validationErrors, hasPartialSteps } = this.collectEvents({ allowPartial: isAutoSave });
    if (!isAutoSave && validationErrors.length > 0) {
      this.showToast(`Lỗi: ${validationErrors[0]}`, "❌");
      return false;
    }

    const targetVideo = this.currentVideo;
    const targetRelPath = targetVideo.rel_path;
    const reqMutationSeq = this._mutationSeq;
    const payload = {
      video_path: targetRelPath,
      fps: this.videoInfo.fps || 30.0,
      duration_sec: this.videoInfo.duration_sec || this.videoPlayer?.duration || 0,
      events: eventsList,
      confirmed: Boolean(confirm && !isAutoSave)
    };

    if (isAutoSave) {
      this.updateSaveStatus("Đang tự động lưu...");
    }

    return this._enqueueSave(async () => {
      try {
        const res = await fetch("/api/annotation", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload)
        });

        const data = await res.json();
        if (!res.ok || data.status === "error") {
          const errText = data.errors ? data.errors.join(", ") : "Lỗi lưu nhãn";
          throw new Error(errText);
        }

        const activeCount = typeof data.active_count === "number" ? data.active_count : eventsList.length;
        const newConfirmed = typeof data.confirmed === "boolean"
          ? data.confirmed
          : Boolean(confirm && !isAutoSave && activeCount > 0);
        const newStatus = data.annotation_status || (
          activeCount === 0 ? "not_annotated" : (newConfirmed ? "annotated" : "in_progress")
        );

        targetVideo.status = newStatus;
        targetVideo.active_count = activeCount;
        targetVideo.confirmed = newConfirmed;

        const stillSameVideo = Boolean(this.currentVideo && this.currentVideo.rel_path === targetRelPath);
        const noNewerMutation = this._mutationSeq === reqMutationSeq;

        if (!hasPartialSteps && (!stillSameVideo || noNewerMutation)) {
          localStorage.removeItem(`kttc_draft_${targetRelPath}`);
        } else if (hasPartialSteps && stillSameVideo && noNewerMutation) {
          this.saveLocalDraft(true);
        }

        if (stillSameVideo) {
          if (noNewerMutation) {
            this.isDirty = hasPartialSteps;
            this.isConfirmed = newConfirmed;

            const timeStr = new Date().toLocaleTimeString();
            if (isAutoSave) {
              this.updateSaveStatus(
                activeCount > 0
                  ? `Tự động lưu (${timeStr}) · Cần Ctrl+S xác nhận`
                  : `Tự động lưu (${timeStr})`
              );
            } else if (newConfirmed) {
              this.updateSaveStatus(`Đã xác nhận Xong (${timeStr})`);
              this.showToast(`✅ Đã xác nhận Xong (${activeCount} bước)!`, "✅");
            } else {
              this.updateSaveStatus(`Đã lưu · Chưa có bước (${timeStr})`);
              this.showToast("⚠️ Đã lưu JSON — cần gán ít nhất 1 bước rồi nhấn Ctrl+S để xác nhận Xong!", "⚠️");
            }
          }
          this.updateVideoStatusBadge(targetVideo.status);
          this.updateConfirmNote();
        }

        this.updateProgressStats();
        this.renderPlaylist();
        return true;
      } catch (err) {
        this.showToast(
          isAutoSave ? `Lỗi tự động lưu: ${err.message}` : `Lỗi lưu nhãn: ${err.message}`,
          "❌"
        );
        return false;
      }
    });
  }

  /**
   * Save LocalStorage draft
   */
  saveLocalDraft(silent = false) {
    if (!this.currentVideo) return;
    const draftKey = `kttc_draft_${this.currentVideo.rel_path}`;
    localStorage.setItem(
      draftKey,
      JSON.stringify({
        events: this.eventsByStep,
        timestamp: Date.now()
      })
    );
    if (!silent) {
      this.updateSaveStatus("Đã lưu nháp · Cần Ctrl+S xác nhận");
    }
  }

  /**
   * Setup 15-second auto-save interval
   */
  initAutoSave() {
    this.autoSaveTimer = setInterval(() => {
      if (this.isDirty && this.currentVideo) {
        this.saveLocalDraft();
      }
    }, 15000);
  }

  /**
   * Update Ctrl+S confirmation note banner based on current video state
   */
  updateConfirmNote() {
    if (!this.confirmCtrlSNote || !this.confirmCtrlSNoteText) return;
    const completedSteps = Object.keys(this.eventsByStep).filter((s) => this.isStepCompleted(s)).length;

    const baseNoteClass = "mx-4 mb-2 px-3 py-2 rounded-lg text-xs flex items-center gap-2 shrink-0 border ";
    if (!this.currentVideo || completedSteps === 0) {
      this.confirmCtrlSNote.className = `${baseNoteClass}bg-[#131720] border-[#262f40] text-slate-300`;
      if (this.confirmCtrlSNoteDot) {
        this.confirmCtrlSNoteDot.className = "w-2 h-2 rounded-full bg-sky-400 shrink-0";
      }
      this.confirmCtrlSNoteText.textContent =
        "Mỗi bước gán xong sẽ tự động lưu (trạng thái Đang gán). Chỉ cần gán ≥ 1 bước, nhấn Ctrl+S thủ công cho từng video để xác nhận Xong.";
    } else if (!this.isConfirmed) {
      this.confirmCtrlSNote.className = `${baseNoteClass}bg-amber-500/15 border-amber-500/40 text-amber-200`;
      if (this.confirmCtrlSNoteDot) {
        this.confirmCtrlSNoteDot.className = "w-2 h-2 rounded-full bg-amber-400 shrink-0";
      }
      this.confirmCtrlSNoteText.textContent =
        `Đang gán (${completedSteps} bước, đã tự động lưu) — Nhấn Ctrl+S thủ công để xác nhận Xong!`;
    } else {
      this.confirmCtrlSNote.className = `${baseNoteClass}bg-emerald-500/15 border-emerald-500/40 text-emerald-200`;
      if (this.confirmCtrlSNoteDot) {
        this.confirmCtrlSNoteDot.className = "w-2 h-2 rounded-full bg-emerald-400 shrink-0";
      }
      this.confirmCtrlSNoteText.textContent =
        `Đã xác nhận Xong (${completedSteps} bước) bằng Ctrl+S. Nếu chỉnh sửa thêm, nhấn Ctrl+S lại để xác nhận.`;
    }
  }

  /**
   * Update Top Header Save Status
   */
  updateSaveStatus(status) {
    if (!this.saveStatusIndicator) return;
    let dotColor = "bg-slate-500";
    if (
      status.includes("Cần Ctrl+S") ||
      status.includes("Chưa xác nhận") ||
      status.includes("nháp") ||
      status.includes("Đang tự động lưu")
    ) {
      dotColor = "bg-amber-400";
    } else if (status.includes("Đã xác nhận") || status.includes("Đã lưu") || status.includes("Đã đồng bộ")) {
      dotColor = "bg-emerald-400";
    } else if (status.includes("Chưa lưu")) {
      dotColor = "bg-rose-400";
    }

    this.saveStatusIndicator.textContent = "";
    const dot = document.createElement("span");
    dot.className = `w-2 h-2 rounded-full ${dotColor}`;
    const label = document.createElement("span");
    label.textContent = status;
    this.saveStatusIndicator.appendChild(dot);
    this.saveStatusIndicator.appendChild(label);
  }

  /**
   * Update video status badge in header
   */
  updateVideoStatusBadge(status) {
    if (!this.videoStatusBadge) return;
    this.videoStatusBadge.className = "px-2.5 py-0.5 text-xs font-semibold rounded-full shrink-0";

    if (status === "annotated") {
      this.videoStatusBadge.classList.add("badge-status-annotated");
      this.videoStatusBadge.textContent = "Xong";
    } else if (status === "in_progress") {
      this.videoStatusBadge.classList.add("badge-status-in_progress");
      this.videoStatusBadge.textContent = "Đang gán";
    } else {
      this.videoStatusBadge.classList.add("badge-status-not_annotated");
      this.videoStatusBadge.textContent = "Chưa gán";
    }
  }

  /**
   * Switch Video Relatively (Previous / Next)
   */
  switchVideoRelative(direction = 1) {
    if (this.videos.length === 0) return;
    const nextIdx = this.currentVideoIndex + direction;
    if (nextIdx >= 0 && nextIdx < this.videos.length) {
      this.selectVideo(this.videos[nextIdx]);
    } else {
      this.showToast(direction > 0 ? "Đã ở video cuối cùng!" : "Đã ở video đầu tiên!", "ℹ️");
    }
  }

  /**
   * Slicing Modal Dialog
   */
  openSliceModal() {
    if (!this.currentVideo) {
      this.showToast("Vui lòng chọn video trước khi cắt clip!", "⚠️");
      return;
    }
    if (this.sliceModal) {
      this.sliceModal.classList.remove("hidden");
      this.sliceProgressContainer?.classList.add("hidden");
      if (this.sliceClipsList) this.sliceClipsList.innerHTML = "";
    }
  }

  closeSliceModal() {
    if (this.sliceModal) {
      this.sliceModal.classList.add("hidden");
    }
    if (this.slicePollInterval) {
      clearInterval(this.slicePollInterval);
      this.slicePollInterval = null;
    }
  }

  /**
   * Trigger Slicing Job and poll progress
   */
  async startSlicing() {
    if (!this.currentVideo) return;

    // Collect valid events
    const eventsList = [];
    for (const [step, data] of Object.entries(this.eventsByStep)) {
      if (!data) continue;
      const s = Number(data.start_sec);
      const e = Number(data.end_sec);

      if (s !== null && e !== null && !isNaN(s) && !isNaN(e) && e > s) {
        let label = step;
        if (label === "B6a") label = "B6_clean";
        if (label === "B6b") label = "B6_cut";

        const rawKey = data.key_sec;
        const hasValidKey = rawKey !== null && rawKey !== undefined && rawKey !== "" && !isNaN(Number(rawKey));
        const numKey = hasValidKey ? Number(rawKey) : null;
        const finalKey = (numKey !== null && numKey > s && numKey < e) ? numKey : Number(((s + e) / 2).toFixed(3));

        eventsList.push({
          label: label,
          start_sec: s,
          end_sec: e,
          key_sec: finalKey
        });
      }
    }

    if (eventsList.length === 0) {
      this.showToast("Chưa có bước nào được gán hợp lệ để cắt!", "⚠️");
      return;
    }

    const payload = {
      video_path: this.currentVideo.rel_path,
      events: eventsList,
      slice_b0: this.chkSliceB0 ? this.chkSliceB0.checked : false,
      fast_copy: this.chkFastCopy ? this.chkFastCopy.checked : false
    };

    if (this.sliceProgressContainer) this.sliceProgressContainer.classList.remove("hidden");
    if (this.btnConfirmSlice) this.btnConfirmSlice.disabled = true;
    if (this.sliceProgressBar) this.sliceProgressBar.style.width = "0%";
    if (this.sliceProgressPct) this.sliceProgressPct.textContent = "0%";
    if (this.sliceStatusMsg) this.sliceStatusMsg.textContent = "Đang gửi yêu cầu cắt...";

    try {
      const res = await fetch("/api/slice", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });

      const data = await res.json();
      if (!res.ok || data.status !== "started") {
        throw new Error(data.error || "Không thể khởi động tiến trình cắt");
      }

      this.sliceJobId = data.job_id;
      this.pollSliceProgress(this.sliceJobId);
    } catch (err) {
      if (this.sliceStatusMsg) this.sliceStatusMsg.textContent = `Lỗi: ${err.message}`;
      if (this.btnConfirmSlice) this.btnConfirmSlice.disabled = false;
      this.showToast(`Lỗi cắt video: ${err.message}`, "❌");
    }
  }

  /**
   * Poll Slicing Progress every 500ms
   */
  pollSliceProgress(jobId) {
    if (this.slicePollInterval) clearInterval(this.slicePollInterval);

    this.slicePollInterval = setInterval(async () => {
      try {
        const res = await fetch(`/api/slice_progress?job_id=${encodeURIComponent(jobId)}`);
        if (!res.ok) {
          clearInterval(this.slicePollInterval);
          return;
        }

        const data = await res.json();
        const pct = data.progress || 0;

        if (this.sliceProgressBar) this.sliceProgressBar.style.width = `${pct}%`;
        if (this.sliceProgressPct) this.sliceProgressPct.textContent = `${pct}%`;
        if (this.sliceStatusMsg) this.sliceStatusMsg.textContent = data.message || "Đang xử lý...";

        if (data.status === "finished") {
          clearInterval(this.slicePollInterval);
          this.slicePollInterval = null;
          if (this.btnConfirmSlice) this.btnConfirmSlice.disabled = false;

          // Render clips list
          if (this.sliceClipsList && Array.isArray(data.clips)) {
            this.sliceClipsList.innerHTML = data.clips
              .map((c) => `<div class="text-emerald-400">✅ ${c}</div>`)
              .join("");
          }
          this.showToast("✂️ Cắt video hoàn tất thành công!", "✅");
        } else if (data.status === "failed") {
          clearInterval(this.slicePollInterval);
          this.slicePollInterval = null;
          if (this.btnConfirmSlice) this.btnConfirmSlice.disabled = false;
          this.showToast(`Lỗi cắt clip: ${data.message}`, "❌");
        }
      } catch (err) {
        console.error("Slice poll error:", err);
      }
    }, 500);
  }

  /**
   * Help & Photo Lightbox Modal Controls
   */
  openHelpModal() {
    this.helpModal?.classList.remove("hidden");
  }

  closeHelpModal() {
    this.helpModal?.classList.add("hidden");
  }

  openPhotoLightbox(src, caption = "") {
    if (!this.photoLightboxModal || !this.lightboxImg || !src) return;
    this.lightboxImg.src = src;
    if (this.lightboxCaption) this.lightboxCaption.textContent = caption;
    this.photoLightboxModal.classList.remove("hidden");
  }

  closePhotoLightbox() {
    this.photoLightboxModal?.classList.add("hidden");
  }

  /**
   * Switch active step relatively (Q / W)
   */
  switchStepRelative(delta = 1) {
    this.stepRelative(delta);
  }

  /**
   * Cycle playback speed (Z / X)
   */
  cyclePlaybackSpeed(delta = 1) {
    const speeds = [0.25, 0.5, 1.0, 1.5, 2.0];
    const current = this.videoPlayer ? Number(this.videoPlayer.playbackRate) || 1.0 : 1.0;
    let idx = speeds.indexOf(current);
    if (idx === -1) idx = 2;
    const nextIdx = Math.max(0, Math.min(speeds.length - 1, idx + delta));
    const nextSpeed = speeds[nextIdx];
    this.setPlaybackSpeed(nextSpeed);
    this.showToast(`Tốc độ phát: ${nextSpeed}x`, "⏩", 1400);
  }

  /**
   * Global Keyboard Shortcuts Handler
   */
  handleGlobalKeyDown(e) {
    if (window.remoteSync?.isPullLocked) {
      e.preventDefault();
      return;
    }

    // F1 -> Toggle Hotkey Modal
    if (e.key === "F1") {
      e.preventDefault();
      if (this.helpModal?.classList.contains("hidden")) {
        this.openHelpModal();
      } else {
        this.closeHelpModal();
      }
      return;
    }

    // Escape -> Close Modals (works even when typing in modal inputs)
    if (e.key === "Escape") {
      this.closePhotoLightbox();
      this.closeHelpModal();
      this.closeSliceModal();
      window.remoteSync?.closeSettings?.();
      window.remoteSync?.closeConfirmModal?.();
      window.remoteSync?.closeReportBrokenModal?.();
      return;
    }

    // Ctrl + S (or Cmd + S) -> Confirm & Save Annotation (works even if slider/checkbox has focus)
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
      const settingsModal = typeof document !== "undefined" ? document.getElementById("remoteSettingsModal") : null;
      const reportBrokenModal = typeof document !== "undefined" ? document.getElementById("reportBrokenModal") : null;
      if (
        (settingsModal && !settingsModal.classList.contains("hidden")) ||
        (reportBrokenModal && !reportBrokenModal.classList.contains("hidden"))
      ) {
        return;
      }
      e.preventDefault();
      this.saveAnnotation();
      return;
    }

    // Ignore keystrokes when typing inside inputs / textareas
    if (["INPUT", "TEXTAREA", "SELECT"].includes(e.target.tagName)) {
      return;
    }

    // Alt + N -> Next Video
    if (e.altKey && e.key.toLowerCase() === "n") {
      e.preventDefault();
      this.switchVideoRelative(1);
      return;
    }

    // Alt + P -> Previous Video
    if (e.altKey && e.key.toLowerCase() === "p") {
      e.preventDefault();
      this.switchVideoRelative(-1);
      return;
    }

    // Toggle Left Panel: [ or Alt+1
    if (e.key === "[" || (e.altKey && e.key === "1")) {
      e.preventDefault();
      this.toggleLeftPanel();
      return;
    }

    // Toggle Right Panel: ] or Alt+2
    if (e.key === "]" || (e.altKey && e.key === "2")) {
      e.preventDefault();
      this.toggleRightPanel();
      return;
    }

    // Space -> Play / Pause
    if (e.code === "Space") {
      e.preventDefault();
      this.togglePlayPause();
      return;
    }

    // Frame-accurate navigation (ArrowLeft / ArrowRight & A / D)
    if (e.key === "ArrowLeft") {
      e.preventDefault();
      if (e.shiftKey) {
        this.stepSeconds(-1.0);
      } else {
        this.stepFrame(-1);
      }
      return;
    }

    if (e.key === "ArrowRight") {
      e.preventDefault();
      if (e.shiftKey) {
        this.stepSeconds(1.0);
      } else {
        this.stepFrame(1);
      }
      return;
    }

    if (!e.ctrlKey && !e.altKey && !e.metaKey) {
      const lower = e.key.toLowerCase();
      if (lower === "a") {
        e.preventDefault();
        this.stepFrame(-1);
        return;
      }
      if (lower === "d") {
        e.preventDefault();
        this.stepFrame(1);
        return;
      }
      if (lower === "j") {
        e.preventDefault();
        this.stepSeconds(-2.0);
        return;
      }
      if (lower === "l") {
        e.preventDefault();
        this.stepSeconds(2.0);
        return;
      }
      if (lower === "q") {
        e.preventDefault();
        this.switchStepRelative(-1);
        return;
      }
      if (lower === "w") {
        e.preventDefault();
        this.switchStepRelative(1);
        return;
      }
      if (lower === "z") {
        e.preventDefault();
        this.cyclePlaybackSpeed(-1);
        return;
      }
      if (lower === "x") {
        e.preventDefault();
        this.cyclePlaybackSpeed(1);
        return;
      }
    }

    // 3-Point Marking Hotkeys: S, K, E
    if (e.key.toLowerCase() === "s" && !e.ctrlKey && !e.altKey && !e.metaKey) {
      e.preventDefault();
      this.setMark("start");
      return;
    }

    if (e.key.toLowerCase() === "k" && !e.ctrlKey && !e.altKey && !e.metaKey) {
      e.preventDefault();
      this.setMark("key");
      return;
    }

    if (e.key.toLowerCase() === "e" && !e.ctrlKey && !e.altKey && !e.metaKey) {
      e.preventDefault();
      this.setMark("end");
      return;
    }

    // Delete or Backspace -> Clear Active Step
    if (e.key === "Delete" || e.key === "Backspace") {
      e.preventDefault();
      this.clearActiveStep();
      return;
    }

    // Step Quick Switching: 1..9, 0 (avoid collision with Ctrl+1..Ctrl+9 browser tabs)
    if (!e.ctrlKey && !e.altKey && !e.metaKey) {
      if (e.key === "1") { this.setActiveStep("B1"); return; }
      if (e.key === "2") { this.setActiveStep("B2"); return; }
      if (e.key === "3") { this.setActiveStep("B3"); return; }
      if (e.key === "4") { this.setActiveStep("B4"); return; }
      if (e.key === "5") { this.setActiveStep("B5"); return; }
      if (e.key === "6") {
        // Toggle between B6a and B6b
        this.setActiveStep(this.activeStep === "B6a" ? "B6b" : "B6a");
        return;
      }
      if (e.key === "7") { this.setActiveStep("B6b"); return; }
      if (e.key === "8") { this.setActiveStep("B7"); return; }
      if (e.key === "9") { this.setActiveStep("B8"); return; }
      if (e.key === "0") { this.setActiveStep("B9"); return; }
    }

    // Step Navigation: "," for Previous Step, "." for Next Step
    if ((e.key === "," || e.key === "<") && !e.ctrlKey && !e.altKey && !e.metaKey) {
      e.preventDefault();
      this.stepRelative(-1);
      return;
    }
    if ((e.key === "." || e.key === ">") && !e.ctrlKey && !e.altKey && !e.metaKey) {
      e.preventDefault();
      this.stepRelative(1);
      return;
    }

    // Help modal toggle (?)
    if (e.key === "?" || (e.shiftKey && e.key === "/")) {
      e.preventDefault();
      if (this.helpModal?.classList.contains("hidden")) {
        this.openHelpModal();
      } else {
        this.closeHelpModal();
      }
      return;
    }
  }

  /**
   * Floating Toast Notification
   */
  showToast(message, icon = "ℹ️", duration = 3000) {
    if (!this.toastNotification || !this.toastMessage) return;

    if (this.toastIcon) this.toastIcon.textContent = icon;
    this.toastMessage.textContent = message;

    this.toastNotification.classList.remove("hidden");
    this.toastNotification.classList.add("toast-animate");

    if (this.toastTimeout) clearTimeout(this.toastTimeout);
    this.toastTimeout = setTimeout(() => {
      this.toastNotification.classList.add("hidden");
      this.toastNotification.classList.remove("toast-animate");
    }, duration);
  }

  /**
   * Utilities
   */
  formatTime(seconds) {
    const totalSec = Math.max(0, Number(seconds) || 0);
    const m = Math.floor(totalSec / 60);
    const s = Math.floor(totalSec % 60);
    const ms = Math.floor((totalSec % 1) * 1000);

    const mm = m.toString().padStart(2, "0");
    const ss = s.toString().padStart(2, "0");
    const mmm = ms.toString().padStart(3, "0");
    return `${mm}:${ss}.${mmm}`;
  }

  /**
   * Safely package and resolve key_sec timestamp within (start_sec, end_sec).
   * Falls back to midpoint if key_sec is missing, null, NaN, or out of bounds.
   */
  static resolveKeySec(rawKey, s, e) {
    const hasValidKey = rawKey !== null && rawKey !== undefined && rawKey !== "" && !isNaN(Number(rawKey));
    const numKey = hasValidKey ? Number(rawKey) : null;
    return (numKey !== null && numKey > s && numKey < e) ? numKey : Number(((s + e) / 2).toFixed(3));
  }

  resolveKeySec(rawKey, s, e) {
    return AppController.resolveKeySec(rawKey, s, e);
  }
}

// Auto-initialize when DOM is ready
if (typeof document !== "undefined") {
  document.addEventListener("DOMContentLoaded", () => {
    window.app = new AppController();
  });
}

// Support Node.js / CommonJS
if (typeof module !== "undefined" && module.exports) {
  module.exports = { AppController };
}

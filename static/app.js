(() => {
  "use strict";

  const USERNAME_STORAGE_KEY = "wikirace_username";
  const AVATAR_STORAGE_KEY = "wikirace_avatar";
  const THEME_STORAGE_KEY = "wikirace_theme";
  const FATAL_ERROR_CODES = new Set([
    "room_not_found",
    "room_full",
    "duplicate_username",
    "invalid_username",
    "game_in_progress",
    "auth_required",
    "invalid_token",
  ]);
  const DISALLOWED_NAMESPACES = new Set([
    "file",
    "image",
    "category",
    "special",
    "help",
    "wikipedia",
    "wp",
    "project",
    "template",
    "portal",
    "talk",
    "user",
    "draft",
    "module",
    "mediawiki",
    "timedtext",
    "book",
    "media",
    "gadget",
    "gadget definition",
    "education program",
    "topic",
    "mos",
  ]);

  const state = {
    username: "",
    roomCode: "",
    host: "",
    roomState: "LANDING", // LOBBY | COUNTDOWN | RUNNING | FINISHED
    myAvatar: null,
    draftAvatar: null,
    draftHistory: [],
    activeAvatarCategory: "head",
    avatarReturnFocusEl: null,
    startConfig: null,
    endConfig: null,
    disqualifyOnTabSwitch: false,
    disqualified: false,
    players: [],
    yourPath: [],
    canGoBack: false,
    startedAt: null,
    timeLimitSeconds: 600,
    clockOffset: 0, // server_now - client_now_sec
    countdownStartAt: null,
    movePending: false,
    articleLocked: false,
    manualClose: false,
    reconnectAttempts: 0,
    reconnectTimer: null,
    countdownInterval: null,
    raceTimerInterval: null,
    ws: null,
    slotModes: { start: "manual", end: "manual" },
    slotPending: { start: false, end: false },
    slotPendingText: { start: "", end: "" },
    slotError: { start: "", end: "" },
    lastEndTitle: "",
  };

  // DOM helpers
  const $ = (id) => document.getElementById(id);

  const views = {
    landing: $("view-landing"),
    lobby: $("view-lobby"),
    game: $("view-game"),
    results: $("view-results"),
  };

  function showView(name) {
    Object.entries(views).forEach(([key, el]) => {
      el.classList.toggle("active", key === name);
    });
  }

  function showToast(message, variant = "info") {
    const container = $("toast-container");
    const toast = document.createElement("div");
    toast.className = `toast ${variant === "error" ? "toast-error" : variant === "success" ? "toast-success" : ""}`;
    toast.textContent = message;
    container.appendChild(toast);
    setTimeout(() => {
      toast.remove();
    }, 4000);
  }

  function formatCountdownMs(ms) {
    const totalSeconds = Math.max(0, Math.ceil(ms / 1000));
    const minutes = Math.floor(totalSeconds / 60);
    const seconds = totalSeconds % 60;
    return `${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
  }

  function formatDurationMs(ms) {
    if (ms === null || ms === undefined) return "—";
    const totalTenths = Math.max(0, Math.floor(ms / 100));
    const tenths = totalTenths % 10;
    const totalSeconds = Math.floor(totalTenths / 10);
    const seconds = totalSeconds % 60;
    const minutes = Math.floor(totalSeconds / 60);
    const mm = String(minutes).padStart(2, "0");
    const ss = String(seconds).padStart(2, "0");
    return `${mm}:${ss}.${tenths}`;
  }

  function formatStepTimestamp(epochSeconds) {
    if (!epochSeconds) return "";
    const d = new Date(epochSeconds * 1000);
    return d.toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  }

  function hasDisallowedNamespace(title) {
    const idx = title.indexOf(":");
    if (idx === -1) return false;
    const prefix = title.slice(0, idx).replace(/_/g, " ").trim().toLowerCase();
    return DISALLOWED_NAMESPACES.has(prefix) || prefix.endsWith(" talk");
  }

  function setConnectionStatus(connected, label) {
    for (const id of ["lobby-connection-pill", "race-connection-pill"]) {
      const el = $(id);
      if (!el) continue;
      el.textContent = label;
      el.classList.toggle("conn-ok", connected);
      el.classList.toggle("conn-warn", !connected);
    }
  }

  function updateBackButton() {
    const disabled =
      !state.canGoBack ||
      state.roomState !== "RUNNING" ||
      state.movePending ||
      state.articleLocked ||
      state.disqualified;
    for (const id of ["btn-back-article", "btn-back-article-mobile"]) {
      const btn = $(id);
      if (btn) btn.disabled = disabled;
    }
  }

  function renderRaceClicks(count) {
    const clicks = Math.max(0, Number(count) || 0);
    const clicksEl = $("race-clicks");
    if (clicksEl) clicksEl.textContent = String(clicks);
    const unitEl = $("race-clicks-unit");
    if (unitEl) unitEl.textContent = clicks === 1 ? "click" : "clicks";
  }

  function setMovePending(pending, loadingTitle = "") {
    state.movePending = pending;
    const bar = $("move-loading-bar");
    bar.textContent = loadingTitle ? `Loading ${loadingTitle}…` : "Loading article…";
    bar.classList.toggle("hidden", !pending);
    const frame = $("article-frame");
    if (frame) {
      frame.classList.toggle("loading", pending);
    }
    updateBackButton();
  }

  // Back-button guard while racing
  window.addEventListener("popstate", () => {
    if (state.roomState === "RUNNING" || state.roomState === "COUNTDOWN") {
      history.pushState({ wikiraceLock: true }, "", window.location.href);
      showToast("Back navigation is disabled during a race.", "error");
    }
  });

  function pushRaceHistoryGuard() {
    history.pushState({ wikiraceLock: true }, "", window.location.href);
  }

  // Avatar storage, editor & synchronization helpers
  function loadSavedAvatar() {
    const Avatar = window.WikiRaceAvatar;
    if (!Avatar) return null;
    try {
      const raw = localStorage.getItem(AVATAR_STORAGE_KEY);
      if (!raw) {
        const fresh = Avatar.randomAvatar();
        saveAvatarToStorage(fresh);
        return fresh;
      }
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        const fresh = Avatar.randomAvatar();
        saveAvatarToStorage(fresh);
        return fresh;
      }
      const normalized = Avatar.normalizeAvatar(parsed);
      saveAvatarToStorage(normalized);
      return normalized;
    } catch {
      const fresh = Avatar.randomAvatar();
      saveAvatarToStorage(fresh);
      return fresh;
    }
  }

  function saveAvatarToStorage(avatar) {
    try {
      localStorage.setItem(AVATAR_STORAGE_KEY, JSON.stringify(avatar));
    } catch {
      // Ignore storage quota or private-browsing errors
    }
  }

  function canEditAvatar() {
    return state.roomState === "LANDING" || state.roomState === "LOBBY";
  }

  function renderAvatarInto(containerEl, avatar, sizePx, renderOpts = null) {
    if (!containerEl || !window.WikiRaceAvatar) return;
    containerEl.innerHTML = "";
    containerEl.appendChild(
      window.WikiRaceAvatar.renderAvatarSvg(avatar, sizePx, renderOpts)
    );
  }

  let swatchCounter = 0;

  function buildColorSwatchSvg(opt) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 28 28");
    svg.setAttribute("width", "28");
    svg.setAttribute("height", "28");
    svg.setAttribute("aria-hidden", "true");
    svg.classList.add("avatar-option-swatch");

    if (opt.id === "transparent") {
      swatchCounter += 1;
      const cid = `wr-sw-clip-${swatchCounter}`;
      const defs = document.createElementNS(ns, "defs");
      const cp = document.createElementNS(ns, "clipPath");
      cp.setAttribute("id", cid);
      const cMask = document.createElementNS(ns, "circle");
      cMask.setAttribute("cx", "14");
      cMask.setAttribute("cy", "14");
      cMask.setAttribute("r", "13");
      cp.appendChild(cMask);
      defs.appendChild(cp);
      svg.appendChild(defs);

      const grp = document.createElementNS(ns, "g");
      grp.setAttribute("clip-path", `url(#${cid})`);
      for (let r = 0; r < 4; r += 1) {
        for (let col = 0; col < 4; col += 1) {
          const sq = document.createElementNS(ns, "rect");
          sq.setAttribute("x", String(col * 7));
          sq.setAttribute("y", String(r * 7));
          sq.setAttribute("width", "7");
          sq.setAttribute("height", "7");
          sq.setAttribute("fill", (r + col) % 2 === 0 ? "#ffffff" : "#cbd5e1");
          grp.appendChild(sq);
        }
      }
      svg.appendChild(grp);
      return svg;
    }

    if (opt.doodle) {
      const mini = window.WikiRaceAvatar.renderAvatarSvg(
        {
          ...window.WikiRaceAvatar.defaultAvatar(),
          headwear: "none",
          hair: "none",
          eyes: "dots",
          mouth: "smile",
          bg_color: opt.id,
        },
        28
      );
      mini.classList.remove("avatar-svg");
      mini.classList.add("avatar-option-swatch");
      return mini;
    }

    if (opt.id === "auto" || opt.id === "inverted") {
      swatchCounter += 1;
      const cid = `wr-sw-clip-${swatchCounter}`;
      const defs = document.createElementNS(ns, "defs");
      const cp = document.createElementNS(ns, "clipPath");
      cp.setAttribute("id", cid);
      const maskC = document.createElementNS(ns, "circle");
      maskC.setAttribute("cx", "14");
      maskC.setAttribute("cy", "14");
      maskC.setAttribute("r", "13");
      cp.appendChild(maskC);
      defs.appendChild(cp);
      svg.appendChild(defs);
      const g = document.createElementNS(ns, "g");
      g.setAttribute("clip-path", `url(#${cid})`);
      const r1 = document.createElementNS(ns, "rect");
      r1.setAttribute("x", "0");
      r1.setAttribute("y", "0");
      r1.setAttribute("width", "14");
      r1.setAttribute("height", "28");
      r1.setAttribute("fill", opt.id === "auto" ? "#1f2328" : "#f4efe6");
      const r2 = document.createElementNS(ns, "rect");
      r2.setAttribute("x", "14");
      r2.setAttribute("y", "0");
      r2.setAttribute("width", "14");
      r2.setAttribute("height", "28");
      r2.setAttribute("fill", opt.id === "auto" ? "#f4efe6" : "#111827");
      g.appendChild(r1);
      g.appendChild(r2);
      svg.appendChild(g);
      return svg;
    }

    const gradStops = Array.isArray(opt.stops)
      ? opt.stops
      : Array.isArray(opt.gradient)
      ? opt.gradient
      : null;

    const circle = document.createElementNS(ns, "circle");
    circle.setAttribute("cx", "14");
    circle.setAttribute("cy", "14");
    circle.setAttribute("r", "13");

    if (gradStops && gradStops.length >= 2) {
      swatchCounter += 1;
      const gid = `wr-sw-grad-${swatchCounter}`;
      const defs = document.createElementNS(ns, "defs");
      const isSplit = opt.mode === "split";
      const lg = document.createElementNS(ns, "linearGradient");
      lg.setAttribute("id", gid);
      lg.setAttribute("x1", "0%");
      lg.setAttribute("y1", "0%");
      lg.setAttribute("x2", isSplit || Array.isArray(opt.gradient) ? "100%" : "0%");
      lg.setAttribute("y2", isSplit ? "0%" : "100%");
      const s1 = document.createElementNS(ns, "stop");
      s1.setAttribute("offset", "0%");
      s1.setAttribute("stop-color", gradStops[0]);
      lg.appendChild(s1);
      if (isSplit) {
        const sm1 = document.createElementNS(ns, "stop");
        sm1.setAttribute("offset", "50%");
        sm1.setAttribute("stop-color", gradStops[0]);
        const sm2 = document.createElementNS(ns, "stop");
        sm2.setAttribute("offset", "50%");
        sm2.setAttribute("stop-color", gradStops[1]);
        lg.appendChild(sm1);
        lg.appendChild(sm2);
      }
      const s2 = document.createElementNS(ns, "stop");
      s2.setAttribute("offset", "100%");
      s2.setAttribute("stop-color", gradStops[1]);
      lg.appendChild(s2);
      defs.appendChild(lg);
      svg.appendChild(defs);
      circle.setAttribute("fill", `url(#${gid})`);
    } else {
      circle.setAttribute("fill", opt.id);
    }

    svg.appendChild(circle);
    return svg;
  }

  const SWATCH_CATEGORY_MAP = {
    head: "face_color",
    face_color: "face_color",
    eyes: "eye_color",
    eye_color: "eye_color",
    eyebrows: "face_color",
    nose: "face_color",
    mouth: "face_color",
    hair: "hair_color",
    hair_color: "hair_color",
    facial_hair: "hair_color",
    face_details: "face_color",
    eyewear: "bg_color",
    headwear: "bg_color",
    earrings: "bg_color",
    line_style: "outline_color",
    outline_color: "outline_color",
    bg_color: "bg_color",
  };

  function getActiveDraftAvatar() {
    return state.draftAvatar || state.myAvatar;
  }

  function renderAvatarPreviews() {
    if (!state.myAvatar) return;
    renderAvatarInto($("landing-avatar-preview-btn"), state.myAvatar, 132);
    const editorOverlay = $("avatar-editor-overlay");
    if (editorOverlay && !editorOverlay.classList.contains("hidden")) {
      renderAvatarInto($("avatar-editor-preview"), getActiveDraftAvatar(), 180, {
        checkerTransparent: true,
      });
    }
  }

  function avatarsEqual(a, b) {
    if (!a || !b) return false;
    const keysA = Object.keys(a);
    const keysB = Object.keys(b);
    if (keysA.length !== keysB.length) return false;
    return keysA.every((k) => a[k] === b[k]);
  }

  function updateAvatarActionButtons() {
    const draft = getActiveDraftAvatar();
    const undoBtn = $("btn-editor-undo");
    if (undoBtn) {
      undoBtn.disabled = state.draftHistory.length === 0 || !canEditAvatar();
    }
    const resetBtn = $("btn-editor-reset");
    if (resetBtn && window.WikiRaceAvatar && draft) {
      resetBtn.disabled =
        !canEditAvatar() || avatarsEqual(draft, window.WikiRaceAvatar.defaultAvatar());
    }
    const saveBtn = $("btn-editor-save");
    if (saveBtn) {
      saveBtn.disabled = !canEditAvatar();
    }
  }

  function updateAvatarControlsState() {
    const locked = state.roomState !== "LOBBY";
    const editBtn = $("btn-lobby-avatar-edit");
    if (editBtn) editBtn.disabled = locked;
    if (!canEditAvatar()) {
      closeAvatarEditor();
    }
    renderAvatarPreviews();
    updateAvatarActionButtons();
  }

  function syncEditorSelections() {
    const draft = getActiveDraftAvatar();
    if (!draft) return;
    const optionsEl = $("avatar-editor-options");
    if (optionsEl) {
      const catKey = state.activeAvatarCategory;
      const activeId = draft[catKey];
      for (const btn of optionsEl.querySelectorAll(".avatar-option-btn")) {
        btn.setAttribute("aria-selected", String(btn.dataset.optionId === activeId));
      }
    }
    const swatchesEl = $("avatar-editor-swatches");
    if (swatchesEl) {
      const swatchKey = SWATCH_CATEGORY_MAP[state.activeAvatarCategory] || "face_color";
      const activeSwatchId = draft[swatchKey];
      for (const btn of swatchesEl.querySelectorAll(".avatar-swatch-btn")) {
        btn.setAttribute("aria-selected", String(btn.dataset.optionId === activeSwatchId));
      }
    }
  }

  function updateDraftAvatar(nextAvatar, skipHistory = false) {
    const Avatar = window.WikiRaceAvatar;
    if (!Avatar || !canEditAvatar()) return;
    const normalized = Avatar.normalizeAvatar(nextAvatar);
    const current = getActiveDraftAvatar();
    if (!skipHistory && current && !avatarsEqual(current, normalized)) {
      state.draftHistory.push({ ...current });
      if (state.draftHistory.length > 50) {
        state.draftHistory.shift();
      }
    }
    state.draftAvatar = normalized;
    renderAvatarPreviews();
    syncEditorSelections();
    updateAvatarActionButtons();
  }

  function commitAvatarUpdate(nextAvatar, shouldSendWs = true) {
    const Avatar = window.WikiRaceAvatar;
    if (!Avatar || !canEditAvatar()) return;
    const normalized = Avatar.normalizeAvatar(nextAvatar);
    state.myAvatar = normalized;
    saveAvatarToStorage(normalized);
    renderAvatarPreviews();
    updateAvatarActionButtons();
    if (
      shouldSendWs &&
      state.roomState === "LOBBY" &&
      state.ws &&
      state.ws.readyState === WebSocket.OPEN
    ) {
      sendWs({ type: "set_avatar", avatar: normalized });
    }
  }

  function undoDraftAvatarEdit() {
    if (!canEditAvatar() || !state.draftHistory.length) return;
    const prev = state.draftHistory.pop();
    updateDraftAvatar(prev, true);
    renderAvatarEditorOptions();
  }

  function resetDraftAvatarEdit() {
    if (!canEditAvatar() || !window.WikiRaceAvatar) return;
    updateDraftAvatar(window.WikiRaceAvatar.defaultAvatar());
    renderAvatarEditorOptions();
  }

  function saveDraftAvatar() {
    if (!canEditAvatar()) return;
    const toSave = state.draftAvatar || state.myAvatar;
    if (toSave) {
      commitAvatarUpdate(toSave, true);
    }
    closeAvatarEditor();
  }

  function renderAvatarEditorTabs() {
    const Avatar = window.WikiRaceAvatar;
    const tabsEl = $("avatar-editor-tabs");
    if (!Avatar || !tabsEl) return;
    tabsEl.innerHTML = "";
    const categories = Avatar.CATEGORIES;
    if (!categories.some((c) => c.key === state.activeAvatarCategory)) {
      state.activeAvatarCategory = categories[0].key;
    }

    categories.forEach((cat, idx) => {
      const isSelected = cat.key === state.activeAvatarCategory;
      const tab = document.createElement("button");
      tab.type = "button";
      tab.className = "avatar-tab";
      tab.setAttribute("role", "tab");
      tab.setAttribute("aria-selected", String(isSelected));
      tab.tabIndex = isSelected ? 0 : -1;
      tab.dataset.categoryKey = cat.key;
      tab.textContent = cat.label;
      tab.addEventListener("click", () => {
        state.activeAvatarCategory = cat.key;
        renderAvatarEditor();
        const activeTab = tabsEl.querySelector('.avatar-tab[aria-selected="true"]');
        if (activeTab && typeof activeTab.scrollIntoView === "function") {
          activeTab.scrollIntoView({ inline: "nearest", block: "nearest" });
        }
      });
      tab.addEventListener("keydown", (e) => {
        let nextIdx = -1;
        if (e.key === "ArrowRight") {
          nextIdx = (idx + 1) % categories.length;
        } else if (e.key === "ArrowLeft") {
          nextIdx = (idx - 1 + categories.length) % categories.length;
        } else if (e.key === "Home") {
          nextIdx = 0;
        } else if (e.key === "End") {
          nextIdx = categories.length - 1;
        }
        if (nextIdx >= 0) {
          e.preventDefault();
          state.activeAvatarCategory = categories[nextIdx].key;
          renderAvatarEditor();
          const nextTab = tabsEl.querySelectorAll(".avatar-tab")[nextIdx];
          if (nextTab) {
            nextTab.focus();
            if (typeof nextTab.scrollIntoView === "function") {
              nextTab.scrollIntoView({ inline: "nearest", block: "nearest" });
            }
          }
        }
      });
      tabsEl.appendChild(tab);
    });
  }

  function renderAvatarEditorSwatches() {
    const Avatar = window.WikiRaceAvatar;
    const swatchesEl = $("avatar-editor-swatches");
    const draft = getActiveDraftAvatar();
    if (!Avatar || !swatchesEl || !draft) return;
    swatchesEl.innerHTML = "";

    const swatchKey = SWATCH_CATEGORY_MAP[state.activeAvatarCategory] || "face_color";
    const swatchCat =
      Avatar.CATEGORIES.find((c) => c.key === swatchKey) || Avatar.CATEGORIES[0];
    swatchesEl.setAttribute("aria-label", `${swatchCat.label} swatches`);

    const opts = swatchCat.options;
    opts.forEach((opt, idx) => {
      const isSelected = draft[swatchCat.key] === opt.id;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "avatar-swatch-btn";
      btn.setAttribute("role", "option");
      btn.setAttribute("aria-selected", String(isSelected));
      btn.setAttribute("aria-label", opt.label);
      btn.title = opt.label;
      btn.dataset.optionId = opt.id;

      const wrap = document.createElement("span");
      wrap.className = "avatar-option-swatch-wrap";
      wrap.appendChild(buildColorSwatchSvg(opt));
      btn.appendChild(wrap);

      btn.addEventListener("click", () => {
        updateDraftAvatar(Object.assign({}, getActiveDraftAvatar(), { [swatchCat.key]: opt.id }));
        renderAvatarEditorOptions({ preserveScroll: true });
      });

      btn.addEventListener("keydown", (e) => {
        let nextIdx = -1;
        if (e.key === "ArrowRight") {
          nextIdx = (idx + 1) % opts.length;
        } else if (e.key === "ArrowLeft") {
          nextIdx = (idx - 1 + opts.length) % opts.length;
        }
        if (nextIdx >= 0) {
          e.preventDefault();
          const nextBtn = swatchesEl.querySelectorAll(".avatar-swatch-btn")[nextIdx];
          if (nextBtn) {
            nextBtn.focus();
            if (typeof nextBtn.scrollIntoView === "function") {
              nextBtn.scrollIntoView({ inline: "nearest", block: "nearest" });
            }
          }
        }
      });

      swatchesEl.appendChild(btn);
    });
  }

  function renderAvatarEditorOptions(renderOpts = null) {
    const Avatar = window.WikiRaceAvatar;
    const optionsEl = $("avatar-editor-options");
    const draft = getActiveDraftAvatar();
    if (!Avatar || !optionsEl || !draft) return;
    const prevScroll = optionsEl.scrollTop;
    optionsEl.innerHTML = "";
    const category =
      Avatar.CATEGORIES.find((c) => c.key === state.activeAvatarCategory) ||
      Avatar.CATEGORIES[0];

    const opts = category.options;
    const isBackdropCategory = category.key === "bg_color";
    opts.forEach((opt, idx) => {
      const isSelected = draft[category.key] === opt.id;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "avatar-option-btn";
      btn.setAttribute("role", "option");
      btn.setAttribute("aria-selected", String(isSelected));
      btn.dataset.optionId = opt.id;

      const previewAvatar = Object.assign({}, draft, {
        bg_color: isBackdropCategory ? opt.id : "#e2e8f0",
        [category.key]: opt.id,
      });
      btn.appendChild(
        Avatar.renderAvatarSvg(previewAvatar, 80, {
          checkerTransparent: isBackdropCategory && opt.id === "transparent",
        })
      );

      const labelSpan = document.createElement("span");
      labelSpan.textContent = opt.label;
      btn.appendChild(labelSpan);

      btn.addEventListener("click", () => {
        updateDraftAvatar(Object.assign({}, getActiveDraftAvatar(), { [category.key]: opt.id }));
      });

      btn.addEventListener("keydown", (e) => {
        let nextIdx = -1;
        if (e.key === "ArrowRight" || e.key === "ArrowDown") {
          nextIdx = (idx + 1) % opts.length;
        } else if (e.key === "ArrowLeft" || e.key === "ArrowUp") {
          nextIdx = (idx - 1 + opts.length) % opts.length;
        }
        if (nextIdx >= 0) {
          e.preventDefault();
          const nextBtn = optionsEl.querySelectorAll(".avatar-option-btn")[nextIdx];
          if (nextBtn) nextBtn.focus();
        }
      });

      optionsEl.appendChild(btn);
    });
    optionsEl.scrollTop = renderOpts && renderOpts.preserveScroll ? prevScroll : 0;
  }

  function renderAvatarEditor() {
    renderAvatarPreviews();
    renderAvatarEditorTabs();
    renderAvatarEditorSwatches();
    renderAvatarEditorOptions();
    updateAvatarActionButtons();
  }

  function openAvatarEditor(returnFocusEl) {
    if (!canEditAvatar() || !window.WikiRaceAvatar) return;
    state.avatarReturnFocusEl = returnFocusEl || document.activeElement;
    state.draftAvatar = state.myAvatar ? { ...state.myAvatar } : window.WikiRaceAvatar.defaultAvatar();
    state.draftHistory = [];
    const overlay = $("avatar-editor-overlay");
    if (!overlay) return;
    overlay.classList.remove("hidden");
    renderAvatarEditor();
    const activeTab =
      overlay.querySelector('.avatar-tab[aria-selected="true"]') ||
      overlay.querySelector(".avatar-tab");
    if (activeTab) activeTab.focus();
  }

  function closeAvatarEditor() {
    const overlay = $("avatar-editor-overlay");
    state.draftAvatar = null;
    state.draftHistory = [];
    if (!overlay || overlay.classList.contains("hidden")) return;
    overlay.classList.add("hidden");
    const target = state.avatarReturnFocusEl;
    state.avatarReturnFocusEl = null;
    if (target && typeof target.focus === "function" && target.isConnected) {
      target.focus();
    }
  }

  // Rendering helpers (all usernames rendered exclusively via textContent)
  const LOBBY_MAX_PLAYERS = 8;

  function renderPlayerList(listEl, players, showClicks) {
    listEl.innerHTML = "";
    const isLobbyList = !showClicks;
    for (const p of players) {
      const li = document.createElement("li");
      const isSelf = p.username === state.username;
      li.className = `player-item${isLobbyList ? " lobby-player-item" : ""}${isSelf ? " is-self" : ""}${p.connected ? "" : " offline"}`;

      const left = document.createElement("div");
      left.className = "player-name-wrap";

      if (window.WikiRaceAvatar) {
        left.appendChild(
          window.WikiRaceAvatar.renderAvatarSvg(p.avatar, isLobbyList ? 56 : 40)
        );
      }

      const info = document.createElement("div");
      info.className = "player-info-col";

      const nameSpan = document.createElement("span");
      nameSpan.className = "player-name";
      nameSpan.textContent = isLobbyList
        ? p.username
        : isSelf
        ? `${p.username} (you)`
        : p.username;
      info.appendChild(nameSpan);

      const roles = [];
      if (isLobbyList && isSelf) roles.push("You");
      if (isLobbyList && p.username === state.host) roles.push("Host");
      if (p.quit) roles.push("Quit");
      else if (p.disqualified) roles.push("Disqualified");
      else if (!p.connected) roles.push("Offline");

      if (isLobbyList) {
        if (roles.length > 0) {
          const sub = document.createElement("span");
          sub.className = "player-subtext";
          sub.textContent = roles.join(" · ");
          info.appendChild(sub);
        }
        left.appendChild(info);
      } else {
        left.appendChild(info);
        for (const r of roles) {
          const tag = document.createElement("span");
          tag.className =
            r === "Quit"
              ? "tag tag-quit"
              : r === "Disqualified"
              ? "tag tag-dq"
              : r === "Offline"
              ? "tag tag-off"
              : "tag";
          tag.textContent = r;
          info.appendChild(tag);
        }
      }

      li.appendChild(left);

      if (isLobbyList && isSelf) {
        const editBtn = document.createElement("button");
        editBtn.id = "btn-lobby-avatar-edit";
        editBtn.type = "button";
        editBtn.className = "btn btn-secondary lobby-edit-btn";
        editBtn.textContent = "Edit";
        editBtn.setAttribute("aria-label", "Edit avatar");
        editBtn.disabled = state.roomState !== "LOBBY";
        editBtn.addEventListener("click", () => {
          openAvatarEditor(editBtn);
        });
        li.appendChild(editBtn);
      } else if (showClicks) {
        const clicksSpan = document.createElement("span");
        clicksSpan.className = "race-player-clicks mono";
        clicksSpan.textContent = String(p.clicks);
        li.appendChild(clicksSpan);
      }

      listEl.appendChild(li);
    }

    if (showClicks) {
      const mobileCount = $("race-mobile-player-count");
      if (mobileCount) {
        mobileCount.textContent = String(players.length);
      }
    }

    if (isLobbyList) {
      const openSlots = Math.max(0, LOBBY_MAX_PLAYERS - players.length);
      const placeholderCount = Math.min(2, openSlots);
      for (let i = 0; i < placeholderCount; i += 1) {
        const ph = document.createElement("li");
        ph.className = "player-item lobby-player-item player-placeholder";
        ph.setAttribute("aria-hidden", "true");

        const ring = document.createElement("span");
        ring.className = "placeholder-avatar-ring";
        ph.appendChild(ring);

        const label = document.createElement("span");
        label.className = "placeholder-text";
        label.textContent = "Waiting for a friend";
        ph.appendChild(label);

        listEl.appendChild(ph);
      }
    }
  }

  function renderSlotStatus(slot) {
    const statusEl = $(`slot-status-${slot}`);
    if (!statusEl) return;
    const isPending = Boolean(state.slotPending[slot]);
    const errMsg = state.slotError[slot];
    const rerollBtn = $(`btn-reroll-${slot}`);
    if (rerollBtn) rerollBtn.disabled = isPending;

    if (isPending) {
      statusEl.textContent = state.slotPendingText[slot] || "Loading article…";
      statusEl.className = "slot-status loading";
      statusEl.setAttribute("role", "status");
    } else if (errMsg) {
      statusEl.textContent = errMsg;
      statusEl.className = "slot-status error";
      statusEl.setAttribute("role", "alert");
    } else {
      statusEl.textContent = "";
      statusEl.className = "slot-status hidden";
      statusEl.removeAttribute("role");
    }
  }

  function clearSlotStatus(slot) {
    state.slotPending[slot] = false;
    state.slotPendingText[slot] = "";
    state.slotError[slot] = "";
    renderSlotStatus(slot);
  }

  function renderLobby() {
    showView("lobby");
    $("countdown-overlay").classList.add("hidden");
    applyDisqualifiedState(false);
    stopTimers();

    $("lobby-room-code").textContent = state.roomCode;
    $("lobby-player-count").textContent = String(state.players.length);
    renderPlayerList($("lobby-players-list"), state.players, false);
    updateAvatarControlsState();

    const isHost = state.username === state.host;
    $("lobby-role-badge").textContent = isHost ? "You are Host" : "Player";
    $("host-controls-start").classList.toggle("hidden", !isHost);
    $("host-controls-end").classList.toggle("hidden", !isHost);
    $("lobby-host-config").classList.toggle("hidden", !isHost);
    $("lobby-readonly-config").classList.toggle("hidden", isHost);
    $("ro-start-title").classList.toggle("hidden", isHost);
    $("ro-end-title").classList.toggle("hidden", isHost);

    renderConfigSummary();
  }

  function renderConfigSummary() {
    const isHost = state.username === state.host;
    const startText = state.startConfig ? state.startConfig.title : "Not selected";
    const endText = state.endConfig ? state.endConfig.title : "Not selected";

    $("selected-start-title").textContent = startText;
    $("selected-end-title").textContent = endText;
    $("ro-start-title").textContent = state.startConfig
      ? state.startConfig.title
      : "Waiting for host…";
    $("ro-end-title").textContent = state.endConfig
      ? state.endConfig.title
      : "Waiting for host…";

    const startMode = state.startConfig ? state.startConfig.mode : state.slotModes.start;
    const endMode = state.endConfig ? state.endConfig.mode : state.slotModes.end;

    applySlotModeUI("start", startMode);
    applySlotModeUI("end", endMode);

    const startDescEl = $("start-card-desc");
    if (startDescEl) {
      startDescEl.classList.toggle("hidden", !state.startConfig && isHost && startMode === "manual");
    }

    const canStart =
      isHost &&
      Boolean(state.startConfig) &&
      Boolean(state.endConfig) &&
      state.startConfig.title !== state.endConfig.title;
    $("btn-start-game").disabled = !canStart;

    const startHintEl = $("start-game-hint");
    if (startHintEl) {
      let startReason = "";
      if (!state.startConfig && !state.endConfig) {
        startReason = "Pick a start article and a target article to start.";
      } else if (!state.startConfig) {
        startReason = "Pick a start article to start.";
      } else if (!state.endConfig) {
        startReason = "Pick a target article to start.";
      } else if (state.startConfig.title === state.endConfig.title) {
        startReason = "Start and target must be different articles.";
      }
      startHintEl.textContent = startReason;
      startHintEl.classList.toggle("hidden", !isHost || !startReason);
    }
    $("toggle-tab-disqualify").checked = Boolean(state.disqualifyOnTabSwitch);
    $("ro-tab-rule").textContent = state.disqualifyOnTabSwitch
      ? "No tab switching (disqualifies)"
      : "Allowed";

    renderTargetSummaryCard(state.endConfig, {
      cardEl: $("lobby-target-summary"),
      thumbEl: $("lobby-target-thumb"),
      titleEl: $("lobby-target-name"),
      descEl: $("lobby-target-desc"),
      extractEl: $("lobby-target-extract"),
      expandBtnEl: $("btn-lobby-target-expand"),
    });
    renderSlotStatus("start");
    renderSlotStatus("end");
  }

  function renderTargetSummaryCard(summary, els) {
    const hasDetails =
      summary && (summary.description || summary.extract || summary.thumbnail_url);
    if (!hasDetails) {
      els.cardEl.classList.add("hidden");
      if (els.expandBtnEl) {
        els.expandBtnEl.classList.add("hidden");
      }
      return;
    }
    els.cardEl.classList.remove("hidden");
    els.titleEl.textContent = summary.title || "";

    if (els.expandBtnEl) {
      const nextTitle = summary.title || "";
      if (state.lastEndTitle !== nextTitle) {
        state.lastEndTitle = nextTitle;
        els.cardEl.classList.remove("expanded");
        els.expandBtnEl.setAttribute("aria-expanded", "false");
        els.expandBtnEl.textContent = "Read full summary";
      }
    }

    if (summary.description) {
      els.descEl.textContent = summary.description;
      els.descEl.classList.remove("hidden");
    } else {
      els.descEl.textContent = "";
      els.descEl.classList.add("hidden");
    }

    if (summary.extract) {
      els.extractEl.textContent = summary.extract;
      els.extractEl.classList.remove("hidden");
      if (els.expandBtnEl) {
        els.expandBtnEl.classList.remove("hidden");
      }
    } else {
      els.extractEl.textContent = "";
      els.extractEl.classList.add("hidden");
      if (els.expandBtnEl) {
        els.expandBtnEl.classList.add("hidden");
      }
    }

    if (summary.thumbnail_url && summary.thumbnail_url.startsWith("https://")) {
      els.thumbEl.src = summary.thumbnail_url;
      els.thumbEl.alt = summary.title || "Target thumbnail";
      els.thumbEl.classList.remove("hidden");
    } else {
      els.thumbEl.removeAttribute("src");
      els.thumbEl.classList.add("hidden");
    }
  }

  function closeTargetInfoModal() {
    $("target-info-overlay").classList.add("hidden");
  }

  function applySlotModeUI(slot, mode) {
    state.slotModes[slot] = mode;
    $(`manual-picker-${slot}`).classList.toggle("hidden", mode !== "manual");
    $(`random-picker-${slot}`).classList.toggle("hidden", mode !== "random");

    const badge = $(`badge-${slot}-mode`);
    if (badge) {
      badge.textContent = "Random";
      badge.classList.toggle("hidden", mode !== "random");
    }

    const isHost = state.username === state.host;
    const cfg = slot === "start" ? state.startConfig : state.endConfig;
    const selTitleEl = $(`selected-${slot}-title`);
    if (selTitleEl) {
      selTitleEl.classList.toggle("hidden", !isHost || (!cfg && mode === "manual"));
    }
  }

  function startCountdownOverlay(startAt, serverNow) {
    if (typeof serverNow === "number") {
      state.clockOffset = serverNow - Date.now() / 1000;
    }
    state.countdownStartAt = startAt;
    $("cd-start-title").textContent = state.startConfig ? state.startConfig.title : "Start";
    $("cd-end-title").textContent = state.endConfig ? state.endConfig.title : "Target";
    $("countdown-overlay").classList.remove("hidden");

    if (state.countdownInterval) {
      clearInterval(state.countdownInterval);
    }
    const updateCountdown = () => {
      const serverEstimatedNow = Date.now() / 1000 + state.clockOffset;
      const remaining = Math.ceil(state.countdownStartAt - serverEstimatedNow);
      $("countdown-number").textContent = remaining > 0 ? String(remaining) : "GO!";
    };
    updateCountdown();
    state.countdownInterval = setInterval(updateCountdown, 50);
  }

  function stopTimers() {
    if (state.countdownInterval) {
      clearInterval(state.countdownInterval);
      state.countdownInterval = null;
    }
    if (state.raceTimerInterval) {
      clearInterval(state.raceTimerInterval);
      state.raceTimerInterval = null;
    }
  }

  function renderPathTrail() {
    const trail = $("race-path-trail");
    trail.innerHTML = "";
    state.yourPath.forEach((step, idx) => {
      if (idx > 0) {
        const sep = document.createElement("span");
        sep.className = "label-muted";
        sep.textContent = "→";
        trail.appendChild(sep);
      }
      const crumb = document.createElement("span");
      crumb.className = `path-crumb${idx === state.yourPath.length - 1 ? " current" : ""}`;
      crumb.textContent = step.title;
      trail.appendChild(crumb);
    });
    trail.scrollLeft = trail.scrollWidth;
  }

  let articleResizeObserver = null;
  let tocEntries = [];
  let scrollSpyRaf = null;
  let tocUpdateRaf = null;
  let iframeReady = false;
  let loadedStylesheetKey = "";
  let hoverPrefetchTimer = null;
  const prefetchedTitles = new Set();

  const FALLBACK_ARTICLE_CSS = `
    html, body {
      height: auto !important;
      min-height: 0 !important;
      overflow: hidden !important;
      background: #ffffff;
      color: #202122;
      margin: 0;
      padding: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      font-size: 14px;
      line-height: 1.6;
    }
    .mw-body-content {
      max-width: 960px;
      margin: 0 auto;
      background: #ffffff;
      color: #202122;
      overflow-wrap: anywhere;
    }
    .mw-body-content::after {
      content: "";
      display: table;
      clear: both;
    }
    h1, h2 {
      font-family: Georgia, "Linux Libertine", "Times New Roman", serif;
      border-bottom: 1px solid #a2a9b1;
      padding-bottom: 0.17em;
      margin: 1em 0 0.45em;
      font-weight: normal;
      line-height: 1.3;
    }
    h3, h4, h5, h6 {
      font-weight: bold;
      margin: 0.8em 0 0.3em;
      line-height: 1.4;
    }
    p {
      margin: 0.5em 0;
    }
    a, a:link {
      color: #0645ad;
    }
    a:visited {
      color: #0b0080;
    }
    a.wiki-link {
      color: #0645ad;
      cursor: pointer;
      text-decoration: none;
    }
    a.wiki-link:visited {
      color: #0b0080;
    }
    a.wiki-link:hover {
      text-decoration: underline;
    }
    a.wiki-anchor-link {
      color: #0645ad;
      cursor: pointer;
      text-decoration: none;
    }
    a.wiki-anchor-link:hover {
      text-decoration: underline;
    }
    a.wiki-external-link {
      color: #3366bb;
      cursor: default;
      text-decoration: none;
    }
    a.wiki-disabled-link,
    a[data-disabled="true"] {
      color: inherit;
      cursor: default;
      text-decoration: none;
    }
    a.wiki-disabled-link.wiki-external-link {
      color: #3366bb;
    }
    a.new,
    a.wiki-disabled-link.new {
      color: #ba0000;
      cursor: default;
      text-decoration: none;
    }
    .infobox {
      float: right;
      clear: right;
      width: 22em;
      max-width: 100%;
      margin: 0 0 1em 1em;
      border: 1px solid #a2a9b1;
      background: #f8f9fa;
      color: #202122;
      font-size: 88%;
      line-height: 1.5;
      border-spacing: 3px;
      padding: 0.25em;
    }
    .infobox th,
    .infobox td {
      vertical-align: top;
      text-align: left;
      padding: 0.2em 0.4em;
    }
    .thumb,
    figure[typeof~="mw:File/Thumb"],
    figure[typeof~="mw:File/Frame"] {
      float: right;
      clear: right;
      margin: 0.5em 0 1.2em 1.4em;
      border: 1px solid #a2a9b1;
      background: #f8f9fa;
      padding: 4px;
      font-size: 88%;
      max-width: min(300px, 100%);
    }
    .thumbcaption,
    figcaption {
      font-size: 94%;
      line-height: 1.4;
      padding: 4px 2px 2px;
      color: #202122;
      text-align: left;
    }
    table,
    .wikitable {
      border-collapse: collapse;
      border: 1px solid #a2a9b1;
      margin: 1em 0;
      max-width: 100%;
      background: #f8f9fa;
      color: #202122;
    }
    table th,
    table td,
    .wikitable th,
    .wikitable td {
      border: 1px solid #a2a9b1;
      padding: 0.3em 0.5em;
    }
    .wikitable th {
      background: #eaecf0;
      text-align: center;
    }
    /* Navbox fallback & overrides */
    .navbox {
      box-sizing: border-box;
      border: 1px solid #a2a9b1;
      width: 100%;
      clear: both;
      font-size: 88%;
      text-align: center;
      padding: 3px;
      margin: 1em auto 0;
      background-color: #fdfdfd;
    }
    .navbox-inner,
    .navbox-subgroup {
      width: 100%;
      margin: 0;
      border-collapse: collapse;
      border: none;
      background: transparent;
    }
    .navbox-inner th,
    .navbox-inner td,
    .navbox-subgroup th,
    .navbox-subgroup td {
      border-color: #fdfdfd;
    }
    .navbox-title {
      background-color: #ccccff;
      font-weight: bold;
      text-align: center;
      padding: 2px 6px;
    }
    .navbox-abovebelow,
    th.navbox-group,
    .navbox-subgroup .navbox-title {
      background-color: #ddddff;
    }
    .navbox-group {
      white-space: nowrap;
      text-align: right;
      font-weight: bold;
      padding: 2px 6px;
    }
    .navbox-list {
      line-height: 1.5em;
      text-align: left;
      padding: 2px 6px;
    }
    .navbox-odd {
      background-color: transparent;
    }
    .navbox-even {
      background-color: #f7f7f7;
    }
    .navbar {
      display: inline;
      font-size: 88%;
      font-weight: normal;
      float: left;
      text-align: left;
    }
    .navbar ul {
      display: inline;
      white-space: nowrap;
      list-style: none;
      margin: 0;
      padding: 0;
    }
    .navbar li {
      display: inline;
      word-spacing: -0.12em;
    }
    .navbar li + li::before {
      content: " · ";
      font-weight: bold;
    }
    .hlist ul {
      margin: 0;
      padding: 0;
      list-style: none;
    }
    .hlist li {
      display: inline;
    }
    .hlist li::after {
      content: " · ";
      font-weight: bold;
    }
    .hlist li:last-child::after {
      content: "";
    }
    .plainlist ul {
      line-height: inherit;
      list-style: none;
      margin: 0;
      padding: 0;
    }
    .wiki-collapsible-wrap {
      float: right;
      font-weight: normal;
      font-size: 88%;
      margin-left: 8px;
      user-select: none;
    }
    a.wiki-collapsible-toggle {
      color: #0645ad;
      cursor: pointer;
      text-decoration: none;
    }
    a.wiki-collapsible-toggle:hover {
      text-decoration: underline;
    }
    .wiki-collapsed-row,
    .wiki-collapsed-content {
      display: none !important;
    }
    img {
      max-width: 100%;
      height: auto;
    }
    blockquote {
      margin: 0.8em 0;
      padding: 0.4em 1em;
      border-left: 3px solid #a2a9b1;
      background: #f8f9fa;
    }
    html[data-theme="dark"],
    html[data-theme="dark"] body {
      background: #162032;
      color: #e2e8f0;
    }
    html[data-theme="dark"] a,
    html[data-theme="dark"] a.wiki-collapsible-toggle {
      color: #60a5fa;
    }
    html[data-theme="dark"] h1,
    html[data-theme="dark"] h2,
    html[data-theme="dark"] h3,
    html[data-theme="dark"] h4 {
      color: #f8fafc;
      border-color: #334155;
    }
    html[data-theme="dark"] .infobox,
    html[data-theme="dark"] .thumb,
    html[data-theme="dark"] figure[typeof~="mw:File/Thumb"],
    html[data-theme="dark"] figure[typeof~="mw:File/Frame"],
    html[data-theme="dark"] table,
    html[data-theme="dark"] .wikitable,
    html[data-theme="dark"] .navbox,
    html[data-theme="dark"] blockquote {
      background: #1e293b !important;
      color: #e2e8f0 !important;
      border-color: #475569 !important;
    }
    html[data-theme="dark"] .wikitable th,
    html[data-theme="dark"] table th {
      background: #273549 !important;
      color: #f1f5f9 !important;
    }
    html[data-theme="dark"] .thumbcaption,
    html[data-theme="dark"] figcaption {
      color: #cbd5e1 !important;
    }
    html[data-theme="dark"] .navbox-title {
      background-color: #1e3a8a !important;
      color: #f8fafc !important;
    }
    html[data-theme="dark"] .navbox-abovebelow,
    html[data-theme="dark"] th.navbox-group,
    html[data-theme="dark"] .navbox-subgroup .navbox-title {
      background-color: #1e293b !important;
      color: #e2e8f0 !important;
    }
    html[data-theme="dark"] .navbox-even {
      background-color: #162032 !important;
    }
    @media (max-width: 680px) {
      .infobox,
      .thumb,
      figure[typeof~="mw:File/Thumb"],
      figure[typeof~="mw:File/Frame"] {
        float: none;
        width: 100%;
        max-width: 100%;
        margin: 0 0 1em 0;
      }
    }
  `;

  function escapeHtmlAttr(value) {
    return String(value)
      .replace(/&/g, "&amp;")
      .replace(/"/g, "&quot;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  function buildArticleSrcdoc(article) {
    const stylesheetLinks = (article.stylesheets || [])
      .filter(
        (url) =>
          typeof url === "string" &&
          (url.startsWith("https://") || url.startsWith("/static/"))
      )
      .map((url) => `<link rel="stylesheet" href="${escapeHtmlAttr(url)}" />`)
      .join("\n  ");

    return `<!DOCTYPE html>
<html lang="en" data-theme="${escapeHtmlAttr(getCurrentTheme())}">
<head>
  <meta charset="UTF-8" />
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src 'self' https:; style-src 'unsafe-inline' 'self' https://en.wikipedia.org; font-src https:;" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  ${stylesheetLinks}
  <style>${FALLBACK_ARTICLE_CSS}</style>
</head>
<body class="mw-content-ltr sitedir-ltr ltr mediawiki mw-parser-output">
  <div id="mw-article-root" class="mw-body-content mw-parser-output">
    ${article.html}
  </div>
</body>
</html>`;
  }

  function getStickyHeaderOffset() {
    const header = $("race-header");
    return header ? header.offsetHeight + 12 : 96;
  }

  function syncIframeHeight(frame) {
    const doc = frame.contentDocument;
    if (!doc || !doc.body) return;
    const content = doc.querySelector(".mw-body-content") || doc.body;
    const height = Math.ceil(
      Math.max(content.scrollHeight, content.getBoundingClientRect().height, 120)
    );
    if (frame.style.height !== `${height}px`) {
      frame.style.height = `${height}px`;
    }
    scheduleTocOffsetUpdate();
  }

  function getDirectTableRows(tableEl) {
    const rows = [];
    for (const child of tableEl.children) {
      if (child.tagName === "TR") {
        rows.push(child);
      } else if (
        child.tagName === "THEAD" ||
        child.tagName === "TBODY" ||
        child.tagName === "TFOOT"
      ) {
        for (const tr of child.children) {
          if (tr.tagName === "TR") rows.push(tr);
        }
      }
    }
    return rows;
  }

  function createCollapsibleToggle(doc, initialCollapsed, onToggle) {
    const wrap = doc.createElement("span");
    wrap.className = "wiki-collapsible-wrap";
    const toggle = doc.createElement("a");
    toggle.href = "#";
    toggle.setAttribute("role", "button");
    toggle.className = "wiki-collapsible-toggle";
    toggle.dataset.wikiToggle = "true";

    let collapsed = initialCollapsed;
    const syncLabel = () => {
      toggle.textContent = collapsed ? "[show]" : "[hide]";
      toggle.setAttribute("aria-expanded", collapsed ? "false" : "true");
    };
    syncLabel();

    toggle._toggleAction = () => {
      collapsed = !collapsed;
      onToggle(collapsed);
      syncLabel();
    };

    wrap.appendChild(toggle);
    return wrap;
  }

  function initCollapsibles(doc, frame) {
    const autocollapseCount = doc.querySelectorAll(".autocollapse").length;
    const candidates = Array.from(
      doc.querySelectorAll(".mw-collapsible, .collapsible, div.navbox > table.navbox-inner")
    );

    for (const el of candidates) {
      if (el.dataset.collapsibleInit === "1") continue;
      el.dataset.collapsibleInit = "1";

      const startCollapsed =
        el.classList.contains("mw-collapsed") ||
        el.classList.contains("collapsed") ||
        (el.classList.contains("autocollapse") && autocollapseCount >= 2);

      if (el.tagName === "TABLE") {
        const rows = getDirectTableRows(el);
        if (rows.length < 2) continue;
        const headerRow = rows[0];
        const bodyRows = rows.slice(1);
        const headerCell =
          headerRow.querySelector("th.navbox-title") ||
          Array.from(headerRow.children).find((c) => c.tagName === "TH" || c.tagName === "TD");
        if (!headerCell) continue;

        const applyState = (collapsed) => {
          el.classList.toggle("mw-collapsed", collapsed);
          for (const row of bodyRows) {
            row.classList.toggle("wiki-collapsed-row", collapsed);
          }
          syncIframeHeight(frame);
        };

        const toggleWrap = createCollapsibleToggle(doc, startCollapsed, applyState);
        headerCell.insertBefore(toggleWrap, headerCell.firstChild);
        applyState(startCollapsed);
      } else {
        const directChildren = Array.from(el.children).filter(
          (c) => c.tagName !== "STYLE" && c.tagName !== "LINK"
        );
        if (directChildren.length < 2) continue;

        let contentEls = directChildren.filter(
          (c) =>
            c.classList.contains("mw-collapsible-content") ||
            c.classList.contains("hidden-content")
        );
        let titleEl =
          directChildren.find(
            (c) =>
              c.classList.contains("hidden-title") ||
              c.classList.contains("mw-collapsible-header")
          ) || directChildren.find((c) => !contentEls.includes(c));

        if (!contentEls.length && titleEl) {
          contentEls = directChildren.filter((c) => c !== titleEl);
        }
        if (!titleEl || !contentEls.length) continue;

        const applyState = (collapsed) => {
          el.classList.toggle("mw-collapsed", collapsed);
          for (const c of contentEls) {
            c.classList.toggle("wiki-collapsed-content", collapsed);
          }
          syncIframeHeight(frame);
        };

        const toggleWrap = createCollapsibleToggle(doc, startCollapsed, applyState);
        titleEl.insertBefore(toggleWrap, titleEl.firstChild);
        applyState(startCollapsed);
      }
    }
  }

  function extractTocEntries(doc) {
    const root = doc.querySelector(".mw-body-content") || doc.body;
    if (!root) return [];
    const headings = Array.from(root.querySelectorAll("h2, h3"));
    const usedIds = new Set();
    const entries = [];

    for (const h of headings) {
      if (h.closest(".infobox, .navbox, table, .mw-collapsed, .collapsed")) {
        continue;
      }
      const text = (h.textContent || "").replace(/\s+/g, " ").trim();
      if (!text) continue;

      let baseId = (h.getAttribute("id") || "").trim();
      if (!baseId) {
        baseId = text.replace(/\s+/g, "_").replace(/[^\w.-]/g, "") || "section";
      }
      let uniqueId = baseId;
      let counter = 2;
      while (usedIds.has(uniqueId)) {
        uniqueId = `${baseId}_${counter}`;
        counter += 1;
      }
      usedIds.add(uniqueId);
      h.id = uniqueId;

      entries.push({
        id: uniqueId,
        level: h.tagName === "H3" ? 3 : 2,
        text,
        el: h,
        topInParent: 0,
      });
    }
    return entries;
  }

  function closeTocDrawer() {
    $("toc-drawer-overlay").classList.add("hidden");
  }

  function openRacersDrawer() {
    const sidebar = $("race-sidebar");
    const btn = $("btn-racers-drawer");
    if (!sidebar) return;
    closeTocDrawer();
    sidebar.classList.add("drawer-open");
    if (btn) btn.setAttribute("aria-expanded", "true");
    const closeBtn = $("btn-close-racers-drawer");
    if (closeBtn) closeBtn.focus();
  }

  function closeRacersDrawer() {
    const sidebar = $("race-sidebar");
    const btn = $("btn-racers-drawer");
    if (!sidebar) return;
    sidebar.classList.remove("drawer-open");
    if (btn) btn.setAttribute("aria-expanded", "false");
  }

  function scrollToIframeTarget(targetEl) {
    const frame = $("article-frame");
    if (!frame || !targetEl) return;
    const frameTop = frame.getBoundingClientRect().top + window.scrollY;
    const targetTop = frameTop + targetEl.getBoundingClientRect().top - getStickyHeaderOffset();
    window.scrollTo({ top: Math.max(0, targetTop), behavior: "smooth" });
  }

  function renderTocLists(entries) {
    const lists = [$("toc-list"), $("toc-drawer-list")];
    for (const list of lists) {
      list.innerHTML = "";
      const topLi = document.createElement("li");
      const topLink = document.createElement("a");
      topLink.href = "#top";
      topLink.className = "toc-link active";
      topLink.dataset.tocId = "__top__";
      topLink.textContent = "(Top)";
      topLink.addEventListener("click", (e) => {
        e.preventDefault();
        closeTocDrawer();
        window.scrollTo({ top: 0, behavior: "smooth" });
        setActiveTocId("__top__");
      });
      topLi.appendChild(topLink);
      list.appendChild(topLi);

      for (const entry of entries) {
        const li = document.createElement("li");
        const link = document.createElement("a");
        link.href = `#${encodeURIComponent(entry.id)}`;
        link.className = `toc-link ${entry.level === 3 ? "toc-h3" : "toc-h2"}`;
        link.dataset.tocId = entry.id;
        link.textContent = entry.text;
        link.addEventListener("click", (e) => {
          e.preventDefault();
          closeTocDrawer();
          scrollToIframeTarget(entry.el);
          setActiveTocId(entry.id);
        });
        li.appendChild(link);
        list.appendChild(li);
      }
    }
  }

  function buildToc(doc) {
    tocEntries = extractTocEntries(doc);
    const hasToc = tocEntries.length >= 3;
    $("race-layout").classList.toggle("toc-hidden", !hasToc);
    $("btn-toc-drawer").classList.toggle("hidden", !hasToc);

    if (!hasToc) {
      $("toc-list").innerHTML = "";
      $("toc-drawer-list").innerHTML = "";
      closeTocDrawer();
      return;
    }

    renderTocLists(tocEntries);
    recomputeTocOffsets();
    updateActiveTocFromScroll();
  }

  function recomputeTocOffsets() {
    const frame = $("article-frame");
    if (!frame || !tocEntries.length) return;
    const frameTop = frame.getBoundingClientRect().top + window.scrollY;
    for (const entry of tocEntries) {
      entry.topInParent = frameTop + entry.el.getBoundingClientRect().top;
    }
  }

  function scheduleTocOffsetUpdate() {
    if (tocUpdateRaf !== null) return;
    tocUpdateRaf = requestAnimationFrame(() => {
      tocUpdateRaf = null;
      recomputeTocOffsets();
      updateActiveTocFromScroll();
    });
  }

  function setActiveTocId(activeId) {
    for (const listId of ["toc-list", "toc-drawer-list"]) {
      const list = $(listId);
      if (!list) continue;
      list.querySelectorAll(".toc-link").forEach((el) => {
        const isActive = el.dataset.tocId === activeId;
        el.classList.toggle("active", isActive);
        if (isActive && listId === "toc-list") {
          el.scrollIntoView({ block: "nearest" });
        }
      });
    }
  }

  function updateActiveTocFromScroll() {
    if (state.roomState !== "RUNNING" || tocEntries.length < 3) return;
    const threshold = window.scrollY + getStickyHeaderOffset() + 16;
    let activeId = "__top__";
    for (const entry of tocEntries) {
      if (entry.topInParent <= threshold) {
        activeId = entry.id;
      } else {
        break;
      }
    }
    setActiveTocId(activeId);
  }

  window.addEventListener(
    "scroll",
    () => {
      if (scrollSpyRaf !== null) return;
      scrollSpyRaf = requestAnimationFrame(() => {
        scrollSpyRaf = null;
        updateActiveTocFromScroll();
      });
    },
    { passive: true }
  );

  window.addEventListener("resize", () => {
    const frame = $("article-frame");
    if (frame && state.roomState === "RUNNING") {
      syncIframeHeight(frame);
    }
  });

  function handleArticleFrameClick(e) {
    // 1. Collapsible toggle
    const toggle = e.target.closest("[data-wiki-toggle='true']");
    if (toggle) {
      e.preventDefault();
      if (typeof toggle._toggleAction === "function") {
        toggle._toggleAction();
      }
      return;
    }

    const anchor = e.target.closest("a");
    if (!anchor) return;
    e.preventDefault();

    // 2. In-article anchor link (#cite_note..., #References, etc.)
    const rawHref = anchor.getAttribute("href") || "";
    if (
      anchor.classList.contains("wiki-anchor-link") ||
      (rawHref.startsWith("#") &&
        !anchor.classList.contains("wiki-link") &&
        anchor.dataset.linkKind !== "external")
    ) {
      const anchorId = anchor.dataset.wikiAnchor || rawHref.slice(1);
      const doc = $("article-frame").contentDocument;
      if (doc && anchorId) {
        let targetEl = doc.getElementById(anchorId);
        if (!targetEl) {
          try {
            targetEl = doc.getElementById(decodeURIComponent(anchorId));
          } catch {
            targetEl = null;
          }
        }
        if (targetEl) {
          scrollToIframeTarget(targetEl);
        }
      }
      return;
    }

    // 3. External & disabled links (never moves)
    if (
      anchor.dataset.linkKind === "external" ||
      anchor.classList.contains("wiki-external-link")
    ) {
      showToast("External links are disabled during a race.");
      return;
    }

    if (
      anchor.classList.contains("new") ||
      anchor.dataset.disabled === "true" ||
      !anchor.classList.contains("wiki-link")
    ) {
      return;
    }

    // 4. Game state & article-link validation
    if (state.roomState !== "RUNNING" || state.articleLocked || state.movePending) {
      return;
    }

    if (!rawHref || rawHref === "#" || rawHref.startsWith("http://") || rawHref.startsWith("https://")) {
      return;
    }

    const targetTitle = anchor.dataset.wikiTitle;
    if (!targetTitle || hasDisallowedNamespace(targetTitle)) {
      return;
    }

    setMovePending(true, targetTitle);
    sendWs({ type: "move", title: targetTitle });
  }

  function sendPrefetchHint(title) {
    if (
      !title ||
      state.roomState !== "RUNNING" ||
      state.articleLocked ||
      state.movePending ||
      prefetchedTitles.has(title) ||
      hasDisallowedNamespace(title)
    ) {
      return;
    }
    prefetchedTitles.add(title);
    sendWs({ type: "prefetch", title });
  }

  function attachFrameInteractionListeners(doc) {
    if (doc._wikiListenersAttached) return;
    doc._wikiListenersAttached = true;

    doc.addEventListener("click", handleArticleFrameClick);

    doc.addEventListener("mouseover", (e) => {
      const anchor = e.target.closest("a.wiki-link");
      if (!anchor) return;
      const title = anchor.dataset.wikiTitle;
      if (!title || prefetchedTitles.has(title)) return;
      clearTimeout(hoverPrefetchTimer);
      hoverPrefetchTimer = setTimeout(() => {
        sendPrefetchHint(title);
      }, 120);
    });

    doc.addEventListener("mouseout", (e) => {
      if (e.target.closest("a.wiki-link")) {
        clearTimeout(hoverPrefetchTimer);
      }
    });

    doc.addEventListener(
      "pointerdown",
      (e) => {
        if (e.pointerType !== "touch" && e.pointerType !== "pen") return;
        const anchor = e.target.closest("a.wiki-link");
        if (!anchor) return;
        sendPrefetchHint(anchor.dataset.wikiTitle);
      },
      { passive: true }
    );
  }

  function initializeLoadedArticle(doc, frame) {
    attachFrameInteractionListeners(doc);
    initCollapsibles(doc, frame);
    buildToc(doc);
    syncIframeHeight(frame);

    if (articleResizeObserver) {
      articleResizeObserver.disconnect();
      articleResizeObserver = null;
    }
    if (typeof ResizeObserver !== "undefined" && doc.body) {
      articleResizeObserver = new ResizeObserver(() => syncIframeHeight(frame));
      articleResizeObserver.observe(doc.body);
    }
    if (doc.fonts && doc.fonts.ready) {
      doc.fonts.ready.then(() => syncIframeHeight(frame)).catch(() => {});
    }
    doc.querySelectorAll("img").forEach((img) => {
      if (!img.complete) {
        img.addEventListener("load", () => syncIframeHeight(frame), { once: true });
        img.addEventListener("error", () => syncIframeHeight(frame), { once: true });
      }
    });
  }

  function renderArticle(article) {
    if (!article) return;
    clearTimeout(hoverPrefetchTimer);
    prefetchedTitles.clear();

    const frame = $("article-frame");
    $("article-title").textContent = article.title;
    const stylesheetKey = (article.stylesheets || []).join("|");
    const doc = frame.contentDocument;
    const rootEl = iframeReady && doc ? doc.getElementById("mw-article-root") : null;

    if (rootEl && loadedStylesheetKey === stylesheetKey) {
      // Reuse existing iframe and shared Wikipedia stylesheet without reloading srcdoc
      rootEl.innerHTML = article.html;
      initializeLoadedArticle(doc, frame);
      window.scrollTo({ top: 0, behavior: "instant" });
      return;
    }

    if (articleResizeObserver) {
      articleResizeObserver.disconnect();
      articleResizeObserver = null;
    }
    iframeReady = false;
    loadedStylesheetKey = stylesheetKey;
    frame.style.height = "0px";
    // HTML is sanitized on the backend via an allowlist; iframe omits allow-scripts.
    frame.srcdoc = buildArticleSrcdoc(article);
    window.scrollTo({ top: 0, behavior: "instant" });
  }

  function startRaceTimer() {
    if (state.raceTimerInterval) {
      clearInterval(state.raceTimerInterval);
    }
    const update = () => {
      if (!state.startedAt) return;
      const nowSec = Date.now() / 1000 + state.clockOffset;
      const elapsedSec = Math.max(0, nowSec - state.startedAt);
      const elapsedMs = Math.round(elapsedSec * 1000);
      $("race-timer").textContent = formatDurationMs(elapsedMs);

      const countdownEl = $("race-countdown");
      if (countdownEl) {
        const limitSec =
          typeof state.timeLimitSeconds === "number" && state.timeLimitSeconds > 0
            ? state.timeLimitSeconds
            : 600;
        const remainingMs = Math.max(0, Math.ceil((limitSec - elapsedSec) * 1000));
        countdownEl.textContent = formatCountdownMs(remainingMs);
        countdownEl.classList.toggle("countdown-urgent", remainingMs <= 60000);
      }
    };
    update();
    state.raceTimerInterval = setInterval(update, 100);
  }

  function applyDisqualifiedState(isDisqualified, showModal = false) {
    state.disqualified = Boolean(isDisqualified);
    $("disqualified-banner").classList.toggle("hidden", !state.disqualified);
    if (state.disqualified) {
      state.articleLocked = true;
      $("article-frame").classList.add("locked");
      setMovePending(false);
      if (showModal) {
        $("disqualified-overlay").classList.remove("hidden");
      }
    } else {
      $("disqualified-overlay").classList.add("hidden");
    }
    updateBackButton();
  }

  function renderGameView(article) {
    stopTimers();
    $("countdown-overlay").classList.add("hidden");
    showView("game");
    pushRaceHistoryGuard();

    const selfPlayer = state.players.find((p) => p.username === state.username);
    const isDisqualified = Boolean(selfPlayer && selfPlayer.disqualified);
    if (isDisqualified) {
      applyDisqualifiedState(true, true);
    } else {
      applyDisqualifiedState(false);
      state.articleLocked = false;
      $("article-frame").classList.remove("locked");
      setMovePending(false);
      if (state.disqualifyOnTabSwitch && document.visibilityState === "visible") {
        sendWs({ type: "tab_visible" });
      }
    }

    $("race-tab-rule-item").classList.toggle("hidden", !state.disqualifyOnTabSwitch);
    $("race-target-title").textContent = state.endConfig ? state.endConfig.title : "—";
    const hasTargetInfo = Boolean(
      state.endConfig &&
        (state.endConfig.description || state.endConfig.extract || state.endConfig.thumbnail_url)
    );
    $("btn-target-info").classList.toggle("hidden", !hasTargetInfo);
    renderTargetSummaryCard(state.endConfig, {
      cardEl: $("target-info-overlay").querySelector(".target-summary-card"),
      thumbEl: $("target-info-thumb"),
      titleEl: $("target-info-title"),
      descEl: $("target-info-desc"),
      extractEl: $("target-info-extract"),
    });
    renderRaceClicks(Math.max(0, state.yourPath.length - 1));
    updateBackButton();
    renderPathTrail();
    renderPlayerList($("race-players-list"), state.players, true);
    renderArticle(article);
    startRaceTimer();
  }

  function renderResultsView(gameOver) {
    stopTimers();
    closeTocDrawer();
    closeRacersDrawer();
    closeTargetInfoModal();
    $("countdown-overlay").classList.add("hidden");
    $("disqualified-overlay").classList.add("hidden");
    state.articleLocked = true;
    $("article-frame").classList.add("locked");
    state.canGoBack = false;
    setMovePending(false);
    showView("results");

    $("results-room-code").textContent = state.roomCode;

    const isHost = state.username === state.host;
    $("btn-play-again").classList.toggle("hidden", !isHost);
    $("results-waiting-host").classList.toggle("hidden", isHost);

    const headline = $("results-headline");
    const subline = $("results-subline");
    if (gameOver.reason === "winner" && gameOver.winner) {
      headline.textContent = `${gameOver.winner} wins!`;
      const winnerEntry = gameOver.results.find((r) => r.username === gameOver.winner);
      const clicks = winnerEntry ? winnerEntry.clicks : 0;
      subline.textContent = `Reached "${gameOver.end_title || ""}" in ${formatDurationMs(
        gameOver.elapsed_ms
      )} (${clicks} ${clicks === 1 ? "click" : "clicks"}).`;
    } else if (gameOver.reason === "timeout") {
      headline.textContent = "Time's up!";
      subline.textContent = `No player reached "${gameOver.end_title || ""}" before the time limit.`;
    } else {
      headline.textContent = "Race abandoned";
      subline.textContent = "No active players remained to reach the target.";
    }

    const grid = $("results-paths-grid");
    grid.innerHTML = "";
    for (const entry of gameOver.results) {
      const card = document.createElement("article");
      card.className = "card";

      const head = document.createElement("div");
      head.className = "result-card-head";

      const nameWrap = document.createElement("div");
      nameWrap.className = "player-name-wrap";

      if (window.WikiRaceAvatar) {
        nameWrap.appendChild(window.WikiRaceAvatar.renderAvatarSvg(entry.avatar, 32));
      }

      const nameEl = document.createElement("strong");
      nameEl.className = "player-name";
      nameEl.textContent = entry.username;
      nameWrap.appendChild(nameEl);

      if (entry.finished) {
        const winBadge = document.createElement("span");
        winBadge.className = "tag tag-you";
        winBadge.textContent = "Winner";
        nameWrap.appendChild(winBadge);
      } else if (entry.quit) {
        const quitBadge = document.createElement("span");
        quitBadge.className = "tag tag-quit";
        quitBadge.textContent = "Quit";
        nameWrap.appendChild(quitBadge);
      } else if (entry.disqualified) {
        const dqBadge = document.createElement("span");
        dqBadge.className = "tag tag-dq";
        dqBadge.textContent = "Disqualified";
        nameWrap.appendChild(dqBadge);
      } else {
        const dnfBadge = document.createElement("span");
        dnfBadge.className = "tag tag-off";
        dnfBadge.textContent = "Unfinished";
        nameWrap.appendChild(dnfBadge);
      }

      const statsEl = document.createElement("span");
      statsEl.className = "mono label-muted";
      statsEl.textContent = entry.finished
        ? `${entry.clicks} clicks · ${formatDurationMs(entry.elapsed_ms)}`
        : `${entry.clicks} clicks`;

      head.appendChild(nameWrap);
      head.appendChild(statsEl);
      card.appendChild(head);

      const list = document.createElement("ol");
      list.className = "result-steps";
      entry.path.forEach((step, idx) => {
        const li = document.createElement("li");
        li.className = "result-step";

        const titleSpan = document.createElement("span");
        titleSpan.className = "result-step-title";
        titleSpan.textContent = `${idx + 1}. ${step.title}`;

        const timeSpan = document.createElement("span");
        timeSpan.className = "result-step-time mono";
        timeSpan.textContent = `${formatDurationMs(step.elapsed_ms)} (${formatStepTimestamp(
          step.timestamp
        )})`;

        li.appendChild(titleSpan);
        li.appendChild(timeSpan);
        list.appendChild(li);
      });

      card.appendChild(list);
      grid.appendChild(card);
    }
  }

  // WebSocket handling
  function sendWs(payload) {
    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      state.ws.send(JSON.stringify(payload));
    }
  }

  function reconnectTokenStorageKey(code, username) {
    return `wikirace_reconnect_token:${String(code || "").trim().toUpperCase()}:${String(
      username || ""
    ).trim()}`;
  }

  function getStoredReconnectToken(code, username) {
    try {
      return sessionStorage.getItem(reconnectTokenStorageKey(code, username));
    } catch {
      return null;
    }
  }

  function saveReconnectToken(code, username, token) {
    if (!code || !username || !token) return;
    try {
      sessionStorage.setItem(reconnectTokenStorageKey(code, username), token);
    } catch {
      // Ignore storage quota or privacy-mode failures
    }
  }

  function clearReconnectToken(code, username) {
    if (!code || !username) return;
    try {
      sessionStorage.removeItem(reconnectTokenStorageKey(code, username));
    } catch {
      // Ignore storage failures
    }
  }

  function connectWebSocket(code, username) {
    if (state.reconnectTimer) {
      clearTimeout(state.reconnectTimer);
      state.reconnectTimer = null;
    }
    state.manualClose = false;
    state.roomCode = code.toUpperCase();
    state.username = username;

    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${proto}//${window.location.host}/ws/${encodeURIComponent(
      state.roomCode
    )}?username=${encodeURIComponent(state.username)}`;

    const ws = new WebSocket(wsUrl);
    state.ws = ws;
    setConnectionStatus(false, "Connecting…");

    ws.addEventListener("open", () => {
      const token = getStoredReconnectToken(state.roomCode, state.username);
      if (token) {
        ws.send(JSON.stringify({ type: "auth", token }));
      } else if (state.myAvatar) {
        ws.send(JSON.stringify({ type: "set_avatar", avatar: state.myAvatar }));
      }
      setConnectionStatus(true, token ? "Authenticating…" : "Connected");
    });

    ws.addEventListener("message", (event) => {
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch {
        return;
      }
      handleServerMessage(msg);
    });

    ws.addEventListener("close", (event) => {
      if (state.ws !== ws) return;
      setMovePending(false);
      if (event.code === 4001) {
        clearReconnectToken(state.roomCode, state.username);
        state.manualClose = true;
      }
      if (state.manualClose) {
        return;
      }
      setConnectionStatus(false, "Reconnecting…");
      const delay = Math.min(15000, 1000 * 2 ** state.reconnectAttempts);
      state.reconnectAttempts += 1;
      state.reconnectTimer = setTimeout(() => {
        connectWebSocket(state.roomCode, state.username);
      }, delay);
    });
  }

  function performLeaveRoom() {
    closeTocDrawer();
    closeTargetInfoModal();
    $("leave-confirm-overlay").classList.add("hidden");
    $("countdown-overlay").classList.add("hidden");
    applyDisqualifiedState(false);
    state.disqualifyOnTabSwitch = false;
    state.manualClose = true;
    clearReconnectToken(state.roomCode, state.username);
    stopTimers();
    if (state.reconnectTimer) {
      clearTimeout(state.reconnectTimer);
      state.reconnectTimer = null;
    }
    if (state.ws) {
      if (state.ws.readyState === WebSocket.OPEN) {
        sendWs({ type: "leave_room" });
      }
      state.ws.close();
      state.ws = null;
    }
    localStorage.removeItem(USERNAME_STORAGE_KEY);
    localStorage.removeItem("wikirace_room_code");
    $("input-username").value = "";
    $("input-room-code").value = "";
    if (window.location.search) {
      history.replaceState(null, "", window.location.pathname);
    }
    state.roomState = "LANDING";
    state.roomCode = "";
    state.host = "";
    state.username = "";
    state.players = [];
    state.yourPath = [];
    state.canGoBack = false;
    setMovePending(false);
    updateAvatarControlsState();
    showView("landing");
  }

  function requestLeaveRoom() {
    if (state.roomState === "COUNTDOWN" || state.roomState === "RUNNING") {
      $("leave-confirm-overlay").classList.remove("hidden");
      return;
    }
    performLeaveRoom();
  }

  function handleServerMessage(msg) {
    switch (msg.type) {
      case "ping":
        sendWs({ type: "pong" });
        break;

      case "room_state":
        state.reconnectAttempts = 0;
        setConnectionStatus(true, "Connected");
        state.roomCode = msg.code;
        state.roomState = msg.state;
        state.host = msg.host;
        state.username = msg.you;
        if (msg.reconnect_token) {
          saveReconnectToken(msg.code, msg.you, msg.reconnect_token);
        }
        state.startConfig = msg.start;
        state.endConfig = msg.end;
        state.disqualifyOnTabSwitch = Boolean(msg.disqualify_on_tab_switch);
        state.startedAt = msg.started_at;
        if (typeof msg.time_limit_seconds === "number" && msg.time_limit_seconds > 0) {
          state.timeLimitSeconds = msg.time_limit_seconds;
        }
        state.players = msg.players || [];
        state.yourPath = msg.your_path || [];
        state.canGoBack = Boolean(msg.can_go_back);
        const selfPlayer = state.players.find((p) => p.username === state.username);
        state.disqualified = Boolean(selfPlayer && selfPlayer.disqualified);
        if (!msg.reconnect_token && selfPlayer && selfPlayer.avatar && window.WikiRaceAvatar) {
          state.myAvatar = window.WikiRaceAvatar.normalizeAvatar(selfPlayer.avatar);
          saveAvatarToStorage(state.myAvatar);
        }
        updateAvatarControlsState();
        if (typeof msg.server_now === "number") {
          state.clockOffset = msg.server_now - Date.now() / 1000;
        }
        setMovePending(false);

        if (msg.state === "LOBBY") {
          renderLobby();
        } else if (msg.state === "COUNTDOWN") {
          renderLobby();
          if (msg.countdown_start_at) {
            startCountdownOverlay(msg.countdown_start_at, msg.server_now);
          }
        } else if (msg.state === "RUNNING") {
          renderGameView(msg.current_article);
        } else if (msg.state === "FINISHED" && msg.results) {
          renderResultsView(msg.results);
        }
        break;

      case "config_updated":
        state.startConfig = msg.start;
        state.endConfig = msg.end;
        state.disqualifyOnTabSwitch = Boolean(msg.disqualify_on_tab_switch);
        clearSlotStatus("start");
        clearSlotStatus("end");
        renderConfigSummary();
        break;

      case "player_joined":
        state.host = msg.host;
        state.players = msg.players;
        updateLivePlayers();
        showToast(`${msg.username} joined the room.`, "success");
        break;

      case "player_reconnected":
        state.host = msg.host;
        state.players = msg.players;
        updateLivePlayers();
        showToast(`${msg.username} reconnected.`, "success");
        break;

      case "player_left": {
        const prevHost = state.host;
        state.host = msg.host;
        state.players = msg.players;
        updateLivePlayers();
        if (msg.reason === "quit") {
          showToast(`${msg.username} left the race.`);
        } else if (msg.permanent || msg.reason === "timeout") {
          showToast(`${msg.username} timed out and left.`);
        } else {
          showToast(`${msg.username} disconnected.`);
        }
        if (prevHost !== state.host && state.host) {
          showToast(`${state.host} is now the host.`);
          if (state.roomState === "LOBBY") {
            renderLobby();
          }
        }
        break;
      }

      case "avatar_updated":
        state.players = msg.players || [];
        if (msg.username === state.username && msg.avatar && window.WikiRaceAvatar) {
          state.myAvatar = window.WikiRaceAvatar.normalizeAvatar(msg.avatar);
          saveAvatarToStorage(state.myAvatar);
        }
        updateLivePlayers();
        updateAvatarControlsState();
        break;

      case "countdown_started":
        state.roomState = "COUNTDOWN";
        updateAvatarControlsState();
        startCountdownOverlay(msg.start_at, msg.server_now);
        break;

      case "game_started":
        state.roomState = "RUNNING";
        updateAvatarControlsState();
        state.startedAt = msg.started_at;
        if (typeof msg.time_limit_seconds === "number" && msg.time_limit_seconds > 0) {
          state.timeLimitSeconds = msg.time_limit_seconds;
        }
        state.disqualifyOnTabSwitch = Boolean(msg.disqualify_on_tab_switch);
        state.disqualified = false;
        state.startConfig = { title: msg.start_title, mode: state.startConfig?.mode || "manual" };
        state.endConfig = msg.end_summary || {
          title: msg.end_title,
          mode: state.endConfig?.mode || "manual",
          description: state.endConfig?.description || null,
          extract: state.endConfig?.extract || null,
          thumbnail_url: state.endConfig?.thumbnail_url || null,
        };
        state.yourPath = msg.your_path || [];
        state.canGoBack = false;
        state.players = msg.players || [];
        renderGameView(msg.article);
        showToast("Race started! Go!", "success");
        break;

      case "move_accepted":
        state.canGoBack = Boolean(msg.can_go_back);
        setMovePending(false);
        state.yourPath.push(msg.step);
        renderRaceClicks(msg.clicks);
        renderPathTrail();
        renderArticle(msg.article);
        break;

      case "player_progress":
        state.players = msg.players;
        renderPlayerList($("race-players-list"), state.players, true);
        break;

      case "player_disqualified":
        state.players = msg.players || [];
        updateLivePlayers();
        if (msg.username === state.username) {
          applyDisqualifiedState(true, true);
        } else {
          showToast(`${msg.username} was disqualified for switching tabs.`, "error");
        }
        break;

      case "game_over":
        state.roomState = "FINISHED";
        updateAvatarControlsState();
        renderResultsView(msg);
        if (msg.reason === "winner" && msg.winner) {
          showToast(`${msg.winner} won the race!`, "success");
        } else if (msg.reason === "timeout") {
          showToast("Time's up! Race ended with no winner.", "error");
        } else {
          showToast("Race abandoned.", "error");
        }
        break;

      case "error":
        setMovePending(false);
        for (const slot of ["start", "end"]) {
          if (state.slotPending[slot]) {
            state.slotPending[slot] = false;
            state.slotPendingText[slot] = "";
            state.slotError[slot] = msg.message || "Could not load article.";
            renderSlotStatus(slot);
          }
        }
        showToast(msg.message || "Something went wrong.", "error");
        if (
          msg.code === "auth_required" ||
          msg.code === "invalid_token" ||
          msg.code === "room_not_found"
        ) {
          clearReconnectToken(state.roomCode, state.username);
        }
        if (FATAL_ERROR_CODES.has(msg.code)) {
          state.manualClose = true;
          if (state.ws) {
            state.ws.close();
            state.ws = null;
          }
          if (state.roomState === "LANDING") {
            showView("landing");
          }
        }
        break;

      default:
        break;
    }
  }

  function updateLivePlayers() {
    if (state.roomState === "LOBBY" || state.roomState === "COUNTDOWN") {
      $("lobby-player-count").textContent = String(state.players.length);
      renderPlayerList($("lobby-players-list"), state.players, false);
    } else if (state.roomState === "RUNNING") {
      renderPlayerList($("race-players-list"), state.players, true);
    }
  }

  // Landing actions
  function getValidatedUsername() {
    const raw = $("input-username").value.trim();
    if (!raw) {
      showToast("Please enter a username first.", "error");
      $("input-username").focus();
      return null;
    }
    localStorage.setItem(USERNAME_STORAGE_KEY, raw);
    return raw;
  }

  $("btn-create-room").addEventListener("click", async () => {
    const username = getValidatedUsername();
    if (!username) return;
    $("btn-create-room").disabled = true;
    try {
      const resp = await fetch("/api/rooms", { method: "POST" });
      if (!resp.ok) {
        if (resp.status === 429) {
          throw new Error("Too many rooms created. Please wait a moment.");
        }
        throw new Error("Could not create room.");
      }
      const data = await resp.json();
      connectWebSocket(data.code, username);
    } catch (err) {
      showToast(err.message || "Failed to create room.", "error");
    } finally {
      $("btn-create-room").disabled = false;
    }
  });

  $("form-join-room").addEventListener("submit", (e) => {
    e.preventDefault();
    const username = getValidatedUsername();
    if (!username) return;
    const code = $("input-room-code").value.trim().toUpperCase();
    if (code.length !== 6) {
      showToast("Enter a 6-character room code.", "error");
      $("input-room-code").focus();
      return;
    }
    connectWebSocket(code, username);
  });

  $("btn-leave-room").addEventListener("click", requestLeaveRoom);
  $("btn-leave-countdown").addEventListener("click", requestLeaveRoom);
  $("btn-leave-game").addEventListener("click", requestLeaveRoom);
  $("btn-leave-results").addEventListener("click", requestLeaveRoom);
  $("btn-cancel-leave").addEventListener("click", () => {
    $("leave-confirm-overlay").classList.add("hidden");
  });
  $("btn-confirm-leave").addEventListener("click", performLeaveRoom);

  $("btn-copy-invite").addEventListener("click", async () => {
    const url = `${window.location.origin}/?room=${encodeURIComponent(state.roomCode)}`;
    try {
      await navigator.clipboard.writeText(url);
      showToast("Invite link copied!", "success");
    } catch {
      showToast(`Room code: ${state.roomCode}`);
    }
  });

  // Host lobby controls
  document.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const slot = btn.dataset.slot;
      const mode = btn.dataset.mode;
      applySlotModeUI(slot, mode);
      if (mode === "random") {
        state.slotPending[slot] = true;
        state.slotPendingText[slot] = "Picking random article…";
        state.slotError[slot] = "";
        renderSlotStatus(slot);
        sendWs({ type: "update_config", slot, mode: "random" });
      } else {
        clearSlotStatus(slot);
        const searchEl = $(`search-${slot}`);
        if (searchEl) searchEl.focus();
      }
    });
  });

  $("btn-reroll-start").addEventListener("click", () => {
    state.slotPending.start = true;
    state.slotPendingText.start = "Re-rolling random start…";
    state.slotError.start = "";
    renderSlotStatus("start");
    sendWs({ type: "reroll_article", slot: "start" });
  });
  $("btn-reroll-end").addEventListener("click", () => {
    state.slotPending.end = true;
    state.slotPendingText.end = "Re-rolling random target…";
    state.slotError.end = "";
    renderSlotStatus("end");
    sendWs({ type: "reroll_article", slot: "end" });
  });

  $("btn-lobby-target-expand").addEventListener("click", () => {
    const card = $("lobby-target-summary");
    const btn = $("btn-lobby-target-expand");
    const expanded = card.classList.toggle("expanded");
    btn.setAttribute("aria-expanded", String(expanded));
    btn.textContent = expanded ? "Show less" : "Read full summary";
  });

  $("btn-start-game").addEventListener("click", () => {
    sendWs({ type: "start_game" });
  });

  $("btn-play-again").addEventListener("click", () => {
    sendWs({ type: "play_again" });
  });

  $("toggle-tab-disqualify").addEventListener("change", (e) => {
    sendWs({ type: "set_tab_rule", enabled: Boolean(e.target.checked) });
  });

  $("btn-dismiss-disqualified").addEventListener("click", () => {
    $("disqualified-overlay").classList.add("hidden");
  });

  function triggerBackArticle() {
    if (
      state.roomState !== "RUNNING" ||
      !state.canGoBack ||
      state.movePending ||
      state.articleLocked ||
      state.disqualified
    ) {
      return;
    }
    setMovePending(true, "previous article");
    sendWs({ type: "back" });
  }

  $("btn-back-article").addEventListener("click", triggerBackArticle);
  $("btn-back-article-mobile").addEventListener("click", triggerBackArticle);

  document.addEventListener("visibilitychange", () => {
    if (
      state.roomState !== "RUNNING" ||
      !state.disqualifyOnTabSwitch ||
      state.disqualified ||
      state.articleLocked
    ) {
      return;
    }
    if (document.visibilityState === "hidden") {
      sendWs({ type: "tab_hidden" });
    } else if (document.visibilityState === "visible") {
      sendWs({ type: "tab_visible" });
    }
  });

  // Debounced Wikipedia opensearch for manual start/end
  function setupSearch(slot) {
    const input = $(`search-${slot}`);
    const list = $(`suggestions-${slot}`);
    let debounceTimer = null;

    function selectSuggestion(title) {
      input.value = title;
      list.classList.add("hidden");
      state.slotPending[slot] = true;
      state.slotPendingText[slot] = "Loading article…";
      state.slotError[slot] = "";
      renderSlotStatus(slot);
      sendWs({
        type: "update_config",
        slot,
        mode: "manual",
        title,
      });
    }

    input.addEventListener("input", () => {
      const q = input.value.trim();
      clearTimeout(debounceTimer);
      if (!q) {
        list.innerHTML = "";
        list.classList.add("hidden");
        clearSlotStatus(slot);
        return;
      }
      debounceTimer = setTimeout(async () => {
        state.slotPending[slot] = true;
        state.slotPendingText[slot] = "Searching Wikipedia…";
        state.slotError[slot] = "";
        renderSlotStatus(slot);
        try {
          const resp = await fetch(`/api/wiki/search?q=${encodeURIComponent(q)}`);
          if (!resp.ok) {
            state.slotPending[slot] = false;
            state.slotPendingText[slot] = "";
            state.slotError[slot] =
              resp.status === 429
                ? "Searching too fast. Please wait a moment."
                : "Search failed. Please try again.";
            renderSlotStatus(slot);
            if (resp.status === 429) {
              showToast("Searching too fast. Please wait a moment.", "error");
            }
            return;
          }
          const data = await resp.json();
          clearSlotStatus(slot);
          list.innerHTML = "";
          if (!data.results.length) {
            list.classList.add("hidden");
            state.slotError[slot] = "No matching articles found.";
            renderSlotStatus(slot);
            return;
          }
          data.results.forEach((title, idx) => {
            const li = document.createElement("li");
            li.setAttribute("role", "option");
            const optBtn = document.createElement("button");
            optBtn.type = "button";
            optBtn.className = "suggestion-opt-btn";
            optBtn.textContent = title;
            optBtn.addEventListener("click", () => selectSuggestion(title));
            optBtn.addEventListener("keydown", (e) => {
              const btns = list.querySelectorAll(".suggestion-opt-btn");
              if (e.key === "ArrowDown") {
                e.preventDefault();
                if (btns[idx + 1]) btns[idx + 1].focus();
              } else if (e.key === "ArrowUp") {
                e.preventDefault();
                if (idx === 0) input.focus();
                else if (btns[idx - 1]) btns[idx - 1].focus();
              } else if (e.key === "Escape") {
                e.preventDefault();
                list.classList.add("hidden");
                input.focus();
              }
            });
            li.appendChild(optBtn);
            list.appendChild(li);
          });
          list.classList.remove("hidden");
        } catch {
          list.classList.add("hidden");
          state.slotPending[slot] = false;
          state.slotPendingText[slot] = "";
          state.slotError[slot] = "Search failed. Check your connection.";
          renderSlotStatus(slot);
        }
      }, 280);
    });

    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown" && !list.classList.contains("hidden")) {
        const first = list.querySelector(".suggestion-opt-btn");
        if (first) {
          e.preventDefault();
          first.focus();
        }
      } else if (e.key === "Escape") {
        list.classList.add("hidden");
      }
    });

    document.addEventListener("click", (e) => {
      if (!input.contains(e.target) && !list.contains(e.target)) {
        list.classList.add("hidden");
      }
    });
  }

  setupSearch("start");
  setupSearch("end");

  $("btn-toc-drawer").addEventListener("click", () => {
    closeRacersDrawer();
    $("toc-drawer-overlay").classList.remove("hidden");
  });
  $("btn-close-toc-drawer").addEventListener("click", closeTocDrawer);
  $("toc-drawer-overlay").addEventListener("click", (e) => {
    if (e.target === $("toc-drawer-overlay")) {
      closeTocDrawer();
    }
  });

  $("btn-racers-drawer").addEventListener("click", openRacersDrawer);
  $("btn-close-racers-drawer").addEventListener("click", closeRacersDrawer);
  $("btn-leave-game-mobile").addEventListener("click", () => {
    closeRacersDrawer();
    requestLeaveRoom();
  });
  $("race-sidebar").addEventListener("click", (e) => {
    if (e.target === $("race-sidebar")) {
      closeRacersDrawer();
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!$("toc-drawer-overlay").classList.contains("hidden")) {
      closeTocDrawer();
      $("btn-toc-drawer").focus();
    } else if ($("race-sidebar").classList.contains("drawer-open")) {
      closeRacersDrawer();
      $("btn-racers-drawer").focus();
    } else if (!$("target-info-overlay").classList.contains("hidden")) {
      closeTargetInfoModal();
    }
  });

  $("btn-target-info").addEventListener("click", () => {
    $("target-info-overlay").classList.remove("hidden");
  });
  $("btn-close-target-info").addEventListener("click", closeTargetInfoModal);
  $("target-info-overlay").addEventListener("click", (e) => {
    if (e.target === $("target-info-overlay")) {
      closeTargetInfoModal();
    }
  });
  ["lobby-target-thumb", "target-info-thumb"].forEach((id) => {
    const img = $(id);
    img.addEventListener("error", () => img.classList.add("hidden"));
    img.addEventListener("load", () => {
      if (img.naturalWidth === 0) {
        img.classList.add("hidden");
      }
    });
  });

  // Avatar editor & shuffle listeners
  $("landing-avatar-preview-btn").addEventListener("click", () => {
    openAvatarEditor($("landing-avatar-preview-btn"));
  });
  $("btn-landing-avatar-edit").addEventListener("click", () => {
    openAvatarEditor($("btn-landing-avatar-edit"));
  });
  $("btn-landing-shuffle").addEventListener("click", () => {
    if (window.WikiRaceAvatar) {
      commitAvatarUpdate(window.WikiRaceAvatar.randomAvatar());
    }
  });
  $("btn-editor-shuffle").addEventListener("click", () => {
    if (window.WikiRaceAvatar) {
      updateDraftAvatar(window.WikiRaceAvatar.randomAvatar());
      renderAvatarEditorOptions();
    }
  });
  $("btn-editor-undo").addEventListener("click", undoDraftAvatarEdit);
  $("btn-editor-reset").addEventListener("click", resetDraftAvatarEdit);
  $("btn-editor-save").addEventListener("click", saveDraftAvatar);
  $("btn-close-avatar-editor").addEventListener("click", closeAvatarEditor);
  $("avatar-editor-overlay").addEventListener("click", (e) => {
    if (e.target === $("avatar-editor-overlay")) {
      closeAvatarEditor();
    }
  });
  document.addEventListener("keydown", (e) => {
    const editorOverlay = $("avatar-editor-overlay");
    if (
      e.key === "Escape" &&
      editorOverlay &&
      !editorOverlay.classList.contains("hidden")
    ) {
      e.preventDefault();
      closeAvatarEditor();
    }
  });

  // Re-attach collapsibles, TOC, click interception, and height observer on srcdoc load
  $("article-frame").addEventListener("load", () => {
    const frame = $("article-frame");
    const doc = frame.contentDocument;
    if (!doc) return;
    iframeReady = true;
    initializeLoadedArticle(doc, frame);
  });

  // Wake server on landing load; show banner if cold start takes > 2s
  (async () => {
    const wakeBanner = $("server-wake-banner");
    const wakeTimer = setTimeout(() => {
      if (wakeBanner) wakeBanner.classList.remove("hidden");
    }, 2000);
    try {
      await fetch("/health", { cache: "no-store" });
    } catch {
      // Ignore transient network errors during wake-up probe
    } finally {
      clearTimeout(wakeTimer);
      if (wakeBanner) wakeBanner.classList.add("hidden");
    }
  })();

  window.__WikiRaceDOM = {
    buildArticleSrcdoc,
    initCollapsibles,
    extractTocEntries,
    buildToc,
    syncIframeHeight,
  };

  function getInitialTheme() {
    try {
      const saved = localStorage.getItem(THEME_STORAGE_KEY);
      if (saved === "dark" || saved === "light") {
        return saved;
      }
    } catch {
      // Ignore storage failures in restricted contexts
    }
    return "light";
  }

  function getCurrentTheme() {
    return document.documentElement.dataset.theme === "dark" ? "dark" : "light";
  }

  function applyTheme(theme, persist = false) {
    const normalized = theme === "dark" ? "dark" : "light";
    document.documentElement.dataset.theme = normalized;
    const isDark = normalized === "dark";
    document.querySelectorAll("[data-theme-toggle]").forEach((btn) => {
      btn.setAttribute("aria-pressed", String(isDark));
      btn.setAttribute(
        "aria-label",
        isDark ? "Switch to white theme" : "Switch to dark theme"
      );
      btn.textContent = isDark ? "White theme" : "Dark theme";
    });
    const frame = $("article-frame");
    if (frame && frame.contentDocument && frame.contentDocument.documentElement) {
      frame.contentDocument.documentElement.dataset.theme = normalized;
    }
    if (persist) {
      try {
        localStorage.setItem(THEME_STORAGE_KEY, normalized);
      } catch {
        // Ignore storage write errors
      }
    }
  }

  document.querySelectorAll("[data-theme-toggle]").forEach((btn) => {
    btn.addEventListener("click", () => {
      applyTheme(getCurrentTheme() === "dark" ? "light" : "dark", true);
    });
  });

  // Bootstrapping from localStorage & ?room= query parameter
  applyTheme(getInitialTheme(), false);
  state.myAvatar = loadSavedAvatar();
  renderAvatarPreviews();
  const savedUsername = localStorage.getItem(USERNAME_STORAGE_KEY);
  if (savedUsername) {
    $("input-username").value = savedUsername;
  }
  const urlParams = new URLSearchParams(window.location.search);
  const prefillRoom = urlParams.get("room");
  if (prefillRoom) {
    $("input-room-code").value = prefillRoom.trim().toUpperCase().slice(0, 6);
  }
})();

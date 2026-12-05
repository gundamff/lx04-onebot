(() => {
  "use strict";

  const AORA_STATE_CONFIG = {
    idle: {
      aoraState: "idle",
      emphasis: false,
      antics: true,
      hint: "idle · 自然呼吸眨眼 + 闲置互动",
    },
    listening: {
      aoraState: "listening",
      emphasis: true,
      antics: false,
      hint: "listening · 专注倾听 + 放大聚睛 + 拾音光晕",
    },
    thinking: {
      aoraState: "thinking",
      emphasis: false,
      antics: false,
      hint: "thinking · 上望思考 + 思维点阵特效",
    },
    speaking: {
      aoraState: "dictating",
      emphasis: false,
      antics: false,
      hint: "dictating · 动态张嘴说话 + 声波特效",
    },
    error: {
      aoraState: "confused",
      emphasis: false,
      antics: false,
      hint: "confused · 异常状态提示",
    },
  };

  const DEFAULT_AORA_CATALOG = {
    characters: [
      { id: "dot", name_zh: "球球", name_en: "Dot", note: "经典圆球" },
      { id: "mochi", name_zh: "糯糯", name_en: "Mochi", note: "软糯团子" },
      { id: "beep", name_zh: "哔哔", name_en: "Beep", note: "桌面小机器人" },
      { id: "nimbo", name_zh: "云宝", name_en: "Nimbo", note: "云朵伙伴" },
      { id: "twinkle", name_zh: "亮亮", name_en: "Twinkle", note: "小星星" },
      { id: "miso", name_zh: "喵喵", name_en: "Miso", note: "橘猫" },
    ],
    styles: {
      vector: ["solid", "neon", "glass", "soft", "outline", "sticker", "paper", "riso"],
      pixel: ["crisp", "dot", "block"],
      kaomoji: ["plain", "bubble"],
      ascii: ["classic"],
    },
    colors: [{ id: "", label: "跟随角色默认" }],
    faces: [{ id: "", label: "跟随角色默认" }],
  };

  const state = {
    settingsPayload: null,
    aoraCatalog: DEFAULT_AORA_CATALOG,
    orbState: "idle",
    activeAora: {
      theme: "dot-classic",
      character: "dot",
      style_id: "vector",
      variant: "solid",
      color: "",
      face: "",
    },
    packsById: {},
    clearFlags: {
      accessToken: false,
      rtApiKey: false,
      pin: false,
    },
    speakingIdleTimer: null,
    happyTapTimer: null,
    orbIdleFocusTimer: null,
    stageFocusFlashTimer: null,
    activeTab: "orb",
    activeSettingsSection: "all",
    appearancePreset: "rounded",
    currentSlide: 0,
    statusSwiper: null,
    carouselIntervalMs: 12000,
    quotasCache: [],
    selectedQuotaIndex: null,
    quotaCharts: [],
    compareChart: null,
  };

  const APPEARANCE_LABELS = {
    rounded: "外观：圆角卡片",
    flat: "外观：极简扁平",
    seamless: "外观：无界沉浸",
  };

  const STATUS_SLIDE_META = [
    { title: "额度总览", hint: "点按卡片展开详情" },
    { title: "编码与助手", hint: "本地遥测与对比" },
    { title: "插件与实机", hint: "SP5.5 实机清单" },
  ];

  const $ = (id) => document.getElementById(id);

  function refreshIcons() {
    if (window.lucide && typeof window.lucide.createIcons === "function") {
      window.lucide.createIcons();
    }
  }

  function isDeviceShellMode() {
    try {
      if (document.body && document.body.classList.contains("device-shell")) return true;
      if (document.documentElement && document.documentElement.classList.contains("kiosk-mode")) return true;
      var search = (window.location && window.location.search) || "";
      if (/(?:[?&])(device|kiosk)=(1|true)(?:&|$)/i.test(search)) return true;
      if (/Lx04Kiosk/i.test((navigator && navigator.userAgent) || "")) return true;
      var b = window.Lx04KioskShell || window.Lx04Shell || window.lx04Shell || window.LaoAiShell || null;
      if (b && typeof b.isKioskShell === "function" && b.isKioskShell()) return true;
    } catch (_) {}
    return false;
  }

  function wantsFullAoraInDeviceShell() {
    try {
      var search = (window.location && window.location.search) || "";
      return /(?:[?&])orb=aora(?:&|$)/i.test(search);
    } catch (_) {
      return false;
    }
  }

  function usingDeviceMonoOrb() {
    return isDeviceShellMode() && !wantsFullAoraInDeviceShell();
  }

  function usingFallbackOrb() {
    return !!(window.LX04Compat && window.LX04Compat.useFallbackOrb);
  }

  function usingMainMonoOrb() {
    return usingFallbackOrb() || usingDeviceMonoOrb();
  }

  function syncMainOrbRenderer() {
    var deviceMono = usingDeviceMonoOrb();
    var forceAora = isDeviceShellMode() && wantsFullAoraInDeviceShell();
    if (document.documentElement) {
      document.documentElement.classList.toggle("device-mono-orb", deviceMono);
      document.documentElement.classList.toggle("force-aora-orb", forceAora);
    }
    if (document.body) {
      document.body.classList.toggle("device-mono-orb", deviceMono);
      document.body.classList.toggle("force-aora-orb", forceAora);
    }
    if (usingMainMonoOrb()) {
      var mainFallback = $("aoraFallbackMain");
      var mainAora = $("aoraAvatar");
      if (mainFallback) {
        mainFallback.classList.remove("hidden");
        mainFallback.removeAttribute("hidden");
        mainFallback.setAttribute("aria-hidden", "false");
      }
      if (mainAora) {
        mainAora.setAttribute("hidden", "");
        mainAora.style.display = "none";
      }
    }
  }

  function whenAoraReady(cb) {
    if (usingFallbackOrb()) return;
    if (!window.customElements) return;
    if (customElements.get("aora-bot")) {
      cb();
    } else {
      customElements.whenDefined("aora-bot").then(cb).catch(function () {});
    }
  }

  function toggleAttr(el, name, on) {
    if (!el) return;
    if (typeof el.toggleAttribute === "function") {
      el.toggleAttribute(name, !!on);
      return;
    }
    if (on) el.setAttribute(name, "");
    else el.removeAttribute(name);
  }

  function readFileAsText(file) {
    if (file && typeof file.text === "function") {
      return file.text();
    }
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onload = function () {
        resolve(String(reader.result || ""));
      };
      reader.onerror = function () {
        reject(reader.error || new Error("FileReader failed"));
      };
      reader.readAsText(file);
    });
  }

  async function apiJson(url, options) {
    options = options || {};
    var headers = { "Content-Type": "application/json" };
    var extraHeaders = options.headers || {};
    Object.keys(extraHeaders).forEach(function (key) {
      headers[key] = extraHeaders[key];
    });
    var fetchOpts = {};
    Object.keys(options).forEach(function (key) {
      if (key !== "headers") fetchOpts[key] = options[key];
    });
    fetchOpts.headers = headers;
    const resp = await fetch(url, fetchOpts);
    const data = await resp.json().catch(function () {
      return {};
    });
    if (!resp.ok) {
      throw new Error(data.error || `HTTP ${resp.status}`);
    }
    return data;
  }

  function coalesce(value, fallback) {
    return value === undefined || value === null ? fallback : value;
  }

  function escapeHtml(str) {
    return String(coalesce(str, ""))
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // ==================== Navigation & Viewport ====================
  function focusOrbStage(flash) {
    if (state.activeTab !== "orb") return;
    var activeEl = document.activeElement;
    var controlsPanel = document.querySelector(".orb-controls-panel");
    if (activeEl && controlsPanel && controlsPanel.contains(activeEl) && typeof activeEl.blur === "function") {
      try {
        activeEl.blur();
      } catch (_) {}
    }
    try {
      window.scrollTo(0, 0);
    } catch (_) {}
    var shell = $("screenShell");
    if (flash && shell) {
      shell.classList.add("stage-focused");
      clearTimeout(state.stageFocusFlashTimer);
      state.stageFocusFlashTimer = setTimeout(function () {
        shell.classList.remove("stage-focused");
      }, 900);
    }
  }

  function scheduleOrbIdleFocus() {
    clearTimeout(state.orbIdleFocusTimer);
    if (state.activeTab !== "orb") return;
    state.orbIdleFocusTimer = setTimeout(function () {
      if (state.activeTab !== "orb" || state.orbState !== "idle") return;
      var chatInput = $("chatInput");
      if (chatInput && String(chatInput.value || "").trim().length > 0) return;
      var scrollTop = window.pageYOffset || document.documentElement.scrollTop || 0;
      var activeEl = document.activeElement;
      var controlsPanel = document.querySelector(".orb-controls-panel");
      var focusInControls = !!(activeEl && controlsPanel && controlsPanel.contains(activeEl));
      if (scrollTop > 20 || focusInControls) {
        focusOrbStage(true);
      }
    }, 18000);
  }

  function switchTab(tabName) {
    state.activeTab = tabName;
    document.querySelectorAll(".nav-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.tab === tabName);
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => {
      panel.classList.toggle("active", panel.id === `tab-${tabName}`);
    });
    const targetPath = tabName === "orb" ? "/orb" : tabName === "settings" ? "/settings" : "/status";
    if (window.location.pathname !== targetPath) {
      window.history.replaceState({}, "", targetPath);
    }
    if (tabName === "status") {
      clearTimeout(state.orbIdleFocusTimer);
      loadStatusDashboard();
      requestAnimationFrame(() => {
        if (state.statusSwiper) state.statusSwiper.update();
        resizeStatusCharts();
      });
    } else if (tabName === "settings") {
      clearTimeout(state.orbIdleFocusTimer);
      loadLogs();
      syncSettingsAoraPreview();
      syncSettingsSectionSummaries();
    } else if (tabName === "orb") {
      syncAoraViewportSize();
      focusOrbStage(false);
      scheduleOrbIdleFocus();
    }
  }

  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  function syncAoraViewportSize() {
    const isSmall = $("appContainer").classList.contains("lx04-viewport");
    const avatar = $("aoraAvatar");
    if (avatar) {
      const vh = window.innerHeight || 600;
      let sz = "192";
      if (vh <= 340) sz = "108";
      else if (vh <= 460 || isSmall) sz = "156";
      avatar.setAttribute("size", sz);
    }
  }

  window.addEventListener("resize", syncAoraViewportSize);

  $("toggleViewportBtn").addEventListener("click", () => {
    const cont = $("appContainer");
    const isSmall = cont.classList.toggle("lx04-viewport");
    $("toggleViewportLabel").textContent = isSmall ? "恢复桌面视图" : "4 寸屏预览 (800×480)";
    syncAoraViewportSize();
    requestAnimationFrame(() => {
      if (state.statusSwiper) state.statusSwiper.update();
      resizeStatusCharts();
    });
  });

  // ==================== Aora Bot Rendering & State Machine ====================
  function applyAoraAttributes(el, opts) {
    if (!el || !opts) return;
    el.setAttribute("character", opts.character || "dot");
    el.setAttribute("style-id", opts.style_id || "vector");
    el.setAttribute("variant", opts.variant || "solid");
    if (opts.color) el.setAttribute("color", opts.color);
    else el.removeAttribute("color");
    if (opts.face) el.setAttribute("face", opts.face);
    else el.removeAttribute("face");
  }

  function getCharacterDisplayName(charId) {
    const found = (state.aoraCatalog.characters || []).find((c) => c.id === charId);
    return found ? `${found.name_zh} · ${found.id}` : charId || "dot";
  }

  function renderOrbView(orbStateName, subtitleText, { triggerBounce = false } = {}) {
    const prevState = state.orbState;
    const normalizedState = AORA_STATE_CONFIG[orbStateName] ? orbStateName : "idle";
    state.orbState = normalizedState;

    const s = state.settingsPayload ? state.settingsPayload.settings : null;
    const disp = s
      ? s.display
      : {
          theme: "dot-classic",
          aora_character: "dot",
          aora_style: "vector",
          aora_variant: "solid",
          aora_color: "",
          aora_face: "",
          show_subtitles: true,
          subtitle_font_size: 20,
          idle_mode: "orb",
          brightness: 80,
          idle_label: "待机中",
          listening_label: "聆听中…",
          thinking_label: "思考中…",
          speaking_label: "播报中",
        };

    const pack =
      state.packsById[state.activeAora.theme] ||
      state.packsById[disp.theme] ||
      Object.values(state.packsById)[0];

    const charOpts = {
      character: state.activeAora.character || disp.aora_character || (pack && pack.character) || "dot",
      style_id: state.activeAora.style_id || disp.aora_style || (pack && pack.style_id) || "vector",
      variant: state.activeAora.variant || disp.aora_variant || (pack && pack.variant) || "solid",
      color: state.activeAora.color !== undefined ? state.activeAora.color : disp.aora_color || "",
      face: state.activeAora.face !== undefined ? state.activeAora.face : disp.aora_face || "",
    };

    const root = document.documentElement.style;
    root.setProperty("--orb-bg", (pack && pack.background) || "#070b14");

    const accentByState = {
      idle: (pack && pack.glow) || "#e2d4b7",
      listening: (pack && pack.accent_listening) || "#34d399",
      thinking: (pack && pack.accent_thinking) || "#a78bfa",
      speaking: (pack && pack.accent_speaking) || "#fbbf24",
      error: "#f87171",
    };
    const activeAccent = accentByState[normalizedState] || "#38bdf8";
    root.setProperty("--orb-accent", activeAccent);
    root.setProperty("--orb-glow", activeAccent);
    root.setProperty("--screen-brightness", String(Math.max(0.25, (coalesce(disp.brightness, 80)) / 100)));
    root.setProperty("--subtitle-size", `${coalesce(disp.subtitle_font_size, 20)}px`);

    const stage = $("orbStage");
    stage.className = `orb-stage state-${normalizedState}`;

    const labels = {
      idle: disp.idle_label || "待机中",
      listening: disp.listening_label || "聆听中…",
      thinking: disp.thinking_label || "思考中…",
      speaking: disp.speaking_label || "播报中",
      error: "异常",
    };
    $("screenStateBadge").textContent = labels[normalizedState] || normalizedState;
    $("screenCharacterBadge").textContent = `${getCharacterDisplayName(charOpts.character)} (${charOpts.variant})`;

    // Sync state preview buttons highlight
    document.querySelectorAll(".state-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.state === normalizedState);
    });

    const showClock = normalizedState === "idle" && disp.idle_mode === "clock";
    const showOff = normalizedState === "idle" && disp.idle_mode === "screen_off";
    $("idleClockView").classList.toggle("hidden", !showClock);
    $("idleOffView").classList.toggle("hidden", !showOff);
    $("orbVisualWrap").classList.toggle("hidden", showClock || showOff);
    $("aoraStateHint").classList.toggle("hidden", showClock || showOff);

    var monoCaptionEl = $("orbMonoCaption");
    if (monoCaptionEl) {
      monoCaptionEl.classList.toggle("hidden", showClock || showOff);
      monoCaptionEl.classList.remove("state-idle", "state-listening", "state-thinking", "state-speaking", "state-error");
      monoCaptionEl.classList.add("state-" + normalizedState);
    }
    var monoStatusEl = $("orbMonoStatus");
    if (monoStatusEl) {
      var monoLabels = {
        idle: disp.idle_label && disp.idle_label !== "待机中" ? disp.idle_label : "我在",
        listening: disp.listening_label || "聆听中…",
        thinking: disp.thinking_label || "思考中…",
        speaking: disp.speaking_label || "播报中",
        error: "连接异常",
      };
      monoStatusEl.textContent = monoLabels[normalizedState] || "我在";
    }

    const subEl = $("orbSubtitle");
    if (typeof subtitleText === "string") {
      subEl.textContent = subtitleText;
    }
    subEl.classList.toggle("hidden", !disp.show_subtitles || showOff);

    syncMainOrbRenderer();

    // Apply monochrome big orb (device-shell default / WV61 fallback) or full Aora Bot
    const cfg = AORA_STATE_CONFIG[normalizedState];
    if (usingMainMonoOrb()) {
      $("aoraStateHintText").textContent = usingDeviceMonoOrb()
        ? `黑白表情球 · ${normalizedState}`
        : `黑白表情球（兼容模式） · ${normalizedState}`;
      if (window.LX04Compat && typeof window.LX04Compat.setFallbackOrbState === "function") {
        window.LX04Compat.setFallbackOrbState(normalizedState);
      } else {
        var fbMain = $("aoraFallbackMain");
        if (fbMain) {
          fbMain.classList.remove("state-idle", "state-listening", "state-thinking", "state-speaking", "state-error");
          fbMain.classList.add("state-" + normalizedState);
        }
      }
    } else {
      $("aoraStateHintText").textContent = `Aora 状态：${cfg.hint}`;
    }

    const avatar = $("aoraAvatar");
    if (avatar && !usingMainMonoOrb()) {
      applyAoraAttributes(avatar, charOpts);
      avatar.setAttribute("state", cfg.aoraState);
      toggleAttr(avatar, "emphasis", !!cfg.emphasis);
      toggleAttr(avatar, "antics", !!cfg.antics);
      syncAoraViewportSize();

      whenAoraReady(() => {
        if (avatar.controller) {
          avatar.controller.update({ hud: null });
        }
      });

      const enteredNew = prevState !== normalizedState || triggerBounce;
      if (enteredNew && (normalizedState === "listening" || normalizedState === "speaking")) {
        whenAoraReady(() => {
          if (typeof avatar.bounce === "function") {
            avatar.bounce(normalizedState === "speaking" ? 0.55 : 0.45);
          }
        });
      }
    }

    // Keep Status slide companion synced with the chosen character/style
    const companion = $("statusCompanionBot");
    if (companion && !usingFallbackOrb()) {
      applyAoraAttributes(companion, charOpts);
    }
  }

  function renderQuickPresetChips() {
    const container = $("quickPresetChips");
    if (!container) return;
    container.innerHTML = "";
    Object.values(state.packsById).forEach((pack) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chip";
      btn.classList.toggle("active", state.activeAora.theme === pack.id);
      btn.textContent = pack.name.split("(")[0].trim();
      btn.title = `${pack.character || "dot"} · ${pack.style_id || "vector"}/${pack.variant || "solid"}`;
      btn.addEventListener("click", () => {
        applyPresetSelection(pack.id, true);
      });
      container.appendChild(btn);
    });
  }

  function applyPresetSelection(packId, triggerHop = false) {
    const pack = state.packsById[packId];
    if (!pack) return;
    state.activeAora = {
      theme: pack.id,
      character: pack.character || "dot",
      style_id: pack.style_id || "vector",
      variant: pack.variant || "solid",
      color: pack.color || "",
      face: pack.face || "",
    };

    // Keep settings form dropdowns in sync
    if ($("dispTheme")) $("dispTheme").value = pack.id;
    if ($("dispAoraCharacter")) $("dispAoraCharacter").value = state.activeAora.character;
    if ($("dispAoraStyle")) {
      $("dispAoraStyle").value = state.activeAora.style_id;
      populateVariantOptions(state.activeAora.style_id, state.activeAora.variant);
    }
    if ($("dispAoraColor")) $("dispAoraColor").value = state.activeAora.color;
    if ($("dispAoraFace")) $("dispAoraFace").value = state.activeAora.face;

    renderQuickPresetChips();
    syncSettingsAoraPreview();
    renderOrbView(state.orbState, undefined, { triggerBounce: triggerHop });

    if (triggerHop) {
      whenAoraReady(() => {
        const av = $("aoraAvatar");
        if (av && typeof av.bounce === "function") av.bounce(0.5);
      });
    }
  }

  // Interactive tap on Aora Bot avatar + CSS fallback orb
  $("aoraAvatar").addEventListener("click", () => {
    const av = $("aoraAvatar");
    whenAoraReady(() => {
      if (typeof av.bounce === "function") av.bounce(0.6);
      if (state.orbState === "idle") {
        av.setAttribute("state", "happy");
        clearTimeout(state.happyTapTimer);
        state.happyTapTimer = setTimeout(() => {
          if (state.orbState === "idle") av.setAttribute("state", "idle");
        }, 1500);
      }
    });
  });

  const fallbackMainEl = $("aoraFallbackMain");
  if (fallbackMainEl) {
    fallbackMainEl.addEventListener("click", () => {
      fallbackMainEl.classList.remove("is-tapped");
      void fallbackMainEl.offsetWidth;
      fallbackMainEl.classList.add("is-tapped");
      setTimeout(() => {
        fallbackMainEl.classList.remove("is-tapped");
      }, 450);
    });
  }

  $("orbStage").addEventListener("mousemove", (e) => {
    const av = $("aoraAvatar");
    if (!av || !av.controller) return;
    if (state.orbState === "idle" || state.orbState === "listening") {
      av.controller.update({ followTarget: { x: e.clientX, y: e.clientY } });
    }
  });

  $("orbStage").addEventListener("mouseleave", () => {
    const av = $("aoraAvatar");
    if (av && av.controller) {
      av.controller.update({ followTarget: null });
    }
  });

  // Live Clock (both /orb idle clock and /status HUD clock)
  function tickClock() {
    const now = new Date();
    const hh = String(now.getHours()).padStart(2, "0");
    const mm = String(now.getMinutes()).padStart(2, "0");
    const ss = String(now.getSeconds()).padStart(2, "0");
    const yyyy = now.getFullYear();
    const mon = String(now.getMonth() + 1).padStart(2, "0");
    const dd = String(now.getDate()).padStart(2, "0");

    if ($("clockTime")) $("clockTime").textContent = `${hh}:${mm}`;
    if ($("clockDate")) $("clockDate").textContent = `${yyyy}-${mon}-${dd}`;
    if ($("hudClockTime")) $("hudClockTime").textContent = `${hh}:${mm}:${ss}`;
    if ($("hudClockDate")) $("hudClockDate").textContent = `${mon}-${dd}`;
  }
  setInterval(tickClock, 1000);
  tickClock();

  $("idleOffView").addEventListener("click", () => {
    renderOrbView("listening", "已轻点亮屏 · 聆听中…", { triggerBounce: true });
  });

  // Interactive tap on hero stage state pill cycles preview states without leaving the orb stage
  function triggerOrbPreviewState(target) {
    clearTimeout(state.speakingIdleTimer);
    var defaultSubs = {
      idle: "待机中 · 说出「小爱同学」或下方输入文本",
      listening: "正在聆听你的提问…",
      thinking: "正在通过标准 OneBot 等待机器人回复…",
      speaking: "正在通过本地 TTS 播报回复内容…",
    };
    renderOrbView(target, defaultSubs[target], { triggerBounce: true });
    if (target === "idle") {
      scheduleOrbIdleFocus();
    }
    apiJson("/api/orb/state", {
      method: "POST",
      body: JSON.stringify({ state: target, subtitle: defaultSubs[target] }),
    }).catch(function () {});
  }

  const screenStateBadgeEl = $("screenStateBadge");
  if (screenStateBadgeEl) {
    var cycleOrder = ["idle", "listening", "thinking", "speaking"];
    var onCycleStateBadge = function () {
      var idx = cycleOrder.indexOf(state.orbState);
      var next = cycleOrder[(idx + 1) % cycleOrder.length];
      triggerOrbPreviewState(next);
    };
    screenStateBadgeEl.addEventListener("click", onCycleStateBadge);
    screenStateBadgeEl.addEventListener("keydown", function (e) {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        onCycleStateBadge();
      }
    });
  }

  const focusOrbStageBtnEl = $("focusOrbStageBtn");
  if (focusOrbStageBtnEl) {
    focusOrbStageBtnEl.addEventListener("click", function () {
      focusOrbStage(true);
    });
  }

  ["scroll", "touchstart", "click", "keydown"].forEach(function (evtName) {
    window.addEventListener(
      evtName,
      function () {
        if (state.activeTab === "orb") {
          scheduleOrbIdleFocus();
        }
      },
      { passive: true }
    );
  });

  document.querySelectorAll(".state-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      triggerOrbPreviewState(btn.dataset.state);
    });
  });

  // ==================== Live Text -> OneBot -> TTS ====================
  function renderHistory(history) {
    const list = $("turnHistoryList");
    if (!history || !history.length) {
      list.innerHTML = '<li class="muted">暂无记录，请在上方发送一条测试消息。</li>';
      return;
    }
    list.innerHTML = "";
    history.forEach((item) => {
      const li = document.createElement("li");
      li.innerHTML = `
        <div><strong>问：</strong>${escapeHtml(item.user_text)}</div>
        <div><strong>答：</strong>${escapeHtml(item.reply_text)}</div>
        <div class="muted">${escapeHtml(item.time || "")} · OneBot=${escapeHtml(item.reply_source || "")} · TTS=${escapeHtml(item.tts_provider || "-")}</div>
      `;
      list.appendChild(li);
    });
  }

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  // Tie <audio> playback directly to speaking animation so replaying also animates Aora Bot
  const turnAudioEl = $("turnAudioPlayer");
  if (turnAudioEl) {
    turnAudioEl.addEventListener("play", () => {
      clearTimeout(state.speakingIdleTimer);
      const replyText = ($("lastTurnReply") && $("lastTurnReply").textContent) || undefined;
      renderOrbView("speaking", replyText);
    });
    turnAudioEl.addEventListener("ended", () => {
      const replyText = ($("lastTurnReply") && $("lastTurnReply").textContent) || undefined;
      renderOrbView("idle", replyText);
      scheduleOrbIdleFocus();
    });
    turnAudioEl.addEventListener("pause", () => {
      if (!turnAudioEl.ended && state.orbState === "speaking") {
        renderOrbView("idle");
        scheduleOrbIdleFocus();
      }
    });
  }

  async function submitChat(text, simulateLost = false) {
    const cleaned = (text || "").trim();
    if (!cleaned) return;
    clearTimeout(state.speakingIdleTimer);
    $("sendChatBtn").disabled = true;

    if ((window.innerHeight || 600) <= 480) {
      focusOrbStage(false);
    }

    // 1. Listening phase (visibly show listening expression + voice ring)
    renderOrbView("listening", `识别文本：${cleaned}`, { triggerBounce: true });
    const playHost = $("hostSpeakerCheck").checked;

    const reqPromise = apiJson("/api/chat", {
      method: "POST",
      body: JSON.stringify({
        text: cleaned,
        simulate_arbitration_lost: simulateLost,
        play_on_host_speaker: playHost,
      }),
    });

    await sleep(420);

    // 2. Thinking phase (visibly show thinking dots FX + syncing HUD ring)
    renderOrbView("thinking", `正在经 OneBot 发送：${cleaned}`);
    const thinkStart = Date.now();

    try {
      const res = await reqPromise;
      const elapsed = Date.now() - thinkStart;
      if (elapsed < 460) {
        await sleep(460 - elapsed);
      }

      const box = $("lastTurnBox");
      box.classList.remove("hidden");
      $("lastTurnMeta").textContent =
        `模式=${res.conversation_mode} | 来源=${res.reply_source} | TTS=${res.tts_provider || "未播报"}` +
        (res.tts_detail ? ` | ${res.tts_detail}` : "");
      $("lastTurnReply").textContent = res.reply_text;

      const audioEl = $("turnAudioPlayer");
      if (res.audio_url) {
        audioEl.src = `${res.audio_url}?t=${Date.now()}`;
        audioEl.classList.remove("hidden");
        // 3. Speaking phase (dictating talking mouth + sound waves + voice HUD ring)
        renderOrbView("speaking", res.reply_text, { triggerBounce: true });
        if (!playHost) {
          audioEl.play().catch(() => {
            const estMs = Math.min(7000, Math.max(2600, (res.reply_text || "").length * 160));
            state.speakingIdleTimer = setTimeout(() => {
              renderOrbView("idle", res.reply_text);
              scheduleOrbIdleFocus();
            }, estMs);
          });
        } else {
          const estMs = Math.min(7000, Math.max(2600, (res.reply_text || "").length * 165));
          state.speakingIdleTimer = setTimeout(() => {
            renderOrbView("idle", res.reply_text);
            scheduleOrbIdleFocus();
          }, estMs);
        }
      } else {
        audioEl.classList.add("hidden");
        renderOrbView("idle", res.reply_text);
        scheduleOrbIdleFocus();
      }

      const orbSnap = await apiJson("/api/orb");
      renderHistory(orbSnap.history);
    } catch (err) {
      renderOrbView("error", `请求失败：${err.message}`);
      $("lastTurnBox").classList.remove("hidden");
      $("lastTurnMeta").textContent = "联调出错";
      $("lastTurnReply").textContent = err.message;
    } finally {
      $("sendChatBtn").disabled = false;
    }
  }

  $("chatForm").addEventListener("submit", (e) => {
    e.preventDefault();
    submitChat($("chatInput").value, false);
  });

  $("simLostBtn").addEventListener("click", () => {
    const text = $("chatInput").value.trim() || "客厅另一台音箱听到了这句话";
    submitChat(text, true);
  });

  document.querySelectorAll(".chip[data-text]").forEach((chip) => {
    chip.addEventListener("click", () => {
      $("chatInput").value = chip.dataset.text;
      submitChat(chip.dataset.text, false);
    });
  });

  // ==================== Basic Settings, PhoneBox IA & Appearance Presets ====================
  function applyAppearanceUI(preset, persist) {
    var next = preset || "rounded";
    if (window.LX04Compat && typeof window.LX04Compat.applyAppearancePreset === "function") {
      next = window.LX04Compat.applyAppearancePreset(next, !!persist);
    } else {
      var presets = ["rounded", "flat", "seamless"];
      if (presets.indexOf(next) === -1) next = "rounded";
      for (var i = 0; i < presets.length; i++) {
        document.documentElement.classList.remove("appearance-" + presets[i]);
        if (document.body) document.body.classList.remove("appearance-" + presets[i]);
      }
      document.documentElement.classList.add("appearance-" + next);
      if (document.body) document.body.classList.add("appearance-" + next);
      if (persist) {
        try {
          if (window.localStorage) window.localStorage.setItem("lx04_appearance_preset", next);
        } catch (_) {}
      }
    }
    state.appearancePreset = next;

    var btns = document.querySelectorAll("#appearancePresetGroup .appearance-btn");
    for (var b = 0; b < btns.length; b++) {
      var isMatch = btns[b].getAttribute("data-appearance") === next;
      btns[b].classList.toggle("active", isMatch);
      btns[b].setAttribute("aria-pressed", isMatch ? "true" : "false");
    }
    var summary = $("settingsAppearanceSummary");
    if (summary) {
      summary.textContent = APPEARANCE_LABELS[next] || APPEARANCE_LABELS.rounded;
    }
  }

  function setSettingsSection(sectionKey) {
    var key = sectionKey || "all";
    var form = $("settingsForm");
    if (!form) return;
    if (key !== "all" && state.activeSettingsSection === key) {
      key = "all";
    }
    state.activeSettingsSection = key;

    var pills = document.querySelectorAll("#settingsSectionBar .section-pill");
    for (var i = 0; i < pills.length; i++) {
      var isMatch = pills[i].getAttribute("data-settings-section") === key;
      pills[i].classList.toggle("active", isMatch);
      pills[i].setAttribute("aria-selected", isMatch ? "true" : "false");
    }

    var cards = form.querySelectorAll(".settings-section-card");
    if (key === "all") {
      form.classList.remove("section-filtered");
      for (var c = 0; c < cards.length; c++) {
        cards[c].classList.remove("is-section-visible");
      }
    } else {
      form.classList.add("section-filtered");
      for (var j = 0; j < cards.length; j++) {
        var visible = cards[j].getAttribute("data-section") === key;
        cards[j].classList.toggle("is-section-visible", visible);
      }
      if ((window.innerHeight || 600) <= 480) {
        try {
          window.scrollTo(0, 0);
        } catch (_) {}
      }
    }
  }

  function syncSettingsSectionSummaries() {
    var checked = document.querySelector('input[name="conversation_mode"]:checked');
    var mode = checked ? checked.value : "onebot";
    var modeMap = {
      stock_xiaoai: "模式 1 · 原版小爱",
      onebot: "模式 2 · OneBot",
      realtime_voice: "模式 3 · 实时语音",
    };
    if ($("settingsModeSummary")) {
      $("settingsModeSummary").textContent = modeMap[mode] || mode;
    }
    if ($("settingsConnSummary") && $("obMode")) {
      $("settingsConnSummary").textContent = $("obMode").value || "local_echo_ws";
    }
    if ($("settingsTtsSummary") && $("ttsProvider")) {
      $("settingsTtsSummary").textContent = $("ttsProvider").value || "auto";
    }
    if ($("settingsAppearanceSummary")) {
      $("settingsAppearanceSummary").textContent =
        APPEARANCE_LABELS[state.appearancePreset] || APPEARANCE_LABELS.rounded;
    }
  }

  (function bindSettingsIaControls() {
    var sectionPills = document.querySelectorAll("#settingsSectionBar .section-pill");
    for (var i = 0; i < sectionPills.length; i++) {
      (function (pill) {
        pill.addEventListener("click", function () {
          setSettingsSection(pill.getAttribute("data-settings-section"));
        });
      })(sectionPills[i]);
    }

    var appearBtns = document.querySelectorAll("#appearancePresetGroup .appearance-btn");
    for (var j = 0; j < appearBtns.length; j++) {
      (function (btn) {
        btn.addEventListener("click", function () {
          applyAppearanceUI(btn.getAttribute("data-appearance"), true);
        });
      })(appearBtns[j]);
    }

    if ($("obMode")) {
      $("obMode").addEventListener("change", syncSettingsSectionSummaries);
    }
    if ($("ttsProvider")) {
      $("ttsProvider").addEventListener("change", syncSettingsSectionSummaries);
    }
  })();

  function updateRealtimePanelVisibility() {
    const checked = document.querySelector('input[name="conversation_mode"]:checked');
    const mode = checked ? checked.value : "onebot";
    $("realtimeSettingsBox").classList.toggle("hidden", mode !== "realtime_voice");
    if (window.LX04Compat && typeof window.LX04Compat.markModeCardChecked === "function") {
      window.LX04Compat.markModeCardChecked();
    }
    syncSettingsSectionSummaries();
  }

  document.querySelectorAll('input[name="conversation_mode"]').forEach((radio) => {
    radio.addEventListener("change", () => {
      updateRealtimePanelVisibility();
      if (window.LX04Compat && typeof window.LX04Compat.markModeCardChecked === "function") {
        window.LX04Compat.markModeCardChecked();
      }
    });
  });

  function populateVariantOptions(styleId, selectedVariant) {
    const variantSel = $("dispAoraVariant");
    if (!variantSel) return;
    const stylesMap = state.aoraCatalog.styles || DEFAULT_AORA_CATALOG.styles;
    const variants = stylesMap[styleId] || stylesMap.vector || ["solid"];
    variantSel.innerHTML = "";
    variants.forEach((v) => {
      const opt = document.createElement("option");
      opt.value = v;
      opt.textContent = v;
      variantSel.appendChild(opt);
    });
    variantSel.value = variants.includes(selectedVariant) ? selectedVariant : variants[0];
  }

  function populateAoraCatalogControls() {
    const cat = state.aoraCatalog || DEFAULT_AORA_CATALOG;

    const charSel = $("dispAoraCharacter");
    if (charSel) {
      charSel.innerHTML = "";
      (cat.characters || []).forEach((c) => {
        const opt = document.createElement("option");
        opt.value = c.id;
        opt.textContent = `${c.name_zh} (${c.id}) · ${c.note || c.name_en}`;
        charSel.appendChild(opt);
      });
    }

    const colorSel = $("dispAoraColor");
    if (colorSel) {
      colorSel.innerHTML = "";
      (cat.colors || DEFAULT_AORA_CATALOG.colors).forEach((c) => {
        const opt = document.createElement("option");
        opt.value = c.id;
        opt.textContent = c.label;
        colorSel.appendChild(opt);
      });
    }

    const faceSel = $("dispAoraFace");
    if (faceSel) {
      faceSel.innerHTML = "";
      (cat.faces || DEFAULT_AORA_CATALOG.faces).forEach((f) => {
        const opt = document.createElement("option");
        opt.value = f.id;
        opt.textContent = f.label;
        faceSel.appendChild(opt);
      });
    }
  }

  function syncSettingsAoraPreview() {
    const preview = $("settingsAoraPreview");
    if (!preview) return;
    const opts = {
      character: ($("dispAoraCharacter") && $("dispAoraCharacter").value) || state.activeAora.character || "dot",
      style_id: ($("dispAoraStyle") && $("dispAoraStyle").value) || state.activeAora.style_id || "vector",
      variant: ($("dispAoraVariant") && $("dispAoraVariant").value) || state.activeAora.variant || "solid",
      color: ($("dispAoraColor") && $("dispAoraColor").value) || "",
      face: ($("dispAoraFace") && $("dispAoraFace").value) || "",
    };
    applyAoraAttributes(preview, opts);
    const title = $("settingsAoraTitle");
    if (title) {
      const colorLabel = opts.color ? ` · ${opts.color}` : "";
      const faceLabel = opts.face ? ` · ${opts.face}` : "";
      title.textContent = `${getCharacterDisplayName(opts.character)} · ${opts.style_id}/${opts.variant}${colorLabel}${faceLabel}`;
    }
  }

  function onSettingsAoraFieldChanged() {
    state.activeAora = {
      theme: ($("dispTheme") && $("dispTheme").value) || state.activeAora.theme,
      character: ($("dispAoraCharacter") && $("dispAoraCharacter").value) || "dot",
      style_id: ($("dispAoraStyle") && $("dispAoraStyle").value) || "vector",
      variant: ($("dispAoraVariant") && $("dispAoraVariant").value) || "solid",
      color: ($("dispAoraColor") && $("dispAoraColor").value) || "",
      face: ($("dispAoraFace") && $("dispAoraFace").value) || "",
    };
    syncSettingsAoraPreview();
    renderOrbView(state.orbState);
  }

  $("dispTheme").addEventListener("change", () => {
    applyPresetSelection($("dispTheme").value, false);
  });

  $("dispAoraStyle").addEventListener("change", () => {
    populateVariantOptions($("dispAoraStyle").value, $("dispAoraVariant").value);
    onSettingsAoraFieldChanged();
  });

  ["dispAoraCharacter", "dispAoraVariant", "dispAoraColor", "dispAoraFace"].forEach((id) => {
    $(id).addEventListener("change", onSettingsAoraFieldChanged);
  });

  function populateSettingsForm(payload) {
    state.settingsPayload = payload;
    if (payload.aora_catalog) {
      state.aoraCatalog = payload.aora_catalog;
    }
    populateAoraCatalogControls();

    const s = payload.settings;
    state.packsById = {};
    (payload.expression_packs || []).forEach((p) => {
      state.packsById[p.id] = p;
    });

    // Mode radios
    document.querySelectorAll('input[name="conversation_mode"]').forEach((r) => {
      r.checked = r.value === s.conversation.mode;
    });
    updateRealtimePanelVisibility();

    const modeLabels = {
      stock_xiaoai: "模式 1 · 官方原版小爱",
      onebot: "模式 2 · OneBot",
      realtime_voice: "模式 3 · 双向实时语音",
    };
    $("screenModeBadge").textContent = modeLabels[s.conversation.mode] || s.conversation.mode;
    $("screenDeviceName").textContent = s.maintenance.device_name || "LX04";

    // Realtime
    $("rtProvider").value = s.realtime.provider;
    $("rtEndpoint").value = s.realtime.endpoint_url;
    $("rtVoice").value = s.realtime.voice;
    $("rtHandoff").checked = !!s.realtime.handoff_after_xiaoai_wake;
    $("rtReconnect").checked = !!s.realtime.auto_reconnect;
    $("rtApiKey").value = "";
    $("rtKeyStatus").textContent = s.realtime.has_api_key ? "已在本地配置" : "未配置";
    $("rtKeyStatus").classList.toggle("set", !!s.realtime.has_api_key);

    // Connection
    $("obMode").value = s.connection.mode;
    $("obHost").value = s.connection.host;
    $("obPort").value = s.connection.port;
    $("obReverseUrl").value = s.connection.reverse_ws_url;
    $("obForwardHost").value = s.connection.forward_ws_host;
    $("obForwardPort").value = s.connection.forward_ws_port;
    $("obSelfId").value = s.connection.self_id;
    $("obUserId").value = s.connection.user_id;
    $("obMessageType").value = s.connection.message_type;
    $("obGroupId").value = s.connection.group_id;
    $("obAutoReconnect").checked = !!s.connection.auto_reconnect;
    $("obReconnectSec").value = s.connection.reconnect_interval_seconds;
    $("obAccessToken").value = "";
    $("obTokenStatus").textContent = s.connection.has_access_token ? "已在本地配置" : "未配置";
    $("obTokenStatus").classList.toggle("set", !!s.connection.has_access_token);

    // Wake
    $("wakeWord").value = s.wake.wake_word || "小爱同学";
    $("takeoverOnWin").checked = !!s.wake.takeover_on_arbitration_won;
    $("asrTimeout").value = s.wake.asr_timeout_seconds;

    // Playback / TTS
    $("ttsAudioSource").value = s.playback.audio_source;
    $("ttsProvider").value = s.playback.provider;
    const voiceSel = $("ttsVoice");
    voiceSel.innerHTML = "";
    (payload.voices || [{ name: "default", culture: "auto" }]).forEach((v) => {
      const opt = document.createElement("option");
      opt.value = v.name;
      opt.textContent = v.name === "default" ? "自动选择中文/默认音色" : `${v.name} (${v.culture || ""})`;
      voiceSel.appendChild(opt);
    });
    voiceSel.value = s.playback.voice || "default";
    $("ttsRate").value = s.playback.rate;
    $("ttsRateVal").textContent = `${Number(s.playback.rate).toFixed(1)}x`;
    $("ttsVolume").value = s.playback.volume;
    $("ttsVolVal").textContent = `${s.playback.volume}%`;
    $("ttsPlayAudio").checked = !!s.playback.play_audio;
    $("hostSpeakerCheck").checked = !!s.playback.play_audio;
    $("allowBargeIn").checked = !!s.playback.allow_barge_in_on_new_wake;

    // Display & Aora Bot Presets
    const themeSel = $("dispTheme");
    themeSel.innerHTML = "";
    (payload.expression_packs || []).forEach((p) => {
      const opt = document.createElement("option");
      opt.value = p.id;
      opt.textContent = `${p.name}`;
      themeSel.appendChild(opt);
    });

    const chosenTheme = state.packsById[s.display.theme] ? s.display.theme : Object.keys(state.packsById)[0] || "dot-classic";
    const chosenPack = state.packsById[chosenTheme] || {};
    themeSel.value = chosenTheme;

    const aoraChar = s.display.aora_character || chosenPack.character || "dot";
    const aoraStyle = s.display.aora_style || chosenPack.style_id || "vector";
    const aoraVariant = s.display.aora_variant || chosenPack.variant || "solid";
    const aoraColor = coalesce(coalesce(s.display.aora_color, chosenPack.color), "");
    const aoraFace = coalesce(coalesce(s.display.aora_face, chosenPack.face), "");

    // Ensure custom character ID is selectable if imported from JSON
    const charSel = $("dispAoraCharacter");
    if (charSel && !Array.prototype.some.call(charSel.options, (o) => o.value === aoraChar)) {
      const extra = document.createElement("option");
      extra.value = aoraChar;
      extra.textContent = `${aoraChar} (自定义)`;
      charSel.appendChild(extra);
    }
    charSel.value = aoraChar;
    $("dispAoraStyle").value = aoraStyle;
    populateVariantOptions(aoraStyle, aoraVariant);
    $("dispAoraColor").value = aoraColor;
    $("dispAoraFace").value = aoraFace;

    state.activeAora = {
      theme: chosenTheme,
      character: aoraChar,
      style_id: aoraStyle,
      variant: $("dispAoraVariant").value,
      color: aoraColor,
      face: aoraFace,
    };

    $("labelIdle").value = s.display.idle_label;
    $("labelListening").value = s.display.listening_label;
    $("labelThinking").value = s.display.thinking_label;
    $("labelSpeaking").value = s.display.speaking_label;
    $("dispSubtitles").checked = !!s.display.show_subtitles;
    $("dispFontSize").value = s.display.subtitle_font_size;
    $("dispFontSizeVal").textContent = `${s.display.subtitle_font_size}px`;
    $("dispIdleMode").value = s.display.idle_mode;
    $("dispBrightness").value = s.display.brightness;
    $("dispBrightVal").textContent = `${s.display.brightness}%`;
    $("dispAutoOff").value = s.display.auto_screen_off_seconds;

    // Maintenance
    $("maintDeviceName").value = s.maintenance.device_name;
    $("maintModelReadonly").value = `${s.maintenance.expected_model} · 推荐底座 ${String(s.maintenance.firmware_target || "SP5.5").toUpperCase()}`;
    $("maintPinEnabled").checked = !!s.maintenance.settings_pin_enabled;
    $("maintPinInput").value = "";
    $("maintPinStatus").textContent = s.maintenance.has_settings_pin ? "已设置" : "未设置";
    $("maintPinStatus").classList.toggle("set", !!s.maintenance.has_settings_pin);
    $("verifyPinInput").classList.toggle("hidden", !(s.maintenance.settings_pin_enabled && s.maintenance.has_settings_pin));
    $("maintLogLevel").value = s.maintenance.log_level;
    $("maintAppVersion").value = `v${payload.version}`;

    state.clearFlags = { accessToken: false, rtApiKey: false, pin: false };
    renderQuickPresetChips();
    syncSettingsAoraPreview();
    syncSettingsSectionSummaries();
    renderOrbView(state.orbState);
  }

  $("ttsRate").addEventListener("input", () => {
    $("ttsRateVal").textContent = `${Number($("ttsRate").value).toFixed(1)}x`;
  });
  $("ttsVolume").addEventListener("input", () => {
    $("ttsVolVal").textContent = `${$("ttsVolume").value}%`;
  });
  $("dispFontSize").addEventListener("input", () => {
    $("dispFontSizeVal").textContent = `${$("dispFontSize").value}px`;
  });
  $("dispBrightness").addEventListener("input", () => {
    $("dispBrightVal").textContent = `${$("dispBrightness").value}%`;
  });

  $("clearObTokenBtn").addEventListener("click", () => {
    state.clearFlags.accessToken = true;
    $("obAccessToken").value = "";
    $("obTokenStatus").textContent = "保存后将清除";
  });
  $("clearRtKeyBtn").addEventListener("click", () => {
    state.clearFlags.rtApiKey = true;
    $("rtApiKey").value = "";
    $("rtKeyStatus").textContent = "保存后将清除";
  });
  $("clearPinBtn").addEventListener("click", () => {
    state.clearFlags.pin = true;
    $("maintPinInput").value = "";
    $("maintPinStatus").textContent = "保存后将清除";
  });

  $("settingsForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const convMode = (document.querySelector('input[name="conversation_mode"]:checked') || {}).value || "onebot";
    const body = {
      conversation: { mode: convMode },
      realtime: {
        provider: $("rtProvider").value,
        endpoint_url: $("rtEndpoint").value,
        voice: $("rtVoice").value,
        handoff_after_xiaoai_wake: $("rtHandoff").checked,
        auto_reconnect: $("rtReconnect").checked,
        api_key: $("rtApiKey").value,
        clear_api_key: state.clearFlags.rtApiKey,
      },
      connection: {
        mode: $("obMode").value,
        host: $("obHost").value,
        port: Number($("obPort").value),
        reverse_ws_url: $("obReverseUrl").value,
        forward_ws_host: $("obForwardHost").value,
        forward_ws_port: Number($("obForwardPort").value),
        self_id: Number($("obSelfId").value),
        user_id: Number($("obUserId").value),
        message_type: $("obMessageType").value,
        group_id: Number($("obGroupId").value),
        auto_reconnect: $("obAutoReconnect").checked,
        reconnect_interval_seconds: Number($("obReconnectSec").value),
        access_token: $("obAccessToken").value,
        clear_access_token: state.clearFlags.accessToken,
      },
      wake: {
        takeover_on_arbitration_won: $("takeoverOnWin").checked,
        asr_timeout_seconds: Number($("asrTimeout").value),
      },
      playback: {
        audio_source: $("ttsAudioSource").value,
        provider: $("ttsProvider").value,
        voice: $("ttsVoice").value,
        rate: Number($("ttsRate").value),
        volume: Number($("ttsVolume").value),
        play_audio: $("ttsPlayAudio").checked,
        allow_barge_in_on_new_wake: $("allowBargeIn").checked,
      },
      display: {
        theme: $("dispTheme").value,
        aora_character: $("dispAoraCharacter").value,
        aora_style: $("dispAoraStyle").value,
        aora_variant: $("dispAoraVariant").value,
        aora_color: $("dispAoraColor").value,
        aora_face: $("dispAoraFace").value,
        show_subtitles: $("dispSubtitles").checked,
        subtitle_font_size: Number($("dispFontSize").value),
        idle_mode: $("dispIdleMode").value,
        brightness: Number($("dispBrightness").value),
        auto_screen_off_seconds: Number($("dispAutoOff").value),
        idle_label: $("labelIdle").value,
        listening_label: $("labelListening").value,
        thinking_label: $("labelThinking").value,
        speaking_label: $("labelSpeaking").value,
      },
      maintenance: {
        device_name: $("maintDeviceName").value,
        settings_pin_enabled: $("maintPinEnabled").checked,
        settings_pin: $("maintPinInput").value,
        clear_settings_pin: state.clearFlags.pin,
        log_level: $("maintLogLevel").value,
      },
    };

    try {
      const headers = {};
      const pinVal = $("verifyPinInput").value.trim();
      if (pinVal) headers["X-LX04-PIN"] = pinVal;
      const updated = await apiJson("/api/settings", {
        method: "POST",
        headers,
        body: JSON.stringify(body),
      });
      populateSettingsForm(updated);
      $("saveFeedback").textContent = "已保存至 config/config.local.toml（密钥仅存本机，不进仓库）";
      $("saveFeedback").style.color = "#6ee7b7";
      loadLogs();
    } catch (err) {
      $("saveFeedback").textContent = `保存失败：${err.message}`;
      $("saveFeedback").style.color = "#fca5a5";
    }
  });

  $("resetSettingsBtn").addEventListener("click", async () => {
    try {
      const headers = {};
      const pinVal = $("verifyPinInput").value.trim();
      if (pinVal) headers["X-LX04-PIN"] = pinVal;
      const resetPayload = await apiJson("/api/settings/reset", {
        method: "POST",
        headers,
        body: JSON.stringify({}),
      });
      populateSettingsForm(resetPayload);
      $("saveFeedback").textContent = "已恢复默认基础设置";
      $("saveFeedback").style.color = "#fde68a";
      loadLogs();
    } catch (err) {
      $("saveFeedback").textContent = `恢复默认失败：${err.message}`;
      $("saveFeedback").style.color = "#fca5a5";
    }
  });

  $("testConnBtn").addEventListener("click", async () => {
    const el = $("connStatusText");
    el.textContent = "正在测试连通…";
    el.className = "conn-status muted";
    try {
      const res = await apiJson("/api/connection/test", { method: "POST", body: "{}" });
      el.textContent = res.detail;
      el.className = `conn-status ${res.ok ? "ok" : "fail"}`;
      loadLogs();
    } catch (err) {
      el.textContent = `测试失败：${err.message}`;
      el.className = "conn-status fail";
    }
  });

  $("testTtsBtn").addEventListener("click", async () => {
    $("ttsTestStatus").textContent = "正在合成语音…";
    try {
      const res = await apiJson("/api/tts/test", {
        method: "POST",
        body: JSON.stringify({ text: "你好，这是小爱触屏音箱 LX04 本地语音播报试听。" }),
      });
      $("ttsTestStatus").textContent = `${res.provider} · ${res.detail}`;
      const audioEl = $("settingsAudioPlayer");
      if (res.audio_url) {
        audioEl.src = `${res.audio_url}?t=${Date.now()}`;
        audioEl.classList.remove("hidden");
        if (!res.played_locally) audioEl.play().catch(() => {});
      }
      loadLogs();
    } catch (err) {
      $("ttsTestStatus").textContent = `试听失败：${err.message}`;
    }
  });

  $("importPackFile").addEventListener("change", async (e) => {
    const file = e.target.files && e.target.files[0];
    if (!file) return;
    try {
      const text = await readFileAsText(file);
      const packJson = JSON.parse(text);
      const res = await apiJson("/api/expression-packs/import", {
        method: "POST",
        body: JSON.stringify({ pack: packJson }),
      });
      const latest = await apiJson("/api/settings");
      populateSettingsForm(latest);
      applyPresetSelection(res.pack.id, false);
      $("saveFeedback").textContent = `已导入 Aora 角色预设「${res.pack.name}」，点击「保存基础设置」即可持久化。`;
      $("saveFeedback").style.color = "#6ee7b7";
    } catch (err) {
      $("saveFeedback").textContent = `导入角色预设失败：${err.message}`;
      $("saveFeedback").style.color = "#fca5a5";
    } finally {
      e.target.value = "";
    }
  });

  $("downloadPackTemplateBtn").addEventListener("click", () => {
    const tpl = {
      id: "my-aora-preset",
      name: "我的自定义 Aora 角色预设",
      engine: "aora-bot",
      author: "local-user",
      version: "1.0.0",
      character: "mochi",
      style_id: "vector",
      variant: "neon",
      color: "cyan",
      face: "sparkle",
      background: "#06101c",
      glow: "#22d3ee",
      accent_listening: "#34d399",
      accent_thinking: "#a78bfa",
      accent_speaking: "#fbbf24",
    };
    const blob = new Blob([JSON.stringify(tpl, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "my-aora-preset.json";
    a.click();
    URL.revokeObjectURL(a.href);
  });

  async function loadLogs() {
    try {
      const data = await apiJson("/api/logs");
      const lines = (data.logs || []).map((l) => `[${l.time}] [${l.level}] ${l.message}`);
      $("logsPre").textContent = lines.join("\n") || "暂无日志";
    } catch (_) {}
  }

  $("refreshLogsBtn").addEventListener("click", loadLogs);

  // ==================== Status & Quota Dashboard (PhoneBox Board + WV61 Safe) ====================
  function updateSlideTabs(index) {
    state.currentSlide = index;
    var tabs = document.querySelectorAll(".slide-tab");
    for (var i = 0; i < tabs.length; i++) {
      tabs[i].classList.toggle("active", Number(tabs[i].getAttribute("data-slide")) === index);
    }
    var dots = document.querySelectorAll("#statusPageDots .page-dot");
    for (var d = 0; d < dots.length; d++) {
      var isCur = Number(dots[d].getAttribute("data-slide")) === index;
      dots[d].classList.toggle("active", isCur);
      dots[d].setAttribute("aria-selected", isCur ? "true" : "false");
    }
    var meta = STATUS_SLIDE_META[index] || STATUS_SLIDE_META[0];
    if ($("statusPageCounter")) {
      $("statusPageCounter").textContent = String(index + 1) + " / " + String(STATUS_SLIDE_META.length) + " · " + meta.title;
    }
    if ($("statusPageHint")) {
      $("statusPageHint").textContent = meta.hint;
    }
  }

  function renderQuotaDetailStrip() {
    var strip = $("quotaDetailStrip");
    var grid = $("quotaGrid");
    if (!strip || !grid) return;

    var cards = grid.querySelectorAll(".quota-card");
    var sel = state.selectedQuotaIndex;
    for (var i = 0; i < cards.length; i++) {
      var idxAttr = Number(cards[i].getAttribute("data-quota-idx"));
      var expanded = sel !== null && idxAttr === sel;
      cards[i].classList.toggle("is-expanded", expanded);
      cards[i].setAttribute("aria-expanded", expanded ? "true" : "false");
      var cue = cards[i].querySelector(".quota-expand-cue");
      if (cue) {
        cue.textContent = expanded ? "收起 ▲" : "详情 ▾";
      }
    }

    if (sel === null || sel < 0 || sel >= state.quotasCache.length) {
      strip.classList.add("hidden");
      return;
    }

    var q = state.quotasCache[sel];
    var limit = Number(q.limit) || 0;
    var used = Number(q.used) || 0;
    var pct = limit > 0 ? Math.min(100, Math.round((used / limit) * 100)) : 0;
    var remaining = Math.max(0, limit - used);
    var theme = getQuotaBrandTheme(q.id, pct);

    if ($("quotaDetailAccent")) $("quotaDetailAccent").style.background = theme.gaugeColor;
    if ($("quotaDetailName")) $("quotaDetailName").textContent = q.name || "--";
    if ($("quotaDetailCat")) $("quotaDetailCat").textContent = q.category || "额度";
    if ($("quotaDetailUsage")) {
      $("quotaDetailUsage").textContent =
        "已用 " + used + " / " + limit + (q.unit ? " " + q.unit : "") + " · 剩 " + remaining + " (" + pct + "%)";
    }
    if ($("quotaDetailReset")) $("quotaDetailReset").textContent = q.reset_hint || "重置周期见本地数据源";
    if ($("quotaDetailNote")) $("quotaDetailNote").textContent = q.provider_note || "本地 JSON 驱动 · 仓库零密钥";
    strip.classList.remove("hidden");
  }

  function toggleQuotaDetail(idx) {
    if (state.selectedQuotaIndex === idx) {
      state.selectedQuotaIndex = null;
    } else {
      state.selectedQuotaIndex = idx;
    }
    renderQuotaDetailStrip();
  }

  if ($("quotaDetailCloseBtn")) {
    $("quotaDetailCloseBtn").addEventListener("click", function () {
      state.selectedQuotaIndex = null;
      renderQuotaDetailStrip();
    });
  }

  (function bindStatusPageDotsAndSwipe() {
    var dots = document.querySelectorAll("#statusPageDots .page-dot");
    for (var i = 0; i < dots.length; i++) {
      (function (dot) {
        dot.addEventListener("click", function () {
          showSlide(Number(dot.getAttribute("data-slide")));
        });
      })(dots[i]);
    }

    // Touch horizontal swipe fallback when running in CSS-carousel mode (WebView 61)
    var swiperEl = $("statusSwiper");
    if (swiperEl) {
      var touchStartX = 0;
      var touchStartY = 0;
      swiperEl.addEventListener(
        "touchstart",
        function (e) {
          if (!e.touches || e.touches.length !== 1) return;
          touchStartX = e.touches[0].clientX;
          touchStartY = e.touches[0].clientY;
        },
        { passive: true }
      );
      swiperEl.addEventListener(
        "touchend",
        function (e) {
          if (!(window.LX04Compat && window.LX04Compat.useCssCarousel)) return;
          if (!e.changedTouches || e.changedTouches.length !== 1) return;
          var dx = e.changedTouches[0].clientX - touchStartX;
          var dy = e.changedTouches[0].clientY - touchStartY;
          if (Math.abs(dx) >= 48 && Math.abs(dx) > Math.abs(dy) * 1.3) {
            showSlide(state.currentSlide + (dx < 0 ? 1 : -1));
          }
        },
        { passive: true }
      );
    }
  })();

  function syncCssCarousel(index) {
    document.querySelectorAll("#statusSwiper .swiper-slide").forEach((slide, idx) => {
      slide.classList.toggle("css-slide-active", idx === index);
    });
  }

  function initStatusSwiper() {
    if (window.LX04Compat && window.LX04Compat.useCssCarousel) {
      syncCssCarousel(state.currentSlide || 0);
      return;
    }
    if (state.statusSwiper || typeof window.Swiper !== "function") return;
    state.statusSwiper = new window.Swiper("#statusSwiper", {
      slidesPerView: 1,
      spaceBetween: 16,
      speed: 460,
      grabCursor: true,
      keyboard: { enabled: true },
      pagination: {
        el: ".status-pagination",
        clickable: true,
      },
      autoplay: {
        delay: state.carouselIntervalMs,
        disableOnInteraction: false,
      },
      on: {
        slideChange(sw) {
          updateSlideTabs(sw.activeIndex);
          requestAnimationFrame(resizeStatusCharts);
        },
        autoplayTimeLeft(_sw, timeLeft, progress) {
          const autoOn = $("carouselAutoToggle") && $("carouselAutoToggle").checked;
          const bar = $("autoplayBarFill");
          const badge = $("autoplayCountdown");
          if (!autoOn) {
            if (bar) bar.style.width = "0%";
            return;
          }
          const pct = Math.max(0, Math.min(100, (1 - progress) * 100));
          if (bar) bar.style.width = `${pct.toFixed(1)}%`;
          if (badge) badge.textContent = `${Math.max(1, Math.ceil(timeLeft / 1000))}s`;
        },
      },
    });
    // Start paused until user enables auto-carousel toggle
    if (state.statusSwiper.autoplay) {
      state.statusSwiper.autoplay.stop();
    }
  }

  function showSlide(index) {
    const safeIdx = ((index % 3) + 3) % 3;
    updateSlideTabs(safeIdx);
    if (state.statusSwiper) {
      state.statusSwiper.slideTo(safeIdx);
    } else {
      syncCssCarousel(safeIdx);
      requestAnimationFrame(resizeStatusCharts);
    }
  }

  document.querySelectorAll(".slide-tab").forEach((btn) => {
    btn.addEventListener("click", () => showSlide(Number(btn.dataset.slide)));
  });

  $("statusPrevBtn").addEventListener("click", () => {
    if (state.statusSwiper) state.statusSwiper.slidePrev();
    else showSlide(state.currentSlide - 1);
  });

  $("statusNextBtn").addEventListener("click", () => {
    if (state.statusSwiper) state.statusSwiper.slideNext();
    else showSlide(state.currentSlide + 1);
  });

  let cssAutoplayTimer = null;
  function stopCssAutoplay() {
    if (cssAutoplayTimer) {
      clearInterval(cssAutoplayTimer);
      cssAutoplayTimer = null;
    }
    const bar = $("autoplayBarFill");
    if (bar) bar.style.width = "0%";
  }

  function startCssAutoplay() {
    stopCssAutoplay();
    let cycleStarted = Date.now();
    cssAutoplayTimer = setInterval(() => {
      const now = Date.now();
      const elapsed = now - cycleStarted;
      const cycle = Math.min(100, (elapsed / state.carouselIntervalMs) * 100);
      const bar = $("autoplayBarFill");
      const badge = $("autoplayCountdown");
      if (bar) bar.style.width = `${cycle.toFixed(1)}%`;
      if (badge) {
        const left = Math.max(1, Math.ceil((state.carouselIntervalMs - elapsed) / 1000));
        badge.textContent = `${left}s`;
      }
      if (elapsed >= state.carouselIntervalMs) {
        cycleStarted = now;
        showSlide(state.currentSlide + 1);
      }
    }, 200);
  }

  $("carouselAutoToggle").addEventListener("change", () => {
    initStatusSwiper();
    const on = $("carouselAutoToggle").checked;
    const badge = $("autoplayCountdown");
    const bar = $("autoplayBarFill");
    if (badge) badge.classList.toggle("hidden", !on);
    if (!on && bar) bar.style.width = "0%";
    if (state.statusSwiper && state.statusSwiper.autoplay) {
      if (on) {
        state.statusSwiper.params.autoplay.delay = state.carouselIntervalMs;
        state.statusSwiper.autoplay.start();
      } else {
        state.statusSwiper.autoplay.stop();
      }
    } else if (window.LX04Compat && window.LX04Compat.useCssCarousel) {
      if (on) startCssAutoplay();
      else stopCssAutoplay();
    }
  });

  $("refreshStatusBtn").addEventListener("click", loadStatusDashboard);

  function destroyStatusCharts() {
    state.quotaCharts.forEach((c) => {
      try {
        c.destroy();
      } catch (_) {}
    });
    state.quotaCharts = [];
    if (state.compareChart) {
      try {
        state.compareChart.destroy();
      } catch (_) {}
      state.compareChart = null;
    }
  }

  function resizeStatusCharts() {
    state.quotaCharts.forEach((c) => {
      try {
        c.resize();
      } catch (_) {}
    });
    if (state.compareChart) {
      try {
        state.compareChart.resize();
      } catch (_) {}
    }
  }

  function getQuotaBrandTheme(quotaId, pct) {
    const baseMap = {
      "opencode-go": { color: "#38bdf8", icon: "terminal" },
      cursor: { color: "#a78bfa", icon: "code-2" },
      "gemini-antigravity": { color: "#34d399", icon: "sparkles" },
    };
    const base = baseMap[quotaId] || { color: "#38bdf8", icon: "gauge" };
    let gaugeColor = base.color;
    let levelClass = "";
    if (pct >= 88) {
      gaugeColor = "#fb7185";
      levelClass = "high";
    } else if (pct >= 70) {
      gaugeColor = "#fbbf24";
      levelClass = "warn";
    }
    return { accent: base.color, gaugeColor, icon: base.icon, levelClass };
  }

  async function loadStatusDashboard() {
    initStatusSwiper();
    try {
      const data = await apiJson("/api/status");
      const loadedFrom = String(data.loaded_from || "config/status.sample.json");
      const isLocalLive = loadedFrom.includes("status.local.json") || data.data_source !== "sample_local_json";

      if (typeof data.carousel_interval_seconds === "number" && data.carousel_interval_seconds >= 3) {
        state.carouselIntervalMs = Math.round(data.carousel_interval_seconds * 1000);
      }

      $("statusSourceTag").textContent = loadedFrom;
      $("statusUpdatedTag").textContent = data.updated_at || "--";

      const beacon = $("statusBeacon");
      const srcBadge = $("statusSourceBadge");
      if (beacon) {
        beacon.className = `hud-beacon ${isLocalLive ? "live" : "sample"}`;
      }
      if (srcBadge) {
        srcBadge.textContent = isLocalLive ? "本地同步 JSON" : "示例数据";
        srcBadge.className = `hud-badge ${isLocalLive ? "hud-badge-ok" : "hud-badge-warn"}`;
      }

      const proj = data.project_status || {};
      const live = data.live_bridge || {};
      $("hudRepoText").textContent = `${proj.repo || "lx04-onebot"} · ${proj.branch || "main"}`;
      $("hudAgentTag").textContent = proj.active_agent || "Coding Assistant";

      // Reset old Chart.js instances cleanly
      destroyStatusCharts();

      // ==================== Slide 0: Quota Tiles (CSS-only on WV61 / Chart.js on modern) ====================
      const quotas = Array.isArray(data.quotas) ? data.quotas : [];
      state.quotasCache = quotas;
      if (state.selectedQuotaIndex !== null && state.selectedQuotaIndex >= quotas.length) {
        state.selectedQuotaIndex = null;
      }
      const qGrid = $("quotaGrid");
      qGrid.innerHTML = "";

      let pctSum = 0;
      const chartConfigs = [];

      quotas.forEach((q, idx) => {
        const limit = Number(q.limit) || 0;
        const used = Number(q.used) || 0;
        const pct = limit > 0 ? Math.min(100, Math.round((used / limit) * 100)) : 0;
        const remaining = Math.max(0, limit - used);
        pctSum += pct;

        const theme = getQuotaBrandTheme(q.id, pct);
        const canvasId = `quotaGauge_${idx}`;
        const useCssCharts = !!(window.LX04Compat && window.LX04Compat.useCssCharts);

        const card = document.createElement("div");
        card.className = "quota-card";
        card.setAttribute("role", "button");
        card.setAttribute("tabindex", "0");
        card.setAttribute("data-quota-idx", String(idx));
        card.setAttribute("aria-expanded", "false");
        card.style.setProperty("--card-accent", theme.accent);
        card.innerHTML = useCssCharts
          ? `
          <div class="quota-card-head">
            <div class="quota-title-row">
              <div class="quota-icon-box"><i data-lucide="${theme.icon}" class="icon-xs"></i></div>
              <div class="quota-title-text">
                <div class="quota-name">${escapeHtml(q.name)}</div>
                <div class="quota-cat">${escapeHtml(q.category || "")}</div>
              </div>
            </div>
            <span class="hud-badge ${q.status === "live" ? "hud-badge-ok" : "hud-badge-warn"}">${escapeHtml(q.status === "sample" ? "示例" : q.status || "示例")}</span>
          </div>
          <div class="css-gauge-hero">
            <div class="css-gauge-pct" style="color:${theme.gaugeColor}">${pct}%</div>
            <div class="css-gauge-meta">
              <span class="quota-rem-pill ${theme.levelClass}">剩 ${remaining}</span>
              <span class="css-gauge-sub">已用比例</span>
            </div>
          </div>
          <div class="css-gauge"><div class="css-gauge-fill" style="width:${pct}%;background:${theme.gaugeColor}"></div></div>
          <div class="quota-metrics-row">
            <span class="quota-used-text">${used} / ${limit} ${escapeHtml(q.unit || "")}</span>
            <span class="quota-expand-cue">详情 &#9662;</span>
          </div>
          <div class="quota-reset-row" title="${escapeHtml(q.reset_hint || "")}">
            <i data-lucide="rotate-ccw" class="icon-xxs"></i>
            <span>${escapeHtml(q.reset_hint || "")}</span>
          </div>
          <div class="quota-note-row" title="${escapeHtml(q.provider_note || "")}">
            <i data-lucide="info" class="icon-xxs"></i>
            <span>${escapeHtml(q.provider_note || "")}</span>
          </div>`
          : `
          <div class="quota-card-head">
            <div class="quota-title-row">
              <div class="quota-icon-box"><i data-lucide="${theme.icon}" class="icon-xs"></i></div>
              <div class="quota-title-text">
                <div class="quota-name">${escapeHtml(q.name)}</div>
                <div class="quota-cat">${escapeHtml(q.category || "")}</div>
              </div>
            </div>
            <span class="hud-badge ${q.status === "live" ? "hud-badge-ok" : "hud-badge-warn"}">${escapeHtml(q.status === "sample" ? "示例" : q.status || "示例")}</span>
          </div>

          <div class="gauge-wrap">
            <canvas id="${canvasId}"></canvas>
            <div class="gauge-center">
              <div class="gauge-pct">${pct}%</div>
              <div class="gauge-sub">已用额度</div>
            </div>
          </div>

          <div class="quota-metrics-row">
            <span class="quota-used-text">${used} / ${limit} ${escapeHtml(q.unit || "")}</span>
            <span class="quota-rem-pill ${theme.levelClass}">剩 ${remaining}</span>
            <span class="quota-expand-cue">详情 &#9662;</span>
          </div>

          <div class="quota-reset-row" title="${escapeHtml(q.reset_hint || "")}">
            <i data-lucide="rotate-ccw" class="icon-xxs"></i>
            <span>${escapeHtml(q.reset_hint || "")}</span>
          </div>
          <div class="quota-note-row" title="${escapeHtml(q.provider_note || "")}">
            <i data-lucide="info" class="icon-xxs"></i>
            <span>${escapeHtml(q.provider_note || "")}</span>
          </div>
        `;
        (function (tileIndex) {
          card.addEventListener("click", function () {
            toggleQuotaDetail(tileIndex);
          });
          card.addEventListener("keydown", function (e) {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              toggleQuotaDetail(tileIndex);
            }
          });
        })(idx);
        qGrid.appendChild(card);
        if (!useCssCharts) {
          chartConfigs.push({ canvasId, pct, color: theme.gaugeColor, name: q.name });
        }
      });

      renderQuotaDetailStrip();
      updateSlideTabs(state.currentSlide || 0);

      const avgPct = quotas.length ? Math.round(pctSum / quotas.length) : 0;
      $("quotaAvgPct").textContent = `${avgPct}%`;
      $("quotaAvgBar").style.width = `${avgPct}%`;
      $("quotaSummaryNote").textContent = isLocalLive
        ? "已接管本地 status.local.json"
        : "示例数据 · 可写入 status.local.json 覆盖";

      // Instantiate Chart.js radial gauges
      if (typeof window.Chart === "function") {
        chartConfigs.forEach(({ canvasId, pct, color }) => {
          const ctx = $(canvasId);
          if (!ctx) return;
          const chart = new window.Chart(ctx, {
            type: "doughnut",
            data: {
              datasets: [
                {
                  data: [pct, Math.max(0, 100 - pct)],
                  backgroundColor: [color, "rgba(148, 163, 184, 0.14)"],
                  borderWidth: 0,
                  borderRadius: [8, 0],
                },
              ],
            },
            options: {
              responsive: true,
              maintainAspectRatio: false,
              rotation: -125,
              circumference: 250,
              cutout: "75%",
              animation: { duration: 650 },
              plugins: {
                legend: { display: false },
                tooltip: { enabled: false },
              },
            },
          });
          state.quotaCharts.push(chart);
        });
      }

      // ==================== Slide 1: Coding / Assistant Status + Comparison Chart ====================
      $("projMilestone").textContent = proj.milestone || "PC Preview Ready";
      $("projCurrentTask").textContent = proj.current_task || "--";

      const modeMap = {
        stock_xiaoai: "原版小爱",
        onebot: "OneBot v11",
        realtime_voice: "双向实时语音",
      };
      $("bridgeKpiGrid").innerHTML = `
        <div class="kpi-tile">
          <div class="kpi-label"><i data-lucide="messages-square" class="icon-xxs accent-cyan"></i> 对话模式</div>
          <div class="kpi-value">${escapeHtml(modeMap[live.conversation_mode] || live.conversation_mode || "--")}</div>
        </div>
        <div class="kpi-tile">
          <div class="kpi-label"><i data-lucide="radio" class="icon-xxs accent-emerald"></i> OneBot 通道</div>
          <div class="kpi-value">${escapeHtml(live.onebot_mode || "--")}</div>
        </div>
        <div class="kpi-tile">
          <div class="kpi-label"><i data-lucide="volume-2" class="icon-xxs accent-violet"></i> TTS 引擎</div>
          <div class="kpi-value">${escapeHtml(live.tts_provider || "--")}</div>
        </div>
        <div class="kpi-tile">
          <div class="kpi-label"><i data-lucide="hash" class="icon-xxs accent-amber"></i> 本次会话轮数</div>
          <div class="kpi-value">${coalesce(live.recent_turn_count, 0)} 轮</div>
        </div>
      `;

      const eventsHtml = (proj.recent_events || [])
        .map(
          (ev) => `
          <li class="timeline-item ${ev.level === "warn" ? "warn" : ""}">
            <span class="timeline-time">${escapeHtml(ev.time || "")}</span>
            <span>${escapeHtml(ev.text || "")}</span>
          </li>`
        )
        .join("");
      $("recentEventsList").innerHTML = eventsHtml || '<li class="muted">暂无动态</li>';

      // Horizontal comparison chart (Chart.js) or CSS bars on older WebView
      const compareCss = $("quotaCompareCss");
      const compareCanvas = $("quotaCompareChart");
      if (window.LX04Compat && window.LX04Compat.useCssCharts) {
        if (compareCanvas) compareCanvas.classList.add("hidden");
        if (compareCss) {
          compareCss.classList.remove("hidden");
          compareCss.setAttribute("aria-hidden", "false");
          compareCss.innerHTML = quotas
            .map((q) => {
              const value = q.limit > 0 ? Math.min(100, Math.round((q.used / q.limit) * 100)) : 0;
              const color = getQuotaBrandTheme(q.id, value).gaugeColor;
              const label = String(q.name || "").replace(" (Antigravity)", "");
              return `<div class="css-compare-row">
                <span>${escapeHtml(label)}</span>
                <div class="css-compare-track"><div class="css-compare-fill" style="width:${value}%;background:${color}"></div></div>
                <strong>${value}%</strong>
              </div>`;
            })
            .join("");
        }
      } else if (typeof window.Chart === "function" && compareCanvas) {
        if (compareCss) {
          compareCss.classList.add("hidden");
          compareCss.setAttribute("aria-hidden", "true");
        }
        compareCanvas.classList.remove("hidden");
        const labels = quotas.map((q) => q.name.replace(" (Antigravity)", ""));
        const values = quotas.map((q) => (q.limit > 0 ? Math.min(100, Math.round((q.used / q.limit) * 100)) : 0));
        const colors = quotas.map((q, i) => getQuotaBrandTheme(q.id, values[i]).gaugeColor);

        state.compareChart = new window.Chart(compareCanvas, {
          type: "bar",
          data: {
            labels,
            datasets: [
              {
                label: "已用比例 (%)",
                data: values,
                backgroundColor: colors,
                borderRadius: 6,
                barThickness: 16,
              },
            ],
          },
          options: {
            indexAxis: "y",
            responsive: true,
            maintainAspectRatio: false,
            animation: { duration: 550 },
            scales: {
              x: {
                min: 0,
                max: 100,
                grid: { color: "rgba(148, 163, 184, 0.1)" },
                ticks: { color: "#94a3b8", font: { size: 10 }, callback: (v) => `${v}%` },
              },
              y: {
                grid: { display: false },
                ticks: { color: "#e2e8f0", font: { size: 11, weight: "600" } },
              },
            },
            plugins: {
              legend: { display: false },
              tooltip: {
                callbacks: {
                  label: (ctx) => ` 已用 ${ctx.parsed.x}%`,
                },
              },
            },
          },
        });
      }

      // ==================== Slide 2: Hardware Readiness & Companion Plugins ====================
      const dev = proj.device_readiness || {};
      $("readinessChecklist").innerHTML = `
        <div class="readiness-row">
          <div class="readiness-left">
            <i data-lucide="shield-check" class="icon-sm accent-emerald"></i>
            <div>
              <div class="readiness-label">型号安全红线：${escapeHtml(dev.target_model || "LX04")}</div>
              <div class="readiness-sub">刷机脚本与配置校验严格拒绝 X08E 及其他机型</div>
            </div>
          </div>
          <span class="hud-badge hud-badge-ok">红线启用</span>
        </div>
        <div class="readiness-row">
          <div class="readiness-left">
            <i data-lucide="hard-drive" class="icon-sm accent-cyan"></i>
            <div>
              <div class="readiness-label">推荐底座：${escapeHtml(dev.recommended_rom || "社区官改 SP5.5")}</div>
              <div class="readiness-sub">不内置固件镜像，不反编译/不修改闭源 Nabu APK</div>
            </div>
          </div>
          <span class="hud-badge hud-badge-info">规划底座</span>
        </div>
        <div class="readiness-row">
          <div class="readiness-left">
            <i data-lucide="terminal-square" class="icon-sm accent-amber"></i>
            <div>
              <div class="readiness-label">Goldloli logcat 旁路路径（SP5.5）</div>
              <div class="readiness-sub">原项目仅测过原厂 2.42.118，SP5.5 必须真机抓日志核对</div>
            </div>
          </div>
          <span class="hud-badge ${dev.goldloli_logcat_verified_on_sp55 ? "hud-badge-ok" : "hud-badge-warn"}">
            ${dev.goldloli_logcat_verified_on_sp55 ? "已核对" : "实机必核对"}
          </span>
        </div>
        <div class="readiness-row">
          <div class="readiness-left">
            <i data-lucide="monitor-smartphone" class="icon-sm accent-amber"></i>
            <div>
              <div class="readiness-label">LX04 4 寸屏 WebView 实机展示</div>
              <div class="readiness-sub">当前为电脑端 800×480 预览，实机到位后核验</div>
            </div>
          </div>
          <span class="hud-badge ${dev.status_screen_verified_on_lx04 ? "hud-badge-ok" : "hud-badge-warn"}">
            ${dev.status_screen_verified_on_lx04 ? "已验证" : "尚未实机验证"}
          </span>
        </div>
      `;

      const pluginsHtml = (data.plugins || [])
        .map((p) => {
          const targets = (p.supported_targets || [])
            .map((t) => `<span class="target-chip">${escapeHtml(t === "speaker" ? "音箱 speaker" : "电脑 pc")}</span>`)
            .join("");
          return `
            <div class="plugin-item">
              <div class="plugin-item-head">
                <strong>${escapeHtml(p.name)}</strong>
                <span class="hud-badge ${p.status === "prototype" ? "hud-badge-info" : "hud-badge-warn"}">${escapeHtml(p.status)}</span>
              </div>
              <div class="muted">${escapeHtml(p.description || "")}</div>
              <div class="plugin-targets">${targets}</div>
            </div>
          `;
        })
        .join("");
      $("pluginCardsList").innerHTML = pluginsHtml || '<div class="muted">见 plugins/ 目录说明</div>';

      refreshIcons();
      if (state.statusSwiper) state.statusSwiper.update();
    } catch (err) {
      $("quotaGrid").innerHTML = `<div class="muted">加载状态页数据失败：${escapeHtml(err.message)}</div>`;
    }
  }

  // ==================== Boot ====================
  async function init() {
    if (window.LX04Compat && typeof window.LX04Compat.boot === "function") {
      try {
        await window.LX04Compat.boot();
      } catch (err) {
        console.warn("LX04Compat boot failed; continuing with CSS fallbacks", err);
        if (window.LX04Compat) {
          window.LX04Compat.useFallbackOrb = true;
          window.LX04Compat.useCssCarousel = true;
          window.LX04Compat.useCssCharts = true;
          document.documentElement.classList.add("webview-legacy", "aora-fallback-active", "css-carousel", "css-charts");
        }
      }
    }

    syncMainOrbRenderer();
    refreshIcons();
    var initialAppearance =
      window.LX04Compat && typeof window.LX04Compat.getAppearancePreset === "function"
        ? window.LX04Compat.getAppearancePreset()
        : "rounded";
    applyAppearanceUI(initialAppearance, false);
    setSettingsSection("all");

    try {
      const payload = await apiJson("/api/settings");
      populateSettingsForm(payload);
      const orbSnap = await apiJson("/api/orb");
      renderOrbView(orbSnap.orb_state || "idle", orbSnap.subtitle || undefined);
      renderHistory(orbSnap.history || []);
      await loadLogs();
    } catch (err) {
      console.error("Failed to initialize UI:", err);
    }

    const path = window.location.pathname;
    if (path === "/settings") switchTab("settings");
    else if (path === "/status") switchTab("status");
    else switchTab("orb");
  }

  init();
})();

/* === laoai device-shell + mode settings === */
(function () {
  function qs(name) {
    try {
      var m = new RegExp('[?&]' + name + '=([^&]*)').exec(window.location.search);
      return m ? decodeURIComponent(m[1]) : '';
    } catch (e) { return ''; }
  }
  function shellBridge() {
    return window.Lx04KioskShell || window.Lx04Shell || window.lx04Shell || window.LaoAiShell || null;
  }
  function isDeviceShell() {
    if (qs('device') === '1' || qs('kiosk') === '1') return true;
    try { if (/Lx04Kiosk/i.test(navigator.userAgent || '')) return true; } catch (eUa) {}
    var b = shellBridge();
    try { if (b && typeof b.isKioskShell === 'function' && b.isKioskShell()) return true; } catch (e) {}
    if (document.body && document.body.classList.contains('viewport-lx04')) return true;
    return false;
  }
  function applyDeviceShellClass() {
    if (!document.body) return;
    var isDev = isDeviceShell();
    var forceAora = qs('orb') === 'aora';
    var useMono = isDev && !forceAora;
    if (isDev) document.body.classList.add('device-shell');
    else document.body.classList.remove('device-shell');
    if (useMono) {
      document.body.classList.add('device-mono-orb');
      if (document.documentElement) document.documentElement.classList.add('device-mono-orb');
    } else {
      document.body.classList.remove('device-mono-orb');
      if (document.documentElement) document.documentElement.classList.remove('device-mono-orb');
    }
    if (isDev && forceAora) {
      document.body.classList.add('force-aora-orb');
      if (document.documentElement) document.documentElement.classList.add('force-aora-orb');
    } else {
      document.body.classList.remove('force-aora-orb');
      if (document.documentElement) document.documentElement.classList.remove('force-aora-orb');
    }
    if (useMono) {
      var fb = document.getElementById('aoraFallbackMain');
      if (fb) {
        fb.classList.remove('hidden');
        fb.removeAttribute('hidden');
        fb.setAttribute('aria-hidden', 'false');
      }
      var av = document.getElementById('aoraAvatar');
      if (av) {
        av.setAttribute('hidden', '');
        av.style.display = 'none';
      }
    }
  }
  function setBrandTitle(name) {
    var finalName = name || '老爱桌面';
    var el = document.getElementById('brandTitle');
    if (el) el.textContent = finalName;
    try { document.title = finalName; } catch (e) {}
    var bezel = document.getElementById('screenDeviceName');
    if (bezel) bezel.textContent = finalName + ' LX04';
    var monoName = document.getElementById('orbMonoName');
    if (monoName) monoName.textContent = finalName;
  }
  function loadGeneralSettings() {
    var b = shellBridge();
    var name = '老爱桌面';
    var url = window.location.origin + '/orb?device=1';
    try {
      if (b && typeof b.getDisplayName === 'function') name = b.getDisplayName() || name;
      else if (window.localStorage) name = localStorage.getItem('laoai.displayName') || name;
    } catch (e) {}
    try {
      if (b && typeof b.getServiceUrl === 'function') url = b.getServiceUrl() || url;
      else if (window.localStorage) url = localStorage.getItem('laoai.serviceUrl') || url;
    } catch (e2) {}
    var nameInput = document.getElementById('displayNameInput');
    var urlInput = document.getElementById('serviceUrlInput');
    if (nameInput) nameInput.value = name;
    if (urlInput) urlInput.value = url;
    setBrandTitle(name);
    try {
      var c1 = document.getElementById('takeoverIntentEnabled');
      var c2 = document.getElementById('takeoverMuteOemOverlay');
      if (c1) c1.checked = localStorage.getItem('laoai.takeoverIntent') === '1';
      if (c2) c2.checked = localStorage.getItem('laoai.takeoverMuteOem') === '1';
    } catch (e3) {}
  }
  function saveGeneralSettings() {
    var nameInput = document.getElementById('displayNameInput');
    var urlInput = document.getElementById('serviceUrlInput');
    var name = (nameInput && nameInput.value.trim()) || '老爱桌面';
    var url = urlInput ? urlInput.value.trim() : '';
    var b = shellBridge();
    try {
      if (b && typeof b.setDisplayName === 'function') b.setDisplayName(name);
      if (window.localStorage) localStorage.setItem('laoai.displayName', name);
    } catch (e) {}
    try {
      if (url) {
        if (b && typeof b.setServiceUrl === 'function') b.setServiceUrl(url, true);
        if (window.localStorage) localStorage.setItem('laoai.serviceUrl', url);
      }
    } catch (e2) {}
    try {
      var c1 = document.getElementById('takeoverIntentEnabled');
      var c2 = document.getElementById('takeoverMuteOemOverlay');
      if (window.localStorage) {
        localStorage.setItem('laoai.takeoverIntent', c1 && c1.checked ? '1' : '0');
        localStorage.setItem('laoai.takeoverMuteOem', c2 && c2.checked ? '1' : '0');
      }
    } catch (e3) {}
    setBrandTitle(name);
  }
  function selectedConversationMode() {
    var nodes = document.querySelectorAll('input[name="conversation_mode"]');
    for (var i = 0; i < nodes.length; i++) if (nodes[i].checked) return nodes[i].value;
    return 'onebot';
  }
  function applyModePanels(mode) {
    mode = mode || selectedConversationMode();
    var tiers = document.querySelectorAll('#settingsModeSwitch .mode-tier');
    for (var i = 0; i < tiers.length; i++) {
      var on = tiers[i].getAttribute('data-mode-tier') === mode;
      if (on) tiers[i].classList.add('active'); else tiers[i].classList.remove('active');
    }
    var panels = document.querySelectorAll('[data-mode-panel]');
    for (var j = 0; j < panels.length; j++) {
      var key = panels[j].getAttribute('data-mode-panel');
      var show = key === 'all' || key === mode;
      if (show) panels[j].removeAttribute('hidden'); else panels[j].setAttribute('hidden', 'hidden');
    }
    var radios = document.querySelectorAll('input[name="conversation_mode"]');
    for (var k = 0; k < radios.length; k++) radios[k].checked = radios[k].value === mode;
  }
  function wireModeSwitch() {
    var bar = document.getElementById('settingsModeSwitch');
    if (!bar) return;
    bar.addEventListener('click', function (ev) {
      var btn = ev.target;
      while (btn && btn !== bar && !(btn.getAttribute && btn.getAttribute('data-mode-tier'))) btn = btn.parentNode;
      if (!btn || !btn.getAttribute) return;
      var mode = btn.getAttribute('data-mode-tier');
      if (mode) applyModePanels(mode);
    });
    var radios = document.querySelectorAll('input[name="conversation_mode"]');
    for (var i = 0; i < radios.length; i++) {
      radios[i].addEventListener('change', function () { applyModePanels(selectedConversationMode()); });
    }
  }
  function wireFabAndGeneral() {
    var fab = document.getElementById('floatingSettingsFab');
    if (fab) {
      fab.addEventListener('click', function () {
        var btn = document.querySelector('.nav-btn[data-tab="settings"]');
        if (btn) btn.click();
        else {
          var settings = document.getElementById('tab-settings');
          var orb = document.getElementById('tab-orb');
          if (orb) orb.classList.remove('active');
          if (settings) settings.classList.add('active');
        }
      });
    }
    var saveBtn = document.getElementById('saveGeneralBtn');
    if (saveBtn) saveBtn.addEventListener('click', saveGeneralSettings);
  }
  function bootLaoAiShell() {
    applyDeviceShellClass();
    loadGeneralSettings();
    wireModeSwitch();
    applyModePanels(selectedConversationMode());
    wireFabAndGeneral();
    var vp = document.getElementById('toggleViewportBtn');
    if (vp) vp.addEventListener('click', function () { setTimeout(applyDeviceShellClass, 0); });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bootLaoAiShell);
  else bootLaoAiShell();
})();

/* === laoai card-standby stage === */
(function () {
  function qs(name) {
    try {
      var m = new RegExp('[?&]' + name + '=([^&]*)').exec(window.location.search);
      return m ? decodeURIComponent(m[1]) : '';
    } catch (e) { return ''; }
  }
  function shellBridge() {
    return window.Lx04KioskShell || window.Lx04Shell || window.lx04Shell || window.LaoAiShell || null;
  }
  function hasKioskUa() {
    try {
      return /Lx04Kiosk/i.test(navigator.userAgent || '');
    } catch (e) { return false; }
  }
  function isDeviceShell() {
    if (qs('device') === '1' || qs('kiosk') === '1') return true;
    if (hasKioskUa()) return true;
    var b = shellBridge();
    try { if (b && typeof b.isKioskShell === 'function' && b.isKioskShell()) return true; } catch (e) {}
    if (document.body && document.body.classList.contains('viewport-lx04')) return true;
    return false;
  }

  function pad2(n) { return (n < 10 ? '0' : '') + n; }
  function tickStandbyClock() {
    var now = new Date();
    var t = document.getElementById('standbyClockTime');
    var d = document.getElementById('standbyClockDate');
    if (t) t.textContent = pad2(now.getHours()) + ':' + pad2(now.getMinutes());
    if (d) {
      d.textContent = now.getFullYear() + '-' + pad2(now.getMonth() + 1) + '-' + pad2(now.getDate());
    }
  }

  function fillQuotaCard() {
    // Best-effort: reuse any already-rendered status bars / sample JSON endpoint later.
    var host = document.getElementById('standbyQuotaList');
    if (!host) return;
    if (host.getAttribute('data-filled') === '1') return;
    var items = [
      { name: 'OpenCode', pct: 32 },
      { name: 'Cursor', pct: 37 },
      { name: 'Gemini', pct: 42 }
    ];
    host.innerHTML = '';
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      var row = document.createElement('div');
      row.className = 'standby-quota-row';
      row.innerHTML = '<div class="standby-quota-name"></div><div class="standby-quota-val"></div><div class="standby-quota-bar"><div class="standby-quota-fill"></div></div>';
      row.childNodes[0].textContent = it.name;
      row.childNodes[1].textContent = it.pct + '%';
      row.childNodes[2].childNodes[0].style.width = it.pct + '%';
      host.appendChild(row);
    }
    host.setAttribute('data-filled', '1');
  }

  function setStage(stage) {
    if (!document.body) return;
    document.body.classList.remove('standby-cards', 'standby-orb', 'standby-settings');
    if (stage === 'orb') {
      document.body.classList.add('standby-orb');
      var orb = document.getElementById('tab-orb');
      var settings = document.getElementById('tab-settings');
      var status = document.getElementById('tab-status');
      if (orb) { orb.classList.add('active'); }
      if (settings) settings.classList.remove('active');
      if (status) status.classList.remove('active');
    } else if (stage === 'settings') {
      document.body.classList.add('standby-settings');
      document.body.classList.remove('device-shell'); // allow settings chrome; re-add below
      document.body.classList.add('device-shell');
      // hide standby, show settings via normal tab
      var home = document.getElementById('standbyHome');
      if (home) home.style.display = 'none';
      var btn = document.querySelector('.nav-btn[data-tab="settings"]');
      if (btn) btn.click();
      else {
        var s = document.getElementById('tab-settings');
        var o = document.getElementById('tab-orb');
        if (o) o.classList.remove('active');
        if (s) s.classList.add('active');
      }
    } else {
      document.body.classList.add('standby-cards');
      var homeEl = document.getElementById('standbyHome');
      if (homeEl) homeEl.style.display = '';
      fillQuotaCard();
      tickStandbyClock();
    }
  }

  window.LaoAiStage = {
    showCards: function () { setStage('cards'); },
    showOrb: function () { setStage('orb'); },
    showSettings: function () { setStage('settings'); },
    isDevice: isDeviceShell
  };

  function wireStandby() {
    if (!isDeviceShell()) return;
    document.body.classList.add('device-shell');
    var wakeBtn = document.getElementById('standbyWakeBtn');
    var settingsBtn = document.getElementById('standbySettingsBtn');
    var backBtn = document.getElementById('orbBackToCardsBtn');
    if (wakeBtn) wakeBtn.onclick = function () { setStage('orb'); };
    if (settingsBtn) settingsBtn.onclick = function () { setStage('settings'); };
    if (backBtn) backBtn.onclick = function () { setStage('cards'); };
    var settingsBack = document.getElementById('standbyBackFromSettingsBtn');
    if (settingsBack) settingsBack.onclick = function () { setStage('cards'); };
    // Default idle = cards (not orb board)
    var path = '';
    try { path = window.location.pathname || ''; } catch (ePath) { path = ''; }
    if (qs('wake') === '1' || qs('stage') === 'orb') setStage('orb');
    else if (qs('stage') === 'settings' || /\/settings\/?$/.test(path)) setStage('settings');
    else setStage('cards');
    setInterval(tickStandbyClock, 15000);
  }

  // Patch earlier isDeviceShell if present by overriding boot
  var prevBoot = window.__laoAiBootPatched;
  function boot() {
    // Upgrade device detection used by earlier block: re-run class
    if (isDeviceShell()) document.body.classList.add('device-shell');
    wireStandby();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();

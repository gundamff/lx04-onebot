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
    currentSlide: 0,
    statusSwiper: null,
    carouselIntervalMs: 12000,
    quotaCharts: [],
    compareChart: null,
  };

  const $ = (id) => document.getElementById(id);

  function refreshIcons() {
    if (window.lucide && typeof window.lucide.createIcons === "function") {
      window.lucide.createIcons();
    }
  }

  function usingFallbackOrb() {
    return !!(window.LX04Compat && window.LX04Compat.useFallbackOrb);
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
  function switchTab(tabName) {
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
      loadStatusDashboard();
      requestAnimationFrame(() => {
        if (state.statusSwiper) state.statusSwiper.update();
        resizeStatusCharts();
      });
    } else if (tabName === "settings") {
      loadLogs();
      syncSettingsAoraPreview();
    } else if (tabName === "orb") {
      syncAoraViewportSize();
    }
  }

  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  function syncAoraViewportSize() {
    const isSmall = $("appContainer").classList.contains("lx04-viewport");
    const avatar = $("aoraAvatar");
    if (avatar) {
      avatar.setAttribute("size", isSmall ? "160" : "192");
    }
  }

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

    const subEl = $("orbSubtitle");
    if (typeof subtitleText === "string") {
      subEl.textContent = subtitleText;
    }
    subEl.classList.toggle("hidden", !disp.show_subtitles || showOff);

    // Apply Aora Bot attributes + full expressive face/FX + bounce (keep hud=null so face stays visible)
    const cfg = AORA_STATE_CONFIG[normalizedState];
    if (usingFallbackOrb()) {
      $("aoraStateHintText").textContent = `兼容降级表情球：${normalizedState}（当前 WebView 无法加载 Aora Bot）`;
      if (window.LX04Compat && typeof window.LX04Compat.setFallbackOrbState === "function") {
        window.LX04Compat.setFallbackOrbState(normalizedState);
      }
    } else {
      $("aoraStateHintText").textContent = `Aora 状态：${cfg.hint}`;
    }

    const avatar = $("aoraAvatar");
    if (avatar && !usingFallbackOrb()) {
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

  // Interactive tap on Aora Bot avatar + subtle pointer gaze tracking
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

  document.querySelectorAll(".state-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      clearTimeout(state.speakingIdleTimer);
      const target = btn.dataset.state;
      const defaultSubs = {
        idle: "待机中 · 说出「小爱同学」或下方输入文本",
        listening: "正在聆听你的提问…",
        thinking: "正在通过标准 OneBot 等待机器人回复…",
        speaking: "正在通过本地 TTS 播报回复内容…",
      };
      renderOrbView(target, defaultSubs[target], { triggerBounce: true });
      try {
        await apiJson("/api/orb/state", {
          method: "POST",
          body: JSON.stringify({ state: target, subtitle: defaultSubs[target] }),
        });
      } catch (_) {}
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
    });
    turnAudioEl.addEventListener("pause", () => {
      if (!turnAudioEl.ended && state.orbState === "speaking") {
        renderOrbView("idle");
      }
    });
  }

  async function submitChat(text, simulateLost = false) {
    const cleaned = (text || "").trim();
    if (!cleaned) return;
    clearTimeout(state.speakingIdleTimer);
    $("sendChatBtn").disabled = true;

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
            state.speakingIdleTimer = setTimeout(() => renderOrbView("idle", res.reply_text), estMs);
          });
        } else {
          const estMs = Math.min(7000, Math.max(2600, (res.reply_text || "").length * 165));
          state.speakingIdleTimer = setTimeout(() => renderOrbView("idle", res.reply_text), estMs);
        }
      } else {
        audioEl.classList.add("hidden");
        renderOrbView("idle", res.reply_text);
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

  // ==================== Basic Settings & Aora Controls ====================
  function updateRealtimePanelVisibility() {
    const checked = document.querySelector('input[name="conversation_mode"]:checked');
    const mode = checked ? checked.value : "onebot";
    $("realtimeSettingsBox").classList.toggle("hidden", mode !== "realtime_voice");
    if (window.LX04Compat && typeof window.LX04Compat.markModeCardChecked === "function") {
      window.LX04Compat.markModeCardChecked();
    }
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

  // ==================== Status & Quota Dashboard (Swiper + Chart.js + Lucide) ====================
  function updateSlideTabs(index) {
    state.currentSlide = index;
    document.querySelectorAll(".slide-tab").forEach((b) => {
      b.classList.toggle("active", Number(b.dataset.slide) === index);
    });
  }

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

      // ==================== Slide 0: Chart.js Radial Quota Gauges ====================
      const quotas = Array.isArray(data.quotas) ? data.quotas : [];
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
        card.style.setProperty("--card-accent", theme.accent);
        card.innerHTML = useCssCharts
          ? `
          <div class="quota-card-head">
            <div class="quota-title-row">
              <div class="quota-icon-box"><i data-lucide="${theme.icon}" class="icon-xs"></i></div>
              <div>
                <div class="quota-name">${escapeHtml(q.name)}</div>
                <div class="quota-cat">${escapeHtml(q.category || "")}</div>
              </div>
            </div>
            <span class="hud-badge ${q.status === "live" ? "hud-badge-ok" : "hud-badge-warn"}">${escapeHtml(q.status === "sample" ? "示例" : q.status || "示例")}</span>
          </div>
          <div class="css-gauge-label"><span>已用额度</span><strong style="color:${theme.gaugeColor}">${pct}%</strong></div>
          <div class="css-gauge"><div class="css-gauge-fill" style="width:${pct}%;background:${theme.gaugeColor}"></div></div>
          <div class="quota-metrics-row">
            <span class="quota-used-text">${used} / ${limit} ${escapeHtml(q.unit || "")}</span>
            <span class="quota-rem-pill ${theme.levelClass}">剩 ${remaining}</span>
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
              <div>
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
        qGrid.appendChild(card);
        if (!useCssCharts) {
          chartConfigs.push({ canvasId, pct, color: theme.gaugeColor, name: q.name });
        }
      });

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

    refreshIcons();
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

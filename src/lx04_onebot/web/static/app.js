(() => {
  "use strict";

  const state = {
    settingsPayload: null,
    orbState: "idle",
    packsById: {},
    clearFlags: {
      accessToken: false,
      rtApiKey: false,
      pin: false,
    },
    currentSlide: 0,
    carouselTimer: null,
  };

  const $ = (id) => document.getElementById(id);

  async function apiJson(url, options = {}) {
    const resp = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.error || `HTTP ${resp.status}`);
    }
    return data;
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
    } else if (tabName === "settings") {
      loadLogs();
    }
  }

  document.querySelectorAll(".nav-btn").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });

  $("toggleViewportBtn").addEventListener("click", () => {
    const cont = $("appContainer");
    const isSmall = cont.classList.toggle("lx04-viewport");
    $("toggleViewportBtn").textContent = isSmall ? "恢复桌面视图" : "4 寸屏预览 (800×480)";
  });

  // ==================== Emotion Orb Rendering ====================
  function applyExpressionPack(pack) {
    if (!pack) return;
    const root = document.documentElement.style;
    root.setProperty("--orb-bg", pack.background || "#070b14");
    root.setProperty("--orb-glow", pack.glow || "#22d3ee");
    $("gradStop1").setAttribute("stop-color", pack.core_primary || "#38bdf8");
    $("gradStop2").setAttribute("stop-color", pack.core_secondary || "#6366f1");
    document.querySelectorAll(".orb-eye").forEach((el) => el.setAttribute("fill", pack.eye_color || "#e0f2fe"));
    document.querySelectorAll("#mouthBars rect").forEach((el) => el.setAttribute("fill", pack.eye_color || "#e0f2fe"));
    $("mouthSmile").setAttribute("stroke", pack.eye_color || "#e0f2fe");

    const eyeStyle = pack.eye_style || "rounded";
    const rx = eyeStyle === "visor" ? "4" : eyeStyle === "cute" ? "14" : "12";
    const h = eyeStyle === "visor" ? "16" : eyeStyle === "oval" ? "36" : "32";
    const y = eyeStyle === "visor" ? "104" : "96";
    ["eyeLeft", "eyeRight"].forEach((id) => {
      const el = $(id);
      el.setAttribute("rx", rx);
      el.setAttribute("height", h);
      el.setAttribute("y", y);
    });
  }

  function renderOrbView(orbStateName, subtitleText) {
    state.orbState = orbStateName;
    const s = state.settingsPayload ? state.settingsPayload.settings : null;
    const disp = s ? s.display : {
      theme: "aora-cyan",
      show_subtitles: true,
      subtitle_font_size: 20,
      idle_mode: "orb",
      brightness: 80,
      idle_label: "待机中",
      listening_label: "聆听中…",
      thinking_label: "思考中…",
      speaking_label: "播报中",
    };

    const pack = state.packsById[disp.theme] || Object.values(state.packsById)[0];
    applyExpressionPack(pack);

    const accentByState = {
      idle: pack ? pack.glow : "#22d3ee",
      listening: pack ? pack.accent_listening : "#34d399",
      thinking: pack ? pack.accent_thinking : "#a78bfa",
      speaking: pack ? pack.accent_speaking : "#fbbf24",
    };
    document.documentElement.style.setProperty("--orb-accent", accentByState[orbStateName] || "#38bdf8");
    document.documentElement.style.setProperty("--orb-glow", accentByState[orbStateName] || "#22d3ee");
    document.documentElement.style.setProperty("--screen-brightness", String(Math.max(0.25, disp.brightness / 100)));
    document.documentElement.style.setProperty("--subtitle-size", `${disp.subtitle_font_size}px`);

    const stage = $("orbStage");
    stage.className = `orb-stage state-${orbStateName}`;

    const labels = {
      idle: disp.idle_label || "待机中",
      listening: disp.listening_label || "聆听中…",
      thinking: disp.thinking_label || "思考中…",
      speaking: disp.speaking_label || "播报中",
    };
    $("screenStateBadge").textContent = labels[orbStateName] || orbStateName;

    const showClock = orbStateName === "idle" && disp.idle_mode === "clock";
    const showOff = orbStateName === "idle" && disp.idle_mode === "screen_off";
    $("idleClockView").classList.toggle("hidden", !showClock);
    $("idleOffView").classList.toggle("hidden", !showOff);
    $("orbVisualWrap").classList.toggle("hidden", showClock || showOff);

    const subEl = $("orbSubtitle");
    if (typeof subtitleText === "string") {
      subEl.textContent = subtitleText;
    }
    subEl.classList.toggle("hidden", !disp.show_subtitles || showOff);
  }

  function tickClock() {
    const now = new Date();
    const hh = String(now.getHours()).padStart(2, "0");
    const mm = String(now.getMinutes()).padStart(2, "0");
    const yyyy = now.getFullYear();
    const mon = String(now.getMonth() + 1).padStart(2, "0");
    const dd = String(now.getDate()).padStart(2, "0");
    $("clockTime").textContent = `${hh}:${mm}`;
    $("clockDate").textContent = `${yyyy}-${mon}-${dd}`;
  }
  setInterval(tickClock, 1000);
  tickClock();

  $("idleOffView").addEventListener("click", () => {
    renderOrbView("listening", "已轻点亮屏 · 聆听中…");
  });

  document.querySelectorAll(".state-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const target = btn.dataset.state;
      const defaultSubs = {
        idle: "待机中 · 说出「小爱同学」或下方输入文本",
        listening: "正在聆听你的提问…",
        thinking: "正在通过标准 OneBot 等待机器人回复…",
        speaking: "正在通过本地 TTS 播报回复内容…",
      };
      renderOrbView(target, defaultSubs[target]);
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

  async function submitChat(text, simulateLost = false) {
    const cleaned = (text || "").trim();
    if (!cleaned) return;
    $("sendChatBtn").disabled = true;
    renderOrbView("listening", `识别文本：${cleaned}`);

    setTimeout(() => {
      if ($("sendChatBtn").disabled) {
        renderOrbView("thinking", `正在经 OneBot 发送：${cleaned}`);
      }
    }, 260);

    try {
      const playHost = $("hostSpeakerCheck").checked;
      const res = await apiJson("/api/chat", {
        method: "POST",
        body: JSON.stringify({
          text: cleaned,
          simulate_arbitration_lost: simulateLost,
          play_on_host_speaker: playHost,
        }),
      });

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
        renderOrbView("speaking", res.reply_text);
        audioEl.onended = () => renderOrbView("idle", res.reply_text);
        if (!playHost) {
          audioEl.play().catch(() => {});
        } else {
          setTimeout(() => renderOrbView("idle", res.reply_text), 1800);
        }
      } else {
        audioEl.classList.add("hidden");
        renderOrbView("idle", res.reply_text);
      }

      const orbSnap = await apiJson("/api/orb");
      renderHistory(orbSnap.history);
    } catch (err) {
      renderOrbView("idle", `请求失败：${err.message}`);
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

  document.querySelectorAll(".chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      $("chatInput").value = chip.dataset.text;
      submitChat(chip.dataset.text, false);
    });
  });

  // ==================== Basic Settings ====================
  function updateRealtimePanelVisibility() {
    const checked = document.querySelector('input[name="conversation_mode"]:checked');
    const mode = checked ? checked.value : "onebot";
    $("realtimeSettingsBox").classList.toggle("hidden", mode !== "realtime_voice");
  }

  document.querySelectorAll('input[name="conversation_mode"]').forEach((radio) => {
    radio.addEventListener("change", updateRealtimePanelVisibility);
  });

  function populateSettingsForm(payload) {
    state.settingsPayload = payload;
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

    // Display & Expression Packs
    const themeSel = $("dispTheme");
    themeSel.innerHTML = "";
    (payload.expression_packs || []).forEach((p) => {
      const opt = document.createElement("option");
      opt.value = p.id;
      opt.textContent = `${p.name} (${p.id})`;
      themeSel.appendChild(opt);
    });
    themeSel.value = s.display.theme;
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
    const convMode = document.querySelector('input[name="conversation_mode"]:checked')?.value || "onebot";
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
      const text = await file.text();
      const packJson = JSON.parse(text);
      const res = await apiJson("/api/expression-packs/import", {
        method: "POST",
        body: JSON.stringify({ pack: packJson }),
      });
      const latest = await apiJson("/api/settings");
      populateSettingsForm(latest);
      $("dispTheme").value = res.pack.id;
      $("saveFeedback").textContent = `已导入表情包「${res.pack.name}」，点击「保存基础设置」即可启用。`;
      $("saveFeedback").style.color = "#6ee7b7";
    } catch (err) {
      $("saveFeedback").textContent = `导入表情包失败：${err.message}`;
      $("saveFeedback").style.color = "#fca5a5";
    } finally {
      e.target.value = "";
    }
  });

  $("downloadPackTemplateBtn").addEventListener("click", () => {
    const tpl = {
      id: "my-custom-orb",
      name: "我的自定义表情球",
      author: "local-user",
      version: "1.0.0",
      background: "#08101c",
      glow: "#34d399",
      core_primary: "#10b981",
      core_secondary: "#0284c7",
      eye_color: "#ecfdf5",
      accent_listening: "#38bdf8",
      accent_thinking: "#c084fc",
      accent_speaking: "#fbbf24",
      eye_style: "rounded",
    };
    const blob = new Blob([JSON.stringify(tpl, null, 2)], { type: "application/json" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "my-custom-orb.json";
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

  // ==================== Status & Quota Dashboard ====================
  function showSlide(index) {
    state.currentSlide = ((index % 3) + 3) % 3;
    document.querySelectorAll(".slide-tab").forEach((b) => {
      b.classList.toggle("active", Number(b.dataset.slide) === state.currentSlide);
    });
    document.querySelectorAll(".status-slide").forEach((p) => {
      p.classList.toggle("active", Number(p.dataset.slidePanel) === state.currentSlide);
    });
  }

  document.querySelectorAll(".slide-tab").forEach((btn) => {
    btn.addEventListener("click", () => showSlide(Number(btn.dataset.slide)));
  });

  $("carouselAutoToggle").addEventListener("change", () => {
    if (state.carouselTimer) {
      clearInterval(state.carouselTimer);
      state.carouselTimer = null;
    }
    if ($("carouselAutoToggle").checked) {
      state.carouselTimer = setInterval(() => showSlide(state.currentSlide + 1), 6000);
    }
  });

  $("refreshStatusBtn").addEventListener("click", loadStatusDashboard);

  async function loadStatusDashboard() {
    try {
      const data = await apiJson("/api/status");
      $("statusSourceTag").textContent = `数据源: ${data.loaded_from || "sample"}`;
      $("statusUpdatedTag").textContent = `更新于 ${data.updated_at || "--"}`;

      // Slide 0: Quotas
      const qGrid = $("quotaGrid");
      qGrid.innerHTML = "";
      (data.quotas || []).forEach((q) => {
        const pct = q.limit > 0 ? Math.min(100, Math.round((q.used / q.limit) * 100)) : 0;
        const card = document.createElement("div");
        card.className = "quota-card";
        card.innerHTML = `
          <div class="quota-name">${escapeHtml(q.name)}</div>
          <div class="quota-cat">${escapeHtml(q.category || "")} · <span class="pill">${escapeHtml(q.status || "sample")}</span></div>
          <div class="quota-bar-bg"><div class="quota-bar-fill ${pct >= 80 ? "high" : ""}" style="width:${pct}%"></div></div>
          <div class="quota-nums"><span>已用 ${q.used} / ${q.limit} ${escapeHtml(q.unit || "")}</span><span>${pct}%</span></div>
          <div class="quota-note">${escapeHtml(q.reset_hint || "")}</div>
          <div class="quota-note">${escapeHtml(q.provider_note || "")}</div>
        `;
        qGrid.appendChild(card);
      });

      // Slide 1: Project & Live Bridge
      const proj = data.project_status || {};
      const live = data.live_bridge || {};
      const eventsHtml = (proj.recent_events || [])
        .map((ev) => `<li><span class="pill ${ev.level === "ok" ? "pill-ok" : "pill-warn"}">${escapeHtml(ev.time)}</span> ${escapeHtml(ev.text)}</li>`)
        .join("");
      $("projectStatusPanel").innerHTML = `
        <div class="card">
          <h4>编码任务与本机桥接</h4>
          <div class="kv-list">
            <div class="kv-row"><span class="muted">仓库</span><span>${escapeHtml(proj.repo || "lx04-onebot")}</span></div>
            <div class="kv-row"><span class="muted">当前阶段</span><span>${escapeHtml(proj.milestone || "")}</span></div>
            <div class="kv-row"><span class="muted">当前任务</span><span>${escapeHtml(proj.current_task || "")}</span></div>
            <div class="kv-row"><span class="muted">活动对话模式</span><span>${escapeHtml(live.conversation_mode || "")}</span></div>
            <div class="kv-row"><span class="muted">OneBot 通道</span><span>${escapeHtml(live.onebot_mode || "")}</span></div>
            <div class="kv-row"><span class="muted">TTS 引擎</span><span>${escapeHtml(live.tts_provider || "")}</span></div>
            <div class="kv-row"><span class="muted">本次会话轮数</span><span>${live.recent_turn_count ?? 0}</span></div>
          </div>
        </div>
        <div class="card">
          <h4>近期动态</h4>
          <ul class="history-list">${eventsHtml || '<li class="muted">暂无动态</li>'}</ul>
        </div>
      `;

      // Slide 2: Plugins & SP5.5 Hardware Checklist
      const dev = proj.device_readiness || {};
      const pluginsHtml = (data.plugins || [])
        .map(
          (p) => `
          <li>
            <strong>${escapeHtml(p.name)}</strong> (${escapeHtml(p.platform)})
            <span class="pill">${escapeHtml(p.status)}</span>
            <div class="muted">可选安装位置：${escapeHtml((p.supported_targets || []).join(" / "))} · ${escapeHtml(p.description || "")}</div>
          </li>`
        )
        .join("");

      $("readinessPanel").innerHTML = `
        <div class="card">
          <h4>明晚 LX04 实机核对状态</h4>
          <div class="kv-list">
            <div class="kv-row"><span class="muted">目标机型红线</span><span>${escapeHtml(dev.target_model || "LX04")}（严禁刷 X08E）</span></div>
            <div class="kv-row"><span class="muted">推荐设备底座</span><span>${escapeHtml(dev.recommended_rom || "社区官改 SP5.5")}</span></div>
            <div class="kv-row"><span class="muted">Goldloli logcat 路径（SP5.5）</span><span class="pill pill-warn">${dev.goldloli_logcat_verified_on_sp55 ? "已核对" : "实机必须核对"}</span></div>
            <div class="kv-row"><span class="muted">状态页 LX04 实机展示</span><span class="pill pill-warn">${dev.status_screen_verified_on_lx04 ? "已验证" : "尚未实机验证"}</span></div>
          </div>
        </div>
        <div class="card">
          <h4>扩展插件机制（可装音箱或电脑）</h4>
          <ul class="history-list">${pluginsHtml || '<li class="muted">见 plugins/ 目录说明</li>'}</ul>
        </div>
      `;
    } catch (err) {
      $("quotaGrid").innerHTML = `<div class="muted">加载状态页数据失败：${escapeHtml(err.message)}</div>`;
    }
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;");
  }

  // ==================== Boot ====================
  async function init() {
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

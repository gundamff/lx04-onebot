/* Shared desktop session shell for LX04 speaker desktop skins (aora-bot & dsh-pet).
 * Pure ES5 for Android 8.1 WebView compatibility (no ?., ??, replaceAll, arrow fns).
 *
 * Responsibilities:
 * - Extensible host_state (+ stage) -> plugin_state mapping with capability-aware degradation
 * - Shared Markdown -> plain caption helper
 * - Configurable desktop background rendering (solid / gradient / image URL)
 * - Unified tap/double-tap & stop-turn semantics across all desktop visual plugins:
 *     * Single tap on character/stage -> light interaction (poke / antics), NEVER leaves page
 *     * Return home -> explicit Standby ("待机") button or post-TTS auto-return timer
 *     * Double-tap while processing or explicit Stop ("停止") button -> POST /api/orb/stop
 */
(function (root) {
  "use strict";

  var STATE_LABELS = {
    idle: "待机中",
    listening: "聆听中…",
    thinking: "思考中…",
    speaking: "播报中",
    error: "出错了"
  };

  var DEFAULT_BG_COLOR = "#000000";
  var DEFAULT_BG_GRADIENT = "linear-gradient(135deg, #070b14 0%, #0f172a 55%, #111827 100%)";
  var HEX_COLOR_RE = /^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/;
  var SAFE_GRADIENT_RE = /^(?:linear|radial)-gradient\(\s*[0-9a-zA-Z#%,.\s\-+]+\)$/;
  var SAFE_IMAGE_URL_RE = /^(?:https?:\/\/[^\s"'()<>\\;]+|\/static\/[^\s"'()<>\\;]+)$/;

  /* Extensible host_state (+ thinking_stage) -> plugin state maps.
   * Each plugin declares its supported capabilities so unsupported extended states
   * degrade cleanly to the nearest base state without crashing.
   */
  var BUILTIN_STATE_MAPS = {
    "aora-bot": {
      capabilities: {
        richStates: true,
        poke: true,
        antics: true,
        stageVariants: true,
        methods: ["bounce", "burst", "spin"]
      },
      fallbackKey: "idle",
      states: {
        "idle": { st: "idle", emph: false, antics: true },
        "listening": { st: "listening", emph: true, antics: false },
        "thinking": { st: "thinking", emph: false, antics: false },
        "thinking:waiting_agent": { st: "waiting", emph: false, antics: false },
        "thinking:thinking_stream": { st: "thinking", emph: false, antics: false },
        "thinking:synthesizing": { st: "composing", emph: false, antics: false },
        "thinking:soft_wait": { st: "loading", emph: false, antics: false },
        "speaking": { st: "dictating", emph: false, antics: false },
        "error": { st: "confused", emph: false, antics: false },
        /* Extensible slots ready for richer future host events (no event wiring required yet) */
        "stopped": { st: "shy", emph: false, antics: false },
        "interrupted": { st: "shy", emph: false, antics: false },
        "searching": { st: "searching", emph: false, antics: false },
        "reading": { st: "reading", emph: false, antics: false },
        "writing": { st: "writing", emph: false, antics: false },
        "working": { st: "working", emph: false, antics: false },
        "sleeping": { st: "sleeping", emph: false, antics: false },
        "happy": { st: "happy", emph: false, antics: false },
        "excited": { st: "excited", emph: true, antics: false },
        "alerting": { st: "alerting", emph: true, antics: false },
        "notifying": { st: "notifying", emph: false, antics: false },
        "curious": { st: "curious", emph: false, antics: false },
        "sad": { st: "sad", emph: false, antics: false },
        "drowsy": { st: "drowsy", emph: false, antics: false },
        "bored": { st: "bored", emph: false, antics: false },
        "waking": { st: "waking", emph: false, antics: false },
        "powering-down": { st: "powering-down", emph: false, antics: false },
        "loading": { st: "loading", emph: false, antics: false },
        "progress": { st: "progress", emph: false, antics: false },
        "radar": { st: "radar", emph: false, antics: false },
        "orbit": { st: "orbit", emph: false, antics: false },
        "dictating": { st: "dictating", emph: false, antics: false },
        "uploading": { st: "uploading", emph: false, antics: false },
        "sending": { st: "sending", emph: false, antics: false },
        "receiving": { st: "receiving", emph: false, antics: false },
        "messaging": { st: "messaging", emph: false, antics: false },
        "waiting": { st: "waiting", emph: false, antics: false },
        "spawning": { st: "spawning", emph: false, antics: false },
        "composing": { st: "composing", emph: false, antics: false },
        "dragging": { st: "dragging", emph: false, antics: false },
        "laughing": { st: "laughing", emph: false, antics: false },
        "playful": { st: "playful", emph: false, antics: false },
        "proud": { st: "proud", emph: false, antics: false },
        "celebrate": { st: "celebrate", emph: true, antics: false },
        "bouncing": { st: "bouncing", emph: false, antics: false },
        "angry": { st: "angry", emph: false, antics: false },
        "suspicious": { st: "suspicious", emph: false, antics: false },
        "surprised": { st: "surprised", emph: false, antics: false },
        "scared": { st: "scared", emph: false, antics: false },
        "humming": { st: "humming", emph: false, antics: false },
        "refusing": { st: "refusing", emph: false, antics: false },
      },
      pokeReactions: [
        { st: "happy", method: "bounce" },
        { st: "playful", method: "burst" },
        { st: "excited", method: "bounce" },
        { st: "surprised", method: "spin" },
        { st: "curious", method: "bounce" },
        { st: "shy", method: "burst" }
      ]
    },
    "dsh-pet": {
      capabilities: {
        richStates: false,
        poke: true,
        videoClips: true,
        squash: true,
        stageVariants: true
      },
      fallbackKey: "idle",
      states: {
        "idle": { clip: "待机呼吸休闲.webm", label: "待机中" },
        "listening": { clip: "工作状态-原地踱步张望.webm", label: "聆听中…" },
        "thinking": { clip: "工作状态-思考冒泡.webm", label: "思考中…" },
        "thinking:waiting_agent": { clip: "工作状态-思考冒泡.webm", label: "思考中…" },
        "thinking:thinking_stream": { clip: "工作状态-思考冒泡.webm", label: "思考中…" },
        "thinking:synthesizing": { clip: "工作状态-思考冒泡.webm", label: "合成语音…" },
        "thinking:soft_wait": { clip: "工作状态-思考冒泡.webm", label: "思考中…" },
        "speaking": { clip: "工作状态-雀跃庆祝.webm", label: "播报中" },
        "error": { clip: "工作状态-垂头叹气冒汗.webm", label: "出错了" },
        /* Graceful capability degradation for extended states onto the 12-clip subset */
        "stopped": { clip: "待机呼吸休闲.webm", label: "待机中" },
        "interrupted": { clip: "待机呼吸休闲.webm", label: "待机中" },
        "searching": { clip: "工作状态-思考冒泡.webm", label: "思考中…" },
        "reading": { clip: "工作状态-思考冒泡.webm", label: "思考中…" },
        "writing": { clip: "工作状态-思考冒泡.webm", label: "思考中…" },
        "working": { clip: "工作状态-思考冒泡.webm", label: "思考中…" },
        "sleeping": { clip: "待机呼吸休闲.webm", label: "待机中" },
        "happy": { clip: "工作状态-雀跃庆祝.webm", label: "开心" },
        "excited": { clip: "工作状态-雀跃庆祝.webm", label: "开心" },
        "alerting": { clip: "工作状态-原地踱步张望.webm", label: "提醒" },
        "notifying": { clip: "工作状态-原地踱步张望.webm", label: "通知" },
        "curious": { clip: "工作状态-原地踱步张望.webm", label: "好奇" },
        "sad": { clip: "工作状态-垂头叹气冒汗.webm", label: "失落" },
        "sleeping": { clip: "待机呼吸休闲.webm", label: "休息中" },
        "drowsy": { clip: "待机呼吸休闲.webm", label: "休息中" },
        "bored": { clip: "超大伸懒腰.webm", label: "无聊" },
        "waking": { clip: "待机呼吸休闲.webm", label: "醒来" },
        "powering-down": { clip: "待机呼吸休闲.webm", label: "待机中" },
        "loading": { clip: "工作状态-思考冒泡.webm", label: "等待中…" },
        "progress": { clip: "工作状态-思考冒泡.webm", label: "处理中…" },
        "radar": { clip: "工作状态-原地踱步张望.webm", label: "扫描中" },
        "orbit": { clip: "工作状态-思考冒泡.webm", label: "处理中…" },
        "dictating": { clip: "工作状态-雀跃庆祝.webm", label: "播报中" },
        "uploading": { clip: "工作状态-思考冒泡.webm", label: "处理中…" },
        "sending": { clip: "工作状态-思考冒泡.webm", label: "处理中…" },
        "receiving": { clip: "工作状态-原地踱步张望.webm", label: "接收中" },
        "messaging": { clip: "工作状态-思考冒泡.webm", label: "处理中…" },
        "waiting": { clip: "工作状态-思考冒泡.webm", label: "等待中…" },
        "spawning": { clip: "待机呼吸休闲.webm", label: "待机中" },
        "composing": { clip: "工作状态-思考冒泡.webm", label: "组织回复…" },
        "dragging": { clip: "工作状态-原地踱步张望.webm", label: "处理中…" },
        "laughing": { clip: "点击回应-挠痒咯咯笑.webm", label: "开心" },
        "playful": { clip: "点击回应-挠痒咯咯笑.webm", label: "俏皮" },
        "proud": { clip: "点击回应-开心跃动.webm", label: "得意" },
        "celebrate": { clip: "工作状态-雀跃庆祝.webm", label: "庆祝" },
        "bouncing": { clip: "点击回应-开心跃动.webm", label: "雀跃" },
        "shy": { clip: "点击回应-害羞惊讶.webm", label: "害羞" },
        "angry": { clip: "点击回应-傲娇生气.webm", label: "生气" },
        "confused": { clip: "工作状态-垂头叹气冒汗.webm", label: "困惑" },
        "suspicious": { clip: "工作状态-原地踱步张望.webm", label: "疑惑" },
        "surprised": { clip: "被吓一跳.webm", label: "惊讶" },
        "scared": { clip: "被吓一跳.webm", label: "吓一跳" },
        "humming": { clip: "点击回应-元气挥手.webm", label: "哼歌" },
        "refusing": { clip: "点击回应-傲娇生气.webm", label: "拒绝" },
      }
    }
  };

  var registeredPlugins = {};

  function registerPlugin(pluginDef) {
    if (!pluginDef || !pluginDef.id) return null;
    registeredPlugins[String(pluginDef.id)] = pluginDef;
    return pluginDef;
  }

  function getPlugin(pluginId) {
    return registeredPlugins[String(pluginId || "")] || null;
  }

  function resolvePluginState(pluginId, hostState, stage, customMap) {
    var st = String(hostState || "idle").toLowerCase().replace(/^\s+|\s+$/g, "") || "idle";
    var tg = String(stage || "").toLowerCase().replace(/^\s+|\s+$/g, "");
    var spec = customMap || BUILTIN_STATE_MAPS[pluginId] || BUILTIN_STATE_MAPS["aora-bot"];
    var table = (spec && spec.states) ? spec.states : spec;
    if (!table || typeof table !== "object") {
      return { hostState: st, stage: tg, mappedKey: "idle", degraded: true, value: { st: "idle", emph: false, antics: true } };
    }
    var compound = tg ? (st + ":" + tg) : "";
    if (compound && table[compound]) {
      return { hostState: st, stage: tg, mappedKey: compound, degraded: false, value: table[compound] };
    }
    if (table[st]) {
      return { hostState: st, stage: tg, mappedKey: st, degraded: false, value: table[st] };
    }
    var fbKey = (spec && spec.fallbackKey) ? spec.fallbackKey : "idle";
    return {
      hostState: st,
      stage: tg,
      mappedKey: fbKey,
      degraded: true,
      value: table[fbKey] || table.idle
    };
  }

  function formatStatusLabel(hostState, stage, customLabels) {
    var st = String(hostState || "idle").toLowerCase();
    var tg = String(stage || "").toLowerCase();
    if (st === "thinking" && tg === "synthesizing") return "合成语音…";
    if (st === "thinking" && tg === "soft_wait") return "等待重试…";
    if (customLabels && customLabels[st]) return String(customLabels[st]);
    return STATE_LABELS[st] || st;
  }

  function mdToPlain(raw) {
    var s = String(raw == null ? "" : raw).replace(/\r\n?/g, "\n");
    if (!s) return "";
    s = s.replace(/^[ \t]*(?:```[^`\n]*|~~~[^~\n]*)\n?/gm, "");
    s = s.replace(/!\[([^\]]*)\]\([^)\n]+\)/g, "$1");
    s = s.replace(/\[([^\]]+)\]\([^)\n]+\)/g, "$1");
    s = s.replace(/`+([^`\n]+?)`+/g, "$1");
    s = s.replace(/^[ \t]*\|?(?:[ \t]*:?-{3,}:?[ \t]*\|)+[ \t]*:?-{3,}:?[ \t]*\|?[ \t]*$/gm, "");
    s = s.replace(/^[ \t]*\|(.+)\|[ \t]*$/gm, function (_, row) {
      return row.trim().replace(/[ \t]*\|[ \t]*/g, " · ");
    });
    s = s.replace(/^[ \t]*(?:>[ \t]?)+/gm, "");
    s = s.replace(/^[ \t]*(?:[-*_][ \t]*){3,}$/gm, "");
    s = s.replace(/^[ \t]*#{1,6}[ \t]+(.*?)(?:[ \t]+#+[ \t]*)?$/gm, "$1");
    s = s.replace(/^[ \t]*(?:[-*+][ \t]+(?:\[[ xX]\][ \t]+)?|\d+[.)][ \t]+)/gm, "");
    s = s.replace(/~~([^\n~]+?)~~/g, "$1");
    s = s.replace(/\*\*\*([^\s*\n](?:[^*\n]*?[^\s*\n])?)\*\*\*/g, "$1");
    s = s.replace(/(^|[^A-Za-z0-9_])___([^\s_\n](?:[^_\n]*?[^\s_\n])?)___(?![A-Za-z0-9_])/g, "$1$2");
    s = s.replace(/\*\*([^\s*\n](?:(?:[^*\n]|\*(?!\*))*?[^\s*\n])?)\*\*/g, "$1");
    s = s.replace(/(^|[^A-Za-z0-9_])__([^\s_\n](?:(?:[^_\n]|_(?!_))*?[^\s_\n])?)__(?![A-Za-z0-9_])/g, "$1$2");
    s = s.replace(/\*([^\s*\n](?:[^*\n]*?[^\s*\n])?)\*/g, "$1");
    s = s.replace(/(^|[^A-Za-z0-9_])_([^\s_\n](?:[^_\n]*?[^\s_\n])?)_(?![A-Za-z0-9_])/g, "$1$2");
    s = s.replace(/\\([\\`*_{}\[\]()#+\-.!~|])/g, "$1");
    return s.replace(/[ \t]+$/gm, "").replace(/\n{3,}/g, "\n\n").trim();
  }

  function normalizeBackgroundConfig(pb) {
    var src = (pb && typeof pb === "object") ? pb : {};
    var bgType = String(src.desktop_bg_type || "solid").toLowerCase().replace(/^\s+|\s+$/g, "");
    if (bgType !== "solid" && bgType !== "gradient" && bgType !== "image") {
      bgType = "solid";
    }
    var bgColor = String(src.desktop_bg_color || DEFAULT_BG_COLOR).replace(/^\s+|\s+$/g, "");
    if (!HEX_COLOR_RE.test(bgColor)) {
      bgColor = DEFAULT_BG_COLOR;
    }
    var bgGrad = String(src.desktop_bg_gradient || DEFAULT_BG_GRADIENT).replace(/^\s+|\s+$/g, "");
    if (!SAFE_GRADIENT_RE.test(bgGrad)) {
      bgGrad = DEFAULT_BG_GRADIENT;
    }
    var bgImg = String(src.desktop_bg_image_url || "").replace(/^\s+|\s+$/g, "");
    if (bgImg && !SAFE_IMAGE_URL_RE.test(bgImg)) {
      bgImg = "";
    }
    return {
      type: bgType,
      color: bgColor,
      gradient: bgGrad,
      imageUrl: bgImg
    };
  }

  function buildBackgroundCss(bg, baseUrl) {
    var norm = normalizeBackgroundConfig(bg);
    var prefix = String(baseUrl || "").replace(/\/+$/, "");
    if (norm.type === "gradient") {
      return {
        css: norm.gradient,
        isCustom: true,
        config: norm
      };
    }
    if (norm.type === "image" && norm.imageUrl) {
      var effUrl = (norm.imageUrl.indexOf("/static/") === 0 && prefix)
        ? (prefix + norm.imageUrl)
        : norm.imageUrl;
      return {
        css: norm.color + ' url("' + effUrl + '") center center / cover no-repeat',
        isCustom: true,
        config: norm
      };
    }
    var isDefaultBlack = (norm.color.toLowerCase() === "#000000" || norm.color.toLowerCase() === "#000");
    return {
      css: norm.color,
      isCustom: !isDefaultBlack,
      config: norm
    };
  }

  function applyDesktopBackground(el, pb, opts) {
    if (!el || !el.style) return { css: DEFAULT_BG_COLOR, isCustom: false, config: normalizeBackgroundConfig(pb) };
    opts = opts || {};
    var built = buildBackgroundCss(pb, opts.baseUrl || "");
    el.style.background = built.css;
    if (el.classList && typeof el.classList.toggle === "function") {
      el.classList.toggle("has-custom-bg", !!built.isCustom);
    }
    if (typeof el.setAttribute === "function") {
      el.setAttribute("data-bg-type", built.config.type);
    }
    return built;
  }

  function isProcessingState(orbState, ttsActive) {
    var st = String(orbState || "idle").toLowerCase();
    return st === "listening" || st === "thinking" || st === "speaking" || !!ttsActive;
  }

  function syncStopButton(btnEl, orbState, ttsActive) {
    if (!btnEl) return false;
    var active = isProcessingState(orbState, ttsActive);
    if (btnEl.classList && typeof btnEl.classList.toggle === "function") {
      btnEl.classList.toggle("is-visible", active);
    }
    if (typeof btnEl.setAttribute === "function") {
      if (active) {
        if (typeof btnEl.removeAttribute === "function") btnEl.removeAttribute("hidden");
        btnEl.setAttribute("aria-hidden", "false");
      } else {
        btnEl.setAttribute("hidden", "");
        btnEl.setAttribute("aria-hidden", "true");
      }
    }
    return active;
  }

  function requestStopTurn(baseUrl, reason, onApplied) {
    var prefix = String(baseUrl || "").replace(/\/+$/, "");
    var payload = {
      reason: reason || "user_stop",
      push_phonebox: true,
      stop_speaker: true
    };
    try {
      return fetch(prefix + "/api/orb/stop", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      })
        .then(function (r) { return r && r.ok ? r.json() : null; })
        .then(function (data) {
          if (data && data.orb && typeof onApplied === "function") {
            onApplied(data.orb);
          }
          return data;
        })
        .catch(function () { return null; });
    } catch (_) {
      return Promise.resolve(null);
    }
  }

  function goHomeWithFallback(baseUrl, homePage, reason) {
    var target = String(homePage || "home").replace(/^\s+|\s+$/g, "") || "home";
    var prefix = String(baseUrl || "").replace(/\/+$/, "");
    try {
      if (root.phonebox && typeof root.phonebox.goto === "function") {
        root.phonebox.goto(target);
        return true;
      }
    } catch (_) {}
    try {
      if (root.parent && root.parent !== root && typeof root.parent.postMessage === "function") {
        root.parent.postMessage({ type: "phonebox:goto", page: target, reason: reason || "manual" }, "*");
      }
    } catch (_) {}
    try {
      fetch(prefix + "/api/phonebox/goto", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ page: target, countdown: 0 })
      }).catch(function () {});
    } catch (_) {}
    return true;
  }

  /* Unified single-tap / double-tap interaction binding shared by aora-bot and dsh-pet.
   * - Single tap: invokes onPoke() (light visual interaction; NEVER leaves the desktop page).
   * - Double tap while processing: invokes onStop("double_tap") to interrupt current turn.
   * - Double tap while idle:
   *     * if handlers.onDoublePoke is set -> onDoublePoke() (distinct from single poke)
   *     * else -> onPoke() (legacy aora-bot behavior)
   * - When onDoublePoke is provided, single taps are deferred by DOUBLE_TAP_MS so idle
   *   double-taps are not misclassified as two single pokes.
   */
  function bindStageInteractions(targetEl, handlers) {
    if (!targetEl || typeof targetEl.addEventListener !== "function") return null;
    handlers = handlers || {};
    var lastTapAt = 0;
    var singleTapTimer = null;
    var DOUBLE_TAP_MS = Number(handlers.doubleTapMs) || 320;
    var distinguishDoublePoke = typeof handlers.onDoublePoke === "function";

    function firePoke() {
      if (typeof handlers.onPoke === "function") {
        handlers.onPoke();
      }
    }

    function fireDoublePoke() {
      if (typeof handlers.onDoublePoke === "function") {
        handlers.onDoublePoke();
      } else {
        firePoke();
      }
    }

    function fireStop(reason) {
      if (typeof handlers.onStop === "function") {
        handlers.onStop(reason || "double_tap");
      }
    }

    function onClick() {
      var now = Date.now();
      var processing = typeof handlers.isProcessing === "function" ? !!handlers.isProcessing() : false;
      if (lastTapAt > 0 && (now - lastTapAt) <= DOUBLE_TAP_MS) {
        lastTapAt = 0;
        if (singleTapTimer) {
          clearTimeout(singleTapTimer);
          singleTapTimer = null;
        }
        if (processing) {
          fireStop("double_tap");
        } else {
          fireDoublePoke();
        }
        return;
      }
      lastTapAt = now;
      if (processing || distinguishDoublePoke) {
        if (singleTapTimer) clearTimeout(singleTapTimer);
        singleTapTimer = setTimeout(function () {
          singleTapTimer = null;
          lastTapAt = 0;
          firePoke();
        }, DOUBLE_TAP_MS);
      } else {
        firePoke();
      }
    }

    function onKeyDown(ev) {
      if (!ev) return;
      if (ev.key === "Enter" || ev.key === " ") {
        if (typeof ev.preventDefault === "function") ev.preventDefault();
        firePoke();
      } else if (ev.key === "Escape") {
        var processing = typeof handlers.isProcessing === "function" ? !!handlers.isProcessing() : false;
        if (processing) {
          if (typeof ev.preventDefault === "function") ev.preventDefault();
          fireStop("escape_key");
        }
      }
    }

    targetEl.addEventListener("click", onClick);
    targetEl.addEventListener("keydown", onKeyDown);

    return {
      triggerClick: onClick,
      destroy: function () {
        if (singleTapTimer) clearTimeout(singleTapTimer);
        if (typeof targetEl.removeEventListener === "function") {
          targetEl.removeEventListener("click", onClick);
          targetEl.removeEventListener("keydown", onKeyDown);
        }
      }
    };
  }

  root.Lx04DesktopShell = {
    version: "1.0.0",
    STATE_LABELS: STATE_LABELS,
    BUILTIN_STATE_MAPS: BUILTIN_STATE_MAPS,
    registerPlugin: registerPlugin,
    getPlugin: getPlugin,
    resolvePluginState: resolvePluginState,
    formatStatusLabel: formatStatusLabel,
    mdToPlain: mdToPlain,
    normalizeBackgroundConfig: normalizeBackgroundConfig,
    buildBackgroundCss: buildBackgroundCss,
    applyDesktopBackground: applyDesktopBackground,
    isProcessingState: isProcessingState,
    syncStopButton: syncStopButton,
    requestStopTurn: requestStopTurn,
    goHomeWithFallback: goHomeWithFallback,
    bindStageInteractions: bindStageInteractions
  };
})(typeof window !== "undefined" ? window : globalThis);

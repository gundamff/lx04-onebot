/**
 * LX04 / SP5.5 older Android WebView compatibility bootstrap.
 *
 * Target class: Android 8.1-era System WebView (Chromium ~61–70), common on
 * Xiaomi LX04 + community SP5.5. This file itself stays ES2017-safe (no
 * optional chaining, nullish coalescing, private fields, or replaceAll).
 *
 * Incompatibilities handled here:
 * - @aora-bot/element 0.3.0 uses class private fields (#) → parse-fails < Chrome 74
 * - Swiper 14 / Chart.js 4 use optional chaining / nullish coalescing → parse-fail < Chrome 80
 * - Lucide UMD may contain sparse optional chaining → skip when unsupported
 * - index.html historically loaded aora-bot as type=module
 *
 * Prefer graceful degradation: keep Aora Bot when the engine can parse it;
 * otherwise activate the CSS fallback orb and CSS/HTML status fallbacks.
 */
(function (global) {
  "use strict";

  var Compat = {
    version: "1.1.0",
    features: {},
    vendors: {
      aora: false,
      swiper: false,
      chart: false,
      lucide: false,
    },
    useFallbackOrb: false,
    useCssCarousel: false,
    useCssCharts: false,
    useTextIcons: false,
    appearanceStorageKey: "lx04_appearance_preset",
    appearancePresets: ["rounded", "flat", "seamless"],
    appearancePreset: "rounded",
    ready: null,
  };

  function canParse(source) {
    try {
      // Function constructor parses without executing side effects of the body
      // beyond the declaration itself for these feature probes.
      // eslint-disable-next-line no-new-func
      new Function(source);
      return true;
    } catch (err) {
      return false;
    }
  }

  Compat.features = {
    esModules: "noModule" in document.createElement("script"),
    privateFields: canParse("class C { #x = 1; get y() { return this.#x; } }"),
    optionalChaining: canParse("return ({a:1})?.a"),
    nullishCoalescing: canParse("return null ?? 1"),
    replaceAll: typeof String.prototype.replaceAll === "function",
    customElements: !!(global.customElements && global.customElements.define),
    fetch: typeof global.fetch === "function",
    cssColorMix: (function () {
      try {
        return typeof CSS !== "undefined" && CSS.supports && CSS.supports("color", "color-mix(in srgb, red 50%, blue)");
      } catch (err) {
        return false;
      }
    })(),
    cssHas: (function () {
      try {
        return typeof CSS !== "undefined" && CSS.supports && CSS.supports("selector(:has(*))");
      } catch (err) {
        return false;
      }
    })(),
  };

  // Lightweight polyfills used by app.js on older WebViews.
  if (!Compat.features.replaceAll) {
    // eslint-disable-next-line no-extend-native
    String.prototype.replaceAll = function (search, replacement) {
      if (Object.prototype.toString.call(search) === "[object RegExp]") {
        if (!search.global) {
          throw new TypeError("String.prototype.replaceAll called with a non-global RegExp argument");
        }
        return String(this).replace(search, replacement);
      }
      return String(this).split(search).join(replacement);
    };
  }

  var root = document.documentElement;
  root.classList.add("lx04-compat");
  if (!Compat.features.privateFields || !Compat.features.optionalChaining) {
    root.classList.add("webview-legacy");
  }
  if (!Compat.features.cssColorMix) {
    root.classList.add("no-color-mix");
  }
  if (!Compat.features.cssHas) {
    root.classList.add("no-css-has");
  }

  function normalizeAppearancePreset(name) {
    var val = String(name || "").toLowerCase();
    for (var i = 0; i < Compat.appearancePresets.length; i++) {
      if (Compat.appearancePresets[i] === val) {
        return val;
      }
    }
    return "rounded";
  }

  function readStoredAppearance() {
    try {
      if (global.localStorage) {
        return normalizeAppearancePreset(global.localStorage.getItem(Compat.appearanceStorageKey));
      }
    } catch (err) {
      // Ignore storage access errors in restricted WebViews.
    }
    return "rounded";
  }

  function syncAppearanceClasses(target, preset) {
    if (!target || !target.classList) return;
    for (var i = 0; i < Compat.appearancePresets.length; i++) {
      target.classList.remove("appearance-" + Compat.appearancePresets[i]);
    }
    target.classList.add("appearance-" + preset);
  }

  Compat.applyAppearancePreset = function (preset, persist) {
    var next = normalizeAppearancePreset(preset);
    Compat.appearancePreset = next;
    syncAppearanceClasses(root, next);
    if (document.body) {
      syncAppearanceClasses(document.body, next);
    }
    if (persist) {
      try {
        if (global.localStorage) {
          global.localStorage.setItem(Compat.appearanceStorageKey, next);
        }
      } catch (err) {
        // Ignore storage write errors in restricted WebViews.
      }
    }
    return next;
  };

  Compat.getAppearancePreset = function () {
    return Compat.appearancePreset;
  };

  // Apply saved appearance immediately on <html> (and mirror onto <body> once ready).
  Compat.applyAppearancePreset(readStoredAppearance(), false);
  if (document.addEventListener) {
    document.addEventListener("DOMContentLoaded", function () {
      syncAppearanceClasses(document.body, Compat.appearancePreset);
    });
  }

  function loadScript(src, opts) {
    opts = opts || {};
    return new Promise(function (resolve, reject) {
      var el = document.createElement("script");
      el.src = src;
      el.async = false;
      if (opts.module) {
        el.type = "module";
      }
      el.onload = function () {
        resolve(true);
      };
      el.onerror = function () {
        reject(new Error("Failed to load " + src));
      };
      document.head.appendChild(el);
    });
  }

  function activateFallbackOrb() {
    Compat.useFallbackOrb = true;
    root.classList.add("aora-fallback-active");
    var nodes = document.querySelectorAll("aora-bot");
    for (var i = 0; i < nodes.length; i++) {
      nodes[i].setAttribute("hidden", "");
      nodes[i].style.display = "none";
    }
    var wraps = document.querySelectorAll(".aora-fallback");
    for (var j = 0; j < wraps.length; j++) {
      wraps[j].classList.remove("hidden");
      wraps[j].removeAttribute("hidden");
      wraps[j].setAttribute("aria-hidden", "false");
    }
    var hint = document.getElementById("aoraStateHintText");
    if (hint && hint.textContent.indexOf("降级") === -1) {
      hint.textContent = "兼容降级表情球 · idle";
    }
  }

  function waitForAora(timeoutMs) {
    return new Promise(function (resolve) {
      if (!Compat.features.customElements) {
        resolve(false);
        return;
      }
      if (customElements.get("aora-bot")) {
        resolve(true);
        return;
      }
      var settled = false;
      var timer = setTimeout(function () {
        if (!settled) {
          settled = true;
          resolve(!!customElements.get("aora-bot"));
        }
      }, timeoutMs || 2500);
      try {
        customElements.whenDefined("aora-bot").then(function () {
          if (!settled) {
            settled = true;
            clearTimeout(timer);
            resolve(true);
          }
        });
      } catch (err) {
        clearTimeout(timer);
        resolve(false);
      }
    });
  }

  Compat.setFallbackOrbState = function (stateName) {
    var map = {
      idle: "idle",
      listening: "listening",
      thinking: "thinking",
      speaking: "speaking",
      error: "error",
    };
    var cls = map[stateName] || "idle";
    var states = ["state-idle", "state-listening", "state-thinking", "state-speaking", "state-error"];
    var nodes = document.querySelectorAll(".aora-fallback");
    for (var i = 0; i < nodes.length; i++) {
      // Preserve size/visibility classes (e.g. fallback-sm, fallback-xs, hidden).
      for (var s = 0; s < states.length; s++) {
        nodes[i].classList.remove(states[s]);
      }
      nodes[i].classList.add("state-" + cls);
    }
  };

  Compat.markModeCardChecked = function () {
    // :has() fallback — mirror checked radios onto parent .mode-card
    var cards = document.querySelectorAll(".mode-card");
    for (var i = 0; i < cards.length; i++) {
      var input = cards[i].querySelector('input[type="radio"]');
      if (input && input.checked) {
        cards[i].classList.add("is-checked");
      } else {
        cards[i].classList.remove("is-checked");
      }
    }
  };

  Compat.boot = function () {
    Compat.ready = (async function () {
      var canModernBundle =
        Compat.features.privateFields &&
        Compat.features.optionalChaining &&
        Compat.features.nullishCoalescing;

      if (canModernBundle && Compat.features.customElements) {
        try {
          // Prefer classic script; the vendored file is an IIFE bundle, not ESM.
          await loadScript("/static/vendor/aora-bot/aora-bot.js", { module: false });
          Compat.vendors.aora = await waitForAora(3000);
        } catch (err) {
          Compat.vendors.aora = false;
        }
      }

      if (!Compat.vendors.aora) {
        activateFallbackOrb();
      }

      if (canModernBundle) {
        try {
          await loadScript("/static/vendor/swiper/swiper-bundle.min.js");
          Compat.vendors.swiper = typeof global.Swiper === "function";
        } catch (err) {
          Compat.vendors.swiper = false;
        }
        try {
          await loadScript("/static/vendor/chartjs/chart.umd.min.js");
          Compat.vendors.chart = typeof global.Chart === "function";
        } catch (err) {
          Compat.vendors.chart = false;
        }
        try {
          await loadScript("/static/vendor/lucide/lucide.min.js");
          Compat.vendors.lucide = !!(global.lucide && global.lucide.createIcons);
        } catch (err) {
          Compat.vendors.lucide = false;
        }
      }

      Compat.useCssCarousel = !Compat.vendors.swiper;
      Compat.useCssCharts = !Compat.vendors.chart;
      Compat.useTextIcons = !Compat.vendors.lucide;

      if (Compat.useCssCarousel) root.classList.add("css-carousel");
      if (Compat.useCssCharts) root.classList.add("css-charts");
      if (Compat.useTextIcons) root.classList.add("text-icons");

      Compat.applyAppearancePreset(Compat.appearancePreset, false);
      Compat.markModeCardChecked();
      return Compat;
    })();

    return Compat.ready;
  };

  global.LX04Compat = Compat;
})(window);

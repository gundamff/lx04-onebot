/* Shared by the standalone page and the PhoneBox Custom HTML widget. */
(function (root) {
  "use strict";

  function create(stage, bubble, isIdle) {
    var lines = {}, lastLine = {};
    var bubbleTimer = null, greetingScheduled = false, interacted = false;
    var audio = null, resuming = null, gestureSeq = 0, gestureWasIdle = false;

    function showLine(kind) {
      var pool = lines[kind];
      if (!bubble || !Array.isArray(pool) || !pool.length) return;
      var idx = Math.floor(Math.random() * pool.length);
      if (pool.length > 1 && idx === lastLine[kind]) idx = (idx + 1) % pool.length;
      lastLine[kind] = idx;
      bubble.hidden = false;
      bubble.textContent = pool[idx];
      clearTimeout(bubbleTimer);
      bubbleTimer = setTimeout(function () { bubble.hidden = true; }, 4500);
    }

    function setLines(catalogLines) {
      lines = catalogLines || {};
      if (!bubble || greetingScheduled || Object.keys(lines).length === 0) return;
      greetingScheduled = true;
      setTimeout(function () {
        if (interacted || !isIdle()) return;
        var hour = new Date().getHours();
        showLine(hour < 11 ? "greeting_morning" : (hour >= 18 ? "greeting_evening" : "greeting_day"));
      }, 1200);
    }

    function onGesture() {
      interacted = true;
      gestureSeq += 1;
      gestureWasIdle = isIdle();
      if (!gestureWasIdle) return;
      var AudioContext = root.AudioContext || root.webkitAudioContext;
      if (!AudioContext) return;
      // The single-click handler runs after the double-click window. Unlock here,
      // while the WebView still recognizes a real click or key press.
      try {
        if (!audio) audio = new AudioContext();
        if (audio.state === "suspended" && !resuming && typeof audio.resume === "function") {
          resuming = audio.resume();
          if (resuming) {
            resuming.then(function () { resuming = null; }, function () { resuming = null; });
          }
        }
      } catch (_) { /* Audio is optional; the visual feedback still runs. */ }
    }

    function note(hz, at) {
      var tone = audio.createOscillator();
      var gain = audio.createGain();
      tone.frequency.value = hz;
      gain.gain.setValueAtTime(0.001, at);
      gain.gain.linearRampToValueAtTime(0.16, at + 0.008);
      gain.gain.exponentialRampToValueAtTime(0.001, at + 0.095);
      tone.connect(gain);
      gain.connect(audio.destination);
      tone.start(at);
      tone.stop(at + 0.1);
    }

    function tap(doubleTap, lineKind) {
      interacted = true;
      showLine(lineKind);
      // Check both ends of the double-click window: a tap made during TTS
      // must stay silent even if TTS ends before the single tap is confirmed.
      var canSound = gestureWasIdle;
      gestureWasIdle = false;
      if (!canSound || !audio || !isIdle()) return;
      var seq = gestureSeq;
      var deadline = Date.now() + 220;
      function playSound() {
        if (seq !== gestureSeq || Date.now() > deadline || !isIdle() || audio.state !== "running") return;
        try {
          var start = audio.currentTime;
          note(660, start);
          if (doubleTap) note(880, start + 0.085);
        } catch (_) { /* Unsupported or interrupted audio must not break taps. */ }
      }
      if (audio.state === "running") playSound();
      else if (resuming) resuming.then(playSound, function () {});
    }

    if (stage) {
      stage.addEventListener("click", onGesture);
      stage.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter" || ev.key === " ") onGesture();
      });
    }
    return { setLines: setLines, showLine: showLine, tap: tap };
  }

  root.Lx04PetFeedback = { create: create };
})(window);

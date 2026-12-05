"""LX04 wake bridge: supports Path A (audiorecord) and Path B (official_intercept) with LaoAi orb.

Feature switch:
  LX04_ASR_MODE=audiorecord          (default, Path A: WakeSpeechHelper AudioRecord -> /api/asr/chat)
  LX04_ASR_MODE=official_intercept   (Path B: official cloud ASR logcat -> mute native -> orb -> /api/chat -> device TTS)

Path B safety invariants:
  - Never installs Nabu and never changes HOME (MicoLauncher remains system HOME).
  - Never sets stream volume to 0 and never mutes the microphone.
  - Snapshots IAudioService mute state before muting and restores on TTS start/end or 25s watchdog.
  - Never opens DSH tavern unless final ASR text truly contains "酒馆".
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
from concurrent.futures import Future, ThreadPoolExecutor
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from lx04_audio_mute import AudioServiceMuteGuard  # noqa: E402

ADB = os.environ.get("LX04_ADB", r"C:\Users\zhang\AppData\Local\Android\Sdk\platform-tools\adb.exe")
SERIAL = os.environ.get("LX04_SERIAL", "21065/A9NJ92919")
API = os.environ.get("LX04_API", "http://127.0.0.1:8875")
DSH_START = Path(os.environ.get("DSH_START", r"D:\bots\dsh-tavern\start-dsh.ps1"))
PHONEBOX = "net.oxog.phonebox.deskpanel/.MainActivity"
PHONEBOX_PKG = "net.oxog.phonebox.deskpanel"
# After our TTS, remute before returning to PhoneBox; keep muted while cards may autoplay.
POST_TTS_PHONEBOX_MUTE_COOLDOWN_SECONDS = 45.0
POST_TTS_HANGUP_DELAY_SECONDS = 1.2
POST_HANGUP_PREWARM_DELAY_SECONDS = 2.5
FORCE_STOP_RE = re.compile(
    r"Force (?:stopping|stop package).*io\.github\.gundamff\.lx04onebot",
    re.I,
)
PROCESS_DIED_RE = re.compile(
    r"(?:Process|proc).*io\.github\.gundamff\.lx04onebot.*(died|killed)|DeadSystemException.*lx04onebot",
    re.I,
)

ASR_MODE_AUDIORECORD = "audiorecord"
ASR_MODE_OFFICIAL_INTERCEPT = "official_intercept"
VALID_ASR_MODES = (ASR_MODE_AUDIORECORD, ASR_MODE_OFFICIAL_INTERCEPT)

MUTE_HOLD_UNTIL_OUR_TTS = "until_our_tts"
MUTE_HOLD_UNTIL_TTS_DONE = "until_tts_done"
MUTE_HOLD_DISABLED = "disabled"
VALID_MUTE_HOLD_MODES = (MUTE_HOLD_UNTIL_OUR_TTS, MUTE_HOLD_UNTIL_TTS_DONE, MUTE_HOLD_DISABLED)


def normalize_asr_mode(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    if val in VALID_ASR_MODES:
        return val
    return ASR_MODE_AUDIORECORD


def get_asr_mode() -> str:
    return normalize_asr_mode(os.environ.get("LX04_ASR_MODE", ASR_MODE_AUDIORECORD))


def normalize_mute_hold_mode(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    if val in VALID_MUTE_HOLD_MODES:
        return val
    return MUTE_HOLD_UNTIL_OUR_TTS


def get_mute_hold_mode() -> str:
    return normalize_mute_hold_mode(os.environ.get("LX04_MUTE_HOLD_MODE", MUTE_HOLD_UNTIL_OUR_TTS))


ARB_WON = re.compile(r"from\(1\)\s*=\s*MDSPPECH.*?WAKEUP_NORMAL|MDSPPECH.*?WAKEUP_NORMAL", re.I)
WAKE_SPEECH_LINE = re.compile(r"Lx04WakeSpeech\s*:\s*(?P<msg>.+)$")
NATIVE_SPEAK_RE = re.compile(
    r"(?:MICO\.cap.*?SpeechSynthesizer\.Speak|\"namespace\"\s*:\s*\"SpeechSynthesizer\".*?\"name\"\s*:\s*\"Speak\")",
    re.I,
)
SCROLL_TEXT_RE = re.compile(r"ScrollTextActivity", re.I)

# Official MICO logcat patterns (Goldloli-verified on LX04 2.42.118; probe on SP5.5 via probe_sp55_official_asr.py)
_MICO_SPEECH_FINAL_RE = re.compile(r"MSG_ASR_FINAL_RESULT\s*[:=]\s*(?P<payload>.+)$")
_MICO_SPEECH_FINAL_SPACE_RE = re.compile(r"MICO\.speech\b.*?MSG_ASR_FINAL_RESULT\s+(?P<payload>.+)$")
_MICO_CAP_HINT_RE = re.compile(r"(?:MICO\.cap\b|SpeechRecognizer\.RecognizeResult|\"RecognizeResult\")")
_IS_FINAL_TRUE_RE = re.compile(r'(?:"is_final"\s*:\s*true|\bis_final\s*=\s*true)\b', re.I)
_IS_FINAL_FALSE_RE = re.compile(r'(?:"is_final"\s*:\s*false|\bis_final\s*=\s*false)\b', re.I)
_JSON_TEXT_FIELD_RE = re.compile(r'"text"\s*:\s*"(?P<text>(?:\\.|[^"\\])+)"')
_PLAIN_TEXT_EQ_RE = re.compile(r'(?<![A-Za-z_])text\s*=\s*(?P<text>.+?)\s*$')
_SAFE_AUDIO_URL_RE = re.compile(r"^[A-Za-z0-9_./:?&=%-]+$")

ASR_PATTERNS = [
    re.compile(r"MSG_ASR_FINAL_RESULT:\s*(?P<text>.+)$"),
    re.compile(r'"name"\s*:\s*"RecognizeResult".*"is_final"\s*:\s*true.*"text"\s*:\s*"(?P<text>[^"]+)"'),
]

ASR_FINAL_DEDUP_SECONDS = 45.0  # mico_cap + mico_speech often arrive; second can wait on query lock
_CHAT_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="lx04-chat")
_TRAILING_PUNCT_RE = re.compile(r"""[\s"'。．.!！?？、,，]+$""")
_last_text, _last_at, _last_won, _in_call = "", 0.0, 0.0, False
_query_in_flight_text = ""
_device_speech_active = False
_last_ops_assert_at = 0.0
_hangup_timer: threading.Timer | None = None
_post_tts_unmute_timer: threading.Timer | None = None
_warm_timer: threading.Timer | None = None
_last_warm_at = 0.0
_reassert_timer: threading.Timer | None = None
_lock = threading.Lock()
_query_lock = threading.Lock()
_mute_guard: AudioServiceMuteGuard | None = None

_ACTIVE_SPEECH_MARKERS = (
    "start() session=",
    "external_tts start",
    "AudioRecord fallback start",
    "AudioRecord opened",
    "AudioRecord calibrated",
    "AudioRecord speech start",
    "AudioRecord upload",
    "postAudioChat start",
    "postChat start",
    "tts_play start",
    "SpeechRecognizer startListening",
    "SpeechRecognizer onReadyForSpeech",
    "SpeechRecognizer onBeginningOfSpeech",
)

_TTS_DONE_MARKERS = (
    "tts_play completed",
    "tts_play error",
    "tts_play setup failed",
)

_SPEECH_ERROR_MARKERS = (
    "no audible speech detected",
    "AudioRecord abort",
    "RECORD_AUDIO permission missing",
    "AudioRecord unavailable after retries",
    "AudioRecord fallback failed",
    "postAudioChat failed",
    "postAudioChat HTTP error",
    "postChat failed",
    "postChat HTTP error",
    "SpeechRecognizer onResults empty",
    "SpeechRecognizer user-visible error",
)

_AUDIO_URL_PRESENT_RE = re.compile(r"\baudio=\S+")


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def adb(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [ADB, "-s", SERIAL, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def get_mute_guard() -> AudioServiceMuteGuard:
    global _mute_guard
    if _mute_guard is None:
        _mute_guard = AudioServiceMuteGuard(adb_runner=adb, log_fn=lambda m: log(f"audio-mute: {m}"))
    return _mute_guard


def set_mute_guard(guard: AudioServiceMuteGuard | None) -> None:
    global _mute_guard
    _mute_guard = guard


def assert_takeover_ops() -> None:
    global _last_ops_assert_at
    cmd = (
        "cmd appops set com.xiaomi.micolauncher PLAY_AUDIO ignore; "
        "cmd appops set com.xiaomi.micolauncher SYSTEM_ALERT_WINDOW ignore; "
        f"cmd appops set {PHONEBOX_PKG} PLAY_AUDIO ignore; "
        "cmd appops set io.github.gundamff.lx04onebot SYSTEM_ALERT_WINDOW allow; "
        "pm grant io.github.gundamff.lx04onebot android.permission.RECORD_AUDIO"
    )
    adb("shell", cmd)
    _last_ops_assert_at = time.time()


def _assert_takeover_ops_async(min_interval_seconds: float = 30.0) -> None:
    now = time.time()
    if now - _last_ops_assert_at < min_interval_seconds:
        return

    def _run() -> None:
        try:
            assert_takeover_ops()
        except Exception as exc:
            log(f"takeover ops refresh failed: {exc}")

    threading.Thread(target=_run, name="lx04-takeover-ops", daemon=True).start()


def api_json(path: str, payload: dict[str, Any] | None = None, *, api_base: str | None = None) -> dict[str, Any]:
    base = (api_base or API).rstrip("/")
    data = None
    headers: dict[str, str] = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(
        base + path,
        data=data,
        headers=headers,
        method="POST" if data is not None else "GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace").strip()
        detail = body or str(exc) or repr(exc)
        try:
            parsed = json.loads(body)
            if isinstance(parsed, dict) and parsed.get("error"):
                detail = str(parsed["error"])
        except Exception:
            pass
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from exc


def set_orb(
    state: str,
    subtitle: str,
    *,
    api_base: str | None = None,
    user_text: str | None = None,
    clear_captions: bool = False,
    turn_source: str | None = None,
) -> None:
    payload: dict[str, Any] = {"state": state, "subtitle": subtitle}
    if clear_captions or state == "listening" or (state == "idle" and not subtitle):
        payload["clear_captions"] = True
        payload["user_text"] = "" if user_text is None else user_text
    elif user_text is not None:
        payload["user_text"] = user_text
    elif state == "error":
        payload["user_text"] = ""
        if turn_source is None and "没听清" in subtitle:
            payload["turn_source"] = "stt_empty"
    if turn_source is not None:
        payload["turn_source"] = turn_source
    try:
        api_json("/api/orb/state", payload, api_base=api_base)
    except Exception as exc:
        log(f"orb state failed: {exc or repr(exc)}")



def _cancel_post_tts_unmute_timer() -> None:
    global _post_tts_unmute_timer
    with _lock:
        if _post_tts_unmute_timer is not None:
            _post_tts_unmute_timer.cancel()
            _post_tts_unmute_timer = None


def _schedule_post_tts_unmute(delay_seconds: float) -> None:
    """Keep master_mute after hangup so PhoneBox/official delayed audio stays silent."""
    global _post_tts_unmute_timer

    def _unmute() -> None:
        try:
            get_mute_guard().release(reason="post_tts_phonebox_cooldown")
            log(f"post-tts PhoneBox mute cooldown ended ({delay_seconds:.0f}s)")
        except Exception as exc:
            log(f"post-tts unmute failed: {exc}")

    with _lock:
        if _post_tts_unmute_timer is not None:
            _post_tts_unmute_timer.cancel()
        timer = threading.Timer(delay_seconds, _unmute)
        timer.daemon = True
        _post_tts_unmute_timer = timer
        timer.start()


def _device_local_mute(reason: str = "host") -> None:
    """Goldloli-style: ask the on-device LocalAudioGate to master-mute (no dumpsys)."""
    try:
        adb(
            "shell",
            "am",
            "start-foreground-service",
            "-a",
            "io.github.gundamff.lx04onebot.ACTION_AUDIO_MUTE",
            "-n",
            "io.github.gundamff.lx04onebot/.KioskKeepAliveService",
            "--es",
            "reason",
            reason[:40],
        )
        log(f"device LocalAudioGate mute requested ({reason})")
    except Exception as exc:
        log(f"device LocalAudioGate mute failed: {exc}")


def _device_local_restore(reason: str = "host") -> None:
    try:
        adb(
            "shell",
            "am",
            "start-foreground-service",
            "-a",
            "io.github.gundamff.lx04onebot.ACTION_AUDIO_RESTORE",
            "-n",
            "io.github.gundamff.lx04onebot/.KioskKeepAliveService",
            "--es",
            "reason",
            reason[:40],
        )
        log(f"device LocalAudioGate restore requested ({reason})")
    except Exception as exc:
        log(f"device LocalAudioGate restore failed: {exc}")


def _dismiss_official_speech_ui() -> None:
    """Push orb over ScrollTextActivity and send BACK so stock TTS UI loses focus."""
    try:
        _launch_orb_activity(asr_mode=ASR_MODE_OFFICIAL_INTERCEPT)
    except Exception as exc:
        log(f"dismiss speech ui orb launch failed: {exc}")
    try:
        adb("shell", "input", "keyevent", "KEYCODE_BACK")
    except Exception as exc:
        log(f"dismiss speech ui BACK failed: {exc}")


def _suppress_competing_playback() -> None:
    """Best-effort pause/ignore other players before/while our TTS (Path B)."""
    _suppress_phonebox_audio()
    try:
        adb(
            "shell",
            "cmd appops set com.xiaomi.micolauncher PLAY_AUDIO ignore; "
            "cmd media_session dispatch pause",
        )
    except Exception as exc:
        log(f"suppress competing playback failed: {exc}")


def _suppress_phonebox_audio() -> None:
    """Best-effort: deny PhoneBox PLAY_AUDIO so card autoplay cannot speak after hangup."""
    try:
        adb("shell", f"cmd appops set {PHONEBOX_PKG} PLAY_AUDIO ignore")
    except Exception as exc:
        log(f"PhoneBox PLAY_AUDIO ignore failed: {exc}")


def _cancel_hangup_timer() -> None:
    global _hangup_timer
    with _lock:
        if _hangup_timer is not None:
            _hangup_timer.cancel()
            _hangup_timer = None


def _cancel_reassert_timer() -> None:
    global _reassert_timer
    with _lock:
        if _reassert_timer is not None:
            _reassert_timer.cancel()
            _reassert_timer = None


def _schedule_hangup(
    delay_seconds: float = 12.0,
    *,
    use_adb: bool = True,
    api_base: str | None = None,
) -> None:
    global _hangup_timer
    with _lock:
        if _hangup_timer is not None:
            _hangup_timer.cancel()
        timer = threading.Timer(
            delay_seconds,
            hangup_to_standby,
            kwargs={"use_adb": use_adb, "api_base": api_base},
        )
        timer.daemon = True
        _hangup_timer = timer
        timer.start()


def _launch_orb_activity(*, asr_mode: str = ASR_MODE_AUDIORECORD, tts_audio_url: str = "") -> None:
    args: list[str] = [
        "shell",
        "am",
        "start",
        "-a",
        "io.github.gundamff.lx04onebot.ACTION_PLAY_TTS"
        if tts_audio_url
        else "io.github.gundamff.lx04onebot.ACTION_RETURN_TO_ORB",
        "-n",
        "io.github.gundamff.lx04onebot/.MainActivity",
        "--es",
        "stage",
        "orb",
    ]
    if normalize_asr_mode(asr_mode) == ASR_MODE_OFFICIAL_INTERCEPT:
        args.extend(["--es", "asr_mode", ASR_MODE_OFFICIAL_INTERCEPT, "--ez", "skip_wake_speech", "true"])
    if tts_audio_url:
        args.extend(["--es", "tts_audio_url", tts_audio_url])
    adb(*args)


def _schedule_orb_front_reassert(delay_seconds: float = 0.4, *, asr_mode: str = ASR_MODE_OFFICIAL_INTERCEPT) -> None:
    """Re-assert LaoAi orb to front shortly after ASR final so stock conversation UI never sticks on top."""
    global _reassert_timer

    def _reassert() -> None:
        if not _in_call:
            return
        try:
            _launch_orb_activity(asr_mode=asr_mode)
        except Exception as exc:
            log(f"orb foreground re-assert failed: {exc}")

    with _lock:
        if _reassert_timer is not None:
            _reassert_timer.cancel()
        timer = threading.Timer(delay_seconds, _reassert)
        timer.daemon = True
        _reassert_timer = timer
        timer.start()


def show_orb(
    *,
    use_adb: bool = True,
    api_base: str | None = None,
    asr_mode: str | None = None,
    force_front: bool = False,
) -> None:
    global _in_call, _last_ops_assert_at
    eff_mode = normalize_asr_mode(asr_mode) if asr_mode is not None else get_asr_mode()
    _cancel_hangup_timer()
    _in_call = True
    # Clear stale captions on the server BEFORE bringing MainActivity to front
    # so the orb WebView never polls a stale user line from an earlier turn.
    set_orb("listening", "我在", api_base=api_base)
    if use_adb:
        # Launch MainActivity orb IMMEDIATELY on wake (do not block on appops/pm grant before am start).
        _launch_orb_activity(asr_mode=eff_mode)
        if force_front and (time.time() - _last_ops_assert_at >= 2.0):
            _last_ops_assert_at = 0.0
        _assert_takeover_ops_async()


def play_tts_on_device(
    audio_url: str,
    *,
    use_adb: bool = True,
    asr_mode: str = ASR_MODE_OFFICIAL_INTERCEPT,
) -> bool:
    """Bring LaoAi orb to front and play TTS audio_url via Android MediaPlayer (no AudioRecord)."""
    cleaned = (audio_url or "").strip()
    if not cleaned or not _SAFE_AUDIO_URL_RE.match(cleaned):
        return False
    if not use_adb:
        return True
    _launch_orb_activity(asr_mode=asr_mode, tts_audio_url=cleaned)
    return True


def hangup_to_standby(
    *,
    use_adb: bool = True,
    api_base: str | None = None,
    force: bool = False,
    keep_mute_for_phonebox: bool | None = None,
) -> bool:
    global _in_call, _device_speech_active
    with _lock:
        if not force and _device_speech_active:
            log("hangup skipped: device speech session active")
            return False
    _cancel_hangup_timer()
    _cancel_reassert_timer()
    _in_call = False
    _device_speech_active = False
    hold_mute = keep_mute_for_phonebox
    if hold_mute is None:
        hold_mute = get_asr_mode() == ASR_MODE_OFFICIAL_INTERCEPT
    if use_adb and hold_mute:
        # Remute BEFORE PhoneBox resumes so delayed official/card audio cannot speak.
        _suppress_phonebox_audio()
        try:
            get_mute_guard().acquire(reason="hangup_before_phonebox")
        except Exception as exc:
            log(f"hangup remute failed: {exc}")
        _schedule_post_tts_unmute(POST_TTS_PHONEBOX_MUTE_COOLDOWN_SECONDS)
    elif _mute_guard is not None and not hold_mute:
        _mute_guard.release(reason="hangup_to_standby")
    if use_adb:
        adb(
            "shell",
            "am",
            "start-foreground-service",
            "-a",
            "io.github.gundamff.lx04onebot.action.HIDE_CONVERSATION_OVERLAY",
            "-n",
            "io.github.gundamff.lx04onebot/.KioskKeepAliveService",
        )
        adb("shell", "am", "start", "-n", PHONEBOX)
        if hold_mute:
            log(
                f"hangup -> PhoneBox under mute cooldown "
                f"{POST_TTS_PHONEBOX_MUTE_COOLDOWN_SECONDS:.0f}s"
            )
        # Re-warm LX04 process so Mico UNWAKEUP force-stop does not leave us cold next wake.
        _schedule_ensure_process_warm(
            POST_HANGUP_PREWARM_DELAY_SECONDS,
            asr_mode=ASR_MODE_OFFICIAL_INTERCEPT if hold_mute else get_asr_mode(),
            reason="post_hangup",
        )
    set_orb("idle", "", api_base=api_base)
    return True


def handle_wake_speech_event(
    ws_msg: str,
    *,
    use_adb: bool = True,
    api_base: str | None = None,
) -> str:
    """Mirror Lx04WakeSpeech logcat lines and manage orb hangup safely around active speech."""
    global _device_speech_active
    log(f"device speech: {ws_msg}")

    if any(marker in ws_msg for marker in _ACTIVE_SPEECH_MARKERS):
        with _lock:
            _device_speech_active = True
        _cancel_hangup_timer()
        return "active"

    if "postAudioChat ok" in ws_msg or "postChat ok" in ws_msg:
        if "handled=false" in ws_msg:
            with _lock:
                _device_speech_active = False
            _schedule_hangup(5.0, use_adb=use_adb, api_base=api_base)
            return "error_hangup"
        if _AUDIO_URL_PRESENT_RE.search(ws_msg):
            # TTS audio is about to play; keep orb up until tts_play finishes.
            with _lock:
                _device_speech_active = True
            _cancel_hangup_timer()
            return "active"
        with _lock:
            _device_speech_active = False
        _schedule_hangup(8.0, use_adb=use_adb, api_base=api_base)
        return "completed_hangup"

    if any(marker in ws_msg for marker in _TTS_DONE_MARKERS):
        with _lock:
            _device_speech_active = False
        if get_asr_mode() == ASR_MODE_OFFICIAL_INTERCEPT:
            # Our MediaPlayer finished; remute immediately so buffered official/PhoneBox
            # audio cannot start during the brief gap before hangup.
            _suppress_phonebox_audio()
            try:
                get_mute_guard().acquire(reason="tts_done_remute")
            except Exception as exc:
                log(f"tts_done remute failed: {exc}")
            _schedule_hangup(
                POST_TTS_HANGUP_DELAY_SECONDS,
                use_adb=use_adb,
                api_base=api_base,
            )
        else:
            if _mute_guard is not None:
                _mute_guard.release(reason="tts_done")
            _schedule_hangup(6.0, use_adb=use_adb, api_base=api_base)
        return "completed_hangup"

    if any(marker in ws_msg for marker in _SPEECH_ERROR_MARKERS):
        with _lock:
            _device_speech_active = False
        if _mute_guard is not None:
            _mute_guard.release(reason="speech_error")
        if (
            "no audible speech detected" in ws_msg
            or "AudioRecord abort" in ws_msg
            or "onResults empty" in ws_msg
            or "user-visible error" in ws_msg
        ):
            set_orb("error", "没听清，请再说一次", api_base=api_base)
        _schedule_hangup(5.0, use_adb=use_adb, api_base=api_base)
        return "error_hangup"

    if "stop() sessionSeq=" in ws_msg:
        with _lock:
            _device_speech_active = False
        return "stopped"

    return "info"


def maybe_open_tavern(text: str) -> bool:
    """Launch DSH tavern ONLY when ASR text truly contains '酒馆'."""
    cleaned = (text or "").strip()
    if not cleaned or "酒馆" not in cleaned:
        return False
    if not DSH_START.is_file():
        return False
    log("Launching DSH...")
    subprocess.Popen(
        ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(DSH_START), "start"],
        cwd=str(DSH_START.parent),
    )
    return True


def _extract_text_from_json_obj(obj: Any) -> str | None:
    if not isinstance(obj, dict):
        return None
    # Direct text field
    if isinstance(obj.get("text"), str) and obj["text"].strip():
        return obj["text"].strip()
    # results: [{"text": "..."}]
    results = obj.get("results")
    if isinstance(results, list):
        for item in results:
            if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip():
                return item["text"].strip()
    # Nested payload
    payload = obj.get("payload")
    if isinstance(payload, dict):
        return _extract_text_from_json_obj(payload)
    return None


def _is_final_recognize_result_obj(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    header = obj.get("header")
    payload = obj.get("payload")
    if isinstance(header, dict):
        name = str(header.get("name", ""))
        if name and name != "RecognizeResult":
            return False
    elif "name" in obj and str(obj.get("name", "")) != "RecognizeResult":
        return False

    if isinstance(payload, dict) and "is_final" in payload:
        return payload.get("is_final") is True
    if "is_final" in obj:
        return obj.get("is_final") is True
    return False


def _try_parse_embedded_json(line: str) -> dict[str, Any] | None:
    start = line.find("{")
    end = line.rfind("}")
    if start < 0 or end <= start:
        return None
    candidate = line[start : end + 1]
    try:
        parsed = json.loads(candidate)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def extract_asr_event(line: str) -> tuple[str, str] | None:
    """Extract (source, final_text) from official MICO.cap / MICO.speech logcat lines.

    Supported official patterns:
      1. MICO.speech: MSG_ASR_FINAL_RESULT: <text> (or = / space / JSON payload)
      2. MICO.cap: SpeechRecognizer.RecognizeResult with is_final=true
    Partial results (is_final=false) are strictly ignored.
    """
    if not line:
        return None

    # 1. MICO.speech MSG_ASR_FINAL_RESULT
    m_sp = _MICO_SPEECH_FINAL_RE.search(line) or _MICO_SPEECH_FINAL_SPACE_RE.search(line)
    if m_sp:
        raw_payload = m_sp.group("payload").strip()
        if raw_payload.startswith("{"):
            parsed = _try_parse_embedded_json(raw_payload)
            if parsed is not None:
                extracted = _extract_text_from_json_obj(parsed)
                if extracted:
                    return ("mico_speech", extracted)
        cleaned = raw_payload.strip().strip('"').strip("'")
        if cleaned:
            return ("mico_speech", cleaned)
        return None

    # 2. MICO.cap SpeechRecognizer.RecognizeResult with is_final=true
    if _MICO_CAP_HINT_RE.search(line) and "RecognizeResult" in line:
        parsed = _try_parse_embedded_json(line)
        if parsed is not None:
            if not _is_final_recognize_result_obj(parsed):
                return None
            extracted = _extract_text_from_json_obj(parsed)
            if extracted:
                return ("mico_cap", extracted)
            return None

        # Non-JSON / truncated line fallback (still requires explicit is_final=true)
        if _IS_FINAL_FALSE_RE.search(line) or not _IS_FINAL_TRUE_RE.search(line):
            return None
        m_txt = _JSON_TEXT_FIELD_RE.search(line)
        if m_txt:
            raw_str = m_txt.group("text")
            try:
                decoded = json.loads(f'"{raw_str}"').strip()
            except json.JSONDecodeError:
                decoded = raw_str.strip()
            if decoded:
                return ("mico_cap", decoded)
        # Goldloli / SP5.5 plain form: RecognizeResult is_final=true text=今天天气怎么样
        m_plain = _PLAIN_TEXT_EQ_RE.search(line)
        if m_plain:
            decoded = m_plain.group("text").strip().strip('"').strip("'")
            if decoded:
                return ("mico_cap", decoded)

    return None


def extract_text(line: str) -> str | None:
    ev = extract_asr_event(line)
    if ev is not None:
        return ev[1]
    for pat in ASR_PATTERNS:
        m = pat.search(line)
        if m:
            return m.group("text").strip().strip('"')
    return None


def extract_wake_speech_log(line: str) -> str | None:
    m = WAKE_SPEECH_LINE.search(line)
    if not m:
        return None
    return m.group("msg").strip()


def handle_query(
    text: str,
    *,
    use_adb: bool = True,
    schedule_hangup: bool = True,
    api_base: str | None = None,
    bypass_dedup: bool = False,
    asr_mode: str | None = None,
    mute_hold_mode: str | None = None,
    asr_source: str = "official_asr",
) -> dict[str, Any] | None:
    global _last_text, _last_at, _device_speech_active, _query_in_flight_text
    text = text.strip().strip('"')
    if not text:
        return None

    eff_mode = normalize_asr_mode(asr_mode) if asr_mode is not None else get_asr_mode()
    eff_hold = normalize_mute_hold_mode(mute_hold_mode) if mute_hold_mode is not None else get_mute_hold_mode()
    now = time.time()
    # Normalize lightly so "今日天气" / "今日天气。" still collide.
    dedup_key = _TRAILING_PUNCT_RE.sub("", text)
    with _lock:
        if not bypass_dedup:
            same_recent = (
                dedup_key
                and dedup_key == _TRAILING_PUNCT_RE.sub("", _last_text)
                and now - _last_at < ASR_FINAL_DEDUP_SECONDS
            )
            same_in_flight = bool(_query_in_flight_text) and dedup_key == _TRAILING_PUNCT_RE.sub(
                "", _query_in_flight_text
            )
            if same_recent or same_in_flight:
                log(
                    f"ASR final deduped ({asr_source}): {text} "
                    f"(recent={same_recent} in_flight={same_in_flight} window={ASR_FINAL_DEDUP_SECONDS:.0f}s)"
                )
                return None
        _last_text, _last_at = text, now
        _query_in_flight_text = text

    log(f"ASR final ({asr_source}, mode={eff_mode}): {text}")
    t_final = time.perf_counter()

    # Path B single-channel: device LocalAudioGate FIRST (on-box service call),
    # host acquire_fast as backup, then chat immediately. ScrollText dismiss is async.
    mute_active = False
    if eff_mode == ASR_MODE_OFFICIAL_INTERCEPT and use_adb and eff_hold != MUTE_HOLD_DISABLED:
        _device_local_mute(f"asr_final:{asr_source}")
        try:
            adb(
                "shell",
                "cmd appops set com.xiaomi.micolauncher PLAY_AUDIO ignore",
            )
        except Exception:
            pass
        mute_res = get_mute_guard().acquire_fast(reason=f"asr_final:{asr_source}")
        mute_active = mute_res.ok
        _cancel_post_tts_unmute_timer()
        threading.Thread(
            target=lambda: (_suppress_competing_playback(), None),
            name="lx04-suppress",
            daemon=True,
        ).start()

    tavern_launched = maybe_open_tavern(text)
    payload = f"{text}（已在电脑尝试启动 DSH 酒馆）" if tavern_launched else text
    chat_fut: Future = _CHAT_EXECUTOR.submit(
        lambda: api_json(
            "/api/chat",
            {"text": payload, "play_on_host_speaker": False},
            api_base=api_base,
        )
    )
    log(f"chat submitted after device+host mute text={text[:40]}")

    # Switch UI to LaoAi orb (clear stale captions first), then set thinking state with final text.
    show_orb(
        use_adb=use_adb,
        api_base=api_base,
        asr_mode=eff_mode,
        force_front=(eff_mode == ASR_MODE_OFFICIAL_INTERCEPT),
    )
    if eff_mode == ASR_MODE_OFFICIAL_INTERCEPT and use_adb:
        _schedule_orb_front_reassert(0.4, asr_mode=eff_mode)

    set_orb("thinking", "", api_base=api_base, user_text=text, turn_source=asr_source)
    res: dict[str, Any] | None = None
    audio_url = ""
    try:
        res = chat_fut.result()
        reply_text = str(res.get("reply_text") or "")
        audio_url = str(res.get("audio_url") or "").strip()
        chat_s = time.perf_counter() - t_final
        log(
            f"OneBot ok src={res.get('reply_source')} reply={reply_text[:100]} "
            f"audio={audio_url or 'none'} chat_wait_s={chat_s:.2f} "
            f"tts={res.get('tts_provider','')}"
        )

        if eff_mode == ASR_MODE_OFFICIAL_INTERCEPT and audio_url:
            # Keep master_mute held. Device MediaPlayer uses STREAM_ALARM so our reply
            # can still be heard while stock Speak stays silenced (avoids 叠音).
            _suppress_competing_playback()
            try:
                get_mute_guard().bump_watchdog(reason="before_our_tts_play")
            except Exception:
                pass
            _device_local_mute("before_our_tts")
            if mute_active:
                log("single_channel: device_mute+STREAM_ALARM (stock Speak held)")
            with _lock:
                _device_speech_active = True
            set_orb("speaking", reply_text, api_base=api_base, user_text=payload, turn_source=asr_source)
            play_tts_on_device(audio_url, use_adb=use_adb, asr_mode=eff_mode)
            if schedule_hangup:
                # Safety fallback if tts_play completed logcat line isn't seen (e.g., WebView fallback).
                _schedule_hangup(25.0, use_adb=use_adb, api_base=api_base)
            return res

        set_orb("speaking", reply_text, api_base=api_base, user_text=payload, turn_source=asr_source)
    except Exception as exc:
        err_msg = str(exc) or repr(exc)
        log(f"chat failed: {err_msg}")
        set_orb("error", err_msg, api_base=api_base, user_text="")
        res = {"handled": False, "error": err_msg, "user_text": text}
    finally:
        with _lock:
            if _query_in_flight_text == text:
                _query_in_flight_text = ""
        # Path B: keep mute through device TTS (STREAM_ALARM); remute/hangup handlers own release.
        if mute_active and not (
            eff_mode == ASR_MODE_OFFICIAL_INTERCEPT
            and audio_url
            and eff_hold in (MUTE_HOLD_UNTIL_OUR_TTS, MUTE_HOLD_UNTIL_TTS_DONE)
        ):
            get_mute_guard().release(reason="handle_query_done")

    if schedule_hangup:
        _schedule_hangup(12.0, use_adb=use_adb, api_base=api_base)
    return res



def _cancel_warm_timer() -> None:
    global _warm_timer
    with _lock:
        if _warm_timer is not None:
            _warm_timer.cancel()
            _warm_timer = None


def ensure_process_warm(*, asr_mode: str | None = None, reason: str = "warm") -> None:
    """Keep LX04 process resident after Mico force-stop / hangup so next orb is not a cold start.

    Launches KioskKeepAliveService and a prewarm MainActivity, then returns to PhoneBox.
    Does not change HOME and does not install Nabu.
    """
    global _last_warm_at, _device_speech_active
    now = time.time()
    with _lock:
        if now - _last_warm_at < 8.0:
            return
        _last_warm_at = now
        speech_was_active = _device_speech_active
        if reason.startswith("force_stop"):
            _device_speech_active = False
    mode = normalize_asr_mode(asr_mode) if asr_mode is not None else get_asr_mode()
    try:
        log(f"ensure_process_warm ({reason})")
        if mode == ASR_MODE_OFFICIAL_INTERCEPT:
            _suppress_competing_playback()
            try:
                get_mute_guard().acquire(reason=f"warm_{reason}")
            except Exception as exc:
                log(f"warm remute failed: {exc}")
            _schedule_post_tts_unmute(POST_TTS_PHONEBOX_MUTE_COOLDOWN_SECONDS)
        adb(
            "shell",
            "am",
            "start-foreground-service",
            "-n",
            "io.github.gundamff.lx04onebot/.KioskKeepAliveService",
        )
        # Wake display lightly so next RETURN_TO_ORB does less sleep→wake work.
        adb("shell", "input", "keyevent", "KEYCODE_WAKEUP")
        args = [
            "shell",
            "am",
            "start",
            "-n",
            "io.github.gundamff.lx04onebot/.MainActivity",
            "--es",
            "stage",
            "orb",
            "--ez",
            "prewarm",
            "true",
        ]
        if mode == ASR_MODE_OFFICIAL_INTERCEPT:
            args.extend(["--es", "asr_mode", ASR_MODE_OFFICIAL_INTERCEPT, "--ez", "skip_wake_speech", "true"])
        adb(*args)
        time.sleep(1.6 if (speech_was_active or reason.startswith("force_stop")) else 0.8)
        adb("shell", "am", "start", "-n", PHONEBOX)
        log(f"ensure_process_warm done ({reason}) -> PhoneBox")
    except Exception as exc:
        log(f"ensure_process_warm failed ({reason}): {exc}")


def _schedule_ensure_process_warm(delay_seconds: float, *, asr_mode: str | None = None, reason: str = "scheduled") -> None:
    global _warm_timer

    def _run() -> None:
        ensure_process_warm(asr_mode=asr_mode, reason=reason)

    with _lock:
        if _warm_timer is not None:
            _warm_timer.cancel()
        timer = threading.Timer(delay_seconds, _run)
        timer.daemon = True
        _warm_timer = timer
        timer.start()


def prewarm_orb(*, asr_mode: str = ASR_MODE_AUDIORECORD) -> None:
    """Cold-start MainActivity/WebView once, then bounce back to PhoneBox so first wake is warm."""
    try:
        log(f"prewarm: launch orb activity (asr_mode={asr_mode})")
        args = [
            "shell",
            "am",
            "start",
            "-n",
            "io.github.gundamff.lx04onebot/.MainActivity",
            "--es",
            "stage",
            "orb",
            "--ez",
            "prewarm",
            "true",
        ]
        if normalize_asr_mode(asr_mode) == ASR_MODE_OFFICIAL_INTERCEPT:
            args.extend(["--es", "asr_mode", ASR_MODE_OFFICIAL_INTERCEPT, "--ez", "skip_wake_speech", "true"])
        adb(*args)
        time.sleep(2.5)
        # Return to PhoneBox without showing 老爱桌面 pill
        adb("shell", "am", "start", "-n", PHONEBOX)
        log("prewarm: back to PhoneBox")
    except Exception as exc:
        log(f"prewarm failed: {exc}")


def main(argv: list[str] | None = None) -> int:
    global _last_won, API
    parser = argparse.ArgumentParser(description="LX04 mode2 wake bridge (Path A audiorecord / Path B official_intercept)")
    parser.add_argument("--api", default=API, help="lx04-onebot HTTP base URL (default: LX04_API)")
    parser.add_argument(
        "--asr-mode",
        default=get_asr_mode(),
        choices=VALID_ASR_MODES,
        help="ASR mode: audiorecord (Path A default) or official_intercept (Path B)",
    )
    parser.add_argument(
        "--mute-backend",
        default=os.environ.get("LX04_AUDIO_MUTE_BACKEND", "auto"),
        choices=("auto", "master_mute", "stream_music_mute", "disabled"),
        help="IAudioService playback mute backend for Path B (default: auto)",
    )
    parser.add_argument(
        "--mute-hold-mode",
        default=get_mute_hold_mode(),
        choices=VALID_MUTE_HOLD_MODES,
        help="When to unmute in Path B: until_our_tts (default), until_tts_done, or disabled",
    )
    parser.add_argument(
        "--mute-watchdog",
        type=float,
        default=float(os.environ.get("LX04_MUTE_WATCHDOG_SEC", "90")),
        help="Max seconds to hold IAudioService mute before automatic restore (default: 90)",
    )
    parser.add_argument(
        "--simulate-asr",
        default="",
        help="Simulate a single wake ASR utterance through handle_query() and exit.",
    )
    parser.add_argument(
        "--no-adb",
        action="store_true",
        help="Skip ADB commands (useful with --simulate-asr for host-only verification).",
    )
    args = parser.parse_args(argv)
    API = args.api.rstrip("/")
    asr_mode = normalize_asr_mode(args.asr_mode)
    mute_hold_mode = normalize_mute_hold_mode(args.mute_hold_mode)
    require_arb_won = os.environ.get("LX04_INTERCEPT_REQUIRE_ARB_WON", "1").strip().lower() not in {"0", "false", "no"}

    # Path B keeps mute through our TTS. Device MediaPlayer uses STREAM_ALARM so
    # replies can remain audible under master_mute (LX04 probe: stream_music_mute
    # does not flip dumpsys; prefer master_mute / auto).
    mute_backend = args.mute_backend
    if asr_mode == ASR_MODE_OFFICIAL_INTERCEPT and mute_backend == "auto":
        mute_backend = "master_mute"
        log("Path B: mute_backend auto -> master_mute (STREAM_ALARM TTS under keep-mute)")

    set_mute_guard(
        AudioServiceMuteGuard(
            adb_runner=adb,
            backend=mute_backend,
            watchdog_seconds=args.mute_watchdog,
            log_fn=lambda m: log(f"audio-mute: {m}"),
        )
    )

    if args.simulate_asr:
        res = handle_query(
            args.simulate_asr,
            use_adb=not args.no_adb,
            schedule_hangup=False,
            api_base=API,
            bypass_dedup=True,
            asr_mode=asr_mode,
            mute_hold_mode=mute_hold_mode,
            asr_source="simulate_asr",
        )
        if not res or res.get("error") or not res.get("handled", False):
            log(f"simulate-asr FAILED: {res}")
            return 1
        log(f"simulate-asr OK: reply={(res.get('reply_text') or '')[:120]}")
        return 0

    log(
        f"wake bridge start serial={SERIAL} api={API} asr_mode={asr_mode} "
        f"mute_backend={mute_backend} mute_hold={mute_hold_mode} watchdog={args.mute_watchdog:.0f}s"
    )
    assert_takeover_ops()
    prewarm_orb(asr_mode=asr_mode)
    try:
        adb("logcat", "-c")
        log("logcat cleared (avoid replaying buffered Speak/ScrollText/ASR)")
    except Exception as exc:
        log(f"logcat -c failed: {exc}")
    proc = subprocess.Popen(
        [ADB, "-s", SERIAL, "logcat", "-v", "threadtime"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    assert proc.stdout

    def _dispatch_query(q_text: str, q_source: str) -> None:
        with _query_lock:
            handle_query(
                q_text,
                use_adb=True,
                schedule_hangup=True,
                api_base=API,
                asr_mode=asr_mode,
                mute_hold_mode=mute_hold_mode,
                asr_source=q_source,
            )

    try:
        for line in proc.stdout:
            if ARB_WON.search(line):
                if time.time() - _last_won > 1.2:
                    log(f"arbitration WON -> orb (asr_mode={asr_mode})")
                    if asr_mode == ASR_MODE_OFFICIAL_INTERCEPT:
                        # Device mute at wake (primary), host fast-mute backup.
                        try:
                            _device_local_mute("arb_won")
                            get_mute_guard().acquire_fast(reason="arb_won")
                            _cancel_post_tts_unmute_timer()
                            adb(
                                "shell",
                                "cmd appops set com.xiaomi.micolauncher PLAY_AUDIO ignore",
                            )
                        except Exception as exc:
                            log(f"arb_won fast-mute failed: {exc}")
                    try:
                        adb("shell", "input", "keyevent", "KEYCODE_WAKEUP")
                        # Best-effort dismiss lock UI so orb is not blocked behind LockScreen.
                        adb("shell", "wm", "dismiss-keyguard")
                    except Exception:
                        pass
                    show_orb(use_adb=True, api_base=API, asr_mode=asr_mode, force_front=True)
                _last_won = time.time()

            if asr_mode == ASR_MODE_OFFICIAL_INTERCEPT and (
                NATIVE_SPEAK_RE.search(line) or SCROLL_TEXT_RE.search(line)
            ):
                in_wake_window = (time.time() - _last_won < 60.0) or _in_call
                if not in_wake_window:
                    continue
                global _last_scroll_suppress_at
                now_sc = time.time()
                if now_sc - _last_scroll_suppress_at < 3.0:
                    continue
                _last_scroll_suppress_at = now_sc
                kind = "ScrollText" if SCROLL_TEXT_RE.search(line) else "Speak"
                log(f"native {kind} observed -> device+host mute (rate-limited)")
                try:
                    _device_local_mute(f"native_{kind.lower()}")
                    get_mute_guard().acquire_fast(reason=f"native_{kind.lower()}")
                    _cancel_post_tts_unmute_timer()
                except Exception as exc:
                    log(f"native {kind} remute failed: {exc}")
                threading.Thread(
                    target=lambda: (_suppress_competing_playback(), _dismiss_official_speech_ui()),
                    name="lx04-dismiss-scroll",
                    daemon=True,
                ).start()

            if FORCE_STOP_RE.search(line) or PROCESS_DIED_RE.search(line):
                log(f"LX04 process stop observed -> ensure_process_warm: {line.strip()[:160]}")
                threading.Thread(
                    target=ensure_process_warm,
                    kwargs={"asr_mode": asr_mode, "reason": "force_stop_watch"},
                    name="lx04-warm-after-force-stop",
                    daemon=True,
                ).start()

            ws_msg = extract_wake_speech_log(line)
            if ws_msg:
                handle_wake_speech_event(ws_msg, use_adb=True, api_base=API)

            asr_ev = extract_asr_event(line)
            if asr_ev:
                src_tag, text = asr_ev
                in_wake_window = (time.time() - _last_won < 60.0) or _in_call
                if in_wake_window or not require_arb_won:
                    if asr_mode == ASR_MODE_OFFICIAL_INTERCEPT:
                        threading.Thread(
                            target=_dispatch_query,
                            args=(text, src_tag),
                            name="lx04-path-b-query",
                            daemon=True,
                        ).start()
                    else:
                        handle_query(
                            text,
                            use_adb=True,
                            schedule_hangup=True,
                            api_base=API,
                            asr_mode=asr_mode,
                            mute_hold_mode=mute_hold_mode,
                            asr_source=src_tag,
                        )
                else:
                    log(f"ignored official ASR ({src_tag}) outside wake window: {text}")
    except KeyboardInterrupt:
        log("stopped")
    finally:
        _cancel_hangup_timer()
        _cancel_reassert_timer()
        if _mute_guard is not None:
            _mute_guard.release(reason="bridge_exit")
        proc.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))


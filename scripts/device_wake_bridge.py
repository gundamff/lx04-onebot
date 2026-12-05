"""LX04 wake bridge: MDSPPECH WAKEUP_NORMAL -> MainActivity orb; device speech monitor + ASR backup."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

ADB = os.environ.get("LX04_ADB", r"C:\Users\zhang\AppData\Local\Android\Sdk\platform-tools\adb.exe")
SERIAL = os.environ.get("LX04_SERIAL", "21065/A9NJ92919")
API = os.environ.get("LX04_API", "http://127.0.0.1:8875")
DSH_START = Path(os.environ.get("DSH_START", r"D:\bots\dsh-tavern\start-dsh.ps1"))
PHONEBOX = "net.oxog.phonebox.deskpanel/.MainActivity"
ARB_WON = re.compile(r"from\(1\)\s*=\s*MDSPPECH.*?WAKEUP_NORMAL|MDSPPECH.*?WAKEUP_NORMAL", re.I)
WAKE_SPEECH_LINE = re.compile(r"Lx04WakeSpeech\s*:\s*(?P<msg>.+)$")
ASR_PATTERNS = [
    re.compile(r"MSG_ASR_FINAL_RESULT:\s*(?P<text>.+)$"),
    re.compile(r'"name"\s*:\s*"RecognizeResult".*"is_final"\s*:\s*true.*"text"\s*:\s*"(?P<text>[^"]+)"'),
]

_last_text, _last_at, _last_won, _in_call = "", 0.0, 0.0, False
_device_speech_active = False
_last_ops_assert_at = 0.0
_hangup_timer: threading.Timer | None = None
_lock = threading.Lock()

_ACTIVE_SPEECH_MARKERS = (
    "start() session=",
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


def assert_takeover_ops() -> None:
    global _last_ops_assert_at
    cmd = (
        "cmd appops set com.xiaomi.micolauncher PLAY_AUDIO ignore; "
        "cmd appops set com.xiaomi.micolauncher SYSTEM_ALERT_WINDOW ignore; "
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


def _cancel_hangup_timer() -> None:
    global _hangup_timer
    with _lock:
        if _hangup_timer is not None:
            _hangup_timer.cancel()
            _hangup_timer = None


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


def show_orb(*, use_adb: bool = True, api_base: str | None = None) -> None:
    global _in_call
    _cancel_hangup_timer()
    _in_call = True
    # Clear stale captions on the server BEFORE bringing MainActivity to front
    # so the orb WebView never polls a stale user line from an earlier turn.
    set_orb("listening", "我在", api_base=api_base)
    if use_adb:
        # Launch MainActivity orb IMMEDIATELY on wake (do not block on appops/pm grant before am start).
        adb(
            "shell",
            "am",
            "start",
            "-a",
            "io.github.gundamff.lx04onebot.ACTION_RETURN_TO_ORB",
            "-n",
            "io.github.gundamff.lx04onebot/.MainActivity",
            "--es",
            "stage",
            "orb",
        )
        _assert_takeover_ops_async()


def hangup_to_standby(
    *,
    use_adb: bool = True,
    api_base: str | None = None,
    force: bool = False,
) -> bool:
    global _in_call, _device_speech_active
    with _lock:
        if not force and _device_speech_active:
            log("hangup skipped: device speech session active")
            return False
    _cancel_hangup_timer()
    _in_call = False
    _device_speech_active = False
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
        _schedule_hangup(6.0, use_adb=use_adb, api_base=api_base)
        return "completed_hangup"

    if any(marker in ws_msg for marker in _SPEECH_ERROR_MARKERS):
        with _lock:
            _device_speech_active = False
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
    cleaned = (text or "").strip()
    if not cleaned or not re.search(r"酒馆|tavern|DSH", cleaned, re.I):
        return False
    if not DSH_START.is_file():
        return False
    log("Launching DSH...")
    subprocess.Popen(
        ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(DSH_START), "start"],
        cwd=str(DSH_START.parent),
    )
    return True


def handle_query(
    text: str,
    *,
    use_adb: bool = True,
    schedule_hangup: bool = True,
    api_base: str | None = None,
    bypass_dedup: bool = False,
) -> dict[str, Any] | None:
    global _last_text, _last_at
    text = text.strip().strip('"')
    if not text:
        return None
    now = time.time()
    with _lock:
        if not bypass_dedup and text == _last_text and now - _last_at < 3:
            return None
        _last_text, _last_at = text, now
    log(f"ASR final: {text}")
    show_orb(use_adb=use_adb, api_base=api_base)
    set_orb("thinking", text, api_base=api_base, user_text=text)
    tavern_launched = maybe_open_tavern(text)
    payload = f"{text}（已在电脑尝试启动 DSH 酒馆）" if tavern_launched else text
    res: dict[str, Any] | None = None
    try:
        res = api_json(
            "/api/chat",
            {"text": payload, "play_on_host_speaker": False},
            api_base=api_base,
        )
        log(
            f"OneBot ok src={res.get('reply_source')} reply={(res.get('reply_text') or '')[:100]}"
        )
        set_orb("speaking", res.get("reply_text") or "", api_base=api_base, user_text=payload)
    except Exception as exc:
        err_msg = str(exc) or repr(exc)
        log(f"chat failed: {err_msg}")
        set_orb("error", err_msg, api_base=api_base, user_text="")
        res = {"handled": False, "error": err_msg, "user_text": text}
    if schedule_hangup:
        _schedule_hangup(12.0, use_adb=use_adb)
    return res


def extract_text(line: str) -> str | None:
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


def prewarm_orb() -> None:
    """Cold-start MainActivity/WebView once, then bounce back to PhoneBox so first wake is warm."""
    try:
        log("prewarm: launch orb activity")
        adb(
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
        )
        time.sleep(2.5)
        # Return to PhoneBox without showing 老爱桌面 pill
        adb("shell", "am", "start", "-n", PHONEBOX)
        log("prewarm: back to PhoneBox")
    except Exception as exc:
        log(f"prewarm failed: {exc}")


def main(argv: list[str] | None = None) -> int:
    global _last_won, API
    parser = argparse.ArgumentParser(description="LX04 mode2 wake bridge")
    parser.add_argument("--api", default=API, help="lx04-onebot HTTP base URL (default: LX04_API)")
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

    if args.simulate_asr:
        res = handle_query(
            args.simulate_asr,
            use_adb=not args.no_adb,
            schedule_hangup=False,
            api_base=API,
            bypass_dedup=True,
        )
        if not res or res.get("error") or not res.get("handled", False):
            log(f"simulate-asr FAILED: {res}")
            return 1
        log(f"simulate-asr OK: reply={(res.get('reply_text') or '')[:120]}")
        return 0

    log(f"wake bridge start serial={SERIAL} api={API}")
    assert_takeover_ops()
    prewarm_orb()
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
    try:
        for line in proc.stdout:
            if ARB_WON.search(line):
                if time.time() - _last_won > 1.2:
                    log("arbitration WON -> orb")
                    show_orb(use_adb=True, api_base=API)
                _last_won = time.time()
            ws_msg = extract_wake_speech_log(line)
            if ws_msg:
                handle_wake_speech_event(ws_msg, use_adb=True, api_base=API)
            text = extract_text(line)
            if text and (time.time() - _last_won < 60 or _in_call):
                handle_query(text, use_adb=True, schedule_hangup=True, api_base=API)
    except KeyboardInterrupt:
        log("stopped")
    finally:
        _cancel_hangup_timer()
        proc.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

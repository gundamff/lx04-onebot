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
_hangup_timer: threading.Timer | None = None
_lock = threading.Lock()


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
    adb("shell", "cmd", "appops", "set", "com.xiaomi.micolauncher", "PLAY_AUDIO", "ignore")
    adb("shell", "cmd", "appops", "set", "com.xiaomi.micolauncher", "SYSTEM_ALERT_WINDOW", "ignore")
    adb("shell", "cmd", "appops", "set", "io.github.gundamff.lx04onebot", "SYSTEM_ALERT_WINDOW", "allow")
    adb("shell", "pm", "grant", "io.github.gundamff.lx04onebot", "android.permission.RECORD_AUDIO")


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


def set_orb(state: str, subtitle: str, *, api_base: str | None = None) -> None:
    try:
        api_json("/api/orb/state", {"state": state, "subtitle": subtitle}, api_base=api_base)
    except Exception as exc:
        log(f"orb state failed: {exc or repr(exc)}")


def _cancel_hangup_timer() -> None:
    global _hangup_timer
    with _lock:
        if _hangup_timer is not None:
            _hangup_timer.cancel()
            _hangup_timer = None


def _schedule_hangup(delay_seconds: float = 12.0, *, use_adb: bool = True) -> None:
    global _hangup_timer
    with _lock:
        if _hangup_timer is not None:
            _hangup_timer.cancel()
        timer = threading.Timer(delay_seconds, hangup_to_standby, kwargs={"use_adb": use_adb})
        timer.daemon = True
        _hangup_timer = timer
        timer.start()


def show_orb(*, use_adb: bool = True, api_base: str | None = None) -> None:
    global _in_call
    _cancel_hangup_timer()
    _in_call = True
    if use_adb:
        assert_takeover_ops()
        # Launch MainActivity orb ONCE (do not also trigger SHOW_CONVERSATION_OVERLAY,
        # which caused a second ACTION_RETURN_TO_ORB startActivity race).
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
    set_orb("listening", "我在", api_base=api_base)


def hangup_to_standby(*, use_adb: bool = True, api_base: str | None = None) -> None:
    global _in_call
    _cancel_hangup_timer()
    _in_call = False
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


def maybe_open_tavern(text: str) -> bool:
    if not re.search(r"酒馆|tavern|DSH", text, re.I):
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
    set_orb("thinking", text, api_base=api_base)
    payload = text if not maybe_open_tavern(text) else f"{text}（已在电脑尝试启动 DSH 酒馆）"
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
        set_orb("speaking", res.get("reply_text") or "", api_base=api_base)
    except Exception as exc:
        err_msg = str(exc) or repr(exc)
        log(f"chat failed: {err_msg}")
        set_orb("error", err_msg, api_base=api_base)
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
                log(f"device speech: {ws_msg}")
                if "tts_play completed" in ws_msg or "no audible speech detected" in ws_msg:
                    _schedule_hangup(4.0, use_adb=True)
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

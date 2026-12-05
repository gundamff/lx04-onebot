"""LX04 USB wake bridge: arbitration-won logcat -> orb + OneBot + optional DSH.

Public deploy-nabu-lx04 takeover (mode2): act only on MDSPPECH WAKEUP_NORMAL (from(1)),
not mere VPM hear (from(0)). Stock PLAY_AUDIO/SAW ignore + aivs.ip=127.0.0.1 applied separately.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ADB = os.environ.get("LX04_ADB", r"C:\Users\zhang\AppData\Local\Android\Sdk\platform-tools\adb.exe")
SERIAL = os.environ.get("LX04_SERIAL", "21065/A9NJ92919")
API = os.environ.get("LX04_API", "http://127.0.0.1:8875")
DSH_START = Path(os.environ.get("DSH_START", r"D:\bots\dsh-tavern\start-dsh.ps1"))
PHONEBOX = "net.oxog.phonebox.deskpanel/.MainActivity"

ARB_WON = re.compile(r"from\(1\)\s*=\s*MDSPPECH.*?WAKEUP_NORMAL|MDSPPECH.*?WAKEUP_NORMAL", re.I)
ASR_PATTERNS = [
    re.compile(r"MSG_ASR_FINAL_RESULT:\s*(?P<text>.+)$"),
    re.compile(r'"name"\s*:\s*"RecognizeResult".*"is_final"\s*:\s*true.*"text"\s*:\s*"(?P<text>[^"]+)"'),
]
DEDUP_SEC = 3.0
_last_text = ""
_last_at = 0.0
_lock = threading.Lock()
_in_call = False
_last_won = 0.0


def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def adb(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([ADB, "-s", SERIAL, *args], capture_output=True, text=True, encoding="utf-8", errors="replace")


def assert_takeover_ops() -> None:
    adb("shell", "cmd", "appops", "set", "com.xiaomi.micolauncher", "PLAY_AUDIO", "ignore")
    adb("shell", "cmd", "appops", "set", "com.xiaomi.micolauncher", "SYSTEM_ALERT_WINDOW", "ignore")
    adb("shell", "cmd", "appops", "set", "io.github.gundamff.lx04onebot", "SYSTEM_ALERT_WINDOW", "allow")


def show_orb() -> None:
    global _in_call
    _in_call = True
    assert_takeover_ops()
    adb(
        "shell",
        "am",
        "start-foreground-service",
        "-a",
        "io.github.gundamff.lx04onebot.action.SHOW_CONVERSATION_OVERLAY",
        "-n",
        "io.github.gundamff.lx04onebot/.KioskKeepAliveService",
    )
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


def hangup_to_standby() -> None:
    global _in_call
    _in_call = False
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


def maybe_open_tavern(text: str) -> bool:
    if not re.search(r"酒馆|tavern|DSH", text, re.I):
        return False
    if not DSH_START.is_file():
        log(f"DSH missing: {DSH_START}")
        return False
    log("Launching DSH Tavern...")
    subprocess.Popen(
        ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(DSH_START), "start"],
        cwd=str(DSH_START.parent),
    )
    return True


def post_chat(text: str) -> dict:
    body = json.dumps({"text": text, "play_on_host_speaker": False}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{API}/api/chat",
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        return json.loads(resp.read().decode("utf-8"))


def extract_text(line: str) -> str | None:
    for pat in ASR_PATTERNS:
        m = pat.search(line)
        if m:
            return m.group("text").strip().strip('"')
    if "instruction=" in line and "SpeechRecognizer" in line and "RecognizeResult" in line:
        try:
            obj = json.loads(line.split("instruction=", 1)[1])
            payload = obj.get("payload") or {}
            if payload.get("is_final") and payload.get("results"):
                return str(payload["results"][0].get("text") or "").strip()
        except Exception:
            pass
    return None


def handle_query(text: str) -> None:
    global _last_text, _last_at
    text = text.strip()
    if not text:
        return
    now = time.time()
    with _lock:
        if text == _last_text and now - _last_at < DEDUP_SEC:
            return
        _last_text, _last_at = text, now
    log(f"ASR final: {text}")
    show_orb()
    tavern = maybe_open_tavern(text)
    payload = text if not tavern else f"{text}（已在电脑尝试启动 DSH 酒馆）"
    try:
        res = post_chat(payload)
        log(
            f"OneBot ok src={res.get('reply_source')} tts={res.get('tts_provider')} "
            f"reply={(res.get('reply_text') or '')[:100]}"
        )
    except Exception as exc:
        log(f"chat failed: {exc}")
    threading.Timer(8.0, hangup_to_standby).start()


def main() -> int:
    log(f"wake bridge start serial={SERIAL} api={API} (WAIT MDSPPECH WAKEUP_NORMAL)")
    assert_takeover_ops()
    proc = subprocess.Popen(
        [ADB, "-s", SERIAL, "logcat", "-v", "threadtime"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    assert proc.stdout is not None
    global _last_won
    try:
        for line in proc.stdout:
            if ARB_WON.search(line):
                if time.time() - _last_won > 1.2:
                    log("arbitration WON (MDSPPECH WAKEUP_NORMAL) -> orb")
                    show_orb()
                _last_won = time.time()
            text = extract_text(line)
            if text and (time.time() - _last_won < 45 or _in_call):
                handle_query(text)
    except KeyboardInterrupt:
        log("stopped")
    finally:
        proc.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

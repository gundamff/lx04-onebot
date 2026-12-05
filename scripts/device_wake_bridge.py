"""LX04 wake bridge: MDSPPECH WAKEUP_NORMAL -> MainActivity orb; optional logcat ASR backup."""
from __future__ import annotations
import json, os, re, subprocess, threading, time, urllib.request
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
_last_text, _last_at, _last_won, _in_call = "", 0.0, 0.0, False
_lock = threading.Lock()
def log(msg): print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)
def adb(*args):
    return subprocess.run([ADB,"-s",SERIAL,*args], capture_output=True, text=True, encoding="utf-8", errors="replace")
def assert_takeover_ops():
    adb("shell","cmd","appops","set","com.xiaomi.micolauncher","PLAY_AUDIO","ignore")
    adb("shell","cmd","appops","set","com.xiaomi.micolauncher","SYSTEM_ALERT_WINDOW","ignore")
    adb("shell","cmd","appops","set","io.github.gundamff.lx04onebot","SYSTEM_ALERT_WINDOW","allow")
def api_json(path, payload=None):
    data=None; headers={}
    if payload is not None:
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"); headers["Content-Type"]="application/json; charset=utf-8"
    req=urllib.request.Request(API+path, data=data, headers=headers, method="POST" if data else "GET")
    with urllib.request.urlopen(req, timeout=90) as resp:
        return json.loads(resp.read().decode("utf-8"))
def set_orb(state, subtitle):
    try: api_json("/api/orb/state", {"state": state, "subtitle": subtitle})
    except Exception as e: log(f"orb state failed: {e}")
def show_orb():
    global _in_call; _in_call=True; assert_takeover_ops()
    adb("shell","am","start-foreground-service","-a","io.github.gundamff.lx04onebot.action.HIDE_CONVERSATION_OVERLAY","-n","io.github.gundamff.lx04onebot/.KioskKeepAliveService")
    adb("shell","am","start-foreground-service","-a","io.github.gundamff.lx04onebot.action.SHOW_CONVERSATION_OVERLAY","-n","io.github.gundamff.lx04onebot/.KioskKeepAliveService")
    adb("shell","am","start","-a","io.github.gundamff.lx04onebot.ACTION_RETURN_TO_ORB","-n","io.github.gundamff.lx04onebot/.MainActivity","--es","stage","orb")
    set_orb("listening","我在")
def hangup_to_standby():
    global _in_call; _in_call=False
    adb("shell","am","start-foreground-service","-a","io.github.gundamff.lx04onebot.action.HIDE_CONVERSATION_OVERLAY","-n","io.github.gundamff.lx04onebot/.KioskKeepAliveService")
    adb("shell","am","start","-n",PHONEBOX); set_orb("idle","")
def maybe_open_tavern(text):
    if not re.search(r"酒馆|tavern|DSH", text, re.I): return False
    if not DSH_START.is_file(): return False
    log("Launching DSH..."); subprocess.Popen(["powershell","-ExecutionPolicy","Bypass","-File",str(DSH_START),"start"], cwd=str(DSH_START.parent)); return True
def handle_query(text):
    global _last_text,_last_at
    text=text.strip().strip('"')
    if not text: return
    now=time.time()
    with _lock:
        if text==_last_text and now-_last_at<3: return
        _last_text,_last_at=text,now
    log(f"ASR final: {text}"); show_orb(); set_orb("thinking", text)
    payload=text if not maybe_open_tavern(text) else f"{text}（已在电脑尝试启动 DSH 酒馆）"
    try:
        res=api_json("/api/chat",{"text":payload,"play_on_host_speaker":False})
        log(f"OneBot ok src={res.get('reply_source')} reply={(res.get('reply_text') or '')[:100]}")
        set_orb("speaking", res.get("reply_text") or "")
    except Exception as exc:
        log(f"chat failed: {exc}"); set_orb("error", str(exc))
    threading.Timer(12.0, hangup_to_standby).start()
def extract_text(line):
    for pat in ASR_PATTERNS:
        m=pat.search(line)
        if m: return m.group("text").strip().strip('"')
    return None

def prewarm_orb():
    """Cold-start MainActivity/WebView once, then bounce back to PhoneBox so first wake is warm."""
    try:
        log("prewarm: launch orb activity")
        adb("shell", "am", "start", "-n", "io.github.gundamff.lx04onebot/.MainActivity",
            "--es", "stage", "orb", "--ez", "prewarm", "true")
        time.sleep(2.5)
        # Return to PhoneBox without showing 老爱桌面 pill
        adb("shell", "am", "start", "-n", "net.oxog.phonebox.deskpanel/.MainActivity")
        log("prewarm: back to PhoneBox")
    except Exception as exc:
        log(f"prewarm failed: {exc}")

def main():
    global _last_won
    log(f"wake bridge start serial={SERIAL} api={API}"); assert_takeover_ops(); prewarm_orb()
    proc=subprocess.Popen([ADB,"-s",SERIAL,"logcat","-v","threadtime"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", bufsize=1)
    assert proc.stdout
    try:
        for line in proc.stdout:
            if ARB_WON.search(line):
                if time.time()-_last_won>1.2: log("arbitration WON -> orb"); show_orb()
                _last_won=time.time()
            text=extract_text(line)
            if text and (time.time()-_last_won<60 or _in_call): handle_query(text)
    except KeyboardInterrupt: log("stopped")
    finally: proc.kill()
    return 0
if __name__=="__main__": raise SystemExit(main())

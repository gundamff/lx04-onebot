"""Host-side verification for Mode 2 wake Q&A and AstrBot reverse-WS stability.

Verifies:
1. GET /api/orb health.
2. Two consecutive POST /api/chat calls succeed (regression check for 2nd-call TimeoutError).
3. Simulated wake ASR utterance through scripts/device_wake_bridge.py handle_query().
4. Optional WAV upload to POST /api/asr/chat (synthesizing a test Chinese WAV on Windows).
5. Optional Windows check for duplicate AstrBot python processes on port 6200.

Usage:
    python scripts/verify_mode2_qa.py --api http://127.0.0.1:8875
    python scripts/verify_mode2_qa.py --api http://127.0.0.1:8875 --test-audio-stt --check-astrbot
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import device_wake_bridge  # noqa: E402


def _http_json(url: str, payload: dict[str, Any] | None = None, timeout: float = 90.0) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json; charset=utf-8"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(body)
        except Exception:
            return exc.code, {"error": body or str(exc)}


def _synthesize_test_wav_windows(text: str) -> bytes:
    with tempfile.NamedTemporaryFile(prefix="lx04_verify_", suffix=".wav", delete=False) as tf:
        wav_path = Path(tf.name)
    try:
        escaped_path = str(wav_path).replace("'", "''")
        escaped_text = text.replace("'", "''")
        ps = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            f"$s.SetOutputToWaveFile('{escaped_path}'); "
            f"$s.Speak('{escaped_text}'); "
            "$s.Dispose();"
        )
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            check=True,
            capture_output=True,
            text=True,
            timeout=20,
        )
        return wav_path.read_bytes()
    finally:
        wav_path.unlink(missing_ok=True)


def _check_astrbot_processes(port: int) -> None:
    if platform.system().lower() != "windows":
        print("[SKIP] --check-astrbot is Windows-only.")
        return
    ps = (
        "$procs = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'AstrBot|main\\.py' -and $_.Name -match 'python' }; "
        "$owners = Get-NetTCPConnection -LocalPort " + str(port) + " -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique; "
        "Write-Output ('OWNERS=' + (($owners) -join ',')); "
        "foreach ($p in $procs) { Write-Output ('PROC pid=' + $p.ProcessId + ' cmd=' + $p.CommandLine) }"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
    proc_lines = [ln for ln in lines if ln.startswith("PROC ")]
    owner_line = next((ln for ln in lines if ln.startswith("OWNERS=")), "OWNERS=")
    print(f"[ASTRBOT] port {port} {owner_line}; python main.py count={len(proc_lines)}")
    for ln in proc_lines:
        print(f"  {ln}")
    if len(proc_lines) > 1:
        print("[WARN] Multiple AstrBot python processes detected! Stop duplicates so only one process owns the WS port.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify mode2 wake Q&A and consecutive /api/chat calls")
    parser.add_argument("--api", default="http://127.0.0.1:8875", help="lx04-onebot HTTP base URL")
    parser.add_argument("--with-adb", action="store_true", help="Also run ADB orb switch during simulated wake ASR")
    parser.add_argument("--test-audio-stt", action="store_true", help="Synthesize a Chinese WAV and POST /api/asr/chat")
    parser.add_argument("--check-astrbot", action="store_true", help="Inspect Windows AstrBot processes & port owner")
    parser.add_argument("--astrbot-port", type=int, default=6200, help="AstrBot reverse-WS port (default 6200)")
    args = parser.parse_args(argv)

    base = args.api.rstrip("/")
    failures = 0

    if args.check_astrbot:
        _check_astrbot_processes(args.astrbot_port)

    # 1. Health check
    code, orb = _http_json(f"{base}/api/orb", timeout=10.0)
    if code != 200:
        print(f"[FAIL] GET /api/orb -> HTTP {code}: {orb}")
        return 1
    print(
        f"[OK] GET /api/orb mode={orb.get('conversation_mode')} "
        f"onebot={orb.get('onebot_mode')} tts={orb.get('tts_provider')}"
    )

    # 2. Two consecutive POST /api/chat calls
    prompts = [
        "你好，这是第1次连续对话测试，请简短回复。",
        "这是第2次连续对话测试，请确认连接稳定。",
    ]
    for idx, text in enumerate(prompts, start=1):
        code, res = _http_json(
            f"{base}/api/chat",
            {"text": text, "play_on_host_speaker": False},
        )
        ok = code == 200 and res.get("handled") is True and bool((res.get("reply_text") or "").strip())
        if ok:
            print(
                f"[OK] POST /api/chat #{idx} src={res.get('reply_source')} "
                f"reply={(res.get('reply_text') or '')[:80]!r} audio={res.get('audio_url')}"
            )
        else:
            print(f"[FAIL] POST /api/chat #{idx} HTTP {code}: {res}")
            failures += 1

    # 3. Simulated wake ASR via the exact bridge handle_query() path
    bridge_res = device_wake_bridge.handle_query(
        "小爱唤醒模拟测试：现在回复一句话即可。",
        use_adb=args.with_adb,
        schedule_hangup=False,
        api_base=base,
        bypass_dedup=True,
    )
    if bridge_res and bridge_res.get("handled") is True and not bridge_res.get("error"):
        print(
            f"[OK] bridge handle_query src={bridge_res.get('reply_source')} "
            f"reply={(bridge_res.get('reply_text') or '')[:80]!r}"
        )
    else:
        print(f"[FAIL] bridge handle_query: {bridge_res}")
        failures += 1

    # 4. Optional WAV STT -> /api/asr/chat end-to-end check
    if args.test_audio_stt:
        if platform.system().lower() != "windows":
            print("[SKIP] --test-audio-stt WAV synthesis helper is Windows-only.")
        else:
            wav_bytes = _synthesize_test_wav_windows("你好今天天气怎么样")
            req = urllib.request.Request(
                f"{base}/api/asr/chat",
                data=wav_bytes,
                headers={"Content-Type": "audio/wav", "X-Play-Host-Speaker": "false"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=90) as resp:
                    stt_res = json.loads(resp.read().decode("utf-8"))
                    if resp.status == 200 and stt_res.get("handled") is True:
                        print(
                            f"[OK] POST /api/asr/chat stt={stt_res.get('stt_provider')} "
                            f"({stt_res.get('stt_ms')}ms) user={stt_res.get('user_text')!r} "
                            f"reply={(stt_res.get('reply_text') or '')[:80]!r}"
                        )
                    else:
                        print(f"[FAIL] POST /api/asr/chat HTTP {resp.status}: {stt_res}")
                        failures += 1
            except urllib.error.HTTPError as exc:
                print(f"[FAIL] POST /api/asr/chat HTTP {exc.code}: {exc.read().decode('utf-8', errors='replace')}")
                failures += 1

    if failures:
        print(f"\nSUMMARY: {failures} check(s) FAILED.")
        return 1
    print("\nSUMMARY: ALL CHECKS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

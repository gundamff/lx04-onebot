"""SP5.5 official ASR logcat & IAudioService probe for LX04 Path B.

Temporarily clears `persist.mi.aivs.ip` (restoring its previous value in `finally`
unless `--keep-cleared` is set), tails ADB logcat for official MICO ASR events,
and reports clearly whether `MICO.cap` (`SpeechRecognizer.RecognizeResult` with
`is_final=true`) and `MICO.speech` (`MSG_ASR_FINAL_RESULT`) are emitted on this
SP5.5 / community firmware box.

Never installs Nabu. Never changes HOME (MicoLauncher remains system HOME).
Never sets stream volume to 0 and never mutes the microphone.

Usage:
  python scripts/probe_sp55_official_asr.py --duration 35
  python scripts/probe_sp55_official_asr.py --duration 35 --probe-audio-mute
  python scripts/probe_sp55_official_asr.py --replay-log path/to/logcat.txt
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import device_wake_bridge  # noqa: E402
from lx04_audio_mute import AudioServiceMuteGuard  # noqa: E402

DEFAULT_ADB = os.environ.get("LX04_ADB", device_wake_bridge.ADB)
DEFAULT_SERIAL = os.environ.get("LX04_SERIAL", device_wake_bridge.SERIAL)

_LOGCAT_TAG_RE = re.compile(r"^\d\d-\d\d\s+\d\d:\d\d:\d\d\.\d+\s+\d+\s+\d+\s+[VDIWEF]\s+(?P<tag>[^:\s]+)\s*:")
_MICO_DIAG_RE = re.compile(r"\b(MICO\.[A-Za-z0-9_.-]+|SpeechRecognizer|RecognizeResult|MSG_ASR|aivs|SpeechSynthesizer)\b", re.I)
_PARTIAL_RE = re.compile(r'RecognizeResult.*?(?:"is_final"\s*:\s*false|\bis_final\s*=\s*false)', re.I)


@dataclass
class ProbeSummary:
    lines_scanned: int = 0
    arb_won_count: int = 0
    mico_cap_final_events: list[str] = field(default_factory=list)
    mico_speech_final_events: list[str] = field(default_factory=list)
    mico_cap_partial_count: int = 0
    native_speak_count: int = 0
    observed_mico_tags: list[str] = field(default_factory=list)
    sample_diag_lines: list[str] = field(default_factory=list)
    expected_tags_present: dict[str, bool] = field(default_factory=dict)
    verdict: str = ""
    notes: list[str] = field(default_factory=list)


def analyze_logcat_lines(lines: Iterable[str]) -> ProbeSummary:
    """Scan logcat lines (live or replayed) and build a structured Path B readiness report."""
    summary = ProbeSummary()
    tags_seen: set[str] = set()

    for raw_line in lines:
        line = raw_line.rstrip("\r\n")
        if not line:
            continue
        summary.lines_scanned += 1

        if device_wake_bridge.ARB_WON.search(line):
            summary.arb_won_count += 1

        if device_wake_bridge.NATIVE_SPEAK_RE.search(line):
            summary.native_speak_count += 1

        asr_ev = device_wake_bridge.extract_asr_event(line)
        if asr_ev is not None:
            src, text = asr_ev
            if src == "mico_cap":
                summary.mico_cap_final_events.append(text)
            elif src == "mico_speech":
                summary.mico_speech_final_events.append(text)
        elif _PARTIAL_RE.search(line):
            summary.mico_cap_partial_count += 1

        m_tag = _LOGCAT_TAG_RE.match(line)
        tag = m_tag.group("tag") if m_tag else ""
        if tag and (tag.upper().startswith("MICO") or "AIVS" in tag.upper() or "SPEECH" in tag.upper()):
            tags_seen.add(tag)

        if _MICO_DIAG_RE.search(line) and len(summary.sample_diag_lines) < 20:
            summary.sample_diag_lines.append(line[:240])

    summary.observed_mico_tags = sorted(tags_seen)
    has_cap = len(summary.mico_cap_final_events) > 0
    has_speech = len(summary.mico_speech_final_events) > 0
    summary.expected_tags_present = {
        "MDSPPECH_WAKEUP_NORMAL": summary.arb_won_count > 0,
        "MICO.cap_RecognizeResult_is_final": has_cap,
        "MICO.speech_MSG_ASR_FINAL_RESULT": has_speech,
        "MICO.cap_SpeechSynthesizer_Speak": summary.native_speak_count > 0,
    }

    if has_cap or has_speech:
        summary.verdict = "READY_FOR_PATH_B"
        if not has_cap:
            summary.notes.append("MICO.cap RecognizeResult(is_final=true) was ABSENT; MICO.speech MSG_ASR_FINAL_RESULT was present.")
        if not has_speech:
            summary.notes.append("MICO.speech MSG_ASR_FINAL_RESULT was ABSENT; MICO.cap RecognizeResult(is_final=true) was present.")
    else:
        summary.verdict = "MICO_ASR_TAGS_ABSENT"
        summary.notes.append(
            "Neither MICO.cap RecognizeResult(is_final=true) nor MICO.speech MSG_ASR_FINAL_RESULT was observed."
        )
        if summary.arb_won_count == 0:
            summary.notes.append("No MDSPPECH WAKEUP_NORMAL observed either: confirm the speaker was woken during the probe window.")
        if summary.observed_mico_tags:
            summary.notes.append(
                f"Other MICO/speech tags observed on SP5.5: {', '.join(summary.observed_mico_tags)} — inspect sample_diag_lines for tag drift."
            )
        else:
            summary.notes.append(
                "No MICO.* tags seen at all — SP5.5 may strip/disable MICO debug logging or require default PLAY_AUDIO during ASR."
            )
    return summary


def _adb_cmd(adb_path: str, serial: str, *args: str, timeout: float = 15.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [adb_path, "-s", serial, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def _snapshot_device(adb_path: str, serial: str) -> dict[str, str]:
    def _val(*shell_args: str) -> str:
        p = _adb_cmd(adb_path, serial, "shell", *shell_args)
        return (p.stdout or "").strip()

    return {
        "aivs_ip": _val("getprop", "persist.mi.aivs.ip"),
        "micolauncher_play_audio": _val("cmd", "appops", "get", "com.xiaomi.micolauncher", "PLAY_AUDIO"),
        "micolauncher_saw": _val("cmd", "appops", "get", "com.xiaomi.micolauncher", "SYSTEM_ALERT_WINDOW"),
        "home": _val(
            "cmd", "package", "resolve-activity", "--brief",
            "-a", "android.intent.action.MAIN", "-c", "android.intent.category.HOME",
        ),
    }


def _set_aivs_and_restart_mico(adb_path: str, serial: str, ip_value: str) -> None:
    if ip_value:
        _adb_cmd(adb_path, serial, "shell", "setprop", "persist.mi.aivs.ip", ip_value)
    else:
        _adb_cmd(adb_path, serial, "shell", "setprop persist.mi.aivs.ip ''")
    _adb_cmd(adb_path, serial, "shell", "am", "force-stop", "com.xiaomi.micolauncher")
    time.sleep(1.0)
    _adb_cmd(adb_path, serial, "shell", "am", "start", "-n", "com.xiaomi.micolauncher/.Launcher")
    time.sleep(2.0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Probe SP5.5 LX04 for official MICO ASR logcat tags (reversible)")
    parser.add_argument("--adb", default=DEFAULT_ADB, help="Path to adb executable")
    parser.add_argument("--serial", default=DEFAULT_SERIAL, help="ADB device serial")
    parser.add_argument("--duration", type=float, default=35.0, help="Logcat capture duration in seconds (default: 35)")
    parser.add_argument(
        "--keep-cleared",
        action="store_true",
        help="Do NOT restore previous persist.mi.aivs.ip on exit (default: always restore)",
    )
    parser.add_argument(
        "--test-default-play-audio",
        action="store_true",
        help="Temporarily set micolauncher PLAY_AUDIO=default during probe (restored on exit) to isolate appops impact",
    )
    parser.add_argument(
        "--probe-audio-mute",
        action="store_true",
        help="Also run IAudioService mute/unmute probe (preserves volume & mic)",
    )
    parser.add_argument(
        "--replay-log",
        default="",
        help="Analyze a saved logcat text file offline instead of connecting via ADB",
    )
    args = parser.parse_args(argv)

    if args.replay_log:
        log_path = Path(args.replay_log)
        if not log_path.is_file():
            print(f"[ERROR] replay log not found: {log_path}", file=sys.stderr)
            return 2
        summary = analyze_logcat_lines(log_path.read_text(encoding="utf-8", errors="replace").splitlines())
        print(json.dumps(asdict(summary), ensure_ascii=False, indent=2))
        return 0 if summary.verdict == "READY_FOR_PATH_B" else 1

    # Live ADB check
    dev_proc = subprocess.run(
        [args.adb, "devices"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if args.serial not in (dev_proc.stdout or ""):
        print(
            f"[ERROR] ADB device {args.serial!r} not attached.\n"
            f"adb devices output:\n{dev_proc.stdout}\n"
            "Run this probe on the host connected to LX04 (e.g. X1), or pass --replay-log <file>.",
            file=sys.stderr,
        )
        return 2

    before = _snapshot_device(args.adb, args.serial)
    print(f"[probe] Snapshot BEFORE: {json.dumps(before, ensure_ascii=False)}", flush=True)

    mute_report: dict[str, Any] | None = None
    if args.probe_audio_mute:
        print("[probe] Probing Android 8.1 IAudioService mute/unmute...", flush=True)
        guard = AudioServiceMuteGuard(adb_path=args.adb, serial=args.serial)
        mute_report = guard.probe()
        print(f"[probe] Audio mute report: {json.dumps(mute_report, ensure_ascii=False)}", flush=True)

    changed_aivs = False
    changed_play_audio = False
    try:
        if args.test_default_play_audio and "ignore" in before["micolauncher_play_audio"].lower():
            _adb_cmd(args.adb, args.serial, "shell", "cmd", "appops", "set", "com.xiaomi.micolauncher", "PLAY_AUDIO", "default")
            changed_play_audio = True

        if before["aivs_ip"]:
            print(f"[probe] Temporarily clearing persist.mi.aivs.ip (was {before['aivs_ip']!r}) and restarting MicoLauncher...", flush=True)
            _set_aivs_and_restart_mico(args.adb, args.serial, "")
            changed_aivs = True
        else:
            print("[probe] persist.mi.aivs.ip is already empty.", flush=True)

        _adb_cmd(args.adb, args.serial, "logcat", "-c")
        print(
            f"[probe] Listening to logcat for {args.duration:.0f}s. "
            "Say '小爱同学，今天天气怎么样' to LX04 now...",
            flush=True,
        )

        proc = subprocess.Popen(
            [args.adb, "-s", args.serial, "logcat", "-v", "threadtime"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        captured: list[str] = []
        deadline = time.time() + max(1.0, args.duration)
        try:
            assert proc.stdout is not None
            while time.time() < deadline:
                line = proc.stdout.readline()
                if not line:
                    if proc.poll() is not None:
                        break
                    time.sleep(0.05)
                    continue
                captured.append(line)
                ev = device_wake_bridge.extract_asr_event(line)
                if ev:
                    print(f"[probe] MATCHED {ev[0]}: {ev[1]}", flush=True)
                elif device_wake_bridge.ARB_WON.search(line):
                    print("[probe] MATCHED ARB_WON (MDSPPECH WAKEUP_NORMAL)", flush=True)
        finally:
            proc.kill()

        summary = analyze_logcat_lines(captured)
        output: dict[str, Any] = {
            "before": before,
            "audio_mute_probe": mute_report,
            "asr_probe": asdict(summary),
        }
        print(json.dumps(output, ensure_ascii=False, indent=2), flush=True)
        return 0 if summary.verdict == "READY_FOR_PATH_B" else 1
    finally:
        if changed_play_audio:
            print("[probe] Restoring com.xiaomi.micolauncher PLAY_AUDIO=ignore...", flush=True)
            _adb_cmd(args.adb, args.serial, "shell", "cmd", "appops", "set", "com.xiaomi.micolauncher", "PLAY_AUDIO", "ignore")
        if changed_aivs and not args.keep_cleared:
            print(f"[probe] Restoring persist.mi.aivs.ip={before['aivs_ip']!r} and restarting MicoLauncher...", flush=True)
            _set_aivs_and_restart_mico(args.adb, args.serial, before["aivs_ip"])
        after = _snapshot_device(args.adb, args.serial)
        print(f"[probe] Snapshot AFTER:  {json.dumps(after, ensure_ascii=False)}", flush=True)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

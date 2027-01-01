"""LX04 wake bridge: supports Path A (audiorecord) and Path B (official_intercept) with LaoAi orb.

Feature switch:
  LX04_ASR_MODE=audiorecord          (default, Path A: WakeSpeechHelper AudioRecord -> /api/asr/chat)
  LX04_ASR_MODE=official_intercept   (Path B: official cloud ASR logcat -> mute native -> orb -> /api/chat -> device TTS)

Path B safety invariants:
  - Never changes HOME (MicoLauncher remains system HOME).
  - Never sets stream volume to 0 and never mutes the microphone.
  - Snapshots IAudioService mute state before muting and restores on TTS start/end or 25s watchdog.
  - Never opens DSH tavern unless final ASR text truly contains "酒馆".
"""
from __future__ import annotations

import argparse
import atexit
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import subprocess
import sys
import threading
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
SRC_DIR = REPO_ROOT / "src"
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from lx04_audio_mute import AudioServiceMuteGuard  # noqa: E402
from lx04_onebot.config import EarlyFeedbackConfig  # noqa: E402
from lx04_onebot.early_feedback import (  # noqa: E402
    EarlyFeedbackController,
    FillerAudioClip,
    is_early_filler_audio_url,
)
from lx04_onebot.phonebox import DEFAULT_PHONEBOX_AGENT_URL, PhoneBoxClient  # noqa: E402

ADB = os.environ.get("LX04_ADB", r"C:\Users\zhang\AppData\Local\Android\Sdk\platform-tools\adb.exe")
SERIAL = os.environ.get("LX04_SERIAL", "").strip() or None
API = os.environ.get("LX04_API", "http://127.0.0.1:8875")
_DEFAULT_PHONEBOX_ORB_PAGE = "laoai-orb"
_DEFAULT_PHONEBOX_HOME_PAGE = "home"
_PHONEBOX_ORB_PAGE_ENV_SET = bool(os.environ.get("LX04_PHONEBOX_ORB_PAGE", "").strip())
_PHONEBOX_HOME_PAGE_ENV_SET = bool(os.environ.get("LX04_PHONEBOX_HOME_PAGE", "").strip())
PHONEBOX_API = os.environ.get("LX04_PHONEBOX_URL", DEFAULT_PHONEBOX_AGENT_URL).rstrip("/")
PHONEBOX_ORB_PAGE = os.environ.get("LX04_PHONEBOX_ORB_PAGE", _DEFAULT_PHONEBOX_ORB_PAGE).strip() or _DEFAULT_PHONEBOX_ORB_PAGE
PHONEBOX_HOME_PAGE = os.environ.get("LX04_PHONEBOX_HOME_PAGE", _DEFAULT_PHONEBOX_HOME_PAGE).strip() or _DEFAULT_PHONEBOX_HOME_PAGE
DSH_START = Path(os.environ.get("DSH_START", r"D:\bots\dsh-tavern\start-dsh.ps1"))
PHONEBOX = "net.oxog.phonebox.deskpanel/.MainActivity"
PHONEBOX_PKG = "net.oxog.phonebox.deskpanel"
MICO_LAUNCHER_PKG = "com.xiaomi.micolauncher"

# Official alarm/reminder priority window: while an official alarm/reminder is firing,
# never re-mute master_mute or re-apply micolauncher PLAY_AUDIO=ignore for NLP suppression.
OFFICIAL_ALARM_PRIORITY_SECONDS = float(
    os.environ.get("LX04_OFFICIAL_ALARM_PRIORITY_SEC", "30.0")
)
OFFICIAL_ALARM_UNMUTE_COOLDOWN_SECONDS = 2.0

UI_MODE_AUTO = "auto"
UI_MODE_PHONEBOX_PAGE = "phonebox_page"
UI_MODE_KIOSK_ACTIVITY = "kiosk_activity"
VALID_UI_MODES = (UI_MODE_AUTO, UI_MODE_PHONEBOX_PAGE, UI_MODE_KIOSK_ACTIVITY)
# After our TTS, remute briefly before returning to PhoneBox; keep short so next wake is unmuted.
POST_TTS_PHONEBOX_MUTE_COOLDOWN_SECONDS = float(
    os.environ.get("LX04_POST_TTS_MUTE_COOLDOWN_SEC", "3.0")
)
POST_TTS_HANGUP_DELAY_SECONDS = 1.2
POST_HANGUP_PREWARM_DELAY_SECONDS = 2.5
# Deterministic wake-ack policy:
#   allow_short (default): keep speaker unmuted in idle so official short "我在" always plays
#     as instant feedback, then engage master_mute after WAKE_ACK_GRACE_SECONDS (or immediately
#     on ASR_FINAL / ScrollText) so official NLP/Speak stays silent and never overlaps our TTS.
#   suppress: mute immediately at ARB_WON (opt-in fallback).
WAKE_ACK_MODE_ALLOW_SHORT = "allow_short"
WAKE_ACK_MODE_SUPPRESS = "suppress"
VALID_WAKE_ACK_MODES = (WAKE_ACK_MODE_ALLOW_SHORT, WAKE_ACK_MODE_SUPPRESS)
WAKE_ACK_GRACE_SECONDS = float(os.environ.get("LX04_WAKE_ACK_GRACE_SEC", "1.5"))
WAKE_NO_ASR_TIMEOUT_SECONDS = float(os.environ.get("LX04_WAKE_NO_ASR_TIMEOUT_SEC", "16.0"))
PHONEBOX_ORB_MIN_IDLE_SEC = 300
TTS_HANGUP_FALLBACK_MIN_SECONDS = 18.0
TTS_HANGUP_FALLBACK_BUFFER_SECONDS = 8.0
TTS_HANGUP_FALLBACK_MAX_SECONDS = 600.0
UNMUTE_SETTLE_SECONDS = float(os.environ.get("LX04_UNMUTE_SETTLE_SEC", "0.18"))
FILLER_STOP_SETTLE_SECONDS = float(os.environ.get("LX04_FILLER_STOP_SETTLE_SEC", "0.12"))
CHAT_WAIT_TIMEOUT_SECONDS = 95.0
CHAT_THINKING_HEARTBEAT_SECONDS = float(os.environ.get("LX04_THINKING_HEARTBEAT_SEC", "8.0"))
CHAT_PHONEBOX_KEEPALIVE_INTERVAL_SECONDS = float(os.environ.get("LX04_PHONEBOX_KEEPALIVE_SEC", "24.0"))
CHAT_DEVICE_MUTE_BUMP_INTERVAL_SECONDS = float(os.environ.get("LX04_DEVICE_MUTE_BUMP_SEC", "24.0"))
CHAT_FAILURE_SOFT_WAIT_SECONDS = float(os.environ.get("LX04_CHAT_FAIL_SOFT_WAIT_SEC", "25.0"))
TURN_INCOMPLETE_MAX_WAIT_SECONDS = float(os.environ.get("LX04_TURN_INCOMPLETE_MAX_WAIT_SEC", "120.0"))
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

ACTION_STOP_TTS = "io.github.gundamff.lx04onebot.ACTION_STOP_TTS"
ACTION_START_REALTIME_MIC = "io.github.gundamff.lx04onebot.ACTION_START_REALTIME_MIC"
ACTION_STOP_REALTIME_MIC = "io.github.gundamff.lx04onebot.ACTION_STOP_REALTIME_MIC"

REALTIME_CONVERSATION_MODE = "realtime_voice"
REALTIME_STATUS_POLL_INTERVAL_SECONDS = float(
    os.environ.get("LX04_REALTIME_POLL_SEC", "0.5")
)
REALTIME_START_READY_GRACE_SECONDS = float(
    os.environ.get("LX04_REALTIME_START_GRACE_SEC", "2.5")
)
# No user audio yet: do not hang up just because the orb flickered to idle.
REALTIME_EMPTY_HANGUP_SECONDS = float(
    os.environ.get("LX04_REALTIME_EMPTY_HANGUP_SEC", "60")
)
# Hard no-speech ceiling for a device handoff: no user audio / transcript / reply by
# this point => force host stop + resume MiVpm + standby (never wait for a human).
REALTIME_NO_SPEECH_SECONDS = float(
    os.environ.get("LX04_REALTIME_NO_SPEECH_SEC", "50")
)
# Transcript/reply exists but nothing changed this long => end session (idle timer missed).
REALTIME_STALL_SECONDS = float(os.environ.get("LX04_REALTIME_STALL_SEC", "120"))
REALTIME_STALL_BUSY_SECONDS = float(os.environ.get("LX04_REALTIME_STALL_BUSY_SEC", "300"))
# Host status endpoint unreachable this long => end the session (MiVpm must not stay frozen).
REALTIME_POLL_ERROR_ABORT_SECONDS = float(
    os.environ.get("LX04_REALTIME_POLL_ERROR_ABORT_SEC", "30")
)
# Do not enter MODE_IN_COMMUNICATION until native short wake ack has had time to finish.
REALTIME_CALL_ROUTE_MIN_DELAY_SECONDS = float(
    os.environ.get("LX04_REALTIME_CALL_ROUTE_MIN_DELAY_SEC", "1.6")
)
# When wake ack is suppressed (no native「我在」), enter call route sooner — matches Nabu takeover.
REALTIME_CALL_ROUTE_FAST_SECONDS = float(
    os.environ.get("LX04_REALTIME_CALL_ROUTE_FAST_SEC", "0.35")
)
# After native Speak during realtime, park call mode this long before re-entering.
REALTIME_NATIVE_SPEAK_ROUTE_COOLDOWN_SECONDS = float(
    os.environ.get("LX04_REALTIME_NATIVE_ROUTE_COOLDOWN_SEC", "2.5")
)
# Speaker APK HTTP (in-process). adb forward avoids the main-looper service queue.
DEVICE_MIC_HTTP_PORT = 8876
DEVICE_MIC_FORWARD_LOCAL_PORT = int(os.environ.get("LX04_DEVICE_MIC_FORWARD_PORT", "18876"))
# Nabu takeover rapid-wake debounce window (pq0.java = 1800ms).
REALTIME_WAKE_DEBOUNCE_SECONDS = float(os.environ.get("LX04_REALTIME_WAKE_DEBOUNCE_SEC", "1.8"))
# On-device duplex settle floor before MODE_IN_COMMUNICATION (ms): short when aivs=127.0.0.1,
# conservative when aivs is unset so any leaked native wake sound settles first.
REALTIME_MIN_SETTLE_MS_AIVS_BLOCKED = int(os.environ.get("LX04_REALTIME_SETTLE_MS_FAST", "350"))
REALTIME_MIN_SETTLE_MS_DEFAULT = int(os.environ.get("LX04_REALTIME_SETTLE_MS_SAFE", "1600"))
REALTIME_DUPLEX_IDLE_TIMEOUT_MS = int(os.environ.get("LX04_REALTIME_DUPLEX_IDLE_MS", "45000"))
REALTIME_DUPLEX_MAX_DURATION_MS = int(os.environ.get("LX04_REALTIME_DUPLEX_MAX_MS", "900000"))
REALTIME_NATIVE_RESUPPRESS_DELAY_SECONDS = float(
    os.environ.get("LX04_REALTIME_NATIVE_RESUPPRESS_DELAY_SEC", "1.5")
)
REALTIME_NATIVE_PLAYER_COOLDOWN_SECONDS = float(
    os.environ.get("LX04_REALTIME_NATIVE_PLAYER_COOLDOWN_SEC", "2.0")
)
DEVICE_LOCAL_WAKE_WAIT_SECONDS = float(
    os.environ.get("LX04_DEVICE_LOCAL_WAKE_WAIT_SEC", "0.25")
)


def normalize_asr_mode(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    if val in VALID_ASR_MODES:
        return val
    return ASR_MODE_AUDIORECORD


def get_asr_mode() -> str:
    if _active_asr_mode is not None:
        return _active_asr_mode
    return normalize_asr_mode(os.environ.get("LX04_ASR_MODE", ASR_MODE_AUDIORECORD))


def normalize_ui_mode(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    if val in VALID_UI_MODES:
        return val
    return UI_MODE_AUTO


def get_ui_mode() -> str:
    if _active_ui_mode is not None:
        return _active_ui_mode
    return normalize_ui_mode(os.environ.get("LX04_UI_MODE", UI_MODE_AUTO))


def normalize_mute_hold_mode(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    if val in VALID_MUTE_HOLD_MODES:
        return val
    return MUTE_HOLD_UNTIL_OUR_TTS


def get_mute_hold_mode() -> str:
    return normalize_mute_hold_mode(os.environ.get("LX04_MUTE_HOLD_MODE", MUTE_HOLD_UNTIL_OUR_TTS))


def normalize_wake_ack_mode(raw: str | None) -> str:
    val = (raw or "").strip().lower()
    if val in VALID_WAKE_ACK_MODES:
        return val
    return WAKE_ACK_MODE_ALLOW_SHORT


def get_wake_ack_mode() -> str:
    if _active_wake_ack_mode is not None:
        return _active_wake_ack_mode
    return normalize_wake_ack_mode(os.environ.get("LX04_WAKE_ACK_MODE", WAKE_ACK_MODE_ALLOW_SHORT))


ARB_WON = re.compile(r"from\(1\)\s*=\s*MDSPPECH.*?WAKEUP_NORMAL|MDSPPECH.*?WAKEUP_NORMAL", re.I)
_NATIVE_TTS_WAKEUP_ACK_RE = re.compile(
    r"\[TtsCard\].*onWakeup,\s*isVoiceWakeup=true",
    re.I,
)
WAKE_SPEECH_LINE = re.compile(r"Lx04WakeSpeech\s*:\s*(?P<msg>.+)$")
DUPLEX_TL_LINE = re.compile(r"Lx04DoubaoNative\s*:\s*(?P<msg>DUPLEX_TL\b.+)$")
_LOGCAT_TS_RE = re.compile(r"^(?P<ts>\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\.\d{3})\b")
NATIVE_SPEAK_RE = re.compile(
    r"(?:MICO\.cap.*?SpeechSynthesizer\.Speak|\"namespace\"\s*:\s*\"SpeechSynthesizer\".*?\"name\"\s*:\s*\"Speak\")",
    re.I,
)
SCROLL_TEXT_RE = re.compile(r"ScrollTextActivity", re.I)
# Native Xiaomi offline/local playback lines (PromptSoundPlayer / TtsPcmPlayer / micolauncher MediaPlayer)
# that bypass SpeechSynthesizer.Speak and aivs=127.0.0.1 in realtime mode.
# Explicitly denies USAGE_ALARM / STREAM_ALARM / official alarm UI and our own APK logs.
NATIVE_PLAYER_DENY_RE = re.compile(
    r"(?:"
    r"USAGE_ALARM|STREAM_ALARM"
    r"|AlarmBoom|AlarmRing|TimerBoom|ReminderBoom|CountDownBoom"
    r"|Lx04WakeSpeech|lx04onebot|DoubaoSeeduplex|Lx04Duplex"
    r"|com\.xiaomi\.micolauncher/[^\s}]*(?:Alarm|Timer|Reminder|Alert)[^\s}]*Activity"
    r")",
    re.I,
)
NATIVE_PLAYER_RE = re.compile(
    r"(?:"
    r"\bPromptSoundPlayer\b"
    r"|\bTtsPcmPlayer\b"
    r"|(?:com\.xiaomi\.micolauncher|com\.miui\.player|\bMICO\.(?:audio|player|tts|speech|media)\b).*?\bMediaPlayer\b"
    r"|\bMediaPlayer(?:Native|Service)?\b.*?(?:"
    r"PromptSound|TtsPcm|com\.xiaomi\.micolauncher|com\.miui\.player|\bMICO\."
    r"|(?:duration|dur|len|length|played)\s*[=:]\s*(?:[2-9]\d{3}|\d{5,}|[2-9](?:\.\d+)?s|\d{2,}(?:\.\d+)?s)"
    r")"
    r")",
    re.I,
)
# Official Xiaomi MicoLauncher alarm / reminder / timer firing patterns.
# Deliberately excludes generic Android AlarmManager ticks, Alerts.SetAlert/DeleteAlert,
# non-ringing MICO.alarm storeAlerts/refreshToken traffic, and our own STREAM_ALARM TTS lines.
OFFICIAL_ALARM_DENY_RE = re.compile(
    r"(?:\b(?:"
    r"storeAlerts?|saveAlerts?|loadAlerts?|getAlerts?|syncAlerts?|queryAlerts?|fetchAlerts?"
    r"|updateAlerts?|deleteAlerts?|removeAlerts?|clearAlerts?|parseAlerts?|cacheAlerts?"
    r"|refreshToken|accessToken|authToken|tokenRefresh"
    r"|SetAlert|DeleteAlert|StopAlert"
    r")(?:\b|(?=com\.xiaomi\.|Alerts\$))"
    r"|Alerts\$StoreAlerts\b)",
    re.I,
)
OFFICIAL_ALARM_RE = re.compile(
    r"(?:"
    r"(?:Alarm|Timer|Reminder|CountDown)Boom(?:Activity)?"
    r"|\bAlarmRingActivity\b"
    r"|com\.xiaomi\.micolauncher/[^\s}]*(?:Alarm|Timer|Reminder|Alert)[^\s}]*Activity"
    r"|\bMICO\.(?:alarm|reminder|alert)\b.*?\b(?:boom|alarmboom|ring|ringing|startalert|start_alert|play_?alarm|play_?ring|play_?bell|play\s+(?:alarm|ring|bell|sound)|fire|firing|trigger|triggered|bell)\b"
    r"|\"namespace\"\s*:\s*\"Alerts\".*?\"name\"\s*:\s*\"(?:StartAlert|Ring|AlertRing)\""
    r"|\bAlerts\.(?:StartAlert|Ring|AlertRing)\b"
    r"|com\.xiaomi\.micolauncher.*?USAGE_ALARM"
    r"|USAGE_ALARM.*?com\.xiaomi\.micolauncher"
    r")",
    re.I,
)


def is_official_alarm_line(line: str) -> bool:
    """True only for genuine official MicoLauncher alarm/reminder firing logcat lines."""
    if not line or OFFICIAL_ALARM_DENY_RE.search(line):
        return False
    return bool(OFFICIAL_ALARM_RE.search(line))


def is_realtime_native_player_line(line: str) -> bool:
    """True for native Xiaomi PromptSoundPlayer / TtsPcmPlayer / MediaPlayer playback lines in realtime.

    Deliberately excludes official alarms (USAGE_ALARM / AlarmBoom / etc.) and our own APK audio logs.
    """
    if not line or is_official_alarm_line(line) or NATIVE_PLAYER_DENY_RE.search(line):
        return False
    return bool(NATIVE_PLAYER_RE.search(line))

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
_ROUTE_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="lx04-route")
_TRAILING_PUNCT_RE = re.compile(r"""[\s"'。．.!！?？、,，]+$""")
_last_text, _last_at, _last_won, _in_call = "", 0.0, 0.0, False
_last_hangup_at: float = 0.0
_official_alarm_until: float = 0.0
_last_alarm_unmute_at: float = 0.0
_wake_epoch: int = 0
_WAKE_EPOCH_STATE_PATH = Path(__file__).resolve().parent.parent / "_runtime-logs" / "wake-epoch.txt"


def _load_persisted_wake_epoch() -> int:
    try:
        return max(0, int(_WAKE_EPOCH_STATE_PATH.read_text(encoding="utf-8").strip() or "0"))
    except Exception:
        return 0


def _persist_wake_epoch(epoch: int) -> None:
    try:
        _WAKE_EPOCH_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _WAKE_EPOCH_STATE_PATH.write_text(str(int(epoch)), encoding="utf-8")
    except Exception as exc:
        log(f"persist wake epoch failed: {exc}")
_last_text_epoch: int = -1
_asr_received_epoch: int = -1
_last_turn_reply_started_epoch: int = -1
_last_turn_reply_text: str = ""
_last_asr_source: str = ""
_last_scroll_suppress_at: float = 0.0
_last_native_player_suppress_at: float = 0.0
_active_asr_mode: str | None = None
_active_ui_mode: str | None = None
_active_wake_ack_mode: str | None = None
_phonebox_client: PhoneBoxClient | None = None
_query_in_flight_text = ""
_device_speech_active = False
_filler_speech_active = False
_turn_complete = True
_runtime_thinking_label: str = "思考中…"
_early_feedback_controller = EarlyFeedbackController()
_active_filler_turn_gen: int = 0
_runtime_reply_router_active: bool = False
_runtime_reply_router_timeout_ms: int = 300
_last_ops_assert_at = 0.0
_hangup_timer: threading.Timer | None = None
_post_tts_unmute_timer: threading.Timer | None = None
_wake_ack_mute_timer: threading.Timer | None = None
_no_asr_timer: threading.Timer | None = None
_warm_timer: threading.Timer | None = None
_last_warm_at = 0.0
_reassert_timer: threading.Timer | None = None
_lock = threading.Lock()
_query_lock = threading.Lock()
_mute_guard: AudioServiceMuteGuard | None = None

# Mode 3 realtime handoff state (active only when host conversation.mode == "realtime_voice"
# and realtime.handoff_after_xiaoai_wake is True).
_runtime_conversation_mode: str | None = None
_runtime_realtime_handoff: bool | None = None
_realtime_session_active: bool = False
# Set when handoff session/start begins (before _realtime_session_active). Blocks post_wake_ack master_mute.
_realtime_handoff_pending_epoch: int = -1
# True only if an older build stopped init svc mivpm and this process still owes start.
# Current realtime handoff never sets this: MiVpm stays up.
_mivpm_paused_for_realtime: bool = False
_mivpm_lock = threading.RLock()
# Monotonic time when the first continuous mic PCM arrived (ceiling clock).
_realtime_first_pcm_at: float = 0.0
_realtime_poll_error_since: float = 0.0
_realtime_activity_sig: tuple | None = None
_realtime_phonebox_push_sig: tuple | None = None
_realtime_poll_tick: int = 0
_realtime_activity_at: float = 0.0
_realtime_session_epoch: int = -1
_realtime_session_started_at: float = 0.0
_realtime_session_seen_non_idle: bool = False
_realtime_monitor_stop: threading.Event | None = None
_realtime_monitor_thread: threading.Thread | None = None
_realtime_mic_uplink: Any | None = None
_realtime_mic_uplink_factory: Callable[..., Any] | None = None
# Legacy latch: older builds denied micolauncher RECORD_AUDIO for realtime.
# Current handoff does not. Hangup still restores the op if a latch is set.
_official_record_audio_suppressed: bool = False
# After wake-ack master_mute, ALARM downlink stays silent until first mic PCM.
_realtime_downlink_unmuted: bool = False
_realtime_call_route_timer: threading.Timer | None = None
_realtime_native_resuppress_timer: threading.Timer | None = None
_realtime_native_duplex_active: bool = False
_realtime_native_duplex_epoch: int = 0
_device_aivs_ip_cached: str | None = None
_device_aivs_ip_managed_prev: str | None = None
_arb_won_in_flight: bool = False
_phonebox_orb_goto_in_flight: bool = False
_device_local_wake_synced: bool = False
_device_local_wake_active: bool = False
_device_local_wake_mode: str = ""
_device_local_wake_provider: str = ""
_device_local_wake_doubao_ready: bool = False
_device_local_wake_read_logs: bool = False
_device_local_wake_policy: str = "arbitration_won"
_device_local_duplex_owned: bool = False
_last_device_local_wake_at: float = 0.0
_last_device_local_wake_mode: str = ""
_last_device_local_wake_epoch: int = 0
_last_device_local_duplex_at: float = 0.0
_last_device_local_duplex_epoch: int = 0
_device_local_wake_event = threading.Event()
_realtime_tl_first_pcm_logged: bool = False
_realtime_tl_first_speech_seen_logged: bool = False
_realtime_tl_first_user_text_logged: bool = False
_realtime_tl_first_downlink_logged: bool = False
_realtime_tl_last_orb_state: str = ""
_realtime_tl_last_running: bool | None = None
_realtime_tl_last_ready: bool | None = None
_realtime_tl_last_recording: bool | None = None
_realtime_tl_last_playing: bool | None = None
_realtime_tl_last_speech_seen: bool | None = None
_realtime_tl_last_mic_frames: int = -1
_realtime_tl_last_mic_bytes: int = -1
_realtime_tl_last_audio_bytes: int = -1
_realtime_tl_last_audio_chunks: int = -1
_realtime_tl_last_user_text_len: int = -1
_realtime_tl_last_assistant_text_len: int = -1
_realtime_tl_last_error: str = ""
_realtime_tl_last_summary_mono: float = 0.0
_REALTIME_TL_SUMMARY_INTERVAL_SECONDS = 2.0
_REALTIME_TL_LOG_PATH = Path(__file__).resolve().parent.parent / "_runtime-logs" / "bridge-realtime-timeline.log"
_REALTIME_TL_LOG_MAX_BYTES = 4 * 1024 * 1024
_realtime_tl_file_lock = threading.Lock()
_REALTIME_TL_FORBIDDEN_KEYS = frozenset(
    {
        "api_key",
        "access_key",
        "token",
        "secret",
        "password",
        "system_prompt",
        "prompt",
        "instructions",
        "jev_key",
        "authorization",
    }
)
_REALTIME_TL_FORBIDDEN_SUBSTRINGS = (
    "api_key",
    "apikey",
    "access_key",
    "accesskey",
    "token",
    "authorization",
    "secret",
    "password",
    "bearer",
)


def _reset_realtime_tl_state_locked() -> None:
    global _realtime_tl_first_pcm_logged, _realtime_tl_first_speech_seen_logged
    global _realtime_tl_first_user_text_logged, _realtime_tl_first_downlink_logged
    global _realtime_tl_last_orb_state
    global _realtime_tl_last_running, _realtime_tl_last_ready
    global _realtime_tl_last_recording, _realtime_tl_last_playing
    global _realtime_tl_last_speech_seen
    global _realtime_tl_last_mic_frames, _realtime_tl_last_mic_bytes
    global _realtime_tl_last_audio_bytes, _realtime_tl_last_audio_chunks
    global _realtime_tl_last_user_text_len, _realtime_tl_last_assistant_text_len
    global _realtime_tl_last_error, _realtime_tl_last_summary_mono
    _realtime_tl_first_pcm_logged = False
    _realtime_tl_first_speech_seen_logged = False
    _realtime_tl_first_user_text_logged = False
    _realtime_tl_first_downlink_logged = False
    _realtime_tl_last_orb_state = ""
    _realtime_tl_last_running = None
    _realtime_tl_last_ready = None
    _realtime_tl_last_recording = None
    _realtime_tl_last_playing = None
    _realtime_tl_last_speech_seen = None
    _realtime_tl_last_mic_frames = -1
    _realtime_tl_last_mic_bytes = -1
    _realtime_tl_last_audio_bytes = -1
    _realtime_tl_last_audio_chunks = -1
    _realtime_tl_last_user_text_len = -1
    _realtime_tl_last_assistant_text_len = -1
    _realtime_tl_last_error = ""
    _realtime_tl_last_summary_mono = 0.0


def _is_realtime_tl_forbidden_key(key: str) -> bool:
    lk = key.strip().lower()
    if lk in _REALTIME_TL_FORBIDDEN_KEYS:
        return True
    return any(sub in lk for sub in _REALTIME_TL_FORBIDDEN_SUBSTRINGS)


def _resolve_realtime_tl_log_path() -> Path | None:
    explicit = os.environ.get("LX04_REALTIME_TL_LOG", "").strip()
    if explicit:
        if explicit.lower() in {"0", "off", "none", "false"}:
            return None
        return Path(explicit)
    if "PYTEST_CURRENT_TEST" in os.environ:
        return None
    return _REALTIME_TL_LOG_PATH


def _append_realtime_tl_file(line: str) -> None:
    target = _resolve_realtime_tl_log_path()
    if target is None or not line:
        return
    try:
        with _realtime_tl_file_lock:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() and target.stat().st_size >= _REALTIME_TL_LOG_MAX_BYTES:
                rotated = target.with_name(target.name + ".1")
                try:
                    if rotated.exists():
                        rotated.unlink()
                    target.replace(rotated)
                except OSError:
                    pass
            with target.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except OSError:
        pass

_ACTIVE_SPEECH_MARKERS = (
    "start() session=",
    "external_tts start",
    "proactive_orb show",
    "proactive_speak start",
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
    now = datetime.now()
    print(f"[{now:%H:%M:%S}.{now.microsecond // 1000:03d}] {msg}", flush=True)


def _extract_logcat_ts(line: str) -> str:
    m = _LOGCAT_TS_RE.search(line or "")
    if not m:
        return ""
    return re.sub(r"\s+", "T", m.group("ts").strip())


def extract_duplex_timeline_log(line: str) -> str | None:
    m = DUPLEX_TL_LINE.search(line or "")
    if not m:
        return None
    return m.group("msg").strip()


def _parse_duplex_tl_fields(msg: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for token in (msg or "").split():
        if "=" not in token:
            continue
        k, v = token.split("=", 1)
        k = k.strip()
        if k:
            fields[k] = v.strip()
    return fields


def _handle_device_duplex_tl_message(
    msg: str,
    *,
    use_adb: bool = True,
    api_base: str | None = None,
    ui_mode: str | None = None,
    asr_mode: str | None = None,
) -> None:
    """Track on-device local wake & local-initiated Doubao duplex lifecycle from DUPLEX_TL lines."""
    global _wake_epoch, _in_call, _last_hangup_at
    global _realtime_session_active, _realtime_session_epoch, _realtime_session_started_at
    global _realtime_handoff_pending_epoch, _realtime_native_duplex_active, _realtime_native_duplex_epoch
    global _realtime_mic_epoch, _device_local_duplex_owned
    global _last_device_local_wake_at, _last_device_local_wake_mode, _last_device_local_wake_epoch
    global _last_device_local_duplex_at, _last_device_local_duplex_epoch

    fields = _parse_duplex_tl_fields(msg)
    ev = fields.get("event", "").strip()
    if not ev:
        return
    try:
        ep = int(fields.get("epoch") or 0)
    except ValueError:
        ep = 0
    now_mono = time.monotonic()

    if ev in {"local_wake_detected", "local_realtime_launch", "local_turn_launch", "local_ui_switch_start"}:
        mode = fields.get("mode", "").strip().lower()
        if not mode:
            if ev == "local_realtime_launch":
                mode = REALTIME_CONVERSATION_MODE
            elif ev == "local_turn_launch":
                mode = "onebot"
        with _lock:
            if ep > _wake_epoch:
                _wake_epoch = ep
            _last_device_local_wake_at = now_mono
            if mode:
                _last_device_local_wake_mode = mode
            if ep > 0:
                _last_device_local_wake_epoch = ep
        _device_local_wake_event.set()
        if ep > 0:
            _persist_wake_epoch(ep)
        return

    if ev == "duplex_start" and fields.get("localInitiated", "").lower() == "true":
        with _lock:
            if ep > _wake_epoch:
                _wake_epoch = ep
            eff_ep = ep if ep > 0 else _wake_epoch
            _last_device_local_duplex_at = now_mono
            _last_device_local_duplex_epoch = eff_ep
            _last_device_local_wake_at = now_mono
            _last_device_local_wake_mode = REALTIME_CONVERSATION_MODE
            _last_device_local_wake_epoch = eff_ep
            _realtime_native_duplex_active = True
            _realtime_native_duplex_epoch = eff_ep
            _realtime_session_active = True
            _realtime_session_epoch = eff_ep
            _realtime_mic_epoch = eff_ep
            _realtime_session_started_at = now_mono
            _realtime_handoff_pending_epoch = -1
            _device_local_duplex_owned = True
            _in_call = True
        _device_local_wake_event.set()
        if eff_ep > 0:
            _persist_wake_epoch(eff_ep)
        log_realtime_tl(
            "device_local_duplex_observed",
            epoch=eff_ep,
            trigger=fields.get("trigger") or "local",
        )
        if use_adb and not is_official_alarm_active():
            def _bg_suppress() -> None:
                try:
                    _suppress_competing_playback()
                    _schedule_realtime_native_resuppress(
                        epoch=eff_ep,
                        use_adb=True,
                        reason="device_local_duplex",
                    )
                except Exception as exc:
                    log(f"device_local_duplex background suppress failed: {exc}")

            threading.Thread(
                target=_bg_suppress,
                name=f"lx04-local-rt-suppress-{eff_ep}",
                daemon=True,
            ).start()
        return

    if ev in {
        "local_session_end_standby",
        "local_realtime_session_ended",
        "local_realtime_start_failed",
        "local_wake_cancelled_by_arbitration",
        "session_end",
    }:
        cleared = False
        cleared_ep = ep
        with _lock:
            should_clear = _device_local_duplex_owned and (
                ev != "session_end"
                or ep <= 0
                or ep == _realtime_native_duplex_epoch
                or ep == _realtime_session_epoch
            )
            if should_clear:
                cleared = True
                cleared_ep = ep or _realtime_native_duplex_epoch or _realtime_session_epoch
                _device_local_duplex_owned = False
                _realtime_native_duplex_active = False
                _realtime_native_duplex_epoch = 0
                _realtime_session_active = False
                _realtime_session_epoch = -1
                _realtime_handoff_pending_epoch = -1
                _in_call = False
                _last_hangup_at = time.time()
                _reset_realtime_tl_state_locked()
        if cleared:
            _cancel_realtime_native_resuppress_timer()
            if use_adb:
                try:
                    _restore_official_record_audio(f"device_local_{ev}")
                except Exception:
                    pass
            log_realtime_tl(
                "device_local_duplex_ended",
                epoch=cleared_ep,
                eventSrc=ev,
                reason=fields.get("reason") or "-",
            )
        return

    if ev in {"local_official_alarm_detected", "local_alarm_detected"}:
        with _lock:
            if _device_local_duplex_owned:
                _device_local_duplex_owned = False
                _realtime_native_duplex_active = False
                _realtime_native_duplex_epoch = 0
                _realtime_session_active = False
                _realtime_session_epoch = -1
                _realtime_handoff_pending_epoch = -1
                _in_call = False
        log_realtime_tl("device_local_alarm_observed", epoch=ep)


def log_realtime_tl(
    event: str,
    *,
    epoch: int | None = None,
    sid: int | str | None = None,
    **fields: Any,
) -> None:
    """Emit a single-line millisecond-aligned bridge diagnostic event (never logs secrets)."""
    now = datetime.now()
    wall = f"{now:%Y-%m-%dT%H:%M:%S}.{now.microsecond // 1000:03d}"
    mono_ms = int(time.monotonic() * 1000)
    ep = 0 if epoch is None else int(epoch)
    parts = [
        "realtime_tl",
        f"epoch={ep}",
    ]
    if sid is not None and str(sid) != "":
        parts.append(f"sid={sid}")
    parts.append(f"event={event}")
    parts.append(f"monoMs={mono_ms}")
    parts.append(f"wall={wall}")
    for key, val in fields.items():
        if val is None:
            continue
        if _is_realtime_tl_forbidden_key(key):
            continue
        sval = str(val).replace("\r", " ").replace("\n", " ").strip()
        if sval.lower().startswith("bearer ") or sval.lower().startswith("authorization:"):
            continue
        parts.append(f"{key}={sval}")
    line = f"[{now:%H:%M:%S}.{now.microsecond // 1000:03d}] {' '.join(parts)}"
    print(line, flush=True)
    _append_realtime_tl_file(line)


def adb(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [ADB, "-s", SERIAL, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def _on_mute_guard_watchdog() -> None:
    """When host mute watchdog fires after long silence, also release micolauncher PLAY_AUDIO.

    In realtime voice mode, the 90s mute watchdog MUST NOT restore micolauncher PLAY_AUDIO=allow
    (that allowed native XiaoAi cloud TTS to overlap call mode and reboot the speaker).
    """
    if get_asr_mode() != ASR_MODE_OFFICIAL_INTERCEPT:
        return
    try:
        _device_local_restore("mute_watchdog")
    except Exception:
        pass
    if _realtime_keeps_mico_play_audio_ignored():
        log("mute watchdog skipped micolauncher PLAY_AUDIO allow (realtime mode active)")
        return
    _allow_mico_play_audio("mute_watchdog")


def get_mute_guard() -> AudioServiceMuteGuard:
    global _mute_guard
    if _mute_guard is None:
        _mute_guard = AudioServiceMuteGuard(
            adb_runner=adb,
            log_fn=lambda m: log(f"audio-mute: {m}"),
            on_watchdog=_on_mute_guard_watchdog,
        )
    return _mute_guard


def set_mute_guard(guard: AudioServiceMuteGuard | None) -> None:
    global _mute_guard
    _mute_guard = guard


def get_phonebox_client() -> PhoneBoxClient:
    global _phonebox_client
    if _phonebox_client is None or _phonebox_client.agent_url != PHONEBOX_API.rstrip("/"):
        _phonebox_client = PhoneBoxClient(PHONEBOX_API, timeout=1.5)
    return _phonebox_client


def set_phonebox_client(client: PhoneBoxClient | None) -> None:
    global _phonebox_client
    _phonebox_client = client


def _try_phonebox_goto(page: str, *, countdown: int = 0) -> bool:
    """Switch PhoneBox page via official public POST /api/goto/<page>?countdown=0."""
    t0 = time.monotonic()
    try:
        _ensure_phonebox_instant_switch()
        get_phonebox_client().goto_page(page, countdown=countdown)
        _set_phonebox_current_page(page)
        cost_ms = int(max(0.0, (time.monotonic() - t0) * 1000.0))
        log(f"phonebox goto ok page={page} countdown={countdown}")
        log_realtime_tl(
            "phonebox_goto",
            epoch=_wake_epoch,
            page=page,
            countdown=countdown,
            ok=True,
            costMs=cost_ms,
        )
        return True
    except Exception as exc:
        cost_ms = int(max(0.0, (time.monotonic() - t0) * 1000.0))
        log(f"phonebox goto unavailable (page={page}): {exc}")
        log_realtime_tl(
            "phonebox_goto",
            epoch=_wake_epoch,
            page=page,
            countdown=countdown,
            ok=False,
            costMs=cost_ms,
            errClass=type(exc).__name__,
        )
        return False




_phonebox_instant_switch_ready = False
_phonebox_instant_switch_page = ""
_phonebox_orb_idle_sec_ensured = 0
_phonebox_current_page: str | None = None
_phonebox_page_updated_at: float = 0.0
_phonebox_orb_page_explicit: bool = _PHONEBOX_ORB_PAGE_ENV_SET
_phonebox_home_page_explicit: bool = _PHONEBOX_HOME_PAGE_ENV_SET
_runtime_phonebox_orb_page: str | None = None
_runtime_phonebox_home_page: str | None = None


def _get_phonebox_orb_page() -> str:
    """Resolve active wake target page: explicit env/CLI/override wins, else server config orb_page_id."""
    if _phonebox_orb_page_explicit or PHONEBOX_ORB_PAGE != _DEFAULT_PHONEBOX_ORB_PAGE:
        return PHONEBOX_ORB_PAGE.strip() or _DEFAULT_PHONEBOX_ORB_PAGE
    if _runtime_phonebox_orb_page:
        return _runtime_phonebox_orb_page
    return PHONEBOX_ORB_PAGE.strip() or _DEFAULT_PHONEBOX_ORB_PAGE


def _get_phonebox_home_page() -> str:
    """Resolve standby home page: explicit env/CLI/override wins, else server config home_page."""
    if _phonebox_home_page_explicit or PHONEBOX_HOME_PAGE != _DEFAULT_PHONEBOX_HOME_PAGE:
        return PHONEBOX_HOME_PAGE.strip() or _DEFAULT_PHONEBOX_HOME_PAGE
    if _runtime_phonebox_home_page:
        return _runtime_phonebox_home_page
    return PHONEBOX_HOME_PAGE.strip() or _DEFAULT_PHONEBOX_HOME_PAGE


def _sync_phonebox_pages_from_snapshot(snap: dict[str, Any] | None) -> None:
    """Adopt server-configured phonebox.orb_page_id / home_page from /api/orb snapshot."""
    global _runtime_phonebox_orb_page, _runtime_phonebox_home_page
    if not isinstance(snap, dict):
        return
    pb = snap.get("phonebox")
    if not isinstance(pb, dict):
        return
    orb_id = str(pb.get("orb_page_id") or "").strip()
    if orb_id:
        _runtime_phonebox_orb_page = orb_id
    home_id = str(pb.get("home_page") or "").strip()
    if home_id:
        _runtime_phonebox_home_page = home_id


def _get_thinking_label() -> str:
    with _lock:
        raw = _runtime_thinking_label
    return (raw or "").strip() or "思考中…"


def get_early_feedback_controller() -> EarlyFeedbackController:
    return _early_feedback_controller


def _sync_early_feedback_from_snapshot(snap: dict[str, Any] | None) -> None:
    """Adopt host display.thinking_label and [early_feedback] config from /api/orb snapshots."""
    global _runtime_thinking_label
    if not isinstance(snap, dict):
        return
    disp = snap.get("display")
    if isinstance(disp, dict):
        lbl = str(disp.get("thinking_label") or "").strip()
        if lbl:
            with _lock:
                _runtime_thinking_label = lbl
    ef = snap.get("early_feedback")
    if isinstance(ef, dict):
        cur = _early_feedback_controller.config
        raw_phrases = ef.get("filler_phrases")
        if isinstance(raw_phrases, list) and all(isinstance(p, str) for p in raw_phrases):
            phrases = tuple(p.strip() for p in raw_phrases if p.strip())
        else:
            phrases = cur.filler_phrases
        try:
            min_wait = max(0, int(ef.get("min_expected_wait_ms", cur.min_expected_wait_ms)))
        except (TypeError, ValueError):
            min_wait = cur.min_expected_wait_ms
        _early_feedback_controller.update_config(
            EarlyFeedbackConfig(
                enabled=bool(ef.get("enabled", cur.enabled)),
                speak_filler=bool(ef.get("speak_filler", cur.speak_filler)),
                filler_phrases=phrases,
                min_expected_wait_ms=min_wait,
                realtime_speak_filler=bool(ef.get("realtime_speak_filler", cur.realtime_speak_filler)),
            )
        )
    rr = snap.get("reply_router")
    if isinstance(rr, dict):
        global _runtime_reply_router_active, _runtime_reply_router_timeout_ms
        with _lock:
            _runtime_reply_router_active = bool(rr.get("active", False))
            try:
                _runtime_reply_router_timeout_ms = max(
                    50, int(rr.get("timeout_ms", _runtime_reply_router_timeout_ms))
                )
            except (TypeError, ValueError):
                pass


def is_reply_router_active() -> bool:
    """True only when host reported [reply_router] enabled AND configured with an API key."""
    with _lock:
        return bool(_runtime_reply_router_active)


def fetch_reply_route(
    text: str,
    *,
    api_base: str | None = None,
    timeout_ms: int | None = None,
) -> dict[str, Any] | None:
    """Query host POST /api/early-feedback/route for a structured pacing label (secret-free)."""
    with _lock:
        eff_timeout_ms = int(timeout_ms if timeout_ms is not None else _runtime_reply_router_timeout_ms)
    http_timeout = max(0.25, float(eff_timeout_ms) / 1000.0 + 0.2)
    try:
        res = api_json(
            "/api/early-feedback/route",
            {"text": text},
            api_base=api_base,
            timeout=http_timeout,
        )
    except Exception as exc:
        log(f"reply_router request failed -> fallback early_feedback: {type(exc).__name__}")
        return None
    if not isinstance(res, dict):
        return None
    return res


def fetch_early_filler(
    text: str,
    *,
    salt: int = 0,
    api_base: str | None = None,
) -> FillerAudioClip | None:
    """Request a pre-cached or host-synthesized (play_audio=False) short filler WAV URL."""
    try:
        res = api_json(
            "/api/early-feedback/filler",
            {"text": text, "salt": int(salt)},
            api_base=api_base,
            timeout=5.0,
        )
    except Exception as exc:
        log(f"early filler fetch failed: {exc}")
        return None
    if not isinstance(res, dict) or res.get("early_filler") is not True or res.get("enabled") is False:
        return None
    audio_url = str(res.get("audio_url") or "").strip()
    if not audio_url or not is_early_filler_audio_url(audio_url):
        return None
    raw_path = res.get("audio_path")
    return FillerAudioClip(
        phrase=str(res.get("phrase") or ""),
        wav_path=Path(raw_path) if isinstance(raw_path, str) and raw_path else None,
        audio_url=audio_url,
        duration_ms=int(res.get("duration_ms") or res.get("audio_duration_ms") or 0),
        provider=str(res.get("provider") or "wav_fallback"),
        cached=bool(res.get("cached", False)),
    )


def _cancel_early_filler(
    *,
    turn_gen: int | None = None,
    for_formal: bool = False,
    reason: str = "",
) -> bool:
    """Cancel pending/playing early filler so formal TTS or a new wake is never stolen."""
    global _filler_speech_active, _active_filler_turn_gen
    with _lock:
        if turn_gen is None or _active_filler_turn_gen <= turn_gen:
            _active_filler_turn_gen = 0
    if for_formal:
        stopped = _early_feedback_controller.cancel_for_formal_audio(turn_gen)
    else:
        stopped = _early_feedback_controller.cancel(turn_gen)
    if stopped:
        with _lock:
            _filler_speech_active = False
        if reason:
            log(f"early filler stopped ({reason})")
    return stopped


def stop_active_turn_on_bridge(
    *,
    reason: str = "user_stop",
    use_adb: bool = True,
    api_base: str | None = None,
    reset_orb_idle: bool = False,
) -> dict[str, Any]:
    """Cancel active early filler, stop device TTS/duplex playback, and cleanly end the active bridge turn."""
    global _in_call, _device_speech_active, _filler_speech_active, _turn_complete, _query_in_flight_text
    global _realtime_session_active, _realtime_session_epoch, _realtime_handoff_pending_epoch
    global _realtime_session_seen_non_idle, _device_local_duplex_owned
    global _realtime_tl_first_pcm_logged, _realtime_tl_first_speech_seen_logged
    global _realtime_tl_first_user_text_logged, _realtime_tl_first_downlink_logged
    global _realtime_tl_last_orb_state
    _cancel_hangup_timer()
    _cancel_wake_ack_mute_timer()
    _cancel_no_asr_timer()
    _cancel_post_tts_unmute_timer()
    _cancel_realtime_call_route_timer()
    _cancel_realtime_native_resuppress_timer()
    filler_stopped = _cancel_early_filler(reason=reason)
    with _lock:
        was_speaking = bool(_device_speech_active)
        was_in_call = bool(_in_call)
        was_realtime = bool(_realtime_session_active or _realtime_native_duplex_active or _device_local_duplex_owned)
        duplex_epoch = _realtime_native_duplex_epoch or _realtime_mic_epoch
        _device_speech_active = False
        _filler_speech_active = False
        _in_call = False
        _turn_complete = True
        _query_in_flight_text = ""
        _realtime_session_active = False
        _realtime_session_epoch = -1
        _realtime_handoff_pending_epoch = -1
        _realtime_session_seen_non_idle = False
        _device_local_duplex_owned = False
        _reset_realtime_tl_state_locked()
    if was_realtime:
        _stop_realtime_session_monitor()
        stop_device_realtime_native_duplex(epoch=duplex_epoch, use_adb=use_adb, reason=reason)
        _stop_realtime_mic_uplink(use_adb=use_adb, epoch=duplex_epoch)
        try:
            api_json("/api/realtime/session/stop", {}, api_base=api_base, timeout=3.0)
        except Exception:
            pass
    if use_adb:
        try:
            _stop_tts_via_service()
        except Exception as exc:
            log(f"stop_active_turn_on_bridge stop_tts failed: {exc}")
        if not is_official_alarm_active():
            try:
                _release_mute_guard(reason, force=True)
            except Exception as exc:
                log(f"stop_active_turn_on_bridge release_mute_guard failed: {exc}")
            try:
                _device_local_restore(reason)
            except Exception as exc:
                log(f"stop_active_turn_on_bridge local_restore failed: {exc}")
            try:
                _allow_mico_play_audio(reason)
            except Exception as exc:
                log(f"stop_active_turn_on_bridge allow_mico failed: {exc}")
    if reset_orb_idle:
        set_orb("idle", "", api_base=api_base, tts_done=True, keep_orb=False)
    log(
        f"bridge turn stopped ({reason}, filler_stopped={filler_stopped}, "
        f"was_speaking={was_speaking}, was_in_call={was_in_call}, was_realtime={was_realtime})"
    )
    log_realtime_tl(
        "stop_turn",
        epoch=duplex_epoch,
        reason=reason,
        wasRealtime=was_realtime,
        wasSpeaking=was_speaking,
        wasInCall=was_in_call,
    )
    if was_realtime:
        log(f"user_stop realtime handoff ({reason}) -> hangup_to_standby")
        hangup_to_standby(
            use_adb=use_adb,
            api_base=api_base,
            force=True,
            keep_mute_for_phonebox=False,
        )
    return {
        "ok": True,
        "reason": reason,
        "filler_stopped": filler_stopped,
        "was_speaking": was_speaking,
        "was_in_call": was_in_call,
        "was_realtime": was_realtime,
    }


def reset_early_feedback_state() -> None:
    """Cancel active filler and reset host-side early feedback & reply router state (primarily for tests)."""
    global _filler_speech_active, _active_filler_turn_gen, _runtime_thinking_label
    global _runtime_reply_router_active, _runtime_reply_router_timeout_ms
    _early_feedback_controller.reset()
    _early_feedback_controller.update_config(EarlyFeedbackConfig())
    with _lock:
        _filler_speech_active = False
        _active_filler_turn_gen = 0
        _runtime_thinking_label = "思考中…"
        _runtime_reply_router_active = False
        _runtime_reply_router_timeout_ms = 300


def _sync_runtime_mode_from_snapshot(snap: dict[str, Any] | None) -> None:
    """Adopt host conversation.mode and realtime.handoff_after_xiaoai_wake from existing host APIs."""
    global _runtime_conversation_mode, _runtime_realtime_handoff
    if not isinstance(snap, dict):
        return

    mode: str | None = None
    handoff: bool | None = None

    raw_mode = snap.get("conversation_mode")
    if isinstance(raw_mode, str) and raw_mode.strip():
        mode = raw_mode.strip().lower()

    rt_block = snap.get("realtime")
    if isinstance(rt_block, dict) and "handoff_after_xiaoai_wake" in rt_block:
        handoff = bool(rt_block["handoff_after_xiaoai_wake"])

    if "handoff_after_xiaoai_wake" in snap:
        handoff = bool(snap["handoff_after_xiaoai_wake"])

    # Also support GET /api/settings payload shape: {"settings": {"conversation": ..., "realtime": ...}}
    settings_block = snap.get("settings")
    if isinstance(settings_block, dict):
        conv_cfg = settings_block.get("conversation")
        if isinstance(conv_cfg, dict) and isinstance(conv_cfg.get("mode"), str) and conv_cfg["mode"].strip():
            mode = conv_cfg["mode"].strip().lower()
        rt_cfg = settings_block.get("realtime")
        if isinstance(rt_cfg, dict) and "handoff_after_xiaoai_wake" in rt_cfg:
            handoff = bool(rt_cfg["handoff_after_xiaoai_wake"])

    if mode is None and handoff is None:
        return
    with _lock:
        if mode is not None:
            _runtime_conversation_mode = mode
        if handoff is not None:
            _runtime_realtime_handoff = handoff


def sync_realtime_handoff_config(*, api_base: str | None = None) -> tuple[str | None, bool | None]:
    """Learn conversation.mode + realtime.handoff_after_xiaoai_wake from existing host HTTP API."""
    for path in ("/api/realtime/session/status", "/api/settings"):
        try:
            data = api_json(path, api_base=api_base, timeout=3.0)
            _sync_runtime_mode_from_snapshot(data)
            with _lock:
                mode, handoff = _runtime_conversation_mode, _runtime_realtime_handoff
            if mode is not None and handoff is not None:
                return mode, handoff
        except Exception as exc:
            log(f"realtime config probe failed ({path}): {exc}")
    with _lock:
        return _runtime_conversation_mode, _runtime_realtime_handoff


def is_realtime_handoff_enabled(
    *,
    orb_snapshot: dict[str, Any] | None = None,
    api_base: str | None = None,
    allow_http_probe: bool = False,
) -> bool:
    """True only when host conversation.mode == 'realtime_voice' AND handoff_after_xiaoai_wake is True."""
    if isinstance(orb_snapshot, dict):
        _sync_runtime_mode_from_snapshot(orb_snapshot)
        if "conversation_mode" in orb_snapshot:
            mode = str(orb_snapshot.get("conversation_mode") or "").strip().lower()
            if mode != REALTIME_CONVERSATION_MODE:
                return False
            rt_block = orb_snapshot.get("realtime")
            if isinstance(rt_block, dict) and "handoff_after_xiaoai_wake" in rt_block:
                return bool(rt_block["handoff_after_xiaoai_wake"])
            if "handoff_after_xiaoai_wake" in orb_snapshot:
                return bool(orb_snapshot["handoff_after_xiaoai_wake"])
            # Snapshot confirmed realtime_voice without handoff flag -> probe status/settings once.
            sync_realtime_handoff_config(api_base=api_base)
            with _lock:
                return (
                    _runtime_conversation_mode == REALTIME_CONVERSATION_MODE
                    and bool(_runtime_realtime_handoff)
                )

    if allow_http_probe:
        sync_realtime_handoff_config(api_base=api_base)

    with _lock:
        return (
            _runtime_conversation_mode == REALTIME_CONVERSATION_MODE
            and bool(_runtime_realtime_handoff)
        )


def is_realtime_session_active() -> bool:
    """True after wake handoff has handed mic + speaker + orb over to RealtimeHostSession."""
    with _lock:
        return bool(_realtime_session_active)


def is_realtime_handoff_pending() -> bool:
    """True while session/start is in flight for the current wake epoch (Mode 3 handoff)."""
    with _lock:
        if _realtime_handoff_pending_epoch < 0:
            return False
        return bool(_in_call) and _realtime_handoff_pending_epoch == _wake_epoch


def _realtime_suppresses_master_mute() -> bool:
    """Realtime handoff must not use master_mute (silences STREAM_ALARM / call downlink)."""
    return is_realtime_session_active() or is_realtime_handoff_pending() or is_realtime_handoff_enabled()


def _realtime_keeps_mico_play_audio_ignored() -> bool:
    """True while Mode 3 realtime is active, pending, or configured (unless an official alarm fires).

    Keeping micolauncher PLAY_AUDIO=ignore across realtime standby/watchdog prevents native XiaoAi
    '我在' / cloud TTS / offline TtsPcmPlayer from overlapping MODE_IN_COMMUNICATION + 24k AudioTrack
    (which caused full-device reboots on 12-10 even on Nabu takeover when PLAY_AUDIO was left allow).
    Official alarms still take priority and force PLAY_AUDIO=allow immediately.
    """
    if is_official_alarm_active():
        return False
    return (
        is_realtime_session_active()
        or is_realtime_handoff_pending()
        or is_realtime_handoff_enabled()
    )


def _probe_device_aivs_ip(*, use_adb: bool = True, refresh: bool = False) -> str:
    """Read persist.mi.aivs.ip on the speaker (cached unless refresh=True)."""
    global _device_aivs_ip_cached
    if not use_adb:
        return ""
    if _device_aivs_ip_cached is not None and not refresh:
        return _device_aivs_ip_cached
    try:
        res = adb("shell", "getprop", "persist.mi.aivs.ip")
        val = (res.stdout or "").strip()
    except Exception:
        val = ""
    _device_aivs_ip_cached = val
    return val


def _compute_realtime_min_settle_ms(*, use_adb: bool = True) -> int:
    """Return quiet settle floor (ms) before on-device MODE_IN_COMMUNICATION.

    When persist.mi.aivs.ip is 127.0.0.1 (matching Nabu deployment guide), native cloud TTS is
    blocked at the source so a short settle floor suffices. Otherwise keep a conservative floor
    overlapped with Doubao WS handshake so any leaked native wake sound finishes before setMode(3).
    """
    override = os.environ.get("LX04_REALTIME_MIN_SETTLE_MS", "").strip()
    if override:
        try:
            return max(0, min(5000, int(override)))
        except ValueError:
            pass
    aivs_ip = _probe_device_aivs_ip(use_adb=use_adb, refresh=False)
    if aivs_ip == "127.0.0.1":
        return max(0, int(REALTIME_MIN_SETTLE_MS_AIVS_BLOCKED))
    return max(0, int(REALTIME_MIN_SETTLE_MS_DEFAULT))


def _configure_realtime_native_suppression(*, use_adb: bool = True, reason: str = "realtime_sync") -> None:
    """Enforce Nabu-grade native audio suppression when host is configured in Mode 3 realtime."""
    global _device_aivs_ip_cached, _device_aivs_ip_managed_prev
    if not use_adb or not is_realtime_handoff_enabled() or is_official_alarm_active():
        return
    _ignore_mico_play_audio(reason)
    _suppress_phonebox_audio()
    aivs_ip = _probe_device_aivs_ip(use_adb=True, refresh=True)
    if aivs_ip == "127.0.0.1":
        log("realtime native suppression verified: micolauncher PLAY_AUDIO=ignore, persist.mi.aivs.ip=127.0.0.1")
        return
    manage_aivs = os.environ.get("LX04_REALTIME_MANAGE_AIVS", "").strip().lower() in {"1", "true", "yes"}
    if manage_aivs:
        try:
            if _device_aivs_ip_managed_prev is None:
                _device_aivs_ip_managed_prev = aivs_ip
            adb("shell", "setprop", "persist.mi.aivs.ip", "127.0.0.1")
            _device_aivs_ip_cached = "127.0.0.1"
            log("realtime native suppression: set persist.mi.aivs.ip=127.0.0.1 (LX04_REALTIME_MANAGE_AIVS=1)")
            return
        except Exception as exc:
            log(f"realtime persist.mi.aivs.ip set failed: {exc}")
    log(
        f"realtime native suppression note: PLAY_AUDIO=ignore enforced, persist.mi.aivs.ip={aivs_ip or '<empty>'} "
        f"(using conservative settle_ms={REALTIME_MIN_SETTLE_MS_DEFAULT}; "
        "run scripts/mode3-realtime-enable.ps1 for full Nabu-parity aivs suppression)"
    )


def _restore_managed_aivs_ip_if_needed(*, use_adb: bool = True, reason: str = "bridge_exit") -> None:
    global _device_aivs_ip_managed_prev, _device_aivs_ip_cached
    prev = _device_aivs_ip_managed_prev
    if prev is None:
        return
    _device_aivs_ip_managed_prev = None
    _device_aivs_ip_cached = prev
    if not use_adb:
        return
    try:
        adb("shell", "setprop", "persist.mi.aivs.ip", prev)
        log(f"restored persist.mi.aivs.ip={prev or '<empty>'} ({reason})")
    except Exception as exc:
        log(f"restore persist.mi.aivs.ip failed ({reason}): {exc}")


def _mark_realtime_handoff_pending(epoch: int) -> None:
    global _realtime_handoff_pending_epoch
    with _lock:
        _realtime_handoff_pending_epoch = int(epoch)


def _clear_realtime_handoff_pending(*, epoch: int | None = None) -> None:
    global _realtime_handoff_pending_epoch
    with _lock:
        if epoch is None or _realtime_handoff_pending_epoch == int(epoch):
            _realtime_handoff_pending_epoch = -1


def set_realtime_mic_uplink_factory(factory: Callable[..., Any] | None) -> None:
    """Inject a custom Mode 3 mic uplink controller factory (e.g. for tests or custom capture)."""
    global _realtime_mic_uplink_factory
    with _lock:
        _realtime_mic_uplink_factory = factory


def reset_realtime_handoff_state(*, clear_cached_mode: bool = True) -> None:
    """Reset Mode 3 wake-handoff state, stopping any active monitor or mic uplink (mainly for tests)."""
    global _runtime_conversation_mode, _runtime_realtime_handoff, _official_record_audio_suppressed
    global _realtime_session_active, _realtime_session_epoch
    global _realtime_session_started_at, _realtime_session_seen_non_idle
    global _realtime_handoff_pending_epoch
    global _device_mic_forward_ready, _realtime_mic_epoch, _realtime_downlink_unmuted
    global _realtime_native_duplex_active, _realtime_native_duplex_epoch
    global _device_aivs_ip_cached, _device_aivs_ip_managed_prev, _arb_won_in_flight
    global _phonebox_orb_goto_in_flight
    global _last_native_player_suppress_at
    global _realtime_first_pcm_at
    global _device_local_wake_synced, _device_local_wake_active, _device_local_wake_mode
    global _device_local_wake_provider, _device_local_wake_doubao_ready, _device_local_wake_read_logs
    global _device_local_wake_policy, _device_local_duplex_owned
    global _last_device_local_wake_at, _last_device_local_wake_mode, _last_device_local_wake_epoch
    global _last_device_local_duplex_at, _last_device_local_duplex_epoch
    global _realtime_tl_first_pcm_logged, _realtime_tl_first_speech_seen_logged
    global _realtime_tl_first_user_text_logged, _realtime_tl_first_downlink_logged
    global _realtime_tl_last_orb_state
    _device_mic_forward_ready = False
    _realtime_mic_epoch = 0
    _realtime_downlink_unmuted = False
    _realtime_native_duplex_active = False
    _realtime_native_duplex_epoch = 0
    _device_aivs_ip_cached = None
    _device_aivs_ip_managed_prev = None
    _arb_won_in_flight = False
    _phonebox_orb_goto_in_flight = False
    _last_native_player_suppress_at = 0.0
    _realtime_first_pcm_at = 0.0
    _device_local_wake_synced = False
    _device_local_wake_active = False
    _device_local_wake_mode = ""
    _device_local_wake_provider = ""
    _device_local_wake_doubao_ready = False
    _device_local_wake_read_logs = False
    _device_local_wake_policy = "arbitration_won"
    _device_local_duplex_owned = False
    _last_device_local_wake_at = 0.0
    _last_device_local_wake_mode = ""
    _last_device_local_wake_epoch = 0
    _last_device_local_duplex_at = 0.0
    _last_device_local_duplex_epoch = 0
    _device_local_wake_event.clear()
    _reset_realtime_tl_state_locked()
    _cancel_realtime_call_route_timer()
    _cancel_realtime_native_resuppress_timer()
    _stop_realtime_session_monitor()
    _stop_realtime_mic_uplink(use_adb=False)
    if _mivpm_paused_for_realtime:
        try:
            _resume_mivpm_after_realtime_mic(reason="reset_realtime_handoff_state")
        except Exception as exc:
            log(f"MiVpm resume failed (reset): {exc}")
    with _lock:
        _realtime_session_active = False
        _realtime_session_epoch = -1
        _realtime_handoff_pending_epoch = -1
        _realtime_session_started_at = 0.0
        _realtime_session_seen_non_idle = False
        _realtime_downlink_unmuted = False
        _device_local_duplex_owned = False
        if clear_cached_mode:
            _runtime_conversation_mode = None
            _runtime_realtime_handoff = None
        _official_record_audio_suppressed = False


def _set_phonebox_current_page(page: str | None) -> None:
    """Record the last known PhoneBox page locally (used to avoid redundant orb goto reloads)."""
    global _phonebox_current_page, _phonebox_page_updated_at
    cleaned = (page or "").strip() or None
    with _lock:
        _phonebox_current_page = cleaned
        _phonebox_page_updated_at = time.time() if cleaned is not None else 0.0


def _get_phonebox_current_page() -> str | None:
    """Return current PhoneBox page from client API if available, otherwise local cached state."""
    try:
        client = get_phonebox_client()
        getter = getattr(client, "get_current_page", None)
        if callable(getter):
            live_page = getter()
            if isinstance(live_page, str) and live_page.strip():
                _set_phonebox_current_page(live_page.strip())
                return live_page.strip()
    except Exception as exc:
        log(f"phonebox current page probe failed: {exc}")
    with _lock:
        return _phonebox_current_page


def _is_on_phonebox_orb_page() -> bool:
    """True when PhoneBox is known to be currently showing the active wake target page."""
    cur = _get_phonebox_current_page()
    return bool(cur) and cur == _get_phonebox_orb_page()


def _is_confirmed_off_orb_page() -> bool:
    """True ONLY when PhoneBox is confirmed on a non-wake page (e.g. returned to home).

    Conservative by design: when already on the wake page OR current page is unknown, returns False
    so wait keepalive relies on idleSec renewal + thinking push and never causes a page-reload flash.
    """
    cur = _get_phonebox_current_page()
    if not cur:
        return False
    return cur != _get_phonebox_orb_page()


def _compute_tts_hangup_fallback_seconds(audio_duration_ms: int) -> float:
    """Compute miss-report safety hangup timeout following real audio_duration_ms.

    Normal hangup is driven by `tts_play completed`; this timer only fires if that
    logcat marker is missed, so it must cover long replies (e.g. 170s+) with a wide
    safety ceiling (~10 minutes) instead of truncating at 75s.
    """
    dur_sec = max(0.0, float(audio_duration_ms or 0) / 1000.0)
    return max(
        TTS_HANGUP_FALLBACK_MIN_SECONDS,
        min(TTS_HANGUP_FALLBACK_MAX_SECONDS, dur_sec + TTS_HANGUP_FALLBACK_BUFFER_SECONDS),
    )


def _ensure_phonebox_instant_switch(*, min_idle_sec: int | None = None) -> None:
    """Force PhoneBox minDwell/switchCountdown to 0 and safe wake-page idleSec.

    - minDwellSec=0 / switchCountdownSec=0 (8f5e6eb): immediate wake goto without countdown banner.
    - Active wake page idleSec >= target_idle (unless explicitly 0): prevents PhoneBox from
      kicking the page back to home during long chat waits or long TTS playback (e.g. 170s+).
    - Supports dynamically bumping idleSec higher when a reply requires more time than the base floor.
    - Preserves custom-html-only widget config untouched (never rewrites options.url).
    """
    global _phonebox_instant_switch_ready, _phonebox_instant_switch_page, _phonebox_orb_idle_sec_ensured
    target_page = _get_phonebox_orb_page()
    target_idle = max(PHONEBOX_ORB_MIN_IDLE_SEC, int(min_idle_sec or PHONEBOX_ORB_MIN_IDLE_SEC))
    if (
        _phonebox_instant_switch_ready
        and _phonebox_instant_switch_page == target_page
        and _phonebox_orb_idle_sec_ensured >= target_idle
    ):
        return
    try:
        client = get_phonebox_client()
        cfg = client.get_settings()
        display = dict(cfg.get("display") or {})
        need_put = False
        if int(display.get("minDwellSec") or 0) != 0 or int(display.get("switchCountdownSec") or 0) != 0:
            display["minDwellSec"] = 0
            display["switchCountdownSec"] = 0
            need_put = True

        pages_in = cfg.get("pages")
        pages_out = list(pages_in) if isinstance(pages_in, list) else None
        idle_bumped: int | None = None
        if pages_out is not None:
            for idx, page in enumerate(pages_out):
                if isinstance(page, dict) and str(page.get("id") or "") == target_page:
                    raw_idle = page.get("idleSec")
                    cur_idle = int(raw_idle) if isinstance(raw_idle, (int, float)) else 0
                    if 0 < cur_idle < target_idle:
                        new_page = dict(page)
                        new_page["idleSec"] = target_idle
                        pages_out[idx] = new_page
                        idle_bumped = target_idle
                        need_put = True
                    break

        if not need_put:
            _phonebox_instant_switch_ready = True
            _phonebox_instant_switch_page = target_page
            _phonebox_orb_idle_sec_ensured = max(_phonebox_orb_idle_sec_ensured, target_idle)
            return

        updated = dict(cfg)
        updated["display"] = display
        if pages_out is not None:
            updated["pages"] = pages_out
        client.put_settings(updated)
        _phonebox_instant_switch_ready = True
        _phonebox_instant_switch_page = target_page
        _phonebox_orb_idle_sec_ensured = max(_phonebox_orb_idle_sec_ensured, target_idle)
        extra = f" {target_page}.idleSec={idle_bumped}" if idle_bumped is not None else ""
        log(f"phonebox instant-switch: minDwellSec=0 switchCountdownSec=0{extra}")
    except Exception as exc:
        log(f"phonebox instant-switch ensure failed: {exc}")


def _ensure_phonebox_idle_for_duration(duration_seconds: float) -> None:
    """Dynamically bump PhoneBox orb page idleSec when wait + TTS exceeds the base floor."""
    needed = max(
        PHONEBOX_ORB_MIN_IDLE_SEC,
        min(int(TTS_HANGUP_FALLBACK_MAX_SECONDS) + 60, int(max(0.0, duration_seconds) + 30.0)),
    )
    _ensure_phonebox_instant_switch(min_idle_sec=needed)


def _try_phonebox_push_orb(
    state: str,
    subtitle: str,
    user_text: str = "",
    *,
    thinking_text: str = "",
    thinking_stage: str = "",
    thinking_detail: str = "",
    thinking_started_at_ms: int = 0,
    audio_spectrum_url: str | None = None,
    tts_active: bool = False,
    tts_started_at_ms: int = 0,
    tts_duration_ms: int = 0,
    state_seq: int = 0,
    keep_orb: bool = False,
) -> None:
    payload: dict[str, Any] = {
        "orb_state": state,
        "subtitle": subtitle,
        "caption_ai": "" if state == "thinking" else subtitle,
        "caption_user": user_text,
        "user_text": user_text,
        "thinking_text": thinking_text,
        "thinking_stage": thinking_stage,
        "thinking_detail": thinking_detail,
        "thinking_started_at_ms": int(thinking_started_at_ms or 0),
        "tts_active": bool(tts_active),
        "tts_started_at_ms": int(tts_started_at_ms or 0),
        "tts_duration_ms": int(tts_duration_ms or 0),
        "keep_orb": bool(keep_orb),
    }
    if audio_spectrum_url:
        payload["audio_spectrum_url"] = audio_spectrum_url
    if state_seq > 0:
        payload["state_seq"] = int(state_seq)
    push_ttl = max(PHONEBOX_ORB_MIN_IDLE_SEC, min(900, int((tts_duration_ms or 0) / 1000) + 60))
    try:
        get_phonebox_client().push_value("laoai", payload, ttl=push_ttl)
    except Exception:
        pass


def _try_phonebox_push_orb_snapshot(snap: dict[str, Any] | None, *, keep_orb: bool | None = None) -> None:
    """Push an authoritative /api/orb snapshot to PhoneBox Custom HTML via /api/push/laoai."""
    if not isinstance(snap, dict):
        return
    try:
        eff_keep_orb = bool(snap.get("keep_orb", False)) if keep_orb is None else bool(keep_orb)
        _try_phonebox_push_orb(
            str(snap.get("orb_state") or "idle"),
            str(snap.get("caption_ai") if snap.get("orb_state") != "thinking" else (snap.get("subtitle") or "")),
            str(snap.get("caption_user") or snap.get("user_text") or ""),
            thinking_text=str(snap.get("thinking_text") or ""),
            thinking_stage=str(snap.get("thinking_stage") or ""),
            thinking_detail=str(snap.get("thinking_detail") or ""),
            thinking_started_at_ms=int(snap.get("thinking_started_at_ms") or 0),
            audio_spectrum_url=snap.get("audio_spectrum_url") if isinstance(snap.get("audio_spectrum_url"), str) else None,
            tts_active=bool(snap.get("tts_active", False)),
            tts_started_at_ms=int(snap.get("tts_started_at_ms") or 0),
            tts_duration_ms=int(snap.get("tts_duration_ms") or 0),
            state_seq=int(snap.get("state_seq") or 0),
            keep_orb=eff_keep_orb,
        )
    except Exception:
        pass


def _bring_phonebox_to_front() -> None:
    """Launch/resume PhoneBox app cleanly (explicit component with monkey launcher fallback)."""
    res = adb("shell", "am", "start", "-n", PHONEBOX)
    out = f"{res.stdout or ''}\n{res.stderr or ''}".lower()
    if res.returncode != 0 or "error" in out or "does not exist" in out:
        adb("shell", "monkey", "-p", PHONEBOX_PKG, "-c", "android.intent.category.LAUNCHER", "1")


def _set_mico_play_audio(mode: str, *, reason: str = "") -> bool:
    """Set com.xiaomi.micolauncher PLAY_AUDIO appop ('allow' or 'ignore')."""
    eff = "allow" if (mode or "").strip().lower() == "allow" else "ignore"
    try:
        adb("shell", f"cmd appops set {MICO_LAUNCHER_PKG} PLAY_AUDIO {eff}")
        if reason:
            log(f"micolauncher PLAY_AUDIO -> {eff} ({reason})")
        return True
    except Exception as exc:
        log(f"micolauncher PLAY_AUDIO -> {eff} failed ({reason}): {exc}")
        return False


def _allow_mico_play_audio(reason: str = "idle", *, force: bool = False) -> bool:
    """Restore micolauncher PLAY_AUDIO=allow so official alarms/reminders (USAGE_ALARM) can sound.

    In realtime voice mode, native micolauncher playback stays ignored across active calls,
    watchdog ticks, and standby to prevent HAL audio overlap reboots, EXCEPT when forced
    (official alarm firing, bridge exit, or switching back out of realtime mode).
    """
    if not force and _realtime_keeps_mico_play_audio_ignored():
        log(f"realtime mode active -> skip micolauncher PLAY_AUDIO allow ({reason})")
        return False
    return _set_mico_play_audio("allow", reason=reason)


def _ignore_mico_play_audio(reason: str = "dialogue") -> bool:
    """Suppress micolauncher PLAY_AUDIO during an active Path B dialogue window (unless an alarm is active)."""
    if is_official_alarm_active():
        log(f"official alarm active -> skip micolauncher PLAY_AUDIO ignore ({reason})")
        return False
    return _set_mico_play_audio("ignore", reason=reason)


def is_official_alarm_active(now: float | None = None) -> bool:
    """True while a recently detected official alarm/reminder has priority over Path B NLP mute."""
    ts = time.time() if now is None else now
    with _lock:
        return ts < _official_alarm_until


def clear_official_alarm_state() -> None:
    """Reset official alarm priority latches (mainly for tests)."""
    global _official_alarm_until, _last_alarm_unmute_at
    with _lock:
        _official_alarm_until = 0.0
        _last_alarm_unmute_at = 0.0


def _is_idle_for_mico_audio() -> bool:
    """True when no dialogue call and no post-TTS mute cooldown are active."""
    with _lock:
        return (not _in_call) and (_post_tts_unmute_timer is None)


def _on_official_alarm_detected(line: str, *, use_adb: bool = True, api_base: str | None = None) -> bool:
    """Immediately restore micolauncher PLAY_AUDIO=allow and unmute when an official alarm/reminder fires.

    Official alarms/reminders (AlarmBoomActivity / USAGE_ALARM) take priority over active Path B
    dialogue NLP suppression and Mode 3 realtime duplex so alarms ring cleanly without HAL conflict.
    """
    global _official_alarm_until, _last_alarm_unmute_at
    global _realtime_session_active, _realtime_session_epoch, _realtime_handoff_pending_epoch
    global _realtime_session_seen_non_idle
    now = time.time()
    guard_active = False
    if use_adb:
        try:
            guard = get_mute_guard()
            guard_active = bool(getattr(guard, "_active", False))
        except Exception:
            guard_active = False
    with _lock:
        _official_alarm_until = max(_official_alarm_until, now + OFFICIAL_ALARM_PRIORITY_SECONDS)
        was_realtime = bool(
            _realtime_session_active
            or _realtime_handoff_pending_epoch >= 0
            or _realtime_native_duplex_active
        )
        duplex_epoch = _realtime_native_duplex_epoch or _realtime_mic_epoch
        if was_realtime:
            _realtime_session_active = False
            _realtime_session_epoch = -1
            _realtime_handoff_pending_epoch = -1
            _realtime_session_seen_non_idle = False
        should_run_adb = (
            (now - _last_alarm_unmute_at >= OFFICIAL_ALARM_UNMUTE_COOLDOWN_SECONDS)
            or guard_active
            or was_realtime
        )
        if should_run_adb:
            _last_alarm_unmute_at = now

    # Cancel pending mute/cooldown/route timers so they cannot re-mute the alarm moments later.
    _cancel_wake_ack_mute_timer()
    _cancel_post_tts_unmute_timer()
    _cancel_realtime_call_route_timer()
    _cancel_realtime_native_resuppress_timer()

    # Stop active realtime duplex BEFORE restoring PLAY_AUDIO=allow so alarm audio never collides
    # with MODE_IN_COMMUNICATION + 24k STREAM_VOICE_CALL AudioTrack.
    if was_realtime:
        log("official alarm detected during realtime -> stopping duplex + host session")
        _stop_realtime_session_monitor()
        stop_device_realtime_native_duplex(epoch=duplex_epoch, use_adb=use_adb, reason="official_alarm")
        _stop_realtime_mic_uplink(use_adb=use_adb, epoch=duplex_epoch)
        try:
            api_json("/api/realtime/session/stop", {}, api_base=api_base, timeout=2.0)
        except Exception:
            pass

    if not use_adb or not should_run_adb:
        log(
            f"official alarm/reminder detected (priority extended {OFFICIAL_ALARM_PRIORITY_SECONDS:.0f}s): "
            f"{line.strip()[:140]}"
        )
        return True

    log(f"official alarm/reminder detected -> force PLAY_AUDIO allow + unmute: {line.strip()[:140]}")
    _allow_mico_play_audio("official_alarm", force=True)
    try:
        _release_mute_guard("official_alarm", force=True)
    except Exception as exc:
        log(f"official alarm mute release failed: {exc}")
    _device_local_restore("official_alarm")
    return True


def _base_takeover_ops_cmd() -> str:
    """Persistent UI/PhoneBox/permission takeover ops that do NOT alter micolauncher PLAY_AUDIO."""
    return (
        f"cmd appops set {MICO_LAUNCHER_PKG} SYSTEM_ALERT_WINDOW ignore; "
        f"cmd appops set {PHONEBOX_PKG} PLAY_AUDIO ignore; "
        "cmd appops set io.github.gundamff.lx04onebot SYSTEM_ALERT_WINDOW allow; "
        "pm grant io.github.gundamff.lx04onebot android.permission.RECORD_AUDIO; "
        "pm grant io.github.gundamff.lx04onebot android.permission.READ_LOGS"
    )


def assert_base_takeover_ops() -> None:
    """Refresh non-audio-blocking takeover ops without touching micolauncher PLAY_AUDIO.

    Safe to run asynchronously during show_orb / thinking without racing against allow_short
    wake-ack grace, active dialogue PLAY_AUDIO ignore, or official alarm priority.
    """
    global _last_ops_assert_at
    adb("shell", _base_takeover_ops_cmd())
    _last_ops_assert_at = time.time()


def assert_idle_takeover_ops() -> None:
    """Idle / startup Path B takeover ops: enforce UI & PhoneBox ops while ALLOWING micolauncher PLAY_AUDIO.

    Official alarms/reminders rely on micolauncher's USAGE_ALARM AudioTrack, so micolauncher
    PLAY_AUDIO must never remain sticky 'ignore' outside active dialogue windows.
    """
    global _last_ops_assert_at
    cmd = f"cmd appops set {MICO_LAUNCHER_PKG} PLAY_AUDIO allow; {_base_takeover_ops_cmd()}"
    adb("shell", cmd)
    _last_ops_assert_at = time.time()


def assert_dialogue_takeover_ops() -> None:
    """Active-dialogue takeover ops: suppress micolauncher PLAY_AUDIO alongside base takeover ops."""
    global _last_ops_assert_at
    if is_official_alarm_active():
        assert_idle_takeover_ops()
        return
    cmd = f"cmd appops set {MICO_LAUNCHER_PKG} PLAY_AUDIO ignore; {_base_takeover_ops_cmd()}"
    adb("shell", cmd)
    _last_ops_assert_at = time.time()


def assert_takeover_ops(*, active_dialogue: bool = False, asr_mode: str | None = None) -> None:
    """Apply takeover ops, splitting Path B into idle (PLAY_AUDIO=allow) vs active dialogue (ignore).

    In Path B (official_intercept):
      - active_dialogue=False (default, startup/idle): calls assert_idle_takeover_ops() so
        micolauncher PLAY_AUDIO is explicitly 'allow' for official alarms/reminders.
      - active_dialogue=True: calls assert_dialogue_takeover_ops() to suppress official NLP.
    In legacy Path A (audiorecord): preserves historical takeover ops (PLAY_AUDIO=ignore).
    """
    eff_mode = normalize_asr_mode(asr_mode) if asr_mode is not None else get_asr_mode()
    if _realtime_keeps_mico_play_audio_ignored():
        assert_dialogue_takeover_ops()
        return
    if eff_mode == ASR_MODE_OFFICIAL_INTERCEPT:
        if active_dialogue:
            assert_dialogue_takeover_ops()
        else:
            assert_idle_takeover_ops()
        return
    assert_dialogue_takeover_ops()


def _assert_takeover_ops_async(min_interval_seconds: float = 30.0) -> None:
    now = time.time()
    if now - _last_ops_assert_at < min_interval_seconds:
        return

    def _run() -> None:
        try:
            # In Path B, micolauncher PLAY_AUDIO is owned strictly by the dialogue/alarm state
            # machine; async orb refreshes only re-assert base ops (SAW, PhoneBox audio, permissions).
            if get_asr_mode() == ASR_MODE_OFFICIAL_INTERCEPT:
                assert_base_takeover_ops()
            else:
                assert_takeover_ops()
        except Exception as exc:
            log(f"takeover ops refresh failed: {exc}")

    threading.Thread(target=_run, name="lx04-takeover-ops", daemon=True).start()


def api_json(
    path: str,
    payload: dict[str, Any] | None = None,
    *,
    api_base: str | None = None,
    timeout: float | None = None,
) -> dict[str, Any]:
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
    http_timeout = float(timeout) if timeout is not None else max(95.0, float(CHAT_WAIT_TIMEOUT_SECONDS) + 15.0)
    try:
        with urllib.request.urlopen(req, timeout=http_timeout) as resp:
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


def post_realtime_mic_pcm(
    pcm_bytes: bytes,
    *,
    api_base: str | None = None,
    sample_rate_hz: int = 16000,
    channels: int = 1,
    codec: str = "pcm16",
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Post raw PCM16 mic bytes to the existing host endpoint POST /api/realtime/mic."""
    base = (api_base or API).rstrip("/")
    qs = urlencode(
        {
            "rate": max(1, int(sample_rate_hz)),
            "channels": max(1, int(channels)),
            "codec": (codec or "pcm16").strip() or "pcm16",
        }
    )
    req = urllib.request.Request(
        f"{base}/api/realtime/mic?{qs}",
        data=pcm_bytes,
        headers={"Content-Type": "application/octet-stream"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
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
    audio_url: str | None = None,
    tts_started_at_ms: int | None = None,
    tts_duration_ms: int | None = None,
    tts_done: bool = False,
    thinking_text: str | None = None,
    thinking_stage: str | None = None,
    thinking_detail: str | None = None,
    thinking_started_at_ms: int | None = None,
    keep_orb: bool | None = None,
) -> dict[str, Any] | None:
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
    if audio_url:
        payload["audio_url"] = audio_url
    if tts_started_at_ms is not None and tts_started_at_ms > 0:
        payload["tts_started_at_ms"] = int(tts_started_at_ms)
    if tts_duration_ms is not None and tts_duration_ms >= 0:
        payload["tts_duration_ms"] = int(tts_duration_ms)
    if tts_done:
        payload["tts_done"] = True
    if thinking_text is not None:
        payload["thinking_text"] = thinking_text
    if thinking_stage is not None:
        payload["thinking_stage"] = thinking_stage
    if thinking_detail is not None:
        payload["thinking_detail"] = thinking_detail
    if thinking_started_at_ms is not None and thinking_started_at_ms > 0:
        payload["thinking_started_at_ms"] = int(thinking_started_at_ms)
    if keep_orb is not None:
        payload["keep_orb"] = bool(keep_orb)
    try:
        snap = api_json("/api/orb/state", payload, api_base=api_base)
        _sync_phonebox_pages_from_snapshot(snap)
        _sync_runtime_mode_from_snapshot(snap)
        _sync_early_feedback_from_snapshot(snap)
        return snap
    except Exception as exc:
        log(f"orb state failed: {exc or repr(exc)}")
        return None


def _notify_server_tts_done(*, api_base: str | None = None, reason: str = "tts_done") -> None:
    try:
        api_json("/api/orb/tts-done", {"reason": reason}, api_base=api_base)
    except Exception as exc:
        log(f"notify tts-done failed: {exc or repr(exc)}")


def _release_mute_guard(reason: str, *, force: bool = True) -> bool:
    """Release AudioServiceMuteGuard safely (passing force=True when supported)."""
    guard = get_mute_guard()
    if isinstance(guard, AudioServiceMuteGuard):
        return guard.release(reason=reason, force=force)
    return bool(guard.release(reason=reason))


def _ensure_mute_guard_unmuted(
    reason: str,
    *,
    settle_seconds: float | None = None,
) -> bool:
    """Release and verify mute is cleared + settle before STREAM_ALARM TTS play."""
    settle = UNMUTE_SETTLE_SECONDS if settle_seconds is None else max(0.0, float(settle_seconds))
    guard = get_mute_guard()
    ensure_fn = getattr(guard, "ensure_unmuted", None)
    if callable(ensure_fn):
        return bool(ensure_fn(reason=reason, settle_seconds=settle))
    ok = _release_mute_guard(reason, force=True)
    if settle > 0:
        time.sleep(settle)
    return ok


def _cancel_post_tts_unmute_timer() -> bool:
    global _post_tts_unmute_timer
    with _lock:
        if _post_tts_unmute_timer is not None:
            _post_tts_unmute_timer.cancel()
            _post_tts_unmute_timer = None
            return True
        return False


def _cancel_wake_ack_mute_timer() -> None:
    global _wake_ack_mute_timer
    with _lock:
        if _wake_ack_mute_timer is not None:
            _wake_ack_mute_timer.cancel()
            _wake_ack_mute_timer = None


def _cancel_no_asr_timer() -> None:
    global _no_asr_timer
    with _lock:
        if _no_asr_timer is not None:
            _no_asr_timer.cancel()
            _no_asr_timer = None


def _ensure_realtime_downlink_unmuted(reason: str = "realtime_downlink") -> None:
    """Clear master_mute once per handoff so STREAM_ALARM is audible.

    LX04 master_mute silences ALARM. Re-asserting it after the reply starts
    makes the model sound silent even when PCM reached the host.
    """
    global _realtime_downlink_unmuted
    with _lock:
        if _realtime_downlink_unmuted:
            return
        _realtime_downlink_unmuted = True
    try:
        _ensure_mute_guard_unmuted(reason, settle_seconds=0)
    except Exception as exc:
        log(f"realtime downlink unmute failed ({reason}): {exc}")
        with _lock:
            _realtime_downlink_unmuted = False


def _engage_official_mute(reason: str, *, use_adb: bool = True) -> bool:
    """Mute official XiaoAI playback via on-device LocalAudioGate + host acquire_fast."""
    if not use_adb:
        return False
    if is_official_alarm_active():
        log(f"official alarm active -> skip official mute ({reason})")
        return False
    if _realtime_suppresses_master_mute():
        # Appops holds micolauncher/PhoneBox. master_mute would also silence our ALARM reply.
        _ignore_mico_play_audio(reason)
        _suppress_phonebox_audio()
        try:
            _ensure_mute_guard_unmuted(f"realtime_{reason}", settle_seconds=0)
        except Exception as exc:
            log(f"realtime official suppress ({reason}) failed: {exc}")
            return False
        return True
    _device_local_mute(reason)
    _ignore_mico_play_audio(reason)
    try:
        guard = get_mute_guard()
        acquire_fn = getattr(guard, "acquire_fast", None) or guard.acquire
        res = acquire_fn(reason=reason)
        return bool(res.ok)
    except Exception as exc:
        log(f"official mute ({reason}) failed: {exc}")
        return False


def _schedule_wake_ack_mute(delay_seconds: float, *, epoch: int, use_adb: bool = True) -> None:
    """Engage official NLP/Speak mute right after short official '我在' wake-ack completes."""
    global _wake_ack_mute_timer

    def _run() -> None:
        with _lock:
            if epoch != _wake_epoch or not _in_call or _device_speech_active:
                return
            handoff_blocks = _realtime_handoff_pending_epoch == epoch or _realtime_session_active
        if handoff_blocks:
            log(
                f"wake-ack grace ended ({delay_seconds:.2f}s, epoch={epoch}) -> "
                "appops only (realtime handoff pending/active)"
            )
        else:
            log(f"wake-ack grace ended ({delay_seconds:.2f}s, epoch={epoch}) -> muting official NLP/Speak")
        _engage_official_mute("post_wake_ack", use_adb=use_adb)

    with _lock:
        if _wake_ack_mute_timer is not None:
            _wake_ack_mute_timer.cancel()
            _wake_ack_mute_timer = None
        if delay_seconds <= 0:
            timer = None
        else:
            timer = threading.Timer(delay_seconds, _run)
            timer.daemon = True
            _wake_ack_mute_timer = timer
    if timer is not None:
        timer.start()
    else:
        _run()


def _schedule_no_asr_hangup(
    delay_seconds: float,
    *,
    epoch: int,
    use_adb: bool = True,
    api_base: str | None = None,
    ui_mode: str | None = None,
    asr_mode: str | None = None,
) -> None:
    """Return to standby & unmute cleanly if wake produced no ASR utterance."""
    global _no_asr_timer

    def _run() -> None:
        with _lock:
            if epoch != _wake_epoch or _asr_received_epoch == epoch or _device_speech_active or not _in_call:
                return
        log(f"no ASR arrived within {delay_seconds:.0f}s (epoch={epoch}) -> standby & unmute")
        hangup_to_standby(
            use_adb=use_adb,
            api_base=api_base,
            force=True,
            keep_mute_for_phonebox=False,
            ui_mode=ui_mode,
            asr_mode=asr_mode,
        )

    with _lock:
        if _no_asr_timer is not None:
            _no_asr_timer.cancel()
            _no_asr_timer = None
        if delay_seconds <= 0:
            return
        timer = threading.Timer(delay_seconds, _run)
        timer.daemon = True
        _no_asr_timer = timer
        timer.start()


def _schedule_post_tts_unmute(delay_seconds: float) -> None:
    """Keep master_mute briefly after hangup, then force-clear and restore micolauncher PLAY_AUDIO=allow."""
    global _post_tts_unmute_timer

    timer: threading.Timer | None = None
    with _lock:
        scheduled_epoch = _wake_epoch

    def _unmute() -> None:
        global _post_tts_unmute_timer
        with _lock:
            if timer is not None and _post_tts_unmute_timer is timer:
                _post_tts_unmute_timer = None
            if timer is not None and scheduled_epoch != _wake_epoch:
                return
        try:
            _release_mute_guard("post_tts_phonebox_cooldown", force=True)
            _device_local_restore("post_tts_cooldown")
            _allow_mico_play_audio("post_tts_cooldown")
            log(f"post-tts PhoneBox mute cooldown ended ({delay_seconds:.1f}s)")
        except Exception as exc:
            log(f"post-tts unmute failed: {exc}")

    with _lock:
        if _post_tts_unmute_timer is not None:
            _post_tts_unmute_timer.cancel()
            _post_tts_unmute_timer = None
        if delay_seconds <= 0:
            timer = None
        else:
            timer = threading.Timer(delay_seconds, _unmute)
            timer.daemon = True
            _post_tts_unmute_timer = timer
    if timer is not None:
        timer.start()
    else:
        _unmute()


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


def _dismiss_official_speech_ui(*, ui_mode: str | None = None) -> None:
    """Bring our orb UI (PhoneBox orb page or legacy orb activity) over ScrollTextActivity without backing out of ourselves."""
    eff_ui = normalize_ui_mode(ui_mode) if ui_mode is not None else get_ui_mode()
    if eff_ui in (UI_MODE_PHONEBOX_PAGE, UI_MODE_AUTO):
        target_page = _get_phonebox_orb_page()
        with _lock:
            goto_in_flight = _phonebox_orb_goto_in_flight
        if goto_in_flight:
            try:
                _bring_phonebox_to_front()
            except Exception as exc:
                log(f"dismiss speech ui PhoneBox front failed: {exc}")
            return
        on_orb = _is_on_phonebox_orb_page() or _try_phonebox_goto(target_page, countdown=0)
        if on_orb:
            _set_phonebox_current_page(target_page)
            try:
                _bring_phonebox_to_front()
            except Exception as exc:
                log(f"dismiss speech ui PhoneBox front failed: {exc}")
            return
    try:
        _launch_orb_activity(asr_mode=ASR_MODE_OFFICIAL_INTERCEPT)
    except Exception as exc:
        log(f"dismiss speech ui orb launch failed: {exc}")


def _suppress_competing_playback() -> None:
    """Best-effort pause/ignore other players during active dialogue / before our TTS (no master_mute)."""
    if is_official_alarm_active():
        _suppress_phonebox_audio()
        log("official alarm active -> skip micolauncher PLAY_AUDIO ignore in _suppress_competing_playback")
        return
    try:
        adb(
            "shell",
            f"cmd appops set {PHONEBOX_PKG} PLAY_AUDIO ignore; "
            f"cmd appops set {MICO_LAUNCHER_PKG} PLAY_AUDIO ignore; "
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
    force: bool = False,
    keep_mute_for_phonebox: bool | None = None,
    ui_mode: str | None = None,
    asr_mode: str | None = None,
) -> None:
    global _hangup_timer
    kwargs: dict[str, Any] = {"use_adb": use_adb, "api_base": api_base, "force": force}
    if keep_mute_for_phonebox is not None:
        kwargs["keep_mute_for_phonebox"] = keep_mute_for_phonebox
    if ui_mode is not None:
        kwargs["ui_mode"] = ui_mode
    if asr_mode is not None:
        kwargs["asr_mode"] = asr_mode
    with _lock:
        if _hangup_timer is not None:
            _hangup_timer.cancel()
        timer = threading.Timer(
            delay_seconds,
            hangup_to_standby,
            kwargs=kwargs,
        )
        timer.daemon = True
        _hangup_timer = timer
        timer.start()


def _play_tts_via_service(*, tts_audio_url: str, service_origin: str = "") -> None:
    """Play TTS via KioskKeepAliveService foreground service so PhoneBox stays on screen untouched."""
    args: list[str] = [
        "shell",
        "am",
        "start-foreground-service",
        "-a",
        "io.github.gundamff.lx04onebot.ACTION_PLAY_TTS",
        "-n",
        "io.github.gundamff.lx04onebot/.KioskKeepAliveService",
        "--es",
        "tts_audio_url",
        tts_audio_url,
        "--es",
        "asr_mode",
        ASR_MODE_OFFICIAL_INTERCEPT,
        "--ez",
        "skip_wake_speech",
        "true",
    ]
    if service_origin:
        args.extend(["--es", "start_url", service_origin])
    adb(*args)


def _stop_tts_via_service() -> None:
    """Stop active STREAM_ALARM TTS playback inside KioskKeepAliveService (barge-in / cleanup)."""
    try:
        adb(
            "shell",
            "am",
            "start-foreground-service",
            "-a",
            ACTION_STOP_TTS,
            "-n",
            "io.github.gundamff.lx04onebot/.KioskKeepAliveService",
        )
    except Exception as exc:
        log(f"stop_tts_via_service failed: {exc}")


def _suppress_official_record_audio(reason: str) -> None:
    """Leave micolauncher RECORD_AUDIO alone.

    Ignoring it makes the official recognizer drop the mic. Realtime keeps
    that path and captures on VOICE_COMMUNICATION instead.
    """
    log(f"micolauncher RECORD_AUDIO left unchanged ({reason})")


def _restore_official_record_audio(reason: str) -> None:
    """Give the official recognizer the mic back after a realtime session ends."""
    global _official_record_audio_suppressed
    with _lock:
        if not _official_record_audio_suppressed:
            return
        _official_record_audio_suppressed = False
    try:
        adb("shell", f"cmd appops set {MICO_LAUNCHER_PKG} RECORD_AUDIO allow")
        log(f"micolauncher RECORD_AUDIO -> allow ({reason})")
    except Exception as exc:
        log(f"micolauncher RECORD_AUDIO allow failed ({reason}): {exc}")



def _mivpm_proc_state(pid: str) -> str:
    """Return the one-letter /proc state (``T`` = stopped) or ``""`` when unknown."""
    try:
        res = adb("shell", "cat", f"/proc/{pid}/status")
    except Exception:
        return ""
    m = re.search(r"^State:\s*([A-Za-z])", res.stdout or "", re.MULTILINE)
    return m.group(1).upper() if m else ""


def _pause_mivpm_for_realtime_mic(*, reason: str = "") -> bool:
    """Keep ``MiVpmService`` running. Realtime capture must not stop it.

    ``kill -STOP`` freezes the process without releasing HAL AudioIn, so a
    second MIC reads near-silence. ``adb shell stop mivpm`` does release the
    input, and also tears down wake-word pickup and nearby arbitration.
    Doubao realtime opens ``VOICE_COMMUNICATION`` on the speaker instead and
    leaves this service alone. Returns True when this call did not stop it.
    """
    log(f"MiVpm kept running for realtime call capture ({reason})")
    return True


def _set_mivpm_paused(value: bool) -> None:
    global _mivpm_paused_for_realtime
    _mivpm_paused_for_realtime = bool(value)


def is_mivpm_paused_for_realtime() -> bool:
    return bool(_mivpm_paused_for_realtime)


def _resume_mivpm_after_realtime_mic(*, reason: str = "", force: bool = False) -> bool:
    """Idempotently ``start mivpm`` after the realtime mic is released.

    Runs when this bridge paused MiVpm (``_mivpm_paused_for_realtime``) or when
    ``force`` is set (bridge exit / startup / hangup belt-and-suspenders).
    Returns True when ``init.svc.mivpm`` is running with a live pid (or when
    there is nothing to do).
    """
    if not SERIAL:
        return True
    with _mivpm_lock:
        if not _mivpm_paused_for_realtime and not force:
            return True
        ok = False
        for attempt in (1, 2, 3):
            try:
                # Prefer init ctl. Also CONT any leftover T-state pid from older bridges.
                pid = (adb("shell", "pidof", "MiVpmService").stdout or "").strip()
                if pid:
                    pid = pid.split()[0]
                    state = _mivpm_proc_state(pid)
                    if state == "T":
                        try:
                            adb("shell", "kill", "-CONT", str(pid))
                            log(f"MiVpm SIGCONT leftover pid={pid} try={attempt} ({reason})")
                        except Exception as exc:
                            log(f"MiVpm leftover CONT failed pid={pid} ({reason}): {exc}")
                res = adb("shell", "start", "mivpm")
                log(f"MiVpm start mivpm rc={res.returncode} try={attempt} ({reason})")
                time.sleep(0.35)
                new_pid = ((adb("shell", "pidof", "MiVpmService").stdout or "").strip().split() or [""])[0]
                svc = (adb("shell", "getprop", "init.svc.mivpm").stdout or "").strip()
                state = _mivpm_proc_state(new_pid) if new_pid else ""
                ok = bool(new_pid) and svc == "running" and state != "T"
                log(
                    f"MiVpm after start pid={new_pid or 'missing'} svc={svc or 'unknown'} "
                    f"state={state or '?'} ok={ok} ({reason})"
                )
                if ok:
                    break
            except Exception as exc:
                log(f"MiVpm start mivpm failed try={attempt} ({reason}): {exc}")
        if ok:
            _set_mivpm_paused(False)
        # On failure keep the owed-resume flag so the next release path retries.
        return ok


def _atexit_resume_mivpm() -> None:
    if _mivpm_paused_for_realtime:
        try:
            _resume_mivpm_after_realtime_mic(reason="atexit", force=True)
        except Exception:
            pass


def _release_official_capture_for_realtime(
    *,
    ui_mode: str | None = None,
    use_adb: bool = True,
    epoch: int | None = None,
) -> None:
    """Keep Xiaomi capture. Only cover the official card and its playback.

    Takeover keeps MiVpm, nearby arbitration, and micolauncher RECORD_AUDIO.
    PLAY_AUDIO ignore stops the factory desktop from speaking over Seeduplex.
    KEYCODE_BACK is not sent: it used to cancel the official dialog and our orb.
    Official ASR text is ignored while the realtime session is up; it is not
    forwarded into Seeduplex.
    """
    log("realtime handoff: keep official capture; suppress official playback only")
    if not use_adb:
        return
    if is_official_alarm_active():
        log("official alarm active -> skip realtime playback suppress")
        return
    if epoch is not None:
        with _lock:
            if epoch != _wake_epoch or not (
                _realtime_session_active or (_realtime_handoff_pending_epoch == epoch and _in_call)
            ):
                return
    _dismiss_official_speech_ui(ui_mode=ui_mode)
    _suppress_competing_playback()


def _host_lan_ipv4() -> str | None:
    """Best-effort LAN IPv4 for rewriting loopback origins that the speaker cannot reach."""
    try:
        import socket

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
        if ip and not str(ip).startswith("127."):
            return str(ip)
    except Exception:
        return None
    return None


def _device_reachable_service_origin(api_base: str | None = None) -> str:
    """Return an origin the LX04 can POST to. Loopback API bases become the host LAN IP."""
    from urllib.parse import urlparse, urlunparse

    raw = (api_base or API or "").strip().rstrip("/")
    if not raw:
        return ""
    try:
        parsed = urlparse(raw if "://" in raw else f"http://{raw}")
    except Exception:
        return raw
    host = (parsed.hostname or "").strip().lower()
    if host in {"127.0.0.1", "localhost", "::1"}:
        lan = _host_lan_ipv4()
        if not lan:
            log(
                "device service origin: loopback API but no LAN IPv4; "
                "omitting start_url so device uses persisted ui_url"
            )
            return ""
        netloc = f"{lan}:{parsed.port}" if parsed.port else lan
        rewritten = urlunparse((parsed.scheme or "http", netloc, "", "", "", ""))
        log(f"device service origin: rewrite loopback {raw} -> {rewritten}")
        return rewritten.rstrip("/")
    return raw


def _start_realtime_mic_via_service(*, service_origin: str = "", epoch: int = 0) -> None:
    """Backup start. The main looper may not run this until official ASR ends."""
    args: list[str] = [
        "shell",
        "am",
        "start-foreground-service",
        "-a",
        ACTION_START_REALTIME_MIC,
        "-n",
        "io.github.gundamff.lx04onebot/.KioskKeepAliveService",
        "--ei",
        "mic_epoch",
        str(int(epoch)),
    ]
    if service_origin:
        args.extend(["--es", "start_url", service_origin])
    adb(*args)


def _stop_realtime_mic_via_service(*, epoch: int = 0) -> None:
    """Stop continuous Mode 3 AudioRecord uplink inside KioskKeepAliveService."""
    try:
        adb(
            "shell",
            "am",
            "start-foreground-service",
            "-a",
            ACTION_STOP_REALTIME_MIC,
            "-n",
            "io.github.gundamff.lx04onebot/.KioskKeepAliveService",
            "--ei",
            "mic_epoch",
            str(int(epoch)),
        )
    except Exception as exc:
        log(f"stop_realtime_mic_via_service failed: {exc}")


_device_mic_forward_ready = False
_realtime_mic_epoch = 0
_realtime_downlink_unmuted = False


def _ensure_device_mic_http_forward() -> int:
    """Point a local port at the speaker APK HTTP server (default :8876)."""
    global _device_mic_forward_ready
    local = int(DEVICE_MIC_FORWARD_LOCAL_PORT)
    # Re-issue every arm. A stale forward survives adb reconnect and the first
    # wake then posts into nothing while the backup intent waits on the looper.
    adb("forward", f"tcp:{local}", f"tcp:{DEVICE_MIC_HTTP_PORT}")
    _device_mic_forward_ready = True
    return local


def _handoff_call_route_delay_seconds() -> float:
    """Seconds after mic arm before allowing MODE_IN_COMMUNICATION on the speaker."""
    if get_wake_ack_mode() == WAKE_ACK_MODE_SUPPRESS:
        return max(0.05, float(REALTIME_CALL_ROUTE_FAST_SECONDS))
    return max(0.05, float(REALTIME_CALL_ROUTE_MIN_DELAY_SECONDS))


def _cancel_realtime_call_route_timer() -> None:
    global _realtime_call_route_timer
    with _lock:
        if _realtime_call_route_timer is not None:
            _realtime_call_route_timer.cancel()
            _realtime_call_route_timer = None


def _cancel_realtime_native_resuppress_timer() -> None:
    global _realtime_native_resuppress_timer
    with _lock:
        timer = _realtime_native_resuppress_timer
        _realtime_native_resuppress_timer = None
    if timer is not None:
        timer.cancel()


def _schedule_realtime_native_resuppress(
    delay_seconds: float | None = None,
    *,
    epoch: int,
    use_adb: bool = True,
    reason: str = "realtime_resuppress",
) -> None:
    """Schedule a one-shot delayed PLAY_AUDIO ignore + media_session pause to catch late-starting native playback."""
    global _realtime_native_resuppress_timer
    if not use_adb:
        return
    delay = (
        REALTIME_NATIVE_RESUPPRESS_DELAY_SECONDS
        if delay_seconds is None
        else float(delay_seconds)
    )
    if delay <= 0:
        return

    def _fire() -> None:
        global _realtime_native_resuppress_timer
        with _lock:
            if epoch != _wake_epoch:
                return
            if not (_realtime_session_active or (_realtime_handoff_pending_epoch == epoch and _in_call)):
                return
            _realtime_native_resuppress_timer = None
        if is_official_alarm_active():
            return
        try:
            log(f"realtime delayed native playback re-suppress epoch={epoch} ({reason})")
            _suppress_competing_playback()
        except Exception as exc:
            log(f"realtime delayed native playback re-suppress failed epoch={epoch}: {exc}")

    with _lock:
        if _realtime_native_resuppress_timer is not None:
            _realtime_native_resuppress_timer.cancel()
        timer = threading.Timer(delay, _fire)
        timer.daemon = True
        _realtime_native_resuppress_timer = timer
        timer.start()


def post_device_realtime_call_route_allowed(
    *,
    allowed: bool,
    epoch: int,
    use_adb: bool = True,
    reason: str = "",
) -> bool:
    """Tell the speaker APK when it may enter MODE_IN_COMMUNICATION / VOICE_COMMUNICATION."""
    if not use_adb:
        return False
    try:
        port = _ensure_device_mic_http_forward()
    except Exception as exc:
        log(f"realtime call_route forward failed ({reason}): {exc}")
        return False
    body = json.dumps({"allowed": bool(allowed), "mic_epoch": int(epoch)}).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/realtime-mic/call-route",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=0.8) as resp:
            ok = 200 <= int(getattr(resp, "status", 0) or 0) < 300
            log(
                f"realtime call_route allowed={allowed} epoch={epoch} ok={ok} ({reason})"
            )
            return ok
    except Exception as exc:
        log(f"realtime call_route post failed allowed={allowed} epoch={epoch} ({reason}): {exc}")
        return False


def _schedule_realtime_call_route_allow(
    delay_seconds: float,
    *,
    epoch: int,
    use_adb: bool = True,
    reason: str = "",
) -> None:
    global _realtime_call_route_timer
    delay = max(0.05, float(delay_seconds))

    def _fire() -> None:
        if not is_realtime_session_active():
            return
        with _lock:
            if epoch != _realtime_mic_epoch:
                return
        post_device_realtime_call_route_allowed(
            allowed=True,
            epoch=epoch,
            use_adb=use_adb,
            reason=reason or "scheduled_allow",
        )

    with _lock:
        if _realtime_call_route_timer is not None:
            _realtime_call_route_timer.cancel()
        timer = threading.Timer(delay, _fire)
        timer.daemon = True
        _realtime_call_route_timer = timer
        timer.start()
    log(f"realtime call_route allow scheduled in {delay:.2f}s epoch={epoch} ({reason})")


def _block_realtime_call_route_for_native(
    *,
    epoch: int,
    use_adb: bool = True,
    reason: str = "native_speak",
    cooldown_seconds: float | None = None,
    ui_mode: str | None = None,
) -> None:
    """Park MODE_IN_COMMUNICATION while native TTS/capture is active, then re-allow."""
    _cancel_realtime_call_route_timer()
    post_device_realtime_call_route_allowed(
        allowed=False,
        epoch=epoch,
        use_adb=use_adb,
        reason=reason,
    )
    if use_adb:
        try:
            _suppress_competing_playback()
        except Exception as exc:
            log(f"realtime native suppress playback failed: {exc}")
        try:
            _dismiss_official_speech_ui(ui_mode=ui_mode)
        except Exception as exc:
            log(f"realtime native dismiss ui failed: {exc}")
    cooldown = (
        REALTIME_NATIVE_SPEAK_ROUTE_COOLDOWN_SECONDS
        if cooldown_seconds is None
        else max(0.2, float(cooldown_seconds))
    )
    _schedule_realtime_call_route_allow(
        cooldown,
        epoch=epoch,
        use_adb=use_adb,
        reason=f"{reason}_cooldown",
    )


def arm_device_realtime_native_duplex(
    *, duplex_body: dict[str, Any], epoch: int, use_adb: bool = True
) -> bool:
    """Start on-device Doubao duplex on the speaker HTTP thread (no host PCM relay)."""
    global _realtime_native_duplex_active, _realtime_native_duplex_epoch
    if not use_adb:
        return False
    if not isinstance(duplex_body, dict) or not duplex_body:
        log_realtime_tl(
            "duplex_arm_failed",
            epoch=epoch,
            reason="empty_body",
            promptLen=0,
            settleMs=0,
            costMs=0,
        )
        return False
    try:
        port = _ensure_device_mic_http_forward()
    except Exception as exc:
        log(f"realtime duplex http forward failed: {exc}")
        log_realtime_tl(
            "duplex_arm_failed",
            epoch=epoch,
            reason="http_forward_failed",
            errClass=type(exc).__name__,
            promptLen=len(str(duplex_body.get("system_prompt") or "")),
            settleMs=0,
            costMs=0,
        )
        return False
    payload = dict(duplex_body)
    payload["mic_epoch"] = int(epoch)
    payload.setdefault("min_settle_ms", _compute_realtime_min_settle_ms(use_adb=use_adb))
    payload.setdefault("idle_timeout_ms", int(REALTIME_DUPLEX_IDLE_TIMEOUT_MS))
    payload.setdefault("max_duration_ms", int(REALTIME_DUPLEX_MAX_DURATION_MS))
    prompt_len = len(str(payload.get("system_prompt") or ""))
    settle_ms = payload.get("min_settle_ms")
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/realtime-duplex/start",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    arm_started = time.monotonic()
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=2.5) as resp:
            status_code = int(getattr(resp, "status", 0) or 0)
            ok = 200 <= status_code < 300
            arm_ms = int(max(0.0, (time.monotonic() - arm_started) * 1000.0))
            if ok:
                with _lock:
                    _realtime_native_duplex_active = True
                    _realtime_native_duplex_epoch = int(epoch)
                log_realtime_tl(
                    "duplex_arm_ok",
                    epoch=epoch,
                    costMs=arm_ms,
                    settleMs=settle_ms,
                    promptLen=prompt_len,
                    hasSystemPrompt=prompt_len > 0,
                )
            else:
                log_realtime_tl(
                    "duplex_arm_failed",
                    epoch=epoch,
                    status=status_code,
                    costMs=arm_ms,
                    settleMs=settle_ms,
                    promptLen=prompt_len,
                )
            log(
                f"realtime duplex arm via speaker http ok={ok} epoch={epoch} "
                f"settle_ms={settle_ms}"
            )
            return ok
    except Exception as exc:
        arm_ms = int(max(0.0, (time.monotonic() - arm_started) * 1000.0))
        log_realtime_tl(
            "duplex_arm_failed",
            epoch=epoch,
            costMs=arm_ms,
            settleMs=settle_ms,
            promptLen=prompt_len,
            errClass=type(exc).__name__,
        )
        log(f"realtime duplex arm via speaker http failed epoch={epoch}: {exc}")
        return False


def sync_config_to_device(
    *,
    api_base: str | None = None,
    use_adb: bool = True,
    reason: str = "startup",
) -> bool:
    """Push current host settings + Doubao credentials to speaker :8876/v1/config/sync.

    Secrets stay strictly between host loopback -> adb forward -> speaker MODE_PRIVATE store;
    diagnostic logs emit only booleans/lengths/metadata.
    """
    global _device_local_wake_synced, _device_local_wake_active, _device_local_wake_mode
    global _device_local_wake_provider, _device_local_wake_doubao_ready
    global _device_local_wake_read_logs, _device_local_wake_policy

    t0 = time.monotonic()
    origin = _device_reachable_service_origin(api_base) if use_adb else ""
    req_body: dict[str, Any] = {
        "service_origin": origin,
        "phonebox_agent_url": PHONEBOX_API,
        "asr_mode": get_asr_mode(),
        "ui_mode": get_ui_mode(),
        "wake_ack_mode": get_wake_ack_mode(),
        "wake_epoch_floor": int(_wake_epoch),
    }
    if use_adb:
        req_body["min_settle_ms"] = _compute_realtime_min_settle_ms(use_adb=True)

    try:
        cfg_payload = api_json("/api/device/sync-config", req_body, api_base=api_base, timeout=6.0)
    except Exception as exc:
        log(f"device config sync fetch failed ({reason}): {exc}")
        log_realtime_tl(
            "device_config_sync",
            epoch=_wake_epoch,
            ok=False,
            stage="fetch_host",
            reason=reason,
            errClass=type(exc).__name__,
        )
        return False

    if not isinstance(cfg_payload, dict):
        return False

    _sync_runtime_mode_from_snapshot(cfg_payload)

    if not use_adb:
        log_realtime_tl(
            "device_config_sync",
            epoch=_wake_epoch,
            ok=False,
            skipped=True,
            reason=f"{reason}:no_adb",
            mode=cfg_payload.get("conversation_mode"),
        )
        return False

    try:
        port = _ensure_device_mic_http_forward()
    except Exception as exc:
        log(f"device config sync forward failed ({reason}): {exc}")
        log_realtime_tl(
            "device_config_sync",
            epoch=_wake_epoch,
            ok=False,
            stage="adb_forward",
            reason=reason,
            errClass=type(exc).__name__,
        )
        return False

    body = json.dumps(cfg_payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/config/sync",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=4.0) as resp:
            status_code = int(getattr(resp, "status", 0) or 0)
            raw_resp = resp.read().decode("utf-8", errors="replace")
        parsed = json.loads(raw_resp) if raw_resp.strip() else {}
        ok = 200 <= status_code < 300 and isinstance(parsed, dict) and bool(parsed.get("ok", True))
        cost_ms = int(max(0.0, (time.monotonic() - t0) * 1000.0))
        if ok:
            with _lock:
                _device_local_wake_synced = bool(parsed.get("synced", True))
                _device_local_wake_active = bool(parsed.get("local_wake_active", False))
                _device_local_wake_mode = str(
                    parsed.get("conversation_mode") or cfg_payload.get("conversation_mode") or ""
                ).strip().lower()
                _device_local_wake_provider = str(parsed.get("provider") or "").strip().lower()
                _device_local_wake_doubao_ready = bool(parsed.get("realtime_doubao_ready", False))
                _device_local_wake_read_logs = bool(parsed.get("read_logs_granted", False))
                _device_local_wake_policy = str(
                    parsed.get("wake_trigger_policy") or cfg_payload.get("wake_trigger_policy") or "arbitration_won"
                ).strip().lower()
            log_realtime_tl(
                "device_config_sync",
                epoch=_wake_epoch,
                ok=True,
                reason=reason,
                costMs=cost_ms,
                mode=_device_local_wake_mode,
                localWakeActive=_device_local_wake_active,
                readLogs=_device_local_wake_read_logs,
                doubaoReady=_device_local_wake_doubao_ready,
                wakePolicy=_device_local_wake_policy,
                provider=_device_local_wake_provider or "-",
                keyConfigured=bool(parsed.get("has_api_key", False)),
                promptLen=int(parsed.get("prompt_len") or 0),
                orbPage=str(parsed.get("phonebox_orb_page") or ""),
            )
            log(
                f"device config synced ({reason}): mode={_device_local_wake_mode} "
                f"local_wake_active={_device_local_wake_active} read_logs={_device_local_wake_read_logs} "
                f"doubao_ready={_device_local_wake_doubao_ready} policy={_device_local_wake_policy}"
            )
            return True
        log_realtime_tl(
            "device_config_sync",
            epoch=_wake_epoch,
            ok=False,
            stage="speaker_http",
            status=status_code,
            reason=reason,
            costMs=cost_ms,
        )
        return False
    except Exception as exc:
        cost_ms = int(max(0.0, (time.monotonic() - t0) * 1000.0))
        log(f"device config sync post failed ({reason}): {exc}")
        log_realtime_tl(
            "device_config_sync",
            epoch=_wake_epoch,
            ok=False,
            stage="speaker_http",
            reason=reason,
            costMs=cost_ms,
            errClass=type(exc).__name__,
        )
        return False


def stop_device_realtime_native_duplex(
    *, epoch: int = 0, use_adb: bool = True, reason: str = ""
) -> bool:
    """Symmetrically stop on-device Doubao duplex (releases AudioRecord, AudioTrack, AEC, call mode, AudioFocus)."""
    global _realtime_native_duplex_active, _realtime_native_duplex_epoch
    with _lock:
        was_active = _realtime_native_duplex_active
        armed_ep = _realtime_native_duplex_epoch
        if epoch > 0 and was_active and armed_ep > 0 and int(epoch) != int(armed_ep):
            log(
                f"realtime duplex stop skipped ({reason}); armed_epoch={armed_ep} not {epoch}"
            )
            log_realtime_tl(
                "duplex_stop",
                epoch=epoch,
                armedEpoch=armed_ep,
                skipped=True,
                ok=False,
                reason=reason or "epoch_mismatch",
            )
            return False
        target_ep = int(epoch) if epoch > 0 else int(armed_ep)
        _realtime_native_duplex_active = False
        if epoch <= 0 or target_ep == armed_ep:
            _realtime_native_duplex_epoch = 0
    if not use_adb:
        log_realtime_tl(
            "duplex_stop",
            epoch=target_ep,
            skipped=True,
            ok=True,
            reason=reason or "no_adb",
        )
        return True
    if not was_active and epoch > 0:
        log_realtime_tl(
            "duplex_stop",
            epoch=target_ep,
            skipped=True,
            ok=True,
            reason=reason or "not_active",
        )
        return True
    http_ok = False
    stop_started = time.monotonic()
    err_cls = ""
    try:
        port = _ensure_device_mic_http_forward()
        body = json.dumps({"mic_epoch": int(target_ep)}).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/realtime-duplex/stop",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=2.5) as resp:
            http_ok = 200 <= int(getattr(resp, "status", 0) or 0) < 300
        log(
            f"realtime duplex stop via speaker http ok={http_ok} epoch={target_ep} ({reason})"
        )
    except Exception as exc:
        err_cls = type(exc).__name__
        log(
            f"realtime duplex stop via speaker http failed epoch={target_ep} ({reason}): {exc}"
        )
    stop_ms = int(max(0.0, (time.monotonic() - stop_started) * 1000.0))
    log_realtime_tl(
        "duplex_stop",
        epoch=target_ep,
        ok=http_ok,
        costMs=stop_ms,
        fallbackService=not http_ok,
        errClass=err_cls or None,
        reason=reason or "unspecified",
    )
    if not http_ok:
        _stop_realtime_mic_via_service(epoch=int(target_ep))
    return http_ok


def arm_device_realtime_mic(*, service_origin: str, epoch: int, use_adb: bool = True) -> bool:
    """Arm capture on the speaker HTTP thread.

    ``am start-foreground-service`` only enqueues on the main looper. While XiaoAI
    is in ASR that looper does not run, so the intent shows up in the same second
    as the official final. The HTTP server is already inside the process.
    """
    if not use_adb:
        return False
    origin = (service_origin or "").rstrip("/")
    if not origin:
        return False
    try:
        port = _ensure_device_mic_http_forward()
    except Exception as exc:
        log(f"realtime mic http forward failed: {exc}")
        return False
    body = json.dumps({"start_url": origin, "mic_epoch": int(epoch)}).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/realtime-mic/start",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=0.8) as resp:
            ok = 200 <= int(getattr(resp, "status", 0) or 0) < 300
            log(f"realtime mic arm via speaker http ok={ok} epoch={epoch} origin={origin}")
            return ok
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:240]
        except Exception:
            body = ""
        log(
            f"realtime mic arm via speaker http failed epoch={epoch}: "
            f"HTTP Error {exc.code}: {exc.reason} body={body}"
        )
        # 409 = device refused arm (often stale waterline). Intent backup still runs;
        # APK reclaim-after-idle accepts a lower epoch after bridge restart.
        return False
    except Exception as exc:
        log(f"realtime mic arm via speaker http failed epoch={epoch}: {exc}")
        return False


def _realtime_turn_has_content(st: dict[str, Any]) -> bool:
    """True once there is a transcript or model reply. Ignores ``user_speech_seen``.

    Ambient noise flips ``user_speech_seen`` on a quiet-room mic, so it cannot gate
    the no-input ceiling (an empty session must still return to standby).
    """
    if str(st.get("user_text") or "").strip() or str(st.get("assistant_text") or "").strip():
        return True
    if int(st.get("audio_bytes_played") or 0) > 0:
        return True
    return int(st.get("turns_completed") or 0) > 0


def _realtime_turn_has_audio(st: dict[str, Any]) -> bool:
    """True once the model side has user speech or a downlink, not mere silence frames."""
    if str(st.get("user_text") or "").strip():
        return True
    if int(st.get("audio_bytes_played") or 0) > 0:
        return True
    if int(st.get("turns_completed") or 0) > 0:
        return True
    return bool(st.get("user_speech_seen"))


class RealtimeMicUplink:
    """Bridge-side Mode 3 mic uplink controller interface feeding host POST /api/realtime/mic."""

    def __init__(self) -> None:
        self._active = False

    @property
    def active(self) -> bool:
        return self._active

    def start(self, *, api_base: str | None = None, use_adb: bool = True) -> bool:
        self._active = True
        return True

    def stop(self, *, use_adb: bool = True, epoch: int | None = None) -> None:
        self._active = False


class KioskServiceRealtimeMicUplink(RealtimeMicUplink):
    """Default device-side mic uplink: toggles KioskKeepAliveService continuous AudioRecord -> /api/realtime/mic."""

    def start(self, *, api_base: str | None = None, use_adb: bool = True) -> bool:
        self._active = True
        if use_adb:
            origin = _device_reachable_service_origin(api_base)
            try:
                _start_realtime_mic_via_service(service_origin=origin, epoch=_realtime_mic_epoch)
                log(
                    "realtime mic uplink started via KioskKeepAliveService "
                    f"(origin={origin or 'persisted'} epoch={_realtime_mic_epoch})"
                )
            except Exception as exc:
                log(f"realtime mic uplink service start failed: {exc}")
                self._active = False
                return False
        return True

    def stop(self, *, use_adb: bool = True, epoch: int | None = None) -> None:
        was_active = self._active
        self._active = False
        ep = int(_realtime_mic_epoch if epoch is None else epoch)
        if use_adb and was_active:
            _stop_realtime_mic_via_service(epoch=ep)
            log(f"realtime mic uplink stop requested via KioskKeepAliveService epoch={ep}")


class FrameStreamRealtimeMicUplink(RealtimeMicUplink):
    """Bridge-owned uplink helper pulling PCM16 chunks from a capture source and posting to /api/realtime/mic."""

    def __init__(
        self,
        frame_source: Callable[[], Iterable[bytes]] | Iterable[bytes],
        *,
        sample_rate_hz: int = 16000,
        channels: int = 1,
        codec: str = "pcm16",
        post_fn: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        super().__init__()
        self._frame_source = frame_source
        self._sample_rate_hz = int(sample_rate_hz or 16000)
        self._channels = max(1, int(channels or 1))
        self._codec = (codec or "pcm16").strip() or "pcm16"
        self._post_fn = post_fn or post_realtime_mic_pcm
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self.frames_posted: int = 0
        self.bytes_posted: int = 0
        self.last_error: str = ""

    def start(self, *, api_base: str | None = None, use_adb: bool = True) -> bool:
        self.stop(use_adb=use_adb)
        self._stop_event.clear()
        self._active = True
        self.last_error = ""
        target_api = (api_base or API).rstrip("/")

        def _pump() -> None:
            try:
                iterable = self._frame_source() if callable(self._frame_source) else self._frame_source
                for pcm in iterable:
                    if self._stop_event.is_set() or not self._active:
                        break
                    if not pcm:
                        continue
                    self._post_fn(
                        pcm,
                        api_base=target_api,
                        sample_rate_hz=self._sample_rate_hz,
                        channels=self._channels,
                        codec=self._codec,
                    )
                    self.frames_posted += 1
                    self.bytes_posted += len(pcm)
            except Exception as exc:
                self.last_error = str(exc) or repr(exc)
                if "HTTP 400" not in self.last_error:
                    log(f"realtime frame uplink stopped with error: {self.last_error}")
            finally:
                self._active = False

        self._thread = threading.Thread(target=_pump, name="lx04-realtime-mic-uplink", daemon=True)
        self._thread.start()
        return True

    def wait(self, timeout: float = 2.0) -> None:
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=timeout)

    def stop(self, *, use_adb: bool = True, epoch: int | None = None) -> None:
        self._active = False
        self._stop_event.set()
        t = self._thread
        self._thread = None
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=1.5)


def _start_realtime_mic_uplink(*, api_base: str | None = None, use_adb: bool = True) -> Any:
    global _realtime_mic_uplink
    # Never send STOP just to replace the bridge-side controller. A deferred STOP
    # is processed before the next START and drops the mic mid-utterance.
    _stop_realtime_mic_uplink(use_adb=False)
    with _lock:
        factory = _realtime_mic_uplink_factory
    uplink = factory() if callable(factory) else KioskServiceRealtimeMicUplink()
    with _lock:
        _realtime_mic_uplink = uplink
    try:
        uplink.start(api_base=api_base, use_adb=use_adb)
    except Exception as exc:
        log(f"realtime mic uplink start error: {exc}")
    return uplink


def _stop_realtime_mic_uplink(*, use_adb: bool = True, epoch: int | None = None) -> None:
    """Stop the bridge mic controller.

    ``epoch`` is the capture generation that decided to stop. A newer wake updates
    ``_realtime_mic_epoch`` before its START; stopping with the old number would
    otherwise read the new global and kill the mic that just armed.
    """
    global _realtime_mic_uplink
    with _lock:
        if epoch is not None and int(_realtime_mic_epoch) != int(epoch):
            log(
                f"realtime mic stop skipped; capture epoch is {_realtime_mic_epoch} not {epoch}"
            )
            return
        uplink = _realtime_mic_uplink
        ep = int(_realtime_mic_epoch if epoch is None else epoch)
        _realtime_mic_uplink = None
    if uplink is not None:
        try:
            uplink.stop(use_adb=use_adb, epoch=ep)
        except Exception as exc:
            log(f"realtime mic uplink stop error: {exc}")
    # Device-touching stop owns the mic release: never leave MiVpm frozen behind it.
    # (use_adb=False is the between-wakes soft stop; a new session re-pauses itself.)
    if use_adb and _mivpm_paused_for_realtime:
        try:
            _resume_mivpm_after_realtime_mic(reason="mic_uplink_stop")
        except Exception as exc:
            log(f"MiVpm resume failed (mic_uplink_stop): {exc}")


def _stop_realtime_session_monitor() -> None:
    global _realtime_monitor_stop, _realtime_monitor_thread
    with _lock:
        stop_ev = _realtime_monitor_stop
        thread = _realtime_monitor_thread
        _realtime_monitor_stop = None
        _realtime_monitor_thread = None
    if stop_ev is not None:
        stop_ev.set()
    if thread is not None and thread.is_alive() and thread is not threading.current_thread():
        thread.join(timeout=1.0)


def _finish_realtime_handoff_to_standby(
    *,
    reason: str,
    epoch: int | None = None,
    use_adb: bool = True,
    api_base: str | None = None,
    ui_mode: str | None = None,
    asr_mode: str | None = None,
) -> bool:
    """Cleanly end bridge-side Mode 3 realtime handoff and return speaker to standby."""
    global _realtime_session_active, _realtime_session_epoch
    global _realtime_session_seen_non_idle, _realtime_monitor_stop
    global _realtime_downlink_unmuted, _device_local_duplex_owned, _realtime_handoff_pending_epoch
    global _realtime_tl_first_pcm_logged, _realtime_tl_first_speech_seen_logged
    global _realtime_tl_first_user_text_logged, _realtime_tl_first_downlink_logged
    global _realtime_tl_last_orb_state
    with _lock:
        inactive = not _realtime_session_active
    if inactive:
        # An older process may still owe a start. A normal handoff does not.
        if _mivpm_paused_for_realtime:
            try:
                _resume_mivpm_after_realtime_mic(reason=f"finish_inactive_{reason}")
            except Exception as exc:
                log(f"MiVpm resume failed: {exc}")
        return False
    with _lock:
        if not _realtime_session_active:
            return False
        if epoch is not None and epoch != _realtime_session_epoch:
            return False
        owned_mic_epoch = _realtime_mic_epoch
        was_native_duplex = _realtime_native_duplex_active
        _realtime_session_active = False
        _realtime_session_epoch = -1
        _realtime_handoff_pending_epoch = -1
        _realtime_session_seen_non_idle = False
        _realtime_downlink_unmuted = False
        _device_local_duplex_owned = False
        _reset_realtime_tl_state_locked()
        stop_ev = _realtime_monitor_stop
        _realtime_monitor_stop = None
    if stop_ev is not None:
        stop_ev.set()
    _cancel_realtime_call_route_timer()
    _cancel_realtime_native_resuppress_timer()
    if was_native_duplex:
        stop_device_realtime_native_duplex(
            epoch=owned_mic_epoch, use_adb=use_adb, reason=f"finish_{reason}"
        )
    _stop_realtime_mic_uplink(use_adb=use_adb, epoch=owned_mic_epoch)
    # Do not `start mivpm` here. This handoff never stops it; a forced start
    # retries when adb cannot prove the pid and delays hangup across the next wake.
    try:
        _resume_mivpm_after_realtime_mic(reason="realtime_session_end_owned")
    except Exception as exc:
        log(f"MiVpm resume failed: {exc}")
    with _lock:
        superseded = _realtime_session_active or _realtime_mic_epoch != owned_mic_epoch
    if superseded:
        log(f"realtime session end ({reason}) superseded by mic epoch {_realtime_mic_epoch}")
        return False
    if use_adb:
        _restore_official_record_audio(reason)
        _stop_tts_via_service()
    log(f"realtime session ended ({reason}) -> hangup_to_standby")
    log_realtime_tl(
        "stop_turn",
        epoch=owned_mic_epoch or (epoch or 0),
        reason=reason,
        source="handoff_finish",
        wasNativeDuplex=was_native_duplex,
    )
    hangup_to_standby(
        use_adb=use_adb,
        api_base=api_base,
        force=True,
        keep_mute_for_phonebox=False,
        ui_mode=ui_mode,
        asr_mode=asr_mode,
        restore_mico_audio=False,
    )
    return True


def poll_realtime_session_status(
    *,
    api_base: str | None = None,
    use_adb: bool = True,
    ui_mode: str | None = None,
    asr_mode: str | None = None,
) -> str:
    """Poll host /api/realtime/session/status once and hang up to standby when session stops or goes idle."""
    global _realtime_session_seen_non_idle, _realtime_poll_error_since
    with _lock:
        if not _realtime_session_active:
            return "inactive"
        epoch = _realtime_session_epoch
        started_at = _realtime_session_started_at

    try:
        st = api_json("/api/realtime/session/status", api_base=api_base, timeout=5.0)
    except Exception as exc:
        log(f"realtime session status poll error: {exc}")
        now = time.monotonic()
        if not _realtime_poll_error_since:
            _realtime_poll_error_since = now
        log_realtime_tl(
            "poll_error",
            epoch=epoch,
            errClass=type(exc).__name__,
            errorForMs=int(max(0.0, (now - _realtime_poll_error_since) * 1000.0)),
        )
        if now - _realtime_poll_error_since >= REALTIME_POLL_ERROR_ABORT_SECONDS:
            log("realtime host unreachable too long -> end session + resume MiVpm")
            log_realtime_tl("poll_exit", epoch=epoch, reason="host_unreachable")
            _realtime_poll_error_since = 0.0
            _finish_realtime_handoff_to_standby(
                reason="host_unreachable",
                epoch=epoch,
                use_adb=use_adb,
                api_base=api_base,
                ui_mode=ui_mode,
                asr_mode=asr_mode,
            )
            return "standby_host_unreachable"
        return "poll_error"
    _realtime_poll_error_since = 0.0

    _sync_runtime_mode_from_snapshot(st)
    running = bool(st.get("running", False))
    ready = bool(st.get("ready", False))
    orb_state = str(st.get("orb_state") or "idle").strip().lower()
    mic_frames = int(st.get("mic_frames_sent") or 0)
    mic_bytes = int(st.get("mic_bytes_sent") or 0)
    audio_bytes = int(st.get("audio_bytes_played") or 0)
    audio_chunks = int(st.get("audio_chunks_played") or 0)

    # First continuous PCM frame => safe to unmute ALARM downlink (master_mute silences it).
    global _realtime_downlink_unmuted
    global _realtime_tl_first_pcm_logged, _realtime_tl_first_speech_seen_logged
    global _realtime_tl_first_user_text_logged, _realtime_tl_first_downlink_logged
    global _realtime_tl_last_orb_state
    global _realtime_tl_last_running, _realtime_tl_last_ready
    global _realtime_tl_last_recording, _realtime_tl_last_playing
    global _realtime_tl_last_speech_seen
    global _realtime_tl_last_mic_frames, _realtime_tl_last_mic_bytes
    global _realtime_tl_last_audio_bytes, _realtime_tl_last_audio_chunks
    global _realtime_tl_last_user_text_len, _realtime_tl_last_assistant_text_len
    global _realtime_tl_last_error, _realtime_tl_last_summary_mono
    speech_seen = bool(st.get("user_speech_seen"))
    user_text_len = len(str(st.get("user_text") or "").strip())
    assistant_text_len = len(str(st.get("assistant_text") or "").strip())
    turns_completed = int(st.get("turns_completed") or 0)
    last_err = str(st.get("last_error") or "").strip()
    now_tl = time.monotonic()
    since_session_ms = (
        int(max(0.0, (now_tl - started_at) * 1000.0)) if started_at > 0.0 else 0
    )
    with _lock:
        prev_orb_tl = _realtime_tl_last_orb_state
        prev_running_tl = _realtime_tl_last_running
        prev_ready_tl = _realtime_tl_last_ready
        prev_recording_tl = _realtime_tl_last_recording
        prev_playing_tl = _realtime_tl_last_playing
        prev_speech_tl = _realtime_tl_last_speech_seen
        prev_mic_frames_tl = _realtime_tl_last_mic_frames
        prev_mic_bytes_tl = _realtime_tl_last_mic_bytes
        prev_audio_bytes_tl = _realtime_tl_last_audio_bytes
        prev_audio_chunks_tl = _realtime_tl_last_audio_chunks
        prev_user_len_tl = _realtime_tl_last_user_text_len
        prev_asst_len_tl = _realtime_tl_last_assistant_text_len
        prev_err_tl = _realtime_tl_last_error
        prev_summary_mono = _realtime_tl_last_summary_mono

        recording_flag = (
            bool(st.get("recording"))
            if "recording" in st
            else bool(
                running
                and (
                    (prev_mic_frames_tl >= 0 and mic_frames > prev_mic_frames_tl)
                    or (ready and mic_frames > 0)
                )
            )
        )
        playing_flag = (
            bool(st.get("playing"))
            if "playing" in st
            else bool(
                st.get("playback_active")
                or orb_state == "speaking"
                or (prev_audio_bytes_tl >= 0 and audio_bytes > prev_audio_bytes_tl)
            )
        )

        _realtime_tl_last_orb_state = orb_state
        _realtime_tl_last_running = running
        _realtime_tl_last_ready = ready
        _realtime_tl_last_recording = recording_flag
        _realtime_tl_last_playing = playing_flag
        _realtime_tl_last_speech_seen = speech_seen
        _realtime_tl_last_mic_frames = mic_frames
        _realtime_tl_last_mic_bytes = mic_bytes
        _realtime_tl_last_audio_bytes = audio_bytes
        _realtime_tl_last_audio_chunks = audio_chunks
        _realtime_tl_last_user_text_len = user_text_len
        _realtime_tl_last_assistant_text_len = assistant_text_len
        _realtime_tl_last_error = last_err

        emit_first_pcm = (mic_frames > 0 or mic_bytes > 0) and not _realtime_tl_first_pcm_logged
        if emit_first_pcm:
            _realtime_tl_first_pcm_logged = True
        emit_first_speech = speech_seen and not _realtime_tl_first_speech_seen_logged
        if emit_first_speech:
            _realtime_tl_first_speech_seen_logged = True
        emit_first_user_text = user_text_len > 0 and not _realtime_tl_first_user_text_logged
        if emit_first_user_text:
            _realtime_tl_first_user_text_logged = True
        emit_first_audio = (
            (audio_bytes > 0 or (orb_state == "speaking" and prev_orb_tl != "speaking"))
            and not _realtime_tl_first_downlink_logged
        )
        if emit_first_audio:
            _realtime_tl_first_downlink_logged = True

        changed_flags: list[str] = []
        if running != prev_running_tl:
            changed_flags.append("running")
        if ready != prev_ready_tl:
            changed_flags.append("ready")
        if recording_flag != prev_recording_tl:
            changed_flags.append("recording")
        if playing_flag != prev_playing_tl:
            changed_flags.append("playing")
        if speech_seen != prev_speech_tl:
            changed_flags.append("speech_seen")
        if last_err != prev_err_tl:
            changed_flags.append("last_error")

        counters_changed = (
            mic_frames != prev_mic_frames_tl
            or mic_bytes != prev_mic_bytes_tl
            or audio_bytes != prev_audio_bytes_tl
            or audio_chunks != prev_audio_chunks_tl
            or user_text_len != prev_user_len_tl
            or assistant_text_len != prev_asst_len_tl
        )
        periodic_due = (
            prev_summary_mono <= 0.0
            or (now_tl - prev_summary_mono) >= _REALTIME_TL_SUMMARY_INTERVAL_SECONDS
        )
        emit_summary = counters_changed or periodic_due
        if emit_summary:
            _realtime_tl_last_summary_mono = now_tl

    if emit_first_pcm:
        log_realtime_tl(
            "first_pcm_seen",
            epoch=epoch,
            micFrames=mic_frames,
            micBytes=mic_bytes,
            orb=orb_state,
            sinceSessionMs=since_session_ms,
        )
    if emit_first_speech:
        log_realtime_tl(
            "first_speech_seen",
            epoch=epoch,
            micFrames=mic_frames,
            orb=orb_state,
            sinceSessionMs=since_session_ms,
        )
    if emit_first_user_text:
        log_realtime_tl(
            "first_user_text",
            epoch=epoch,
            userTextLen=user_text_len,
            orb=orb_state,
            sinceSessionMs=since_session_ms,
        )
    if emit_first_audio:
        trigger = "audio_bytes_played" if audio_bytes > 0 else "orb_speaking"
        log_realtime_tl(
            "first_audio_played",
            epoch=epoch,
            trigger=trigger,
            audioBytes=audio_bytes,
            audioChunks=audio_chunks,
            orb=orb_state,
            prevOrb=prev_orb_tl or "-",
            sinceSessionMs=since_session_ms,
        )
    if orb_state != prev_orb_tl:
        log_realtime_tl(
            "orb_state",
            epoch=epoch,
            prevOrb=prev_orb_tl or "-",
            orb=orb_state,
            running=running,
            ready=ready,
            recording=recording_flag,
            playing=playing_flag,
            micFrames=mic_frames,
            micBytes=mic_bytes,
            audioBytes=audio_bytes,
            audioChunks=audio_chunks,
            sinceSessionMs=since_session_ms,
        )
    if changed_flags:
        log_realtime_tl(
            "poll_flags_changed",
            epoch=epoch,
            changed=",".join(changed_flags),
            running=running,
            ready=ready,
            recording=recording_flag,
            prevRecording=prev_recording_tl if prev_recording_tl is not None else "-",
            playing=playing_flag,
            prevPlaying=prev_playing_tl if prev_playing_tl is not None else "-",
            speechSeen=speech_seen,
            orb=orb_state,
            micFrames=mic_frames,
            micBytes=mic_bytes,
            audioBytes=audio_bytes,
            audioChunks=audio_chunks,
            lastError=last_err or None,
            sinceSessionMs=since_session_ms,
        )
    if emit_summary:
        log_realtime_tl(
            "poll_summary",
            epoch=epoch,
            reason="delta" if counters_changed else "periodic",
            orb=orb_state,
            running=running,
            ready=ready,
            recording=recording_flag,
            playing=playing_flag,
            micFrames=mic_frames,
            micBytes=mic_bytes,
            audioBytes=audio_bytes,
            audioChunks=audio_chunks,
            speechSeen=speech_seen,
            userTextLen=user_text_len,
            assistantTextLen=assistant_text_len,
            turns=turns_completed,
            lastError=last_err or None,
            sinceSessionMs=since_session_ms,
        )
    if use_adb and (mic_frames > 0 or mic_bytes > 0 or speech_seen):
        with _lock:
            already = _realtime_downlink_unmuted
            if not already:
                _realtime_downlink_unmuted = True
        if not already:
            try:
                _release_mute_guard("realtime_first_pcm", force=True)
                _device_local_restore("realtime_first_pcm")
                log("realtime first PCM -> unmute downlink for STREAM_ALARM")
            except Exception as exc:
                log(f"realtime first PCM unmute failed: {exc}")

    with _lock:
        if not _realtime_session_active or epoch != _realtime_session_epoch:
            return "inactive"
        if ready or orb_state in {"listening", "thinking", "speaking"} or mic_frames > 0:
            _realtime_session_seen_non_idle = True
        seen_non_idle = _realtime_session_seen_non_idle

    if use_adb and (orb_state == "speaking" or int(st.get("audio_bytes_played") or 0) > 0):
        _ensure_realtime_downlink_unmuted("realtime_downlink")

    if not running:
        log_realtime_tl(
            "poll_exit",
            epoch=epoch,
            reason="session_stopped",
            orb=orb_state,
            micFrames=mic_frames,
            audioBytes=audio_bytes,
            sinceSessionMs=since_session_ms,
        )
        _finish_realtime_handoff_to_standby(
            reason="session_stopped",
            epoch=epoch,
            use_adb=use_adb,
            api_base=api_base,
            ui_mode=ui_mode,
            asr_mode=asr_mode,
        )
        return "standby_stopped"

    elapsed = time.monotonic() - started_at
    # Ceiling clock starts at first continuous PCM (not arbitration), so the
    # 12–15s mic-open delay does not burn the whole no-speech budget. If the
    # mic never opens, fall back to session elapsed. Skip while speaking /
    # thinking — stall watchdog still ends stuck sessions and resumes mivpm.
    global _realtime_first_pcm_at
    if _realtime_first_pcm_at <= 0.0 and (mic_frames > 0 or mic_bytes > 0):
        _realtime_first_pcm_at = time.monotonic()
        log(f"realtime first PCM clock armed (epoch={epoch} frames={mic_frames} bytes={mic_bytes})")
    ceiling_elapsed = (
        (time.monotonic() - _realtime_first_pcm_at)
        if _realtime_first_pcm_at > 0.0
        else elapsed
    )
    if (
        not _realtime_turn_has_content(st)
        and REALTIME_NO_SPEECH_SECONDS > 0
        and ceiling_elapsed >= REALTIME_NO_SPEECH_SECONDS
        and orb_state not in {"speaking", "thinking"}
    ):
        log(
            f"realtime no-speech ceiling hit elapsed={elapsed:.1f}s "
            f"ceiling_elapsed={ceiling_elapsed:.1f}s "
            f"(speech_seen={st.get('user_speech_seen')} idle_waiting={st.get('idle_waiting_for_user_audio')} "
            f"orb={orb_state} pcm_armed={_realtime_first_pcm_at > 0.0}) -> stop host + standby"
        )
        try:
            api_json("/api/realtime/session/stop", {}, api_base=api_base, timeout=5.0)
        except Exception:
            pass
        log_realtime_tl(
            "poll_exit",
            epoch=epoch,
            reason="no_speech_timeout",
            orb=orb_state,
            micFrames=mic_frames,
            audioBytes=audio_bytes,
            sinceSessionMs=since_session_ms,
        )
        _finish_realtime_handoff_to_standby(
            reason="no_speech_timeout",
            epoch=epoch,
            use_adb=use_adb,
            api_base=api_base,
            ui_mode=ui_mode,
            asr_mode=asr_mode,
        )
        return "standby_no_speech"

    # Stall watchdog: transcript/reply exists but nothing has changed for a long time
    # (host idle timer missed / mic noise re-arming). End so MiVpm is never frozen forever.
    global _realtime_activity_sig, _realtime_activity_at
    sig = (
        int(st.get("events_processed") or 0),
        len(str(st.get("user_text") or "")),
        len(str(st.get("assistant_text") or "")),
        int(st.get("audio_bytes_played") or 0),
        int(st.get("turns_completed") or 0),
        int(st.get("mic_bytes_sent") or 0),
        int(st.get("mic_frames_sent") or 0),
        orb_state,
    )
    now_m = time.monotonic()
    if sig != _realtime_activity_sig or not _realtime_activity_at:
        _realtime_activity_sig = sig
        _realtime_activity_at = now_m
    else:
        stall_limit = (
            REALTIME_STALL_BUSY_SECONDS
            if orb_state in {"speaking", "thinking"}
            else REALTIME_STALL_SECONDS
        )
        if stall_limit > 0 and now_m - _realtime_activity_at >= stall_limit:
            log(f"realtime stall watchdog: no activity {now_m - _realtime_activity_at:.0f}s orb={orb_state} -> stop host + standby")
            try:
                api_json("/api/realtime/session/stop", {}, api_base=api_base, timeout=5.0)
            except Exception:
                pass
            log_realtime_tl(
                "poll_exit",
                epoch=epoch,
                reason="stall_watchdog",
                orb=orb_state,
                micFrames=mic_frames,
                audioBytes=audio_bytes,
                sinceSessionMs=since_session_ms,
            )
            _finish_realtime_handoff_to_standby(
                reason="stall_watchdog",
                epoch=epoch,
                use_adb=use_adb,
                api_base=api_base,
                ui_mode=ui_mode,
                asr_mode=asr_mode,
            )
            return "standby_stall"

    # Silence frames are not a user turn. Do not orb_idle-hangup until the
    # no-input ceiling; a real reply or user_speech_seen still ends the session.
    if (
        orb_state == "idle"
        and not _realtime_turn_has_audio(st)
        and elapsed < REALTIME_EMPTY_HANGUP_SECONDS
    ):
        return "running"

    if orb_state == "idle" and (
        seen_non_idle or elapsed >= REALTIME_START_READY_GRACE_SECONDS
    ):
        try:
            api_json("/api/realtime/session/stop", {}, api_base=api_base, timeout=5.0)
        except Exception:
            pass
        log_realtime_tl(
            "poll_exit",
            epoch=epoch,
            reason="orb_idle",
            orb=orb_state,
            micFrames=mic_frames,
            audioBytes=audio_bytes,
            sinceSessionMs=since_session_ms,
        )
        _finish_realtime_handoff_to_standby(
            reason="orb_idle",
            epoch=epoch,
            use_adb=use_adb,
            api_base=api_base,
            ui_mode=ui_mode,
            asr_mode=asr_mode,
        )
        return "standby_idle"

    if orb_state == "error":
        try:
            api_json("/api/realtime/session/stop", {}, api_base=api_base, timeout=5.0)
        except Exception:
            pass
        log_realtime_tl(
            "poll_exit",
            epoch=epoch,
            reason="session_error",
            orb=orb_state,
            lastError=last_err or None,
            micFrames=mic_frames,
            audioBytes=audio_bytes,
            sinceSessionMs=since_session_ms,
        )
        _finish_realtime_handoff_to_standby(
            reason="session_error",
            epoch=epoch,
            use_adb=use_adb,
            api_base=api_base,
            ui_mode=ui_mode,
            asr_mode=asr_mode,
        )
        return "standby_error"

    global _realtime_phonebox_push_sig, _realtime_poll_tick
    _realtime_poll_tick += 1
    if use_adb:
        eff_ui_poll = normalize_ui_mode(ui_mode) if ui_mode is not None else get_ui_mode()
        if eff_ui_poll in (UI_MODE_PHONEBOX_PAGE, UI_MODE_AUTO):
            push_sig = (
                orb_state,
                str(st.get("user_text") or ""),
                str(st.get("assistant_text") or ""),
            )
            if push_sig != _realtime_phonebox_push_sig:
                _realtime_phonebox_push_sig = push_sig
                assistant_txt = str(st.get("assistant_text") or "")
                user_txt = str(st.get("user_text") or "")
                if orb_state == "speaking" and assistant_txt:
                    push_sub = assistant_txt
                elif orb_state == "thinking":
                    push_sub = ""
                elif orb_state == "listening":
                    push_sub = "正在听"
                else:
                    push_sub = ""
                push_ok = False
                try:
                    push_ok = bool(
                        _try_phonebox_push_orb(
                            orb_state,
                            push_sub,
                            user_txt,
                            thinking_detail=assistant_txt if orb_state == "thinking" else "",
                            thinking_stage="waiting_realtime" if orb_state == "thinking" else "",
                            tts_active=orb_state == "speaking",
                            keep_orb=orb_state not in {"idle", "error"},
                        )
                    )
                except Exception:
                    push_ok = False
                log_realtime_tl(
                    "phonebox_push_orb",
                    epoch=epoch,
                    orb=orb_state,
                    userTextLen=len(user_txt),
                    assistantTextLen=len(assistant_txt),
                    ok=push_ok,
                )

    return "running"


def _start_realtime_session_monitor(
    *,
    epoch: int,
    api_base: str | None = None,
    use_adb: bool = True,
    ui_mode: str | None = None,
    asr_mode: str | None = None,
    poll_interval_seconds: float | None = None,
) -> None:
    global _realtime_monitor_stop, _realtime_monitor_thread
    _stop_realtime_session_monitor()
    stop_ev = threading.Event()
    interval = (
        max(0.02, float(poll_interval_seconds))
        if poll_interval_seconds is not None
        else max(0.02, float(REALTIME_STATUS_POLL_INTERVAL_SECONDS))
    )

    def _watch() -> None:
        while not stop_ev.wait(interval):
            with _lock:
                if not _realtime_session_active or epoch != _realtime_session_epoch:
                    break
            try:
                outcome = poll_realtime_session_status(
                    api_base=api_base,
                    use_adb=use_adb,
                    ui_mode=ui_mode,
                    asr_mode=asr_mode,
                )
            except Exception as exc:
                # A crashing poll must not leave the session (and MiVpm) orphaned.
                log(f"realtime watchdog poll exception: {exc!r}")
                outcome = "poll_error"
                now = time.monotonic()
                global _realtime_poll_error_since
                if not _realtime_poll_error_since:
                    _realtime_poll_error_since = now
                if now - _realtime_poll_error_since >= REALTIME_POLL_ERROR_ABORT_SECONDS:
                    _realtime_poll_error_since = 0.0
                    try:
                        _finish_realtime_handoff_to_standby(
                            reason="watchdog_exception",
                            epoch=epoch,
                            use_adb=use_adb,
                            api_base=api_base,
                            ui_mode=ui_mode,
                            asr_mode=asr_mode,
                        )
                    except Exception as exc2:
                        log(f"realtime watchdog finish failed: {exc2!r}")
                        _resume_mivpm_after_realtime_mic(reason="watchdog_exception", force=True)
                    break
            if outcome != "running" and outcome != "poll_error":
                break

    thread = threading.Thread(target=_watch, name=f"lx04-realtime-watch-{epoch}", daemon=True)
    with _lock:
        _realtime_monitor_stop = stop_ev
        _realtime_monitor_thread = thread
    thread.start()


def start_realtime_handoff_session(**kwargs: Any) -> dict[str, Any] | None:
    """Start the realtime handoff. MiVpm is not stopped.

    A failed start still stops any armed device duplex and force-resumes orphan MiVpm.
    """
    try:
        res = _start_realtime_handoff_session_impl(**kwargs)
    except BaseException as exc:
        log("realtime handoff start raised -> stop duplex + resume MiVpm")
        log_realtime_tl(
            "handoff_start_failed",
            epoch=int(kwargs.get("epoch") or 0),
            stage="wrapper",
            errClass=type(exc).__name__,
        )
        try:
            stop_device_realtime_native_duplex(
                epoch=int(kwargs.get("epoch") or 0),
                use_adb=bool(kwargs.get("use_adb", True)),
                reason="start_exception",
            )
        except Exception:
            pass
        try:
            _stop_realtime_mic_uplink(use_adb=bool(kwargs.get("use_adb", True)))
        except Exception:
            pass
        _resume_mivpm_after_realtime_mic(reason="start_exception", force=True)
        raise
    if res is None:
        _resume_mivpm_after_realtime_mic(reason="start_failed", force=True)
    return res


def _start_realtime_handoff_session_impl(
    *,
    epoch: int,
    api_base: str | None = None,
    use_adb: bool = True,
    ui_mode: str | None = None,
    asr_mode: str | None = None,
    start_monitor: bool = True,
    poll_interval_seconds: float | None = None,
    prefetched_bootstrap: tuple[threading.Event, list[dict[str, Any] | None]] | None = None,
    competing_already_suppressed: bool = False,
) -> dict[str, Any] | None:
    """Start host RealtimeHostSession after XiaoAi wake and hand off speaker + orb.

    Nabu-aligned flow:
    - MiVpm stays running. Native playback is suppressed via persistent PLAY_AUDIO=ignore
      (plus AudioFocus exclusive on device) without Path B master_mute.
    - When host provider supports on-device Doubao Seeduplex (duplex-bootstrap succeeds),
      the speaker APK owns AudioFocus, WS session.created + settle floor, atomic
      setMode(MODE_IN_COMMUNICATION) -> VOICE_COMMUNICATION AudioRecord+AEC -> pre-created
      24k STREAM_VOICE_CALL AudioTrack.play() -> startRecording(), and reverse teardown.
    - When host provider is non-Doubao (e.g. local_loopback / gemini_live), falls back cleanly
      to host relay (device_native_duplex=False, playback_sink=auto).
    """
    global _realtime_session_active, _realtime_session_epoch
    global _realtime_session_started_at, _realtime_session_seen_non_idle
    global _realtime_handoff_pending_epoch
    global _realtime_mic_epoch, _realtime_downlink_unmuted
    global _realtime_activity_sig, _realtime_activity_at
    global _realtime_phonebox_push_sig, _realtime_poll_tick
    global _realtime_tl_first_pcm_logged, _realtime_tl_first_speech_seen_logged
    global _realtime_tl_first_user_text_logged, _realtime_tl_first_downlink_logged
    global _realtime_tl_last_orb_state
    _mark_realtime_handoff_pending(epoch)
    _cancel_wake_ack_mute_timer()
    _cancel_realtime_call_route_timer()
    _realtime_activity_sig = None
    _realtime_activity_at = 0.0
    _realtime_phonebox_push_sig = None
    _realtime_poll_tick = 0
    _reset_realtime_tl_state_locked()
    _stop_realtime_session_monitor()
    _stop_realtime_mic_uplink(use_adb=False)
    _realtime_mic_epoch = int(epoch)
    _realtime_downlink_unmuted = False
    with _lock:
        mic_factory_set = callable(_realtime_mic_uplink_factory)
    log_realtime_tl(
        "handoff_start",
        epoch=epoch,
        useAdb=use_adb,
        prefetched=prefetched_bootstrap is not None,
        micFactory=mic_factory_set,
    )

    # Suppress native playback immediately via appops + media_session pause (never master_mute).
    if use_adb and not is_official_alarm_active():
        try:
            if not competing_already_suppressed:
                _suppress_competing_playback()
            _ensure_mute_guard_unmuted("realtime_handoff_start", settle_seconds=0)
            with _lock:
                _realtime_downlink_unmuted = True
        except Exception as exc:
            log(f"realtime handoff pre-suppress failed: {exc}")

    # Launch official speech UI release + pause BEFORE duplex bootstrap & arm so it runs in parallel
    # instead of waiting until after host session/start dispatch.
    if use_adb:
        threading.Thread(
            target=_release_official_capture_for_realtime,
            kwargs={"ui_mode": ui_mode, "use_adb": use_adb, "epoch": int(epoch)},
            name=f"lx04-rt-release-{epoch}",
            daemon=True,
        ).start()

    if use_adb:
        try:
            _pause_mivpm_for_realtime_mic(reason=f"handoff_epoch_{epoch}")
        except Exception as exc:
            log(f"realtime MiVpm keep-running note failed: {exc}")
    origin = _device_reachable_service_origin(api_base) if use_adb else ""

    duplex_bootstrap: dict[str, Any] | None = None
    if use_adb and origin and not mic_factory_set:
        t_bs = time.monotonic()
        bs_err_cls = ""
        if prefetched_bootstrap is not None:
            pf_done, pf_holder = prefetched_bootstrap
            if pf_done.wait(timeout=8.0) and pf_holder:
                duplex_bootstrap = pf_holder[0]
        else:
            try:
                duplex_bootstrap = api_json(
                    "/api/realtime/device/duplex-bootstrap",
                    {"service_origin": origin},
                    api_base=api_base,
                    timeout=8.0,
                )
            except Exception as exc:
                bs_err_cls = type(exc).__name__
                log(f"realtime duplex bootstrap unavailable (epoch={epoch}): {exc}")
        bs_ok = isinstance(duplex_bootstrap, dict)
        bs_prompt_len = (
            len(str(duplex_bootstrap.get("system_prompt") or "")) if bs_ok else 0
        )
        log_realtime_tl(
            "duplex_bootstrap",
            epoch=epoch,
            ok=bs_ok,
            prefetched=prefetched_bootstrap is not None,
            waitMs=int(max(0.0, (time.monotonic() - t_bs) * 1000.0)),
            promptLen=bs_prompt_len,
            hasSystemPrompt=bs_prompt_len > 0,
            model=duplex_bootstrap.get("model") if bs_ok else None,
            voice=duplex_bootstrap.get("voice") if bs_ok else None,
            errClass=bs_err_cls or None,
        )

    # Arm on-device Doubao duplex immediately before host session/start and orb UI push.
    # DoubaoSeeduplexNativeSession owns AudioFocus + WS session.created + settle + setMode(3)
    # atomically (no laggy bridge-side call_route timers).
    native_duplex_armed = False
    if use_adb and origin and isinstance(duplex_bootstrap, dict) and not mic_factory_set:
        native_duplex_armed = arm_device_realtime_native_duplex(
            duplex_body=duplex_bootstrap, epoch=int(epoch), use_adb=True
        )

    payload: dict[str, Any] = {
        "device_handoff": True,
        "device_native_duplex": bool(native_duplex_armed),
        "close_on_idle_timeout": True,
        # Continuous mic is the user turn. Idle covers a real reply and a pause,
        # not an official-ASR text bypass or an empty commit.
        "idle_timeout_seconds": 45,
        # Shorter than the host default (180s): no speech => host closes and returns to standby.
        "no_input_timeout_seconds": max(5.0, float(REALTIME_NO_SPEECH_SECONDS)),
        "playback_sink": (
            "device_native"
            if native_duplex_armed
            else ("auto" if use_adb else "wav_orb")
        ),
    }
    if use_adb and SERIAL:
        payload["device_serial"] = SERIAL
    if origin:
        payload["service_origin"] = origin

    session_result: dict[str, Any] | None = None
    session_error: BaseException | None = None
    session_done = threading.Event()
    t_host_start = time.monotonic()

    def _start_host_session_async() -> None:
        nonlocal session_result, session_error
        try:
            session_result = api_json(
                "/api/realtime/session/start", payload, api_base=api_base, timeout=20.0
            )
        except BaseException as exc:
            session_error = exc
        finally:
            session_done.set()

    threading.Thread(
        target=_start_host_session_async,
        name=f"lx04-rt-session-{epoch}",
        daemon=True,
    ).start()

    # Fallback path when on-device Doubao duplex is not used (e.g., local_loopback / gemini_live).
    relay_route_deadline: float | None = None
    if not mic_factory_set and not native_duplex_armed:
        if use_adb and origin:
            arm_device_realtime_mic(service_origin=origin, epoch=int(epoch), use_adb=True)
            relay_route_deadline = time.monotonic() + _handoff_call_route_delay_seconds()
        _start_realtime_mic_uplink(api_base=api_base, use_adb=use_adb)

    # Push listening orb while host session/start runs in parallel (never blocks duplex arm).
    set_orb("listening", "正在听", api_base=api_base, keep_orb=True)
    try:
        _try_phonebox_push_orb("listening", "正在听", "")
    except Exception as exc:
        log(f"realtime listening orb push failed: {exc}")

    if not session_done.wait(timeout=25.0):
        session_error = TimeoutError("realtime session/start timed out after 25s")
    if session_error is not None:
        exc = session_error
    else:
        res = session_result if isinstance(session_result, dict) else None
        if res is None:
            exc = RuntimeError("realtime session/start returned no payload")
        else:
            exc = None

    if exc is not None:
        err_msg = str(exc) or repr(exc)
        log(f"realtime session handoff start failed (epoch={epoch}): {err_msg}")
        log_realtime_tl(
            "handoff_start_failed",
            epoch=epoch,
            nativeDuplex=native_duplex_armed,
            hostStartMs=int(max(0.0, (time.monotonic() - t_host_start) * 1000.0)),
            errClass=type(exc).__name__,
        )
        _cancel_realtime_call_route_timer()
        _cancel_realtime_native_resuppress_timer()
        if native_duplex_armed:
            stop_device_realtime_native_duplex(
                epoch=int(epoch), use_adb=use_adb, reason="handoff_session_failed"
            )
        elif use_adb and origin:
            post_device_realtime_call_route_allowed(
                allowed=False,
                epoch=int(epoch),
                use_adb=True,
                reason="handoff_session_failed",
            )
        _stop_realtime_mic_uplink(use_adb=use_adb, epoch=int(epoch))
        with _lock:
            _realtime_session_active = False
            _realtime_session_epoch = -1
            _realtime_handoff_pending_epoch = -1
            _realtime_session_seen_non_idle = False
        set_orb("error", f"实时语音启动失败：{err_msg[:80]}", api_base=api_base, keep_orb=False)
        _schedule_hangup(
            3.0,
            use_adb=use_adb,
            api_base=api_base,
            force=True,
            keep_mute_for_phonebox=False,
            ui_mode=ui_mode,
            asr_mode=asr_mode,
        )
        return None

    with _lock:
        _realtime_session_active = True
        _realtime_session_epoch = epoch
        _realtime_handoff_pending_epoch = -1
        _realtime_session_started_at = time.monotonic()
        _realtime_session_seen_non_idle = True  # we already forced listening
        global _realtime_first_pcm_at
        _realtime_first_pcm_at = 0.0

    # The route timer ignores inactive sessions. Schedule only after the handshake
    # succeeds, without charging the wake-ack delay again on slow handshakes.
    if relay_route_deadline is not None:
        _schedule_realtime_call_route_allow(
            relay_route_deadline - time.monotonic(), epoch=int(epoch), use_adb=True, reason="legacy_relay_wake_ack"
        )

    log(
        f"realtime session handoff active (epoch={epoch} provider={res.get('provider')} "
        f"sink={res.get('playback_sink')} native_duplex={native_duplex_armed} running={res.get('running')})"
    )
    log_realtime_tl(
        "handoff_active",
        epoch=epoch,
        provider=res.get("provider"),
        sink=res.get("playback_sink"),
        nativeDuplex=native_duplex_armed,
        running=res.get("running"),
        ready=res.get("ready"),
        orb=res.get("orb_state"),
        hostStartMs=int(max(0.0, (time.monotonic() - t_host_start) * 1000.0)),
    )
    if mic_factory_set and not native_duplex_armed:
        _start_realtime_mic_uplink(api_base=api_base, use_adb=use_adb)

    set_orb("listening", "正在听", api_base=api_base, keep_orb=True)
    try:
        _try_phonebox_push_orb("listening", "正在听", "")
    except Exception as exc:
        log(f"realtime listening orb re-push failed: {exc}")

    if start_monitor:
        _start_realtime_session_monitor(
            epoch=epoch,
            api_base=api_base,
            use_adb=use_adb,
            ui_mode=ui_mode,
            asr_mode=asr_mode,
            poll_interval_seconds=poll_interval_seconds,
        )
    return res


def stop_realtime_handoff_session(
    *,
    api_base: str | None = None,
    use_adb: bool = True,
    ui_mode: str | None = None,
    asr_mode: str | None = None,
    reason: str = "explicit_stop",
) -> bool:
    """Stop active host realtime session (best-effort) and return speaker to standby."""
    try:
        api_json("/api/realtime/session/stop", {}, api_base=api_base, timeout=5.0)
    except Exception as exc:
        log(f"realtime session stop request failed: {exc}")
    return _finish_realtime_handoff_to_standby(
        reason=reason,
        use_adb=use_adb,
        api_base=api_base,
        ui_mode=ui_mode,
        asr_mode=asr_mode,
    )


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
    ui_mode: str | None = None,
) -> dict[str, Any] | None:
    global _in_call, _last_ops_assert_at
    t_show = time.monotonic()
    eff_mode = normalize_asr_mode(asr_mode) if asr_mode is not None else get_asr_mode()
    eff_ui = normalize_ui_mode(ui_mode) if ui_mode is not None else get_ui_mode()
    _cancel_hangup_timer()
    _in_call = True
    # Clear stale captions on the server BEFORE switching UI so orb never flashes stale text.
    snap = set_orb("listening", "我在", api_base=api_base)
    _sync_phonebox_pages_from_snapshot(snap)
    realtime_handoff = is_realtime_handoff_enabled(orb_snapshot=snap, api_base=api_base)

    # Primary direction: Orb/pet as a PhoneBox page (POST /api/goto/<orb_page_id>?countdown=0)
    # without covering PhoneBox with an overlay Activity.
    target_page = _get_phonebox_orb_page()
    used_phonebox_page = False
    if eff_ui == UI_MODE_PHONEBOX_PAGE or (
        eff_ui == UI_MODE_AUTO and (eff_mode == ASR_MODE_OFFICIAL_INTERCEPT or realtime_handoff)
    ):
        used_phonebox_page = _try_phonebox_goto(target_page, countdown=0)
        if used_phonebox_page:
            _set_phonebox_current_page(target_page)
            if isinstance(snap, dict):
                _try_phonebox_push_orb_snapshot(snap)
            else:
                _try_phonebox_push_orb("listening", "我在", "")

    if use_adb:
        if used_phonebox_page:
            # am start ~2s; do not block wake UI — goto already targeted deskpanel.
            threading.Thread(target=_bring_phonebox_to_front, daemon=True).start()
        else:
            # Legacy compatibility fallback: MainActivity orb shell when PhoneBox agent is unreachable.
            # In Mode 3 realtime handoff, never launch Path A single-turn WakeSpeechHelper.start().
            _launch_orb_activity(asr_mode=ASR_MODE_OFFICIAL_INTERCEPT if realtime_handoff else eff_mode)
        if force_front and (time.time() - _last_ops_assert_at >= 2.0):
            _last_ops_assert_at = 0.0
        _assert_takeover_ops_async()
    log_realtime_tl(
        "page_show_orb",
        epoch=_wake_epoch,
        uiMode=eff_ui,
        targetPage=target_page,
        usedPhonebox=used_phonebox_page,
        realtimeHandoff=realtime_handoff,
        costMs=int(max(0.0, (time.monotonic() - t_show) * 1000.0)),
    )
    return snap


def _ensure_orb_visible_for_thinking(
    *,
    use_adb: bool = True,
    asr_mode: str | None = None,
    force_front: bool = False,
    ui_mode: str | None = None,
    snap: dict[str, Any] | None = None,
    user_text: str = "",
    thinking_stage: str = "waiting_agent",
    thinking_started_at_ms: int = 0,
) -> None:
    """Keep or bring the orb page up directly in thinking state without flashing 'listening'/'我在'."""
    global _in_call, _last_ops_assert_at
    eff_mode = normalize_asr_mode(asr_mode) if asr_mode is not None else get_asr_mode()
    eff_ui = normalize_ui_mode(ui_mode) if ui_mode is not None else get_ui_mode()
    _cancel_hangup_timer()
    _in_call = True

    _sync_phonebox_pages_from_snapshot(snap)
    target_page = _get_phonebox_orb_page()
    used_phonebox_page = False
    if eff_ui == UI_MODE_PHONEBOX_PAGE or (eff_ui == UI_MODE_AUTO and eff_mode == ASR_MODE_OFFICIAL_INTERCEPT):
        if _is_on_phonebox_orb_page():
            used_phonebox_page = True
        else:
            used_phonebox_page = _try_phonebox_goto(target_page, countdown=0)
            if used_phonebox_page:
                _set_phonebox_current_page(target_page)
        if used_phonebox_page:
            if isinstance(snap, dict):
                _try_phonebox_push_orb_snapshot(snap, keep_orb=True)
            else:
                think_lbl = _get_thinking_label()
                _try_phonebox_push_orb(
                    "thinking",
                    think_lbl,
                    user_text,
                    thinking_stage=thinking_stage,
                    thinking_detail=think_lbl,
                    thinking_started_at_ms=thinking_started_at_ms,
                    keep_orb=True,
                )

    if use_adb:
        if used_phonebox_page:
            threading.Thread(target=_bring_phonebox_to_front, daemon=True).start()
        else:
            _launch_orb_activity(asr_mode=eff_mode)
        if force_front and (time.time() - _last_ops_assert_at >= 2.0):
            _last_ops_assert_at = 0.0
        _assert_takeover_ops_async()


def play_tts_on_device(
    audio_url: str,
    *,
    use_adb: bool = True,
    asr_mode: str = ASR_MODE_OFFICIAL_INTERCEPT,
    ui_mode: str | None = None,
    api_base: str | None = None,
) -> bool:
    """Play TTS audio_url via Android MediaPlayer (STREAM_ALARM) without AudioRecord.

    In phonebox_page mode, plays directly inside KioskKeepAliveService so the PhoneBox
    orb page stays cleanly visible without launching an overlay Activity.
    """
    cleaned = (audio_url or "").strip()
    if not cleaned or not _SAFE_AUDIO_URL_RE.match(cleaned):
        return False
    if not use_adb:
        return True
    eff_ui = normalize_ui_mode(ui_mode) if ui_mode is not None else get_ui_mode()
    if eff_ui == UI_MODE_PHONEBOX_PAGE:
        _play_tts_via_service(tts_audio_url=cleaned, service_origin=(api_base or API).rstrip("/"))
        return True
    target_page = _get_phonebox_orb_page()
    if eff_ui == UI_MODE_AUTO and (_is_on_phonebox_orb_page() or _try_phonebox_goto(target_page, countdown=0)):
        _set_phonebox_current_page(target_page)
        _play_tts_via_service(tts_audio_url=cleaned, service_origin=(api_base or API).rstrip("/"))
        return True
    _launch_orb_activity(asr_mode=asr_mode, tts_audio_url=cleaned)
    return True


def hangup_to_standby(
    *,
    use_adb: bool = True,
    api_base: str | None = None,
    force: bool = False,
    keep_mute_for_phonebox: bool | None = None,
    ui_mode: str | None = None,
    asr_mode: str | None = None,
    restore_mico_audio: bool = False,
) -> bool:
    global _in_call, _device_speech_active, _turn_complete, _last_hangup_at
    global _last_turn_reply_started_epoch, _last_turn_reply_text
    global _realtime_session_active, _realtime_session_epoch, _realtime_session_seen_non_idle
    global _realtime_handoff_pending_epoch, _device_local_duplex_owned
    t_hangup = time.monotonic()
    with _lock:
        if not force and _device_speech_active:
            log("hangup skipped: device speech session active")
            log_realtime_tl(
                "hangup_skipped",
                epoch=_wake_epoch,
                reason="device_speech_active",
            )
            return False
        was_realtime = _realtime_session_active
        was_native_duplex = _realtime_native_duplex_active
        captured_mic_epoch = _realtime_native_duplex_epoch or _realtime_mic_epoch
        hangup_epoch = captured_mic_epoch or _wake_epoch
        _realtime_session_active = False
        _realtime_session_epoch = -1
        _realtime_handoff_pending_epoch = -1
        _realtime_session_seen_non_idle = False
        _device_local_duplex_owned = False
    _cancel_hangup_timer()
    _cancel_reassert_timer()
    _cancel_wake_ack_mute_timer()
    _cancel_no_asr_timer()
    _cancel_realtime_call_route_timer()
    _cancel_realtime_native_resuppress_timer()
    _cancel_early_filler(reason="hangup_to_standby")
    _stop_realtime_session_monitor()
    log_realtime_tl(
        "hangup_standby",
        epoch=hangup_epoch,
        wasRealtime=was_realtime,
        wasNativeDuplex=was_native_duplex,
        force=force,
        useAdb=use_adb,
    )
    if was_native_duplex or was_realtime:
        stop_device_realtime_native_duplex(
            epoch=captured_mic_epoch, use_adb=use_adb, reason="hangup_to_standby"
        )
    _stop_realtime_mic_uplink(use_adb=use_adb, epoch=captured_mic_epoch)
    try:
        _resume_mivpm_after_realtime_mic(reason="realtime_session_end_captured")
    except Exception as exc:
        log(f"MiVpm resume failed: {exc}")
    if use_adb:
        _restore_official_record_audio("hangup_to_standby")
    with _lock:
        _in_call = False
        _device_speech_active = False
        _turn_complete = True
        _last_hangup_at = time.time()
        _last_turn_reply_started_epoch = -1
        _last_turn_reply_text = ""
    eff_mode = normalize_asr_mode(asr_mode) if asr_mode is not None else get_asr_mode()
    eff_ui = normalize_ui_mode(ui_mode) if ui_mode is not None else get_ui_mode()
    eff_restore_mico = bool(restore_mico_audio or was_realtime)
    hold_mute = keep_mute_for_phonebox
    if hold_mute is None:
        hold_mute = (
            eff_mode == ASR_MODE_OFFICIAL_INTERCEPT
            and not _realtime_keeps_mico_play_audio_ignored()
        )
    if is_official_alarm_active():
        hold_mute = False
    if use_adb and hold_mute:
        # Brief remute BEFORE PhoneBox resumes, then force-clear after a short cooldown
        # so subsequent wakes start consistently unmuted (deterministic '我在') and
        # micolauncher PLAY_AUDIO returns to 'allow' for official alarms/reminders.
        _suppress_phonebox_audio()
        try:
            _device_local_mute("hangup_before_phonebox")
            get_mute_guard().acquire_fast(reason="hangup_before_phonebox")
        except Exception as exc:
            log(f"hangup remute failed: {exc}")
        _schedule_post_tts_unmute(POST_TTS_PHONEBOX_MUTE_COOLDOWN_SECONDS)
    else:
        _cancel_post_tts_unmute_timer()
        if _mute_guard is not None or (use_adb and (eff_mode == ASR_MODE_OFFICIAL_INTERCEPT or eff_restore_mico)):
            _release_mute_guard("hangup_to_standby", force=True)
        if use_adb:
            if (
                _mute_guard is not None
                or eff_mode == ASR_MODE_OFFICIAL_INTERCEPT
                or eff_restore_mico
                or is_official_alarm_active()
            ):
                _device_local_restore("hangup_to_standby")
            if eff_mode == ASR_MODE_OFFICIAL_INTERCEPT or eff_restore_mico or is_official_alarm_active():
                _allow_mico_play_audio("hangup_to_standby")

    # PhoneBox page return: jump back to PhoneBox home page (aligned with PhoneBox idle return).
    # On-device local duplex already returns UI to standby/home — avoid double goto.
    phonebox_returned = False
    skip_pb_home: bool = bool(was_native_duplex)
    if eff_ui in (UI_MODE_PHONEBOX_PAGE, UI_MODE_AUTO) and not skip_pb_home:
        home_page = _get_phonebox_home_page()
        phonebox_returned = _try_phonebox_goto(home_page, countdown=0)
        if phonebox_returned:
            _set_phonebox_current_page(home_page)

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
        _bring_phonebox_to_front()
        if hold_mute:
            log(
                f"hangup -> PhoneBox (goto_home={phonebox_returned}) under mute cooldown "
                f"{POST_TTS_PHONEBOX_MUTE_COOLDOWN_SECONDS:.1f}s"
            )
        # Re-warm LX04 service so Mico UNWAKEUP force-stop does not leave us cold next wake.
        _schedule_ensure_process_warm(
            POST_HANGUP_PREWARM_DELAY_SECONDS,
            asr_mode=ASR_MODE_OFFICIAL_INTERCEPT if hold_mute else eff_mode,
            reason="post_hangup",
            ui_mode=eff_ui,
        )
    snap = set_orb("idle", "", api_base=api_base, tts_done=True)
    if eff_ui in (UI_MODE_PHONEBOX_PAGE, UI_MODE_AUTO):
        if isinstance(snap, dict):
            _try_phonebox_push_orb_snapshot(snap)
        else:
            _try_phonebox_push_orb("idle", "", "")
    log_realtime_tl(
        "hangup_done",
        epoch=hangup_epoch,
        phoneboxReturned=phonebox_returned,
        skipPhoneboxHome=skip_pb_home,
        holdMute=hold_mute,
        costMs=int(max(0.0, (time.monotonic() - t_hangup) * 1000.0)),
    )
    return True


def on_arbitration_won(
    *,
    asr_mode: str | None = None,
    api_base: str | None = None,
    use_adb: bool = True,
    ui_mode: str | None = None,
    wake_ack_mode: str | None = None,
) -> bool:
    """Handle fresh Xiaoai arbitration WON: reset stale state, apply wake-ack policy, show orb (or hand off to Mode 3)."""
    global _last_won, _last_hangup_at, _in_call, _device_speech_active, _turn_complete, _last_text, _last_at, _wake_epoch, _asr_received_epoch
    global _last_turn_reply_started_epoch, _last_turn_reply_text, _last_asr_source
    global _realtime_session_active, _realtime_session_epoch, _realtime_session_seen_non_idle
    global _realtime_handoff_pending_epoch, _realtime_native_duplex_active, _realtime_native_duplex_epoch
    global _realtime_mic_epoch, _realtime_session_started_at, _device_local_duplex_owned
    global _phonebox_orb_goto_in_flight
    now = time.time()
    with _lock:
        # Single-flight guard (Nabu lq0.java / pq0.java):
        # Secondary wake while a realtime call is active or starting MUST NOT tear down
        # MODE_IN_COMMUNICATION and re-enter it over a new native wake sound.
        if _realtime_session_active or (_realtime_handoff_pending_epoch >= 0 and _in_call):
            _last_won = now
            ignored_epoch = _wake_epoch
            log("arbitration WON ignored: realtime session already active/pending (single-flight)")
            secondary_rt = True
            debounced_ms = -1
        else:
            secondary_rt = False
            rt_configured = (
                _runtime_conversation_mode == REALTIME_CONVERSATION_MODE
                and bool(_runtime_realtime_handoff)
            )
            debounce_sec = REALTIME_WAKE_DEBOUNCE_SECONDS if rt_configured else 1.2
            if now - _last_won <= debounce_sec:
                debounced_ms = int(max(0.0, (now - _last_won) * 1000.0))
                ignored_epoch = _wake_epoch
                _last_won = now
                log_realtime_tl(
                    "arbitration_ignored",
                    epoch=ignored_epoch,
                    reason="debounce",
                    deltaMs=debounced_ms,
                )
                return False
            _last_won = now
            _last_hangup_at = 0.0
            _wake_epoch += 1
            _persist_wake_epoch(_wake_epoch)
            _asr_received_epoch = -1
            _last_turn_reply_started_epoch = -1
            _last_turn_reply_text = ""
            _last_asr_source = ""
            _in_call = True
            # Critical fix (Issue #3 #9): waking again from a stuck/orb state MUST clear stale
            # speech/dedup latches so the new round's ASR final is NEVER dropped or silenced!
            _device_speech_active = False
            _turn_complete = True
            _last_text = ""
            _last_at = 0.0
            _realtime_session_active = False
            _realtime_session_epoch = -1
            _realtime_handoff_pending_epoch = -1
            _realtime_session_seen_non_idle = False
            epoch = _wake_epoch
            cached_mode_missing = _runtime_conversation_mode is None

    if secondary_rt:
        log_realtime_tl(
            "arbitration_ignored",
            epoch=ignored_epoch,
            reason="realtime_active",
        )
        if use_adb and not is_official_alarm_active():
            try:
                _ignore_mico_play_audio("realtime_secondary_wake")
                _suppress_competing_playback()
            except Exception:
                pass
        return False

    global _last_native_player_suppress_at
    _last_native_player_suppress_at = 0.0
    _cancel_hangup_timer()
    cancelled_cooldown = _cancel_post_tts_unmute_timer()
    _cancel_wake_ack_mute_timer()
    _cancel_no_asr_timer()
    _cancel_warm_timer()
    _cancel_reassert_timer()
    _cancel_early_filler(reason="arb_won")
    _cancel_realtime_call_route_timer()
    _cancel_realtime_native_resuppress_timer()
    _stop_realtime_session_monitor()
    _stop_realtime_mic_uplink(use_adb=False)

    eff_mode = normalize_asr_mode(asr_mode) if asr_mode is not None else get_asr_mode()
    eff_ui = normalize_ui_mode(ui_mode) if ui_mode is not None else get_ui_mode()
    eff_wake_ack = normalize_wake_ack_mode(wake_ack_mode) if wake_ack_mode is not None else get_wake_ack_mode()
    log(
        f"arbitration WON -> orb (epoch={epoch} asr_mode={eff_mode} ui_mode={eff_ui} "
        f"wake_ack={eff_wake_ack})"
    )
    log_realtime_tl(
        "arbitration_won",
        epoch=epoch,
        asrMode=eff_mode,
        uiMode=eff_ui,
        wakeAck=eff_wake_ack,
    )

    # Resolve realtime mode BEFORE applying Path B wake-ack / master_mute policy so cold cache
    # never arms Path B's post_wake_ack master_mute timer for a realtime wake.
    handoff_will_start = is_realtime_handoff_enabled(
        api_base=api_base, allow_http_probe=cached_mode_missing
    )

    if handoff_will_start:
        with _lock:
            mic_factory_set_now = callable(_realtime_mic_uplink_factory)
            can_delegate_local_rt = (
                bool(use_adb)
                and not mic_factory_set_now
                and _device_local_wake_synced
                and _device_local_wake_active
                and _device_local_wake_doubao_ready
            )
            local_rt_seen = (
                (time.monotonic() - _last_device_local_duplex_at) <= 2.5
                or (
                    _last_device_local_wake_mode == REALTIME_CONVERSATION_MODE
                    and (time.monotonic() - _last_device_local_wake_at) <= 2.5
                )
            )
            if can_delegate_local_rt and not local_rt_seen:
                _device_local_wake_event.clear()

        if can_delegate_local_rt:
            if not local_rt_seen and DEVICE_LOCAL_WAKE_WAIT_SECONDS > 0:
                _device_local_wake_event.wait(timeout=DEVICE_LOCAL_WAKE_WAIT_SECONDS)
                with _lock:
                    local_rt_seen = (
                        (time.monotonic() - _last_device_local_duplex_at) <= 2.5
                        or (
                            _last_device_local_wake_mode == REALTIME_CONVERSATION_MODE
                            and (time.monotonic() - _last_device_local_wake_at) <= 2.5
                        )
                    )
            if local_rt_seen:
                with _lock:
                    speaker_ep = _last_device_local_duplex_epoch or _last_device_local_wake_epoch
                    local_ep = speaker_ep if speaker_ep > 0 else epoch
                    if local_ep > _wake_epoch:
                        _wake_epoch = local_ep
                    _realtime_session_active = True
                    _realtime_session_epoch = local_ep
                    _realtime_native_duplex_active = True
                    _realtime_native_duplex_epoch = local_ep
                    _realtime_mic_epoch = local_ep
                    _realtime_session_started_at = time.monotonic()
                    _realtime_handoff_pending_epoch = -1
                    _device_local_duplex_owned = True
                    _in_call = True
                    wake_policy = _device_local_wake_policy
                _cancel_wake_ack_mute_timer()
                log(
                    f"arbitration WON delegated to speaker-local realtime startup "
                    f"(epoch={local_ep} policy={wake_policy})"
                )
                log_realtime_tl(
                    "handoff_delegated_local",
                    epoch=local_ep,
                    wakePolicy=wake_policy,
                )
                if use_adb and not is_official_alarm_active():
                    def _bg_rt_delegated_suppress() -> None:
                        try:
                            _suppress_competing_playback()
                            _schedule_realtime_native_resuppress(
                                epoch=local_ep,
                                use_adb=True,
                                reason="realtime_local_delegated",
                            )
                            guard = get_mute_guard()
                            if cancelled_cooldown or getattr(guard, "_active", False):
                                _release_mute_guard("realtime_local_delegated_clean", force=True)
                                _device_local_restore("realtime_local_delegated_clean")
                        except Exception as exc:
                            log(f"realtime_local_delegated suppress failed: {exc}")

                    threading.Thread(
                        target=_bg_rt_delegated_suppress,
                        name=f"lx04-rt-delegated-suppress-{local_ep}",
                        daemon=True,
                    ).start()
                return True

        _mark_realtime_handoff_pending(epoch)
        prefetched_bootstrap: tuple[threading.Event, list[dict[str, Any] | None]] | None = None
        if use_adb:
            with _lock:
                mic_factory_set_now = callable(_realtime_mic_uplink_factory)
            prefetch_origin = _device_reachable_service_origin(api_base) if not mic_factory_set_now else ""
            if prefetch_origin:
                pf_done = threading.Event()
                pf_holder: list[dict[str, Any] | None] = []
                prefetched_bootstrap = (pf_done, pf_holder)

                def _prefetch_duplex_bootstrap() -> None:
                    try:
                        res_bs = api_json(
                            "/api/realtime/device/duplex-bootstrap",
                            {"service_origin": prefetch_origin},
                            api_base=api_base,
                            timeout=8.0,
                        )
                        pf_holder.append(res_bs if isinstance(res_bs, dict) else None)
                    except Exception as exc:
                        log(f"realtime duplex bootstrap prefetch unavailable (epoch={epoch}): {exc}")
                        pf_holder.append(None)
                    finally:
                        pf_done.set()

                threading.Thread(
                    target=_prefetch_duplex_bootstrap,
                    name=f"lx04-rt-bootstrap-{epoch}",
                    daemon=True,
                ).start()

        # Fallback bridge-driven realtime path: suppress competing playback once, then launch
        # UI page switch (show_orb) and voice handoff (start_realtime_handoff_session) IN PARALLEL
        # with zero ordering dependency between UI and Doubao connection.
        suppressed_here = False
        if use_adb and not is_official_alarm_active():
            _suppress_competing_playback()
            suppressed_here = True
            _schedule_realtime_native_resuppress(
                epoch=epoch,
                use_adb=use_adb,
                reason="realtime_arb_won",
            )
            try:
                guard = get_mute_guard()
                if cancelled_cooldown or getattr(guard, "_active", False):
                    _release_mute_guard("realtime_arb_won_clean", force=True)
                    _device_local_restore("realtime_arb_won_clean")
            except Exception as exc:
                log(f"realtime_arb_won unmute clean failed: {exc}")

        _cancel_wake_ack_mute_timer()
        t_parallel = time.monotonic()
        ui_done = threading.Event()
        ui_holder: list[dict[str, Any] | None] = []

        def _parallel_show_orb() -> None:
            global _phonebox_orb_goto_in_flight
            try:
                ui_holder.append(
                    show_orb(
                        use_adb=use_adb,
                        api_base=api_base,
                        asr_mode=eff_mode,
                        force_front=True,
                        ui_mode=eff_ui,
                    )
                )
            except Exception as exc:
                log(f"parallel show_orb failed (epoch={epoch}): {exc}")
                ui_holder.append(None)
            finally:
                with _lock:
                    _phonebox_orb_goto_in_flight = False
                ui_done.set()

        with _lock:
            _phonebox_orb_goto_in_flight = True
        ui_thread = threading.Thread(
            target=_parallel_show_orb,
            name=f"lx04-rt-ui-{epoch}",
            daemon=True,
        )
        ui_thread.start()

        log_realtime_tl(
            "handoff_enter",
            epoch=epoch,
            prefetched=prefetched_bootstrap is not None,
            parallelUi=True,
            showOrbMs=0,
        )
        start_realtime_handoff_session(
            epoch=epoch,
            api_base=api_base,
            use_adb=use_adb,
            ui_mode=eff_ui,
            asr_mode=eff_mode,
            prefetched_bootstrap=prefetched_bootstrap,
            competing_already_suppressed=suppressed_here,
        )
        ui_done.wait(timeout=5.0)
        log_realtime_tl(
            "handoff_parallel_joined",
            epoch=epoch,
            elapsedMs=int(max(0.0, (time.monotonic() - t_parallel) * 1000.0)),
            uiDone=ui_done.is_set(),
        )
        if use_adb:
            def _bg_wakeup_rt() -> None:
                try:
                    adb("shell", "input", "keyevent", "KEYCODE_WAKEUP")
                    adb("shell", "wm", "dismiss-keyguard")
                except Exception:
                    pass

            threading.Thread(target=_bg_wakeup_rt, name=f"lx04-wakeup-{epoch}", daemon=True).start()
        return True

    # Turn-based (onebot) or unresolved mode path
    if eff_mode == ASR_MODE_OFFICIAL_INTERCEPT and use_adb:
        if eff_wake_ack == WAKE_ACK_MODE_SUPPRESS:
            _engage_official_mute("arb_won", use_adb=use_adb)
        else:
            # Path B deterministic policy (allow_short):
            # Keep speaker unmuted and micolauncher PLAY_AUDIO=allow so short official '我在'
            # plays cleanly as instant wake feedback, then mute after WAKE_ACK_GRACE_SECONDS
            # (before official cloud NLP/Speak starts).
            try:
                guard = get_mute_guard()
                if cancelled_cooldown or getattr(guard, "_active", False):
                    _release_mute_guard("wake_ack_allow_short", force=True)
                    _device_local_restore("wake_ack_allow_short")
                    _allow_mico_play_audio("wake_ack_allow_short")
            except Exception as exc:
                log(f"wake_ack_allow_short unmute check failed: {exc}")
            _schedule_wake_ack_mute(WAKE_ACK_GRACE_SECONDS, epoch=epoch, use_adb=use_adb)

    with _lock:
        can_delegate_local_turn = (
            bool(use_adb)
            and _device_local_wake_synced
            and _device_local_wake_active
            and _device_local_wake_mode == "onebot"
        )
        local_turn_seen = (
            _last_device_local_wake_mode == "onebot"
            and (time.monotonic() - _last_device_local_wake_at) <= 2.5
        )
        if can_delegate_local_turn and not local_turn_seen:
            _device_local_wake_event.clear()

    if can_delegate_local_turn and not local_turn_seen and DEVICE_LOCAL_WAKE_WAIT_SECONDS > 0:
        _device_local_wake_event.wait(timeout=min(0.20, DEVICE_LOCAL_WAKE_WAIT_SECONDS))
        with _lock:
            local_turn_seen = (
                _last_device_local_wake_mode == "onebot"
                and (time.monotonic() - _last_device_local_wake_at) <= 2.5
            )

    if can_delegate_local_turn and local_turn_seen:
        log(f"turn wake UI/local-prep delegated to speaker (epoch={epoch} asr_mode={eff_mode})")
        log_realtime_tl(
            "turn_wake_delegated_local",
            epoch=epoch,
            asrMode=eff_mode,
            wakePolicy=_device_local_wake_policy,
        )
        threading.Thread(
            target=lambda: set_orb("listening", "我在", api_base=api_base, keep_orb=True),
            name=f"lx04-turn-orb-{epoch}",
            daemon=True,
        ).start()
        _clear_realtime_handoff_pending(epoch=epoch)
        _cancel_realtime_native_resuppress_timer()
        if _mivpm_paused_for_realtime and use_adb:
            try:
                _resume_mivpm_after_realtime_mic(reason="arb_won_local_turn")
            except Exception as exc:
                log(f"MiVpm resume failed (arb_won_local_turn): {exc}")
        if eff_mode == ASR_MODE_OFFICIAL_INTERCEPT and WAKE_NO_ASR_TIMEOUT_SECONDS > 0:
            _schedule_no_asr_hangup(
                WAKE_NO_ASR_TIMEOUT_SECONDS,
                epoch=epoch,
                use_adb=use_adb,
                api_base=api_base,
                ui_mode=eff_ui,
                asr_mode=eff_mode,
            )
        return True

    # Fallback bridge-driven UI switch when speaker local wake is inactive/unsynced.
    t_show_orb = time.monotonic()
    orb_snap = show_orb(
        use_adb=use_adb,
        api_base=api_base,
        asr_mode=eff_mode,
        force_front=True,
        ui_mode=eff_ui,
    )

    if is_realtime_handoff_enabled(orb_snapshot=orb_snap, api_base=api_base):
        log_realtime_tl(
            "handoff_enter",
            epoch=epoch,
            prefetched=False,
            parallelUi=False,
            showOrbMs=int(max(0.0, (time.monotonic() - t_show_orb) * 1000.0)),
        )
        _cancel_wake_ack_mute_timer()
        _mark_realtime_handoff_pending(epoch)
        start_realtime_handoff_session(
            epoch=epoch,
            api_base=api_base,
            use_adb=use_adb,
            ui_mode=eff_ui,
            asr_mode=eff_mode,
            prefetched_bootstrap=None,
        )
    else:
        _clear_realtime_handoff_pending(epoch=epoch)
        _cancel_realtime_native_resuppress_timer()
        # Not a realtime handoff: any MiVpm freeze left from a prior session ends now.
        if _mivpm_paused_for_realtime and use_adb:
            try:
                _resume_mivpm_after_realtime_mic(reason="arb_won_no_handoff")
            except Exception as exc:
                log(f"MiVpm resume failed (arb_won): {exc}")
        if eff_mode == ASR_MODE_OFFICIAL_INTERCEPT and WAKE_NO_ASR_TIMEOUT_SECONDS > 0:
            _schedule_no_asr_hangup(
                WAKE_NO_ASR_TIMEOUT_SECONDS,
                epoch=epoch,
                use_adb=use_adb,
                api_base=api_base,
                ui_mode=eff_ui,
                asr_mode=eff_mode,
            )

    if use_adb:
        def _bg_wakeup_turn() -> None:
            try:
                adb("shell", "input", "keyevent", "KEYCODE_WAKEUP")
                adb("shell", "wm", "dismiss-keyguard")
            except Exception:
                pass

        threading.Thread(target=_bg_wakeup_turn, name=f"lx04-wakeup-{epoch}", daemon=True).start()
    return True


def on_agent_turn_complete(
    *,
    use_adb: bool = True,
    api_base: str | None = None,
    ui_mode: str | None = None,
    asr_mode: str | None = None,
    reason: str = "agent_done",
) -> str:
    """Handle an explicit backend agent turn-complete signal.

    - If TTS audio is still playing, do NOT interrupt it; normal hangup runs on `tts_play completed`.
    - If TTS already finished (or no audio was played) while still in call, schedule hangup now.
    """
    global _turn_complete
    with _lock:
        _turn_complete = True
        in_call = _in_call
        speech_active = _device_speech_active
    if not in_call:
        return "idle"
    if speech_active:
        log(f"agent turn_complete ({reason}) received during TTS playback -> deferring hangup until tts_play completed")
        return "awaiting_tts_done"
    log(f"agent turn_complete ({reason}) received after speech/wait -> scheduling hangup")
    _schedule_hangup(
        POST_TTS_HANGUP_DELAY_SECONDS,
        use_adb=use_adb,
        api_base=api_base,
        force=True,
        ui_mode=ui_mode,
        asr_mode=asr_mode,
    )
    return "hangup_scheduled"


def handle_wake_speech_event(
    ws_msg: str,
    *,
    use_adb: bool = True,
    api_base: str | None = None,
) -> str:
    """Mirror Lx04WakeSpeech logcat lines and manage orb hangup safely around active speech."""
    global _device_speech_active, _filler_speech_active
    log(f"device speech: {ws_msg}")

    if is_realtime_session_active():
        if any(marker in ws_msg for marker in _ACTIVE_SPEECH_MARKERS):
            with _lock:
                _device_speech_active = True
            return "realtime_active"
        if any(marker in ws_msg for marker in _TTS_DONE_MARKERS) or "stopPlaybackOnly()" in ws_msg or "stop() sessionSeq=" in ws_msg:
            with _lock:
                _device_speech_active = False
            return "realtime_playback_done"
        if "realtime_mic" in ws_msg:
            return "realtime_mic"
        return "realtime_info"

    # Early filler audio completion/start MUST NOT look like formal reply completion:
    # stay in thinking orb, never go idle, and never hang up.
    if is_early_filler_audio_url(ws_msg):
        if any(marker in ws_msg for marker in _ACTIVE_SPEECH_MARKERS):
            with _lock:
                _filler_speech_active = True
            return "filler_active"
        if any(marker in ws_msg for marker in _TTS_DONE_MARKERS):
            with _lock:
                _filler_speech_active = False
            _early_feedback_controller.mark_filler_finished()
            log("early filler playback completed -> staying in thinking orb")
            return "filler_completed"
        return "filler_info"

    if any(marker in ws_msg for marker in _ACTIVE_SPEECH_MARKERS):
        with _lock:
            _device_speech_active = True
        _cancel_hangup_timer()
        if "proactive_orb show" in ws_msg or "proactive_speak start" in ws_msg:
            _cancel_post_tts_unmute_timer()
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
            turn_done = _turn_complete
        if not turn_done:
            return "awaiting_turn_complete"
        _schedule_hangup(8.0, use_adb=use_adb, api_base=api_base)
        return "completed_hangup"

    if any(marker in ws_msg for marker in _TTS_DONE_MARKERS):
        with _lock:
            _device_speech_active = False
            was_in_call = _in_call
            turn_done = _turn_complete
        if get_asr_mode() == ASR_MODE_OFFICIAL_INTERCEPT and was_in_call and not turn_done:
            # Backend agent has NOT signaled turn_complete yet: stay in thinking orb,
            # do NOT hang up after the first segment, and rely on total timeout fallback.
            log("tts_play completed before agent turn_complete -> staying in thinking orb (awaiting end signal)")
            if use_adb and not is_official_alarm_active():
                _engage_official_mute("awaiting_turn_complete", use_adb=use_adb)
            wait_snap = set_orb(
                "thinking",
                "继续处理中…",
                api_base=api_base,
                thinking_stage="waiting_agent",
                thinking_detail="继续处理中…",
                keep_orb=True,
            )
            eff_ui = get_ui_mode()
            if eff_ui in (UI_MODE_PHONEBOX_PAGE, UI_MODE_AUTO):
                _ensure_phonebox_idle_for_duration(TURN_INCOMPLETE_MAX_WAIT_SECONDS + 30.0)
                if isinstance(wait_snap, dict):
                    _try_phonebox_push_orb_snapshot(wait_snap, keep_orb=True)
                else:
                    _try_phonebox_push_orb(
                        "thinking",
                        "继续处理中…",
                        thinking_stage="waiting_agent",
                        thinking_detail="继续处理中…",
                        keep_orb=True,
                    )
            _schedule_hangup(
                max(5.0, float(TURN_INCOMPLETE_MAX_WAIT_SECONDS)),
                use_adb=use_adb,
                api_base=api_base,
                force=True,
                keep_mute_for_phonebox=True,
            )
            return "awaiting_turn_complete"

        _notify_server_tts_done(api_base=api_base, reason="tts_done_logcat")
        if get_asr_mode() == ASR_MODE_OFFICIAL_INTERCEPT:
            if not was_in_call:
                # Proactive APK announcement (no official XiaoAi wake): do NOT remute
                # master_mute or suppress micolauncher (preserves aeed8ba alarm policy).
                _schedule_hangup(
                    POST_TTS_HANGUP_DELAY_SECONDS,
                    use_adb=use_adb,
                    api_base=api_base,
                    force=True,
                    keep_mute_for_phonebox=False,
                )
            else:
                # Inbound wake turn finished; remute briefly so buffered official/PhoneBox
                # audio cannot start during the gap before hangup (unless an alarm is active).
                if use_adb and not is_official_alarm_active():
                    _suppress_phonebox_audio()
                    try:
                        _device_local_mute("tts_done_remute")
                        guard = get_mute_guard()
                        acquire_fn = getattr(guard, "acquire_fast", None) or guard.acquire
                        acquire_fn(reason="tts_done_remute")
                    except Exception as exc:
                        log(f"tts_done remute failed: {exc}")
                _schedule_hangup(
                    POST_TTS_HANGUP_DELAY_SECONDS,
                    use_adb=use_adb,
                    api_base=api_base,
                    force=True,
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


def _wait_for_chat_result(
    chat_fut: Future,
    *,
    text: str,
    turn_epoch: int,
    wait_started_ms: int,
    t_final: float,
    eff_mode: str,
    eff_ui: str,
    use_adb: bool,
    mute_active: bool,
    think_snap: dict[str, Any] | None,
) -> dict[str, Any]:
    """Wait for /api/chat future with periodic thinking heartbeat, PhoneBox keepalive, and mute watchdog bumps."""
    deadline = time.monotonic() + max(0.05, float(CHAT_WAIT_TIMEOUT_SECONDS))
    hb_interval = max(0.02, float(CHAT_THINKING_HEARTBEAT_SECONDS))
    pb_interval = max(0.02, float(CHAT_PHONEBOX_KEEPALIVE_INTERVAL_SECONDS))
    mute_interval = max(0.02, float(CHAT_DEVICE_MUTE_BUMP_INTERVAL_SECONDS))
    last_hb = time.monotonic()
    last_pb = last_hb
    last_mute = last_hb
    step = min(hb_interval, pb_interval, mute_interval)

    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise FuturesTimeoutError(f"chat wait timed out after {CHAT_WAIT_TIMEOUT_SECONDS:.0f}s")
        try:
            return chat_fut.result(timeout=min(remaining, step))
        except FuturesTimeoutError:
            now_m = time.monotonic()
            with _lock:
                superseded = (turn_epoch != _wake_epoch) or (not _in_call)
            if superseded:
                continue
            elapsed_s = max(0.0, time.perf_counter() - t_final)

            if now_m - last_hb >= hb_interval:
                last_hb = now_m
                if eff_ui in (UI_MODE_PHONEBOX_PAGE, UI_MODE_AUTO):
                    if isinstance(think_snap, dict):
                        _try_phonebox_push_orb_snapshot(think_snap, keep_orb=True)
                    else:
                        think_lbl = _get_thinking_label()
                        _try_phonebox_push_orb(
                            "thinking",
                            think_lbl,
                            text,
                            thinking_stage="waiting_agent",
                            thinking_detail="回复较长，请稍候…" if elapsed_s >= 12.0 else think_lbl,
                            thinking_started_at_ms=wait_started_ms,
                            keep_orb=True,
                        )

            if now_m - last_pb >= pb_interval:
                last_pb = now_m
                if eff_ui in (UI_MODE_PHONEBOX_PAGE, UI_MODE_AUTO):
                    _ensure_phonebox_idle_for_duration(elapsed_s + max(60.0, float(CHAT_WAIT_TIMEOUT_SECONDS)))
                    # Never re-goto while already on laoai-orb (or when page is unknown): re-calling
                    # /api/goto/laoai-orb reloads the entire Custom HTML page and causes a visible flash.
                    # Only goto back to orb when confirmed to have left orb (e.g. returned to home).
                    if _is_confirmed_off_orb_page():
                        target_page = _get_phonebox_orb_page()
                        if _try_phonebox_goto(target_page, countdown=0):
                            _set_phonebox_current_page(target_page)

            if now_m - last_mute >= mute_interval:
                last_mute = now_m
                with _lock:
                    filler_playing_now = _filler_speech_active
                if (
                    eff_mode == ASR_MODE_OFFICIAL_INTERCEPT
                    and use_adb
                    and mute_active
                    and not filler_playing_now
                    and not is_official_alarm_active()
                ):
                    try:
                        guard = get_mute_guard()
                        bump_fn = getattr(guard, "bump_watchdog", None)
                        if callable(bump_fn):
                            bump_fn(reason="chat_wait_keepalive")
                    except Exception as exc:
                        log(f"chat_wait mute watchdog bump failed: {exc}")
                    _device_local_mute("chat_wait_keepalive")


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
    ui_mode: str | None = None,
) -> dict[str, Any] | None:
    global _last_text, _last_at, _last_text_epoch, _asr_received_epoch, _device_speech_active, _filler_speech_active, _turn_complete, _query_in_flight_text
    global _last_turn_reply_started_epoch, _last_turn_reply_text, _last_asr_source, _active_filler_turn_gen
    text = text.strip().strip('"')
    if not text:
        return None
    if not bypass_dedup and is_realtime_session_active():
        log(f"handle_query skipped while Mode 3 realtime session active ({asr_source}): {text}")
        return None

    eff_mode = normalize_asr_mode(asr_mode) if asr_mode is not None else get_asr_mode()
    eff_ui = normalize_ui_mode(ui_mode) if ui_mode is not None else get_ui_mode()
    eff_hold = normalize_mute_hold_mode(mute_hold_mode) if mute_hold_mode is not None else get_mute_hold_mode()
    now = time.time()
    # Normalize lightly so "今日天气" / "今日天气。" still collide within the SAME wake epoch
    # or while the same reply is still playing / not yet hung up.
    dedup_key = _TRAILING_PUNCT_RE.sub("", text)
    with _lock:
        if not bypass_dedup:
            same_epoch = _last_text_epoch == _wake_epoch
            last_key = _TRAILING_PUNCT_RE.sub("", _last_text)
            reply_key = _TRAILING_PUNCT_RE.sub("", _last_turn_reply_text)
            same_recent = (
                same_epoch
                and bool(dedup_key)
                and dedup_key == last_key
                and now - _last_at < ASR_FINAL_DEDUP_SECONDS
            )
            same_in_flight = bool(_query_in_flight_text) and dedup_key == _TRAILING_PUNCT_RE.sub(
                "", _query_in_flight_text
            )
            same_active_speech = (
                _device_speech_active
                and bool(dedup_key)
                and (dedup_key == last_key or dedup_key == reply_key)
            )
            same_unhung_reply = (
                _in_call
                and _last_turn_reply_started_epoch == _wake_epoch
                and bool(dedup_key)
                and (dedup_key == last_key or dedup_key == reply_key)
            )
            same_epoch_in_call = (
                same_epoch
                and _in_call
                and bool(dedup_key)
                and dedup_key == last_key
            )
            if same_recent or same_in_flight or same_active_speech or same_unhung_reply or same_epoch_in_call:
                log(
                    f"ASR final deduped ({asr_source}): {text} "
                    f"(recent={same_recent} in_flight={same_in_flight} "
                    f"active_speech={same_active_speech} unhung_reply={same_unhung_reply} "
                    f"same_epoch_in_call={same_epoch_in_call} "
                    f"epoch={_wake_epoch} window={ASR_FINAL_DEDUP_SECONDS:.0f}s)"
                )
                return None
        _last_text, _last_at, _last_text_epoch = text, now, _wake_epoch
        _asr_received_epoch = _wake_epoch
        _last_asr_source = asr_source
        _query_in_flight_text = text
        _turn_complete = False
        turn_epoch = _wake_epoch

    _cancel_hangup_timer()
    _cancel_wake_ack_mute_timer()
    _cancel_no_asr_timer()
    log(f"ASR final ({asr_source}, mode={eff_mode}, ui={eff_ui}, epoch={turn_epoch}): {text}")
    t_final = time.perf_counter()

    # Early visual feedback FIRST (fast local HTTP ~ms) so the orb enters thinking immediately
    # without waiting for ADB mute calls or /api/chat.
    wait_started_ms = int(time.time() * 1000)
    think_label = _get_thinking_label()
    ef_turn = _early_feedback_controller.begin_turn(
        text,
        stage="waiting_agent",
        thinking_label=think_label,
        salt=turn_epoch,
    )
    with _lock:
        _active_filler_turn_gen = ef_turn.generation
    think_snap = set_orb(
        "thinking",
        think_label,
        api_base=api_base,
        user_text=text,
        turn_source=asr_source,
        thinking_stage="waiting_agent",
        thinking_detail=think_label,
        thinking_started_at_ms=wait_started_ms,
        keep_orb=True,
    )
    # Refresh label in case /api/orb/state returned a customized display.thinking_label.
    think_label = _get_thinking_label()

    # Optional Jev pre-reply routing (strictly opt-in: runs ONLY when enabled AND key configured;
    # executes in parallel with ADB mute + /api/chat and NEVER blocks thinking animation or chat).
    route_fut: Future | None = None
    if eff_mode == ASR_MODE_OFFICIAL_INTERCEPT and is_reply_router_active():
        route_fut = _ROUTE_EXECUTOR.submit(
            fetch_reply_route,
            text,
            api_base=api_base,
        )

    # Path B single-channel: ensure official NLP/Speak is muted immediately (may already be muted
    # by post_wake_ack timer after short '我在'), then submit chat immediately.
    # Official alarms/reminders take priority: never re-mute/ignore micolauncher while an alarm fires.
    mute_active = False
    if eff_mode == ASR_MODE_OFFICIAL_INTERCEPT and use_adb and eff_hold != MUTE_HOLD_DISABLED:
        if is_official_alarm_active():
            log(f"official alarm active -> skip official NLP mute on asr_final:{asr_source}")
        else:
            _device_local_mute(f"asr_final:{asr_source}")
            _ignore_mico_play_audio(f"asr_final:{asr_source}")
            guard = get_mute_guard()
            acquire_fn = getattr(guard, "acquire_fast", None) or guard.acquire
            mute_res = acquire_fn(reason=f"asr_final:{asr_source}")
            mute_active = mute_res.ok
            _cancel_post_tts_unmute_timer()
            threading.Thread(
                target=lambda: (_suppress_competing_playback(), None),
                name="lx04-suppress",
                daemon=True,
            ).start()

    _ensure_orb_visible_for_thinking(
        use_adb=use_adb,
        asr_mode=eff_mode,
        force_front=(eff_mode == ASR_MODE_OFFICIAL_INTERCEPT),
        ui_mode=eff_ui,
        snap=think_snap,
        user_text=text,
        thinking_stage="waiting_agent",
        thinking_started_at_ms=wait_started_ms,
    )
    if eff_mode == ASR_MODE_OFFICIAL_INTERCEPT and use_adb and eff_ui == UI_MODE_KIOSK_ACTIVITY:
        _schedule_orb_front_reassert(0.4, asr_mode=eff_mode)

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

    # Optional host-side short filler speech in parallel with /api/chat (device STREAM_ALARM path only,
    # never PC speakers, guarded by ef_turn.generation so formal TTS can never be stolen).
    ef_cfg = _early_feedback_controller.config
    if eff_mode == ASR_MODE_OFFICIAL_INTERCEPT and ef_cfg.enabled and ef_cfg.speak_filler:
        def _prepare_filler_play(_clip: FillerAudioClip) -> bool:
            if not _early_feedback_controller.is_generation_active(ef_turn.generation):
                return False
            with _lock:
                if turn_epoch != _wake_epoch or not _in_call or _device_speech_active:
                    return False
            if use_adb and not is_official_alarm_active():
                _suppress_competing_playback()
                _device_local_restore("before_early_filler")
                try:
                    _ensure_mute_guard_unmuted(
                        "before_early_filler",
                        settle_seconds=UNMUTE_SETTLE_SECONDS,
                    )
                except Exception as exc:
                    log(f"ensure_unmuted before early filler failed: {exc}")
                    try:
                        _release_mute_guard("before_early_filler", force=True)
                    except Exception:
                        pass
            return _early_feedback_controller.is_generation_active(ef_turn.generation)

        def _play_filler(clip: FillerAudioClip) -> bool:
            global _filler_speech_active
            with _lock:
                if turn_epoch != _wake_epoch or not _in_call or _device_speech_active:
                    return False
                _filler_speech_active = True
            ok = play_tts_on_device(
                clip.audio_url,
                use_adb=use_adb,
                asr_mode=eff_mode,
                ui_mode=eff_ui,
                api_base=api_base,
            )
            if ok:
                log(
                    f"early filler played (gen={ef_turn.generation} phrase={clip.phrase!r} "
                    f"audio={clip.audio_url} dur_ms={clip.duration_ms})"
                )
            else:
                with _lock:
                    _filler_speech_active = False
            return ok

        def _stop_filler() -> None:
            global _filler_speech_active
            with _lock:
                _filler_speech_active = False
            if use_adb:
                _stop_tts_via_service()

        def _schedule_filler_now(wait_ms_override: int | None = None) -> None:
            _early_feedback_controller.schedule_filler(
                ef_turn,
                synth_fn=lambda _phrase: fetch_early_filler(text, salt=turn_epoch, api_base=api_base),
                prepare_play_fn=_prepare_filler_play if use_adb else None,
                play_fn=_play_filler,
                stop_fn=_stop_filler,
                wait_ms=wait_ms_override,
            )

        if route_fut is None:
            _schedule_filler_now()
        else:
            def _decide_filler_with_router() -> None:
                with _lock:
                    router_budget_ms = int(_runtime_reply_router_timeout_ms)
                decision: dict[str, Any] | None = None
                try:
                    decision = route_fut.result(timeout=max(0.1, router_budget_ms / 1000.0 + 0.15))
                except Exception:
                    decision = None
                if not _early_feedback_controller.is_generation_active(ef_turn.generation):
                    return
                elapsed_ms = int((time.perf_counter() - t_final) * 1000)
                remaining_wait_ms = max(0, int(ef_cfg.min_expected_wait_ms) - elapsed_ms)
                if not isinstance(decision, dict) or decision.get("degraded", True):
                    reason = str((decision or {}).get("degrade_reason") or "route_timeout_or_error")
                    lat_ms = int((decision or {}).get("latency_ms") or elapsed_ms)
                    log(
                        f"reply_router degraded (reason={reason} latency_ms={lat_ms}) "
                        "-> fallback early_feedback"
                    )
                    _schedule_filler_now(wait_ms_override=remaining_wait_ms)
                    return
                route_label = str(decision.get("route") or "").strip()
                lat_ms = int(decision.get("latency_ms") or elapsed_ms)
                conf = decision.get("confidence")
                conf_s = f"{float(conf):.2f}" if isinstance(conf, (int, float)) else "-"
                if route_label == "fast_reply":
                    # V1 policy: no separate answer source; skip filler and wait directly for backend.
                    log(
                        f"reply_router route=fast_reply conf={conf_s} latency_ms={lat_ms} "
                        "-> skip filler (wait backend)"
                    )
                    return
                if route_label == "silent_think":
                    log(
                        f"reply_router route=silent_think conf={conf_s} latency_ms={lat_ms} "
                        "-> skip filler (keep thinking)"
                    )
                    return
                if route_label == "filler_then_deep":
                    log(
                        f"reply_router route=filler_then_deep conf={conf_s} latency_ms={lat_ms} "
                        f"-> schedule filler (wait_ms={remaining_wait_ms})"
                    )
                    _schedule_filler_now(wait_ms_override=remaining_wait_ms)
                    return
                log(
                    f"reply_router unknown_label latency_ms={lat_ms} -> fallback early_feedback"
                )
                _schedule_filler_now(wait_ms_override=remaining_wait_ms)

            threading.Thread(
                target=_decide_filler_with_router,
                name=f"lx04-route-filler-{ef_turn.generation}",
                daemon=True,
            ).start()
    res: dict[str, Any] | None = None
    audio_url = ""
    soft_wait_active = False
    turn_complete = True
    try:
        res = _wait_for_chat_result(
            chat_fut,
            text=text,
            turn_epoch=turn_epoch,
            wait_started_ms=wait_started_ms,
            t_final=t_final,
            eff_mode=eff_mode,
            eff_ui=eff_ui,
            use_adb=use_adb,
            mute_active=mute_active,
            think_snap=think_snap,
        )
        reply_text = str(res.get("reply_text") or "")
        audio_url = str(res.get("audio_url") or "").strip()
        audio_duration_ms = int(res.get("audio_duration_ms") or 0)
        turn_complete = bool(res.get("turn_complete", True))
        if res.get("cancelled") or str(res.get("reply_source") or "") == "user_stopped":
            stop_active_turn_on_bridge(
                reason=str(res.get("reply_source") or "user_stopped"),
                use_adb=use_adb,
                api_base=api_base,
                reset_orb_idle=False,
            )
            return res
        if res.get("handled") is False and res.get("error") and not audio_url:
            raise RuntimeError(str(res.get("error")))
        with _lock:
            _turn_complete = turn_complete
        chat_s = time.perf_counter() - t_final
        seg_count = int(res.get("tts_seg_count") or len(res.get("audio_segments") or []) or 0)
        first_seg_ms = int(res.get("tts_first_seg_ms") or 0)
        total_synth_ms = int(res.get("tts_total_synth_ms") or 0)
        log(
            f"OneBot ok src={res.get('reply_source')} reply={reply_text[:100]} "
            f"audio={audio_url or 'none'} dur_ms={audio_duration_ms} chat_wait_s={chat_s:.2f} "
            f"turn_complete={turn_complete} "
            f"tts={res.get('tts_provider','')} seg_count={seg_count} "
            f"tts_first_seg_ms={first_seg_ms} tts_total_synth_ms={total_synth_ms} "
            f"tts_concat={res.get('tts_concat_used')}"
        )

        if eff_mode == ASR_MODE_OFFICIAL_INTERCEPT and audio_url:
            # Cancel/stop any pending or playing early filler strictly BEFORE formal TTS starts.
            filler_stopped = _cancel_early_filler(
                turn_gen=ef_turn.generation,
                for_formal=True,
                reason="formal_tts_ready",
            )
            if filler_stopped and use_adb and FILLER_STOP_SETTLE_SECONDS > 0:
                # Let ACTION_STOP_TTS finish releasing MediaPlayer / audio focus before formal TTS starts.
                time.sleep(FILLER_STOP_SETTLE_SECONDS)
            fallback_sec = _compute_tts_hangup_fallback_seconds(audio_duration_ms)
            wait_ceiling = (
                fallback_sec
                if turn_complete
                else max(fallback_sec, float(TURN_INCOMPLETE_MAX_WAIT_SECONDS))
            )
            if eff_ui in (UI_MODE_PHONEBOX_PAGE, UI_MODE_AUTO):
                _ensure_phonebox_idle_for_duration(chat_s + wait_ceiling)

            # LX04 master_mute also silences STREAM_ALARM. Unmute + verify/settle before our reply;
            # stock Speak stays held by micolauncher PLAY_AUDIO=ignore + ScrollText suppress.
            if use_adb:
                _suppress_competing_playback()
                _device_local_restore("before_our_tts_audible")
                try:
                    _ensure_mute_guard_unmuted(
                        "before_our_tts_audible",
                        settle_seconds=UNMUTE_SETTLE_SECONDS,
                    )
                except Exception as exc:
                    log(f"ensure_unmuted before TTS failed: {exc}")
                    try:
                        _release_mute_guard("before_our_tts_audible", force=True)
                    except Exception:
                        pass
                    if UNMUTE_SETTLE_SECONDS > 0:
                        time.sleep(UNMUTE_SETTLE_SECONDS)
            log("single_channel: unmute+settle for STREAM_ALARM reply (stock Speak held by appops)")
            with _lock:
                _device_speech_active = True
                _last_turn_reply_started_epoch = turn_epoch
                _last_turn_reply_text = text
            started_ms = int(time.time() * 1000)
            speak_snap = set_orb(
                "speaking",
                reply_text,
                api_base=api_base,
                user_text=payload,
                turn_source=asr_source,
                audio_url=audio_url,
                tts_started_at_ms=started_ms,
                tts_duration_ms=audio_duration_ms,
                keep_orb=True,
            )
            if eff_ui in (UI_MODE_PHONEBOX_PAGE, UI_MODE_AUTO):
                if isinstance(speak_snap, dict):
                    _try_phonebox_push_orb_snapshot(speak_snap, keep_orb=True)
                else:
                    _try_phonebox_push_orb(
                        "speaking",
                        reply_text,
                        payload,
                        audio_spectrum_url=f"{audio_url}/spectrum" if audio_url.startswith("/api/audio/") else None,
                        tts_active=True,
                        tts_started_at_ms=started_ms,
                        tts_duration_ms=audio_duration_ms,
                        keep_orb=True,
                    )
            play_tts_on_device(
                audio_url,
                use_adb=use_adb,
                asr_mode=eff_mode,
                ui_mode=eff_ui,
                api_base=api_base,
            )
            if schedule_hangup:
                if turn_complete:
                    # Force safety fallback following real audio duration + buffer (ceiling 600s) so
                    # long replies (e.g. 170s+) never truncate at 75s even if tts_play completed is missed.
                    _schedule_hangup(
                        fallback_sec,
                        use_adb=use_adb,
                        api_base=api_base,
                        force=True,
                        ui_mode=eff_ui,
                        asr_mode=eff_mode,
                    )
                else:
                    # Turn NOT complete yet: do NOT hang up right after this audio ends;
                    # only arm the total safety ceiling to avoid wedging forever.
                    _schedule_hangup(
                        wait_ceiling,
                        use_adb=use_adb,
                        api_base=api_base,
                        force=True,
                        keep_mute_for_phonebox=True,
                        ui_mode=eff_ui,
                        asr_mode=eff_mode,
                    )
            return res

        if not turn_complete:
            # Agent returned a non-final update without audio: keep thinking orb & mute alive.
            detail_msg = reply_text[:80] if reply_text else "继续处理中…"
            if use_adb and mute_active and not is_official_alarm_active():
                try:
                    guard = get_mute_guard()
                    bump_fn = getattr(guard, "bump_watchdog", None)
                    if callable(bump_fn):
                        bump_fn(reason="awaiting_turn_complete")
                except Exception as bump_exc:
                    log(f"awaiting_turn_complete mute watchdog bump failed: {bump_exc}")
                _device_local_mute("awaiting_turn_complete")
            cont_snap = set_orb(
                "thinking",
                detail_msg,
                api_base=api_base,
                user_text=text,
                turn_source=asr_source,
                thinking_stage="waiting_agent",
                thinking_detail=detail_msg,
                thinking_started_at_ms=wait_started_ms,
                keep_orb=True,
            )
            if eff_ui in (UI_MODE_PHONEBOX_PAGE, UI_MODE_AUTO):
                _ensure_phonebox_idle_for_duration(float(TURN_INCOMPLETE_MAX_WAIT_SECONDS) + 30.0)
                if isinstance(cont_snap, dict):
                    _try_phonebox_push_orb_snapshot(cont_snap, keep_orb=True)
                else:
                    _try_phonebox_push_orb(
                        "thinking",
                        detail_msg,
                        text,
                        thinking_stage="waiting_agent",
                        thinking_detail=detail_msg,
                        thinking_started_at_ms=wait_started_ms,
                        keep_orb=True,
                    )
        else:
            _cancel_early_filler(
                turn_gen=ef_turn.generation,
                for_formal=True,
                reason="formal_reply_ready",
            )
            with _lock:
                _last_turn_reply_started_epoch = turn_epoch
                _last_turn_reply_text = text
            speak_snap = set_orb(
                "speaking",
                reply_text,
                api_base=api_base,
                user_text=payload,
                turn_source=asr_source,
                audio_url=audio_url or None,
                tts_duration_ms=audio_duration_ms,
            )
            if eff_ui in (UI_MODE_PHONEBOX_PAGE, UI_MODE_AUTO) and isinstance(speak_snap, dict):
                _try_phonebox_push_orb_snapshot(speak_snap)
    except Exception as exc:
        err_msg = str(exc) or repr(exc)
        use_soft_wait = (
            eff_mode == ASR_MODE_OFFICIAL_INTERCEPT
            and eff_hold in (MUTE_HOLD_UNTIL_OUR_TTS, MUTE_HOLD_UNTIL_TTS_DONE)
            and not is_official_alarm_active()
        )
        if use_soft_wait:
            soft_wait_active = True
            log(
                f"chat failed under mute_hold ({eff_hold}) -> soft-wait "
                f"{CHAT_FAILURE_SOFT_WAIT_SECONDS:.0f}s (keep thinking & mute): {err_msg}"
            )
            if use_adb and mute_active:
                try:
                    guard = get_mute_guard()
                    bump_fn = getattr(guard, "bump_watchdog", None)
                    if callable(bump_fn):
                        bump_fn(reason="chat_soft_wait")
                except Exception as bump_exc:
                    log(f"chat_soft_wait mute watchdog bump failed: {bump_exc}")
                _device_local_mute("chat_soft_wait")
            soft_snap = set_orb(
                "thinking",
                "回复稍慢，正在等待重试…",
                api_base=api_base,
                user_text=text,
                turn_source=asr_source,
                thinking_stage="soft_wait",
                thinking_detail="回复稍慢，正在等待重试…",
                thinking_started_at_ms=wait_started_ms,
                keep_orb=True,
            )
            if eff_ui in (UI_MODE_PHONEBOX_PAGE, UI_MODE_AUTO):
                if isinstance(soft_snap, dict):
                    _try_phonebox_push_orb_snapshot(soft_snap, keep_orb=True)
                else:
                    _try_phonebox_push_orb(
                        "thinking",
                        "回复稍慢，正在等待重试…",
                        text,
                        thinking_stage="soft_wait",
                        thinking_detail="回复稍慢，正在等待重试…",
                        thinking_started_at_ms=wait_started_ms,
                        keep_orb=True,
                    )
            res = {"handled": False, "error": err_msg, "user_text": text, "soft_wait": True}
        else:
            log(f"chat failed: {err_msg}")
            err_snap = set_orb("error", err_msg, api_base=api_base, user_text="")
            if eff_ui in (UI_MODE_PHONEBOX_PAGE, UI_MODE_AUTO) and isinstance(err_snap, dict):
                _try_phonebox_push_orb_snapshot(err_snap)
            res = {"handled": False, "error": err_msg, "user_text": text}
    finally:
        _cancel_early_filler(
            turn_gen=ef_turn.generation,
            for_formal=bool(audio_url),
            reason="handle_query_finally",
        )
        with _lock:
            if _query_in_flight_text == text:
                _query_in_flight_text = ""
        # Path B: keep mute held for active TTS (already unmuted via ensure_unmuted),
        # incomplete agent turns, or soft-wait so timeout/waits never cause a mid-turn unmute flash.
        keep_mute_after_query = (
            eff_mode == ASR_MODE_OFFICIAL_INTERCEPT
            and eff_hold in (MUTE_HOLD_UNTIL_OUR_TTS, MUTE_HOLD_UNTIL_TTS_DONE)
            and (bool(audio_url) or soft_wait_active or (not turn_complete))
            and not is_official_alarm_active()
        )
        if mute_active and not keep_mute_after_query:
            _release_mute_guard("handle_query_done", force=True)
            if use_adb and eff_mode == ASR_MODE_OFFICIAL_INTERCEPT and not schedule_hangup:
                _device_local_restore("handle_query_done")
                _allow_mico_play_audio("handle_query_done")

    if schedule_hangup:
        if not turn_complete and not soft_wait_active:
            max_wait_sec = max(5.0, float(TURN_INCOMPLETE_MAX_WAIT_SECONDS))
            if eff_ui in (UI_MODE_PHONEBOX_PAGE, UI_MODE_AUTO):
                _ensure_phonebox_idle_for_duration(max_wait_sec + 30.0)
            _schedule_hangup(
                max_wait_sec,
                use_adb=use_adb,
                api_base=api_base,
                force=True,
                keep_mute_for_phonebox=True,
                ui_mode=eff_ui,
                asr_mode=eff_mode,
            )
        elif soft_wait_active:
            soft_wait_sec = max(0.05, float(CHAT_FAILURE_SOFT_WAIT_SECONDS))
            if eff_ui in (UI_MODE_PHONEBOX_PAGE, UI_MODE_AUTO):
                _ensure_phonebox_idle_for_duration(soft_wait_sec + 30.0)
            _schedule_hangup(
                soft_wait_sec,
                use_adb=use_adb,
                api_base=api_base,
                force=True,
                keep_mute_for_phonebox=True,
                ui_mode=eff_ui,
                asr_mode=eff_mode,
            )
        else:
            _schedule_hangup(
                12.0,
                use_adb=use_adb,
                api_base=api_base,
                force=True,
                ui_mode=eff_ui,
                asr_mode=eff_mode,
            )
    return res



def _cancel_warm_timer() -> None:
    global _warm_timer
    with _lock:
        if _warm_timer is not None:
            _warm_timer.cancel()
            _warm_timer = None


def ensure_process_warm(
    *,
    asr_mode: str | None = None,
    reason: str = "warm",
    ui_mode: str | None = None,
) -> None:
    """Keep LX04 service resident after Mico force-stop / hangup without flashing overlay over PhoneBox.

    In phonebox_page mode, only restarts KioskKeepAliveService silently in the background.
    Does not change HOME.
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
    eff_ui = normalize_ui_mode(ui_mode) if ui_mode is not None else get_ui_mode()
    try:
        log(f"ensure_process_warm ({reason}, ui={eff_ui})")
        if mode == ASR_MODE_OFFICIAL_INTERCEPT:
            # Keep PhoneBox card autoplay suppressed, but NEVER leave micolauncher PLAY_AUDIO=ignore
            # or re-mute master_mute during idle/warm recovery (official alarms rely on USAGE_ALARM).
            _suppress_phonebox_audio()
            if _is_idle_for_mico_audio() or is_official_alarm_active():
                _allow_mico_play_audio(f"warm_idle:{reason}")
        adb(
            "shell",
            "am",
            "start-foreground-service",
            "-n",
            "io.github.gundamff.lx04onebot/.KioskKeepAliveService",
        )
        if eff_ui == UI_MODE_KIOSK_ACTIVITY:
            # Legacy overlay mode only: prewarm MainActivity then bounce back to PhoneBox.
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
            _bring_phonebox_to_front()
        log(f"ensure_process_warm done ({reason}) -> PhoneBox")
    except Exception as exc:
        log(f"ensure_process_warm failed ({reason}): {exc}")


def _schedule_ensure_process_warm(
    delay_seconds: float,
    *,
    asr_mode: str | None = None,
    reason: str = "scheduled",
    ui_mode: str | None = None,
) -> None:
    global _warm_timer

    def _run() -> None:
        ensure_process_warm(asr_mode=asr_mode, reason=reason, ui_mode=ui_mode)

    with _lock:
        if _warm_timer is not None:
            _warm_timer.cancel()
        timer = threading.Timer(delay_seconds, _run)
        timer.daemon = True
        _warm_timer = timer
        timer.start()


def prewarm_orb(*, asr_mode: str = ASR_MODE_AUDIORECORD, ui_mode: str = UI_MODE_AUTO) -> None:
    """Warm KioskKeepAliveService (and legacy MainActivity only in kiosk_activity mode)."""
    try:
        log(f"prewarm: start keepalive service (asr_mode={asr_mode} ui_mode={ui_mode})")
        adb(
            "shell",
            "am",
            "start-foreground-service",
            "-n",
            "io.github.gundamff.lx04onebot/.KioskKeepAliveService",
        )
        if ui_mode == UI_MODE_KIOSK_ACTIVITY:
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
        _bring_phonebox_to_front()
        log("prewarm: PhoneBox ready")
    except Exception as exc:
        log(f"prewarm failed: {exc}")


def process_logcat_line(
    line: str,
    *,
    asr_mode: str,
    mute_hold_mode: str,
    ui_mode: str,
    api_base: str,
    require_arb_won: bool = True,
    use_adb: bool = True,
    dispatch_async: bool = True,
) -> str | None:
    """Process a single logcat line safely (never raises unhandled exceptions to crash the loop)."""
    global _last_scroll_suppress_at, _last_native_player_suppress_at, _arb_won_in_flight
    global _device_local_duplex_owned, _realtime_native_duplex_active, _realtime_native_duplex_epoch
    global _realtime_session_active, _realtime_session_epoch, _realtime_handoff_pending_epoch, _in_call
    try:
        if is_official_alarm_line(line):
            _on_official_alarm_detected(line, use_adb=use_adb, api_base=api_base)
            return "official_alarm_allowed"

        if ARB_WON.search(line):
            logcat_ts = _extract_logcat_ts(line)
            log_realtime_tl(
                "wake_detected",
                epoch=_wake_epoch,
                logcatTs=logcat_ts or "-",
                asyncDispatch=dispatch_async,
            )
            if dispatch_async:
                with _lock:
                    busy = (
                        _arb_won_in_flight
                        or _realtime_session_active
                        or (_realtime_handoff_pending_epoch >= 0 and _in_call)
                    )
                    if not busy:
                        _arb_won_in_flight = True
                if not busy:
                    def _run_arb_won() -> None:
                        global _arb_won_in_flight
                        try:
                            on_arbitration_won(
                                asr_mode=asr_mode,
                                api_base=api_base,
                                use_adb=use_adb,
                                ui_mode=ui_mode,
                            )
                        finally:
                            with _lock:
                                _arb_won_in_flight = False

                    threading.Thread(target=_run_arb_won, name="lx04-arb-won", daemon=True).start()
                else:
                    log("arbitration WON skipped async dispatch (in-flight or realtime active)")
                    log_realtime_tl(
                        "wake_ignored",
                        epoch=_wake_epoch,
                        reason="busy",
                        arbInFlight=_arb_won_in_flight,
                        rtActive=_realtime_session_active,
                        rtPending=_realtime_handoff_pending_epoch >= 0,
                    )
            else:
                on_arbitration_won(asr_mode=asr_mode, api_base=api_base, use_adb=use_adb, ui_mode=ui_mode)

        rt_active_or_pending = is_realtime_session_active() or is_realtime_handoff_pending()
        is_native_speak = bool(NATIVE_SPEAK_RE.search(line))
        is_scroll = bool(SCROLL_TEXT_RE.search(line))
        is_rt_native_player = rt_active_or_pending and is_realtime_native_player_line(line)
        if (asr_mode == ASR_MODE_OFFICIAL_INTERCEPT or rt_active_or_pending) and (
            is_native_speak or is_scroll or is_rt_native_player
        ):
            if is_official_alarm_active():
                log("official alarm active -> skip native Speak/ScrollText/Player suppression")
            else:
                now_sc = time.time()
                with _lock:
                    in_wake_window = _in_call or ((now_sc - _last_won < 60.0) and (_last_hangup_at < _last_won))
                if in_wake_window:
                    if is_rt_native_player and not (is_native_speak or is_scroll):
                        cooldown_ok = (now_sc - _last_native_player_suppress_at) >= REALTIME_NATIVE_PLAYER_COOLDOWN_SECONDS
                        if cooldown_ok:
                            _last_native_player_suppress_at = now_sc
                    else:
                        cooldown_ok = (now_sc - _last_scroll_suppress_at) >= 3.0
                        if cooldown_ok:
                            _last_scroll_suppress_at = now_sc
                    if cooldown_ok:
                        if is_scroll:
                            kind = "ScrollText"
                        elif is_native_speak:
                            kind = "Speak"
                        else:
                            lower_line = line.lower()
                            if "promptsound" in lower_line:
                                kind = "PromptSound"
                            elif "ttspcm" in lower_line:
                                kind = "TtsPcm"
                            else:
                                kind = "MediaPlayer"
                        with _lock:
                            our_tts_playing = _device_speech_active or _filler_speech_active
                            asr_seen = _asr_received_epoch == _wake_epoch
                            since_won = now_sc - _last_won
                        if our_tts_playing:
                            # Never master-mute while our own STREAM_ALARM TTS is playing; only suppress UI/appops.
                            log(f"native {kind} during our TTS -> dismiss UI without master_mute")
                            if use_adb:
                                if dispatch_async:
                                    threading.Thread(
                                        target=lambda: (_suppress_competing_playback(), _dismiss_official_speech_ui(ui_mode=ui_mode)),
                                        name="lx04-dismiss-scroll",
                                        daemon=True,
                                    ).start()
                                else:
                                    _suppress_competing_playback()
                                    _dismiss_official_speech_ui(ui_mode=ui_mode)
                        elif (
                            not is_scroll
                            and not is_rt_native_player
                            and not asr_seen
                            and not rt_active_or_pending
                            and get_wake_ack_mode() == WAKE_ACK_MODE_ALLOW_SHORT
                            and since_won < WAKE_ACK_GRACE_SECONDS
                        ):
                            log(f"native {kind} within wake-ack grace ({since_won:.2f}s) -> letting short '我在' finish")
                        else:
                            _cancel_wake_ack_mute_timer()
                            if rt_active_or_pending:
                                # Never tear down / park MODE_IN_COMMUNICATION mid-call or master_mute:
                                # keep native playback suppressed via appops + media_session pause,
                                # and surface PhoneBox on-demand for ScrollText.
                                log(
                                    f"native {kind} during realtime -> appops+media_session suppress only (keep call route stable)"
                                )
                                log_realtime_tl(
                                    "realtime_native_suppress",
                                    epoch=_realtime_session_epoch if _realtime_session_epoch > 0 else _wake_epoch,
                                    kind=kind,
                                )
                                if use_adb:
                                    def _suppress_rt_native() -> None:
                                        _ignore_mico_play_audio(f"realtime_native_{kind.lower()}")
                                        _suppress_competing_playback()
                                        if is_scroll:
                                            _dismiss_official_speech_ui(ui_mode=ui_mode)

                                    if dispatch_async:
                                        threading.Thread(
                                            target=_suppress_rt_native,
                                            name="lx04-rt-suppress",
                                            daemon=True,
                                        ).start()
                                    else:
                                        _suppress_rt_native()
                            else:
                                log(f"native {kind} observed -> device+host mute (rate-limited)")
                                if use_adb:
                                    try:
                                        _device_local_mute(f"native_{kind.lower()}")
                                        guard = get_mute_guard()
                                        acquire_fn = getattr(guard, "acquire_fast", None) or guard.acquire
                                        acquire_fn(reason=f"native_{kind.lower()}")
                                        _cancel_post_tts_unmute_timer()
                                    except Exception as exc:
                                        log(f"native {kind} remute failed: {exc}")
                                if dispatch_async:
                                    threading.Thread(
                                        target=lambda: (_suppress_competing_playback(), _dismiss_official_speech_ui(ui_mode=ui_mode)),
                                        name="lx04-dismiss-scroll",
                                        daemon=True,
                                    ).start()
                                else:
                                    _suppress_competing_playback()
                                    _dismiss_official_speech_ui(ui_mode=ui_mode)

        if FORCE_STOP_RE.search(line) or PROCESS_DIED_RE.search(line):
            log(f"LX04 process stop observed -> ensure_process_warm: {line.strip()[:160]}")
            with _lock:
                if _device_local_duplex_owned:
                    _device_local_duplex_owned = False
                    _realtime_native_duplex_active = False
                    _realtime_native_duplex_epoch = 0
                    _realtime_session_active = False
                    _realtime_session_epoch = -1
                    _realtime_handoff_pending_epoch = -1
                    _in_call = False
            if use_adb:
                def _warm_and_resync() -> None:
                    ensure_process_warm(asr_mode=asr_mode, reason="force_stop_watch", ui_mode=ui_mode)
                    sync_config_to_device(api_base=api_base, use_adb=True, reason="force_stop_recovery")

                if dispatch_async:
                    threading.Thread(
                        target=_warm_and_resync,
                        name="lx04-warm-after-force-stop",
                        daemon=True,
                    ).start()
                else:
                    _warm_and_resync()

        ws_msg = extract_wake_speech_log(line)
        if ws_msg:
            return handle_wake_speech_event(ws_msg, use_adb=use_adb, api_base=api_base)

        duplex_tl_msg = extract_duplex_timeline_log(line)
        if duplex_tl_msg:
            log(f"device duplex_tl: {duplex_tl_msg}")
            now_dtl = datetime.now()
            _append_realtime_tl_file(
                f"[{now_dtl:%H:%M:%S}.{now_dtl.microsecond // 1000:03d}] device_duplex_tl {duplex_tl_msg}"
            )
            _handle_device_duplex_tl_message(
                duplex_tl_msg,
                use_adb=use_adb,
                api_base=api_base,
                ui_mode=ui_mode,
                asr_mode=asr_mode,
            )
            return "device_duplex_tl"

        asr_ev = extract_asr_event(line)
        if asr_ev:
            src_tag, text = asr_ev
            if is_realtime_session_active() or is_realtime_handoff_pending():
                _cancel_wake_ack_mute_timer()
                if use_adb and not is_official_alarm_active():
                    _ignore_mico_play_audio(f"realtime_asr_suppress:{src_tag}")
                    _suppress_competing_playback()
                # Official final is XiaoAI's recognizer, not the realtime user turn.
                # Continuous 16 kHz PCM is what the model hears. Never inject this
                # text, and never fall back to injection if the mic is still opening.
                log(
                    f"official ASR final ignored; continuous mic is the realtime uplink ({src_tag}): {text}"
                )
                log_realtime_tl(
                    "realtime_official_asr_ignored",
                    epoch=_realtime_session_epoch if _realtime_session_epoch > 0 else _wake_epoch,
                    src=src_tag,
                    textLen=len(text or ""),
                )
                return "asr_ignored_realtime_active"
            in_wake_window = (time.time() - _last_won < 60.0) or _in_call
            if in_wake_window or not require_arb_won:
                def _run_q() -> None:
                    with _query_lock:
                        handle_query(
                            text,
                            use_adb=use_adb,
                            schedule_hangup=True,
                            api_base=api_base,
                            asr_mode=asr_mode,
                            mute_hold_mode=mute_hold_mode,
                            asr_source=src_tag,
                            ui_mode=ui_mode,
                        )

                if asr_mode == ASR_MODE_OFFICIAL_INTERCEPT and dispatch_async:
                    threading.Thread(target=_run_q, name="lx04-path-b-query", daemon=True).start()
                else:
                    _run_q()
                return "asr_dispatched"
            log(f"ignored official ASR ({src_tag}) outside wake window: {text}")
            return "asr_ignored"
    except Exception as exc:
        log(f"process_logcat_line error (bridge stays alive): {exc!r}")
        return "error"
    return None


def _require_serial() -> str:
    if not SERIAL:
        raise SystemExit("Set LX04_SERIAL to your device serial (adb devices), e.g. set LX04_SERIAL=<device-serial>")
    return SERIAL


_BRIDGE_CONTROL_SERVER: ThreadingHTTPServer | None = None


def _start_bridge_control_server(*, api_base: str) -> ThreadingHTTPServer | None:
    """Listen for host UI stop-turn (POST /v1/stop-turn) during native duplex handoff."""
    global _BRIDGE_CONTROL_SERVER
    if _BRIDGE_CONTROL_SERVER is not None:
        return _BRIDGE_CONTROL_SERVER
    try:
        from lx04_onebot.wake_bridge_control import DEFAULT_BRIDGE_CONTROL_PORT

        port = int(os.environ.get("LX04_BRIDGE_CONTROL_PORT", str(DEFAULT_BRIDGE_CONTROL_PORT)))
    except Exception:
        port = 18875
    host = "127.0.0.1"

    class _Handler(BaseHTTPRequestHandler):
        server_version = "lx04-wake-bridge/1"

        def log_message(self, fmt: str, *args: Any) -> None:
            log(f"bridge-control: {fmt % args}")

        def _send_json(self, code: int, body: dict[str, Any]) -> None:
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:  # noqa: N802
            route = self.path.rstrip("/")
            if route not in {"/v1/stop-turn", "/v1/sync-config"}:
                self._send_json(404, {"ok": False, "error": "not_found"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                payload = {}
            if route == "/v1/sync-config":
                reason = str(payload.get("reason") or "settings_updated").strip() or "settings_updated"
                log(f"bridge control sync-config reason={reason}")
                try:
                    sync_realtime_handoff_config(api_base=api_base)
                    if is_realtime_handoff_enabled():
                        _configure_realtime_native_suppression(use_adb=True, reason=f"sync_config:{reason}")
                    ok = sync_config_to_device(api_base=api_base, use_adb=True, reason=reason)
                    with _lock:
                        resp_body = {
                            "ok": ok,
                            "synced": ok,
                            "local_wake_active": _device_local_wake_active,
                            "conversation_mode": _device_local_wake_mode,
                            "realtime_doubao_ready": _device_local_wake_doubao_ready,
                            "read_logs_granted": _device_local_wake_read_logs,
                            "wake_trigger_policy": _device_local_wake_policy,
                        }
                    self._send_json(200 if ok else 502, resp_body)
                except Exception as exc:
                    log(f"bridge control sync-config failed: {exc}")
                    self._send_json(500, {"ok": False, "error": str(exc)})
                return
            reason = str(payload.get("reason") or "user_stop").strip() or "user_stop"
            log(f"bridge control stop-turn reason={reason}")
            log_realtime_tl(
                "stop_turn_req",
                epoch=_realtime_native_duplex_epoch or _realtime_session_epoch or _wake_epoch,
                reason=reason,
            )
            try:
                res = stop_active_turn_on_bridge(
                    reason=reason,
                    use_adb=True,
                    api_base=api_base,
                    reset_orb_idle=False,
                )
                self._send_json(200, {"ok": True, **res})
            except Exception as exc:
                log(f"bridge control stop-turn failed: {exc}")
                self._send_json(500, {"ok": False, "error": str(exc)})

    try:
        httpd = ThreadingHTTPServer((host, port), _Handler)
    except OSError as exc:
        log(f"bridge control server bind failed ({host}:{port}): {exc}")
        return None
    thread = threading.Thread(target=httpd.serve_forever, daemon=True, name="lx04-bridge-control")
    thread.start()
    _BRIDGE_CONTROL_SERVER = httpd
    log(f"bridge control server listening on http://{host}:{port}/v1/stop-turn")
    return httpd


def main(argv: list[str] | None = None) -> int:
    global _last_won, API, PHONEBOX_API, PHONEBOX_ORB_PAGE, PHONEBOX_HOME_PAGE
    global _phonebox_orb_page_explicit, _phonebox_home_page_explicit
    global _active_asr_mode, _active_ui_mode, _active_wake_ack_mode
    _require_serial()
    parser = argparse.ArgumentParser(description="LX04 mode2 wake bridge (Path A audiorecord / Path B official_intercept)")
    parser.add_argument("--api", default=API, help="lx04-onebot HTTP base URL (default: LX04_API, :8875)")
    parser.add_argument(
        "--asr-mode",
        default=get_asr_mode(),
        choices=VALID_ASR_MODES,
        help="ASR mode: audiorecord (Path A default) or official_intercept (Path B)",
    )
    parser.add_argument(
        "--ui-mode",
        default=get_ui_mode(),
        choices=VALID_UI_MODES,
        help="Orb UI host: auto (prefer PhoneBox page, fallback kiosk), phonebox_page, or kiosk_activity",
    )
    parser.add_argument(
        "--phonebox-url",
        default=PHONEBOX_API,
        help="PhoneBox PC Agent HTTP URL (default: http://127.0.0.1:8765)",
    )
    parser.add_argument(
        "--phonebox-orb-page",
        default=None,
        help="PhoneBox wake target page id for POST /api/goto/<id> (default: server phonebox.orb_page_id or laoai-orb)",
    )
    parser.add_argument(
        "--phonebox-home-page",
        default=None,
        help="PhoneBox home page id/number for post-TTS return (default: server phonebox.home_page or home)",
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
        "--wake-ack-mode",
        default=get_wake_ack_mode(),
        choices=VALID_WAKE_ACK_MODES,
        help="Official short '我在' policy: allow_short (default, deterministic feedback then mute NLP) or suppress",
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
    PHONEBOX_API = args.phonebox_url.rstrip("/")
    if args.phonebox_orb_page is not None and args.phonebox_orb_page.strip():
        PHONEBOX_ORB_PAGE = args.phonebox_orb_page.strip()
        _phonebox_orb_page_explicit = True
    else:
        PHONEBOX_ORB_PAGE = PHONEBOX_ORB_PAGE.strip() or _DEFAULT_PHONEBOX_ORB_PAGE
    if args.phonebox_home_page is not None and args.phonebox_home_page.strip():
        PHONEBOX_HOME_PAGE = args.phonebox_home_page.strip()
        _phonebox_home_page_explicit = True
    else:
        PHONEBOX_HOME_PAGE = PHONEBOX_HOME_PAGE.strip() or _DEFAULT_PHONEBOX_HOME_PAGE
    asr_mode = normalize_asr_mode(args.asr_mode)
    ui_mode = normalize_ui_mode(args.ui_mode)
    wake_ack_mode = normalize_wake_ack_mode(args.wake_ack_mode)
    _active_asr_mode = asr_mode
    _active_ui_mode = ui_mode
    _active_wake_ack_mode = wake_ack_mode
    mute_hold_mode = normalize_mute_hold_mode(args.mute_hold_mode)
    require_arb_won = os.environ.get("LX04_INTERCEPT_REQUIRE_ARB_WON", "1").strip().lower() not in {"0", "false", "no"}

    # Orphan recovery: an older bridge may have stopped mivpm or left it in T state.
    # ``start`` is a no-op when the init service is already running. This path never stops it.
    if not args.no_adb:
        try:
            _resume_mivpm_after_realtime_mic(reason="bridge_startup", force=True)
        except Exception as exc:
            log(f"MiVpm startup recovery failed: {exc}")
        atexit.register(_atexit_resume_mivpm)

    # Path B mutes stock Speak after arb/ASR, then UNMUTES before our STREAM_ALARM
    # reply — on LX04 master_mute also silences ALARM (keep-mute-during-TTS is silent).
    mute_backend = args.mute_backend
    if asr_mode == ASR_MODE_OFFICIAL_INTERCEPT and mute_backend == "auto":
        mute_backend = "master_mute"
        log("Path B: mute_backend auto -> master_mute (unmute before our STREAM_ALARM TTS)")

    set_mute_guard(
        AudioServiceMuteGuard(
            adb_runner=adb,
            backend=mute_backend,
            watchdog_seconds=args.mute_watchdog,
            log_fn=lambda m: log(f"audio-mute: {m}"),
            on_watchdog=_on_mute_guard_watchdog,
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
            ui_mode=ui_mode,
        )
        if not res or res.get("error") or not res.get("handled", False):
            if not args.no_adb and asr_mode == ASR_MODE_OFFICIAL_INTERCEPT:
                try:
                    _release_mute_guard("simulate_asr_failed", force=True)
                except Exception:
                    pass
                _device_local_restore("simulate_asr_failed")
                _allow_mico_play_audio("simulate_asr_failed")
            log(f"simulate-asr FAILED: {res}")
            return 1
        log(f"simulate-asr OK: reply={(res.get('reply_text') or '')[:120]}")
        return 0

    global _wake_epoch
    _wake_epoch = _load_persisted_wake_epoch()
    if _wake_epoch:
        log(f"restored wake epoch waterline={_wake_epoch} from {_WAKE_EPOCH_STATE_PATH}")
    log(
        f"wake bridge start serial={SERIAL} api={API} phonebox={PHONEBOX_API} "
        f"asr_mode={asr_mode} ui_mode={ui_mode} wake_ack={wake_ack_mode} "
        f"mute_backend={mute_backend} mute_hold={mute_hold_mode} "
        f"post_tts_cooldown={POST_TTS_PHONEBOX_MUTE_COOLDOWN_SECONDS:.1f}s "
        f"watchdog={args.mute_watchdog:.0f}s"
    )
    assert_takeover_ops(active_dialogue=False, asr_mode=asr_mode)
    if asr_mode == ASR_MODE_OFFICIAL_INTERCEPT and wake_ack_mode == WAKE_ACK_MODE_ALLOW_SHORT:
        try:
            _release_mute_guard("bridge_start_clean", force=True)
            _device_local_restore("bridge_start_clean")
        except Exception as exc:
            log(f"bridge_start_clean unmute failed: {exc}")
    prewarm_orb(asr_mode=asr_mode, ui_mode=ui_mode)
    _start_bridge_control_server(api_base=API)
    sync_realtime_handoff_config(api_base=API)
    if is_realtime_handoff_enabled():
        _configure_realtime_native_suppression(use_adb=True, reason="bridge_startup_realtime")
    sync_config_to_device(api_base=API, use_adb=not args.no_adb, reason="bridge_startup")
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

    try:
        for line in proc.stdout:
            process_logcat_line(
                line,
                asr_mode=asr_mode,
                mute_hold_mode=mute_hold_mode,
                ui_mode=ui_mode,
                api_base=API,
                require_arb_won=require_arb_won,
                use_adb=True,
                dispatch_async=True,
            )
    except KeyboardInterrupt:
        log("stopped")
    finally:
        _cancel_hangup_timer()
        _cancel_reassert_timer()
        _cancel_post_tts_unmute_timer()
        _cancel_wake_ack_mute_timer()
        _cancel_no_asr_timer()
        _cancel_warm_timer()
        _cancel_early_filler(reason="bridge_exit")
        was_rt = is_realtime_session_active() or _realtime_native_duplex_active
        _stop_realtime_session_monitor()
        stop_device_realtime_native_duplex(epoch=0, use_adb=True, reason="bridge_exit")
        _stop_realtime_mic_uplink(use_adb=True)
        if was_rt:
            try:
                api_json("/api/realtime/session/stop", {}, api_base=API, timeout=3.0)
            except Exception:
                pass
            _stop_tts_via_service()
            with _lock:
                _realtime_session_active = False
                _realtime_session_epoch = -1
        # Bridge exit must never leave Xiaomi wake-word frozen (belt and suspenders).
        try:
            _resume_mivpm_after_realtime_mic(reason="bridge_exit", force=not args.no_adb)
        except Exception as exc:
            log(f"MiVpm resume failed (bridge_exit): {exc}")
        _restore_managed_aivs_ip_if_needed(use_adb=not args.no_adb, reason="bridge_exit")
        if _mute_guard is not None:
            _release_mute_guard("bridge_exit", force=True)
        if asr_mode == ASR_MODE_OFFICIAL_INTERCEPT or was_rt or is_realtime_handoff_enabled():
            _restore_official_record_audio("bridge_exit")
            _device_local_restore("bridge_exit")
            _allow_mico_play_audio("bridge_exit", force=True)
        proc.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))



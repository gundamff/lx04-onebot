"""Nabu Doubao-tier call route for the speaker realtime uplink.

The speaker app must follow the takeover Doubao sequence already checked in
``el.java``: save the current audio mode, switch to MODE_IN_COMMUNICATION,
force the speakerphone only when no wired headset and no Bluetooth SCO are
present, open a new VOICE_COMMUNICATION AudioRecord, then enable
AcousticEchoCanceler on that object's session. Leaving the uplink, including
an abnormal exit, restores the saved mode and speakerphone and releases the
canceler. Standby must not stay in communication mode.

Downlink uses one persistent AudioTrack (STREAM_VOICE_CALL, 24 kHz mono PCM16)
pulling raw PCM from GET /api/realtime/speaker on the host. MiVpm is not stopped.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
APK_JAVA_DIR = (
    REPO_ROOT
    / "device"
    / "android-webview-kiosk"
    / "app"
    / "src"
    / "main"
    / "java"
    / "io"
    / "github"
    / "gundamff"
    / "lx04onebot"
)
HELPER = APK_JAVA_DIR / "WakeSpeechHelper.java"
MANIFEST = REPO_ROOT / "device" / "android-webview-kiosk" / "app" / "src" / "main" / "AndroidManifest.xml"
PLAYBACK = REPO_ROOT / "src" / "lx04_onebot" / "realtime" / "playback.py"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import device_wake_bridge as bridge  # noqa: E402


def _helper() -> str:
    return HELPER.read_text(encoding="utf-8")


def _method_bodies(src: str, name: str) -> list[str]:
    """Return each Java method body declared as ``name`` (overloads included)."""
    needle = name + "("
    bodies: list[str] = []
    start = 0
    while True:
        idx = src.find(needle, start)
        if idx < 0:
            break
        # Skip call sites. A declaration's previous non-space token is a type or "void".
        prev = src[:idx].rstrip()
        if prev.endswith(".") or prev.endswith(">"):
            start = idx + len(needle)
            continue
        paren = 0
        i = idx + len(name)
        while i < len(src):
            if src[i] == "(":
                paren += 1
            elif src[i] == ")":
                paren -= 1
                if paren == 0:
                    break
            i += 1
        brace = src.find("{", i)
        if brace < 0 or src[i + 1:brace].strip().startswith(";"):
            start = idx + len(needle)
            continue
        # Ignore a call that happens to be preceded by a newline inside arguments.
        between = src[i + 1:brace]
        if ";" in between:
            start = idx + len(needle)
            continue
        depth = 0
        for j in range(brace, len(src)):
            if src[j] == "{":
                depth += 1
            elif src[j] == "}":
                depth -= 1
                if depth == 0:
                    bodies.append(src[brace:j + 1])
                    start = j + 1
                    break
        else:
            break
    return bodies


def _body(src: str, name: str) -> str:
    bodies = _method_bodies(src, name)
    assert bodies, f"missing method {name}"
    if len(bodies) > 1:
        # Javadoc {@link #method()} must not win over the real method body.
        bodies = sorted(bodies, key=len, reverse=True)
    return bodies[0]


def _strip_first_block(src: str, header: str) -> str:
    """Remove the first ``header { ... }`` block, braces matched."""
    idx = src.find(header)
    assert idx >= 0, header
    brace = src.find("{", idx)
    depth = 0
    for j in range(brace, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[:idx] + src[j + 1:]
    raise AssertionError(f"unclosed block {header}")


def test_realtime_uplink_enters_mode_in_communication_before_capture() -> None:
    src = _helper()
    enter = _body(src, "enterRealtimeCallRoute")
    mode_at = enter.index("setMode(AudioManager.MODE_IN_COMMUNICATION)")
    assert enter.index("getMode()") < mode_at
    assert enter.index("isSpeakerphoneOn()") < mode_at
    assert mode_at < enter.index("isWiredHeadsetOn()")
    assert enter.index("isWiredHeadsetOn()") < enter.index("isBluetoothScoOn()")
    speaker_at = enter.index("setSpeakerphoneOn(")
    assert enter.index("isBluetoothScoOn()") < speaker_at
    # Speakerphone is forced on only after both route checks. Do not turn it on
    # unconditionally, and do not skip the call when a headset or SCO is active:
    # Nabu sets it false on that path.
    assert "setSpeakerphoneOn(true)" not in enter[:enter.index("isWiredHeadsetOn()")]
    assert "setSpeakerphoneOn(speakerphone)" in enter or "setSpeakerphoneOn(useSpeaker" in enter
    assert "realtimeCallRouteHeld" in enter
    assert "realtimeSavedMode" in enter
    assert "realtimeSavedSpeakerphone" in enter

    loop = _body(src, "runRealtimeMicLoop")
    assert "realtimeCallRouteAllowed" in loop
    route_gate = loop[loop.index("realtimeCallRouteAllowed"):loop.index("enterRealtimeCallRoute(")]
    assert "leaveRealtimeCallRoute(" in route_gate
    assert loop.index("enterRealtimeCallRoute(") < loop.index("REALTIME_CALL_AUDIO_SOURCES")
    opened = loop[loop.index("REALTIME_CALL_AUDIO_SOURCES"):loop.index("REALTIME_CALL_AUDIO_SOURCES") + 96]
    assert "true" in opened

    assert "setRealtimeCallRouteAllowed" in src
    assert "ROUTE_REALTIME_MIC_CALL_ROUTE" in (
        REPO_ROOT
        / "device"
        / "android-webview-kiosk"
        / "app"
        / "src"
        / "main"
        / "java"
        / "io"
        / "github"
        / "gundamff"
        / "lx04onebot"
        / "SpeakerApiContract.java"
    ).read_text(encoding="utf-8")

    manifest = MANIFEST.read_text(encoding="utf-8")
    assert 'android.permission.MODIFY_AUDIO_SETTINGS' in manifest


def test_realtime_uplink_restores_mode_on_stop_and_on_failure() -> None:
    src = _helper()
    leave = _body(src, "leaveRealtimeCallRoute")
    assert leave.index("releaseRealtimeAcousticEchoCanceler(") < leave.index("setSpeakerphoneOn(")
    assert leave.index("setSpeakerphoneOn(") < leave.index("setMode(")
    assert "realtimeSavedSpeakerphone" in leave
    assert "realtimeSavedMode" in leave
    assert "MODE_NORMAL" not in leave
    assert "MODE_IN_COMMUNICATION" not in leave

    loop = _body(src, "runRealtimeMicLoop")
    unarmed = loop[:loop.index("enterRealtimeCallRoute(")]
    assert "if (!armed)" in unarmed
    # Restore even when the recorder never opened, so standby is not left in call mode.
    without_recorder_if = _strip_first_block(unarmed, "if (rec != null)")
    assert "leaveRealtimeCallRoute(" in without_recorder_if

    read_fail = loop[loop.index("realtime_mic read failed"):loop.rindex("finally")]
    assert "parkRecorder(" in read_fail
    assert "leaveRealtimeCallRoute(" not in read_fail

    finally_block = loop[loop.rindex("finally"):]
    assert "leaveRealtimeCallRoute(" in finally_block
    assert loop.count("leaveRealtimeCallRoute(") >= 2

    # A stale STOP must not restore from the caller thread. The capture thread
    # observes the flag and restores, so a newer epoch cannot be clobbered.
    stop_src = "\n".join(_method_bodies(src, "stopRealtimeMicUplink"))
    assert "setMode(" not in stop_src
    assert "leaveRealtimeCallRoute(" not in stop_src

    mode2 = _body(src, "startAudioRecordFallback")
    assert "enterRealtimeCallRoute(" not in mode2
    assert "MODE_IN_COMMUNICATION" not in mode2


def test_realtime_capture_keeps_voice_communication_and_enables_aec_before_start() -> None:
    src = _helper()
    realtime_list = src.split("REALTIME_CALL_AUDIO_SOURCES", 1)[1].split(";", 1)[0]
    assert "AudioSource.VOICE_COMMUNICATION" in realtime_list
    assert "AudioSource.MIC" not in realtime_list
    assert "AudioSource.VOICE_RECOGNITION" not in realtime_list

    opens = _method_bodies(src, "openAudioRecordWithRetryInternal")
    mode2 = [body for body in opens if "MODE2_AUDIO_SOURCES" in body]
    assert mode2 and "false" in mode2[0]
    realtime_open = [body for body in opens if "startRecording()" in body and "attachRealtimeAcousticEchoCanceler(" in body]
    assert len(realtime_open) == 1
    opened = realtime_open[0]
    assert opened.index("attachRealtimeAcousticEchoCanceler(") < opened.index("startRecording()")
    after_start = opened.split("startRecording()", 1)[1]
    assert after_start.count("releaseRealtimeAcousticEchoCanceler(") >= 2

    attach = _body(src, "attachRealtimeAcousticEchoCanceler")
    assert attach.index("AcousticEchoCanceler.isAvailable()") < attach.index("AcousticEchoCanceler.create(")
    assert "getAudioSessionId()" in attach
    assert attach.index("getAudioSessionId()") < attach.index("setEnabled(true)")
    assert attach.index("AcousticEchoCanceler.create(") < attach.index("setEnabled(true)")

    park = _body(src, "parkRecorder")
    assert park.index("releaseRealtimeAcousticEchoCanceler(") < park.index("releaseAudioRecord(")

    assert "sherpa" not in src.lower()
    assert "你好问问" not in src


def test_realtime_uplink_uses_20ms_nabu_sized_frames() -> None:
    src = _helper()
    assert "REALTIME_MIC_FRAME_SAMPLES" in src
    assert "REALTIME_MIC_FRAME_SAMPLES = 320" in src
    assert "REALTIME_ROUTE_GATE_POLL_MS" in src
    loop = _body(src, "runRealtimeMicLoop")
    assert "REALTIME_MIC_FRAME_SAMPLES" in loop
    assert "REALTIME_ROUTE_GATE_POLL_MS" in loop


def test_realtime_downlink_uses_persistent_voice_call_audiotrack() -> None:
    src = _helper()
    assert "new AudioTrack(" in src
    assert "AudioTrack.MODE_STREAM" in src
    assert "STREAM_VOICE_CALL" in src
    assert "REALTIME_SPEAKER_SAMPLE_RATE" in src
    assert "24000" in src
    assert "CHANNEL_OUT_MONO" in src
    assert "ENCODING_PCM_16BIT" in src
    assert "/api/realtime/speaker" in src
    assert "Math.max(4800" in src
    speaker_loop = _body(src, "runRealtimeSpeakerLoop")
    assert "flushRealtimeSpeakerTrack" in speaker_loop
    assert "WRITE_BLOCKING" in speaker_loop or "writeRealtimeSpeakerPcm" in speaker_loop


def test_realtime_downlink_waits_for_call_route_and_validates_audiotrack_state() -> None:
    src = _helper()
    speaker_loop = _body(src, "runRealtimeSpeakerLoop")
    open_idx = speaker_loop.index("openRealtimeSpeakerTrack")
    assert "realtimeCallRouteHeld" in speaker_loop
    assert speaker_loop.index("realtimeCallRouteHeld") < open_idx
    assert "STATE_INITIALIZED" in src
    assert "isRealtimeSpeakerTrackInitialized" in src
    assert "startRealtimeSpeakerPlayback" in src
    assert speaker_loop.count("track.play()") == 0
    flush_body = _body(src, "flushRealtimeSpeakerTrack")
    assert flush_body.count("track.play()") == 0
    assert "startRealtimeSpeakerPlayback" in flush_body
    assert "realtime_speaker loop iteration failed" in speaker_loop


def test_realtime_route_does_not_stop_mivpm_and_uses_speaker_stream_sink(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def adb_must_not_run(*args: str, **kwargs: object) -> None:
        raise AssertionError(f"realtime route must not call adb: {args}")

    monkeypatch.setattr(bridge, "adb", adb_must_not_run)
    assert bridge._pause_mivpm_for_realtime_mic(reason="call-route") is True

    bridge_src = (SCRIPTS_DIR / "device_wake_bridge.py").read_text(encoding="utf-8")
    assert 'adb("shell", "stop", "mivpm")' not in bridge_src
    assert 'kill", "-STOP"' not in bridge_src
    assert "VOICE_COMMUNICATION" in bridge_src
    assert "speaker_stream" in bridge_src

    playback = PLAYBACK.read_text(encoding="utf-8")
    assert "class SpeakerStreamRealtimePlaybackSink" in playback
    assert "iter_stream_chunks" in playback


def test_same_epoch_rearm_keeps_call_route_allow_gate() -> None:
    """Delayed START/keepalive re-arm must not clear an already-granted call_route allow."""
    src = Path(
        "device/android-webview-kiosk/app/src/main/java/io/github/gundamff/lx04onebot/WakeSpeechHelper.java"
    ).read_text(encoding="utf-8")
    arm = src[src.index("public static boolean armRealtimeMicUplink"): src.index("public static void setRealtimeCallRouteAllowed")]
    assert "sameEpochReArm" in arm
    assert "same-epoch re-arm keeps call_route allowed=" in arm
    # First arm of a new epoch still clears the gate (avoid HAL fight / reboot).
    assert "realtimeCallRouteAllowed = false" in arm
    # Clearing must be inside the non-rearm branch.
    keep_idx = arm.index("sameEpochReArm")
    clear_idx = arm.index("realtimeCallRouteAllowed = false")
    assert keep_idx < clear_idx
    assert "if (sameEpochReArm)" in arm
    assert "else" in arm[arm.index("if (sameEpochReArm)"): clear_idx + 10]



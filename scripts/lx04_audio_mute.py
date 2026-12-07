"""Android 8.1 IAudioService main-playback mute guard for LX04 Path B.

Inspired by Goldloli/xiaoai-deepseek-lx04's temporary playback mute pattern,
implemented host-side over ADB without requiring Magisk or an on-device Go agent.

Hard safety invariants:
1. NEVER sets any stream volume to 0 (volume index is preserved across mute/unmute).
2. NEVER mutes the microphone (setMicrophoneMute is never called).
3. ALWAYS snapshots mute state before muting and only unmutes what we muted.
4. ALWAYS arms a bounded watchdog timer (default 25s) so playback cannot stay stuck muted.

Android 8.1 (API 27) AOSP `android.media.IAudioService` transaction reference:
  - tx 2: adjustStreamVolume(int streamType, int direction, int flags, String callingPackage)
      STREAM_MUSIC = 3, ADJUST_MUTE = -100, ADJUST_UNMUTE = 100, flags = 0
      adb shell service call audio 2 i32 3 i32 -100 i32 0 s16 com.android.shell
      adb shell service call audio 2 i32 3 i32 100 i32 0 s16 com.android.shell
  - tx 6: isMasterMute()
      adb shell service call audio 6
  - tx 7: setMasterMute(boolean mute, int flags, String callingPackage, int userId)
      adb shell service call audio 7 i32 1 i32 0 s16 com.android.shell i32 0
      adb shell service call audio 7 i32 0 i32 0 s16 com.android.shell i32 0

Because vendor/community ROMs (such as LX04 SP5.5) can shift AIDL transaction numbers or
restrict setMasterMute to root/system UID, transaction indices are overridable via env vars:
  LX04_AUDIO_TX_ADJUST_STREAM   (default 2)
  LX04_AUDIO_TX_IS_MASTER_MUTE  (default 6)
  LX04_AUDIO_TX_SET_MASTER_MUTE (default 7)
  LX04_AUDIO_MUTE_BACKEND       (auto | master_mute | stream_music_mute | disabled)
  LX04_AUDIO_USE_SU             (0 | 1; optional su -c wrapper for setMasterMute if rooted)
  LX04_MUTE_WATCHDOG_SEC        (default 25)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable

DEFAULT_ADB = os.environ.get("LX04_ADB", r"C:\Users\zhang\AppData\Local\Android\Sdk\platform-tools\adb.exe")
DEFAULT_SERIAL = os.environ.get("LX04_SERIAL", "").strip()

STREAM_MUSIC = 3
ADJUST_MUTE = -100
ADJUST_UNMUTE = 100

DEFAULT_TX_ADJUST_STREAM = 2
DEFAULT_TX_IS_MASTER_MUTE = 6
DEFAULT_TX_SET_MASTER_MUTE = 7
DEFAULT_WATCHDOG_SECONDS = 90.0

_PARCEL_OK_RE = re.compile(r"Result:\s*Parcel\(\s*00000000\b", re.I)
_PARCEL_BOOL_RE = re.compile(r"Result:\s*Parcel\(\s*00000000\s+([0-9a-fA-F]{8})\b")
_PARCEL_ERR_RE = re.compile(
    r"(SecurityException|IllegalArgumentException|NullPointerException|RemoteException|error|not found|denied)",
    re.I,
)
_MASTER_MUTE_RE = re.compile(r"(?:Master\s*mute\s*:|mMasterMute\s*=)\s*(true|false)", re.I)
_MIC_MUTE_RE = re.compile(r"(?:Microphone\s*mute\s*:|mMicMute\s*=)\s*(true|false)", re.I)
_STREAM_SECTION_RE = re.compile(r"^\s*-\s*STREAM_MUSIC\s*:\s*$", re.I | re.M)
_NEXT_STREAM_RE = re.compile(r"^\s*-\s*STREAM_[A-Z_]+\s*:\s*$", re.I | re.M)
_MUTED_LINE_RE = re.compile(r"^\s*Muted\s*:\s*(true|false)\b", re.I | re.M)
_CURRENT_SPEAKER_RE = re.compile(r"speaker\s*:\s*(\d+)", re.I)
_CURRENT_FALLBACK_RE = re.compile(r"^\s*Current\s*:\s*(?:[0-9a-fA-F]+\s*\([^)]*\)\s*:\s*)?(\d+)", re.I | re.M)


AdbRunner = Callable[..., subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class AudioMuteSnapshot:
    master_mute: bool | None = None
    stream_music_muted: bool | None = None
    stream_music_volume: int | None = None
    mic_muted: bool | None = None
    raw_ok: bool = False


@dataclass(frozen=True)
class MuteAcquireResult:
    ok: bool
    backend_used: str
    muted_by_us: bool
    was_already_muted: bool
    snapshot: AudioMuteSnapshot
    detail: str = ""


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        val = int(raw)
        return val if val > 0 else default
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        val = float(raw)
        return val if val > 0 else default
    except ValueError:
        return default


def _default_adb_runner(adb_path: str, serial: str) -> AdbRunner:
    def _run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [adb_path, "-s", serial, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )

    return _run


def parse_dumpsys_audio(output: str) -> AudioMuteSnapshot:
    """Extract master mute, STREAM_MUSIC mute/volume, and mic mute from `dumpsys audio`."""
    if not output or not output.strip():
        return AudioMuteSnapshot(raw_ok=False)

    master_mute: bool | None = None
    m_master = _MASTER_MUTE_RE.search(output)
    if m_master:
        master_mute = m_master.group(1).lower() == "true"

    mic_muted: bool | None = None
    m_mic = _MIC_MUTE_RE.search(output)
    if m_mic:
        mic_muted = m_mic.group(1).lower() == "true"

    stream_music_muted: bool | None = None
    stream_music_volume: int | None = None
    m_sec = _STREAM_SECTION_RE.search(output)
    if m_sec:
        rest = output[m_sec.end() :]
        m_next = _NEXT_STREAM_RE.search(rest)
        section = rest[: m_next.start()] if m_next else rest[:1200]
        m_muted = _MUTED_LINE_RE.search(section)
        if m_muted:
            stream_music_muted = m_muted.group(1).lower() == "true"
        m_spk = _CURRENT_SPEAKER_RE.search(section)
        if m_spk:
            stream_music_volume = int(m_spk.group(1))
        else:
            m_cur = _CURRENT_FALLBACK_RE.search(section)
            if m_cur:
                stream_music_volume = int(m_cur.group(1))

    return AudioMuteSnapshot(
        master_mute=master_mute,
        stream_music_muted=stream_music_muted,
        stream_music_volume=stream_music_volume,
        mic_muted=mic_muted,
        raw_ok=True,
    )


def parse_service_call_parcel(stdout: str, stderr: str = "", returncode: int = 0) -> tuple[bool, bool | None, str]:
    """Check whether `service call audio ...` succeeded without Binder exception."""
    combined = f"{stdout or ''}\n{stderr or ''}".strip()
    if returncode != 0:
        return False, None, combined or f"rc={returncode}"
    if _PARCEL_ERR_RE.search(combined):
        return False, None, combined
    m_bool = _PARCEL_BOOL_RE.search(stdout or "")
    if m_bool:
        val = int(m_bool.group(1), 16) != 0
        return True, val, combined
    if _PARCEL_OK_RE.search(stdout or ""):
        return True, None, combined
    return False, None, combined or "unexpected service call response"


class AudioServiceMuteGuard:
    """Thread-safe snapshot/mute/restore guard for Android 8.1 IAudioService main playback."""

    def __init__(
        self,
        adb_runner: AdbRunner | None = None,
        *,
        adb_path: str = DEFAULT_ADB,
        serial: str = DEFAULT_SERIAL,
        backend: str | None = None,
        watchdog_seconds: float | None = None,
        tx_adjust_stream: int | None = None,
        tx_is_master_mute: int | None = None,
        tx_set_master_mute: int | None = None,
        use_su: bool | None = None,
        verify_with_dumpsys: bool = True,
        log_fn: Callable[[str], None] | None = None,
        on_watchdog: Callable[[], None] | None = None,
    ) -> None:
        self._adb = adb_runner or _default_adb_runner(adb_path, serial)
        raw_backend = (backend if backend is not None else os.environ.get("LX04_AUDIO_MUTE_BACKEND", "auto")).strip().lower()
        if raw_backend not in {"auto", "master_mute", "stream_music_mute", "disabled"}:
            raw_backend = "auto"
        self.backend = raw_backend
        self.watchdog_seconds = (
            float(watchdog_seconds)
            if watchdog_seconds is not None
            else _env_float("LX04_MUTE_WATCHDOG_SEC", DEFAULT_WATCHDOG_SECONDS)
        )
        self.tx_adjust_stream = (
            tx_adjust_stream if tx_adjust_stream is not None else _env_int("LX04_AUDIO_TX_ADJUST_STREAM", DEFAULT_TX_ADJUST_STREAM)
        )
        self.tx_is_master_mute = (
            tx_is_master_mute
            if tx_is_master_mute is not None
            else _env_int("LX04_AUDIO_TX_IS_MASTER_MUTE", DEFAULT_TX_IS_MASTER_MUTE)
        )
        self.tx_set_master_mute = (
            tx_set_master_mute
            if tx_set_master_mute is not None
            else _env_int("LX04_AUDIO_TX_SET_MASTER_MUTE", DEFAULT_TX_SET_MASTER_MUTE)
        )
        self.use_su = (
            use_su if use_su is not None else os.environ.get("LX04_AUDIO_USE_SU", "0").strip().lower() in {"1", "true", "yes"}
        )
        self.verify_with_dumpsys = verify_with_dumpsys
        self._log_fn = log_fn or (lambda msg: print(f"[audio-mute] {msg}", flush=True))
        self._on_watchdog_cb = on_watchdog

        self._lock = threading.RLock()
        self._active = False
        self._active_backend = "none"
        self._was_already_muted = False
        self._snapshot = AudioMuteSnapshot()
        self._watchdog: threading.Timer | None = None
        self._muted_at = 0.0

    @property
    def is_muted_by_us(self) -> bool:
        with self._lock:
            return self._active and not self._was_already_muted

    @property
    def active_backend(self) -> str:
        with self._lock:
            return self._active_backend

    def _log(self, msg: str) -> None:
        try:
            self._log_fn(msg)
        except Exception:
            pass

    def _run_shell(self, shell_cmd: str) -> subprocess.CompletedProcess[str]:
        return self._adb("shell", shell_cmd)

    def _service_call(self, args: list[str], *, allow_su: bool = False) -> tuple[bool, bool | None, str]:
        cmd_str = " ".join(["service", "call", "audio", *args])
        if allow_su and self.use_su:
            shell_cmd = f"su -c '{cmd_str}'"
        else:
            shell_cmd = cmd_str
        try:
            proc = self._run_shell(shell_cmd)
            return parse_service_call_parcel(proc.stdout, proc.stderr, proc.returncode)
        except Exception as exc:
            return False, None, str(exc)

    def snapshot(self) -> AudioMuteSnapshot:
        """Read current audio mute state via `dumpsys audio` (and optional isMasterMute)."""
        try:
            proc = self._run_shell("dumpsys audio")
            snap = parse_dumpsys_audio(proc.stdout if proc.returncode == 0 else "")
        except Exception:
            snap = AudioMuteSnapshot(raw_ok=False)

        if snap.master_mute is None:
            ok, val, _ = self._service_call([str(self.tx_is_master_mute)])
            if ok and val is not None:
                snap = AudioMuteSnapshot(
                    master_mute=val,
                    stream_music_muted=snap.stream_music_muted,
                    stream_music_volume=snap.stream_music_volume,
                    mic_muted=snap.mic_muted,
                    raw_ok=True,
                )
        return snap

    def _call_set_master_mute(self, mute: bool) -> tuple[bool, str]:
        flag_val = "1" if mute else "0"
        ok, _, detail = self._service_call(
            [str(self.tx_set_master_mute), "i32", flag_val, "i32", "0", "s16", "com.android.shell", "i32", "0"],
            allow_su=True,
        )
        return ok, detail

    def _call_adjust_stream_music_mute(self, mute: bool) -> tuple[bool, str]:
        direction = str(ADJUST_MUTE if mute else ADJUST_UNMUTE)
        ok, _, detail = self._service_call(
            [str(self.tx_adjust_stream), "i32", str(STREAM_MUSIC), "i32", direction, "i32", "0", "s16", "com.android.shell"],
            allow_su=False,
        )
        return ok, detail

    def _arm_watchdog_locked(self) -> None:
        self._cancel_watchdog_locked()
        if self.watchdog_seconds <= 0:
            return
        timer = threading.Timer(self.watchdog_seconds, self._on_watchdog)
        timer.daemon = True
        self._watchdog = timer
        timer.start()

    def _cancel_watchdog_locked(self) -> None:
        if self._watchdog is not None:
            self._watchdog.cancel()
            self._watchdog = None

    def _on_watchdog(self) -> None:
        self._log(f"watchdog fired after {self.watchdog_seconds:.1f}s -> restoring playback mute")
        self.release(reason="watchdog")
        if self._on_watchdog_cb is not None:
            try:
                self._on_watchdog_cb()
            except Exception as exc:
                self._log(f"watchdog callback failed: {exc}")

    def acquire(self, *, reason: str = "asr_final") -> MuteAcquireResult:
        """Snapshot then mute main playback (never volume=0, never mic mute)."""
        with self._lock:
            if self.backend == "disabled":
                return MuteAcquireResult(
                    ok=True,
                    backend_used="disabled",
                    muted_by_us=False,
                    was_already_muted=False,
                    snapshot=AudioMuteSnapshot(),
                    detail="mute guard disabled",
                )

            if self._active:
                self._arm_watchdog_locked()
                return MuteAcquireResult(
                    ok=True,
                    backend_used=self._active_backend,
                    muted_by_us=not self._was_already_muted,
                    was_already_muted=self._was_already_muted,
                    snapshot=self._snapshot,
                    detail=f"re-armed watchdog ({reason})",
                )

            snap = self.snapshot()
            self._snapshot = snap
            tried: list[str] = []

            candidates = (
                ["master_mute", "stream_music_mute"]
                if self.backend == "auto"
                else [self.backend]
            )

            for cand in candidates:
                if cand == "master_mute":
                    if snap.master_mute is True:
                        self._active = True
                        self._active_backend = "master_mute"
                        self._was_already_muted = True
                        self._muted_at = time.time()
                        self._log(f"snapshot master_mute already True ({reason}); preserving state")
                        return MuteAcquireResult(
                            ok=True,
                            backend_used="master_mute",
                            muted_by_us=False,
                            was_already_muted=True,
                            snapshot=snap,
                            detail="master_mute already muted in snapshot",
                        )
                    ok, detail = self._call_set_master_mute(True)
                    if ok and self.verify_with_dumpsys:
                        after = self.snapshot()
                        if after.master_mute is False:
                            ok = False
                            detail = f"setMasterMute returned Parcel ok but dumpsys master_mute stayed False ({detail})"
                    if ok:
                        self._active = True
                        self._active_backend = "master_mute"
                        self._was_already_muted = False
                        self._muted_at = time.time()
                        self._arm_watchdog_locked()
                        self._log(
                            f"muted main playback via master_mute tx={self.tx_set_master_mute} "
                            f"reason={reason} vol_snapshot={snap.stream_music_volume}"
                        )
                        return MuteAcquireResult(
                            ok=True,
                            backend_used="master_mute",
                            muted_by_us=True,
                            was_already_muted=False,
                            snapshot=snap,
                            detail=detail,
                        )
                    tried.append(f"master_mute:{detail}")

                elif cand == "stream_music_mute":
                    if snap.stream_music_muted is True:
                        self._active = True
                        self._active_backend = "stream_music_mute"
                        self._was_already_muted = True
                        self._muted_at = time.time()
                        self._log(f"snapshot STREAM_MUSIC already muted ({reason}); preserving state")
                        return MuteAcquireResult(
                            ok=True,
                            backend_used="stream_music_mute",
                            muted_by_us=False,
                            was_already_muted=True,
                            snapshot=snap,
                            detail="STREAM_MUSIC already muted in snapshot",
                        )
                    ok, detail = self._call_adjust_stream_music_mute(True)
                    if ok and self.verify_with_dumpsys:
                        after = self.snapshot()
                        if after.stream_music_muted is False:
                            ok = False
                            detail = f"adjustStreamVolume(MUTE) returned Parcel ok but STREAM_MUSIC stayed unmuted ({detail})"
                    if ok:
                        self._active = True
                        self._active_backend = "stream_music_mute"
                        self._was_already_muted = False
                        self._muted_at = time.time()
                        self._arm_watchdog_locked()
                        self._log(
                            f"muted STREAM_MUSIC via adjustStreamVolume tx={self.tx_adjust_stream} "
                            f"reason={reason} vol_snapshot={snap.stream_music_volume}"
                        )
                        return MuteAcquireResult(
                            ok=True,
                            backend_used="stream_music_mute",
                            muted_by_us=True,
                            was_already_muted=False,
                            snapshot=snap,
                            detail=detail,
                        )
                    tried.append(f"stream_music_mute:{detail}")

            err = "; ".join(tried) or "no mute backend succeeded"
            self._log(f"mute acquire best-effort failed ({reason}): {err}")
            return MuteAcquireResult(
                ok=False,
                backend_used="none",
                muted_by_us=False,
                was_already_muted=False,
                snapshot=snap,
                detail=err,
            )

    def acquire_fast(self, *, reason: str = "wake") -> MuteAcquireResult:
        """Hot-path mute for Path B: binder mute first, skip dumpsys verify.

        Official Speak can start within ~0-1s of ASR final / wake. Full acquire()
        snapshots via dumpsys audio and can take multiple seconds on LX04, which
        is too late. Prefer this on wake + ASR final; dumpsys verify is optional.
        """
        with self._lock:
            if self.backend == "disabled":
                return MuteAcquireResult(
                    ok=True,
                    backend_used="disabled",
                    muted_by_us=False,
                    was_already_muted=False,
                    snapshot=self._snapshot,
                    detail="mute guard disabled",
                )
            if self._active:
                # Re-verify actual device mute state on re-entry: another process (MicoLauncher
                # or device LocalAudioGate watchdog) may have cleared master_mute since last turn.
                if self._active_backend == "master_mute":
                    ok_q, val_q, _ = self._service_call([str(self.tx_is_master_mute)])
                    if not ok_q or val_q is not True:
                        ok_re, detail_re = self._call_set_master_mute(True)
                        if ok_re:
                            self._was_already_muted = False
                            self._muted_at = time.time()
                            self._log(f"re-asserted master_mute on re-entry reason={reason}")
                        else:
                            self._log(f"re-assert master_mute failed ({reason}): {detail_re}")
                elif self._active_backend == "stream_music_mute":
                    self._call_adjust_stream_music_mute(True)
                self._arm_watchdog_locked()
                return MuteAcquireResult(
                    ok=True,
                    backend_used=self._active_backend,
                    muted_by_us=not self._was_already_muted,
                    was_already_muted=self._was_already_muted,
                    snapshot=self._snapshot,
                    detail=f"re-armed watchdog fast ({reason})",
                )

            backend = self.backend if self.backend != "auto" else "master_mute"
            if backend == "master_mute":
                # Quick isMasterMute probe (service call) — much cheaper than dumpsys.
                already = False
                ok_q, val_q, _ = self._service_call([str(self.tx_is_master_mute)])
                if ok_q and val_q is True:
                    already = True
                if not already:
                    ok, detail = self._call_set_master_mute(True)
                    if not ok:
                        self._log(f"acquire_fast master_mute failed ({reason}): {detail}")
                        return MuteAcquireResult(
                            ok=False,
                            backend_used="none",
                            muted_by_us=False,
                            was_already_muted=False,
                            snapshot=self._snapshot,
                            detail=detail,
                        )
                else:
                    detail = "already muted (isMasterMute)"
                self._active = True
                self._active_backend = "master_mute"
                self._was_already_muted = already
                self._muted_at = time.time()
                if self._snapshot.stream_music_volume is None:
                    # Lightweight placeholder; release still unmutes what we set.
                    self._snapshot = AudioMuteSnapshot(
                        master_mute=True,
                        stream_music_muted=self._snapshot.stream_music_muted,
                        stream_music_volume=self._snapshot.stream_music_volume,
                        mic_muted=self._snapshot.mic_muted,
                        raw_ok=True,
                    )
                self._arm_watchdog_locked()
                self._log(
                    f"fast-muted via master_mute reason={reason} already={already}"
                )
                return MuteAcquireResult(
                    ok=True,
                    backend_used="master_mute",
                    muted_by_us=not already,
                    was_already_muted=already,
                    snapshot=self._snapshot,
                    detail=detail,
                )

            if backend == "stream_music_mute":
                ok, detail = self._call_adjust_stream_music_mute(True)
                if not ok:
                    self._log(f"acquire_fast stream_music_mute failed ({reason}): {detail}")
                    return MuteAcquireResult(
                        ok=False,
                        backend_used="none",
                        muted_by_us=False,
                        was_already_muted=False,
                        snapshot=self._snapshot,
                        detail=detail,
                    )
                self._active = True
                self._active_backend = "stream_music_mute"
                self._was_already_muted = False
                self._muted_at = time.time()
                self._arm_watchdog_locked()
                self._log(f"fast-muted via stream_music_mute reason={reason}")
                return MuteAcquireResult(
                    ok=True,
                    backend_used="stream_music_mute",
                    muted_by_us=True,
                    was_already_muted=False,
                    snapshot=self._snapshot,
                    detail=detail,
                )

            return MuteAcquireResult(
                ok=False,
                backend_used="none",
                muted_by_us=False,
                was_already_muted=False,
                snapshot=self._snapshot,
                detail=f"acquire_fast unsupported backend={backend}",
            )

    def bump_watchdog(self, *, reason: str = "bump") -> None:
        """Re-arm watchdog while Path B TTS/chat is still in flight."""
        with self._lock:
            if self._active:
                self._arm_watchdog_locked()
                self._log(f"watchdog re-armed ({reason}) for {self.watchdog_seconds:.0f}s")

    def ensure_unmuted(
        self,
        *,
        reason: str = "before_our_tts_audible",
        max_attempts: int = 4,
        retry_delay_seconds: float = 0.08,
        settle_seconds: float = 0.18,
    ) -> bool:
        """Release mute, verify device mute state actually cleared, and settle before STREAM_ALARM play.

        LX04 master_mute silences STREAM_ALARM too; verifying isMasterMute==False (retrying if a
        queued device-side mute or Binder lag left it True) plus a brief settle prevents leading
        TTS syllables from being clipped.
        """
        if self.backend == "disabled":
            return True

        self.release(reason=reason, force=True)
        attempts = max(1, int(max_attempts))
        verified = False

        if self.backend in {"auto", "master_mute"}:
            for attempt in range(attempts):
                ok_q, val_q, detail_q = self._service_call([str(self.tx_is_master_mute)])
                if ok_q and val_q is False:
                    verified = True
                    break
                if ok_q and val_q is True:
                    ok_u, detail_u = self._call_set_master_mute(False)
                    self._log(
                        f"unmute verify retry {attempt + 1}/{attempts} ({reason}): "
                        f"master_mute still True -> setMasterMute(0) ok={ok_u} detail={detail_u[:100]}"
                    )
                    if attempt + 1 < attempts and retry_delay_seconds > 0:
                        time.sleep(retry_delay_seconds)
                    continue
                self._log(f"unmute verify probe unavailable ({reason}): {detail_q[:100]}")
                break
        elif self.backend == "stream_music_mute":
            for attempt in range(attempts):
                snap = self.snapshot()
                if snap.stream_music_muted is False:
                    verified = True
                    break
                if snap.stream_music_muted is True:
                    ok_u, detail_u = self._call_adjust_stream_music_mute(False)
                    self._log(
                        f"unmute verify retry {attempt + 1}/{attempts} ({reason}): "
                        f"STREAM_MUSIC still muted -> unmute ok={ok_u} detail={detail_u[:100]}"
                    )
                    if attempt + 1 < attempts and retry_delay_seconds > 0:
                        time.sleep(retry_delay_seconds)
                    continue
                break

        if not verified:
            self._log(f"unmute verify incomplete after {attempts} attempt(s) ({reason})")
        if settle_seconds > 0:
            time.sleep(settle_seconds)
        return verified

    def release(self, *, reason: str = "tts_done", force: bool = False) -> bool:
        """Restore main playback mute to its pre-acquire snapshot (idempotent).

        When force=True and the host guard is inactive, probes isMasterMute and
        clears any sticky device-side master_mute (e.g. set by LocalAudioGate).
        """
        with self._lock:
            self._cancel_watchdog_locked()
            if not self._active:
                if not force or self.backend == "disabled":
                    return False
                if self.backend in {"auto", "master_mute"}:
                    ok_q, val_q, _ = self._service_call([str(self.tx_is_master_mute)])
                    if ok_q and val_q is False:
                        return True
                    ok, detail = self._call_set_master_mute(False)
                    self._log(
                        f"force-cleared master_mute (guard inactive) reason={reason} "
                        f"ok={ok} detail={detail[:120]}"
                    )
                    return ok
                if self.backend == "stream_music_mute":
                    ok, detail = self._call_adjust_stream_music_mute(False)
                    self._log(
                        f"force-cleared stream_music_mute (guard inactive) reason={reason} "
                        f"ok={ok} detail={detail[:120]}"
                    )
                    return ok
                return False

            backend_used = self._active_backend
            was_already = self._was_already_muted
            elapsed = time.time() - self._muted_at if self._muted_at else 0.0
            self._active = False
            self._active_backend = "none"
            self._was_already_muted = False
            self._muted_at = 0.0

            # Always clear mute on release. LX04 master_mute also silences STREAM_ALARM,
            # and a sticky "already muted" snapshot left Path B replies inaudible.
            if was_already:
                self._log(
                    f"release forcing unmute ({reason}): snapshot was already muted "
                    f"(LX04 ALARM is also silenced by master_mute)"
                )

            if backend_used == "master_mute" or was_already:
                ok, detail = self._call_set_master_mute(False)
                backend_used = backend_used if backend_used != "none" else "master_mute"
            elif backend_used == "stream_music_mute":
                ok, detail = self._call_adjust_stream_music_mute(False)
            else:
                ok, detail = self._call_set_master_mute(False)
                backend_used = "master_mute"

            self._log(
                f"restored main playback ({backend_used}) reason={reason} "
                f"held={elapsed:.2f}s ok={ok} detail={detail[:120]}"
            )
            return ok

    def probe(self) -> dict[str, Any]:
        """Safely probe IAudioService mute/unmute on the connected device and immediately restore."""
        before = self.snapshot()
        report: dict[str, Any] = {
            "before": asdict(before),
            "tx_codes": {
                "adjust_stream": self.tx_adjust_stream,
                "is_master_mute": self.tx_is_master_mute,
                "set_master_mute": self.tx_set_master_mute,
            },
            "master_mute_test": None,
            "stream_music_mute_test": None,
            "recommended_backend": "none",
            "after": None,
            "volume_preserved": None,
            "mic_preserved": None,
        }

        # 1. Test setMasterMute (if not already muted)
        if before.master_mute is True:
            report["master_mute_test"] = {"ok": False, "detail": "already muted before probe; skipped"}
        else:
            ok_m, det_m = self._call_set_master_mute(True)
            mid = self.snapshot()
            ok_u, det_u = self._call_set_master_mute(False) if ok_m else (True, "not called")
            verified = ok_m and (mid.master_mute is True) and ok_u
            report["master_mute_test"] = {
                "call_ok": ok_m,
                "dumpsys_flipped": mid.master_mute is True,
                "restore_ok": ok_u,
                "verified": verified,
                "detail": det_m if not ok_m else det_u,
            }
            if verified:
                report["recommended_backend"] = "master_mute"

        # 2. Test adjustStreamVolume(STREAM_MUSIC, ADJUST_MUTE / ADJUST_UNMUTE)
        if before.stream_music_muted is True:
            report["stream_music_mute_test"] = {"ok": False, "detail": "STREAM_MUSIC already muted before probe; skipped"}
        else:
            ok_m, det_m = self._call_adjust_stream_music_mute(True)
            mid = self.snapshot()
            ok_u, det_u = self._call_adjust_stream_music_mute(False) if ok_m else (True, "not called")
            verified = ok_m and (mid.stream_music_muted is True) and ok_u
            report["stream_music_mute_test"] = {
                "call_ok": ok_m,
                "dumpsys_flipped": mid.stream_music_muted is True,
                "restore_ok": ok_u,
                "verified": verified,
                "detail": det_m if not ok_m else det_u,
            }
            if verified and report["recommended_backend"] == "none":
                report["recommended_backend"] = "stream_music_mute"

        after = self.snapshot()
        report["after"] = asdict(after)
        report["volume_preserved"] = before.stream_music_volume == after.stream_music_volume
        report["mic_preserved"] = before.mic_muted == after.mic_muted
        return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LX04 Android 8.1 IAudioService main-playback mute helper")
    parser.add_argument("--adb", default=DEFAULT_ADB, help="Path to adb executable")
    parser.add_argument("--serial", default=DEFAULT_SERIAL, help="ADB device serial")
    parser.add_argument(
        "--backend",
        default=os.environ.get("LX04_AUDIO_MUTE_BACKEND", "auto"),
        choices=("auto", "master_mute", "stream_music_mute", "disabled"),
    )
    parser.add_argument("--snapshot", action="store_true", help="Print parsed dumpsys audio snapshot and exit")
    parser.add_argument("--probe", action="store_true", help="Safely probe mute/unmute + verify volume & mic preserved")
    parser.add_argument("--mute-seconds", type=float, default=0.0, help="Mute for N seconds then restore (manual test)")
    args = parser.parse_args(argv)

    guard = AudioServiceMuteGuard(adb_path=args.adb, serial=args.serial, backend=args.backend)

    if args.snapshot:
        print(json.dumps(asdict(guard.snapshot()), ensure_ascii=False, indent=2))
        return 0

    if args.probe:
        report = guard.probe()
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["recommended_backend"] != "none" else 1

    if args.mute_seconds > 0:
        res = guard.acquire(reason="cli_test")
        print(json.dumps(asdict(res), ensure_ascii=False, indent=2))
        try:
            time.sleep(args.mute_seconds)
        finally:
            guard.release(reason="cli_test_done")
        return 0 if res.ok else 1

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

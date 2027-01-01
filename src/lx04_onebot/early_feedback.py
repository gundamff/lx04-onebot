"""Host-side early processing feedback: immediate thinking state and safe, cancellable filler speech.

Design invariants:
- No fake model-side streaming API: this layer operates strictly on the host side as soon as user
  text is accepted (turn-based Path B or realtime Mode 3).
- Visual feedback transitions the orb/pet into ``thinking`` immediately (never mirroring user text
  onto the AI line; preserving ``keep_orb=True``).
- Spoken filler is strictly bounded by a monotonic per-turn generation token and never steals the
  formal answer:
  * Waiting past ``min_expected_wait_ms`` before playing skips filler on fast responses.
  * If formal reply audio becomes ready while waiting or synthesizing, filler is abandoned and
    never played.
  * If filler is already playing when formal audio / barge-in arrives, ``stop_fn`` is invoked
    synchronously before formal playback starts.
  * Filler synthesis always forces ``play_audio=False`` (disk cache only; never plays on PC speakers).
  * Cached filler filenames share the ``early_filler_`` prefix so completion hooks leave the orb in
    ``thinking`` without hanging up or going idle.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import shutil
import threading
import time
import uuid
import wave
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from lx04_onebot.config import (
    DEFAULT_EARLY_FEEDBACK_PHRASES,
    EarlyFeedbackConfig,
    TTSConfig,
)
from lx04_onebot.text import markdown_to_speaker_plain
from lx04_onebot.tts.factory import create_tts_provider
from lx04_onebot.tts.segmented import ensure_wav_leading_silence
from lx04_onebot.tts.wav_fallback import synthesize_fallback_wav

logger = logging.getLogger(__name__)

EARLY_FILLER_FILENAME_PREFIX = "early_filler_"
DEFAULT_FILLER_PHRASES: tuple[str, ...] = DEFAULT_EARLY_FEEDBACK_PHRASES
MAX_FILLER_DURATION_MS = 2200
DEFAULT_FILLER_LEADING_SILENCE_MS = 100
_FILLER_URL_TOKEN_RE = re.compile(r"(?:^|[/=])early_filler_[A-Za-z0-9_-]+\.(?:wav|mp3)(?:$|[?\s&])", re.I)


def is_early_filler_audio_url(value: str | None) -> bool:
    """Return True when an audio filename, URL, or logcat line references an early filler clip."""
    raw = (value or "").strip()
    if not raw:
        return False
    base = Path(raw.split("?", 1)[0]).name
    if base.lower().startswith(EARLY_FILLER_FILENAME_PREFIX):
        return True
    return bool(_FILLER_URL_TOKEN_RE.search(raw))


def pick_filler_phrase(
    user_text: str,
    phrases: Sequence[str] = DEFAULT_FILLER_PHRASES,
    *,
    salt: int = 0,
) -> str:
    """Deterministically pick a short neutral filler phrase by hashing user_text (+ optional salt)."""
    cleaned_phrases = [str(p).strip() for p in phrases if isinstance(p, str) and p.strip()]
    if not cleaned_phrases:
        return ""
    norm_text = (user_text or "").strip()
    digest = hashlib.sha1(norm_text.encode("utf-8")).digest()
    idx = (int.from_bytes(digest[:4], "big") + int(salt)) % len(cleaned_phrases)
    return cleaned_phrases[idx]


def build_thinking_visual_payload(
    user_text: str,
    *,
    stage: str = "waiting_agent",
    thinking_label: str = "思考中…",
    started_at_ms: int | None = None,
    turn_source: str | None = None,
) -> dict[str, Any]:
    """Build a normalized visual early-feedback payload for ``/api/orb/state``."""
    detail = (thinking_label or "").strip() or "思考中…"
    cleaned_user = markdown_to_speaker_plain(user_text or "")
    started = int(started_at_ms) if (started_at_ms is not None and started_at_ms > 0) else int(time.time() * 1000)
    payload: dict[str, Any] = {
        "state": "thinking",
        "subtitle": detail,
        "user_text": cleaned_user,
        "thinking_stage": (stage or "waiting_agent").strip() or "waiting_agent",
        "thinking_detail": detail,
        "thinking_started_at_ms": started,
        "keep_orb": True,
    }
    if turn_source:
        payload["turn_source"] = turn_source
    return payload


def wav_duration_ms(wav_path: Path) -> int:
    """Return PCM WAV duration in milliseconds (0 if unreadable or invalid)."""
    try:
        with wave.open(str(wav_path), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate() or 0
            if frames <= 0 or rate <= 0:
                return 0
            return max(1, int(frames * 1000 / rate))
    except Exception:
        return 0


def read_wav_pcm16(wav_path: Path) -> tuple[bytes, int, int, int] | None:
    """Read (pcm_bytes, sample_rate_hz, channels, duration_ms) from a 16-bit PCM WAV file."""
    try:
        with wave.open(str(wav_path), "rb") as wf:
            if wf.getsampwidth() != 2:
                return None
            rate = wf.getframerate()
            channels = wf.getnchannels()
            nframes = wf.getnframes()
            if rate <= 0 or channels <= 0 or nframes <= 0:
                return None
            pcm = wf.readframes(nframes)
            dur_ms = max(1, int(nframes * 1000 / rate))
            return pcm, rate, channels, dur_ms
    except Exception:
        return None


@dataclass(frozen=True)
class FillerAudioClip:
    """Cached or freshly synthesized short filler audio clip."""

    phrase: str
    wav_path: Path | None
    audio_url: str
    duration_ms: int
    provider: str = "wav_fallback"
    cached: bool = False


@dataclass(frozen=True)
class EarlyFeedbackTurn:
    """Generation-stamped early feedback handle for one accepted user turn."""

    generation: int
    user_text: str
    phrase: str
    stage: str
    thinking_detail: str
    started_at_ms: int


class FillerAudioCache:
    """Disk-backed cache for short neutral filler WAVs (never plays on host PC speakers)."""

    def __init__(
        self,
        cache_dir: str | Path = Path("audio_cache") / "early_filler",
        *,
        synthesizer: Callable[[str, Path], tuple[Path, str]] | None = None,
        volume: int = 85,
        secrets_file: Path | None = None,
    ) -> None:
        self._cache_dir = Path(cache_dir)
        self._synthesizer = synthesizer
        self._secrets_file = secrets_file
        self._default_volume = max(10, min(100, int(volume)))
        self._lock = threading.Lock()
        self._key_locks: dict[str, threading.Lock] = {}

    @property
    def cache_dir(self) -> Path:
        return self._cache_dir

    def _lock_for(self, key: str) -> threading.Lock:
        with self._lock:
            lk = self._key_locks.get(key)
            if lk is None:
                lk = threading.Lock()
                self._key_locks[key] = lk
            return lk

    @staticmethod
    def _provider_tag(tts_config: TTSConfig | None) -> tuple[str, str]:
        if tts_config is None:
            return ("wav_fallback", "default")
        prov = (tts_config.provider or "wav_fallback").strip().lower()
        if prov in {"wav_fallback", "console_stub"}:
            return ("wav_fallback", str(tts_config.volume))
        if prov == "mimo_tts":
            return ("mimo_tts", f"{tts_config.mimo_model}:{tts_config.mimo_voice}")
        if prov == "edge_tts":
            return ("edge_tts", tts_config.edge_tts_voice)
        if prov == "http":
            return ("http", f"{tts_config.http_endpoint}:{tts_config.http_voice}")
        return (prov, f"{tts_config.voice}:{tts_config.mimo_voice}:{tts_config.rate:.2f}")

    def cache_path_for(self, phrase: str, *, tts_config: TTSConfig | None = None) -> Path:
        cleaned = (phrase or "").strip()
        prov_tag, voice_tag = self._provider_tag(tts_config)
        raw_key = f"{prov_tag}|{voice_tag}|{cleaned}"
        digest = hashlib.sha1(raw_key.encode("utf-8")).hexdigest()[:12]
        return self._cache_dir / f"{EARLY_FILLER_FILENAME_PREFIX}{digest}.wav"

    def _synthesize_to_path(
        self,
        phrase: str,
        target_path: Path,
        *,
        tts_config: TTSConfig | None,
    ) -> tuple[Path, str]:
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        if self._synthesizer is not None:
            out_path, prov = self._synthesizer(phrase, target_path)
            return Path(out_path), str(prov or "custom")

        prov_name = (tts_config.provider if tts_config is not None else "wav_fallback").strip().lower()
        volume = tts_config.volume if tts_config is not None else self._default_volume

        # Fast offline path: pure-stdlib wav_fallback (always <= ~1s for short filler phrases).
        if tts_config is None or prov_name in {"wav_fallback", "console_stub"}:
            tmp_path = target_path.with_name(f".tmp_{uuid.uuid4().hex[:8]}_{target_path.name}")
            try:
                synthesize_fallback_wav(phrase, tmp_path, volume=volume)
                os.replace(tmp_path, target_path)
            finally:
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
            return target_path, "wav_fallback"

        # Configured TTS provider: strictly force play_audio=False and save_audio=True so we
        # NEVER play on PC speakers, then validate/cache a short WAV (falling back to wav_fallback).
        safe_tts_cfg = replace(
            tts_config,
            play_audio=False,
            save_audio=True,
            output_dir=str(self._cache_dir),
            mimo_timeout_seconds=min(float(tts_config.mimo_timeout_seconds), 8.0),
            http_timeout_seconds=min(float(tts_config.http_timeout_seconds), 6.0),
        )
        try:
            provider = create_tts_provider(safe_tts_cfg, secrets_file=self._secrets_file)
            res = asyncio.run(provider.speak(phrase))
            if res is not None and res.audio_path:
                produced = Path(res.audio_path)
                if produced.is_file() and produced.suffix.lower() == ".wav":
                    dur = wav_duration_ms(produced)
                    if 0 < dur <= MAX_FILLER_DURATION_MS * 2:
                        if produced.resolve() != target_path.resolve():
                            shutil.copyfile(produced, target_path)
                            try:
                                produced.unlink()
                            except OSError:
                                pass
                        ensure_wav_leading_silence(target_path, min_lead_ms=DEFAULT_FILLER_LEADING_SILENCE_MS)
                        return target_path, res.provider or prov_name
                if produced.is_file() and produced.resolve() != target_path.resolve():
                    try:
                        produced.unlink()
                    except OSError:
                        pass
        except Exception as exc:
            logger.debug("Early filler TTS synthesis (%s) failed; falling back to wav_fallback: %s", prov_name, exc)

        tmp_path = target_path.with_name(f".tmp_{uuid.uuid4().hex[:8]}_{target_path.name}")
        try:
            synthesize_fallback_wav(phrase, tmp_path, volume=volume)
            os.replace(tmp_path, target_path)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
        return target_path, "wav_fallback"

    def get_or_synthesize(
        self,
        phrase: str,
        *,
        tts_config: TTSConfig | None = None,
    ) -> FillerAudioClip | None:
        """Return a cached filler WAV clip, synthesizing on first use (never plays on host)."""
        cleaned = (phrase or "").strip()
        if not cleaned:
            return None
        target = self.cache_path_for(cleaned, tts_config=tts_config)
        if target.is_file():
            dur = wav_duration_ms(target)
            if dur > 0:
                prov_tag, _ = self._provider_tag(tts_config)
                return FillerAudioClip(
                    phrase=cleaned,
                    wav_path=target,
                    audio_url=f"/api/audio/{target.name}",
                    duration_ms=dur,
                    provider=prov_tag,
                    cached=True,
                )

        with self._lock_for(target.name):
            if target.is_file():
                dur = wav_duration_ms(target)
                if dur > 0:
                    prov_tag, _ = self._provider_tag(tts_config)
                    return FillerAudioClip(
                        phrase=cleaned,
                        wav_path=target,
                        audio_url=f"/api/audio/{target.name}",
                        duration_ms=dur,
                        provider=prov_tag,
                        cached=True,
                    )
            out_path, prov = self._synthesize_to_path(cleaned, target, tts_config=tts_config)
            dur = wav_duration_ms(out_path)
            return FillerAudioClip(
                phrase=cleaned,
                wav_path=out_path,
                audio_url=f"/api/audio/{out_path.name}",
                duration_ms=dur,
                provider=prov,
                cached=False,
            )


class EarlyFeedbackController:
    """Thread-safe generation-guarded coordinator for host-side early filler playback.

    Lock ordering invariant (strictly deadlock-free):
    ``_playback_lock`` is ALWAYS acquired OUTSIDE ``_lock``. ``_lock`` only guards fast in-memory
    state updates and ``threading.Event`` signals, so ``cancel_for_formal_audio`` never blocks on
    slow synthesis or waiting sleeps.
    """

    def __init__(self, config: EarlyFeedbackConfig | None = None) -> None:
        self._config: EarlyFeedbackConfig = config if config is not None else EarlyFeedbackConfig()
        self._lock = threading.RLock()
        self._playback_lock = threading.Lock()

        self._generation: int = 0
        self._active_turn_gen: int = 0
        self._formal_started_gen: int = 0
        self._filler_playing_gen: int = 0
        self._cancel_events: dict[int, threading.Event] = {}
        self._stop_callbacks: dict[int, Callable[[], None]] = {}

        self.fillers_started: int = 0
        self.fillers_abandoned: int = 0
        self.fillers_cancelled: int = 0

    @property
    def config(self) -> EarlyFeedbackConfig:
        with self._lock:
            return self._config

    def update_config(self, config: EarlyFeedbackConfig) -> None:
        with self._lock:
            self._config = config

    def current_generation(self) -> int:
        with self._lock:
            return self._generation

    def is_filler_playing(self) -> bool:
        with self._lock:
            return self._filler_playing_gen > 0

    def is_generation_active(self, generation: int) -> bool:
        with self._lock:
            return (
                generation > 0
                and generation == self._active_turn_gen
                and generation > self._formal_started_gen
            )

    def _can_play_locked(self, generation: int, cancel_event: threading.Event) -> bool:
        return (
            not cancel_event.is_set()
            and generation > 0
            and generation == self._active_turn_gen
            and generation > self._formal_started_gen
        )

    def begin_turn(
        self,
        user_text: str,
        *,
        stage: str = "waiting_agent",
        thinking_label: str = "思考中…",
        salt: int = 0,
    ) -> EarlyFeedbackTurn:
        """Start a fresh generation for accepted user_text, cancelling any prior filler."""
        self.cancel()
        now_ms = int(time.time() * 1000)
        with self._lock:
            self._generation += 1
            gen = self._generation
            self._active_turn_gen = gen
            self._cancel_events[gen] = threading.Event()
            # Keep cancel event map bounded.
            for old_gen in list(self._cancel_events.keys()):
                if old_gen < gen - 4:
                    self._cancel_events.pop(old_gen, None)
            phrases = self._config.filler_phrases
        phrase = pick_filler_phrase(user_text, phrases, salt=salt or gen)
        detail = (thinking_label or "").strip() or "思考中…"
        return EarlyFeedbackTurn(
            generation=gen,
            user_text=(user_text or "").strip(),
            phrase=phrase,
            stage=(stage or "waiting_agent").strip() or "waiting_agent",
            thinking_detail=detail,
            started_at_ms=now_ms,
        )

    def schedule_filler(
        self,
        turn: EarlyFeedbackTurn,
        *,
        synth_fn: Callable[[str], FillerAudioClip | None],
        play_fn: Callable[[FillerAudioClip], bool],
        stop_fn: Callable[[], None] | None = None,
        prepare_play_fn: Callable[[FillerAudioClip], bool] | None = None,
        wait_ms: int | None = None,
        speak_enabled: bool | None = None,
    ) -> threading.Thread | None:
        """Run optional filler wait -> synth -> play asynchronously without blocking the caller."""
        with self._lock:
            cfg = self._config
            eff_speak = cfg.speak_filler if speak_enabled is None else bool(speak_enabled)
            if not cfg.enabled or not eff_speak or not turn.phrase:
                return None
            cancel_ev = self._cancel_events.get(turn.generation)
            if cancel_ev is None or not self._can_play_locked(turn.generation, cancel_ev):
                self.fillers_abandoned += 1
                return None
            delay_ms = cfg.min_expected_wait_ms if wait_ms is None else max(0, int(wait_ms))

        def _worker() -> None:
            try:
                if delay_ms > 0:
                    if cancel_ev.wait(delay_ms / 1000.0):
                        with self._lock:
                            self.fillers_abandoned += 1
                        return
                with self._lock:
                    if not self._can_play_locked(turn.generation, cancel_ev):
                        self.fillers_abandoned += 1
                        return

                clip = synth_fn(turn.phrase)
                if clip is None or not (clip.audio_url or clip.wav_path):
                    with self._lock:
                        self.fillers_abandoned += 1
                    return

                with self._lock:
                    if not self._can_play_locked(turn.generation, cancel_ev):
                        self.fillers_abandoned += 1
                        return

                if prepare_play_fn is not None:
                    prep_ok = bool(prepare_play_fn(clip))
                    if not prep_ok:
                        with self._lock:
                            self.fillers_abandoned += 1
                        return

                with self._playback_lock:
                    with self._lock:
                        if not self._can_play_locked(turn.generation, cancel_ev):
                            self.fillers_abandoned += 1
                            return
                        self._filler_playing_gen = turn.generation
                        if stop_fn is not None:
                            self._stop_callbacks[turn.generation] = stop_fn
                        self.fillers_started += 1

                    played = False
                    try:
                        played = bool(play_fn(clip))
                    except Exception as exc:
                        logger.warning("Early filler play_fn failed (gen=%s): %s", turn.generation, exc)
                        played = False

                    if not played:
                        with self._lock:
                            if self._filler_playing_gen == turn.generation:
                                self._filler_playing_gen = 0
                            self._stop_callbacks.pop(turn.generation, None)
            except Exception as exc:
                logger.warning("Early filler worker error (gen=%s): %s", turn.generation, exc)
                with self._lock:
                    self.fillers_abandoned += 1

        thread = threading.Thread(
            target=_worker,
            name=f"lx04-early-filler-{turn.generation}",
            daemon=True,
        )
        thread.start()
        return thread

    def mark_filler_finished(self, generation: int | None = None) -> None:
        """Record natural filler completion so formal TTS does not issue a redundant stop."""
        with self._lock:
            if generation is None or self._filler_playing_gen == generation:
                old_gen = self._filler_playing_gen
                self._filler_playing_gen = 0
                if old_gen:
                    self._stop_callbacks.pop(old_gen, None)

    def _cancel_internal(self, *, generation: int | None, mark_formal: bool) -> bool:
        with self._lock:
            target_gen = self._generation if generation is None else max(0, int(generation))
            if mark_formal:
                self._formal_started_gen = max(self._formal_started_gen, target_gen)
            if generation is None or self._active_turn_gen <= target_gen:
                self._active_turn_gen = 0
            for g, ev in list(self._cancel_events.items()):
                if generation is None or g <= target_gen:
                    ev.set()

        with self._playback_lock:
            with self._lock:
                playing_gen = self._filler_playing_gen
                should_stop = bool(playing_gen) and (generation is None or playing_gen <= target_gen)
                stop_cb = self._stop_callbacks.pop(playing_gen, None) if should_stop else None
                if should_stop:
                    self._filler_playing_gen = 0
                    self.fillers_cancelled += 1
            if should_stop:
                if stop_cb is not None:
                    try:
                        stop_cb()
                    except Exception as exc:
                        logger.warning("Early filler stop_fn failed (gen=%s): %s", playing_gen, exc)
                return True
        return False

    def cancel_for_formal_audio(self, generation: int | None = None) -> bool:
        """Mark formal speaking started and synchronously stop any active filler playback."""
        return self._cancel_internal(generation=generation, mark_formal=True)

    def cancel(self, generation: int | None = None) -> bool:
        """Cancel pending or active filler (e.g. barge-in, wake reset, hangup, error)."""
        return self._cancel_internal(generation=generation, mark_formal=False)

    def reset(self) -> None:
        """Cancel active filler and reset counters (primarily for tests)."""
        self.cancel()
        with self._lock:
            self._generation = 0
            self._active_turn_gen = 0
            self._formal_started_gen = 0
            self._filler_playing_gen = 0
            self._cancel_events.clear()
            self._stop_callbacks.clear()
            self.fillers_started = 0
            self.fillers_abandoned = 0
            self.fillers_cancelled = 0

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "generation": self._generation,
                "active_turn_gen": self._active_turn_gen,
                "formal_started_gen": self._formal_started_gen,
                "filler_playing_gen": self._filler_playing_gen,
                "fillers_started": self.fillers_started,
                "fillers_abandoned": self.fillers_abandoned,
                "fillers_cancelled": self.fillers_cancelled,
            }

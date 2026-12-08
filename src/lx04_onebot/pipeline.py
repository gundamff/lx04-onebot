"""Turn-based Q&A pipeline orchestrator for lx04-onebot.

Flow (Mode 2 - OneBot):
  stock wake/arbitration -> (only if ARBITRATION_WON & takeover enabled) stock ASR text
  -> OneBot v11 agent (e.g. AstrBot / local echo) or future Daily Management bridge
  -> pluggable real/local TTS playback

Mode 1 (stock_xiaoai): passes through to stock XiaoAI without hijacking Q&A (never disables Mi Home).
Mode 3 (realtime_voice): hands off wake/audio to bidirectional realtime voice backend (bypasses OneBot).

Note: Mode 2 is intentionally turn-based Q&A; barge-in capability is weaker
than Mode 3 end-to-end real-time full-duplex speech backends.
"""

from __future__ import annotations

import inspect
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime

from lx04_onebot.bridge.base import (
    BridgeRequest,
    DailyManagementBridge,
    should_route_to_bridge,
)
from lx04_onebot.config import (
    ConversationConfig,
    DailyManagementBridgeConfig,
    OneBotConfig,
    PipelineConfig,
)
from lx04_onebot.models import (
    AgentReply,
    AsrTranscript,
    ConversationMode,
    DeviceEvent,
    DeviceEventType,
    OrbDisplayState,
    PipelineState,
    TTSResult,
    TurnRecord,
    pipeline_to_orb_state,
    utc_now,
)
from lx04_onebot.onebot.base import AgentGateway
from lx04_onebot.text import markdown_to_speaker_plain
from lx04_onebot.tts.base import TTSProvider
from lx04_onebot.tts.segmented import speak_plain_segmented

logger = logging.getLogger(__name__)

StateCallback = Callable[[PipelineState, OrbDisplayState, str], Awaitable[None] | None]


class TurnBasedPipeline:
    """State-machine coordinator enforcing conversation mode, arbitration, dedup, timeouts, and TTS."""

    def __init__(
        self,
        *,
        pipeline_config: PipelineConfig,
        onebot_config: OneBotConfig,
        gateway: AgentGateway,
        tts: TTSProvider,
        bridge: DailyManagementBridge | None = None,
        bridge_config: DailyManagementBridgeConfig | None = None,
        conversation_config: ConversationConfig | None = None,
        on_state_change: StateCallback | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> None:
        self._cfg = pipeline_config
        self._onebot_cfg = onebot_config
        self._gateway = gateway
        self._tts = tts
        self._bridge = bridge
        self._bridge_cfg = bridge_config or DailyManagementBridgeConfig()
        self._conversation_cfg = conversation_config or ConversationConfig(mode="onebot")
        self._on_state_change = on_state_change
        self._should_cancel = should_cancel
        self._cancelled = False

        self._state: PipelineState = PipelineState.IDLE
        self._arbitration_won_at: datetime | None = None
        self._last_asr_text: str | None = None
        self._last_asr_at: datetime | None = None

    @property
    def state(self) -> PipelineState:
        return self._state

    @property
    def orb_state(self) -> OrbDisplayState:
        return pipeline_to_orb_state(self._state)

    @property
    def conversation_mode(self) -> ConversationMode:
        return ConversationMode(self._conversation_cfg.mode)

    def _is_cancelled(self) -> bool:
        if self._cancelled:
            return True
        if self._should_cancel is not None:
            try:
                return bool(self._should_cancel())
            except Exception:
                return False
        return False

    def cancel(self) -> None:
        """Mark the active pipeline turn as cancelled."""
        self._cancelled = True

    async def _set_state(self, new_state: PipelineState, subtitle: str = "") -> None:
        if self._is_cancelled() and new_state != PipelineState.IDLE:
            return
        self._state = new_state
        if self._on_state_change is not None:
            res = self._on_state_change(new_state, pipeline_to_orb_state(new_state), subtitle)
            if inspect.isawaitable(res):
                await res

    def reset(self) -> None:
        """Reset pipeline back to IDLE synchronously."""
        self._state = PipelineState.IDLE
        self._arbitration_won_at = None

    async def _reset_async(self, subtitle: str = "") -> None:
        self._arbitration_won_at = None
        await self._set_state(PipelineState.IDLE, subtitle)

    async def handle_event(self, event: DeviceEvent) -> TurnRecord | None:
        """Consume a single normalized device event and advance the turn state machine."""
        mode = self.conversation_mode
        if mode == ConversationMode.STOCK_XIAOAI:
            logger.debug("Conversation mode is stock_xiaoai; passing event %s through.", event.event_type)
            return None

        if mode == ConversationMode.REALTIME_VOICE:
            logger.info(
                "Conversation mode is realtime_voice; event %s should be handled by RealtimeVoiceBackend (bypasses OneBot).",
                event.event_type,
            )
            return None

        etype = event.event_type

        if etype == DeviceEventType.WAKE_HEARD:
            if self._state == PipelineState.IDLE:
                await self._set_state(PipelineState.WAKE_HEARD, "听到唤醒词「小爱同学」")
                logger.debug("Wake heard (awaiting nearby arbitration): %s", event.device_id)
            return None

        if etype == DeviceEventType.ARBITRATION_LOST:
            if self._state in {PipelineState.WAKE_HEARD, PipelineState.ARBITRATION_WON}:
                logger.debug("Nearby arbitration lost; returning to IDLE.")
                await self._reset_async("")
            return None

        if etype == DeviceEventType.TTS_CARD_OBSERVED:
            logger.debug("Observed stock TtsCard cue (device=%s).", event.device_id)
            return None

        if etype == DeviceEventType.ARBITRATION_WON:
            if not self._cfg.takeover_on_arbitration_won:
                logger.info("Arbitration won, but takeover_on_arbitration_won=False; skipping takeover.")
                await self._reset_async("")
                return None
            if self._state == PipelineState.SPEAKING and self._cfg.allow_barge_in_on_new_wake:
                logger.info("New arbitration win during playback; requesting best-effort TTS stop.")
                await self._tts.stop()
            self._arbitration_won_at = event.timestamp
            await self._set_state(PipelineState.ARBITRATION_WON, "正在聆听…")
            logger.info("Device %s won nearby arbitration; waiting for stock ASR text.", event.device_id)
            return None

        if etype == DeviceEventType.ASR_FINAL:
            return await self._handle_asr_final(event)

        return None

    async def submit_text_turn(self, text: str, *, device_id: str = "pc-preview") -> TurnRecord | None:
        """Convenience helper for PC manual/script/Web text input testing."""
        now = utc_now()
        await self.handle_event(
            DeviceEvent(event_type=DeviceEventType.ARBITRATION_WON, device_id=device_id, timestamp=now)
        )
        return await self.handle_event(
            DeviceEvent(
                event_type=DeviceEventType.ASR_FINAL,
                device_id=device_id,
                text=text,
                timestamp=now,
            )
        )

    async def _handle_asr_final(self, event: DeviceEvent) -> TurnRecord | None:
        if self._state != PipelineState.ARBITRATION_WON:
            logger.debug(
                "Ignoring ASR_FINAL in state=%s (device did not win arbitration).",
                self._state.value,
            )
            return None

        if self._arbitration_won_at is not None:
            elapsed = (event.timestamp - self._arbitration_won_at).total_seconds()
            if elapsed > self._cfg.asr_timeout_seconds:
                logger.warning(
                    "ASR arrived %.2fs after arbitration (>%.2fs); dropping.",
                    elapsed,
                    self._cfg.asr_timeout_seconds,
                )
                await self._reset_async("")
                return None

        text = event.text.strip()
        if not text:
            logger.debug("Empty ASR transcript; returning to IDLE.")
            await self._reset_async("")
            return None

        if self._is_duplicate_asr(text, event.timestamp):
            logger.info(
                "Duplicate ASR text within %.2fs window; skipping.",
                self._cfg.asr_dedup_window_seconds,
            )
            await self._reset_async("")
            return None

        self._last_asr_text = text
        self._last_asr_at = event.timestamp

        started_at = utc_now()
        transcript = AsrTranscript(
            text=text,
            device_id=event.device_id,
            is_final=True,
            timestamp=event.timestamp,
            raw_line=event.raw_line,
            metadata=dict(event.metadata),
        )

        await self._set_state(PipelineState.WAITING_AGENT, text)
        t0 = time.perf_counter()
        try:
            reply = await self._dispatch_utterance(transcript)
        except Exception:
            logger.exception("Failed to obtain reply for utterance %r", text)
            await self._reset_async("")
            raise
        onebot_ms = int((time.perf_counter() - t0) * 1000)

        if self._is_cancelled():
            logger.info("Turn cancelled before TTS synthesis for utterance %r", text)
            await self._reset_async("")
            return None

        spoken = False
        audio_path: str | None = None
        tts_provider = ""
        tts_detail = ""
        tts_segments: tuple = ()
        tts_first_segment_ms = 0
        tts_total_synth_ms = 0
        tts_concat_used = False
        reply_text = markdown_to_speaker_plain(reply.text)
        if reply_text:
            await self._set_state(PipelineState.SPEAKING, reply_text)
            try:
                t1 = time.perf_counter()
                tts_res = await speak_plain_segmented(self._tts, reply_text)
                tts_ms = int((time.perf_counter() - t1) * 1000)
                logger.info(
                    "turn timing onebot_ms=%s tts_ms=%s tts_first_seg_ms=%s tts_seg_count=%s reply_chars=%s source=%s",
                    onebot_ms,
                    tts_ms,
                    getattr(tts_res, "first_segment_ms", 0) if tts_res else 0,
                    len(getattr(tts_res, "segments", ()) or ()) if tts_res else 0,
                    len(reply_text),
                    getattr(reply, "source", ""),
                )
                if isinstance(tts_res, TTSResult):
                    audio_path = tts_res.audio_path
                    tts_provider = tts_res.provider
                    tts_detail = tts_res.detail
                    tts_segments = tuple(tts_res.segments or ())
                    tts_first_segment_ms = int(tts_res.first_segment_ms or 0)
                    tts_total_synth_ms = int(tts_res.total_synth_ms or tts_ms)
                    tts_concat_used = bool(tts_res.concat_used)
                spoken = True
            finally:
                if self._state == PipelineState.SPEAKING:
                    await self._reset_async(reply_text)
        else:
            await self._reset_async("")

        return TurnRecord(
            user_text=text,
            reply_text=reply_text,
            reply_source=reply.source,
            spoken=spoken,
            started_at=started_at,
            audio_path=audio_path,
            tts_provider=tts_provider,
            tts_detail=tts_detail,
            tts_segments=tts_segments,
            tts_first_segment_ms=tts_first_segment_ms,
            tts_total_synth_ms=tts_total_synth_ms,
            tts_concat_used=tts_concat_used,
            turn_complete=bool(getattr(reply, "turn_complete", True)),
        )

    def _is_duplicate_asr(self, text: str, timestamp: datetime) -> bool:
        if self._last_asr_text != text or self._last_asr_at is None:
            return False
        delta = (timestamp - self._last_asr_at).total_seconds()
        return 0.0 <= delta <= self._cfg.asr_dedup_window_seconds

    async def _dispatch_utterance(self, transcript: AsrTranscript) -> AgentReply:
        if (
            self._bridge is not None
            and self._bridge_cfg.enabled
            and self._bridge.is_connected
            and should_route_to_bridge(transcript.text, self._bridge_cfg.route_prefixes)
        ):
            bridge_resp = await self._bridge.forward(
                BridgeRequest(
                    text=transcript.text,
                    device_id=transcript.device_id,
                    user_id=self._onebot_cfg.user_id,
                )
            )
            if bridge_resp.handled:
                return AgentReply(
                    text=bridge_resp.reply_text,
                    source="daily-management-bridge",
                    metadata=dict(bridge_resp.metadata),
                )

        return await self._gateway.ask(
            transcript,
            timeout_seconds=self._cfg.agent_reply_timeout_seconds,
        )

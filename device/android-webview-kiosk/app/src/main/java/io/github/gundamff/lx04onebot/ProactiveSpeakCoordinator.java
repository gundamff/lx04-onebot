package io.github.gundamff.lx04onebot;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * Orchestrates proactive orb activation and TTS playback for the Speaker APK's
 * public LAN HTTP contract (/v1/health, /v1/show-orb, /v1/speak, /v1/stop).
 *
 * Pure Java (zero Android imports) via the DeviceBridge interface so the complete
 * state machine, unmute ordering, host-assist fallback, and return-timer guards
 * can be verified end-to-end on a desktop JVM as well as inside KioskKeepAliveService.
 */
final class ProactiveSpeakCoordinator {
    interface DeviceBridge {
        String getAppName();
        String getPackageName();
        String getVersionName();
        String getPersistedUiUrl();
        int getHttpPort();
        boolean isPhoneBoxInstalled();
        boolean isAudioMuted();
        boolean isTtsPlaybackActive();
        void restoreAudioGate(String reason);
        void wakeScreenBestEffort();
        void bringPhoneBoxToFrontBestEffort();
        void showLegacyOrbFallback(String state, String subtitle, String userText, String audioUrl);
        boolean playStreamAlarmTts(String hostOrigin, String audioUrl, Runnable onFinished);
        void stopPlayback();
        void logInfo(String message);
        void logWarn(String message);
    }

    static final class ApiResponse {
        final int statusCode;
        final Map<String, Object> body;

        ApiResponse(int statusCode, Map<String, Object> body) {
            this.statusCode = statusCode;
            this.body = body;
        }
    }

    private final DeviceBridge device;
    private final HostAssistClient hostAssist;
    private final AtomicInteger proactiveSeq = new AtomicInteger(0);

    private volatile String currentOrbState = "idle";
    private volatile boolean currentKeepOrb = false;
    private volatile boolean proactiveSpeaking = false;
    private volatile String lastHostOrigin = "";
    private volatile String lastAudioUrl = "";

    ProactiveSpeakCoordinator(DeviceBridge device, HostAssistClient hostAssist) {
        this.device = device;
        this.hostAssist = hostAssist != null ? hostAssist : new HostAssistClient();
    }

    ApiResponse handleHealth(String clientRemoteIp) {
        List<String> candidates = SpeakerApiContract.resolveHostOriginCandidates(
                null,
                device.getPersistedUiUrl(),
                clientRemoteIp
        );
        String resolvedOrigin = !lastHostOrigin.isEmpty() ? lastHostOrigin : candidates.get(0);
        boolean speakingNow = proactiveSpeaking || device.isTtsPlaybackActive();

        Map<String, Object> resp = new LinkedHashMap<>();
        resp.put("ok", true);
        resp.put("app", device.getAppName());
        resp.put("package", device.getPackageName());
        resp.put("version", device.getVersionName());
        resp.put("api_version", SpeakerApiContract.API_VERSION);
        resp.put("port", device.getHttpPort());
        resp.put("host_origin", resolvedOrigin);
        resp.put("speaking", speakingNow);
        resp.put("orb_state", currentOrbState);
        resp.put("keep_orb", currentKeepOrb);
        resp.put("audio_muted", device.isAudioMuted());
        resp.put("phonebox_installed", device.isPhoneBoxInstalled());
        resp.put("endpoints", Arrays.asList(
                "GET " + SpeakerApiContract.ROUTE_HEALTH,
                "POST " + SpeakerApiContract.ROUTE_SHOW_ORB,
                "POST " + SpeakerApiContract.ROUTE_SPEAK,
                "POST " + SpeakerApiContract.ROUTE_STOP,
                "POST " + SpeakerApiContract.ROUTE_REALTIME_MIC_START,
                "POST " + SpeakerApiContract.ROUTE_REALTIME_MIC_STOP,
                "POST " + SpeakerApiContract.ROUTE_REALTIME_DUPLEX_START,
                "POST " + SpeakerApiContract.ROUTE_REALTIME_DUPLEX_STOP,
                "POST " + SpeakerApiContract.ROUTE_CONFIG_SYNC,
                "GET " + SpeakerApiContract.ROUTE_CONFIG_STATUS
        ));
        return new ApiResponse(200, resp);
    }

    ApiResponse handleShowOrb(SpeakerApiContract.ShowOrbRequest req, String clientRemoteIp) {
        int mySeq = proactiveSeq.incrementAndGet();
        device.wakeScreenBestEffort();
        device.logInfo("proactive_orb show seq=" + mySeq + " state=" + req.state + " keep_orb=" + req.keepOrb);

        List<String> candidates = SpeakerApiContract.resolveHostOriginCandidates(
                req.hostOrigin,
                device.getPersistedUiUrl(),
                clientRemoteIp
        );

        String subtitle = req.subtitle;
        String thinkingDetail = req.thinkingDetail;
        String thinkingStage = "";
        long thinkingStartedAtMs = 0L;
        if ("thinking".equals(req.state)) {
            thinkingStage = "waiting_agent";
            thinkingDetail = SpeakerApiContract.firstNonEmpty(thinkingDetail, subtitle, "准备播报…");
            if (subtitle.isEmpty()) {
                subtitle = thinkingDetail;
            }
            thinkingStartedAtMs = System.currentTimeMillis();
        }

        HostAssistClient.OrbAssistResult orbRes = hostAssist.assistShowOrb(
                candidates,
                new HostAssistClient.OrbAssistRequest(
                        req.state,
                        subtitle,
                        req.userText,
                        req.source,
                        req.keepOrb,
                        req.keepOrb,
                        "",
                        0L,
                        0L,
                        thinkingStage,
                        thinkingDetail,
                        thinkingStartedAtMs
                )
        );

        boolean fallbackActivity = false;
        if (req.keepOrb) {
            if (orbRes.phoneboxGotoOk) {
                device.bringPhoneBoxToFrontBestEffort();
            } else {
                device.showLegacyOrbFallback(req.state, subtitle, req.userText, null);
                fallbackActivity = true;
            }
        }

        if (!orbRes.originUsed.isEmpty()) {
            lastHostOrigin = orbRes.originUsed;
        }
        currentOrbState = req.state;
        currentKeepOrb = req.keepOrb;

        Map<String, Object> resp = new LinkedHashMap<>();
        resp.put("ok", true);
        resp.put("action", "show_orb");
        resp.put("seq", mySeq);
        resp.put("orb_state", req.state);
        resp.put("keep_orb", req.keepOrb);
        resp.put("phonebox_goto", orbRes.phoneboxGotoOk);
        resp.put("phonebox_push", orbRes.phoneboxPushOk);
        resp.put("fallback_activity", fallbackActivity);
        resp.put("host_assist_ok", orbRes.ok);
        resp.put("host_origin", orbRes.originUsed);
        if (!orbRes.error.isEmpty()) {
            resp.put("host_assist_note", orbRes.error);
        }
        return new ApiResponse(200, resp);
    }

    ApiResponse handleSpeak(SpeakerApiContract.SpeakRequest req, String clientRemoteIp) {
        final int mySeq = proactiveSeq.incrementAndGet();
        final long startMs = System.currentTimeMillis();
        final boolean needsTts = req.audioUrl.isEmpty();
        final String captionAi = req.effectiveCaptionAi();

        proactiveSpeaking = true;
        currentKeepOrb = req.keepOrb;
        device.wakeScreenBestEffort();
        device.logInfo(
                "proactive_speak start seq=" + mySeq
                        + " needs_tts=" + needsTts
                        + " keep_orb=" + req.keepOrb
                        + " source=" + req.source
        );

        List<String> candidates = SpeakerApiContract.resolveHostOriginCandidates(
                req.hostOrigin,
                device.getPersistedUiUrl(),
                clientRemoteIp
        );

        // Step 1: Immediately pull up laoai-orb (custom-html-only, idleSec>=120, minDwell=0,
        // switchCountdown=0) and cancel returnTimer BEFORE TTS synthesis or playback.
        // While synthesizing, hold 'thinking' (stage=synthesizing) so Custom HTML never
        // observes a false speaking->idle transition and prematurely jumps home.
        boolean phoneboxGotoOk = false;
        boolean phoneboxPushOk = false;
        boolean fallbackActivity = false;
        String activeOrigin = candidates.get(0);
        String hostAssistNote = "";

        if (req.keepOrb) {
            String initialState;
            String initialSubtitle;
            String thinkingStage = "";
            String thinkingDetail = "";
            long thinkingStarted = 0L;
            if (needsTts) {
                initialState = "thinking";
                thinkingStage = "synthesizing";
                thinkingDetail = SpeakerApiContract.firstNonEmpty(req.thinkingDetail, "正在合成语音…");
                initialSubtitle = thinkingDetail;
                thinkingStarted = startMs;
            } else if ("thinking".equals(req.state)) {
                initialState = "thinking";
                thinkingStage = "waiting_agent";
                thinkingDetail = SpeakerApiContract.firstNonEmpty(req.thinkingDetail, captionAi, "准备播报…");
                initialSubtitle = thinkingDetail;
                thinkingStarted = startMs;
            } else {
                initialState = "speaking";
                initialSubtitle = captionAi;
            }

            currentOrbState = initialState;
            HostAssistClient.OrbAssistResult initOrb = hostAssist.assistShowOrb(
                    candidates,
                    new HostAssistClient.OrbAssistRequest(
                            initialState,
                            initialSubtitle,
                            req.userText,
                            req.source,
                            true,
                            true,
                            needsTts ? "" : req.audioUrl,
                            "speaking".equals(initialState) ? startMs : 0L,
                            0L,
                            thinkingStage,
                            thinkingDetail,
                            thinkingStarted
                    )
            );
            phoneboxGotoOk = initOrb.phoneboxGotoOk;
            phoneboxPushOk = initOrb.phoneboxPushOk;
            if (!initOrb.originUsed.isEmpty()) {
                activeOrigin = initOrb.originUsed;
                lastHostOrigin = activeOrigin;
            }
            if (!initOrb.error.isEmpty()) {
                hostAssistNote = initOrb.error;
            }
            if (phoneboxGotoOk) {
                device.bringPhoneBoxToFrontBestEffort();
            }
        }

        // Step 2: If only text was given (no audio_url), call host internal TTS assist
        // (existing MiMo/茉莉 or configured default provider — never changes default voice).
        String relativeAudioUrl = req.audioUrl;
        String finalAudioUrl;
        long audioDurationMs = 0L;
        String ttsProvider = "";
        boolean ttsSynthesized = false;

        if (needsTts) {
            List<String> ttsOrigins = prioritizeOrigin(activeOrigin, candidates);
            HostAssistClient.TtsAssistResult ttsRes = hostAssist.assistSynthesizeTts(ttsOrigins, req.text);
            if (!ttsRes.ok || ttsRes.resolvedAudioUrl.isEmpty()) {
                if (mySeq == proactiveSeq.get()) {
                    proactiveSpeaking = false;
                    currentOrbState = "error";
                    currentKeepOrb = false;
                }
                device.logWarn("proactive_speak tts failed seq=" + mySeq + " err=" + ttsRes.error);
                if (req.keepOrb) {
                    hostAssist.assistShowOrb(
                            ttsOrigins,
                            new HostAssistClient.OrbAssistRequest(
                                    "error",
                                    "语音合成失败",
                                    req.userText,
                                    req.source,
                                    false,
                                    false,
                                    "",
                                    0L,
                                    0L,
                                    "",
                                    "",
                                    0L
                            )
                    );
                }
                Map<String, Object> errResp = new LinkedHashMap<>();
                errResp.put("ok", false);
                errResp.put("error", "tts_synthesis_failed");
                errResp.put("detail", ttsRes.error);
                errResp.put("host_origin", ttsRes.originUsed.isEmpty() ? activeOrigin : ttsRes.originUsed);
                errResp.put("phonebox_goto", phoneboxGotoOk);
                return new ApiResponse(502, errResp);
            }
            relativeAudioUrl = ttsRes.audioUrl;
            finalAudioUrl = ttsRes.resolvedAudioUrl;
            audioDurationMs = ttsRes.durationMs;
            ttsProvider = ttsRes.provider;
            ttsSynthesized = true;
            if (!ttsRes.originUsed.isEmpty()) {
                activeOrigin = ttsRes.originUsed;
                lastHostOrigin = activeOrigin;
            }
        } else {
            finalAudioUrl = SpeakerApiContract.resolveAudioUrl(activeOrigin, req.audioUrl);
        }

        // Guard against a newer request superseding this one while TTS was synthesizing.
        if (mySeq != proactiveSeq.get()) {
            device.logInfo("proactive_speak superseded seq=" + mySeq);
            Map<String, Object> superseded = new LinkedHashMap<>();
            superseded.put("ok", true);
            superseded.put("action", "speak");
            superseded.put("seq", mySeq);
            superseded.put("superseded", true);
            superseded.put("playback_started", false);
            return new ApiResponse(200, superseded);
        }

        // Step 3: Unmute audio gate BEFORE playback so STREAM_ALARM is guaranteed audible.
        // Never suppresses micolauncher PLAY_AUDIO (preserves aeed8ba official alarm policy).
        device.restoreAudioGate("proactive_speak_unmute");

        // Step 4: Push final speaking state + captions + spectrum metadata to laoai-orb.
        long speakStartedMs = System.currentTimeMillis();
        currentOrbState = "speaking";
        lastAudioUrl = relativeAudioUrl;

        if (req.keepOrb) {
            HostAssistClient.OrbAssistResult speakOrb = hostAssist.assistShowOrb(
                    prioritizeOrigin(activeOrigin, candidates),
                    new HostAssistClient.OrbAssistRequest(
                            "speaking",
                            captionAi,
                            req.userText,
                            req.source,
                            true,
                            true,
                            relativeAudioUrl,
                            speakStartedMs,
                            audioDurationMs,
                            "",
                            "",
                            0L
                    )
            );
            phoneboxGotoOk = phoneboxGotoOk || speakOrb.phoneboxGotoOk;
            phoneboxPushOk = phoneboxPushOk || speakOrb.phoneboxPushOk;
            if (!speakOrb.originUsed.isEmpty()) {
                activeOrigin = speakOrb.originUsed;
                lastHostOrigin = activeOrigin;
            }
            if (!speakOrb.error.isEmpty()) {
                hostAssistNote = speakOrb.error;
            }
        }

        // Step 5: Play on STREAM_ALARM (service mode when PhoneBox is visible or keep_orb=false;
        // fallback to MainActivity orb when keep_orb=true and PhoneBox is unavailable).
        final String completedOrigin = activeOrigin;
        final String completedAudioUrl = relativeAudioUrl;
        boolean playbackStarted;

        if (req.keepOrb && !phoneboxGotoOk) {
            device.showLegacyOrbFallback("speaking", captionAi, req.userText, finalAudioUrl);
            fallbackActivity = true;
            playbackStarted = true;
            proactiveSpeaking = false;
        } else {
            playbackStarted = device.playStreamAlarmTts(activeOrigin, finalAudioUrl, new Runnable() {
                @Override
                public void run() {
                    if (mySeq != proactiveSeq.get()) {
                        return;
                    }
                    proactiveSpeaking = false;
                    currentOrbState = "idle";
                    currentKeepOrb = false;
                    // Restore/ensure unmuted audio policy on idle (preserves aeed8ba alarm policy).
                    device.restoreAudioGate("proactive_speak_done");
                    hostAssist.assistNotifyTtsDone(completedOrigin, completedAudioUrl, "proactive_tts_completed", true);
                }
            });
            if (!playbackStarted && mySeq == proactiveSeq.get()) {
                proactiveSpeaking = false;
                currentOrbState = "error";
                currentKeepOrb = false;
            }
        }

        Map<String, Object> resp = new LinkedHashMap<>();
        resp.put("ok", playbackStarted);
        resp.put("action", "speak");
        resp.put("seq", mySeq);
        resp.put("orb_state", currentOrbState);
        resp.put("keep_orb", req.keepOrb);
        resp.put("phonebox_goto", phoneboxGotoOk);
        resp.put("phonebox_push", phoneboxPushOk);
        resp.put("fallback_activity", fallbackActivity);
        resp.put("audio_url", finalAudioUrl);
        resp.put("audio_duration_ms", audioDurationMs);
        resp.put("tts_provider", ttsProvider);
        resp.put("tts_synthesized", ttsSynthesized);
        resp.put("stream", "STREAM_ALARM");
        resp.put("playback_started", playbackStarted);
        resp.put("reply_text", captionAi);
        resp.put("user_text", req.userText);
        resp.put("host_origin", activeOrigin);
        if (!hostAssistNote.isEmpty()) {
            resp.put("host_assist_note", hostAssistNote);
        }
        return new ApiResponse(playbackStarted ? 200 : 500, resp);
    }

    ApiResponse handleStop(String clientRemoteIp) {
        int mySeq = proactiveSeq.incrementAndGet();
        proactiveSpeaking = false;
        currentOrbState = "idle";
        currentKeepOrb = false;

        device.logInfo("proactive_speak stop seq=" + mySeq);
        device.stopPlayback();
        device.restoreAudioGate("proactive_stop");

        List<String> candidates = SpeakerApiContract.resolveHostOriginCandidates(
                null,
                device.getPersistedUiUrl(),
                clientRemoteIp
        );
        String origin = !lastHostOrigin.isEmpty() ? lastHostOrigin : candidates.get(0);
        hostAssist.assistNotifyTtsDone(origin, lastAudioUrl, "proactive_stopped", true);

        Map<String, Object> resp = new LinkedHashMap<>();
        resp.put("ok", true);
        resp.put("action", "stop");
        resp.put("seq", mySeq);
        resp.put("speaking", false);
        resp.put("orb_state", "idle");
        return new ApiResponse(200, resp);
    }

    private static List<String> prioritizeOrigin(String preferred, List<String> candidates) {
        List<String> out = new ArrayList<>();
        if (preferred != null && !preferred.trim().isEmpty()) {
            out.add(preferred.trim());
        }
        if (candidates != null) {
            for (String c : candidates) {
                if (c != null && !c.trim().isEmpty() && !out.contains(c.trim())) {
                    out.add(c.trim());
                }
            }
        }
        return out;
    }
}

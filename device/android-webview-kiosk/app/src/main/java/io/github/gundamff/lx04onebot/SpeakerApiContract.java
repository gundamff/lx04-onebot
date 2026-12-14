package io.github.gundamff.lx04onebot;

import java.net.URL;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * Public HTTP API contract types, port guardrails, and payload validation for
 * the Speaker APK LAN proactive announcement interface (default port 8876).
 *
 * Pure Java (zero Android imports) so it can be unit-tested on a standard JVM.
 */
final class SpeakerApiContract {
    static final String API_VERSION = "v1";
    static final int DEFAULT_PORT = 8876;
    static final int RESERVED_PHONEBOX_PORT = 8765;
    static final int RESERVED_HOST_PORT = 8875;
    static final int DEFAULT_HOST_ASSIST_PORT = 8875;
    static final int MAX_TEXT_LENGTH = 4000;

    static final String ROUTE_HEALTH = "/v1/health";
    static final String ROUTE_SHOW_ORB = "/v1/show-orb";
    static final String ROUTE_SPEAK = "/v1/speak";
    static final String ROUTE_STOP = "/v1/stop";
    static final String ROUTE_REALTIME_MIC_START = "/v1/realtime-mic/start";
    static final String ROUTE_REALTIME_MIC_STOP = "/v1/realtime-mic/stop";
    static final String ROUTE_REALTIME_MIC_CALL_ROUTE = "/v1/realtime-mic/call-route";
    static final String ROUTE_REALTIME_DUPLEX_START = "/v1/realtime-duplex/start";
    static final String ROUTE_REALTIME_DUPLEX_STOP = "/v1/realtime-duplex/stop";
    static final String ROUTE_CONFIG_SYNC = "/v1/config/sync";
    static final String ROUTE_CONFIG_STATUS = "/v1/config";

    static final String WAKE_POLICY_ARBITRATION_WON = "arbitration_won";
    static final String WAKE_POLICY_LOCAL_VPM_SINGLE_DEVICE = "local_vpm_single_device";
    static final String DEFAULT_PHONEBOX_ORB_PAGE = "laoai-orb";
    static final String DEFAULT_PHONEBOX_HOME_PAGE = "home";
    static final String DEFAULT_DOUBAO_ENDPOINT =
            "wss://openspeech.bytedance.com/api/v3/duplex/realtime/dialogue";
    static final String DEFAULT_DOUBAO_MODEL = "1.2.6.1";
    static final String DEFAULT_DOUBAO_VOICE = "zh_female_vv_jupiter_bigtts";

    private static final Set<String> VALID_ORB_STATES = Collections.unmodifiableSet(
            new HashSet<>(Arrays.asList("idle", "listening", "thinking", "speaking", "error"))
    );
    private static final Set<String> VALID_SPEAK_STATES = Collections.unmodifiableSet(
            new HashSet<>(Arrays.asList("thinking", "speaking"))
    );

    private SpeakerApiContract() {}

    /**
     * Sanitize configured HTTP port: never allow PhoneBox (:8765) or host serve (:8875).
     */
    static int sanitizePort(int rawPort) {
        if (rawPort < 1024 || rawPort > 65535) {
            return DEFAULT_PORT;
        }
        if (rawPort == RESERVED_PHONEBOX_PORT || rawPort == RESERVED_HOST_PORT) {
            return DEFAULT_PORT;
        }
        return rawPort;
    }

    static String normalizeOrbState(String raw, String fallback) {
        if (raw == null || raw.trim().isEmpty()) {
            return fallback;
        }
        String lower = raw.trim().toLowerCase(Locale.US);
        return VALID_ORB_STATES.contains(lower) ? lower : null;
    }

    static String normalizeSpeakState(String raw) {
        if (raw == null || raw.trim().isEmpty()) {
            return "";
        }
        String lower = raw.trim().toLowerCase(Locale.US);
        return VALID_SPEAK_STATES.contains(lower) ? lower : null;
    }

    static boolean isSafeAudioUrl(String raw) {
        if (raw == null) {
            return false;
        }
        String trimmed = raw.trim();
        if (trimmed.isEmpty() || trimmed.length() > 2048) {
            return false;
        }
        for (int i = 0; i < trimmed.length(); i++) {
            char c = trimmed.charAt(i);
            if (c <= 0x20 || c == 0x7F) {
                return false;
            }
        }
        String lower = trimmed.toLowerCase(Locale.US);
        if (lower.startsWith("http://") || lower.startsWith("https://")) {
            try {
                URL u = new URL(trimmed);
                return u.getHost() != null && !u.getHost().isEmpty();
            } catch (Throwable ignored) {
                return false;
            }
        }
        // Host-relative audio path (e.g. /api/audio/tts_mimo_xxx.wav)
        return trimmed.startsWith("/") && !trimmed.startsWith("//") && !trimmed.contains("..");
    }

    static String extractOrigin(String rawUrl) {
        if (rawUrl == null || rawUrl.trim().isEmpty()) {
            return "";
        }
        String candidate = rawUrl.trim();
        String lower = candidate.toLowerCase(Locale.US);
        if (lower.startsWith("javascript:") || lower.startsWith("file:") || lower.startsWith("content:")) {
            return "";
        }
        if (!lower.startsWith("http://") && !lower.startsWith("https://")) {
            candidate = "http://" + candidate;
        }
        try {
            URL u = new URL(candidate);
            if (u.getHost() == null || u.getHost().isEmpty()) {
                return "";
            }
            StringBuilder sb = new StringBuilder();
            sb.append(u.getProtocol().toLowerCase(Locale.US)).append("://").append(u.getHost());
            if (u.getPort() > 0) {
                sb.append(':').append(u.getPort());
            }
            return sb.toString();
        } catch (Throwable ignored) {
            return "";
        }
    }

    static boolean isLoopbackOrigin(String origin) {
        if (origin == null || origin.isEmpty()) {
            return false;
        }
        try {
            URL u = new URL(origin);
            String host = u.getHost();
            if (host == null) {
                return false;
            }
            String h = host.toLowerCase(Locale.US);
            return "127.0.0.1".equals(h) || "localhost".equals(h) || "::1".equals(h) || "[::1]".equals(h);
        } catch (Throwable ignored) {
            return false;
        }
    }

    static boolean isUsableLanIpv4(String ip) {
        if (ip == null) {
            return false;
        }
        String cleaned = ip.trim();
        if (cleaned.startsWith("::ffff:")) {
            cleaned = cleaned.substring(7);
        }
        if (cleaned.isEmpty() || cleaned.startsWith("127.") || "0.0.0.0".equals(cleaned) || cleaned.contains(":")) {
            return false;
        }
        String[] parts = cleaned.split("\\.");
        if (parts.length != 4) {
            return false;
        }
        for (String p : parts) {
            try {
                int v = Integer.parseInt(p);
                if (v < 0 || v > 255) {
                    return false;
                }
            } catch (NumberFormatException e) {
                return false;
            }
        }
        return true;
    }

    static String normalizeClientIp(String rawIp) {
        if (rawIp == null) {
            return "";
        }
        String cleaned = rawIp.trim();
        if (cleaned.startsWith("/")) {
            cleaned = cleaned.substring(1);
        }
        if (cleaned.startsWith("::ffff:")) {
            cleaned = cleaned.substring(7);
        }
        return cleaned;
    }

    /**
     * Build ordered list of candidate host-assist origins (default :8875) for APK callbacks.
     * Priority:
     * 1. Explicit request override (host_origin / host_url), if supplied.
     * 2. Persisted APK ui_url / host_origin (from SharedPreferences).
     * 3. Derived http://<clientRemoteIp>:8875 fallback when persisted origin is loopback or empty.
     */
    static List<String> resolveHostOriginCandidates(
            String explicitHostOrigin,
            String persistedUiUrl,
            String clientRemoteIp
    ) {
        List<String> out = new ArrayList<>(3);
        addUniqueOrigin(out, extractOrigin(explicitHostOrigin));
        String persistedOrigin = extractOrigin(persistedUiUrl);
        addUniqueOrigin(out, persistedOrigin);

        String normalizedIp = normalizeClientIp(clientRemoteIp);
        if (isUsableLanIpv4(normalizedIp)) {
            int port = extractPortOrDefault(persistedOrigin, DEFAULT_HOST_ASSIST_PORT);
            addUniqueOrigin(out, "http://" + normalizedIp + ":" + port);
        }
        if (out.isEmpty()) {
            out.add("http://127.0.0.1:" + DEFAULT_HOST_ASSIST_PORT);
        }
        return out;
    }

    private static int extractPortOrDefault(String origin, int fallbackPort) {
        if (origin == null || origin.isEmpty()) {
            return fallbackPort;
        }
        try {
            URL u = new URL(origin);
            return u.getPort() > 0 ? u.getPort() : fallbackPort;
        } catch (Throwable ignored) {
            return fallbackPort;
        }
    }

    private static void addUniqueOrigin(List<String> list, String origin) {
        if (origin != null && !origin.isEmpty() && !list.contains(origin)) {
            list.add(origin);
        }
    }

    static String resolveAudioUrl(String origin, String audioUrl) {
        if (audioUrl == null) {
            return "";
        }
        String cleaned = audioUrl.trim();
        if (cleaned.isEmpty()) {
            return "";
        }
        String lower = cleaned.toLowerCase(Locale.US);
        if (lower.startsWith("http://") || lower.startsWith("https://")) {
            return cleaned;
        }
        String base = extractOrigin(origin);
        if (base.isEmpty()) {
            return cleaned;
        }
        return base + (cleaned.startsWith("/") ? cleaned : ("/" + cleaned));
    }

    static String firstNonEmpty(String... values) {
        if (values == null) {
            return "";
        }
        for (String v : values) {
            if (v != null && !v.trim().isEmpty()) {
                return v.trim();
            }
        }
        return "";
    }

    static final class ShowOrbRequest {
        final String state;
        final String subtitle;
        final String userText;
        final String thinkingDetail;
        final boolean keepOrb;
        final String source;
        final String hostOrigin;

        ShowOrbRequest(
                String state,
                String subtitle,
                String userText,
                String thinkingDetail,
                boolean keepOrb,
                String source,
                String hostOrigin
        ) {
            this.state = state;
            this.subtitle = subtitle;
            this.userText = userText;
            this.thinkingDetail = thinkingDetail;
            this.keepOrb = keepOrb;
            this.source = source;
            this.hostOrigin = hostOrigin;
        }

        static ShowOrbRequest fromJson(Map<String, Object> body) {
            String rawState = MiniJson.getString(body, "state", "");
            String normalizedState = normalizeOrbState(rawState, "thinking");
            if (normalizedState == null) {
                throw new IllegalArgumentException(
                        "Invalid state '" + rawState + "'. Allowed: idle, listening, thinking, speaking, error"
                );
            }
            String subtitle = firstNonEmpty(
                    MiniJson.getString(body, "subtitle", ""),
                    MiniJson.getString(body, "reply_text", "")
            );
            String userText = MiniJson.getString(body, "user_text", "").trim();
            String thinkingDetail = MiniJson.getString(body, "thinking_detail", "").trim();
            boolean keepOrb = MiniJson.getBoolean(body, "keep_orb", true);
            String source = firstNonEmpty(
                    MiniJson.getString(body, "source", ""),
                    MiniJson.getString(body, "turn_source", ""),
                    "proactive"
            );
            String hostOrigin = firstNonEmpty(
                    MiniJson.getString(body, "host_origin", ""),
                    MiniJson.getString(body, "host_url", "")
            );
            return new ShowOrbRequest(normalizedState, subtitle, userText, thinkingDetail, keepOrb, source, hostOrigin);
        }
    }

    static final class SpeakRequest {
        final String text;
        final String audioUrl;
        final String replyText;
        final String subtitle;
        final String userText;
        final boolean keepOrb;
        final String state;
        final String source;
        final String thinkingDetail;
        final String hostOrigin;

        SpeakRequest(
                String text,
                String audioUrl,
                String replyText,
                String subtitle,
                String userText,
                boolean keepOrb,
                String state,
                String source,
                String thinkingDetail,
                String hostOrigin
        ) {
            this.text = text;
            this.audioUrl = audioUrl;
            this.replyText = replyText;
            this.subtitle = subtitle;
            this.userText = userText;
            this.keepOrb = keepOrb;
            this.state = state;
            this.source = source;
            this.thinkingDetail = thinkingDetail;
            this.hostOrigin = hostOrigin;
        }

        String effectiveCaptionAi() {
            return firstNonEmpty(replyText, subtitle, text);
        }

        static SpeakRequest fromJson(Map<String, Object> body) {
            String text = MiniJson.getString(body, "text", "").trim();
            String audioUrl = MiniJson.getString(body, "audio_url", "").trim();
            String replyText = MiniJson.getString(body, "reply_text", "").trim();
            String subtitle = MiniJson.getString(body, "subtitle", "").trim();
            String userText = MiniJson.getString(body, "user_text", "").trim();
            boolean keepOrb = MiniJson.getBoolean(body, "keep_orb", true);
            String rawState = MiniJson.getString(body, "state", "");
            String state = normalizeSpeakState(rawState);
            if (state == null) {
                throw new IllegalArgumentException(
                        "Invalid state '" + rawState + "' for /v1/speak. Allowed: thinking, speaking"
                );
            }
            if (text.isEmpty() && audioUrl.isEmpty()) {
                throw new IllegalArgumentException("Either 'text' or 'audio_url' must be provided");
            }
            if (text.length() > MAX_TEXT_LENGTH) {
                throw new IllegalArgumentException("Field 'text' exceeds maximum length of " + MAX_TEXT_LENGTH);
            }
            if (!audioUrl.isEmpty() && !isSafeAudioUrl(audioUrl)) {
                throw new IllegalArgumentException("Field 'audio_url' must be a valid http(s) URL or /api/audio/... path");
            }
            String source = firstNonEmpty(
                    MiniJson.getString(body, "source", ""),
                    MiniJson.getString(body, "turn_source", ""),
                    "proactive"
            );
            String thinkingDetail = MiniJson.getString(body, "thinking_detail", "").trim();
            String hostOrigin = firstNonEmpty(
                    MiniJson.getString(body, "host_origin", ""),
                    MiniJson.getString(body, "host_url", "")
            );
            return new SpeakRequest(
                    text,
                    audioUrl,
                    replyText,
                    subtitle,
                    userText,
                    keepOrb,
                    state,
                    source,
                    thinkingDetail,
                    hostOrigin
            );
        }
    }

    static String normalizeWakeTriggerPolicy(String raw) {
        if (raw == null) {
            return WAKE_POLICY_ARBITRATION_WON;
        }
        String norm = raw.trim().toLowerCase(Locale.US);
        if (WAKE_POLICY_LOCAL_VPM_SINGLE_DEVICE.equals(norm)
                || "single_device".equals(norm)
                || "local_vpm".equals(norm)) {
            return WAKE_POLICY_LOCAL_VPM_SINGLE_DEVICE;
        }
        return WAKE_POLICY_ARBITRATION_WON;
    }

    static String normalizeConversationMode(String raw) {
        if (raw == null || raw.trim().isEmpty()) {
            return "onebot";
        }
        String norm = raw.trim().toLowerCase(Locale.US);
        if ("turn_based".equals(norm)) {
            return "onebot";
        }
        if ("realtime_voice".equals(norm) || "stock_xiaoai".equals(norm) || "onebot".equals(norm)) {
            return norm;
        }
        return "onebot";
    }

    static String normalizeAsrMode(String raw) {
        if (raw != null && "audiorecord".equalsIgnoreCase(raw.trim())) {
            return "audiorecord";
        }
        return "official_intercept";
    }

    static String normalizeUiMode(String raw) {
        if (raw == null || raw.trim().isEmpty()) {
            return "auto";
        }
        String norm = raw.trim().toLowerCase(Locale.US);
        if ("phonebox_page".equals(norm) || "kiosk_activity".equals(norm) || "auto".equals(norm)) {
            return norm;
        }
        return "auto";
    }

    static String normalizeWakeAckMode(String raw) {
        if (raw != null && "suppress".equalsIgnoreCase(raw.trim())) {
            return "suppress";
        }
        return "allow_short";
    }

    static String rewriteLoopbackOriginIfPossible(String rawUrl, String clientRemoteIp, int fallbackPort) {
        String origin = extractOrigin(rawUrl);
        if (origin.isEmpty()) {
            return "";
        }
        if (!isLoopbackOrigin(origin)) {
            return origin;
        }
        String normalizedIp = normalizeClientIp(clientRemoteIp);
        if (!isUsableLanIpv4(normalizedIp)) {
            return "";
        }
        int port = extractPortOrDefault(origin, fallbackPort);
        return "http://" + normalizedIp + ":" + port;
    }

    /**
     * Device-local synced configuration persisted on the speaker so wake recognition,
     * parallel UI switching, and direct Doubao realtime connection work without serial PC round-trips.
     *
     * Security invariant: secrets (realtimeApiKey, realtimeAccessKey) are NEVER included in
     * {@link #toPublicStatusMap(boolean, boolean, int)} or diagnostic logs.
     */
    static final class SyncedDeviceConfig {
        final long configVersion;
        final long updatedAtMs;
        final String conversationMode;
        final boolean handoffAfterXiaoaiWake;
        final boolean localWakeEnabled;
        final String wakeTriggerPolicy;
        final String asrMode;
        final String uiMode;
        final String wakeAckMode;
        final String hostOrigin;
        final String phoneboxAgentUrl;
        final String phoneboxOrbPage;
        final String phoneboxHomePage;
        final int wakeEpochFloor;
        final String realtimeProvider;
        final String realtimeEndpointUrl;
        final String realtimeModel;
        final String realtimeVoice;
        final String realtimeSystemPrompt;
        final String realtimeApiKey;
        final String realtimeAppId;
        final String realtimeAccessKey;
        final String realtimeResourceId;
        final long realtimeMinSettleMs;
        final long realtimeIdleTimeoutMs;
        final long realtimeMaxDurationMs;
        /** Canonical JSON array string for realtime session tools (e.g. run_local_agent_task). */
        final String realtimeLocalToolsJson;

        SyncedDeviceConfig(
                long configVersion,
                long updatedAtMs,
                String conversationMode,
                boolean handoffAfterXiaoaiWake,
                boolean localWakeEnabled,
                String wakeTriggerPolicy,
                String asrMode,
                String uiMode,
                String wakeAckMode,
                String hostOrigin,
                String phoneboxAgentUrl,
                String phoneboxOrbPage,
                String phoneboxHomePage,
                int wakeEpochFloor,
                String realtimeProvider,
                String realtimeEndpointUrl,
                String realtimeModel,
                String realtimeVoice,
                String realtimeSystemPrompt,
                String realtimeApiKey,
                String realtimeAppId,
                String realtimeAccessKey,
                String realtimeResourceId,
                long realtimeMinSettleMs,
                long realtimeIdleTimeoutMs,
                long realtimeMaxDurationMs,
                String realtimeLocalToolsJson
        ) {
            this.configVersion = Math.max(0L, configVersion);
            this.updatedAtMs = Math.max(0L, updatedAtMs);
            this.conversationMode = normalizeConversationMode(conversationMode);
            this.handoffAfterXiaoaiWake = handoffAfterXiaoaiWake;
            this.localWakeEnabled = localWakeEnabled;
            this.wakeTriggerPolicy = normalizeWakeTriggerPolicy(wakeTriggerPolicy);
            this.asrMode = normalizeAsrMode(asrMode);
            this.uiMode = normalizeUiMode(uiMode);
            this.wakeAckMode = normalizeWakeAckMode(wakeAckMode);
            this.hostOrigin = hostOrigin == null ? "" : hostOrigin.trim();
            this.phoneboxAgentUrl = phoneboxAgentUrl == null ? "" : phoneboxAgentUrl.trim();
            this.phoneboxOrbPage = firstNonEmpty(phoneboxOrbPage, DEFAULT_PHONEBOX_ORB_PAGE);
            this.phoneboxHomePage = firstNonEmpty(phoneboxHomePage, DEFAULT_PHONEBOX_HOME_PAGE);
            this.wakeEpochFloor = Math.max(0, wakeEpochFloor);
            this.realtimeProvider = realtimeProvider == null ? "" : realtimeProvider.trim().toLowerCase(Locale.US);
            this.realtimeEndpointUrl = firstNonEmpty(realtimeEndpointUrl, DEFAULT_DOUBAO_ENDPOINT);
            this.realtimeModel = firstNonEmpty(realtimeModel, DEFAULT_DOUBAO_MODEL);
            this.realtimeVoice = firstNonEmpty(realtimeVoice, DEFAULT_DOUBAO_VOICE);
            this.realtimeSystemPrompt = realtimeSystemPrompt == null ? "" : realtimeSystemPrompt.trim();
            this.realtimeApiKey = realtimeApiKey == null ? "" : realtimeApiKey.trim();
            this.realtimeAppId = realtimeAppId == null ? "" : realtimeAppId.trim();
            this.realtimeAccessKey = realtimeAccessKey == null ? "" : realtimeAccessKey.trim();
            this.realtimeResourceId = realtimeResourceId == null ? "" : realtimeResourceId.trim();
            this.realtimeMinSettleMs = Math.max(-1L, Math.min(5000L, realtimeMinSettleMs));
            this.realtimeIdleTimeoutMs = realtimeIdleTimeoutMs > 0L
                    ? Math.max(5_000L, Math.min(300_000L, realtimeIdleTimeoutMs))
                    : 45_000L;
            this.realtimeMaxDurationMs = realtimeMaxDurationMs > 0L
                    ? Math.max(30_000L, Math.min(3_600_000L, realtimeMaxDurationMs))
                    : 900_000L;
            this.realtimeLocalToolsJson =
                    realtimeLocalToolsJson == null ? "" : realtimeLocalToolsJson.trim();
        }

        static SyncedDeviceConfig empty() {
            return new SyncedDeviceConfig(
                    0L,
                    0L,
                    "onebot",
                    false,
                    false,
                    WAKE_POLICY_ARBITRATION_WON,
                    "official_intercept",
                    "auto",
                    "allow_short",
                    "",
                    "",
                    DEFAULT_PHONEBOX_ORB_PAGE,
                    DEFAULT_PHONEBOX_HOME_PAGE,
                    0,
                    "",
                    DEFAULT_DOUBAO_ENDPOINT,
                    DEFAULT_DOUBAO_MODEL,
                    DEFAULT_DOUBAO_VOICE,
                    "",
                    "",
                    "",
                    "",
                    "",
                    -1L,
                    45_000L,
                    900_000L,
                    ""
            );
        }

        boolean isSynced() {
            return configVersion > 0L || updatedAtMs > 0L;
        }

        boolean isRealtimeDoubaoReady() {
            return localWakeEnabled
                    && "realtime_voice".equals(conversationMode)
                    && handoffAfterXiaoaiWake
                    && "doubao_seeduplex".equals(realtimeProvider)
                    && !realtimeApiKey.isEmpty();
        }

        boolean isTurnModeReady() {
            return localWakeEnabled && "onebot".equals(conversationMode);
        }

        boolean isSingleDeviceFastWake() {
            return WAKE_POLICY_LOCAL_VPM_SINGLE_DEVICE.equals(wakeTriggerPolicy);
        }

        static SyncedDeviceConfig fromSyncJson(
                Map<String, Object> body,
                SyncedDeviceConfig previous,
                String clientRemoteIp
        ) {
            SyncedDeviceConfig prev = previous != null ? previous : empty();
            Map<String, Object> src = body != null ? body : Collections.<String, Object>emptyMap();

            Map<String, Object> rt = Collections.emptyMap();
            Object rtRaw = src.get("realtime");
            if (rtRaw instanceof Map) {
                @SuppressWarnings("unchecked")
                Map<String, Object> rtMap = (Map<String, Object>) rtRaw;
                rt = rtMap;
            }

            long version = MiniJson.getLong(src, "config_version", prev.configVersion + 1L);
            if (version <= 0L) {
                version = prev.configVersion + 1L;
            }
            long updatedAt = MiniJson.getLong(src, "updated_at_ms", System.currentTimeMillis());
            if (updatedAt <= 0L) {
                updatedAt = System.currentTimeMillis();
            }

            String mode = src.containsKey("conversation_mode")
                    ? MiniJson.getString(src, "conversation_mode", prev.conversationMode)
                    : prev.conversationMode;
            boolean handoff = src.containsKey("handoff_after_xiaoai_wake")
                    ? MiniJson.getBoolean(src, "handoff_after_xiaoai_wake", prev.handoffAfterXiaoaiWake)
                    : (rt.containsKey("handoff_after_xiaoai_wake")
                            ? MiniJson.getBoolean(rt, "handoff_after_xiaoai_wake", prev.handoffAfterXiaoaiWake)
                            : prev.handoffAfterXiaoaiWake);
            boolean localWake = src.containsKey("local_wake_enabled")
                    ? MiniJson.getBoolean(src, "local_wake_enabled", true)
                    : (prev.isSynced() ? prev.localWakeEnabled : true);
            String wakePolicy = src.containsKey("wake_trigger_policy")
                    ? MiniJson.getString(src, "wake_trigger_policy", prev.wakeTriggerPolicy)
                    : prev.wakeTriggerPolicy;
            String asrMode = src.containsKey("asr_mode")
                    ? MiniJson.getString(src, "asr_mode", prev.asrMode)
                    : prev.asrMode;
            String uiMode = src.containsKey("ui_mode")
                    ? MiniJson.getString(src, "ui_mode", prev.uiMode)
                    : prev.uiMode;
            String wakeAckMode = src.containsKey("wake_ack_mode")
                    ? MiniJson.getString(src, "wake_ack_mode", prev.wakeAckMode)
                    : prev.wakeAckMode;

            String rawHostOrigin = firstNonEmpty(
                    MiniJson.getString(src, "host_origin", ""),
                    MiniJson.getString(src, "service_origin", ""),
                    MiniJson.getString(rt, "telemetry_origin", "")
            );
            String hostOrigin = rewriteLoopbackOriginIfPossible(rawHostOrigin, clientRemoteIp, DEFAULT_HOST_ASSIST_PORT);
            if (hostOrigin.isEmpty()) {
                hostOrigin = prev.hostOrigin;
            }

            String rawPbUrl = MiniJson.getString(src, "phonebox_agent_url", "");
            String pbUrl;
            if (src.containsKey("phonebox_agent_url")) {
                pbUrl = rewriteLoopbackOriginIfPossible(rawPbUrl, clientRemoteIp, RESERVED_PHONEBOX_PORT);
            } else {
                pbUrl = prev.phoneboxAgentUrl;
            }

            String orbPage = src.containsKey("phonebox_orb_page")
                    ? MiniJson.getString(src, "phonebox_orb_page", prev.phoneboxOrbPage)
                    : prev.phoneboxOrbPage;
            String homePage = src.containsKey("phonebox_home_page")
                    ? MiniJson.getString(src, "phonebox_home_page", prev.phoneboxHomePage)
                    : prev.phoneboxHomePage;
            int epochFloor = (int) Math.max(
                    prev.wakeEpochFloor,
                    MiniJson.getLong(src, "wake_epoch_floor", prev.wakeEpochFloor)
            );

            String provider = rt.containsKey("provider")
                    ? MiniJson.getString(rt, "provider", prev.realtimeProvider)
                    : (src.containsKey("provider")
                            ? MiniJson.getString(src, "provider", prev.realtimeProvider)
                            : prev.realtimeProvider);
            String normProvider = provider == null ? "" : provider.trim().toLowerCase(Locale.US);
            boolean sameProvider = !normProvider.isEmpty() && normProvider.equals(prev.realtimeProvider);

            String endpointUrl = rt.containsKey("endpoint_url")
                    ? MiniJson.getString(rt, "endpoint_url", prev.realtimeEndpointUrl)
                    : prev.realtimeEndpointUrl;
            String model = rt.containsKey("model")
                    ? MiniJson.getString(rt, "model", prev.realtimeModel)
                    : prev.realtimeModel;
            String voice = rt.containsKey("voice")
                    ? MiniJson.getString(rt, "voice", prev.realtimeVoice)
                    : prev.realtimeVoice;
            String systemPrompt = rt.containsKey("system_prompt")
                    ? MiniJson.getString(rt, "system_prompt", "")
                    : prev.realtimeSystemPrompt;

            boolean clearApiKey = MiniJson.getBoolean(rt, "clear_api_key", false)
                    || MiniJson.getBoolean(src, "clear_api_key", false);
            String apiKey;
            if (clearApiKey) {
                apiKey = "";
            } else if (rt.containsKey("api_key")) {
                String incomingKey = MiniJson.getString(rt, "api_key", "").trim();
                apiKey = incomingKey.isEmpty() && sameProvider ? prev.realtimeApiKey : incomingKey;
            } else {
                apiKey = sameProvider ? prev.realtimeApiKey : "";
            }

            String appId = rt.containsKey("app_id")
                    ? MiniJson.getString(rt, "app_id", "")
                    : (sameProvider ? prev.realtimeAppId : "");
            String accessKey;
            if (clearApiKey) {
                accessKey = "";
            } else if (rt.containsKey("access_key")) {
                String incomingAcc = MiniJson.getString(rt, "access_key", "").trim();
                accessKey = incomingAcc.isEmpty() && sameProvider ? prev.realtimeAccessKey : incomingAcc;
            } else {
                accessKey = sameProvider ? prev.realtimeAccessKey : "";
            }
            String resourceId = rt.containsKey("resource_id")
                    ? MiniJson.getString(rt, "resource_id", "")
                    : (sameProvider ? prev.realtimeResourceId : "");

            long minSettleMs = rt.containsKey("min_settle_ms")
                    ? MiniJson.getLong(rt, "min_settle_ms", prev.realtimeMinSettleMs)
                    : (src.containsKey("min_settle_ms")
                            ? MiniJson.getLong(src, "min_settle_ms", prev.realtimeMinSettleMs)
                            : prev.realtimeMinSettleMs);
            long idleMs = rt.containsKey("idle_timeout_ms")
                    ? MiniJson.getLong(rt, "idle_timeout_ms", prev.realtimeIdleTimeoutMs)
                    : prev.realtimeIdleTimeoutMs;
            long maxMs = rt.containsKey("max_duration_ms")
                    ? MiniJson.getLong(rt, "max_duration_ms", prev.realtimeMaxDurationMs)
                    : prev.realtimeMaxDurationMs;

            String localToolsJson = prev.realtimeLocalToolsJson;
            if (rt.containsKey("local_tools")) {
                localToolsJson = MiniJson.encodeLocalToolsField(rt.get("local_tools"));
            }

            return new SyncedDeviceConfig(
                    version,
                    updatedAt,
                    mode,
                    handoff,
                    localWake,
                    wakePolicy,
                    asrMode,
                    uiMode,
                    wakeAckMode,
                    hostOrigin,
                    pbUrl,
                    orbPage,
                    homePage,
                    epochFloor,
                    normProvider,
                    endpointUrl,
                    model,
                    voice,
                    systemPrompt,
                    apiKey,
                    appId,
                    accessKey,
                    resourceId,
                    minSettleMs,
                    idleMs,
                    maxMs,
                    localToolsJson
            );
        }

        Map<String, Object> toPublicStatusMap(boolean watcherRunning, boolean readLogsGranted, int currentEpoch) {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("ok", true);
            m.put("synced", isSynced());
            m.put("config_version", configVersion);
            m.put("updated_at_ms", updatedAtMs);
            m.put("conversation_mode", conversationMode);
            m.put("handoff_after_xiaoai_wake", handoffAfterXiaoaiWake);
            m.put("local_wake_enabled", localWakeEnabled);
            m.put("local_wake_active", watcherRunning && readLogsGranted && localWakeEnabled);
            m.put("local_wake_watcher_running", watcherRunning);
            m.put("read_logs_granted", readLogsGranted);
            m.put("wake_trigger_policy", wakeTriggerPolicy);
            m.put("asr_mode", asrMode);
            m.put("ui_mode", uiMode);
            m.put("wake_ack_mode", wakeAckMode);
            m.put("host_origin", hostOrigin);
            m.put("phonebox_agent_url", phoneboxAgentUrl);
            m.put("phonebox_orb_page", phoneboxOrbPage);
            m.put("phonebox_home_page", phoneboxHomePage);
            m.put("current_epoch", currentEpoch);
            m.put("realtime_doubao_ready", isRealtimeDoubaoReady());
            m.put("provider", realtimeProvider);
            m.put("model", realtimeModel);
            m.put("voice", realtimeVoice);
            m.put("has_api_key", !realtimeApiKey.isEmpty());
            m.put("has_access_key", !realtimeAccessKey.isEmpty());
            m.put("has_system_prompt", !realtimeSystemPrompt.isEmpty());
            m.put("prompt_len", realtimeSystemPrompt.length());
            m.put("min_settle_ms", realtimeMinSettleMs);
            m.put("idle_timeout_ms", realtimeIdleTimeoutMs);
            m.put("max_duration_ms", realtimeMaxDurationMs);
            return m;
        }

        Map<String, Object> toDuplexStartBody(long effectiveSettleMs, String effectiveTelemetryOrigin) {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("provider", realtimeProvider);
            m.put("endpoint_url", realtimeEndpointUrl);
            m.put("model", realtimeModel);
            m.put("voice", realtimeVoice);
            m.put("system_prompt", realtimeSystemPrompt);
            m.put("api_key", realtimeApiKey);
            if (!realtimeAppId.isEmpty()) {
                m.put("app_id", realtimeAppId);
            }
            if (!realtimeAccessKey.isEmpty()) {
                m.put("access_key", realtimeAccessKey);
            }
            if (!realtimeResourceId.isEmpty()) {
                m.put("resource_id", realtimeResourceId);
            }
            String tel = firstNonEmpty(effectiveTelemetryOrigin, hostOrigin);
            if (!tel.isEmpty()) {
                m.put("telemetry_origin", tel);
            }
            m.put("min_settle_ms", Math.max(0L, effectiveSettleMs));
            m.put("idle_timeout_ms", realtimeIdleTimeoutMs);
            m.put("max_duration_ms", realtimeMaxDurationMs);
            m.put("local_initiated", true);
            if (!realtimeLocalToolsJson.isEmpty()) {
                try {
                    Object tools = MiniJson.parseValue(realtimeLocalToolsJson);
                    if (tools instanceof java.util.List && !((java.util.List<?>) tools).isEmpty()) {
                        m.put("local_tools", tools);
                    }
                } catch (Throwable ignored) {
                    // omit malformed local_tools from local start body
                }
            }
            return m;
        }

        /** Private app-only serialization for MODE_PRIVATE persistence (never log or return over HTTP). */
        String toStorageJson() {
            Map<String, Object> root = new LinkedHashMap<>();
            root.put("config_version", configVersion);
            root.put("updated_at_ms", updatedAtMs);
            root.put("conversation_mode", conversationMode);
            root.put("handoff_after_xiaoai_wake", handoffAfterXiaoaiWake);
            root.put("local_wake_enabled", localWakeEnabled);
            root.put("wake_trigger_policy", wakeTriggerPolicy);
            root.put("asr_mode", asrMode);
            root.put("ui_mode", uiMode);
            root.put("wake_ack_mode", wakeAckMode);
            root.put("host_origin", hostOrigin);
            root.put("phonebox_agent_url", phoneboxAgentUrl);
            root.put("phonebox_orb_page", phoneboxOrbPage);
            root.put("phonebox_home_page", phoneboxHomePage);
            root.put("wake_epoch_floor", wakeEpochFloor);
            Map<String, Object> rt = new LinkedHashMap<>();
            rt.put("provider", realtimeProvider);
            rt.put("endpoint_url", realtimeEndpointUrl);
            rt.put("model", realtimeModel);
            rt.put("voice", realtimeVoice);
            rt.put("system_prompt", realtimeSystemPrompt);
            rt.put("api_key", realtimeApiKey);
            rt.put("app_id", realtimeAppId);
            rt.put("access_key", realtimeAccessKey);
            rt.put("resource_id", realtimeResourceId);
            rt.put("min_settle_ms", realtimeMinSettleMs);
            rt.put("idle_timeout_ms", realtimeIdleTimeoutMs);
            rt.put("max_duration_ms", realtimeMaxDurationMs);
            if (!realtimeLocalToolsJson.isEmpty()) {
                try {
                    Object tools = MiniJson.parseValue(realtimeLocalToolsJson);
                    if (tools != null) {
                        rt.put("local_tools", tools);
                    }
                } catch (Throwable ignored) {
                    // skip malformed persisted tools
                }
            }
            root.put("realtime", rt);
            return MiniJson.stringify(root);
        }

        static SyncedDeviceConfig fromStorageJson(String raw) {
            if (raw == null || raw.trim().isEmpty()) {
                return empty();
            }
            try {
                Map<String, Object> parsed = MiniJson.parseObject(raw);
                return fromSyncJson(parsed, empty(), "");
            } catch (Throwable ignored) {
                return empty();
            }
        }
    }
}

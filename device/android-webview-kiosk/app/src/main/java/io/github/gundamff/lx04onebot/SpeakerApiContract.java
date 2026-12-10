package io.github.gundamff.lx04onebot;

import java.net.URL;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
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
}

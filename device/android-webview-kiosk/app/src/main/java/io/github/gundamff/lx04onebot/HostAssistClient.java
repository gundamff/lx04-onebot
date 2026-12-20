package io.github.gundamff.lx04onebot;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Internal HTTP callback client from Speaker APK -> PC host (:8875) assist endpoints.
 *
 * Architectural invariant:
 * - External backends (AstrBot, DSH Tavern, etc.) call the Speaker APK (:8876/v1/*).
 * - This client lets the APK transparently ask the host (:8875) for MiMo TTS synthesis
 *   and official PhoneBox page goto/push, without exposing :8875 as the public contract.
 *
 * Pure Java (zero Android imports) for JVM integration testing.
 */
class HostAssistClient {
    static final String INTERNAL_ORB_PATH = "/api/internal/apk/orb";
    static final String INTERNAL_TTS_PATH = "/api/internal/apk/tts";
    static final String TTS_DONE_PATH = "/api/orb/tts-done";
    static final String PHONEBOX_GOTO_HOST_PATH = "/api/phonebox/goto";

    private static final int ORB_CONNECT_TIMEOUT_MS = 2500;
    private static final int ORB_READ_TIMEOUT_MS = 4000;
    private static final int DIRECT_PB_CONNECT_TIMEOUT_MS = 1000;
    private static final int DIRECT_PB_READ_TIMEOUT_MS = 1500;
    private static final int TTS_CONNECT_TIMEOUT_MS = 4000;
    private static final int TTS_READ_TIMEOUT_MS = 65000;

    static final class OrbAssistRequest {
        final String state;
        final String subtitle;
        final String userText;
        final String turnSource;
        final boolean keepOrb;
        final boolean gotoOrb;
        final String audioUrl;
        final long ttsStartedAtMs;
        final long ttsDurationMs;
        final String thinkingStage;
        final String thinkingDetail;
        final long thinkingStartedAtMs;

        OrbAssistRequest(
                String state,
                String subtitle,
                String userText,
                String turnSource,
                boolean keepOrb,
                boolean gotoOrb,
                String audioUrl,
                long ttsStartedAtMs,
                long ttsDurationMs,
                String thinkingStage,
                String thinkingDetail,
                long thinkingStartedAtMs
        ) {
            this.state = state;
            this.subtitle = subtitle;
            this.userText = userText;
            this.turnSource = turnSource;
            this.keepOrb = keepOrb;
            this.gotoOrb = gotoOrb;
            this.audioUrl = audioUrl;
            this.ttsStartedAtMs = ttsStartedAtMs;
            this.ttsDurationMs = ttsDurationMs;
            this.thinkingStage = thinkingStage;
            this.thinkingDetail = thinkingDetail;
            this.thinkingStartedAtMs = thinkingStartedAtMs;
        }

        Map<String, Object> toJsonMap() {
            Map<String, Object> m = new LinkedHashMap<>();
            m.put("state", state != null ? state : "thinking");
            if (subtitle != null) {
                m.put("subtitle", subtitle);
            }
            if (userText != null) {
                m.put("user_text", userText);
            }
            if (turnSource != null && !turnSource.isEmpty()) {
                m.put("turn_source", turnSource);
            }
            m.put("keep_orb", keepOrb);
            m.put("goto_orb", gotoOrb);
            if (audioUrl != null && !audioUrl.isEmpty()) {
                m.put("audio_url", audioUrl);
            }
            if (ttsStartedAtMs > 0) {
                m.put("tts_started_at_ms", ttsStartedAtMs);
            }
            if (ttsDurationMs > 0) {
                m.put("tts_duration_ms", ttsDurationMs);
            }
            if (thinkingStage != null && !thinkingStage.isEmpty()) {
                m.put("thinking_stage", thinkingStage);
            }
            if (thinkingDetail != null && !thinkingDetail.isEmpty()) {
                m.put("thinking_detail", thinkingDetail);
            }
            if (thinkingStartedAtMs > 0) {
                m.put("thinking_started_at_ms", thinkingStartedAtMs);
            }
            return m;
        }
    }

    static final class OrbAssistResult {
        final boolean ok;
        final String originUsed;
        final boolean phoneboxGotoOk;
        final boolean phoneboxPushOk;
        final String orbState;
        final String error;

        OrbAssistResult(
                boolean ok,
                String originUsed,
                boolean phoneboxGotoOk,
                boolean phoneboxPushOk,
                String orbState,
                String error
        ) {
            this.ok = ok;
            this.originUsed = originUsed != null ? originUsed : "";
            this.phoneboxGotoOk = phoneboxGotoOk;
            this.phoneboxPushOk = phoneboxPushOk;
            this.orbState = orbState != null ? orbState : "";
            this.error = error != null ? error : "";
        }
    }

    static final class TtsAssistResult {
        final boolean ok;
        final String originUsed;
        final String audioUrl;
        final String resolvedAudioUrl;
        final String audioSpectrumUrl;
        final long durationMs;
        final String provider;
        final String error;

        TtsAssistResult(
                boolean ok,
                String originUsed,
                String audioUrl,
                String resolvedAudioUrl,
                String audioSpectrumUrl,
                long durationMs,
                String provider,
                String error
        ) {
            this.ok = ok;
            this.originUsed = originUsed != null ? originUsed : "";
            this.audioUrl = audioUrl != null ? audioUrl : "";
            this.resolvedAudioUrl = resolvedAudioUrl != null ? resolvedAudioUrl : "";
            this.audioSpectrumUrl = audioSpectrumUrl != null ? audioSpectrumUrl : "";
            this.durationMs = Math.max(0L, durationMs);
            this.provider = provider != null ? provider : "";
            this.error = error != null ? error : "";
        }
    }

    static final class HttpReply {
        final int statusCode;
        final String body;

        HttpReply(int statusCode, String body) {
            this.statusCode = statusCode;
            this.body = body != null ? body : "";
        }
    }

    OrbAssistResult assistShowOrb(List<String> originCandidates, OrbAssistRequest req) {
        if (originCandidates == null || originCandidates.isEmpty()) {
            return new OrbAssistResult(false, "", false, false, req.state, "no_host_origin");
        }
        String payload = MiniJson.stringify(req.toJsonMap());
        String lastError = "host_unreachable";
        for (String origin : originCandidates) {
            if (origin == null || origin.trim().isEmpty()) {
                continue;
            }
            String cleanOrigin = origin.trim();
            try {
                HttpReply reply = postJson(cleanOrigin + INTERNAL_ORB_PATH, payload, ORB_CONNECT_TIMEOUT_MS, ORB_READ_TIMEOUT_MS);
                if (reply.statusCode >= 200 && reply.statusCode < 300) {
                    Map<String, Object> parsed = safeParseObject(reply.body);
                    boolean pbGoto = MiniJson.getBoolean(parsed, "phonebox_goto", false);
                    boolean pbPush = MiniJson.getBoolean(parsed, "phonebox_push", false);
                    String pbErr = MiniJson.getString(parsed, "phonebox_error", "");
                    String orbState = req.state;
                    Object orbObj = parsed.get("orb");
                    if (orbObj instanceof Map) {
                        @SuppressWarnings("unchecked")
                        Map<String, Object> orbMap = (Map<String, Object>) orbObj;
                        String st = MiniJson.getString(orbMap, "orb_state", "");
                        if (!st.isEmpty()) {
                            orbState = st;
                        }
                    }
                    return new OrbAssistResult(true, cleanOrigin, pbGoto, pbPush, orbState, pbErr);
                }
                lastError = extractHttpError(reply);
                return new OrbAssistResult(false, cleanOrigin, false, false, req.state, lastError);
            } catch (IOException ioe) {
                lastError = "host " + cleanOrigin + " unreachable: " + ioe.getMessage();
            }
        }
        return new OrbAssistResult(false, originCandidates.get(0), false, false, req.state, lastError);
    }

    TtsAssistResult assistSynthesizeTts(List<String> originCandidates, String text) {
        if (originCandidates == null || originCandidates.isEmpty()) {
            return new TtsAssistResult(false, "", "", "", "", 0L, "", "no_host_origin");
        }
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("text", text);
        String payload = MiniJson.stringify(body);
        String lastError = "host_unreachable";
        for (String origin : originCandidates) {
            if (origin == null || origin.trim().isEmpty()) {
                continue;
            }
            String cleanOrigin = origin.trim();
            try {
                HttpReply reply = postJson(cleanOrigin + INTERNAL_TTS_PATH, payload, TTS_CONNECT_TIMEOUT_MS, TTS_READ_TIMEOUT_MS);
                if (reply.statusCode >= 200 && reply.statusCode < 300) {
                    Map<String, Object> parsed = safeParseObject(reply.body);
                    boolean ok = MiniJson.getBoolean(parsed, "ok", true);
                    String audioUrl = MiniJson.getString(parsed, "audio_url", "").trim();
                    String spectrumUrl = MiniJson.getString(parsed, "audio_spectrum_url", "").trim();
                    long durMs = MiniJson.getLong(parsed, "audio_duration_ms", 0L);
                    String provider = MiniJson.getString(parsed, "tts_provider", "");
                    if (!ok || audioUrl.isEmpty()) {
                        String err = MiniJson.getString(parsed, "error", "host TTS returned empty audio_url");
                        return new TtsAssistResult(false, cleanOrigin, "", "", "", 0L, provider, err);
                    }
                    String resolved = SpeakerApiContract.resolveAudioUrl(cleanOrigin, audioUrl);
                    return new TtsAssistResult(true, cleanOrigin, audioUrl, resolved, spectrumUrl, durMs, provider, "");
                }
                lastError = extractHttpError(reply);
                return new TtsAssistResult(false, cleanOrigin, "", "", "", 0L, "", lastError);
            } catch (IOException ioe) {
                lastError = "host " + cleanOrigin + " unreachable: " + ioe.getMessage();
            }
        }
        return new TtsAssistResult(false, originCandidates.get(0), "", "", "", 0L, "", lastError);
    }

    boolean assistNotifyTtsDone(String origin, String audioUrl, String reason, boolean pushPhonebox) {
        if (origin == null || origin.trim().isEmpty()) {
            return false;
        }
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("audio_url", audioUrl != null ? audioUrl : "");
        body.put("reason", reason != null ? reason : "proactive_tts_done");
        body.put("push_phonebox", pushPhonebox);
        try {
            HttpReply reply = postJson(
                    origin.trim() + TTS_DONE_PATH,
                    MiniJson.stringify(body),
                    ORB_CONNECT_TIMEOUT_MS,
                    ORB_READ_TIMEOUT_MS
            );
            return reply.statusCode >= 200 && reply.statusCode < 300;
        } catch (IOException ignored) {
            return false;
        }
    }

    /**
     * Lightweight host-origin liveness probe. Returns true when the PC host answers
     * GET /api/orb with an HTTP response; false when the PC/host is unreachable.
     */
    boolean probeHostReachable(String baseUrl, int timeoutMs) {
        String base = SpeakerApiContract.extractOrigin(baseUrl);
        if (base.isEmpty()) {
            return false;
        }
        int timeout = Math.max(200, timeoutMs);
        HttpURLConnection conn = null;
        try {
            URL url = new URL(base + "/api/orb");
            conn = (HttpURLConnection) url.openConnection();
            conn.setConnectTimeout(timeout);
            conn.setReadTimeout(timeout);
            conn.setRequestMethod("GET");
            conn.setUseCaches(false);
            int code = conn.getResponseCode();
            if (code != 200) {
                return false;
            }
            String body = readStreamUtf8(conn.getInputStream());
            return NativeXiaoaiHandoff.orbProbeBodyLooksValid(body);
        } catch (Throwable ignored) {
            return false;
        } finally {
            if (conn != null) {
                try {
                    conn.disconnect();
                } catch (Throwable ignored) {
                }
            }
        }
    }

    /**
     * Direct speaker -> PhoneBox PC Agent page switch (POST /api/goto/<page>?countdown=0).
     * Returns true only on 2xx; fails fast on loopback/empty URL or connection refused so
     * caller can immediately fall back to host /api/internal/apk/orb or legacy Activity.
     */
    boolean tryDirectPhoneBoxGoto(String phoneboxAgentUrl, String pageId) {
        String base = SpeakerApiContract.extractOrigin(phoneboxAgentUrl);
        if (base.isEmpty() || SpeakerApiContract.isLoopbackOrigin(base)) {
            return false;
        }
        String page = (pageId == null || pageId.trim().isEmpty()) ? "home" : pageId.trim();
        try {
            String encoded = URLEncoder.encode(page, "UTF-8").replace("+", "%20");
            HttpReply reply = postJson(
                    base + "/api/goto/" + encoded + "?countdown=0",
                    "{}",
                    DIRECT_PB_CONNECT_TIMEOUT_MS,
                    DIRECT_PB_READ_TIMEOUT_MS
            );
            return reply.statusCode >= 200 && reply.statusCode < 300;
        } catch (Throwable ignored) {
            return false;
        }
    }

    boolean tryDirectPhoneBoxPushOrb(
            String phoneboxAgentUrl,
            String state,
            String subtitle,
            boolean keepOrb
    ) {
        String base = SpeakerApiContract.extractOrigin(phoneboxAgentUrl);
        if (base.isEmpty() || SpeakerApiContract.isLoopbackOrigin(base)) {
            return false;
        }
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("orb_state", state != null ? state : "listening");
        payload.put("subtitle", subtitle != null ? subtitle : "");
        payload.put("caption_ai", "thinking".equals(state) ? "" : (subtitle != null ? subtitle : ""));
        payload.put("caption_user", "");
        payload.put("user_text", "");
        payload.put("tts_active", "speaking".equals(state));
        payload.put("keep_orb", keepOrb);
        try {
            HttpReply reply = postJson(
                    base + "/api/push/laoai?ttl=300",
                    MiniJson.stringify(payload),
                    DIRECT_PB_CONNECT_TIMEOUT_MS,
                    DIRECT_PB_READ_TIMEOUT_MS
            );
            return reply.statusCode >= 200 && reply.statusCode < 300;
        } catch (Throwable ignored) {
            return false;
        }
    }

    boolean assistHostPhoneBoxGoto(List<String> originCandidates, String pageId) {
        if (originCandidates == null || originCandidates.isEmpty()) {
            return false;
        }
        String page = (pageId == null || pageId.trim().isEmpty()) ? "home" : pageId.trim();
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("page", page);
        body.put("countdown", 0);
        String json = MiniJson.stringify(body);
        for (String origin : originCandidates) {
            if (origin == null || origin.trim().isEmpty()) {
                continue;
            }
            try {
                HttpReply reply = postJson(
                        origin.trim() + PHONEBOX_GOTO_HOST_PATH,
                        json,
                        ORB_CONNECT_TIMEOUT_MS,
                        ORB_READ_TIMEOUT_MS
                );
                if (reply.statusCode >= 200 && reply.statusCode < 300) {
                    return true;
                }
            } catch (IOException ignored) {
                // Try next origin candidate.
            }
        }
        return false;
    }

    protected HttpReply postJson(String fullUrl, String jsonBody, int connectTimeoutMs, int readTimeoutMs) throws IOException {
        HttpURLConnection conn = null;
        try {
            URL url = new URL(fullUrl);
            conn = (HttpURLConnection) url.openConnection();
            conn.setConnectTimeout(connectTimeoutMs);
            conn.setReadTimeout(readTimeoutMs);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            byte[] bytes = jsonBody.getBytes(StandardCharsets.UTF_8);
            conn.setFixedLengthStreamingMode(bytes.length);
            try (OutputStream os = conn.getOutputStream()) {
                os.write(bytes);
            }
            int code = conn.getResponseCode();
            InputStream stream = (code >= 200 && code < 400) ? conn.getInputStream() : conn.getErrorStream();
            String respBody = readStreamUtf8(stream);
            return new HttpReply(code, respBody);
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    private static Map<String, Object> safeParseObject(String raw) {
        try {
            return MiniJson.parseObject(raw);
        } catch (Throwable ignored) {
            return new LinkedHashMap<>();
        }
    }

    private static String extractHttpError(HttpReply reply) {
        Map<String, Object> parsed = safeParseObject(reply.body);
        String msg = MiniJson.getString(parsed, "error", "").trim();
        if (!msg.isEmpty()) {
            return "HTTP " + reply.statusCode + ": " + msg;
        }
        String snippet = reply.body.trim();
        if (snippet.length() > 160) {
            snippet = snippet.substring(0, 160);
        }
        return snippet.isEmpty() ? ("HTTP " + reply.statusCode) : ("HTTP " + reply.statusCode + ": " + snippet);
    }

    private static String readStreamUtf8(InputStream in) throws IOException {
        if (in == null) {
            return "";
        }
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buf = new byte[4096];
        int n;
        try {
            while ((n = in.read(buf)) >= 0) {
                if (n > 0) {
                    out.write(buf, 0, n);
                }
            }
        } finally {
            try {
                in.close();
            } catch (IOException ignored) {
            }
        }
        return new String(out.toByteArray(), StandardCharsets.UTF_8);
    }
}

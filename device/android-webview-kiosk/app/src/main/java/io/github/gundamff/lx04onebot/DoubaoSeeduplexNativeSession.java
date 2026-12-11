package io.github.gundamff.lx04onebot;

import android.content.Context;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioTrack;
import android.os.Build;
import android.os.SystemClock;
import android.util.Base64;
import android.util.Log;

import org.json.JSONObject;

import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.Locale;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;

import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.Response;
import okhttp3.WebSocket;
import okhttp3.WebSocketListener;
import okio.ByteString;

/**
 * On-device Doubao Seeduplex duplex: mic PCM append + 24 kHz downlink on STREAM_VOICE_CALL.
 * Secrets live only in memory; never logged.
 */
final class DoubaoSeeduplexNativeSession {
    private static final String TAG = "Lx04DoubaoNative";
    private static final String DEFAULT_ENDPOINT =
            "wss://openspeech.bytedance.com/api/v3/duplex/realtime/dialogue";
    private static final int OUTPUT_RATE = 24000;
    private static final long TELEMETRY_INTERVAL_MS = 400L;

    static final class Config {
        final String endpointUrl;
        final String model;
        final String voice;
        final String apiKey;
        final String appId;
        final String accessKey;
        final String resourceId;
        final String telemetryOrigin;

        Config(
                String endpointUrl,
                String model,
                String voice,
                String apiKey,
                String appId,
                String accessKey,
                String resourceId,
                String telemetryOrigin
        ) {
            this.endpointUrl = endpointUrl;
            this.model = model;
            this.voice = voice;
            this.apiKey = apiKey;
            this.appId = appId;
            this.accessKey = accessKey;
            this.resourceId = resourceId;
            this.telemetryOrigin = telemetryOrigin;
        }

        static Config fromJson(java.util.Map<String, Object> body) {
            String ep = MiniJson.getString(body, "endpoint_url", "").trim();
            if (ep.isEmpty()) {
                ep = DEFAULT_ENDPOINT;
            }
            String model = MiniJson.getString(body, "model", "1.2.6.1").trim();
            String voice = MiniJson.getString(body, "voice", "zh_female_vv_jupiter_bigtts").trim();
            String key = MiniJson.getString(body, "api_key", "").trim();
            if (key.isEmpty()) {
                throw new IllegalArgumentException("api_key is required");
            }
            String telemetry = MiniJson.getString(body, "telemetry_origin", "").trim();
            return new Config(
                    ep,
                    model,
                    voice,
                    key,
                    MiniJson.getString(body, "app_id", "").trim(),
                    MiniJson.getString(body, "access_key", "").trim(),
                    MiniJson.getString(body, "resource_id", "").trim(),
                    telemetry
            );
        }
    }

    private static final DoubaoSeeduplexNativeSession INSTANCE = new DoubaoSeeduplexNativeSession();

    static DoubaoSeeduplexNativeSession get() {
        return INSTANCE;
    }

    private final OkHttpClient client = new OkHttpClient.Builder().build();
    private final Object lock = new Object();
    private volatile boolean active;
    private volatile int armedEpoch;
    private volatile WebSocket webSocket;
    private volatile AudioTrack track;
    private volatile Thread telemetryThread;
    private volatile ConversationOverlayHelper overlayHelper;
    private final AtomicLong micBytesSent = new AtomicLong();
    private final AtomicInteger micFramesSent = new AtomicInteger();
    private final AtomicLong audioBytesPlayed = new AtomicLong();
    private final AtomicInteger audioChunksPlayed = new AtomicInteger();
    private volatile String userText = "";
    private volatile String assistantText = "";
    private volatile boolean userSpeechSeen;
    private volatile boolean wsReady;
    private volatile boolean modelResponsePending;
    private volatile String lastError = "";

    private DoubaoSeeduplexNativeSession() {
    }

    boolean isActive() {
        return active;
    }

    boolean start(Context context, Config config, int epoch, ConversationOverlayHelper overlay) {
        if (context == null || config == null) {
            return false;
        }
        synchronized (lock) {
            if (active && epoch > 0 && epoch < armedEpoch) {
                Log.i(TAG, "duplex ignore stale start epoch=" + epoch + " armed=" + armedEpoch);
                return false;
            }
            stopInternal(0, false);
            armedEpoch = epoch > 0 ? epoch : 1;
            active = true;
            wsReady = false;
            micBytesSent.set(0);
            micFramesSent.set(0);
            audioBytesPlayed.set(0);
            audioChunksPlayed.set(0);
            userText = "";
            assistantText = "";
            userSpeechSeen = false;
            modelResponsePending = false;
            lastError = "";
            overlayHelper = overlay;
        }
        if (overlayHelper != null) {
            overlayHelper.showRealtimeCallShield();
        }
        connectWebSocket(config);
        startTelemetryLoop(config.telemetryOrigin, epoch);
        Log.i(TAG, "duplex start epoch=" + armedEpoch + " endpoint=" + sanitizeEndpoint(config.endpointUrl));
        return true;
    }

    void stop(int epoch) {
        synchronized (lock) {
            if (active && epoch > 0 && epoch != armedEpoch) {
                Log.i(TAG, "duplex ignore stop epoch=" + epoch + " armed=" + armedEpoch);
                return;
            }
            stopInternal(epoch, true);
        }
    }

    boolean appendPcm(byte[] pcm) {
        if (pcm == null || pcm.length == 0 || !active) {
            return false;
        }
        WebSocket ws = webSocket;
        if (!wsReady || ws == null) {
            return false;
        }
        try {
            JSONObject payload = new JSONObject();
            payload.put("type", "input_audio_buffer.append");
            payload.put("audio", Base64.encodeToString(pcm, Base64.NO_WRAP));
            if (!ws.send(payload.toString())) {
                return false;
            }
            micBytesSent.addAndGet(pcm.length);
            micFramesSent.incrementAndGet();
            userSpeechSeen = true;
            return true;
        } catch (Throwable t) {
            lastError = "append_failed";
            return false;
        }
    }

    void setInputMuted(boolean muted) {
        WebSocket ws = webSocket;
        if (!wsReady || ws == null) {
            return;
        }
        try {
            JSONObject payload = new JSONObject();
            payload.put("type", muted ? "input_audio_mute.commit" : "input_audio_unmute.commit");
            ws.send(payload.toString());
        } catch (Throwable ignored) {
        }
    }

    void interruptResponse() {
        WebSocket ws = webSocket;
        if (!wsReady || ws == null) {
            return;
        }
        try {
            JSONObject payload = new JSONObject();
            payload.put("type", "response.cancel");
            ws.send(payload.toString());
        } catch (Throwable ignored) {
        }
        flushTrack();
        modelResponsePending = false;
    }

    private void connectWebSocket(final Config config) {
        Request.Builder rb = new Request.Builder()
                .url(config.endpointUrl)
                .addHeader("X-Api-Key", config.apiKey)
                .addHeader("X-Api-Connect-Id", UUID.randomUUID().toString());
        if (config.appId != null && !config.appId.isEmpty()) {
            rb.addHeader("X-Api-App-ID", config.appId);
        }
        if (config.accessKey != null && !config.accessKey.isEmpty()) {
            rb.addHeader("X-Api-Access-Key", config.accessKey);
        }
        if (config.resourceId != null && !config.resourceId.isEmpty()) {
            rb.addHeader("X-Api-Resource-Id", config.resourceId);
        } else if (config.appId != null && !config.appId.isEmpty()
                && config.accessKey != null && !config.accessKey.isEmpty()) {
            rb.addHeader("X-Api-Resource-Id", "volc.speech.dialog");
        }
        client.newWebSocket(rb.build(), new WebSocketListener() {
            @Override
            public void onOpen(WebSocket ws, Response response) {
                synchronized (lock) {
                    webSocket = ws;
                }
                sendSessionCreate(ws, config);
            }

            @Override
            public void onMessage(WebSocket ws, String text) {
                handleServerJson(text);
            }

            @Override
            public void onMessage(WebSocket ws, ByteString bytes) {
                if (bytes != null) {
                    handleServerJson(bytes.utf8());
                }
            }

            @Override
            public void onFailure(WebSocket ws, Throwable t, Response response) {
                lastError = "ws_failure";
                Log.w(TAG, "duplex ws failure", t);
                synchronized (lock) {
                    if (webSocket == ws) {
                        webSocket = null;
                        wsReady = false;
                    }
                }
            }

            @Override
            public void onClosed(WebSocket ws, int code, String reason) {
                synchronized (lock) {
                    if (webSocket == ws) {
                        webSocket = null;
                        wsReady = false;
                    }
                }
            }
        });
    }

    private void sendSessionCreate(WebSocket ws, Config config) {
        try {
            JSONObject audioInFmt = new JSONObject();
            audioInFmt.put("type", "pcm");
            audioInFmt.put("rate", 16000);
            JSONObject audioIn = new JSONObject();
            audioIn.put("format", audioInFmt);
            JSONObject audioOutFmt = new JSONObject();
            audioOutFmt.put("type", "pcm_s16le");
            audioOutFmt.put("rate", OUTPUT_RATE);
            JSONObject audioOut = new JSONObject();
            audioOut.put("format", audioOutFmt);
            audioOut.put("voice", config.voice);
            JSONObject audio = new JSONObject();
            audio.put("input", audioIn);
            audio.put("output", audioOut);
            JSONObject session = new JSONObject();
            session.put("model", config.model);
            session.put("audio", audio);
            JSONObject root = new JSONObject();
            root.put("type", "session.create");
            root.put("session", session);
            ws.send(root.toString());
        } catch (Throwable t) {
            lastError = "session_create_failed";
            Log.w(TAG, "duplex session.create failed", t);
        }
    }

    private void handleServerJson(String text) {
        if (text == null || text.isEmpty()) {
            return;
        }
        try {
            JSONObject msg = new JSONObject(text);
            String type = msg.optString("type", "");
            if ("session.created".equals(type)) {
                wsReady = true;
                Log.i(TAG, "duplex ws session.created");
                return;
            }
            if (type.contains("input_audio_transcription") || "asr.delta".equals(type)
                    || "asr.completed".equals(type)) {
                String delta = msg.optString("delta", "");
                if (delta.isEmpty()) {
                    delta = msg.optString("transcript", msg.optString("text", ""));
                }
                if (!delta.isEmpty()) {
                    userText = delta;
                    userSpeechSeen = true;
                }
                return;
            }
            if (type.contains("output_text") || type.contains("audio_transcript")
                    || type.contains("response.text")) {
                String delta = msg.optString("delta", "");
                if (delta.isEmpty()) {
                    delta = msg.optString("transcript", msg.optString("text", ""));
                }
                if (!delta.isEmpty()) {
                    assistantText = delta;
                    modelResponsePending = true;
                }
                return;
            }
            if (type.startsWith("response.") && !type.contains("audio.delta")) {
                if ("response.created".equals(type)
                        || "response.output_item.added".equals(type)
                        || "response.output_text.delta".equals(type)) {
                    modelResponsePending = true;
                }
            }
            if ("response.output_audio.delta".equals(type) || "response.audio.delta".equals(type)) {
                modelResponsePending = true;
                String b64 = msg.optString("delta", msg.optString("audio", ""));
                if (!b64.isEmpty()) {
                    byte[] pcm = Base64.decode(b64, Base64.DEFAULT);
                    if (pcm != null && pcm.length > 0) {
                        writeDownlink(pcm);
                    }
                }
                return;
            }
            if ("response.output_audio.done".equals(type) || "response.audio.done".equals(type)) {
                flushTrack();
                modelResponsePending = false;
            }
            if ("response.done".equals(type) || "response.completed".equals(type)) {
                modelResponsePending = false;
            }
            if ("error".equals(type)) {
                lastError = "server_error";
                Log.w(TAG, "duplex server error type=" + type);
            }
        } catch (Throwable t) {
            Log.w(TAG, "duplex json parse failed", t);
        }
    }

    private void writeDownlink(byte[] pcm) {
        if (pcm == null || pcm.length == 0 || !active) {
            return;
        }
        AudioTrack t = ensureTrack();
        if (t == null || t.getState() != AudioTrack.STATE_INITIALIZED) {
            return;
        }
        try {
            if (t.getPlayState() != AudioTrack.PLAYSTATE_PLAYING) {
                t.play();
            }
            int offset = 0;
            while (offset < pcm.length) {
                int wrote;
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                    wrote = t.write(pcm, offset, pcm.length - offset, AudioTrack.WRITE_BLOCKING);
                } else {
                    wrote = t.write(pcm, offset, pcm.length - offset);
                }
                if (wrote <= 0) {
                    break;
                }
                offset += wrote;
            }
            audioBytesPlayed.addAndGet(pcm.length);
            audioChunksPlayed.incrementAndGet();
        } catch (Throwable tErr) {
            Log.w(TAG, "duplex track write failed", tErr);
        }
    }

    private AudioTrack ensureTrack() {
        AudioTrack existing = track;
        if (existing != null && existing.getState() == AudioTrack.STATE_INITIALIZED) {
            return existing;
        }
        int channel = AudioFormat.CHANNEL_OUT_MONO;
        int format = AudioFormat.ENCODING_PCM_16BIT;
        int minBuf = AudioTrack.getMinBufferSize(OUTPUT_RATE, channel, format);
        if (minBuf <= 0) {
            minBuf = 4800;
        }
        AudioTrack opened = new AudioTrack(
                AudioManager.STREAM_VOICE_CALL,
                OUTPUT_RATE,
                channel,
                format,
                Math.max(4800, minBuf),
                AudioTrack.MODE_STREAM);
        if (opened.getState() != AudioTrack.STATE_INITIALIZED) {
            try {
                opened.release();
            } catch (Throwable ignored) {
            }
            return null;
        }
        track = opened;
        return opened;
    }

    private void flushTrack() {
        AudioTrack t = track;
        if (t == null || t.getState() != AudioTrack.STATE_INITIALIZED) {
            return;
        }
        try {
            if (t.getPlayState() == AudioTrack.PLAYSTATE_PLAYING) {
                t.pause();
            }
            t.flush();
            t.play();
        } catch (Throwable ignored) {
        }
    }

    private void releaseTrack() {
        AudioTrack t = track;
        track = null;
        if (t == null) {
            return;
        }
        try {
            if (t.getPlayState() == AudioTrack.PLAYSTATE_PLAYING) {
                t.stop();
            }
        } catch (Throwable ignored) {
        }
        try {
            t.release();
        } catch (Throwable ignored) {
        }
    }

    private void stopInternal(int epoch, boolean log) {
        active = false;
        wsReady = false;
        Thread tel = telemetryThread;
        telemetryThread = null;
        if (tel != null) {
            tel.interrupt();
        }
        WebSocket ws = webSocket;
        webSocket = null;
        if (ws != null) {
            try {
                JSONObject close = new JSONObject();
                close.put("type", "session.close");
                ws.send(close.toString());
            } catch (Throwable ignored) {
            }
            try {
                ws.close(1000, "stop");
            } catch (Throwable ignored) {
            }
        }
        releaseTrack();
        if (overlayHelper != null) {
            overlayHelper.hideRealtimeCallShield();
        }
        if (log) {
            Log.i(TAG, "duplex stopped epoch=" + (epoch > 0 ? epoch : armedEpoch));
        }
    }

    private void startTelemetryLoop(final String origin, final int epoch) {
        Thread t = new Thread(() -> telemetryLoop(origin, epoch), "lx04-duplex-telemetry");
        t.setDaemon(true);
        synchronized (lock) {
            telemetryThread = t;
        }
        t.start();
    }

    private void telemetryLoop(String origin, int epoch) {
        final String base = origin == null ? "" : origin.trim();
        while (active && !Thread.currentThread().isInterrupted()) {
            if (!base.isEmpty()) {
                postTelemetry(base, epoch);
            }
            SystemClock.sleep(TELEMETRY_INTERVAL_MS);
        }
    }

    private void postTelemetry(String origin, int epoch) {
        try {
            JSONObject body = new JSONObject();
            body.put("mic_epoch", epoch);
            body.put("mic_bytes_sent", micBytesSent.get());
            body.put("mic_frames_sent", micFramesSent.get());
            body.put("audio_bytes_played", audioBytesPlayed.get());
            body.put("audio_chunks_played", audioChunksPlayed.get());
            body.put("user_text", userText);
            body.put("assistant_text", assistantText);
            body.put("user_speech_seen", userSpeechSeen);
            body.put("running", active && wsReady);
            body.put("ready", wsReady);
            body.put("orb_state", computeOrbStateForTelemetry());
            if (!lastError.isEmpty()) {
                body.put("last_error", lastError);
            }
            byte[] raw = body.toString().getBytes(StandardCharsets.UTF_8);
            URL url = new URL(origin.replaceAll("/+$", "") + "/api/realtime/device/telemetry");
            HttpURLConnection conn = (HttpURLConnection) url.openConnection();
            conn.setConnectTimeout(2000);
            conn.setReadTimeout(2500);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json");
            conn.setFixedLengthStreamingMode(raw.length);
            try (OutputStream os = conn.getOutputStream()) {
                os.write(raw);
            }
            int code = conn.getResponseCode();
            InputStream is = code >= 200 && code < 300 ? conn.getInputStream() : conn.getErrorStream();
            if (is != null) {
                byte[] drain = new byte[128];
                while (is.read(drain) != -1) {
                    // drain
                }
                is.close();
            }
            conn.disconnect();
        } catch (Throwable ignored) {
        }
    }

    private boolean isDownlinkAudible() {
        AudioTrack t = track;
        return t != null
                && t.getState() == AudioTrack.STATE_INITIALIZED
                && t.getPlayState() == AudioTrack.PLAYSTATE_PLAYING;
    }

    private String computeOrbStateForTelemetry() {
        if (!active) {
            return "idle";
        }
        if (!wsReady) {
            return "listening";
        }
        if (isDownlinkAudible()) {
            return "speaking";
        }
        if (modelResponsePending) {
            return "thinking";
        }
        return "listening";
    }

    private static String sanitizeEndpoint(String url) {
        if (url == null) {
            return "";
        }
        int q = url.indexOf('?');
        return q > 0 ? url.substring(0, q) : url;
    }
}
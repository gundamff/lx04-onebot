package io.github.gundamff.lx04onebot;

import android.content.Context;
import android.media.AudioAttributes;
import android.media.AudioFocusRequest;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioRecord;
import android.media.AudioTrack;
import android.media.MediaRecorder;
import android.media.audiofx.AcousticEchoCanceler;
import android.os.Build;
import android.os.SystemClock;
import android.util.Base64;
import android.util.Log;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;

import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.Response;
import okhttp3.WebSocket;
import okhttp3.WebSocketListener;
import okio.ByteString;

/**
 * On-device Doubao Seeduplex full-duplex engine aligned with Nabu takeover lifecycle
 * (lq0 / el / dl / cl / zk / ll):
 *
 * 1. Single-flight session guard + 1800ms rapid-trigger debounce (never tears down active call).
 * 2. Request AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE (USAGE_VOICE_COMMUNICATION / CONTENT_TYPE_SPEECH)
 *    before WS or audio mode changes; abort cleanly if denied; stop cleanly on AUDIOFOCUS_LOSS.
 * 3. Connect Doubao WS (20s pingInterval), send session.create, await session.created + settle
 *    floor while still in MODE_NORMAL.
 * 4. Atomic call-route setup: save mode/speakerphone -> setMode(MODE_IN_COMMUNICATION) ->
 *    setSpeakerphoneOn(!wired && !btSco) -> AudioRecord(VOICE_COMMUNICATION, 16k) ->
 *    AcousticEchoCanceler -> pre-create & play 24k STREAM_VOICE_CALL AudioTrack ->
 *    AudioRecord.startRecording().
 * 5. Dedicated non-blocking uplink (640B raw PCM16, zero soft gain, 128KB WS backpressure cap)
 *    and dedicated non-blocking downlink (4MB queue, sole owner of AudioTrack, 100ms speaking hold,
 *    flush strictly on barge-in/cancel, never on response.output_audio.done).
 * 6. Strict reverse-order symmetric teardown in finally + final ended telemetry + abandon focus.
 *
 * Secrets live only in memory; never logged.
 */
final class DoubaoSeeduplexNativeSession {
    private static final String TAG = "Lx04DoubaoNative";
    private static final String DEFAULT_ENDPOINT =
            "wss://openspeech.bytedance.com/api/v3/duplex/realtime/dialogue";

    private static final int INPUT_RATE = 16000;
    private static final int INPUT_FRAME_BYTES = 640; // 20ms @ 16kHz mono PCM16
    private static final int OUTPUT_RATE = 24000;
    private static final long MAX_WS_QUEUE_BYTES = 131072L; // 128 KiB backpressure cap (Nabu zk.java)
    private static final int MAX_DOWNLINK_QUEUE_BYTES = 4 * 1024 * 1024; // 4 MiB cap (Nabu cl.java)

    private static final long START_DEBOUNCE_MS = 1800L;
    private static final long WS_READY_TIMEOUT_MS = 20_000L;
    private static final long DEFAULT_MIN_SETTLE_MS = 600L;
    private static final long DEFAULT_IDLE_TIMEOUT_MS = 45_000L;
    private static final long DEFAULT_MAX_DURATION_MS = 900_000L;
    private static final long SPEAKING_HOLD_MS = 100L;
    private static final long TELEMETRY_INTERVAL_MS = 400L;
    private static final int SPEECH_ACTIVITY_PEAK_THRESHOLD = 600;
    // LX04 MT8167 AudioPolicyManagerCustomImpl drives STREAM_VOICE_CALL at digital volume 1.000000 (0 dB)
    // whenever volume index >= 6, whereas STREAM_MUSIC/STREAM_ALARM at index 15/20 run at 0.398108 (-8 dB).
    // Driving the Class-D speaker amp at unattenuated 0 dB (+8 dB / 6.3x power) on USB 5V power causes
    // instantaneous PMIC UVLO hard reboots (boot_reason=usb). Compensate in PCM16 downlink so loudness
    // tracks user STREAM_MUSIC volume while capping peak amp power safely below the brownout cliff.
    private static final float MAX_SAFE_DOWNLINK_GAIN = 0.38f;
    private static final float MIN_AUDIBLE_DOWNLINK_GAIN = 0.06f;
    private static final float DEFAULT_FALLBACK_DOWNLINK_GAIN = 0.28f;
    private static final long GAIN_REFRESH_INTERVAL_MS = 500L;
    private static final int UPLINK_STATS_FRAME_INTERVAL = 50;
    private static final long UPLINK_STATS_TIME_INTERVAL_MS = 500L;
    private static final int DOWNLINK_RX_PACKET_INTERVAL = 10;
    private static final long DOWNLINK_RX_TIME_INTERVAL_MS = 500L;
    private static final int DOWNLINK_PLAY_CHUNK_INTERVAL = 25;
    private static final long DOWNLINK_PLAY_TIME_INTERVAL_MS = 500L;
    private static final int MAX_LOG_TEXT_CHARS = 80;

    static final class Config {
        final String endpointUrl;
        final String model;
        final String voice;
        final String systemPrompt;
        final String apiKey;
        final String appId;
        final String accessKey;
        final String resourceId;
        final String telemetryOrigin;
        final long minSettleMs;
        final long idleTimeoutMs;
        final long maxDurationMs;
        final boolean localInitiated;
        final String localToolsJson;

        Config(
                String endpointUrl,
                String model,
                String voice,
                String systemPrompt,
                String apiKey,
                String appId,
                String accessKey,
                String resourceId,
                String telemetryOrigin,
                long minSettleMs,
                long idleTimeoutMs,
                long maxDurationMs
        ) {
            this(
                    endpointUrl,
                    model,
                    voice,
                    systemPrompt,
                    apiKey,
                    appId,
                    accessKey,
                    resourceId,
                    telemetryOrigin,
                    minSettleMs,
                    idleTimeoutMs,
                    maxDurationMs,
                    false,
                    ""
            );
        }

        Config(
                String endpointUrl,
                String model,
                String voice,
                String systemPrompt,
                String apiKey,
                String appId,
                String accessKey,
                String resourceId,
                String telemetryOrigin,
                long minSettleMs,
                long idleTimeoutMs,
                long maxDurationMs,
                boolean localInitiated
        ) {
            this(
                    endpointUrl,
                    model,
                    voice,
                    systemPrompt,
                    apiKey,
                    appId,
                    accessKey,
                    resourceId,
                    telemetryOrigin,
                    minSettleMs,
                    idleTimeoutMs,
                    maxDurationMs,
                    localInitiated,
                    ""
            );
        }

        Config(
                String endpointUrl,
                String model,
                String voice,
                String systemPrompt,
                String apiKey,
                String appId,
                String accessKey,
                String resourceId,
                String telemetryOrigin,
                long minSettleMs,
                long idleTimeoutMs,
                long maxDurationMs,
                boolean localInitiated,
                String localToolsJson
        ) {
            this.endpointUrl = endpointUrl;
            this.model = model;
            this.voice = voice;
            this.systemPrompt = systemPrompt == null ? "" : systemPrompt.trim();
            this.apiKey = apiKey;
            this.appId = appId;
            this.accessKey = accessKey;
            this.resourceId = resourceId;
            this.telemetryOrigin = telemetryOrigin;
            this.minSettleMs = clamp(minSettleMs, 0L, 5000L);
            this.idleTimeoutMs = clamp(idleTimeoutMs, 5_000L, 300_000L);
            this.maxDurationMs = clamp(maxDurationMs, 30_000L, 3_600_000L);
            this.localInitiated = localInitiated;
            this.localToolsJson = localToolsJson == null ? "" : localToolsJson.trim();
        }

        private static long clamp(long val, long lo, long hi) {
            if (val < lo) return lo;
            if (val > hi) return hi;
            return val;
        }

        static Config fromJson(Map<String, Object> body) {
            String ep = MiniJson.getString(body, "endpoint_url", "").trim();
            if (ep.isEmpty()) {
                ep = DEFAULT_ENDPOINT;
            }
            String model = MiniJson.getString(body, "model", "1.2.6.1").trim();
            String voice = MiniJson.getString(body, "voice", "zh_female_vv_jupiter_bigtts").trim();
            String systemPrompt = MiniJson.getString(body, "system_prompt", "").trim();
            String key = MiniJson.getString(body, "api_key", "").trim();
            if (key.isEmpty()) {
                throw new IllegalArgumentException("api_key is required");
            }
            String telemetry = MiniJson.getString(body, "telemetry_origin", "").trim();
            long settleMs = MiniJson.getLong(body, "min_settle_ms", DEFAULT_MIN_SETTLE_MS);
            long idleMs = MiniJson.getLong(body, "idle_timeout_ms", DEFAULT_IDLE_TIMEOUT_MS);
            long maxMs = MiniJson.getLong(body, "max_duration_ms", DEFAULT_MAX_DURATION_MS);
            boolean localInit = MiniJson.getBoolean(body, "local_initiated", false);
            Object toolsRaw = body.get("local_tools");
            String toolsJson = MiniJson.encodeLocalToolsField(toolsRaw);
            return new Config(
                    ep,
                    model,
                    voice,
                    systemPrompt,
                    key,
                    MiniJson.getString(body, "app_id", "").trim(),
                    MiniJson.getString(body, "access_key", "").trim(),
                    MiniJson.getString(body, "resource_id", "").trim(),
                    telemetry,
                    settleMs,
                    idleMs,
                    maxMs,
                    localInit,
                    toolsJson
            );
        }
    }

    private static final DoubaoSeeduplexNativeSession INSTANCE = new DoubaoSeeduplexNativeSession();

    static DoubaoSeeduplexNativeSession get() {
        return INSTANCE;
    }

    private static volatile OkHttpClient sharedHttpClient;
    private static String lastPrewarmHost = "";
    private static long lastPrewarmElapsedMs = 0L;

    private static OkHttpClient sharedHttpClient() {
        OkHttpClient existing = sharedHttpClient;
        if (existing != null) {
            return existing;
        }
        synchronized (DoubaoSeeduplexNativeSession.class) {
            if (sharedHttpClient == null) {
                sharedHttpClient = new OkHttpClient.Builder()
                        .pingInterval(20, TimeUnit.SECONDS)
                        .connectTimeout(15, TimeUnit.SECONDS)
                        .readTimeout(0, TimeUnit.MILLISECONDS)
                        .build();
            }
            return sharedHttpClient;
        }
    }

    private final OkHttpClient client = sharedHttpClient();

    /** Best-effort TCP/TLS prewarm so the first wake doesn't pay a cold handshake. */
    void prewarmEndpoint(String endpointUrl) {
        if (endpointUrl == null || endpointUrl.trim().isEmpty()) {
            return;
        }
        final String ep = endpointUrl.trim();
        if (!ep.toLowerCase(Locale.US).startsWith("wss://")) {
            return;
        }
        final String host;
        final int port;
        try {
            URL u = new URL(ep);
            host = u.getHost();
            port = u.getPort() > 0 ? u.getPort() : 443;
        } catch (Throwable t) {
            return;
        }
        if (host == null || host.isEmpty()) {
            return;
        }
        final long now = SystemClock.elapsedRealtime();
        synchronized (DoubaoSeeduplexNativeSession.class) {
            if (host.equals(lastPrewarmHost) && (now - lastPrewarmElapsedMs) < 120_000L) {
                return;
            }
            lastPrewarmHost = host;
            lastPrewarmElapsedMs = now;
        }
        Thread t = new Thread(() -> {
            try {
                String origin = "https://" + host + (port == 443 ? "" : ":" + port) + "/";
                Request request = new Request.Builder().url(origin).get().build();
                OkHttpClient warm = sharedHttpClient().newBuilder()
                        .callTimeout(5, TimeUnit.SECONDS)
                        .readTimeout(5, TimeUnit.SECONDS)
                        .build();
                try (Response response = warm.newCall(request).execute()) {
                    Log.i(TAG, "duplex prewarm connected http=" + response.code());
                }
            } catch (Throwable e) {
                Log.i(TAG, "duplex prewarm skipped err=" + e.getClass().getSimpleName());
            }
        }, "lx04-duplex-prewarm");
        t.setDaemon(true);
        t.start();
    }

    private final Object lifecycleLock = new Object();
    private final Object sessionSignalLock = new Object();
    private final Object downlinkQueueLock = new Object();
    private final Object textLock = new Object();

    private final ArrayDeque<byte[]> downlinkQueue = new ArrayDeque<>();
    private int downlinkQueuedBytes = 0;
    private boolean flushRequested = false;

    private volatile boolean active = false;
    private volatile boolean stopRequested = false;
    private volatile boolean wsReady = false;
    private volatile boolean wsClosedOrFailed = false;
    private volatile boolean inputMuted = false;
    private volatile boolean bargeInMuted = false;
    private volatile boolean modelResponsePending = false;
    private volatile boolean toolCallPending = false;
    private volatile boolean userSpeechSeen = false;

    private volatile int armedEpoch = 0;
    private volatile long currentSessionId = 0L;
    private volatile boolean currentSessionLocalInitiated = false;
    private volatile long lastStartElapsedMs = 0L;
    private volatile long lastActivityElapsedMs = 0L;
    private volatile long speakingHoldUntilElapsedMs = 0L;

    private volatile Thread sessionThread;
    private volatile WebSocket webSocket;
    private volatile ConversationOverlayHelper overlayHelper;
    private volatile Runnable onEndedCallback;

    private final AtomicLong micBytesSent = new AtomicLong();
    private final AtomicInteger micFramesSent = new AtomicInteger();
    private final AtomicLong audioBytesPlayed = new AtomicLong();
    private final AtomicInteger audioChunksPlayed = new AtomicInteger();

    private volatile String userText = "";
    private volatile String assistantText = "";
    private final StringBuilder userTextBuf = new StringBuilder();
    private final StringBuilder assistantTextBuf = new StringBuilder();
    private final StringBuilder toolArgsDeltaBuf = new StringBuilder();
    private volatile String pendingToolName = "";
    private volatile String pendingToolCallId = "";
    private volatile String currentLocalToolsJson = "";
    private String currentResponseId = "";
    private String bargeInResponseId = "";
    private volatile String lastError = "";
    private volatile String endReason = "";

    private volatile Context timelineContext;
    private volatile long sessionStartElapsedMs = 0L;
    private volatile long wsConnectStartElapsedMs = 0L;
    private volatile long wsOpenElapsedMs = 0L;
    private volatile long hardwareActiveElapsedMs = 0L;
    private final AtomicBoolean firstPcmReadLogged = new AtomicBoolean(false);
    private final AtomicBoolean firstUplinkLogged = new AtomicBoolean(false);
    private final AtomicBoolean userSpeechSeenLogged = new AtomicBoolean(false);
    private final AtomicBoolean firstAsrDeltaLogged = new AtomicBoolean(false);
    private final AtomicBoolean firstModelTextDeltaLogged = new AtomicBoolean(false);
    private final AtomicBoolean sessionFirstDownlinkRxLogged = new AtomicBoolean(false);
    private final AtomicBoolean sessionFirstDownlinkPlayLogged = new AtomicBoolean(false);
    private final AtomicInteger downlinkResponseSeq = new AtomicInteger(0);
    private volatile String lastDownlinkRxRespId = null;
    private final AtomicInteger asrDeltaSeq = new AtomicInteger(0);
    private final AtomicInteger modelTextDeltaSeq = new AtomicInteger(0);
    private final AtomicInteger downlinkRxPackets = new AtomicInteger(0);
    private final AtomicLong downlinkRxBytes = new AtomicLong(0L);
    private final AtomicInteger respDownlinkRxPackets = new AtomicInteger(0);
    private final AtomicLong respDownlinkRxBytes = new AtomicLong(0L);
    private volatile long lastDownlinkRxLogElapsedMs = 0L;
    private final AtomicInteger bargeInDroppedPackets = new AtomicInteger(0);
    private final AtomicInteger telemetryFailCount = new AtomicInteger(0);
    private final Object telemetryEventsLock = new Object();
    private final org.json.JSONArray pendingTelemetryEvents = new org.json.JSONArray();

    private DoubaoSeeduplexNativeSession() {
    }

    long getCurrentSessionId() {
        return currentSessionId;
    }

    private void logTl(int epoch, long sessionId, String event, String details) {
        long startMs = sessionStartElapsedMs;
        String extra = details == null ? "" : details;
        if (startMs > 0L) {
            long sinceStart = Math.max(0L, SystemClock.elapsedRealtime() - startMs);
            extra = extra.isEmpty()
                    ? ("sinceStartMs=" + sinceStart)
                    : ("sinceStartMs=" + sinceStart + " " + extra);
        }
        DuplexTimelineLogger.log(timelineContext, epoch, sessionId, event, extra);
    }

    boolean isActive() {
        synchronized (lifecycleLock) {
            return active || (sessionThread != null && sessionThread.isAlive());
        }
    }

    boolean start(Context context, Config config, int epoch, ConversationOverlayHelper overlay) {
        return start(context, config, epoch, overlay, null);
    }

    boolean start(
            Context context,
            Config config,
            int epoch,
            ConversationOverlayHelper overlay,
            Runnable onEnded
    ) {
        if (context == null || config == null) {
            return false;
        }
        final Context appCtx = context.getApplicationContext() != null
                ? context.getApplicationContext()
                : context;
        final int targetEpoch = epoch > 0 ? epoch : 1;
        final long sessionId;
        final Thread worker;
        synchronized (lifecycleLock) {
            final boolean busy = active || (sessionThread != null && sessionThread.isAlive());
            if (busy) {
                long activeSinceStart = sessionStartElapsedMs > 0L
                        ? Math.max(0L, SystemClock.elapsedRealtime() - sessionStartElapsedMs)
                        : -1L;
                if (epoch <= 0 || targetEpoch == armedEpoch) {
                    Log.i(TAG, "duplex single-flight already active epoch=" + armedEpoch);
                    DuplexTimelineLogger.log(
                            appCtx,
                            targetEpoch,
                            currentSessionId,
                            "duplex_start_ignored",
                            "sinceStartMs=" + activeSinceStart
                                    + " reason=already_active_same_epoch armedEpoch=" + armedEpoch
                    );
                    return true;
                }
                Log.i(TAG, "duplex single-flight ignore start while active epoch="
                        + targetEpoch + " armed=" + armedEpoch);
                DuplexTimelineLogger.log(
                        appCtx,
                        targetEpoch,
                        currentSessionId,
                        "duplex_start_ignored",
                        "sinceStartMs=" + activeSinceStart
                                + " reason=active_other_epoch armedEpoch=" + armedEpoch
                );
                return false;
            }
            final long now = SystemClock.elapsedRealtime();
            if (lastStartElapsedMs > 0L && (now - lastStartElapsedMs) < START_DEBOUNCE_MS) {
                Log.i(TAG, "duplex debounce ignore start epoch=" + targetEpoch
                        + " deltaMs=" + (now - lastStartElapsedMs));
                DuplexTimelineLogger.log(
                        appCtx,
                        targetEpoch,
                        currentSessionId,
                        "duplex_start_ignored",
                        "reason=debounce deltaMs=" + (now - lastStartElapsedMs)
                );
                return false;
            }
            sessionId = ++currentSessionId;
            timelineContext = appCtx;
            DuplexTimelineLogger.init(appCtx);
            armedEpoch = targetEpoch;
            currentSessionLocalInitiated = config.localInitiated;
            currentLocalToolsJson = config.localToolsJson;
            active = true;
            stopRequested = false;
            wsReady = false;
            wsClosedOrFailed = false;
            inputMuted = false;
            bargeInMuted = false;
            modelResponsePending = false;
            toolCallPending = false;
            pendingToolName = "";
            pendingToolCallId = "";
            userSpeechSeen = false;
            sessionStartElapsedMs = now;
            wsConnectStartElapsedMs = 0L;
            wsOpenElapsedMs = 0L;
            hardwareActiveElapsedMs = 0L;
            firstPcmReadLogged.set(false);
            firstUplinkLogged.set(false);
            userSpeechSeenLogged.set(false);
            firstAsrDeltaLogged.set(false);
            firstModelTextDeltaLogged.set(false);
            sessionFirstDownlinkRxLogged.set(false);
            sessionFirstDownlinkPlayLogged.set(false);
            downlinkResponseSeq.set(0);
            lastDownlinkRxRespId = null;
            asrDeltaSeq.set(0);
            modelTextDeltaSeq.set(0);
            downlinkRxPackets.set(0);
            downlinkRxBytes.set(0L);
            respDownlinkRxPackets.set(0);
            respDownlinkRxBytes.set(0L);
            lastDownlinkRxLogElapsedMs = 0L;
            bargeInDroppedPackets.set(0);
            telemetryFailCount.set(0);
            lastStartElapsedMs = now;
            lastActivityElapsedMs = now;
            speakingHoldUntilElapsedMs = 0L;
            micBytesSent.set(0L);
            micFramesSent.set(0);
            audioBytesPlayed.set(0L);
            audioChunksPlayed.set(0);
            synchronized (textLock) {
                userTextBuf.setLength(0);
                assistantTextBuf.setLength(0);
                toolArgsDeltaBuf.setLength(0);
                currentResponseId = "";
                bargeInResponseId = "";
            }
            userText = "";
            assistantText = "";
            lastError = "";
            endReason = "";
            synchronized (downlinkQueueLock) {
                downlinkQueue.clear();
                downlinkQueuedBytes = 0;
                flushRequested = false;
            }
            overlayHelper = overlay;
            onEndedCallback = onEnded;
            worker = new Thread(
                    () -> runSession(appCtx, config, targetEpoch, sessionId),
                    "lx04-duplex-session-" + sessionId
            );
            worker.setDaemon(true);
            sessionThread = worker;
        }
        worker.start();
        final String sanitizedEp = sanitizeEndpoint(config.endpointUrl);
        Log.i(TAG, "duplex start epoch=" + targetEpoch
                + " sid=" + sessionId
                + " settleMs=" + config.minSettleMs
                + " promptLen=" + config.systemPrompt.length()
                + " endpoint=" + sanitizedEp);
        final String tlPath = DuplexTimelineLogger.getResolvedPath();
        logTl(
                targetEpoch,
                sessionId,
                "duplex_start",
                "promptLen=" + config.systemPrompt.length()
                        + " hasSystemPrompt=" + (!config.systemPrompt.isEmpty())
                        + " localInitiated=" + config.localInitiated
                        + " settleMs=" + config.minSettleMs
                        + " idleMs=" + config.idleTimeoutMs
                        + " maxMs=" + config.maxDurationMs
                        + " model=" + DuplexTimelineLogger.sanitizeToken(config.model)
                        + " voice=" + DuplexTimelineLogger.sanitizeToken(config.voice)
                        + " endpoint=" + sanitizedEp
                        + (tlPath.isEmpty() ? "" : (" logFile=" + tlPath))
        );
        return true;
    }

    void stop(int epoch) {
        final Thread toJoin;
        final int effectiveEpoch;
        final long effectiveSid;
        final String stopReason;
        synchronized (lifecycleLock) {
            effectiveSid = currentSessionId;
            if (active && epoch > 0 && epoch != armedEpoch) {
                Log.i(TAG, "duplex ignore stop epoch=" + epoch + " armed=" + armedEpoch);
                logTl(epoch, effectiveSid, "stop_ignored", "armedEpoch=" + armedEpoch);
                return;
            }
            effectiveEpoch = epoch > 0 ? epoch : armedEpoch;
            if (!active && (sessionThread == null || !sessionThread.isAlive())) {
                return;
            }
            if (endReason.isEmpty()) {
                endReason = "external_stop";
            }
            stopReason = endReason;
            stopRequested = true;
            lastStartElapsedMs = 0L; // Explicit stop allows immediate deliberate redial.
            toJoin = sessionThread;
        }
        logTl(effectiveEpoch, effectiveSid, "stop_requested",
                "source=external reason=" + DuplexTimelineLogger.sanitizeToken(stopReason));
        signalAllWaiters();
        if (toJoin != null && toJoin != Thread.currentThread()) {
            toJoin.interrupt();
            try {
                toJoin.join(1800L);
            } catch (InterruptedException ie) {
                Thread.currentThread().interrupt();
            }
        }
        Log.i(TAG, "duplex stop completed epoch=" + effectiveEpoch);
        logTl(effectiveEpoch, effectiveSid, "stop_completed",
                "reason=" + DuplexTimelineLogger.sanitizeToken(endReason.isEmpty() ? stopReason : endReason));
    }

    void setInputMuted(boolean muted) {
        inputMuted = muted;
        WebSocket ws = webSocket;
        boolean sent = false;
        if (!wsReady || ws == null) {
            logTl(armedEpoch, currentSessionId, "input_mute_changed",
                    "muted=" + muted + " wsReady=" + wsReady + " wsSent=false");
            return;
        }
        try {
            JSONObject payload = new JSONObject();
            payload.put("type", muted ? "input_audio_mute.commit" : "input_audio_unmute.commit");
            sent = ws.send(payload.toString());
        } catch (Throwable ignored) {
        }
        logTl(armedEpoch, currentSessionId, "input_mute_changed",
                "muted=" + muted + " wsReady=true wsSent=" + sent);
    }

    void interruptResponse() {
        WebSocket ws = webSocket;
        boolean sent = false;
        boolean wasSpeaking = isSpeakingNow();
        boolean wasPending = modelResponsePending;
        if (wsReady && ws != null) {
            try {
                JSONObject payload = new JSONObject();
                payload.put("type", "response.cancel");
                sent = ws.send(payload.toString());
            } catch (Throwable ignored) {
            }
        }
        String targetRespId;
        synchronized (textLock) {
            bargeInResponseId = currentResponseId;
            targetRespId = currentResponseId;
        }
        bargeInMuted = true;
        modelResponsePending = false;
        logTl(armedEpoch, currentSessionId, "interrupt",
                "source=client wsSent=" + sent
                        + " respId=" + DuplexTimelineLogger.sanitizeToken(targetRespId)
                        + " wasSpeaking=" + wasSpeaking
                        + " wasModelPending=" + wasPending);
        requestDownlinkFlush();
    }

    private void requestStopFromSession(long sessionId, String reason) {
        final int sessionEpoch;
        synchronized (lifecycleLock) {
            if (sessionId != currentSessionId) {
                return;
            }
            sessionEpoch = armedEpoch;
            if (endReason.isEmpty() && reason != null && !reason.isEmpty()) {
                endReason = reason;
            }
            stopRequested = true;
        }
        logTl(sessionEpoch, sessionId, "stop_requested",
                "source=internal reason=" + DuplexTimelineLogger.sanitizeToken(reason));
        signalAllWaiters();
    }

    private void signalAllWaiters() {
        synchronized (sessionSignalLock) {
            sessionSignalLock.notifyAll();
        }
        synchronized (downlinkQueueLock) {
            downlinkQueueLock.notifyAll();
        }
    }

    private void runSession(
            final Context appContext,
            final Config config,
            final int epoch,
            final long sessionId
    ) {
        AudioManager audioManager = null;
        AudioFocusRequest focusRequest = null;
        AudioManager.OnAudioFocusChangeListener focusListener = null;
        boolean focusGranted = false;
        boolean callModeEntered = false;
        int savedMode = AudioManager.MODE_NORMAL;
        boolean savedSpeakerphone = false;

        AudioRecord recorder = null;
        AcousticEchoCanceler aec = null;
        AudioTrack playerTrack = null;

        Thread uplinkThread = null;
        Thread downlinkThread = null;
        Thread telemetryThread = null;
        WebSocket openedWs = null;

        try {
            audioManager = (AudioManager) appContext.getSystemService(Context.AUDIO_SERVICE);
            if (audioManager == null) {
                lastError = "audio_manager_null";
                endReason = "audio_manager_null";
                Log.e(TAG, "duplex abort: AudioManager unavailable");
                logTl(epoch, sessionId, "abort", "reason=audio_manager_null");
                return;
            }

            // Step 1 (Nabu lq0.java): Exclusive transient VOICE_COMMUNICATION AudioFocus BEFORE WS / mode switch.
            focusListener = focusChange -> {
                if (focusChange == AudioManager.AUDIOFOCUS_LOSS) {
                    Log.w(TAG, "duplex AUDIOFOCUS_LOSS -> stopping session epoch=" + epoch);
                    logTl(epoch, sessionId, "audio_focus_loss", "focusChange=" + focusChange);
                    lastError = "audiofocus_loss";
                    requestStopFromSession(sessionId, "audiofocus_loss");
                } else {
                    logTl(epoch, sessionId, "audio_focus_change", "focusChange=" + focusChange);
                }
            };
            final long focusStartElapsed = SystemClock.elapsedRealtime();
            int focusResult;
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                AudioAttributes attrs = new AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                        .build();
                focusRequest = new AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE)
                        .setAudioAttributes(attrs)
                        .setOnAudioFocusChangeListener(focusListener)
                        .build();
                focusResult = audioManager.requestAudioFocus(focusRequest);
            } else {
                @SuppressWarnings("deprecation")
                int legacyRes = audioManager.requestAudioFocus(
                        focusListener,
                        AudioManager.STREAM_VOICE_CALL,
                        AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE
                );
                focusResult = legacyRes;
            }
            final long focusCostMs = Math.max(0L, SystemClock.elapsedRealtime() - focusStartElapsed);
            if (focusResult != AudioManager.AUDIOFOCUS_REQUEST_GRANTED) {
                lastError = "audiofocus_denied";
                endReason = "audiofocus_denied";
                Log.w(TAG, "duplex abort: audio focus denied result=" + focusResult + " epoch=" + epoch);
                logTl(epoch, sessionId, "audio_focus_denied",
                        "result=" + focusResult + " costMs=" + focusCostMs);
                return;
            }
            focusGranted = true;
            Log.i(TAG, "duplex audio focus granted epoch=" + epoch);
            logTl(epoch, sessionId, "audio_focus_granted",
                    "result=" + focusResult + " costMs=" + focusCostMs);

            if (stopRequested) {
                return;
            }

            // Step 2: Bring PhoneBox orb/pet to front once (no opaque overlay, no 1.8s polling).
            ConversationOverlayHelper overlay = overlayHelper;
            if (overlay != null) {
                overlay.showRealtimeCallShield();
            }

            // Step 3: Start telemetry loop & connect Doubao WS while still in MODE_NORMAL.
            final String telemetryOrigin = config.telemetryOrigin;
            if (telemetryOrigin != null && !telemetryOrigin.isEmpty()) {
                telemetryThread = new Thread(
                        () -> telemetryLoop(telemetryOrigin, epoch, sessionId),
                        "lx04-duplex-telemetry-" + sessionId
                );
                telemetryThread.setDaemon(true);
                telemetryThread.start();
            }

            final long connectStartElapsed = SystemClock.elapsedRealtime();
            wsConnectStartElapsedMs = connectStartElapsed;
            logTl(epoch, sessionId, "ws_connect_start",
                    "endpoint=" + sanitizeEndpoint(config.endpointUrl));
            openedWs = connectWebSocket(config, sessionId);

            // Wait for session.created (up to 20s, matching Nabu el.java).
            final long readyDeadline = connectStartElapsed + WS_READY_TIMEOUT_MS;
            synchronized (sessionSignalLock) {
                while (!wsReady && !wsClosedOrFailed && !stopRequested) {
                    long remain = readyDeadline - SystemClock.elapsedRealtime();
                    if (remain <= 0L) {
                        break;
                    }
                    try {
                        sessionSignalLock.wait(Math.min(remain, 250L));
                    } catch (InterruptedException ie) {
                        break;
                    }
                }
            }
            if (!wsReady || wsClosedOrFailed || stopRequested) {
                if (!wsReady && lastError.isEmpty() && !stopRequested) {
                    lastError = "ws_ready_timeout";
                }
                if (endReason.isEmpty()) {
                    endReason = stopRequested ? "stopped_before_ready" : (lastError.isEmpty() ? "ws_not_ready" : lastError);
                }
                Log.w(TAG, "duplex exit before audio route ready=" + wsReady
                        + " reason=" + endReason + " epoch=" + epoch);
                logTl(epoch, sessionId, "ws_ready_exit",
                        "wsReady=" + wsReady
                                + " wsClosed=" + wsClosedOrFailed
                                + " stopReq=" + stopRequested
                                + " reason=" + DuplexTimelineLogger.sanitizeToken(endReason)
                                + " waitMs=" + Math.max(0L, SystemClock.elapsedRealtime() - connectStartElapsed));
                return;
            }

            // Enforce quiet settle floor while still in MODE_NORMAL (overlapped with WS handshake).
            final long settleStartElapsed = SystemClock.elapsedRealtime();
            if (config.minSettleMs > 0L) {
                final long settleDeadline = connectStartElapsed + config.minSettleMs;
                synchronized (sessionSignalLock) {
                    while (!wsClosedOrFailed && !stopRequested) {
                        long remain = settleDeadline - SystemClock.elapsedRealtime();
                        if (remain <= 0L) {
                            break;
                        }
                        try {
                            sessionSignalLock.wait(Math.min(remain, 100L));
                        } catch (InterruptedException ie) {
                            break;
                        }
                    }
                }
                if (wsClosedOrFailed || stopRequested) {
                    logTl(epoch, sessionId, "settle_aborted",
                            "wsClosed=" + wsClosedOrFailed
                                    + " stopReq=" + stopRequested
                                    + " waitedMs=" + Math.max(0L, SystemClock.elapsedRealtime() - settleStartElapsed));
                    return;
                }
            }
            final long settleDoneElapsed = SystemClock.elapsedRealtime();
            logTl(epoch, sessionId, "settle_done",
                    "settleMs=" + config.minSettleMs
                            + " waitedMs=" + Math.max(0L, settleDoneElapsed - settleStartElapsed)
                            + " sinceConnectMs=" + Math.max(0L, settleDoneElapsed - connectStartElapsed));

            // Step 4 (Nabu el.java atomic order):
            // save route -> setMode(3) -> setSpeakerphoneOn -> AudioRecord(7) -> AEC -> AudioTrack(0, 24k).play() -> startRecording()
            final long modeStartElapsed = SystemClock.elapsedRealtime();
            savedMode = audioManager.getMode();
            savedSpeakerphone = audioManager.isSpeakerphoneOn();
            audioManager.setMode(AudioManager.MODE_IN_COMMUNICATION);
            callModeEntered = true;

            boolean wiredHeadset = false;
            boolean btSco = false;
            boolean useSpeakerphone = false;
            try {
                wiredHeadset = audioManager.isWiredHeadsetOn();
                btSco = audioManager.isBluetoothScoOn();
                useSpeakerphone = !wiredHeadset && !btSco;
            } catch (Throwable t) {
                Log.w(TAG, "duplex route headset check failed", t);
            }
            try {
                audioManager.setSpeakerphoneOn(useSpeakerphone);
            } catch (Throwable t) {
                Log.w(TAG, "duplex setSpeakerphoneOn failed", t);
            }
            final long routeEnteredElapsed = SystemClock.elapsedRealtime();
            Log.i(TAG, "duplex call route entered savedMode=" + savedMode
                    + " speakerphone=" + useSpeakerphone + " epoch=" + epoch);
            logTl(epoch, sessionId, "call_route_entered",
                    "savedMode=" + savedMode
                            + " newMode=" + AudioManager.MODE_IN_COMMUNICATION
                            + " speakerphone=" + useSpeakerphone
                            + " wiredHeadset=" + wiredHeadset
                            + " btSco=" + btSco
                            + " costMs=" + Math.max(0L, routeEnteredElapsed - modeStartElapsed));

            // Open VOICE_COMMUNICATION (7) 16kHz mono PCM16 AudioRecord.
            final long recInitStartElapsed = SystemClock.elapsedRealtime();
            int minRecBuf = AudioRecord.getMinBufferSize(
                    INPUT_RATE,
                    AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT
            );
            if (minRecBuf <= 0) {
                minRecBuf = 3200;
            }
            int recBufBytes = Math.max(3200, minRecBuf);
            recorder = new AudioRecord(
                    MediaRecorder.AudioSource.VOICE_COMMUNICATION,
                    INPUT_RATE,
                    AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT,
                    recBufBytes
            );
            if (recorder.getState() != AudioRecord.STATE_INITIALIZED) {
                lastError = "audiorecord_init_failed";
                endReason = "audiorecord_init_failed";
                Log.e(TAG, "duplex AudioRecord init failed state=" + recorder.getState());
                logTl(epoch, sessionId, "audiorecord_fail",
                        "stage=init state=" + recorder.getState() + " recBufBytes=" + recBufBytes);
                return;
            }

            // Attach platform AEC before startRecording.
            boolean aecEnabled = false;
            int recAudioSessionId = recorder.getAudioSessionId();
            if (AcousticEchoCanceler.isAvailable()) {
                try {
                    aec = AcousticEchoCanceler.create(recAudioSessionId);
                    if (aec != null) {
                        aec.setEnabled(true);
                        aecEnabled = true;
                        Log.i(TAG, "duplex AEC enabled session=" + recAudioSessionId);
                    }
                } catch (Throwable t) {
                    Log.w(TAG, "duplex AEC attach failed", t);
                }
            }
            final long recReadyElapsed = SystemClock.elapsedRealtime();
            logTl(epoch, sessionId, "audiorecord_ready",
                    "minRecBuf=" + minRecBuf
                            + " recBufBytes=" + recBufBytes
                            + " audioSessionId=" + recAudioSessionId
                            + " aecEnabled=" + aecEnabled
                            + " costMs=" + Math.max(0L, recReadyElapsed - recInitStartElapsed));

            // Pre-create & play 24kHz STREAM_VOICE_CALL AudioTrack BEFORE starting capture/downlink.
            final long trackInitStartElapsed = SystemClock.elapsedRealtime();
            int minTrackBuf = AudioTrack.getMinBufferSize(
                    OUTPUT_RATE,
                    AudioFormat.CHANNEL_OUT_MONO,
                    AudioFormat.ENCODING_PCM_16BIT
            );
            if (minTrackBuf <= 0) {
                minTrackBuf = 4800;
            }
            int trackBufBytes = Math.max(4800, minTrackBuf);
            playerTrack = new AudioTrack(
                    AudioManager.STREAM_VOICE_CALL,
                    OUTPUT_RATE,
                    AudioFormat.CHANNEL_OUT_MONO,
                    AudioFormat.ENCODING_PCM_16BIT,
                    trackBufBytes,
                    AudioTrack.MODE_STREAM
            );
            if (playerTrack.getState() != AudioTrack.STATE_INITIALIZED) {
                lastError = "audiotrack_init_failed";
                endReason = "audiotrack_init_failed";
                Log.e(TAG, "duplex AudioTrack init failed state=" + playerTrack.getState());
                logTl(epoch, sessionId, "audiotrack_fail",
                        "stage=init state=" + playerTrack.getState() + " trackBufBytes=" + trackBufBytes);
                return;
            }
            try {
                playerTrack.play();
            } catch (Throwable t) {
                logTl(epoch, sessionId, "audiotrack_fail",
                        "stage=play errClass=" + t.getClass().getSimpleName()
                                + " errMsg=" + DuplexTimelineLogger.safeErrorMessage(t, MAX_LOG_TEXT_CHARS));
                throw t;
            }
            final long trackPlayElapsed = SystemClock.elapsedRealtime();
            logTl(epoch, sessionId, "audiotrack_play",
                    "minTrackBuf=" + minTrackBuf
                            + " trackBufBytes=" + trackBufBytes
                            + " playState=" + playerTrack.getPlayState()
                            + " costMs=" + Math.max(0L, trackPlayElapsed - trackInitStartElapsed));

            try {
                recorder.startRecording();
            } catch (Throwable t) {
                logTl(epoch, sessionId, "audiorecord_fail",
                        "stage=start errClass=" + t.getClass().getSimpleName()
                                + " errMsg=" + DuplexTimelineLogger.safeErrorMessage(t, MAX_LOG_TEXT_CHARS));
                throw t;
            }
            if (recorder.getRecordingState() != AudioRecord.RECORDSTATE_RECORDING) {
                lastError = "audiorecord_start_failed";
                endReason = "audiorecord_start_failed";
                Log.e(TAG, "duplex AudioRecord startRecording failed state=" + recorder.getRecordingState());
                logTl(epoch, sessionId, "audiorecord_fail",
                        "stage=start state=" + recorder.getRecordingState());
                return;
            }
            final long hwActiveElapsed = SystemClock.elapsedRealtime();
            hardwareActiveElapsedMs = hwActiveElapsed;
            final float initialDownlinkGain = computeSafeDownlinkGain(audioManager);
            Log.i(TAG, "duplex hardware active (rec+aec+24k_track) epoch=" + epoch
                    + " downlinkGain=" + String.format(Locale.US, "%.2f", initialDownlinkGain));
            logTl(epoch, sessionId, "audiorecord_start",
                    "recStartCostMs=" + Math.max(0L, hwActiveElapsed - trackPlayElapsed));
            logTl(epoch, sessionId, "hardware_active",
                    "downlinkGain=" + String.format(Locale.US, "%.2f", initialDownlinkGain)
                            + " aecEnabled=" + aecEnabled
                            + " routeToActiveMs=" + Math.max(0L, hwActiveElapsed - modeStartElapsed));

            // Step 5: Launch dedicated downlink & uplink workers (zero cross-thread track access).
            final long sessionReadyElapsed = SystemClock.elapsedRealtime();
            lastActivityElapsedMs = sessionReadyElapsed;

            final AudioTrack trackRef = playerTrack;
            final AudioManager amRef = audioManager;
            downlinkThread = new Thread(
                    () -> runDownlinkLoop(trackRef, amRef, sessionId),
                    "lx04-duplex-downlink-" + sessionId
            );
            downlinkThread.setDaemon(true);
            downlinkThread.start();

            final AudioRecord recRef = recorder;
            uplinkThread = new Thread(
                    () -> runUplinkLoop(recRef, sessionId),
                    "lx04-duplex-uplink-" + sessionId
            );
            uplinkThread.setDaemon(true);
            uplinkThread.start();

            // Step 6: Session monitor loop (idle timeout 45s, max duration 900s, WS close/failure).
            synchronized (sessionSignalLock) {
                while (!stopRequested && !wsClosedOrFailed) {
                    long now = SystemClock.elapsedRealtime();
                    if ((now - sessionReadyElapsed) >= config.maxDurationMs) {
                        endReason = "max_duration";
                        Log.i(TAG, "duplex max duration reached epoch=" + epoch);
                        logTl(epoch, sessionId, "monitor_stop", "reason=max_duration");
                        break;
                    }
                    if (!isSpeakingNow()
                            && !modelResponsePending
                            && !toolCallPending
                            && (now - lastActivityElapsedMs) >= config.idleTimeoutMs) {
                        endReason = "idle_timeout";
                        Log.i(TAG, "duplex idle timeout reached epoch=" + epoch);
                        logTl(epoch, sessionId, "monitor_stop", "reason=idle_timeout");
                        break;
                    }
                    try {
                        sessionSignalLock.wait(250L);
                    } catch (InterruptedException ie) {
                        break;
                    }
                }
            }
        } catch (Throwable t) {
            if (lastError.isEmpty()) {
                lastError = "session_exception";
            }
            if (endReason.isEmpty()) {
                endReason = "session_exception";
            }
            Log.e(TAG, "duplex session error epoch=" + epoch, t);
            logTl(epoch, sessionId, "session_exception",
                    "errClass=" + t.getClass().getSimpleName()
                            + " errMsg=" + DuplexTimelineLogger.safeErrorMessage(t, MAX_LOG_TEXT_CHARS));
        } finally {
            // Step 7 (Nabu el.java strict reverse-order symmetric teardown):
            // stop workers -> join -> rec.stop/release -> aec.release -> track.pause/flush/release ->
            // restore speakerphone & mode -> close WS -> hide UI guard -> final telemetry -> abandon focus.
            stopRequested = true;
            wsReady = false;
            active = false;
            signalAllWaiters();

            joinQuietly(uplinkThread, 1500L);
            joinQuietly(downlinkThread, 1500L);

            if (recorder != null) {
                boolean wasRecording = false;
                try {
                    if (recorder.getRecordingState() == AudioRecord.RECORDSTATE_RECORDING) {
                        wasRecording = true;
                        recorder.stop();
                    }
                } catch (Throwable t) {
                    logTl(epoch, sessionId, "audiorecord_fail",
                            "stage=stop errClass=" + t.getClass().getSimpleName());
                }
                try {
                    recorder.release();
                } catch (Throwable t) {
                    logTl(epoch, sessionId, "audiorecord_fail",
                            "stage=release errClass=" + t.getClass().getSimpleName());
                }
                logTl(epoch, sessionId, "audiorecord_stop",
                        "wasRecording=" + wasRecording
                                + " micFrames=" + micFramesSent.get()
                                + " micBytes=" + micBytesSent.get());
            }

            if (aec != null) {
                try {
                    aec.release();
                } catch (Throwable ignored) {
                }
            }

            if (playerTrack != null) {
                boolean wasPlaying = false;
                try {
                    if (playerTrack.getPlayState() == AudioTrack.PLAYSTATE_PLAYING) {
                        wasPlaying = true;
                        playerTrack.pause();
                    }
                } catch (Throwable t) {
                    logTl(epoch, sessionId, "audiotrack_fail",
                            "stage=stop errClass=" + t.getClass().getSimpleName());
                }
                try {
                    playerTrack.flush();
                } catch (Throwable t) {
                    logTl(epoch, sessionId, "audiotrack_fail",
                            "stage=flush errClass=" + t.getClass().getSimpleName());
                }
                try {
                    playerTrack.release();
                } catch (Throwable t) {
                    logTl(epoch, sessionId, "audiotrack_fail",
                            "stage=release errClass=" + t.getClass().getSimpleName());
                }
                logTl(epoch, sessionId, "audiotrack_stop",
                        "wasPlaying=" + wasPlaying
                                + " audioChunks=" + audioChunksPlayed.get()
                                + " audioBytes=" + audioBytesPlayed.get());
            }

            if (callModeEntered && audioManager != null) {
                boolean restoreOk = true;
                try {
                    audioManager.setSpeakerphoneOn(savedSpeakerphone);
                } catch (Throwable t) {
                    restoreOk = false;
                    Log.w(TAG, "duplex restore speakerphone failed", t);
                }
                try {
                    audioManager.setMode(savedMode);
                } catch (Throwable t) {
                    restoreOk = false;
                    Log.e(TAG, "duplex restore audio mode failed savedMode=" + savedMode, t);
                }
                Log.i(TAG, "duplex call route restored mode=" + savedMode
                        + " speakerphone=" + savedSpeakerphone + " epoch=" + epoch);
                logTl(epoch, sessionId, "call_route_restored",
                        "savedMode=" + savedMode
                                + " speakerphone=" + savedSpeakerphone
                                + " ok=" + restoreOk);
            }

            WebSocket wsToClose;
            synchronized (lifecycleLock) {
                wsToClose = webSocket != null ? webSocket : openedWs;
                webSocket = null;
            }
            if (wsToClose != null) {
                try {
                    JSONObject closeMsg = new JSONObject();
                    closeMsg.put("type", "session.close");
                    wsToClose.send(closeMsg.toString());
                } catch (Throwable ignored) {
                }
                try {
                    wsToClose.close(1000, "stop");
                } catch (Throwable ignored) {
                }
            }

            ConversationOverlayHelper overlay = overlayHelper;
            if (overlay != null) {
                overlay.hideRealtimeCallShield();
            }

            if (telemetryThread != null) {
                telemetryThread.interrupt();
                joinQuietly(telemetryThread, 500L);
            }
            final String telemetryOrigin = config.telemetryOrigin;
            if (telemetryOrigin != null && !telemetryOrigin.isEmpty()) {
                postTelemetry(telemetryOrigin, epoch, true);
            }

            if (focusGranted && audioManager != null) {
                try {
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && focusRequest != null) {
                        audioManager.abandonAudioFocusRequest(focusRequest);
                    } else if (focusListener != null) {
                        @SuppressWarnings("deprecation")
                        int ignored = audioManager.abandonAudioFocus(focusListener);
                    }
                    Log.i(TAG, "duplex audio focus abandoned epoch=" + epoch);
                    logTl(epoch, sessionId, "audio_focus_abandoned", "ok=true");
                } catch (Throwable t) {
                    Log.w(TAG, "duplex abandon audio focus failed", t);
                    logTl(epoch, sessionId, "audio_focus_abandoned",
                            "ok=false errClass=" + t.getClass().getSimpleName());
                }
            }

            final Runnable cb;
            synchronized (lifecycleLock) {
                if (sessionId == currentSessionId) {
                    sessionThread = null;
                    overlayHelper = null;
                    cb = onEndedCallback;
                    onEndedCallback = null;
                } else {
                    cb = null;
                }
            }
            if (cb != null) {
                try {
                    cb.run();
                } catch (Throwable ignored) {
                }
            }
            Log.i(TAG, "duplex session cleaned up epoch=" + epoch
                    + " sid=" + sessionId + " reason=" + endReason);
            final long cleanupElapsed = SystemClock.elapsedRealtime();
            final long durMs = sessionStartElapsedMs > 0L
                    ? Math.max(0L, cleanupElapsed - sessionStartElapsedMs)
                    : 0L;
            logTl(epoch, sessionId, "cleanup_done",
                    "reason=" + DuplexTimelineLogger.sanitizeToken(endReason.isEmpty() ? "normal" : endReason)
                            + " lastError=" + DuplexTimelineLogger.sanitizeToken(lastError)
                            + " durationMs=" + durMs
                            + " micFrames=" + micFramesSent.get()
                            + " micBytes=" + micBytesSent.get()
                            + " downlinkRxPkts=" + downlinkRxPackets.get()
                            + " downlinkRxBytes=" + downlinkRxBytes.get()
                            + " audioChunks=" + audioChunksPlayed.get()
                            + " audioBytes=" + audioBytesPlayed.get()
                            + " userSpeechSeen=" + userSpeechSeen);
        }
    }

    private void runUplinkLoop(final AudioRecord recorder, final long sessionId) {
        final int sessionEpoch = armedEpoch;
        final byte[] frame = new byte[INPUT_FRAME_BYTES];
        int offset = 0;
        int winFrames = 0;
        long winBytes = 0L;
        int winMaxPeak = 0;
        int winSpeechFrames = 0;
        int winMutedFrames = 0;
        int winBpDropped = 0;
        int winZeroReads = 0;
        int winSendFail = 0;
        int totalSendFail = 0;
        long lastStatsElapsedMs = SystemClock.elapsedRealtime();
        try {
            while (!stopRequested && !wsClosedOrFailed && sessionId == currentSessionId) {
                int n;
                try {
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                        n = recorder.read(frame, offset, INPUT_FRAME_BYTES - offset, AudioRecord.READ_NON_BLOCKING);
                    } else {
                        n = recorder.read(frame, offset, INPUT_FRAME_BYTES - offset);
                    }
                } catch (Throwable t) {
                    Log.w(TAG, "duplex uplink read error", t);
                    logTl(sessionEpoch, sessionId, "audiorecord_fail",
                            "stage=read errClass=" + t.getClass().getSimpleName()
                                    + " errMsg=" + DuplexTimelineLogger.safeErrorMessage(t, MAX_LOG_TEXT_CHARS));
                    lastError = "uplink_read_error";
                    requestStopFromSession(sessionId, "uplink_read_error");
                    return;
                }
                if (n < 0) {
                    Log.w(TAG, "duplex uplink AudioRecord error code=" + n);
                    logTl(sessionEpoch, sessionId, "audiorecord_fail",
                            "stage=read code=" + n + " micFrames=" + micFramesSent.get());
                    lastError = "uplink_read_" + n;
                    requestStopFromSession(sessionId, "uplink_read_error");
                    return;
                }
                if (n == 0) {
                    winZeroReads++;
                    long nowZero = SystemClock.elapsedRealtime();
                    if ((nowZero - lastStatsElapsedMs) >= UPLINK_STATS_TIME_INTERVAL_MS
                            && (winFrames > 0 || winZeroReads > 0 || winMutedFrames > 0
                            || winBpDropped > 0 || winSendFail > 0)) {
                        WebSocket wsSnap = webSocket;
                        long qBytes = wsSnap != null ? wsSnap.queueSize() : -1L;
                        logTl(sessionEpoch, sessionId, "uplink_stats",
                                "frames=" + micFramesSent.get()
                                        + " bytes=" + micBytesSent.get()
                                        + " winFrames=" + winFrames
                                        + " winBytes=" + winBytes
                                        + " peak=" + winMaxPeak
                                        + " speechFrames=" + winSpeechFrames
                                        + " mutedFrames=" + winMutedFrames
                                        + " bpDropped=" + winBpDropped
                                        + " zeroReads=" + winZeroReads
                                        + " sendFail=" + winSendFail
                                        + " wsQueueBytes=" + qBytes);
                        winFrames = 0;
                        winBytes = 0L;
                        winMaxPeak = 0;
                        winSpeechFrames = 0;
                        winMutedFrames = 0;
                        winBpDropped = 0;
                        winZeroReads = 0;
                        winSendFail = 0;
                        lastStatsElapsedMs = nowZero;
                    }
                    SystemClock.sleep(5L);
                    continue;
                }
                if (firstPcmReadLogged.compareAndSet(false, true)) {
                    long hwMs = hardwareActiveElapsedMs;
                    long sinceHw = hwMs > 0L ? Math.max(0L, SystemClock.elapsedRealtime() - hwMs) : -1L;
                    logTl(sessionEpoch, sessionId, "first_pcm_read",
                            "readBytes=" + n + " sinceHardwareActiveMs=" + sinceHw);
                }
                offset += n;
                if (offset < INPUT_FRAME_BYTES) {
                    SystemClock.sleep(5L);
                    continue;
                }
                offset = 0;

                if (inputMuted) {
                    winMutedFrames++;
                    long nowMuted = SystemClock.elapsedRealtime();
                    if ((nowMuted - lastStatsElapsedMs) >= UPLINK_STATS_TIME_INTERVAL_MS) {
                        WebSocket wsSnap = webSocket;
                        long qBytes = wsSnap != null ? wsSnap.queueSize() : -1L;
                        logTl(sessionEpoch, sessionId, "uplink_stats",
                                "frames=" + micFramesSent.get()
                                        + " bytes=" + micBytesSent.get()
                                        + " winFrames=" + winFrames
                                        + " winBytes=" + winBytes
                                        + " peak=" + winMaxPeak
                                        + " speechFrames=" + winSpeechFrames
                                        + " mutedFrames=" + winMutedFrames
                                        + " bpDropped=" + winBpDropped
                                        + " zeroReads=" + winZeroReads
                                        + " sendFail=" + winSendFail
                                        + " wsQueueBytes=" + qBytes);
                        winFrames = 0;
                        winBytes = 0L;
                        winMaxPeak = 0;
                        winSpeechFrames = 0;
                        winMutedFrames = 0;
                        winBpDropped = 0;
                        winZeroReads = 0;
                        winSendFail = 0;
                        lastStatsElapsedMs = nowMuted;
                    }
                    continue;
                }
                WebSocket ws = webSocket;
                if (!wsReady || ws == null) {
                    continue;
                }
                // Backpressure guard matching Nabu zk.java (128 KiB).
                long wsQ = ws.queueSize();
                if (wsQ >= MAX_WS_QUEUE_BYTES) {
                    winBpDropped++;
                    long nowBp = SystemClock.elapsedRealtime();
                    if ((nowBp - lastStatsElapsedMs) >= UPLINK_STATS_TIME_INTERVAL_MS) {
                        logTl(sessionEpoch, sessionId, "uplink_stats",
                                "frames=" + micFramesSent.get()
                                        + " bytes=" + micBytesSent.get()
                                        + " winFrames=" + winFrames
                                        + " winBytes=" + winBytes
                                        + " peak=" + winMaxPeak
                                        + " speechFrames=" + winSpeechFrames
                                        + " mutedFrames=" + winMutedFrames
                                        + " bpDropped=" + winBpDropped
                                        + " zeroReads=" + winZeroReads
                                        + " sendFail=" + winSendFail
                                        + " wsQueueBytes=" + wsQ);
                        winFrames = 0;
                        winBytes = 0L;
                        winMaxPeak = 0;
                        winSpeechFrames = 0;
                        winMutedFrames = 0;
                        winBpDropped = 0;
                        winZeroReads = 0;
                        winSendFail = 0;
                        lastStatsElapsedMs = nowBp;
                    }
                    continue;
                }

                // Pure raw PCM16 uplink (zero soft gain). Track speech peak for activity/idle only.
                int peak = pcm16Peak(frame, INPUT_FRAME_BYTES);
                if (peak > winMaxPeak) {
                    winMaxPeak = peak;
                }
                if (peak >= SPEECH_ACTIVITY_PEAK_THRESHOLD) {
                    winSpeechFrames++;
                    userSpeechSeen = true;
                    if (userSpeechSeenLogged.compareAndSet(false, true)) {
                        logTl(sessionEpoch, sessionId, "user_speech_seen",
                                "source=uplink_peak peak=" + peak + " micFrames=" + micFramesSent.get());
                    }
                }

                try {
                    JSONObject payload = new JSONObject();
                    payload.put("type", "input_audio_buffer.append");
                    payload.put("audio", Base64.encodeToString(frame, Base64.NO_WRAP));
                    if (ws.send(payload.toString())) {
                        long totalSentBytes = micBytesSent.addAndGet(INPUT_FRAME_BYTES);
                        int totalSentFrames = micFramesSent.incrementAndGet();
                        winFrames++;
                        winBytes += INPUT_FRAME_BYTES;
                        if (firstUplinkLogged.compareAndSet(false, true)) {
                            long hwMs = hardwareActiveElapsedMs;
                            long sinceHw = hwMs > 0L ? Math.max(0L, SystemClock.elapsedRealtime() - hwMs) : -1L;
                            logTl(sessionEpoch, sessionId, "first_uplink_sent",
                                    "frameBytes=" + INPUT_FRAME_BYTES
                                            + " totalBytes=" + totalSentBytes
                                            + " frames=" + totalSentFrames
                                            + " peak=" + peak
                                            + " wsQueueBytes=" + ws.queueSize()
                                            + " sinceHardwareActiveMs=" + sinceHw);
                        }
                        long nowSent = SystemClock.elapsedRealtime();
                        if (winFrames >= UPLINK_STATS_FRAME_INTERVAL
                                || (nowSent - lastStatsElapsedMs) >= UPLINK_STATS_TIME_INTERVAL_MS) {
                            logTl(sessionEpoch, sessionId, "uplink_stats",
                                    "frames=" + totalSentFrames
                                            + " bytes=" + totalSentBytes
                                            + " winFrames=" + winFrames
                                            + " winBytes=" + winBytes
                                            + " peak=" + winMaxPeak
                                            + " speechFrames=" + winSpeechFrames
                                            + " mutedFrames=" + winMutedFrames
                                            + " bpDropped=" + winBpDropped
                                            + " zeroReads=" + winZeroReads
                                            + " sendFail=" + winSendFail
                                            + " wsQueueBytes=" + ws.queueSize());
                            winFrames = 0;
                            winBytes = 0L;
                            winMaxPeak = 0;
                            winSpeechFrames = 0;
                            winMutedFrames = 0;
                            winBpDropped = 0;
                            winZeroReads = 0;
                            winSendFail = 0;
                            lastStatsElapsedMs = nowSent;
                        }
                    } else {
                        winSendFail++;
                        totalSendFail++;
                        if (totalSendFail == 1 || totalSendFail % 20 == 0) {
                            logTl(sessionEpoch, sessionId, "uplink_send_fail",
                                    "count=" + totalSendFail + " wsQueueBytes=" + ws.queueSize());
                        }
                    }
                } catch (Throwable t) {
                    lastError = "append_failed";
                    winSendFail++;
                    totalSendFail++;
                    if (totalSendFail == 1 || totalSendFail % 20 == 0) {
                        logTl(sessionEpoch, sessionId, "uplink_send_fail",
                                "count=" + totalSendFail + " errClass=" + t.getClass().getSimpleName());
                    }
                }
            }
        } finally {
            if (winFrames > 0 || winZeroReads > 0 || winMutedFrames > 0
                    || winBpDropped > 0 || winSendFail > 0) {
                logTl(sessionEpoch, sessionId, "uplink_stats",
                        "final=true frames=" + micFramesSent.get()
                                + " bytes=" + micBytesSent.get()
                                + " winFrames=" + winFrames
                                + " winBytes=" + winBytes
                                + " peak=" + winMaxPeak
                                + " speechFrames=" + winSpeechFrames
                                + " mutedFrames=" + winMutedFrames
                                + " bpDropped=" + winBpDropped
                                + " zeroReads=" + winZeroReads
                                + " sendFail=" + winSendFail);
            }
        }
    }

    private void runDownlinkLoop(
            final AudioTrack playerTrack,
            final AudioManager audioManager,
            final long sessionId
    ) {
        final int sessionEpoch = armedEpoch;
        int lastLoggedPlayRespSeq = 0;
        float downlinkGain = computeSafeDownlinkGain(audioManager);
        long lastGainCheckMs = SystemClock.elapsedRealtime();
        boolean playActive = false;
        long playEpisodeStartMs = 0L;
        long playEpisodeBytes = 0L;
        int playEpisodeChunks = 0;
        int playEpisodeMaxPeak = 0;
        long winPlayBytes = 0L;
        int winPlayChunks = 0;
        int winPlayMaxPeak = 0;
        int winWriteZeros = 0;
        long lastPlayStatsMs = SystemClock.elapsedRealtime();
        try {
            while (!stopRequested && !wsClosedOrFailed && sessionId == currentSessionId) {
                byte[] chunk = null;
                boolean doFlush = false;
                boolean idleWait = false;
                int droppedFlushBytes = 0;
                synchronized (downlinkQueueLock) {
                    if (flushRequested) {
                        droppedFlushBytes = downlinkQueuedBytes;
                        downlinkQueue.clear();
                        downlinkQueuedBytes = 0;
                        flushRequested = false;
                        doFlush = true;
                    } else {
                        chunk = downlinkQueue.pollFirst();
                        if (chunk != null) {
                            downlinkQueuedBytes = Math.max(0, downlinkQueuedBytes - chunk.length);
                        }
                    }
                    if (!doFlush && chunk == null && !stopRequested && !wsClosedOrFailed) {
                        try {
                            downlinkQueueLock.wait(50L);
                        } catch (InterruptedException ie) {
                            return;
                        }
                        idleWait = true;
                    }
                }

                if (idleWait) {
                    long nowIdle = SystemClock.elapsedRealtime();
                    if (playActive && nowIdle >= speakingHoldUntilElapsedMs) {
                        int curRespSeq = downlinkResponseSeq.get();
                        String respIdSnap;
                        synchronized (textLock) {
                            respIdSnap = currentResponseId;
                        }
                        if (winPlayBytes > 0L || winPlayChunks > 0) {
                            logTl(sessionEpoch, sessionId, "downlink_play_stats",
                                    "chunks=" + audioChunksPlayed.get()
                                            + " totalBytes=" + audioBytesPlayed.get()
                                            + " winChunks=" + winPlayChunks
                                            + " winBytes=" + winPlayBytes
                                            + " peak=" + winPlayMaxPeak
                                            + " queuedBytes=0"
                                            + " writeZeros=" + winWriteZeros
                                            + " gain=" + String.format(Locale.US, "%.2f", downlinkGain)
                                            + " respSeq=" + curRespSeq
                                            + " respId=" + DuplexTimelineLogger.sanitizeToken(respIdSnap));
                            winPlayBytes = 0L;
                            winPlayChunks = 0;
                            winPlayMaxPeak = 0;
                            winWriteZeros = 0;
                            lastPlayStatsMs = nowIdle;
                        }
                        long epDurMs = playEpisodeStartMs > 0L ? Math.max(0L, nowIdle - playEpisodeStartMs) : 0L;
                        playActive = false;
                        logTl(sessionEpoch, sessionId, "play_end",
                                "reason=drain episodeBytes=" + playEpisodeBytes
                                        + " episodeChunks=" + playEpisodeChunks
                                        + " durationMs=" + epDurMs
                                        + " peak=" + playEpisodeMaxPeak
                                        + " totalBytes=" + audioBytesPlayed.get()
                                        + " respSeq=" + curRespSeq
                                        + " respId=" + DuplexTimelineLogger.sanitizeToken(respIdSnap));
                    }
                    continue;
                }

                if (doFlush) {
                    speakingHoldUntilElapsedMs = 0L;
                    String respIdSnap;
                    synchronized (textLock) {
                        respIdSnap = currentResponseId;
                    }
                    boolean flushOk = true;
                    try {
                        if (playerTrack.getPlayState() == AudioTrack.PLAYSTATE_PLAYING) {
                            playerTrack.pause();
                        }
                        playerTrack.flush();
                        playerTrack.play();
                    } catch (Throwable t) {
                        flushOk = false;
                        Log.w(TAG, "duplex downlink flush failed", t);
                        logTl(sessionEpoch, sessionId, "audiotrack_fail",
                                "stage=flush_play errClass=" + t.getClass().getSimpleName());
                    }
                    logTl(sessionEpoch, sessionId, "downlink_flush",
                            "ok=" + flushOk
                                    + " hadPlayActive=" + playActive
                                    + " droppedQueueBytes=" + droppedFlushBytes
                                    + " totalBytes=" + audioBytesPlayed.get()
                                    + " respId=" + DuplexTimelineLogger.sanitizeToken(respIdSnap));
                    if (playActive) {
                        long nowFlush = SystemClock.elapsedRealtime();
                        long epDurMs = playEpisodeStartMs > 0L ? Math.max(0L, nowFlush - playEpisodeStartMs) : 0L;
                        playActive = false;
                        winPlayBytes = 0L;
                        winPlayChunks = 0;
                        winPlayMaxPeak = 0;
                        winWriteZeros = 0;
                        lastPlayStatsMs = nowFlush;
                        logTl(sessionEpoch, sessionId, "play_end",
                                "reason=flush episodeBytes=" + playEpisodeBytes
                                        + " episodeChunks=" + playEpisodeChunks
                                        + " durationMs=" + epDurMs
                                        + " peak=" + playEpisodeMaxPeak
                                        + " totalBytes=" + audioBytesPlayed.get()
                                        + " respSeq=" + downlinkResponseSeq.get()
                                        + " respId=" + DuplexTimelineLogger.sanitizeToken(respIdSnap));
                    }
                    continue;
                }

                if (chunk == null || chunk.length == 0) {
                    continue;
                }

                long gainNow = SystemClock.elapsedRealtime();
                if ((gainNow - lastGainCheckMs) >= GAIN_REFRESH_INTERVAL_MS) {
                    downlinkGain = computeSafeDownlinkGain(audioManager);
                    lastGainCheckMs = gainNow;
                }
                scalePcm16InPlace(chunk, chunk.length, downlinkGain);
                final int chunkPeak = pcm16Peak(chunk, chunk.length);
                if (chunkPeak > winPlayMaxPeak) {
                    winPlayMaxPeak = chunkPeak;
                }
                if (playActive && chunkPeak > playEpisodeMaxPeak) {
                    playEpisodeMaxPeak = chunkPeak;
                }

                int off = 0;
                while (off < chunk.length && !stopRequested && !wsClosedOrFailed && sessionId == currentSessionId) {
                    synchronized (downlinkQueueLock) {
                        if (flushRequested) {
                            break;
                        }
                    }
                    int wrote;
                    try {
                        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                            wrote = playerTrack.write(
                                    chunk,
                                    off,
                                    chunk.length - off,
                                    AudioTrack.WRITE_NON_BLOCKING
                            );
                        } else {
                            wrote = playerTrack.write(chunk, off, chunk.length - off);
                        }
                    } catch (Throwable t) {
                        Log.w(TAG, "duplex downlink write error", t);
                        logTl(sessionEpoch, sessionId, "audiotrack_fail",
                                "stage=write errClass=" + t.getClass().getSimpleName()
                                        + " errMsg=" + DuplexTimelineLogger.safeErrorMessage(t, MAX_LOG_TEXT_CHARS));
                        lastError = "downlink_write_error";
                        requestStopFromSession(sessionId, "downlink_write_error");
                        return;
                    }
                    if (wrote < 0) {
                        Log.w(TAG, "duplex downlink AudioTrack write error code=" + wrote);
                        logTl(sessionEpoch, sessionId, "audiotrack_fail",
                                "stage=write code=" + wrote + " totalBytes=" + audioBytesPlayed.get());
                        lastError = "downlink_write_" + wrote;
                        requestStopFromSession(sessionId, "downlink_write_error");
                        return;
                    }
                    if (wrote == 0) {
                        winWriteZeros++;
                        SystemClock.sleep(8L);
                        continue;
                    }
                    off += wrote;
                    long now = SystemClock.elapsedRealtime();
                    long totalPlayed = audioBytesPlayed.addAndGet(wrote);
                    lastActivityElapsedMs = now;
                    speakingHoldUntilElapsedMs = now + SPEAKING_HOLD_MS;
                    winPlayBytes += wrote;
                    int curRespSeq = downlinkResponseSeq.get();
                    if (!playActive) {
                        playActive = true;
                        playEpisodeStartMs = now;
                        playEpisodeBytes = wrote;
                        playEpisodeChunks = 0;
                        playEpisodeMaxPeak = chunkPeak;
                        lastPlayStatsMs = now;
                        int qBytesStart;
                        synchronized (downlinkQueueLock) {
                            qBytesStart = downlinkQueuedBytes;
                        }
                        String respIdStart;
                        synchronized (textLock) {
                            respIdStart = currentResponseId;
                        }
                        logTl(sessionEpoch, sessionId, "play_start",
                                "wrote=" + wrote
                                        + " totalBytes=" + totalPlayed
                                        + " queuedBytes=" + qBytesStart
                                        + " peak=" + chunkPeak
                                        + " respSeq=" + curRespSeq
                                        + " respId=" + DuplexTimelineLogger.sanitizeToken(respIdStart)
                                        + " gain=" + String.format(Locale.US, "%.2f", downlinkGain));
                    } else {
                        playEpisodeBytes += wrote;
                    }
                    boolean isSessionFirst = sessionFirstDownlinkPlayLogged.compareAndSet(false, true);
                    if (isSessionFirst || (curRespSeq > 0 && curRespSeq != lastLoggedPlayRespSeq)) {
                        lastLoggedPlayRespSeq = curRespSeq;
                        int qBytes;
                        synchronized (downlinkQueueLock) {
                            qBytes = downlinkQueuedBytes;
                        }
                        String respIdSnap;
                        synchronized (textLock) {
                            respIdSnap = currentResponseId;
                        }
                        logTl(sessionEpoch, sessionId, "first_downlink_play",
                                "wrote=" + wrote
                                        + " totalBytes=" + totalPlayed
                                        + " queuedBytes=" + qBytes
                                        + " peak=" + chunkPeak
                                        + " firstInSession=" + isSessionFirst
                                        + " respSeq=" + curRespSeq
                                        + " respId=" + DuplexTimelineLogger.sanitizeToken(respIdSnap)
                                        + " gain=" + String.format(Locale.US, "%.2f", downlinkGain));
                    }
                }
                if (off >= chunk.length) {
                    int totalChunks = audioChunksPlayed.incrementAndGet();
                    winPlayChunks++;
                    if (playActive) {
                        playEpisodeChunks++;
                    }
                    long nowChunk = SystemClock.elapsedRealtime();
                    if (winPlayChunks >= DOWNLINK_PLAY_CHUNK_INTERVAL
                            || (nowChunk - lastPlayStatsMs) >= DOWNLINK_PLAY_TIME_INTERVAL_MS) {
                        int qBytes;
                        synchronized (downlinkQueueLock) {
                            qBytes = downlinkQueuedBytes;
                        }
                        String respIdSnap;
                        synchronized (textLock) {
                            respIdSnap = currentResponseId;
                        }
                        logTl(sessionEpoch, sessionId, "downlink_play_stats",
                                "chunks=" + totalChunks
                                        + " totalBytes=" + audioBytesPlayed.get()
                                        + " winChunks=" + winPlayChunks
                                        + " winBytes=" + winPlayBytes
                                        + " peak=" + winPlayMaxPeak
                                        + " queuedBytes=" + qBytes
                                        + " writeZeros=" + winWriteZeros
                                        + " gain=" + String.format(Locale.US, "%.2f", downlinkGain)
                                        + " respSeq=" + downlinkResponseSeq.get()
                                        + " respId=" + DuplexTimelineLogger.sanitizeToken(respIdSnap));
                        winPlayBytes = 0L;
                        winPlayChunks = 0;
                        winPlayMaxPeak = 0;
                        winWriteZeros = 0;
                        lastPlayStatsMs = nowChunk;
                    }
                }
            }
        } finally {
            if (playActive) {
                long nowExit = SystemClock.elapsedRealtime();
                long epDurMs = playEpisodeStartMs > 0L ? Math.max(0L, nowExit - playEpisodeStartMs) : 0L;
                String respIdSnap;
                synchronized (textLock) {
                    respIdSnap = currentResponseId;
                }
                if (winPlayBytes > 0L || winPlayChunks > 0) {
                    logTl(sessionEpoch, sessionId, "downlink_play_stats",
                            "final=true chunks=" + audioChunksPlayed.get()
                                    + " totalBytes=" + audioBytesPlayed.get()
                                    + " winChunks=" + winPlayChunks
                                    + " winBytes=" + winPlayBytes
                                    + " peak=" + winPlayMaxPeak
                                    + " writeZeros=" + winWriteZeros
                                    + " gain=" + String.format(Locale.US, "%.2f", downlinkGain)
                                    + " respSeq=" + downlinkResponseSeq.get()
                                    + " respId=" + DuplexTimelineLogger.sanitizeToken(respIdSnap));
                }
                logTl(sessionEpoch, sessionId, "play_end",
                        "reason=loop_exit episodeBytes=" + playEpisodeBytes
                                + " episodeChunks=" + playEpisodeChunks
                                + " durationMs=" + epDurMs
                                + " peak=" + playEpisodeMaxPeak
                                + " totalBytes=" + audioBytesPlayed.get()
                                + " respSeq=" + downlinkResponseSeq.get()
                                + " respId=" + DuplexTimelineLogger.sanitizeToken(respIdSnap));
            }
        }
    }

    private void enqueueDownlink(byte[] pcm) {
        if (pcm == null || pcm.length == 0 || stopRequested) {
            return;
        }
        int droppedBytes = 0;
        int queuedAfter;
        synchronized (downlinkQueueLock) {
            while (downlinkQueuedBytes + pcm.length > MAX_DOWNLINK_QUEUE_BYTES
                    && !downlinkQueue.isEmpty()) {
                byte[] dropped = downlinkQueue.pollFirst();
                if (dropped != null) {
                    droppedBytes += dropped.length;
                    downlinkQueuedBytes = Math.max(0, downlinkQueuedBytes - dropped.length);
                }
            }
            downlinkQueue.addLast(pcm);
            downlinkQueuedBytes += pcm.length;
            queuedAfter = downlinkQueuedBytes;
            downlinkQueueLock.notifyAll();
        }
        if (droppedBytes > 0) {
            logTl(armedEpoch, currentSessionId, "downlink_queue_overflow",
                    "droppedBytes=" + droppedBytes
                            + " incomingBytes=" + pcm.length
                            + " queuedBytes=" + queuedAfter);
        }
    }

    private void requestDownlinkFlush() {
        final long now = SystemClock.elapsedRealtime();
        final boolean wasSpeaking = now < speakingHoldUntilElapsedMs;
        speakingHoldUntilElapsedMs = 0L;
        synchronized (downlinkQueueLock) {
            final boolean hadQueued = !downlinkQueue.isEmpty() || downlinkQueuedBytes > 0;
            downlinkQueue.clear();
            downlinkQueuedBytes = 0;
            if (hadQueued || wasSpeaking) {
                flushRequested = true;
            }
            downlinkQueueLock.notifyAll();
        }
    }

    private WebSocket connectWebSocket(final Config config, final long sessionId) {
        final int sessionEpoch = armedEpoch;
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
        return client.newWebSocket(rb.build(), new WebSocketListener() {
            @Override
            public void onOpen(WebSocket ws, Response response) {
                synchronized (lifecycleLock) {
                    if (sessionId != currentSessionId || stopRequested) {
                        logTl(sessionEpoch, sessionId, "ws_open_stale",
                                "stopReq=" + stopRequested + " curSid=" + currentSessionId);
                        try {
                            ws.close(1000, "stale");
                        } catch (Throwable ignored) {
                        }
                        return;
                    }
                    webSocket = ws;
                }
                long openNow = SystemClock.elapsedRealtime();
                wsOpenElapsedMs = openNow;
                int httpCode = response != null ? response.code() : 0;
                long connectMs = wsConnectStartElapsedMs > 0L
                        ? Math.max(0L, openNow - wsConnectStartElapsedMs)
                        : -1L;
                logTl(sessionEpoch, sessionId, "ws_open",
                        "httpCode=" + httpCode + " connectMs=" + connectMs);
                sendSessionCreate(ws, config, sessionEpoch, sessionId);
            }

            @Override
            public void onMessage(WebSocket ws, String text) {
                if (sessionId != currentSessionId || stopRequested) {
                    return;
                }
                handleServerJson(text, sessionId);
            }

            @Override
            public void onMessage(WebSocket ws, ByteString bytes) {
                if (bytes == null || sessionId != currentSessionId || stopRequested) {
                    return;
                }
                handleServerJson(bytes.utf8(), sessionId);
            }

            @Override
            public void onClosing(WebSocket ws, int code, String reason) {
                if (sessionId != currentSessionId) {
                    return;
                }
                logTl(sessionEpoch, sessionId, "ws_closing",
                        "code=" + code
                                + " stopReq=" + stopRequested
                                + " reason=" + DuplexTimelineLogger.quoteTruncate(reason, MAX_LOG_TEXT_CHARS));
            }

            @Override
            public void onFailure(WebSocket ws, Throwable t, Response response) {
                if (sessionId != currentSessionId) {
                    return;
                }
                if (!stopRequested) {
                    lastError = "ws_failure";
                    if (endReason.isEmpty()) {
                        endReason = "ws_failure";
                    }
                    Log.w(TAG, "duplex ws failure", t);
                }
                int httpCode = response != null ? response.code() : 0;
                String errClass = t != null ? t.getClass().getSimpleName() : "unknown";
                logTl(sessionEpoch, sessionId, "ws_failure",
                        "httpCode=" + httpCode
                                + " errClass=" + errClass
                                + " errMsg=" + DuplexTimelineLogger.safeErrorMessage(t, MAX_LOG_TEXT_CHARS)
                                + " stopReq=" + stopRequested);
                synchronized (lifecycleLock) {
                    if (webSocket == ws) {
                        webSocket = null;
                    }
                }
                wsReady = false;
                wsClosedOrFailed = true;
                signalAllWaiters();
            }

            @Override
            public void onClosed(WebSocket ws, int code, String reason) {
                if (sessionId != currentSessionId) {
                    return;
                }
                if (!stopRequested && endReason.isEmpty()) {
                    endReason = "ws_closed_" + code;
                }
                logTl(sessionEpoch, sessionId, "ws_closed",
                        "code=" + code
                                + " stopReq=" + stopRequested
                                + " reason=" + DuplexTimelineLogger.quoteTruncate(reason, MAX_LOG_TEXT_CHARS));
                synchronized (lifecycleLock) {
                    if (webSocket == ws) {
                        webSocket = null;
                    }
                }
                wsReady = false;
                wsClosedOrFailed = true;
                signalAllWaiters();
            }
        });
    }

    static JSONObject buildSessionCreatePayload(Config config) throws JSONException {
        JSONObject audioInFmt = new JSONObject();
        audioInFmt.put("type", "pcm");
        audioInFmt.put("rate", INPUT_RATE);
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
        if (config.systemPrompt != null && !config.systemPrompt.isEmpty()) {
            session.put("instructions", config.systemPrompt);
        }
        if (config.localToolsJson != null && !config.localToolsJson.isEmpty()) {
            try {
                org.json.JSONArray tools = new org.json.JSONArray(config.localToolsJson);
                if (tools.length() > 0) {
                    session.put("tools", tools);
                }
            } catch (Throwable ignored) {
                // ignore malformed tools payload
            }
        }
        JSONObject root = new JSONObject();
        root.put("type", "session.create");
        root.put("session", session);
        return root;
    }

    private void sendSessionCreate(WebSocket ws, Config config, int epoch, long sessionId) {
        try {
            boolean sent = ws.send(buildSessionCreatePayload(config).toString());
            logTl(epoch, sessionId, "session_create_sent",
                    "sent=" + sent
                            + " promptLen=" + config.systemPrompt.length()
                            + " hasSystemPrompt=" + (!config.systemPrompt.isEmpty())
                            + " model=" + DuplexTimelineLogger.sanitizeToken(config.model)
                            + " voice=" + DuplexTimelineLogger.sanitizeToken(config.voice));
        } catch (Throwable t) {
            lastError = "session_create_failed";
            Log.w(TAG, "duplex session.create failed", t);
            logTl(epoch, sessionId, "session_create_failed",
                    "errClass=" + t.getClass().getSimpleName());
            wsClosedOrFailed = true;
            signalAllWaiters();
        }
    }

    private void handleServerJson(String text, long sessionId) {
        if (text == null || text.isEmpty()) {
            return;
        }
        final int sessionEpoch = armedEpoch;
        try {
            JSONObject msg = new JSONObject(text);
            String type = msg.optString("type", "");
            long now = SystemClock.elapsedRealtime();

            boolean isAudioDelta = "response.output_audio.delta".equals(type)
                    || "response.audio.delta".equals(type);
            boolean isTextOrAsrDelta = !isAudioDelta && type.endsWith(".delta");
            if (!isAudioDelta && !isTextOrAsrDelta) {
                logTl(sessionEpoch, sessionId, "server_event",
                        "type=" + DuplexTimelineLogger.sanitizeToken(type)
                                + buildSafeServerEventFields(msg));
            }

            if ("session.created".equals(type)) {
                wsReady = true;
                lastActivityElapsedMs = now;
                Log.i(TAG, "duplex ws session.created");
                String serverSid = msg.optString("session_id", "");
                if (serverSid.isEmpty()) {
                    JSONObject sessObj = msg.optJSONObject("session");
                    if (sessObj != null) {
                        serverSid = sessObj.optString("id", "");
                    }
                }
                long sinceConnect = wsConnectStartElapsedMs > 0L
                        ? Math.max(0L, now - wsConnectStartElapsedMs)
                        : -1L;
                long sinceWsOpen = wsOpenElapsedMs > 0L
                        ? Math.max(0L, now - wsOpenElapsedMs)
                        : -1L;
                logTl(sessionEpoch, sessionId, "session_created",
                        "sinceConnectMs=" + sinceConnect
                                + " sinceWsOpenMs=" + sinceWsOpen
                                + " serverSid=" + DuplexTimelineLogger.sanitizeToken(serverSid));
                signalAllWaiters();
                return;
            }
            if ("session.closed".equals(type) || "session.finished".equals(type)) {
                if (endReason.isEmpty()) {
                    endReason = type;
                }
                wsClosedOrFailed = true;
                Log.i(TAG, "duplex server ended session type=" + type);
                logTl(sessionEpoch, sessionId, "server_session_ended",
                        "type=" + DuplexTimelineLogger.sanitizeToken(type));
                signalAllWaiters();
                return;
            }

            if ("input_audio_buffer.speech_started".equals(type)) {
                logTl(sessionEpoch, sessionId, "user_speech_start",
                        "source=vad type=" + DuplexTimelineLogger.sanitizeToken(type)
                                + " micFrames=" + micFramesSent.get()
                                + buildSafeServerEventFields(msg));
                return;
            }
            if ("input_audio_buffer.speech_stopped".equals(type)) {
                logTl(sessionEpoch, sessionId, "user_speech_end",
                        "source=vad type=" + DuplexTimelineLogger.sanitizeToken(type)
                                + " micFrames=" + micFramesSent.get()
                                + buildSafeServerEventFields(msg));
                return;
            }
            if ("input_audio_buffer.committed".equals(type)) {
                logTl(sessionEpoch, sessionId, "server_vad",
                        "type=" + DuplexTimelineLogger.sanitizeToken(type)
                                + " micFrames=" + micFramesSent.get()
                                + buildSafeServerEventFields(msg));
                return;
            }

            // Barge-in on new user speech start (Nabu dl.java).
            if ("input_audio_transcription.started".equals(type)
                    || "conversation.item.input_audio_transcription.started".equals(type)) {
                boolean prevUserSpeechSeen = userSpeechSeen;
                boolean wasSpeaking = isSpeakingNow();
                boolean wasPending = modelResponsePending;
                String prevRespId;
                synchronized (textLock) {
                    userTextBuf.setLength(0);
                    prevRespId = currentResponseId;
                    bargeInResponseId = currentResponseId;
                }
                bargeInMuted = true;
                modelResponsePending = false;
                userSpeechSeen = true;
                lastActivityElapsedMs = now;
                firstAsrDeltaLogged.set(false);
                asrDeltaSeq.set(0);
                lastDownlinkRxRespId = null;
                logTl(sessionEpoch, sessionId, "user_speech_start",
                        "source=transcription_started type=" + DuplexTimelineLogger.sanitizeToken(type)
                                + " prevUserSpeechSeen=" + prevUserSpeechSeen
                                + " wasSpeaking=" + wasSpeaking
                                + " wasModelPending=" + wasPending
                                + " micFrames=" + micFramesSent.get());
                if (wasSpeaking || wasPending || !prevRespId.isEmpty()) {
                    logTl(sessionEpoch, sessionId, "barge_in",
                            "source=transcription_started type=" + DuplexTimelineLogger.sanitizeToken(type)
                                    + " prevRespId=" + DuplexTimelineLogger.sanitizeToken(prevRespId)
                                    + " wasSpeaking=" + wasSpeaking
                                    + " wasModelPending=" + wasPending);
                }
                if (userSpeechSeenLogged.compareAndSet(false, true)) {
                    logTl(sessionEpoch, sessionId, "user_speech_seen",
                            "source=transcription_started type=" + DuplexTimelineLogger.sanitizeToken(type)
                                    + " micFrames=" + micFramesSent.get());
                }
                requestDownlinkFlush();
                return;
            }

            if (type.contains("input_audio_transcription") || "asr.delta".equals(type)
                    || "asr.completed".equals(type)) {
                boolean prevUserSpeechSeen = userSpeechSeen;
                String delta = msg.optString("delta", "");
                String full = msg.optString("transcript", msg.optString("text", ""));
                int curUserTextLen;
                String userTextSnap;
                synchronized (textLock) {
                    if (type.endsWith(".delta") && !delta.isEmpty()) {
                        userTextBuf.append(delta);
                        userText = userTextBuf.toString();
                    } else if (!full.isEmpty()) {
                        userTextBuf.setLength(0);
                        userTextBuf.append(full);
                        userText = full;
                    } else if (!delta.isEmpty()) {
                        userTextBuf.setLength(0);
                        userTextBuf.append(delta);
                        userText = delta;
                    }
                    userTextSnap = userText;
                    curUserTextLen = userTextSnap.length();
                }
                userSpeechSeen = true;
                lastActivityElapsedMs = now;
                if (userSpeechSeenLogged.compareAndSet(false, true)) {
                    logTl(sessionEpoch, sessionId, "user_speech_seen",
                            "source=asr type=" + DuplexTimelineLogger.sanitizeToken(type)
                                    + " micFrames=" + micFramesSent.get());
                }
                if (type.endsWith(".delta")) {
                    int seq = asrDeltaSeq.incrementAndGet();
                    if (firstAsrDeltaLogged.compareAndSet(false, true)) {
                        logTl(sessionEpoch, sessionId, "first_asr_delta",
                                "type=" + DuplexTimelineLogger.sanitizeToken(type)
                                        + " seq=" + seq
                                        + " deltaLen=" + delta.length()
                                        + " userTextLen=" + curUserTextLen
                                        + " delta=" + DuplexTimelineLogger.quoteTruncate(delta, MAX_LOG_TEXT_CHARS)
                                        + " micFrames=" + micFramesSent.get());
                    }
                    logTl(sessionEpoch, sessionId, "asr_delta",
                            "type=" + DuplexTimelineLogger.sanitizeToken(type)
                                    + " seq=" + seq
                                    + " deltaLen=" + delta.length()
                                    + " userTextLen=" + curUserTextLen
                                    + " delta=" + DuplexTimelineLogger.quoteTruncate(delta, MAX_LOG_TEXT_CHARS)
                                    + " text=" + DuplexTimelineLogger.quoteTruncate(userTextSnap, MAX_LOG_TEXT_CHARS)
                                    + " micFrames=" + micFramesSent.get());
                } else {
                    firstAsrDeltaLogged.set(false);
                    asrDeltaSeq.set(0);
                    logTl(sessionEpoch, sessionId, "asr_final",
                            "type=" + DuplexTimelineLogger.sanitizeToken(type)
                                    + " textLen=" + curUserTextLen
                                    + " text=" + DuplexTimelineLogger.quoteTruncate(userTextSnap, MAX_LOG_TEXT_CHARS)
                                    + " prevUserSpeechSeen=" + prevUserSpeechSeen
                                    + " micFrames=" + micFramesSent.get());
                    if (type.endsWith(".stopped") || type.endsWith(".ended")) {
                        logTl(sessionEpoch, sessionId, "user_speech_end",
                                "source=transcription_stopped type=" + DuplexTimelineLogger.sanitizeToken(type)
                                        + " textLen=" + curUserTextLen
                                        + " micFrames=" + micFramesSent.get());
                    }
                    if (curUserTextLen > 0 && (type.endsWith(".completed") || type.endsWith(".final"))) {
                        JSONObject meta = new JSONObject();
                        meta.put("event_type", type);
                        meta.put("final", true);
                        queueTelemetryEvent("user_transcript", userTextSnap, meta);
                        if (RealtimeTerminationPhraseDetector.isTerminationPhrase(userTextSnap)) {
                            logTl(sessionEpoch, sessionId, "termination_phrase_detected",
                                    "textLen=" + curUserTextLen
                                            + " text=" + DuplexTimelineLogger.quoteTruncate(
                                                    userTextSnap, MAX_LOG_TEXT_CHARS));
                            requestStopFromSession(sessionId, "user_termination_phrase");
                            return;
                        }
                    }
                }
                return;
            }

            if ("response.canceled".equals(type) || "response.cancelled".equals(type)) {
                String canceledRespId;
                synchronized (textLock) {
                    bargeInResponseId = currentResponseId;
                    canceledRespId = currentResponseId;
                }
                bargeInMuted = true;
                modelResponsePending = false;
                lastActivityElapsedMs = now;
                lastDownlinkRxRespId = null;
                firstModelTextDeltaLogged.set(false);
                modelTextDeltaSeq.set(0);
                logTl(sessionEpoch, sessionId, "response_canceled",
                        "type=" + DuplexTimelineLogger.sanitizeToken(type)
                                + " respId=" + DuplexTimelineLogger.sanitizeToken(canceledRespId)
                                + " respRxPkts=" + respDownlinkRxPackets.get()
                                + " respRxBytes=" + respDownlinkRxBytes.get()
                                + " audioBytesPlayed=" + audioBytesPlayed.get());
                requestDownlinkFlush();
                queueTelemetryEvent(
                        "interrupted",
                        type,
                        new JSONObject().put("event_type", type));
                return;
            }

            if ("response.function_call_arguments.delta".equals(type)) {
                String delta = msg.optString("delta", "");
                synchronized (textLock) {
                    if (!delta.isEmpty()) {
                        toolArgsDeltaBuf.append(delta);
                    }
                }
                lastActivityElapsedMs = now;
                return;
            }

            if ("response.output_item.added".equals(type) || "response.output_item.done".equals(type)) {
                boolean looksFunctionCall = text.contains("function_call") || text.contains("functionCall");
                if (looksFunctionCall) {
                    RealtimeToolCallParser.Parsed itemFc = RealtimeToolCallParser.parse(text);
                    if (itemFc.hasIdentity()) {
                        synchronized (textLock) {
                            if (!itemFc.name.isEmpty()) pendingToolName = itemFc.name;
                            if (!itemFc.callId.isEmpty()) pendingToolCallId = itemFc.callId;
                        }
                        logTl(sessionEpoch, sessionId, "tool_call_item_seen",
                                "type=" + DuplexTimelineLogger.sanitizeToken(type)
                                        + " name=" + DuplexTimelineLogger.sanitizeToken(itemFc.name)
                                        + " callId=" + DuplexTimelineLogger.sanitizeToken(itemFc.callId)
                                        + " argsLen=" + itemFc.arguments.length());
                    }
                }
            }

            if ("response.function_call_arguments.done".equals(type)) {
                RealtimeToolCallParser.Parsed fc = RealtimeToolCallParser.parse(text);
                String fnName = firstNonEmpty(fc.name, pendingToolName, firstDeclaredToolName());
                String callId = firstNonEmpty(fc.callId, pendingToolCallId);
                String args = fc.arguments;
                if (args.isEmpty()) {
                    synchronized (textLock) {
                        args = toolArgsDeltaBuf.toString().trim();
                    }
                }
                if (!fc.name.isEmpty()) pendingToolName = fc.name;
                if (!fc.callId.isEmpty()) pendingToolCallId = fc.callId;
                toolCallPending = true;
                modelResponsePending = true;
                lastActivityElapsedMs = now;
                JSONObject meta = new JSONObject();
                meta.put("event_type", type);
                meta.put("call_id", callId);
                meta.put("name", fnName);
                meta.put("raw_arguments", args);
                meta.put("arguments", args);
                queueTelemetryEvent("tool_call", fnName, meta);
                logTl(sessionEpoch, sessionId, "tool_call",
                        "name=" + DuplexTimelineLogger.sanitizeToken(fnName)
                                + " callId=" + DuplexTimelineLogger.sanitizeToken(callId)
                                + " argsLen=" + args.length()
                                + " keys=" + DuplexTimelineLogger.sanitizeToken(
                                        RealtimeToolCallParser.describeKeys(text)));
                synchronized (textLock) {
                    toolArgsDeltaBuf.setLength(0);
                }
                return;
            }

            String respId = extractResponseId(msg);

            if ("response.created".equals(type) || "response.output_item.added".equals(type)) {
                String effRespId;
                synchronized (textLock) {
                    if (!respId.isEmpty() && !respId.equals(currentResponseId)) {
                        currentResponseId = respId;
                        assistantTextBuf.setLength(0);
                    }
                    if (!respId.isEmpty() && !respId.equals(bargeInResponseId)) {
                        bargeInMuted = false;
                    }
                    effRespId = respId.isEmpty() ? currentResponseId : respId;
                }
                modelResponsePending = true;
                lastActivityElapsedMs = now;
                firstModelTextDeltaLogged.set(false);
                modelTextDeltaSeq.set(0);
                logTl(sessionEpoch, sessionId, "response_created",
                        "type=" + DuplexTimelineLogger.sanitizeToken(type)
                                + " respId=" + DuplexTimelineLogger.sanitizeToken(effRespId));
                return;
            }

            if ("response.output_audio.started".equals(type) || "response.audio.started".equals(type)) {
                String effRespId;
                synchronized (textLock) {
                    if (!respId.isEmpty() && !respId.equals(currentResponseId)) {
                        currentResponseId = respId;
                        assistantTextBuf.setLength(0);
                    }
                    effRespId = respId.isEmpty() ? currentResponseId : respId;
                }
                bargeInMuted = false;
                toolCallPending = false;
                modelResponsePending = true;
                lastActivityElapsedMs = now;
                logTl(sessionEpoch, sessionId, "response_audio_started",
                        "type=" + DuplexTimelineLogger.sanitizeToken(type)
                                + " respId=" + DuplexTimelineLogger.sanitizeToken(effRespId));
                return;
            }

            if (type.contains("output_text") || type.contains("audio_transcript")
                    || type.contains("response.text")) {
                String delta = msg.optString("delta", "");
                String full = msg.optString("transcript", msg.optString("text", ""));
                String effRespId;
                int curAssistantLen;
                String assistantSnap;
                synchronized (textLock) {
                    if (!respId.isEmpty() && !respId.equals(currentResponseId)) {
                        currentResponseId = respId;
                        assistantTextBuf.setLength(0);
                    }
                    if (type.endsWith(".delta") && !delta.isEmpty()) {
                        assistantTextBuf.append(delta);
                        assistantText = assistantTextBuf.toString();
                    } else if (!full.isEmpty()) {
                        assistantTextBuf.setLength(0);
                        assistantTextBuf.append(full);
                        assistantText = full;
                    } else if (!delta.isEmpty()) {
                        assistantTextBuf.setLength(0);
                        assistantTextBuf.append(delta);
                        assistantText = delta;
                    }
                    effRespId = respId.isEmpty() ? currentResponseId : respId;
                    assistantSnap = assistantText;
                    curAssistantLen = assistantSnap.length();
                }
                toolCallPending = false;
                modelResponsePending = true;
                lastActivityElapsedMs = now;
                if (type.endsWith(".delta")) {
                    int seq = modelTextDeltaSeq.incrementAndGet();
                    if (firstModelTextDeltaLogged.compareAndSet(false, true)) {
                        logTl(sessionEpoch, sessionId, "first_model_text_delta",
                                "type=" + DuplexTimelineLogger.sanitizeToken(type)
                                        + " seq=" + seq
                                        + " deltaLen=" + delta.length()
                                        + " delta=" + DuplexTimelineLogger.quoteTruncate(delta, MAX_LOG_TEXT_CHARS)
                                        + " respId=" + DuplexTimelineLogger.sanitizeToken(effRespId));
                    }
                    logTl(sessionEpoch, sessionId, "model_text_delta",
                            "type=" + DuplexTimelineLogger.sanitizeToken(type)
                                    + " seq=" + seq
                                    + " deltaLen=" + delta.length()
                                    + " textLen=" + curAssistantLen
                                    + " delta=" + DuplexTimelineLogger.quoteTruncate(delta, MAX_LOG_TEXT_CHARS)
                                    + " respId=" + DuplexTimelineLogger.sanitizeToken(effRespId));
                } else {
                    logTl(sessionEpoch, sessionId, "model_text_done",
                            "type=" + DuplexTimelineLogger.sanitizeToken(type)
                                    + " textLen=" + curAssistantLen
                                    + " text=" + DuplexTimelineLogger.quoteTruncate(assistantSnap, MAX_LOG_TEXT_CHARS)
                                    + " respId=" + DuplexTimelineLogger.sanitizeToken(effRespId));
                }
                return;
            }

            if (isAudioDelta) {
                if (bargeInMuted) {
                    boolean isNewResponse;
                    synchronized (textLock) {
                        isNewResponse = !respId.isEmpty() && !respId.equals(bargeInResponseId);
                        if (isNewResponse) {
                            currentResponseId = respId;
                            assistantTextBuf.setLength(0);
                        }
                    }
                    if (!isNewResponse) {
                        int dropped = bargeInDroppedPackets.incrementAndGet();
                        if (dropped == 1 || dropped % 20 == 0) {
                            logTl(sessionEpoch, sessionId, "downlink_rx_dropped",
                                    "reason=barge_in_muted count=" + dropped
                                            + " respId=" + DuplexTimelineLogger.sanitizeToken(respId));
                        }
                        return;
                    }
                    bargeInMuted = false;
                    logTl(sessionEpoch, sessionId, "barge_in_cleared",
                            "respId=" + DuplexTimelineLogger.sanitizeToken(respId));
                }
                toolCallPending = false;
                modelResponsePending = true;
                lastActivityElapsedMs = now;
                String b64 = msg.optString("delta", msg.optString("audio", ""));
                if (!b64.isEmpty()) {
                    byte[] pcm = Base64.decode(b64, Base64.DEFAULT);
                    if (pcm != null && pcm.length > 0) {
                        String effRespId;
                        synchronized (textLock) {
                            effRespId = respId.isEmpty() ? currentResponseId : respId;
                        }
                        boolean firstInSession = sessionFirstDownlinkRxLogged.compareAndSet(false, true);
                        String prevRxRespId = lastDownlinkRxRespId;
                        boolean newRespAudio = firstInSession
                                || prevRxRespId == null
                                || (!effRespId.isEmpty() && !effRespId.equals(prevRxRespId));
                        int respSeq;
                        if (newRespAudio) {
                            lastDownlinkRxRespId = effRespId;
                            respSeq = downlinkResponseSeq.incrementAndGet();
                            respDownlinkRxPackets.set(0);
                            respDownlinkRxBytes.set(0L);
                            lastDownlinkRxLogElapsedMs = now;
                        } else {
                            respSeq = downlinkResponseSeq.get();
                        }
                        int totalPktSeq = downlinkRxPackets.incrementAndGet();
                        long totalRxBytes = downlinkRxBytes.addAndGet(pcm.length);
                        int respPkt = respDownlinkRxPackets.incrementAndGet();
                        long respBytes = respDownlinkRxBytes.addAndGet(pcm.length);
                        enqueueDownlink(pcm);
                        int qBytes;
                        synchronized (downlinkQueueLock) {
                            qBytes = downlinkQueuedBytes;
                        }
                        if (newRespAudio) {
                            logTl(sessionEpoch, sessionId, "first_downlink_rx",
                                    "type=" + DuplexTimelineLogger.sanitizeToken(type)
                                            + " pcmBytes=" + pcm.length
                                            + " firstInSession=" + firstInSession
                                            + " respSeq=" + respSeq
                                            + " queuedBytes=" + qBytes
                                            + " respId=" + DuplexTimelineLogger.sanitizeToken(effRespId));
                        } else if (respPkt % DOWNLINK_RX_PACKET_INTERVAL == 0
                                || (now - lastDownlinkRxLogElapsedMs) >= DOWNLINK_RX_TIME_INTERVAL_MS) {
                            lastDownlinkRxLogElapsedMs = now;
                            logTl(sessionEpoch, sessionId, "downlink_rx",
                                    "seq=" + totalPktSeq
                                            + " respSeq=" + respSeq
                                            + " respPkt=" + respPkt
                                            + " pktBytes=" + pcm.length
                                            + " respBytes=" + respBytes
                                            + " totalRxBytes=" + totalRxBytes
                                            + " queuedBytes=" + qBytes
                                            + " respId=" + DuplexTimelineLogger.sanitizeToken(effRespId));
                        }
                    }
                }
                return;
            }

            // Do NOT flush AudioTrack on response.output_audio.done: let queued tail drain naturally
            // so speaking state clears cleanly after drain + 100ms hold without truncating audio.
            if (("response.done".equals(type) || "response.completed".equals(type)) && toolCallPending) {
                modelResponsePending = true;
                lastActivityElapsedMs = now;
                logTl(sessionEpoch, sessionId, "response_done_tool_pending",
                        "type=" + DuplexTimelineLogger.sanitizeToken(type)
                                + " name=" + DuplexTimelineLogger.sanitizeToken(pendingToolName)
                                + " callId=" + DuplexTimelineLogger.sanitizeToken(pendingToolCallId));
                return;
            }

            if ("response.output_audio.done".equals(type) || "response.audio.done".equals(type)
                    || "response.done".equals(type) || "response.completed".equals(type)) {
                if ("response.done".equals(type) || "response.completed".equals(type)) {
                    queueTelemetryEvent("turn_complete", "", new JSONObject().put("event_type", type));
                }
                modelResponsePending = false;
                lastActivityElapsedMs = now;
                lastDownlinkRxRespId = null;
                firstModelTextDeltaLogged.set(false);
                modelTextDeltaSeq.set(0);
                String effRespId;
                synchronized (textLock) {
                    effRespId = respId.isEmpty() ? currentResponseId : respId;
                }
                int qBytes;
                synchronized (downlinkQueueLock) {
                    qBytes = downlinkQueuedBytes;
                }
                logTl(sessionEpoch, sessionId, "response_done",
                        "type=" + DuplexTimelineLogger.sanitizeToken(type)
                                + " respId=" + DuplexTimelineLogger.sanitizeToken(effRespId)
                                + " respRxPkts=" + respDownlinkRxPackets.get()
                                + " respRxBytes=" + respDownlinkRxBytes.get()
                                + " totalRxBytes=" + downlinkRxBytes.get()
                                + " queuedBytes=" + qBytes
                                + " audioChunksPlayed=" + audioChunksPlayed.get()
                                + " audioBytesPlayed=" + audioBytesPlayed.get());
                return;
            }

            if ("error".equals(type)) {
                lastError = "server_error";
                Log.w(TAG, "duplex server error type=" + type);
                String errCode = "";
                String errType = "";
                String errMsg = "";
                JSONObject errObj = msg.optJSONObject("error");
                if (errObj != null) {
                    errCode = errObj.optString("code", "");
                    errType = errObj.optString("type", "");
                    errMsg = errObj.optString("message", "");
                } else {
                    errCode = msg.optString("code", "");
                    errMsg = msg.optString("message", "");
                }
                logTl(sessionEpoch, sessionId, "server_error",
                        "code=" + DuplexTimelineLogger.sanitizeToken(errCode)
                                + " errType=" + DuplexTimelineLogger.sanitizeToken(errType)
                                + " errMsg=" + DuplexTimelineLogger.quoteTruncate(errMsg, MAX_LOG_TEXT_CHARS));
                return;
            }

            if (isTextOrAsrDelta) {
                logTl(sessionEpoch, sessionId, "server_event",
                        "type=" + DuplexTimelineLogger.sanitizeToken(type)
                                + " unknownDelta=true"
                                + buildSafeServerEventFields(msg));
            }
        } catch (Throwable t) {
            Log.w(TAG, "duplex json parse failed", t);
            logTl(sessionEpoch, sessionId, "server_json_error",
                    "errClass=" + t.getClass().getSimpleName()
                            + " textLen=" + text.length());
        }
    }

    private static String buildSafeServerEventFields(JSONObject msg) {
        if (msg == null) {
            return "";
        }
        StringBuilder sb = new StringBuilder(96);
        String eventId = msg.optString("event_id", "");
        if (!eventId.isEmpty()) {
            sb.append(" eventId=").append(DuplexTimelineLogger.sanitizeToken(eventId));
        }
        String respId = extractResponseId(msg);
        if (!respId.isEmpty()) {
            sb.append(" respId=").append(DuplexTimelineLogger.sanitizeToken(respId));
        }
        String itemId = msg.optString("item_id", "");
        if (!itemId.isEmpty()) {
            sb.append(" itemId=").append(DuplexTimelineLogger.sanitizeToken(itemId));
        }
        String status = msg.optString("status", "");
        if (status.isEmpty()) {
            JSONObject respObj = msg.optJSONObject("response");
            if (respObj != null) {
                status = respObj.optString("status", "");
            }
        }
        if (!status.isEmpty()) {
            sb.append(" status=").append(DuplexTimelineLogger.sanitizeToken(status));
        }
        String role = msg.optString("role", "");
        if (!role.isEmpty()) {
            sb.append(" role=").append(DuplexTimelineLogger.sanitizeToken(role));
        }
        String name = msg.optString("name", "");
        if (!name.isEmpty()) {
            sb.append(" name=").append(DuplexTimelineLogger.sanitizeToken(name));
        }
        String callId = msg.optString("call_id", "");
        if (!callId.isEmpty()) {
            sb.append(" callId=").append(DuplexTimelineLogger.sanitizeToken(callId));
        }
        if (msg.has("audio_start_ms")) {
            sb.append(" audioStartMs=").append(msg.optLong("audio_start_ms", -1L));
        }
        if (msg.has("audio_end_ms")) {
            sb.append(" audioEndMs=").append(msg.optLong("audio_end_ms", -1L));
        }
        if (msg.has("delta")) {
            Object d = msg.opt("delta");
            if (d instanceof String) {
                sb.append(" deltaLen=").append(((String) d).length());
            }
        }
        if (msg.has("code")) {
            String code = msg.optString("code", "");
            if (!code.isEmpty()) {
                sb.append(" code=").append(DuplexTimelineLogger.sanitizeToken(code));
            }
        }
        JSONObject errObj = msg.optJSONObject("error");
        if (errObj != null) {
            String ec = errObj.optString("code", errObj.optString("type", ""));
            if (!ec.isEmpty()) {
                sb.append(" errCode=").append(DuplexTimelineLogger.sanitizeToken(ec));
            }
        }
        return sb.toString();
    }

    private static String extractResponseId(JSONObject msg) {
        String id = msg.optString("response_id", "");
        if (!id.isEmpty()) {
            return id;
        }
        JSONObject respObj = msg.optJSONObject("response");
        if (respObj != null) {
            return respObj.optString("id", "");
        }
        return "";
    }

    private void telemetryLoop(String origin, int epoch, long sessionId) {
        final String base = origin == null ? "" : origin.trim();
        while (!stopRequested && sessionId == currentSessionId && !Thread.currentThread().isInterrupted()) {
            if (!base.isEmpty()) {
                postTelemetry(base, epoch, false);
            }
            SystemClock.sleep(TELEMETRY_INTERVAL_MS);
        }
    }

    private void queueTelemetryEvent(String kind, String text, JSONObject meta) {
        if (kind == null || kind.isEmpty()) {
            return;
        }
        JSONObject ev = new JSONObject();
        try {
            ev.put("kind", kind);
            ev.put("text", text == null ? "" : text);
            JSONObject md = meta != null ? meta : new JSONObject();
            if (!md.has("provider")) {
                md.put("provider", "doubao_seeduplex");
            }
            ev.put("metadata", md);
            synchronized (telemetryEventsLock) {
                pendingTelemetryEvents.put(ev);
            }
        } catch (Throwable ignored) {
            // ignore telemetry event build failures
        }
    }

    private org.json.JSONArray drainTelemetryEvents() {
        synchronized (telemetryEventsLock) {
            if (pendingTelemetryEvents.length() <= 0) {
                return new org.json.JSONArray();
            }
            org.json.JSONArray copy = new org.json.JSONArray();
            for (int i = 0; i < pendingTelemetryEvents.length(); i++) {
                copy.put(pendingTelemetryEvents.opt(i));
            }
            while (pendingTelemetryEvents.length() > 0) {
                pendingTelemetryEvents.remove(0);
            }
            return copy;
        }
    }

    private void applyHostTelemetryCommands(org.json.JSONArray commands, int epoch, long sessionId) {
        if (commands == null) {
            return;
        }
        for (int i = 0; i < commands.length(); i++) {
            Object raw = commands.opt(i);
            if (!(raw instanceof JSONObject)) {
                continue;
            }
            JSONObject cmd = (JSONObject) raw;
            String type = cmd.optString("type", "");
            if (!"submit_tool_result".equals(type)) {
                continue;
            }
            String callId = cmd.optString("call_id", "").trim();
            String output = cmd.optString("output", "");
            String name = cmd.optString("name", "").trim();
            if (callId.isEmpty()) {
                logTl(epoch, sessionId, "tool_result_submit_skipped", "reason=missing_call_id");
                continue;
            }
            submitToolResultOnWs(callId, output, name, epoch, sessionId);
        }
    }

    private void submitToolResultOnWs(String callId, String output, String name, int epoch, long sessionId) {
        WebSocket ws = webSocket;
        if (ws == null) {
            return;
        }
        try {
            // Doubao Seeduplex v3 expects role=tool content items inside `items`
            // and does NOT support the OpenAI Realtime `response.create` event
            // (sending it closes the WS with "unknown event name:response.create").
            JSONObject contentItem = new JSONObject();
            contentItem.put("type", "input_text");
            contentItem.put("text", output == null ? "" : output);
            org.json.JSONArray content = new org.json.JSONArray();
            content.put(contentItem);
            JSONObject item = new JSONObject();
            item.put("call_id", callId);
            item.put("role", "tool");
            item.put("content", content);
            org.json.JSONArray items = new org.json.JSONArray();
            items.put(item);
            JSONObject create = new JSONObject();
            create.put("type", "conversation.item.create");
            create.put("event_id", "event_tool_" + UUID.randomUUID());
            create.put("items", items);
            boolean sent = ws.send(create.toString());
            lastActivityElapsedMs = SystemClock.elapsedRealtime();
            modelResponsePending = true;
            toolCallPending = true;
            logTl(epoch, sessionId, "tool_result_submitted",
                    "sent=" + sent
                            + " callId=" + DuplexTimelineLogger.sanitizeToken(callId)
                            + " outLen=" + (output == null ? 0 : output.length()));
        } catch (Throwable t) {
            logTl(epoch, sessionId, "tool_result_submit_failed",
                    "errClass=" + t.getClass().getSimpleName());
        }
    }

    private void postTelemetry(String origin, int epoch, boolean ended) {
        HttpURLConnection conn = null;
        try {
            JSONObject body = new JSONObject();
            body.put("mic_epoch", epoch);
            body.put("local_initiated", currentSessionLocalInitiated);
            body.put("mic_bytes_sent", micBytesSent.get());
            body.put("mic_frames_sent", micFramesSent.get());
            body.put("audio_bytes_played", audioBytesPlayed.get());
            body.put("audio_chunks_played", audioChunksPlayed.get());
            body.put("user_text", userText);
            body.put("assistant_text", assistantText);
            body.put("user_speech_seen", userSpeechSeen);
            body.put("running", !ended && active && wsReady);
            body.put("ready", !ended && wsReady);
            body.put("recording", !ended && active && hardwareActiveElapsedMs > 0L && !inputMuted);
            body.put("playing", !ended && isSpeakingNow());
            body.put("ended", ended);
            if (!endReason.isEmpty()) {
                body.put("end_reason", endReason);
            }
            body.put("orb_state", ended ? "idle" : computeOrbStateForTelemetry());
            if (!lastError.isEmpty()) {
                body.put("last_error", lastError);
            }
            org.json.JSONArray events = drainTelemetryEvents();
            if (events.length() > 0) {
                body.put("events", events);
            }
            byte[] raw = body.toString().getBytes(StandardCharsets.UTF_8);
            URL url = new URL(origin.replaceAll("/+$", "") + "/api/realtime/device/telemetry");
            conn = (HttpURLConnection) url.openConnection();
            conn.setConnectTimeout(1500);
            conn.setReadTimeout(2000);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/json");
            conn.setFixedLengthStreamingMode(raw.length);
            try (OutputStream os = conn.getOutputStream()) {
                os.write(raw);
            }
            int code = conn.getResponseCode();
            InputStream is = code >= 200 && code < 300 ? conn.getInputStream() : conn.getErrorStream();
            String respBody = "";
            if (is != null) {
                ByteArrayOutputStream buf = new ByteArrayOutputStream();
                byte[] drain = new byte[256];
                int n;
                while ((n = is.read(drain)) != -1) {
                    buf.write(drain, 0, n);
                }
                is.close();
                respBody = buf.toString(StandardCharsets.UTF_8.name());
            }
            if (code >= 200 && code < 300 && respBody != null && !respBody.isEmpty()) {
                try {
                    JSONObject parsed = new JSONObject(respBody);
                    applyHostTelemetryCommands(parsed.optJSONArray("commands"), epoch, currentSessionId);
                } catch (Throwable ignored) {
                    // ignore malformed host telemetry ack
                }
            }
            if (code < 200 || code >= 300) {
                conn.disconnect();
                int failNum = telemetryFailCount.incrementAndGet();
                if (ended || failNum == 1 || failNum % 10 == 0) {
                    logTl(epoch, currentSessionId, "telemetry_post_fail",
                            "httpCode=" + code + " ended=" + ended + " count=" + failNum);
                }
            } else if (ended) {
                logTl(epoch, currentSessionId, "telemetry_post_final",
                        "httpCode=" + code + " micFrames=" + micFramesSent.get()
                                + " audioBytes=" + audioBytesPlayed.get());
            }
        } catch (Throwable t) {
            int failNum = telemetryFailCount.incrementAndGet();
            if (ended || failNum == 1 || failNum % 10 == 0) {
                logTl(epoch, currentSessionId, "telemetry_post_fail",
                        "ended=" + ended
                                + " count=" + failNum
                                + " errClass=" + t.getClass().getSimpleName());
            }
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    private boolean isSpeakingNow() {
        if (!active || !wsReady || bargeInMuted) {
            return false;
        }
        final int queued;
        synchronized (downlinkQueueLock) {
            queued = downlinkQueuedBytes;
        }
        if (queued > 0) {
            return true;
        }
        return SystemClock.elapsedRealtime() < speakingHoldUntilElapsedMs;
    }

    private String computeOrbStateForTelemetry() {
        if (!active) {
            return "idle";
        }
        if (!wsReady) {
            return "listening";
        }
        if (isSpeakingNow()) {
            return "speaking";
        }
        if (modelResponsePending) {
            return "thinking";
        }
        return "listening";
    }

    static float computeSafeDownlinkGain(AudioManager am) {
        if (am == null) {
            return DEFAULT_FALLBACK_DOWNLINK_GAIN;
        }
        try {
            int max = am.getStreamMaxVolume(AudioManager.STREAM_MUSIC);
            int cur = am.getStreamVolume(AudioManager.STREAM_MUSIC);
            int savedMusic = LocalAudioGate.get().getSavedMusicSpeakerVolume(-1);
            if (savedMusic > 0) {
                // During realtime calls STREAM_MUSIC is temporarily zeroed to mute
                // stock XiaoAI prompts; keep scaling from the user's real volume.
                cur = savedMusic;
            }
            if (max <= 0) {
                max = am.getStreamMaxVolume(AudioManager.STREAM_VOICE_CALL);
                cur = am.getStreamVolume(AudioManager.STREAM_VOICE_CALL);
            }
            if (max <= 0) {
                return DEFAULT_FALLBACK_DOWNLINK_GAIN;
            }
            if (cur <= 0) {
                return 0.0f;
            }
            float ratio = Math.max(0.0f, Math.min(1.0f, (float) cur / (float) max));
            double db = -24.0 + 15.6 * ratio;
            float linear = (float) Math.pow(10.0, db / 20.0);
            if (linear < MIN_AUDIBLE_DOWNLINK_GAIN) {
                return MIN_AUDIBLE_DOWNLINK_GAIN;
            }
            if (linear > MAX_SAFE_DOWNLINK_GAIN) {
                return MAX_SAFE_DOWNLINK_GAIN;
            }
            return linear;
        } catch (Throwable ignored) {
            return DEFAULT_FALLBACK_DOWNLINK_GAIN;
        }
    }

    static void scalePcm16InPlace(byte[] pcm, int len, float gain) {
        if (pcm == null || len <= 1) {
            return;
        }
        int limit = Math.min(len, pcm.length) - (Math.min(len, pcm.length) % 2);
        if (gain <= 0.0f) {
            for (int i = 0; i < limit; i++) {
                pcm[i] = 0;
            }
            return;
        }
        if (gain >= 0.999f) {
            return;
        }
        for (int i = 0; i < limit; i += 2) {
            int sample = (short) ((pcm[i] & 0xFF) | ((pcm[i + 1] & 0xFF) << 8));
            int scaled = Math.round(sample * gain);
            if (scaled > 32767) {
                scaled = 32767;
            } else if (scaled < -32768) {
                scaled = -32768;
            }
            pcm[i] = (byte) (scaled & 0xFF);
            pcm[i + 1] = (byte) ((scaled >> 8) & 0xFF);
        }
    }

    private static int pcm16Peak(byte[] pcm, int len) {
        int peak = 0;
        int limit = len - (len % 2);
        for (int i = 0; i < limit; i += 2) {
            int sample = (short) ((pcm[i] & 0xFF) | ((pcm[i + 1] & 0xFF) << 8));
            int abs = sample >= 0 ? sample : -sample;
            if (abs > peak) {
                peak = abs;
            }
        }
        return peak;
    }

    private static void joinQuietly(Thread t, long timeoutMs) {
        if (t == null || t == Thread.currentThread()) {
            return;
        }
        t.interrupt();
        try {
            t.join(timeoutMs);
        } catch (InterruptedException ie) {
            Thread.currentThread().interrupt();
        }
    }

    private static String sanitizeEndpoint(String url) {
        if (url == null) {
            return "";
        }
        String trimmed = url.trim();
        int q = trimmed.indexOf('?');
        if (q >= 0) {
            trimmed = trimmed.substring(0, q);
        }
        int hash = trimmed.indexOf('#');
        if (hash >= 0) {
            trimmed = trimmed.substring(0, hash);
        }
        int schemeIdx = trimmed.indexOf("://");
        if (schemeIdx >= 0) {
            int authStart = schemeIdx + 3;
            int pathStart = trimmed.indexOf('/', authStart);
            int authEnd = pathStart >= 0 ? pathStart : trimmed.length();
            int atIdx = trimmed.lastIndexOf('@', authEnd - 1);
            if (atIdx >= authStart) {
                trimmed = trimmed.substring(0, authStart) + trimmed.substring(atIdx + 1);
            }
        }
        return trimmed;
    }

    private static String firstNonEmpty(String... values) {
        if (values == null) {
            return "";
        }
        for (String value : values) {
            if (value != null) {
                String trimmed = value.trim();
                if (!trimmed.isEmpty()) {
                    return trimmed;
                }
            }
        }
        return "";
    }

    private String firstDeclaredToolName() {
        String raw = currentLocalToolsJson;
        if (raw == null || raw.trim().isEmpty()) {
            return "";
        }
        try {
            Object parsed = MiniJson.parseValue(raw);
            if (!(parsed instanceof List)) {
                return "";
            }
            for (Object item : (List<?>) parsed) {
                if (item instanceof Map) {
                    @SuppressWarnings("unchecked")
                    Map<String, Object> tool = (Map<String, Object>) item;
                    String name = MiniJson.getString(tool, "name", "").trim();
                    if (!name.isEmpty()) {
                        return name;
                    }
                }
            }
        } catch (Throwable ignored) {
            // ignore malformed declared tools
        }
        return "";
    }
}

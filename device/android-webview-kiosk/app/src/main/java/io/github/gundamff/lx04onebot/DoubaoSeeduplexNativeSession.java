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

import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.Locale;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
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
                    maxMs
            );
        }
    }

    private static final DoubaoSeeduplexNativeSession INSTANCE = new DoubaoSeeduplexNativeSession();

    static DoubaoSeeduplexNativeSession get() {
        return INSTANCE;
    }

    private final OkHttpClient client = new OkHttpClient.Builder()
            .pingInterval(20, TimeUnit.SECONDS)
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(0, TimeUnit.MILLISECONDS)
            .build();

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
    private volatile boolean userSpeechSeen = false;

    private volatile int armedEpoch = 0;
    private volatile long currentSessionId = 0L;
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
    private String currentResponseId = "";
    private String bargeInResponseId = "";
    private volatile String lastError = "";
    private volatile String endReason = "";

    private DoubaoSeeduplexNativeSession() {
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
                if (epoch <= 0 || targetEpoch == armedEpoch) {
                    Log.i(TAG, "duplex single-flight already active epoch=" + armedEpoch);
                    return true;
                }
                Log.i(TAG, "duplex single-flight ignore start while active epoch="
                        + targetEpoch + " armed=" + armedEpoch);
                return false;
            }
            final long now = SystemClock.elapsedRealtime();
            if (lastStartElapsedMs > 0L && (now - lastStartElapsedMs) < START_DEBOUNCE_MS) {
                Log.i(TAG, "duplex debounce ignore start epoch=" + targetEpoch
                        + " deltaMs=" + (now - lastStartElapsedMs));
                return false;
            }
            sessionId = ++currentSessionId;
            armedEpoch = targetEpoch;
            active = true;
            stopRequested = false;
            wsReady = false;
            wsClosedOrFailed = false;
            inputMuted = false;
            bargeInMuted = false;
            modelResponsePending = false;
            userSpeechSeen = false;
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
        Log.i(TAG, "duplex start epoch=" + targetEpoch
                + " sid=" + sessionId
                + " settleMs=" + config.minSettleMs
                + " promptLen=" + config.systemPrompt.length()
                + " endpoint=" + sanitizeEndpoint(config.endpointUrl));
        return true;
    }

    void stop(int epoch) {
        final Thread toJoin;
        final int effectiveEpoch;
        synchronized (lifecycleLock) {
            if (active && epoch > 0 && epoch != armedEpoch) {
                Log.i(TAG, "duplex ignore stop epoch=" + epoch + " armed=" + armedEpoch);
                return;
            }
            effectiveEpoch = epoch > 0 ? epoch : armedEpoch;
            if (!active && (sessionThread == null || !sessionThread.isAlive())) {
                return;
            }
            if (endReason.isEmpty()) {
                endReason = "external_stop";
            }
            stopRequested = true;
            lastStartElapsedMs = 0L; // Explicit stop allows immediate deliberate redial.
            toJoin = sessionThread;
        }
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
    }

    void setInputMuted(boolean muted) {
        inputMuted = muted;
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
        if (wsReady && ws != null) {
            try {
                JSONObject payload = new JSONObject();
                payload.put("type", "response.cancel");
                ws.send(payload.toString());
            } catch (Throwable ignored) {
            }
        }
        synchronized (textLock) {
            bargeInResponseId = currentResponseId;
        }
        bargeInMuted = true;
        modelResponsePending = false;
        requestDownlinkFlush();
    }

    private void requestStopFromSession(long sessionId, String reason) {
        synchronized (lifecycleLock) {
            if (sessionId != currentSessionId) {
                return;
            }
            if (endReason.isEmpty() && reason != null && !reason.isEmpty()) {
                endReason = reason;
            }
            stopRequested = true;
        }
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
                return;
            }

            // Step 1 (Nabu lq0.java): Exclusive transient VOICE_COMMUNICATION AudioFocus BEFORE WS / mode switch.
            focusListener = focusChange -> {
                if (focusChange == AudioManager.AUDIOFOCUS_LOSS) {
                    Log.w(TAG, "duplex AUDIOFOCUS_LOSS -> stopping session epoch=" + epoch);
                    lastError = "audiofocus_loss";
                    requestStopFromSession(sessionId, "audiofocus_loss");
                }
            };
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
            if (focusResult != AudioManager.AUDIOFOCUS_REQUEST_GRANTED) {
                lastError = "audiofocus_denied";
                endReason = "audiofocus_denied";
                Log.w(TAG, "duplex abort: audio focus denied result=" + focusResult + " epoch=" + epoch);
                return;
            }
            focusGranted = true;
            Log.i(TAG, "duplex audio focus granted epoch=" + epoch);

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
                return;
            }

            // Enforce quiet settle floor while still in MODE_NORMAL (overlapped with WS handshake).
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
                    return;
                }
            }

            // Step 4 (Nabu el.java atomic order):
            // save route -> setMode(3) -> setSpeakerphoneOn -> AudioRecord(7) -> AEC -> AudioTrack(0, 24k).play() -> startRecording()
            savedMode = audioManager.getMode();
            savedSpeakerphone = audioManager.isSpeakerphoneOn();
            audioManager.setMode(AudioManager.MODE_IN_COMMUNICATION);
            callModeEntered = true;

            boolean useSpeakerphone = false;
            try {
                useSpeakerphone = !audioManager.isWiredHeadsetOn() && !audioManager.isBluetoothScoOn();
            } catch (Throwable t) {
                Log.w(TAG, "duplex route headset check failed", t);
            }
            try {
                audioManager.setSpeakerphoneOn(useSpeakerphone);
            } catch (Throwable t) {
                Log.w(TAG, "duplex setSpeakerphoneOn failed", t);
            }
            Log.i(TAG, "duplex call route entered savedMode=" + savedMode
                    + " speakerphone=" + useSpeakerphone + " epoch=" + epoch);

            // Open VOICE_COMMUNICATION (7) 16kHz mono PCM16 AudioRecord.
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
                return;
            }

            // Attach platform AEC before startRecording.
            if (AcousticEchoCanceler.isAvailable()) {
                try {
                    aec = AcousticEchoCanceler.create(recorder.getAudioSessionId());
                    if (aec != null) {
                        aec.setEnabled(true);
                        Log.i(TAG, "duplex AEC enabled session=" + recorder.getAudioSessionId());
                    }
                } catch (Throwable t) {
                    Log.w(TAG, "duplex AEC attach failed", t);
                }
            }

            // Pre-create & play 24kHz STREAM_VOICE_CALL AudioTrack BEFORE starting capture/downlink.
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
                return;
            }
            playerTrack.play();

            recorder.startRecording();
            if (recorder.getRecordingState() != AudioRecord.RECORDSTATE_RECORDING) {
                lastError = "audiorecord_start_failed";
                endReason = "audiorecord_start_failed";
                Log.e(TAG, "duplex AudioRecord startRecording failed state=" + recorder.getRecordingState());
                return;
            }
            final float initialDownlinkGain = computeSafeDownlinkGain(audioManager);
            Log.i(TAG, "duplex hardware active (rec+aec+24k_track) epoch=" + epoch
                    + " downlinkGain=" + String.format(Locale.US, "%.2f", initialDownlinkGain));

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
                        break;
                    }
                    if (!isSpeakingNow()
                            && !modelResponsePending
                            && (now - lastActivityElapsedMs) >= config.idleTimeoutMs) {
                        endReason = "idle_timeout";
                        Log.i(TAG, "duplex idle timeout reached epoch=" + epoch);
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
                try {
                    if (recorder.getRecordingState() == AudioRecord.RECORDSTATE_RECORDING) {
                        recorder.stop();
                    }
                } catch (Throwable ignored) {
                }
                try {
                    recorder.release();
                } catch (Throwable ignored) {
                }
            }

            if (aec != null) {
                try {
                    aec.release();
                } catch (Throwable ignored) {
                }
            }

            if (playerTrack != null) {
                try {
                    if (playerTrack.getPlayState() == AudioTrack.PLAYSTATE_PLAYING) {
                        playerTrack.pause();
                    }
                } catch (Throwable ignored) {
                }
                try {
                    playerTrack.flush();
                } catch (Throwable ignored) {
                }
                try {
                    playerTrack.release();
                } catch (Throwable ignored) {
                }
            }

            if (callModeEntered && audioManager != null) {
                try {
                    audioManager.setSpeakerphoneOn(savedSpeakerphone);
                } catch (Throwable t) {
                    Log.w(TAG, "duplex restore speakerphone failed", t);
                }
                try {
                    audioManager.setMode(savedMode);
                } catch (Throwable t) {
                    Log.e(TAG, "duplex restore audio mode failed savedMode=" + savedMode, t);
                }
                Log.i(TAG, "duplex call route restored mode=" + savedMode
                        + " speakerphone=" + savedSpeakerphone + " epoch=" + epoch);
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
                } catch (Throwable t) {
                    Log.w(TAG, "duplex abandon audio focus failed", t);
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
        }
    }

    private void runUplinkLoop(final AudioRecord recorder, final long sessionId) {
        final byte[] frame = new byte[INPUT_FRAME_BYTES];
        int offset = 0;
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
                lastError = "uplink_read_error";
                requestStopFromSession(sessionId, "uplink_read_error");
                return;
            }
            if (n < 0) {
                Log.w(TAG, "duplex uplink AudioRecord error code=" + n);
                lastError = "uplink_read_" + n;
                requestStopFromSession(sessionId, "uplink_read_error");
                return;
            }
            if (n == 0) {
                SystemClock.sleep(5L);
                continue;
            }
            offset += n;
            if (offset < INPUT_FRAME_BYTES) {
                SystemClock.sleep(5L);
                continue;
            }
            offset = 0;

            if (inputMuted) {
                continue;
            }
            WebSocket ws = webSocket;
            if (!wsReady || ws == null) {
                continue;
            }
            // Backpressure guard matching Nabu zk.java (128 KiB).
            if (ws.queueSize() >= MAX_WS_QUEUE_BYTES) {
                continue;
            }

            // Pure raw PCM16 uplink (zero soft gain). Track speech peak for activity/idle only.
            int peak = pcm16Peak(frame, INPUT_FRAME_BYTES);
            if (peak >= SPEECH_ACTIVITY_PEAK_THRESHOLD) {
                userSpeechSeen = true;
                lastActivityElapsedMs = SystemClock.elapsedRealtime();
            }

            try {
                JSONObject payload = new JSONObject();
                payload.put("type", "input_audio_buffer.append");
                payload.put("audio", Base64.encodeToString(frame, Base64.NO_WRAP));
                if (ws.send(payload.toString())) {
                    micBytesSent.addAndGet(INPUT_FRAME_BYTES);
                    micFramesSent.incrementAndGet();
                }
            } catch (Throwable t) {
                lastError = "append_failed";
            }
        }
    }

    private void runDownlinkLoop(
            final AudioTrack playerTrack,
            final AudioManager audioManager,
            final long sessionId
    ) {
        float downlinkGain = computeSafeDownlinkGain(audioManager);
        long lastGainCheckMs = SystemClock.elapsedRealtime();
        while (!stopRequested && !wsClosedOrFailed && sessionId == currentSessionId) {
            byte[] chunk = null;
            boolean doFlush = false;
            synchronized (downlinkQueueLock) {
                if (flushRequested) {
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
                    continue;
                }
            }

            if (doFlush) {
                speakingHoldUntilElapsedMs = 0L;
                try {
                    if (playerTrack.getPlayState() == AudioTrack.PLAYSTATE_PLAYING) {
                        playerTrack.pause();
                    }
                    playerTrack.flush();
                    playerTrack.play();
                } catch (Throwable t) {
                    Log.w(TAG, "duplex downlink flush failed", t);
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
                    lastError = "downlink_write_error";
                    requestStopFromSession(sessionId, "downlink_write_error");
                    return;
                }
                if (wrote < 0) {
                    Log.w(TAG, "duplex downlink AudioTrack write error code=" + wrote);
                    lastError = "downlink_write_" + wrote;
                    requestStopFromSession(sessionId, "downlink_write_error");
                    return;
                }
                if (wrote == 0) {
                    SystemClock.sleep(8L);
                    continue;
                }
                off += wrote;
                long now = SystemClock.elapsedRealtime();
                audioBytesPlayed.addAndGet(wrote);
                lastActivityElapsedMs = now;
                speakingHoldUntilElapsedMs = now + SPEAKING_HOLD_MS;
            }
            if (off >= chunk.length) {
                audioChunksPlayed.incrementAndGet();
            }
        }
    }

    private void enqueueDownlink(byte[] pcm) {
        if (pcm == null || pcm.length == 0 || stopRequested) {
            return;
        }
        synchronized (downlinkQueueLock) {
            while (downlinkQueuedBytes + pcm.length > MAX_DOWNLINK_QUEUE_BYTES
                    && !downlinkQueue.isEmpty()) {
                byte[] dropped = downlinkQueue.pollFirst();
                if (dropped != null) {
                    downlinkQueuedBytes = Math.max(0, downlinkQueuedBytes - dropped.length);
                }
            }
            downlinkQueue.addLast(pcm);
            downlinkQueuedBytes += pcm.length;
            downlinkQueueLock.notifyAll();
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
                        try {
                            ws.close(1000, "stale");
                        } catch (Throwable ignored) {
                        }
                        return;
                    }
                    webSocket = ws;
                }
                sendSessionCreate(ws, config);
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
        JSONObject root = new JSONObject();
        root.put("type", "session.create");
        root.put("session", session);
        return root;
    }

    private void sendSessionCreate(WebSocket ws, Config config) {
        try {
            ws.send(buildSessionCreatePayload(config).toString());
        } catch (Throwable t) {
            lastError = "session_create_failed";
            Log.w(TAG, "duplex session.create failed", t);
            wsClosedOrFailed = true;
            signalAllWaiters();
        }
    }

    private void handleServerJson(String text, long sessionId) {
        if (text == null || text.isEmpty()) {
            return;
        }
        try {
            JSONObject msg = new JSONObject(text);
            String type = msg.optString("type", "");
            long now = SystemClock.elapsedRealtime();

            if ("session.created".equals(type)) {
                wsReady = true;
                lastActivityElapsedMs = now;
                Log.i(TAG, "duplex ws session.created");
                signalAllWaiters();
                return;
            }
            if ("session.closed".equals(type) || "session.finished".equals(type)) {
                if (endReason.isEmpty()) {
                    endReason = type;
                }
                wsClosedOrFailed = true;
                Log.i(TAG, "duplex server ended session type=" + type);
                signalAllWaiters();
                return;
            }

            // Barge-in on new user speech start (Nabu dl.java).
            if ("input_audio_transcription.started".equals(type)
                    || "conversation.item.input_audio_transcription.started".equals(type)) {
                synchronized (textLock) {
                    userTextBuf.setLength(0);
                    bargeInResponseId = currentResponseId;
                }
                bargeInMuted = true;
                modelResponsePending = false;
                userSpeechSeen = true;
                lastActivityElapsedMs = now;
                requestDownlinkFlush();
                return;
            }

            if (type.contains("input_audio_transcription") || "asr.delta".equals(type)
                    || "asr.completed".equals(type)) {
                String delta = msg.optString("delta", "");
                String full = msg.optString("transcript", msg.optString("text", ""));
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
                }
                userSpeechSeen = true;
                lastActivityElapsedMs = now;
                return;
            }

            if ("response.canceled".equals(type) || "response.cancelled".equals(type)) {
                synchronized (textLock) {
                    bargeInResponseId = currentResponseId;
                }
                bargeInMuted = true;
                modelResponsePending = false;
                lastActivityElapsedMs = now;
                requestDownlinkFlush();
                return;
            }

            String respId = extractResponseId(msg);

            if ("response.created".equals(type) || "response.output_item.added".equals(type)) {
                synchronized (textLock) {
                    if (!respId.isEmpty() && !respId.equals(currentResponseId)) {
                        currentResponseId = respId;
                        assistantTextBuf.setLength(0);
                    }
                    if (!respId.isEmpty() && !respId.equals(bargeInResponseId)) {
                        bargeInMuted = false;
                    }
                }
                modelResponsePending = true;
                lastActivityElapsedMs = now;
                return;
            }

            if ("response.output_audio.started".equals(type) || "response.audio.started".equals(type)) {
                synchronized (textLock) {
                    if (!respId.isEmpty() && !respId.equals(currentResponseId)) {
                        currentResponseId = respId;
                        assistantTextBuf.setLength(0);
                    }
                }
                bargeInMuted = false;
                modelResponsePending = true;
                lastActivityElapsedMs = now;
                return;
            }

            if (type.contains("output_text") || type.contains("audio_transcript")
                    || type.contains("response.text")) {
                String delta = msg.optString("delta", "");
                String full = msg.optString("transcript", msg.optString("text", ""));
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
                }
                modelResponsePending = true;
                lastActivityElapsedMs = now;
                return;
            }

            if ("response.output_audio.delta".equals(type) || "response.audio.delta".equals(type)) {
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
                        return;
                    }
                    bargeInMuted = false;
                }
                modelResponsePending = true;
                lastActivityElapsedMs = now;
                String b64 = msg.optString("delta", msg.optString("audio", ""));
                if (!b64.isEmpty()) {
                    byte[] pcm = Base64.decode(b64, Base64.DEFAULT);
                    if (pcm != null && pcm.length > 0) {
                        enqueueDownlink(pcm);
                    }
                }
                return;
            }

            // Do NOT flush AudioTrack on response.output_audio.done: let queued tail drain naturally
            // so speaking state clears cleanly after drain + 100ms hold without truncating audio.
            if ("response.output_audio.done".equals(type) || "response.audio.done".equals(type)
                    || "response.done".equals(type) || "response.completed".equals(type)) {
                modelResponsePending = false;
                lastActivityElapsedMs = now;
                return;
            }

            if ("error".equals(type)) {
                lastError = "server_error";
                Log.w(TAG, "duplex server error type=" + type);
            }
        } catch (Throwable t) {
            Log.w(TAG, "duplex json parse failed", t);
        }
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

    private void postTelemetry(String origin, int epoch, boolean ended) {
        HttpURLConnection conn = null;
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
            body.put("running", !ended && active && wsReady);
            body.put("ready", !ended && wsReady);
            body.put("ended", ended);
            if (!endReason.isEmpty()) {
                body.put("end_reason", endReason);
            }
            body.put("orb_state", ended ? "idle" : computeOrbStateForTelemetry());
            if (!lastError.isEmpty()) {
                body.put("last_error", lastError);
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
            if (is != null) {
                byte[] drain = new byte[128];
                while (is.read(drain) != -1) {
                    // drain
                }
                is.close();
            }
            if (code < 200 || code >= 300) {
                conn.disconnect();
            }
        } catch (Throwable ignored) {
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
        int q = url.indexOf('?');
        return q > 0 ? url.substring(0, q) : url;
    }
}

package io.github.gundamff.lx04onebot;

import android.Manifest;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioRecord;
import android.media.AudioTrack;
import android.media.MediaPlayer;
import android.media.MediaRecorder;
import android.media.audiofx.AcousticEchoCanceler;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.SystemClock;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;
import android.util.Log;
import android.webkit.WebView;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.text.SimpleDateFormat;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Date;
import java.util.Locale;
import java.util.Scanner;

/**
 * After mode-2 wake, capture one utterance and send it to the host lx04-onebot server.
 *
 * Strategy:
 * 1. Log every lifecycle step under TAG "Lx04WakeSpeech" at Log.i so live diagnosis is never blind.
 * 2. Normalize serviceUrl to its origin (scheme://host:port) so /orb never prefixes /api/*.
 * 3. Prefer platform SpeechRecognizer when available and responsive (ready within 1.5s);
 *    automatically fall back to on-device AudioRecord (16kHz mono PCM WAV + adaptive VAD)
 *    -> POST /api/asr/chat when SpeechRecognizer is unavailable on LX04 or errors/hangs.
 * 4. Play returned TTS audio_url via MediaPlayer and update dual orb captions.
 */
public final class WakeSpeechHelper {
    public static final String TAG = "Lx04WakeSpeech";

    private static final int SAMPLE_RATE = 16000;
    private static final int FRAME_SAMPLES = 1600; // 100ms
    private static final int PRE_ROLL_FRAMES = 8;  // 800ms pre-roll so short commands are not clipped
    private static final int MAX_WAIT_NO_SPEECH_FRAMES = 90; // 9.0s
    private static final int SILENCE_STOP_FRAMES = 18; // 1.8s trailing silence (less aggressive cut)
    private static final int MIN_SPEECH_FRAMES_BEFORE_SILENCE_STOP = 6; // >= 600ms speech window before cut
    private static final int MAX_SPEECH_FRAMES = 100; // 10.0s
    private static final int MAX_ALL_PCM_BYTES = SAMPLE_RATE * 2 * 10; // 10.0s
    private static final long SETTLE_DELAY_MS = 35L;
    private static final long RETRY_SLEEP_MS = 80L;
    /**
     * Realtime retries the call-capture source while MiVpm keeps AudioIn.
     * 600 x 100ms covers a brief open failure. The loop stops when the uplink
     * is cancelled. There is no MIC fallback: a second MIC beside a live MiVpm
     * reads near-silence. Host sends input_audio_unmute only after PCM arrives.
     */
    private static final int REALTIME_MIC_OPEN_ATTEMPTS = 600;
    private static final long REALTIME_MIC_RETRY_SLEEP_MS = 100L;
    /** Mode 2 one-shot capture. Realtime must not use this list. */
    private static final int[] MODE2_AUDIO_SOURCES = new int[]{
            MediaRecorder.AudioSource.MIC,
            MediaRecorder.AudioSource.VOICE_RECOGNITION,
            MediaRecorder.AudioSource.DEFAULT
    };
    /**
     * Doubao realtime opens a new AudioRecord on VOICE_COMMUNICATION
     * (16 kHz, mono, PCM16). Before that recorder starts, the capture thread
     * switches the device to MODE_IN_COMMUNICATION and, when no wired headset
     * and no Bluetooth SCO are connected, turns the speakerphone on.
     * AcousticEchoCanceler is attached to this recorder's own session.
     * MiVpm keeps the wake mic. Downlink uses one local STREAM_VOICE_CALL AudioTrack.
     */
    private static final int[] REALTIME_CALL_AUDIO_SOURCES = new int[]{
            MediaRecorder.AudioSource.VOICE_COMMUNICATION
    };
    private static final int REALTIME_SPEAKER_SAMPLE_RATE = 24000;
    private static volatile boolean realtimeSpeakerActive = false;
    private static volatile int realtimeSpeakerSeq = 0;
    private static volatile String realtimeSpeakerEndpoint = null;
    private static volatile int realtimeSpeakerArmedEpoch = 0;
    private static volatile int realtimeSpeakerStoppedEpoch = 0;
    private static Thread realtimeSpeakerThread = null;
    private static AudioTrack realtimeSpeakerTrack = null;
    /** 20 ms PCM16 mono frames (Nabu/Doubao ``input_audio_buffer.append`` pacing). */
    private static final int REALTIME_MIC_FRAME_SAMPLES = 320;
    /** Keep ~3s of PCM while host returns 400 (session race); paced flush on first 2xx. */
    private static final int REALTIME_MIC_NOT_READY_BUFFER_FRAMES = 150;
    /** Poll interval while waiting for bridge call-route gate (MODE_IN_COMMUNICATION). */
    private static final long REALTIME_ROUTE_GATE_POLL_MS = 50L;
    private static final double VAD_MIN_THRESHOLD = 65.0;
    private static final double VAD_MAX_THRESHOLD = 900.0;
    private static final double VAD_NOISE_MULT = 1.9;
    private static final double VAD_LOW_GAIN_FLOOR_CUTOFF = 25.0;
    private static final double VAD_LOW_GAIN_MIN_RMS = 24.0;
    private static final double VAD_LOW_GAIN_NOISE_MULT = 2.4;
    private static final int VAD_LOW_GAIN_FRAME_PEAK = 120;
    private static final int VAD_INSTANT_PEAK_START = 180;
    private static final int FALLBACK_UPLOAD_MIN_PEAK = 80;
    private static final int FALLBACK_UPLOAD_SOFT_PEAK = 55;
    static final double QUALITY_MAX_ZCR_MEAN = 0.35;
    static final double QUALITY_MIN_ZCR_STD = 0.030;
    static final double QUALITY_MIN_DYN_RANGE = 2.2;
    private static final int NON_SPEECH_REJECT_PEAK_CEIL = 600;
    private static final long DUPLICATE_WAKE_DEBOUNCE_MS = 700L;
    private static final long SR_READY_TIMEOUT_MS = 1500L;

    private static SpeechRecognizer recognizer;
    private static MediaPlayer activePlayer;
    private static AudioManager activeAudioManager;
    private static AudioManager.OnAudioFocusChangeListener activeFocusListener;
    private static volatile boolean spectrumSyncActive = false;
    private static Thread spectrumSyncThread = null;
    private static Runnable pendingWatchdog;
    private static volatile boolean activeSession = false;
    private static volatile boolean levelMeterActive = false;
    private static Thread levelMeterThread = null;
    private static AudioRecord levelMeterRecord = null;
    private static volatile boolean realtimeMicActive = false;
    private static volatile int realtimeMicSeq = 0;
    private static volatile String realtimeMicEndpoint = null;
    /** Epoch currently (or last) armed. STOP with a different explicit epoch is ignored. */
    private static volatile int realtimeMicArmedEpoch = 0;
    /** Highest epoch explicitly disarmed. Exact-match START after stop is ignored; lower epochs reclaim after idle (bridge restart). */
    private static volatile int realtimeMicStoppedEpoch = 0;
    private static Thread realtimeMicThread = null;
    private static AudioRecord realtimeMicRecord = null;
    /** Application context captured when the uplink is armed. The capture thread reads it. */
    private static volatile Context realtimeMicContext;
    /**
     * Bridge clears this on arm. While false the uplink stays armed but does not call
     * {@link #enterRealtimeCallRoute()} or open VOICE_COMMUNICATION (avoids HAL fights
     * with native XiaoAI TTS still on the capture graph).
     */
    private static volatile boolean realtimeDuplexNative;
    private static volatile boolean realtimeCallRouteAllowed;
    /** True only while this process has switched the device into the call route. Capture thread only. */
    private static boolean realtimeCallRouteHeld;
    private static int realtimeSavedMode;
    private static boolean realtimeSavedSpeakerphone;
    private static AudioManager realtimeCallAudioManager;
    private static AcousticEchoCanceler realtimeMicAec;
    private static boolean realtimeCallRouteMissingLogged;
    private static volatile int sessionSeq = 0;
    private static long lastStartAtMs = 0L;

    public static int currentSessionSeq() {
        return sessionSeq;
    }

    public static boolean isActiveSession() {
        return activeSession;
    }

    private WakeSpeechHelper() {}

    static String extractOrigin(String rawUrl) {
        String candidate = (rawUrl == null || rawUrl.trim().isEmpty())
                ? BuildConfig.DEFAULT_UI_URL
                : rawUrl.trim();
        try {
            URL u = new URL(candidate);
            StringBuilder sb = new StringBuilder();
            sb.append(u.getProtocol()).append("://").append(u.getHost());
            if (u.getPort() > 0) {
                sb.append(':').append(u.getPort());
            }
            return sb.toString();
        } catch (Throwable ignored) {
            int scheme = candidate.indexOf("://");
            if (scheme > 0) {
                int slash = candidate.indexOf('/', scheme + 3);
                if (slash > 0) {
                    return candidate.substring(0, slash);
                }
            }
            return candidate.endsWith("/") ? candidate.substring(0, candidate.length() - 1) : candidate;
        }
    }

    private static boolean hasRecordAudioPermission(Context ctx) {
        if (ctx == null) return false;
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) return true;
        return ctx.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED;
    }

    public static synchronized void stop(Context ctx) {
        if (activeSession || recognizer != null || activePlayer != null) {
            Log.i(TAG, "stop() sessionSeq=" + sessionSeq + " active=" + activeSession);
        }
        sessionSeq++;
        activeSession = false;
        pendingWatchdog = null;
        stopLevelMeterOnly();
        stopRecognizerLocked();
        stopPlayerLocked();
    }

    /**
     * Immediately stop STREAM_ALARM MediaPlayer playback (e.g. Mode 3 barge-in) without
     * interrupting an active continuous Mode 3 realtime mic uplink stream.
     */
    public static synchronized void stopPlaybackOnly(Context ctx) {
        if (activePlayer != null || activeSession) {
            Log.i(TAG, "stopPlaybackOnly() sessionSeq=" + sessionSeq + " active=" + activeSession);
        }
        sessionSeq++;
        activeSession = false;
        stopPlayerLocked();
    }

    /**
     * Start continuous 16 kHz mono PCM16 capture and POST chunks to
     * /api/realtime/mic. The worker thread is created once and lives in this
     * process; arming it does not wait for the main looper. Official XiaoAI
     * defers {@code startForegroundService} until ASR ends, which is why the
     * bridge also arms through the speaker HTTP server.
     *
     * HTTP 400 means the host session is not accepting audio yet (or is between
     * epochs). The recorder stays open and retries. Only {@link #stopRealtimeMicUplink(int)}
     * releases the mic.
     */
    public static void ensureRealtimeMicWorker() {
        synchronized (WakeSpeechHelper.class) {
            if (realtimeMicThread != null && realtimeMicThread.isAlive()) {
                return;
            }
            final int seq = ++realtimeMicSeq;
            Thread worker = new Thread(() -> runRealtimeMicLoop(seq), "lx04-realtime-mic");
            worker.setDaemon(true);
            realtimeMicThread = worker;
            worker.start();
            Log.i(TAG, "realtime_mic worker ready seq=" + seq);
        }
    }

    public static boolean startRealtimeMicUplink(Context context, String serviceUrl) {
        return armRealtimeMicUplink(context, serviceUrl, 0);
    }

    public static boolean startRealtimeMicUplink(Context context, String serviceUrl, int epoch) {
        return armRealtimeMicUplink(context, serviceUrl, epoch);
    }

    /**
     * Arm on-device Doubao Seeduplex full-duplex engine (owns AudioFocus, MODE_IN_COMMUNICATION,
     * VOICE_COMMUNICATION AudioRecord + AEC, and pre-created 24k STREAM_VOICE_CALL AudioTrack).
     * Does NOT activate legacy runRealtimeMicLoop so there is a single owner of the call route.
     */
    public static boolean armRealtimeNativeDuplex(
            Context context,
            java.util.Map<String, Object> duplexBody,
            int epoch,
            ConversationOverlayHelper overlay
    ) {
        return armRealtimeNativeDuplex(context, duplexBody, epoch, overlay, null);
    }

    public static boolean armRealtimeNativeDuplex(
            Context context,
            java.util.Map<String, Object> duplexBody,
            int epoch,
            ConversationOverlayHelper overlay,
            Runnable onEndedExtra
    ) {
        final long armStartElapsed = SystemClock.elapsedRealtime();
        final int reqEp = epoch > 0 ? epoch : 1;
        if (context == null || duplexBody == null || duplexBody.isEmpty()) {
            Log.i(TAG, "realtime_duplex abort missing config");
            DuplexTimelineLogger.log(context, reqEp, 0L, "duplex_arm_abort", "reason=missing_config");
            return false;
        }
        if (!hasRecordAudioPermission(context)) {
            Log.i(TAG, "realtime_duplex abort RECORD_AUDIO permission missing");
            DuplexTimelineLogger.log(context, reqEp, 0L, "duplex_arm_abort", "reason=record_audio_permission_missing");
            return false;
        }
        DoubaoSeeduplexNativeSession.Config cfg;
        try {
            cfg = DoubaoSeeduplexNativeSession.Config.fromJson(duplexBody);
        } catch (Throwable t) {
            Log.i(TAG, "realtime_duplex abort invalid config: " + t.getMessage());
            DuplexTimelineLogger.log(context, reqEp, 0L, "duplex_arm_abort",
                    "reason=invalid_config errClass=" + t.getClass().getSimpleName());
            return false;
        }
        final Context app = context.getApplicationContext();
        final Context effCtx = app != null ? app : context;
        final int ep = epoch > 0 ? epoch : 1;
        DuplexTimelineLogger.log(effCtx, ep, 0L, "duplex_arm_received",
                "promptLen=" + cfg.systemPrompt.length()
                        + " hasSystemPrompt=" + (!cfg.systemPrompt.isEmpty())
                        + " settleMs=" + cfg.minSettleMs);
        synchronized (WakeSpeechHelper.class) {
            stopRecognizerLocked();
            realtimeDuplexNative = true;
            realtimeMicArmedEpoch = ep;
            realtimeMicEndpoint = null;
            realtimeMicActive = false;
            realtimeCallRouteAllowed = false;
            if (app != null) {
                realtimeMicContext = app;
            }
            WakeSpeechHelper.class.notifyAll();
        }
        stopLevelMeterOnly();
        stopRealtimeSpeakerDownlink(0);
        final boolean hadActiveDuplex = DoubaoSeeduplexNativeSession.get().isActive();
        LocalAudioGate.get().init(effCtx);
        LocalAudioGate.get().suppressRealtimeStreamsAsync("duplex_arm");
        boolean started = DoubaoSeeduplexNativeSession.get().start(
                effCtx,
                cfg,
                ep,
                overlay,
                () -> {
                    onRealtimeNativeDuplexEnded(ep);
                    if (onEndedExtra != null) {
                        try {
                            onEndedExtra.run();
                        } catch (Throwable ignored) {
                        }
                    }
                }
        );
        if (!started) {
            if (!hadActiveDuplex) {
                LocalAudioGate.get().restoreRealtimeStreamsAsync("duplex_arm_failed");
            }
            synchronized (WakeSpeechHelper.class) {
                if (!DoubaoSeeduplexNativeSession.get().isActive()) {
                    realtimeDuplexNative = false;
                }
            }
            DuplexTimelineLogger.log(effCtx, ep, DoubaoSeeduplexNativeSession.get().getCurrentSessionId(),
                    "duplex_arm_abort",
                    "reason=session_start_rejected armCostMs=" + Math.max(0L, SystemClock.elapsedRealtime() - armStartElapsed));
            return false;
        }
        final long sid = DoubaoSeeduplexNativeSession.get().getCurrentSessionId();
        final long armCostMs = Math.max(0L, SystemClock.elapsedRealtime() - armStartElapsed);
        Log.i(TAG, "realtime_duplex accept epoch=" + ep + " sid=" + sid + " armCostMs=" + armCostMs);
        DuplexTimelineLogger.log(effCtx, ep, sid, "duplex_accept",
                "armCostMs=" + armCostMs + " promptLen=" + cfg.systemPrompt.length());
        return true;
    }

    public static void stopRealtimeNativeDuplex(int epoch) {
        int ep;
        synchronized (WakeSpeechHelper.class) {
            ep = epoch > 0 ? epoch : realtimeMicArmedEpoch;
            if (epoch <= 0 || ep == realtimeMicArmedEpoch) {
                realtimeDuplexNative = false;
            }
            if (ep > realtimeMicStoppedEpoch) {
                realtimeMicStoppedEpoch = ep;
            }
            WakeSpeechHelper.class.notifyAll();
        }
        DuplexTimelineLogger.log(ep, DoubaoSeeduplexNativeSession.get().getCurrentSessionId(),
                "duplex_stop_req", "source=wake_speech_helper reqEpoch=" + epoch);
        DoubaoSeeduplexNativeSession.get().stop(epoch);
    }

    private static void onRealtimeNativeDuplexEnded(int epoch) {
        int armedSnap;
        if (!DoubaoSeeduplexNativeSession.get().isActive()) {
            LocalAudioGate.get().restoreRealtimeStreamsAsync("duplex_ended");
        }
        synchronized (WakeSpeechHelper.class) {
            armedSnap = realtimeMicArmedEpoch;
            if (realtimeDuplexNative && (epoch <= 0 || epoch == realtimeMicArmedEpoch)) {
                realtimeDuplexNative = false;
            }
            WakeSpeechHelper.class.notifyAll();
        }
        DuplexTimelineLogger.log(
                realtimeMicContext,
                epoch,
                DoubaoSeeduplexNativeSession.get().getCurrentSessionId(),
                "duplex_ended_cb",
                "armedEpoch=" + armedSnap + " nativeActive=" + realtimeDuplexNative
        );
    }

    public static boolean armRealtimeMicUplink(Context context, String serviceUrl, int epoch) {
        // Logged on the caller thread (HTTP worker or main). A blocked AudioRecord.open
        // stays on the capture thread, so this line is the delivery timestamp.
        Log.i(TAG, "realtime_mic accept epoch=" + epoch);
        if (context != null && !hasRecordAudioPermission(context)) {
            Log.i(TAG, "realtime_mic abort RECORD_AUDIO permission missing");
            return false;
        }
        final String origin = extractOrigin(serviceUrl);
        if (origin == null || origin.isEmpty()) {
            Log.i(TAG, "realtime_mic abort empty host origin");
            return false;
        }
        final String endpoint = origin + "/api/realtime/mic?rate=" + SAMPLE_RATE + "&channels=1&codec=pcm16";
        ensureRealtimeMicWorker();
        int armedEp = 0;
        synchronized (WakeSpeechHelper.class) {
            if (realtimeDuplexNative) {
                int reqEp = epoch > 0 ? epoch : realtimeMicArmedEpoch;
                Log.i(TAG, "realtime_mic ignore arm; native duplex active epoch=" + reqEp
                        + " armed=" + realtimeMicArmedEpoch);
                DuplexTimelineLogger.log(
                        context,
                        reqEp,
                        DoubaoSeeduplexNativeSession.get().getCurrentSessionId(),
                        "realtime_mic_arm_ignored",
                        "reason=native_duplex_active armedEpoch=" + realtimeMicArmedEpoch
                );
                return true;
            }
            realtimeDuplexNative = false;
            int ep = epoch;
            if (ep <= 0) {
                if (realtimeMicActive && realtimeMicArmedEpoch > 0) {
                    ep = realtimeMicArmedEpoch;
                } else if (realtimeMicStoppedEpoch > 0) {
                    // No epoch + already stopped: refuse anonymous re-arm.
                    Log.i(TAG, "realtime_mic ignore arm without epoch stopped=" + realtimeMicStoppedEpoch);
                    return false;
                } else {
                    ep = 1;
                }
            }
            if (realtimeMicActive) {
                // While capturing, only reject strictly older epochs (delayed START).
                if (ep < realtimeMicArmedEpoch) {
                    Log.i(TAG, "realtime_mic ignore stale arm epoch=" + ep
                            + " armed=" + realtimeMicArmedEpoch);
                    return false;
                }
            } else if (ep <= realtimeMicStoppedEpoch) {
                // Exact match: delayed START after this epoch was disarmed → ignore.
                // Lower than stopped: bridge likely restarted and reissued from 1 while
                // this process kept a higher stop waterline → reclaim and realign.
                if (ep == realtimeMicStoppedEpoch) {
                    Log.i(TAG, "realtime_mic ignore arm already stopped epoch=" + ep);
                    return false;
                }
                Log.i(TAG, "realtime_mic reclaim after idle epoch=" + ep
                        + " prev_stopped=" + realtimeMicStoppedEpoch);
                realtimeMicStoppedEpoch = Math.max(0, ep - 1);
            }
            // Same-epoch re-arm (delayed startForegroundService / keepalive) must NOT clear
            // an already-granted call_route allow — that was the 16–19s parked delay on 757e499.
            final boolean sameEpochReArm = realtimeMicActive && ep == realtimeMicArmedEpoch;
            if (context != null) {
                Context app = context.getApplicationContext();
                realtimeMicContext = app != null ? app : context;
            }
            realtimeMicArmedEpoch = ep;
            realtimeMicEndpoint = endpoint;
            realtimeMicActive = true;
            if (sameEpochReArm) {
                Log.i(TAG, "realtime_mic same-epoch re-arm keeps call_route allowed="
                        + realtimeCallRouteAllowed + " epoch=" + ep);
            } else {
                realtimeCallRouteAllowed = false;
            }
            armedEp = ep;
            WakeSpeechHelper.class.notifyAll();
        }
        if (!realtimeDuplexNative) {
            armRealtimeSpeakerDownlink(origin, armedEp);
        }
        return true;
    }

    /**
     * Gate when {@link #enterRealtimeCallRoute()} may run. The bridge sets {@code true} after
     * native wake ack / playback suppress, and {@code false} when native Speak reappears.
     */
    public static void setRealtimeCallRouteAllowed(boolean allowed, int epoch) {
        synchronized (WakeSpeechHelper.class) {
            if (epoch > 0 && realtimeMicActive && epoch != realtimeMicArmedEpoch) {
                Log.i(TAG, "realtime_mic ignore call_route allow=" + allowed + " epoch=" + epoch
                        + " armed=" + realtimeMicArmedEpoch);
                return;
            }
            realtimeCallRouteAllowed = allowed;
            Log.i(TAG, "realtime_mic call_route allowed=" + allowed + " epoch="
                    + (epoch > 0 ? epoch : realtimeMicArmedEpoch));
            WakeSpeechHelper.class.notifyAll();
        }
    }

    private static void ensureRealtimeSpeakerWorker() {
        synchronized (WakeSpeechHelper.class) {
            if (realtimeSpeakerThread != null && realtimeSpeakerThread.isAlive()) {
                return;
            }
            final int seq = ++realtimeSpeakerSeq;
            Thread worker = new Thread(() -> runRealtimeSpeakerLoop(seq), "lx04-realtime-speaker");
            worker.setDaemon(true);
            realtimeSpeakerThread = worker;
            worker.start();
            Log.i(TAG, "realtime_speaker worker ready seq=" + seq);
        }
    }

    private static void armRealtimeSpeakerDownlink(final String origin, final int epoch) {
        if (origin == null || origin.isEmpty()) {
            Log.i(TAG, "realtime_speaker abort empty host origin");
            return;
        }
        final String endpoint = origin + "/api/realtime/speaker?rate="
                + REALTIME_SPEAKER_SAMPLE_RATE + "&channels=1&codec=pcm16";
        ensureRealtimeSpeakerWorker();
        synchronized (WakeSpeechHelper.class) {
            int ep = epoch;
            if (ep <= 0) {
                ep = realtimeSpeakerArmedEpoch > 0 ? realtimeSpeakerArmedEpoch : 1;
            }
            if (realtimeSpeakerActive && epoch > 0 && epoch < realtimeSpeakerArmedEpoch) {
                Log.i(TAG, "realtime_speaker ignore stale arm epoch=" + epoch
                        + " armed=" + realtimeSpeakerArmedEpoch);
                return;
            }
            if (!realtimeSpeakerActive && ep <= realtimeSpeakerStoppedEpoch && ep == realtimeSpeakerStoppedEpoch) {
                Log.i(TAG, "realtime_speaker ignore arm already stopped epoch=" + ep);
                return;
            }
            realtimeSpeakerArmedEpoch = ep;
            realtimeSpeakerEndpoint = endpoint;
            realtimeSpeakerActive = true;
            WakeSpeechHelper.class.notifyAll();
        }
        Log.i(TAG, "realtime_speaker accept epoch=" + epoch + " endpoint=" + endpoint);
    }

    public static void stopRealtimeSpeakerDownlink() {
        stopRealtimeSpeakerDownlink(0);
    }

    public static void stopRealtimeSpeakerDownlink(int epoch) {
        synchronized (WakeSpeechHelper.class) {
            int ep = epoch > 0 ? epoch : realtimeSpeakerArmedEpoch;
            if (realtimeSpeakerActive && epoch > 0 && epoch != realtimeSpeakerArmedEpoch) {
                Log.i(TAG, "realtime_speaker ignore stop epoch=" + epoch
                        + " armed=" + realtimeSpeakerArmedEpoch);
                return;
            }
            boolean wasActive = realtimeSpeakerActive || realtimeSpeakerEndpoint != null;
            realtimeSpeakerActive = false;
            realtimeSpeakerEndpoint = null;
            if (ep > realtimeSpeakerStoppedEpoch) {
                realtimeSpeakerStoppedEpoch = ep;
            }
            WakeSpeechHelper.class.notifyAll();
            if (wasActive) {
                Log.i(TAG, "realtime_speaker stop requested epoch=" + ep);
            }
        }
    }

    private static AudioTrack openRealtimeSpeakerTrack() {
        final int streamType = AudioManager.STREAM_VOICE_CALL;
        final int channelConfig = AudioFormat.CHANNEL_OUT_MONO;
        final int audioFormat = AudioFormat.ENCODING_PCM_16BIT;
        int minBuf = AudioTrack.getMinBufferSize(
                REALTIME_SPEAKER_SAMPLE_RATE, channelConfig, audioFormat);
        if (minBuf <= 0) {
            minBuf = 4800;
        }
        final int bufSize = Math.max(4800, minBuf);
        AudioTrack track = new AudioTrack(
                streamType,
                REALTIME_SPEAKER_SAMPLE_RATE,
                channelConfig,
                audioFormat,
                bufSize,
                AudioTrack.MODE_STREAM);
        if (isRealtimeSpeakerTrackInitialized(track) && Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
            try {
                // Compensate LX04 STREAM_VOICE_CALL full-scale (0 dB) jump to avoid USB VBUS brownout.
                track.setVolume(0.30f);
            } catch (Throwable ignored) {}
        }
        return track;
    }

    private static boolean isRealtimeSpeakerTrackInitialized(AudioTrack track) {
        return track != null && track.getState() == AudioTrack.STATE_INITIALIZED;
    }

    private static boolean startRealtimeSpeakerPlayback(AudioTrack track) {
        if (!isRealtimeSpeakerTrackInitialized(track)) {
            Log.w(TAG, "realtime_speaker play skipped uninitialized state="
                    + (track == null ? "null" : track.getState()));
            return false;
        }
        try {
            if (track.getPlayState() != AudioTrack.PLAYSTATE_PLAYING) {
                track.play();
            }
            return true;
        } catch (Throwable t) {
            Log.w(TAG, "realtime_speaker play failed", t);
            return false;
        }
    }

    private static int writeRealtimeSpeakerPcm(AudioTrack track, byte[] buf, int offset, int length) {
        if (!isRealtimeSpeakerTrackInitialized(track)) {
            return -1;
        }
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                return track.write(buf, offset, length, AudioTrack.WRITE_BLOCKING);
            }
            return track.write(buf, offset, length);
        } catch (Throwable t) {
            Log.w(TAG, "realtime_speaker write failed", t);
            return -1;
        }
    }

    private static void flushRealtimeSpeakerTrack(AudioTrack track) {
        if (!isRealtimeSpeakerTrackInitialized(track)) {
            Log.w(TAG, "realtime_speaker flush skipped uninitialized state="
                    + (track == null ? "null" : track.getState()));
            return;
        }
        try {
            if (track.getPlayState() == AudioTrack.PLAYSTATE_PLAYING) {
                track.pause();
            }
            track.flush();
            startRealtimeSpeakerPlayback(track);
        } catch (Throwable t) {
            Log.w(TAG, "realtime_speaker flush failed", t);
        }
    }

    private static void releaseRealtimeSpeakerTrack(AudioTrack track) {
        if (track == null) {
            return;
        }
        try {
            if (track.getPlayState() == AudioTrack.PLAYSTATE_PLAYING) {
                track.stop();
            }
        } catch (Throwable ignored) {}
        try {
            track.release();
        } catch (Throwable ignored) {}
    }

    private static void runRealtimeSpeakerLoop(final int mySeq) {
        Log.i(TAG, "realtime_speaker worker loop seq=" + mySeq);
        AudioTrack track = null;
        try {
            while (mySeq == realtimeSpeakerSeq) {
                try {
                    final String endpoint;
                    synchronized (WakeSpeechHelper.class) {
                        endpoint = realtimeSpeakerEndpoint;
                        final boolean armed = realtimeSpeakerActive
                                && endpoint != null && !endpoint.isEmpty();
                        if (!armed) {
                            if (track != null) {
                                releaseRealtimeSpeakerTrack(track);
                                track = null;
                                if (realtimeSpeakerTrack != null) {
                                    realtimeSpeakerTrack = null;
                                }
                            }
                            try {
                                WakeSpeechHelper.class.wait(250L);
                            } catch (InterruptedException ignored) {
                            }
                            if (mySeq != realtimeSpeakerSeq) {
                                break;
                            }
                            continue;
                        }
                        if (track == null && !realtimeCallRouteHeld) {
                            try {
                                WakeSpeechHelper.class.wait(REALTIME_ROUTE_GATE_POLL_MS);
                            } catch (InterruptedException ignored) {
                            }
                            if (mySeq != realtimeSpeakerSeq) {
                                break;
                            }
                            continue;
                        }
                    }
                    if (track == null) {
                        AudioTrack opened = openRealtimeSpeakerTrack();
                        if (!isRealtimeSpeakerTrackInitialized(opened)) {
                            Log.w(TAG, "realtime_speaker track open uninitialized state="
                                    + (opened == null ? "null" : opened.getState())
                                    + " seq=" + mySeq);
                            releaseRealtimeSpeakerTrack(opened);
                            SystemClock.sleep(200L);
                            continue;
                        }
                        if (!startRealtimeSpeakerPlayback(opened)) {
                            releaseRealtimeSpeakerTrack(opened);
                            SystemClock.sleep(200L);
                            continue;
                        }
                        track = opened;
                        synchronized (WakeSpeechHelper.class) {
                            realtimeSpeakerTrack = track;
                        }
                        Log.i(TAG, "realtime_speaker track play seq=" + mySeq);
                    }
                    HttpURLConnection conn = null;
                    try {
                        URL url = new URL(endpoint);
                        conn = (HttpURLConnection) url.openConnection();
                        conn.setConnectTimeout(3000);
                        conn.setReadTimeout(15000);
                        conn.setRequestMethod("GET");
                        int code = conn.getResponseCode();
                        if (code < 200 || code >= 300) {
                            Log.w(TAG, "realtime_speaker pull failed code=" + code + " seq=" + mySeq);
                            SystemClock.sleep(200L);
                            continue;
                        }
                        byte[] buf = new byte[4096];
                        try (InputStream in = conn.getInputStream()) {
                            int n;
                            while ((n = in.read(buf)) > 0) {
                                synchronized (WakeSpeechHelper.class) {
                                    if (mySeq != realtimeSpeakerSeq
                                            || !realtimeSpeakerActive
                                            || realtimeSpeakerEndpoint == null) {
                                        break;
                                    }
                                }
                                if (!startRealtimeSpeakerPlayback(track)) {
                                    releaseRealtimeSpeakerTrack(track);
                                    synchronized (WakeSpeechHelper.class) {
                                        if (realtimeSpeakerTrack == track) {
                                            realtimeSpeakerTrack = null;
                                        }
                                    }
                                    track = null;
                                    break;
                                }
                                int offset = 0;
                                while (offset < n) {
                                    int wrote = writeRealtimeSpeakerPcm(track, buf, offset, n - offset);
                                    if (wrote <= 0) {
                                        releaseRealtimeSpeakerTrack(track);
                                        synchronized (WakeSpeechHelper.class) {
                                            if (realtimeSpeakerTrack == track) {
                                                realtimeSpeakerTrack = null;
                                            }
                                        }
                                        track = null;
                                        offset = n;
                                        break;
                                    }
                                    offset += wrote;
                                }
                                if (track == null) {
                                    break;
                                }
                            }
                        }
                        if (track != null) {
                            flushRealtimeSpeakerTrack(track);
                            Log.i(TAG, "realtime_speaker stream ended -> flush seq=" + mySeq);
                        }
                    } catch (Throwable t) {
                        Log.w(TAG, "realtime_speaker pull error seq=" + mySeq, t);
                        SystemClock.sleep(200L);
                    } finally {
                        if (conn != null) {
                            conn.disconnect();
                        }
                    }
                    synchronized (WakeSpeechHelper.class) {
                        if (!realtimeSpeakerActive || mySeq != realtimeSpeakerSeq) {
                            break;
                        }
                    }
                } catch (Throwable t) {
                    Log.e(TAG, "realtime_speaker loop iteration failed seq=" + mySeq, t);
                    if (track != null) {
                        releaseRealtimeSpeakerTrack(track);
                        synchronized (WakeSpeechHelper.class) {
                            if (realtimeSpeakerTrack == track) {
                                realtimeSpeakerTrack = null;
                            }
                        }
                        track = null;
                    }
                    SystemClock.sleep(200L);
                }
            }
        } finally {
            synchronized (WakeSpeechHelper.class) {
                if (realtimeSpeakerTrack == track) {
                    realtimeSpeakerTrack = null;
                }
            }
            releaseRealtimeSpeakerTrack(track);
            Log.i(TAG, "realtime_speaker stopped seq=" + mySeq);
        }
    }

    /**
     * Capture thread: opens the call-capture AudioRecord off the main looper and
     * keeps it across host 400s. MiVpm stays the owner of wake and arbitration.
     * The device stays in MODE_IN_COMMUNICATION only while this uplink is armed.
     * Parking, stop, and an abnormal exit restore the previous mode and speakerphone.
     */
    private static void runRealtimeMicLoop(final int myMicSeq) {
        Log.i(TAG, "realtime_mic worker loop seq=" + myMicSeq);
        AudioRecord rec = null;
        boolean capturePrepared = false;
        int consecutiveErrors = 0;
        int notReadyLogs = 0;
        int peakLogCounter = 0;
        int peakSeenMax = 0;
            ArrayDeque<byte[]> notReadyBuf = new ArrayDeque<>(REALTIME_MIC_NOT_READY_BUFFER_FRAMES + 2);
        try {
            while (myMicSeq == realtimeMicSeq) {
                final String endpoint = realtimeMicEndpoint;
                final boolean nativeDuplex = realtimeDuplexNative;
                final boolean armed = realtimeMicActive
                        && (nativeDuplex || (endpoint != null && !endpoint.isEmpty()));
                if (!armed) {
                    if (rec != null) {
                        parkRecorder(rec);
                        rec = null;
                        capturePrepared = false;
                        Log.i(TAG, "realtime_mic parked seq=" + myMicSeq);
                    }
                    // Standby must not keep MODE_IN_COMMUNICATION, including when open never succeeded.
                    leaveRealtimeCallRoute();
                    synchronized (WakeSpeechHelper.class) {
                        if (myMicSeq != realtimeMicSeq) {
                            return;
                        }
                        if (realtimeMicActive && realtimeMicEndpoint != null) {
                            continue;
                        }
                        try {
                            WakeSpeechHelper.class.wait(400L);
                        } catch (InterruptedException ie) {
                            Thread.currentThread().interrupt();
                        }
                    }
                    continue;
                }
                if (!capturePrepared) {
                    Log.i(TAG, "realtime_mic start seq=" + myMicSeq + " endpoint=" + endpoint);
                    synchronized (WakeSpeechHelper.class) {
                        stopRecognizerLocked();
                    }
                    stopLevelMeterOnly();
                    Log.i(TAG, "realtime_mic local capture released seq=" + myMicSeq);
                    capturePrepared = true;
                }
                if (!realtimeCallRouteAllowed) {
                    if (rec != null) {
                        parkRecorder(rec);
                        rec = null;
                        capturePrepared = false;
                        Log.i(TAG, "realtime_mic parked pending call_route seq=" + myMicSeq);
                    }
                    leaveRealtimeCallRoute();
                    synchronized (WakeSpeechHelper.class) {
                        if (myMicSeq != realtimeMicSeq) {
                            return;
                        }
                        try {
                            WakeSpeechHelper.class.wait(REALTIME_ROUTE_GATE_POLL_MS);
                        } catch (InterruptedException ie) {
                            Thread.currentThread().interrupt();
                        }
                    }
                    continue;
                }
                if (rec == null) {
                    enterRealtimeCallRoute();
                    rec = openAudioRecordWithRetryInternal(
                            () -> realtimeMicActive && myMicSeq == realtimeMicSeq,
                            "realtimeMic=" + myMicSeq,
                            REALTIME_MIC_OPEN_ATTEMPTS,
                            REALTIME_MIC_RETRY_SLEEP_MS,
                            REALTIME_CALL_AUDIO_SOURCES,
                            true
                    );
                    if (rec == null) {
                        if (!realtimeMicActive || myMicSeq != realtimeMicSeq) {
                            capturePrepared = false;
                            continue;
                        }
                        Log.e(TAG, "realtime_mic AudioRecord unavailable seq=" + myMicSeq);
                        SystemClock.sleep(REALTIME_MIC_RETRY_SLEEP_MS);
                        continue;
                    }
                    synchronized (WakeSpeechHelper.class) {
                        if (!realtimeMicActive || myMicSeq != realtimeMicSeq) {
                            AudioRecord drop = rec;
                            rec = null;
                            parkRecorder(drop);
                            capturePrepared = false;
                            continue;
                        }
                        realtimeMicRecord = rec;
                    }
                }
                int n;
                short[] frame;
                int captureRate;
                try {
                    captureRate = rec.getSampleRate() > 0 ? rec.getSampleRate() : SAMPLE_RATE;
                    int frameSamples = Math.max(
                            REALTIME_MIC_FRAME_SAMPLES,
                            (captureRate * REALTIME_MIC_FRAME_SAMPLES) / SAMPLE_RATE);
                    frame = new short[frameSamples];
                    n = rec.read(frame, 0, frame.length);
                } catch (Throwable readErr) {
                    Log.w(TAG, "realtime_mic read failed seq=" + myMicSeq + " " + readErr);
                    parkRecorder(rec);
                    rec = null;
                    SystemClock.sleep(REALTIME_MIC_RETRY_SLEEP_MS);
                    continue;
                }
                if (!realtimeMicActive || myMicSeq != realtimeMicSeq) {
                    continue;
                }
                if (n <= 0) {
                    SystemClock.sleep(20L);
                    continue;
                }
                byte[] pcmBytes = new byte[n * 2];
                for (int i = 0; i < n; i++) {
                    short s = frame[i];
                    pcmBytes[i * 2] = (byte) (s & 0xFF);
                    pcmBytes[i * 2 + 1] = (byte) ((s >> 8) & 0xFF);
                }
                if (captureRate != SAMPLE_RATE) {
                    pcmBytes = resamplePcm16Mono(pcmBytes, captureRate, SAMPLE_RATE);
                }
                int framePeak = 0;
                int limit = pcmBytes.length - (pcmBytes.length % 2);
                for (int i = 0; i < limit; i += 2) {
                    int sample = (short) ((pcmBytes[i] & 0xFF) | ((pcmBytes[i + 1] & 0xFF) << 8));
                    int abs = sample >= 0 ? sample : -sample;
                    if (abs > framePeak) framePeak = abs;
                }
                if (framePeak > peakSeenMax) peakSeenMax = framePeak;
                peakLogCounter++;
                if (peakLogCounter == 1 || peakLogCounter % 25 == 0) {
                    Log.i(TAG, "realtime_mic peak seq=" + myMicSeq
                            + " frame=" + peakLogCounter
                            + " peak=" + framePeak
                            + " max=" + peakSeenMax
                            + " samples=" + n);
                }
                int code = postRealtimeMicFrame(pcmBytes);
                if (code >= 200 && code < 300) {
                    consecutiveErrors = 0;
                    notReadyLogs = 0;
                    // Flush frames captured during host-not-ready race at realtime pace.
                    while (!notReadyBuf.isEmpty() && realtimeMicActive && myMicSeq == realtimeMicSeq) {
                        byte[] delayed = notReadyBuf.pollFirst();
                        if (delayed == null) {
                            break;
                        }
                        int delayedCode = postRealtimeMicFrame(delayed);
                        if (delayedCode < 200 || delayedCode >= 300) {
                            if (delayedCode == 400) {
                                notReadyBuf.addFirst(delayed);
                                break;
                            }
                            break;
                        }
                        SystemClock.sleep(20L);
                    }
                } else if (code == 400 || code == 503) {
                    // Session / duplex WS not up yet. Keep recording and retain recent PCM.
                    notReadyLogs++;
                    if (notReadyBuf.size() >= REALTIME_MIC_NOT_READY_BUFFER_FRAMES) {
                        notReadyBuf.pollFirst();
                    }
                    notReadyBuf.addLast(Arrays.copyOf(pcmBytes, pcmBytes.length));
                    if (notReadyLogs == 1 || notReadyLogs % 20 == 0) {
                        Log.i(TAG, "realtime_mic not ready code=" + code + " seq=" + myMicSeq
                                + " buffered=" + notReadyBuf.size());
                    }
                    SystemClock.sleep(20L);
                } else {
                    consecutiveErrors++;
                    if (consecutiveErrors == 1 || consecutiveErrors % 5 == 0) {
                        Log.w(TAG, "realtime_mic post failed code=" + code
                                + " streak=" + consecutiveErrors + " seq=" + myMicSeq);
                    }
                    SystemClock.sleep(80L);
                }
            }
        } catch (Throwable t) {
            Log.e(TAG, "realtime_mic loop failed seq=" + myMicSeq, t);
        } finally {
            if (rec != null) {
                parkRecorder(rec);
            }
            // Abnormal exit and worker replacement restore the route too.
            leaveRealtimeCallRoute();
            Log.i(TAG, "realtime_mic stopped seq=" + myMicSeq);
        }
    }

    /**
     * Save the current route, then switch the device to call mode before the
     * realtime recorder starts. Idempotent while the uplink stays armed.
     * Speakerphone is on only when neither a wired headset nor Bluetooth SCO is active.
     */
    private static void enterRealtimeCallRoute() {
        if (realtimeCallRouteHeld) {
            return;
        }
        Context context = realtimeMicContext;
        if (context == null) {
            if (!realtimeCallRouteMissingLogged) {
                realtimeCallRouteMissingLogged = true;
                Log.w(TAG, "realtime_mic call route skipped: no context");
            }
            return;
        }
        AudioManager am;
        try {
            am = (AudioManager) context.getSystemService(Context.AUDIO_SERVICE);
        } catch (Throwable t) {
            Log.w(TAG, "realtime_mic call route skipped: AudioManager", t);
            return;
        }
        if (am == null) {
            Log.w(TAG, "realtime_mic call route skipped: AudioManager null");
            return;
        }
        final int savedMode = am.getMode();
        final boolean savedSpeaker = am.isSpeakerphoneOn();
        realtimeSavedMode = savedMode;
        realtimeSavedSpeakerphone = savedSpeaker;
        realtimeCallAudioManager = am;
        try {
            am.setMode(AudioManager.MODE_IN_COMMUNICATION);
        } catch (Throwable t) {
            Log.e(TAG, "realtime_mic setMode MODE_IN_COMMUNICATION failed", t);
            return;
        }
        realtimeCallRouteHeld = true;
        realtimeCallRouteMissingLogged = false;
        boolean speakerphone = false;
        try {
            if (!am.isWiredHeadsetOn() && !am.isBluetoothScoOn()) {
                speakerphone = true;
            }
        } catch (Throwable t) {
            Log.w(TAG, "realtime_mic headset check failed", t);
        }
        try {
            am.setSpeakerphoneOn(speakerphone);
        } catch (Throwable t) {
            Log.w(TAG, "realtime_mic setSpeakerphoneOn failed", t);
        }
        Log.i(TAG, "realtime_mic call route MODE_IN_COMMUNICATION savedMode=" + savedMode
                + " speakerphone=" + speakerphone);
    }

    /**
     * Release the echo canceler, then restore the speakerphone and audio mode
     * saved when the call route was entered. Safe to call more than once.
     */
    private static void leaveRealtimeCallRoute() {
        releaseRealtimeAcousticEchoCanceler();
        if (!realtimeCallRouteHeld) {
            return;
        }
        realtimeCallRouteHeld = false;
        AudioManager am = realtimeCallAudioManager;
        realtimeCallAudioManager = null;
        final int savedMode = realtimeSavedMode;
        final boolean savedSpeaker = realtimeSavedSpeakerphone;
        if (am == null) {
            Log.w(TAG, "realtime_mic call route restore skipped: AudioManager null savedMode=" + savedMode);
            return;
        }
        try {
            am.setSpeakerphoneOn(savedSpeaker);
        } catch (Throwable t) {
            Log.w(TAG, "realtime_mic restore speakerphone failed", t);
        }
        try {
            am.setMode(savedMode);
        } catch (Throwable t) {
            Log.e(TAG, "realtime_mic restore mode failed savedMode=" + savedMode, t);
        }
        Log.i(TAG, "realtime_mic call route restored mode=" + savedMode
                + " speakerphone=" + savedSpeaker);
    }

    /** Enable the platform echo canceler on this recorder's session, before startRecording. */
    private static void attachRealtimeAcousticEchoCanceler(AudioRecord rec) {
        releaseRealtimeAcousticEchoCanceler();
        if (rec == null) {
            return;
        }
        if (!AcousticEchoCanceler.isAvailable()) {
            Log.i(TAG, "realtime_mic AcousticEchoCanceler unavailable");
            return;
        }
        AcousticEchoCanceler created = AcousticEchoCanceler.create(rec.getAudioSessionId());
        if (created == null) {
            Log.i(TAG, "realtime_mic AcousticEchoCanceler create returned null session="
                    + rec.getAudioSessionId());
            return;
        }
        try {
            created.setEnabled(true);
        } catch (Throwable t) {
            try {
                created.release();
            } catch (Throwable ignored) {
            }
            throw t;
        }
        realtimeMicAec = created;
        Log.i(TAG, "realtime_mic AcousticEchoCanceler enabled session=" + rec.getAudioSessionId());
    }

    private static void releaseRealtimeAcousticEchoCanceler() {
        AcousticEchoCanceler aec = realtimeMicAec;
        realtimeMicAec = null;
        if (aec == null) {
            return;
        }
        try {
            aec.release();
        } catch (Throwable ignored) {
        }
    }

    private static void parkRecorder(AudioRecord rec) {
        if (rec == null) {
            releaseRealtimeAcousticEchoCanceler();
            return;
        }
        synchronized (WakeSpeechHelper.class) {
            if (realtimeMicRecord == rec) {
                realtimeMicRecord = null;
            }
        }
        releaseRealtimeAcousticEchoCanceler();
        releaseAudioRecord(rec);
    }

    public static void stopRealtimeMicUplink() {
        stopRealtimeMicUplink(0);
    }

    public static void stopRealtimeMicUplink(int epoch) {
        final boolean stopNative;
        final int nativeStopEpoch;
        synchronized (WakeSpeechHelper.class) {
            int ep = epoch > 0 ? epoch : realtimeMicArmedEpoch;
            // Exact match when caller passes an epoch: a delayed STOP from a previous
            // bridge generation (e.g. stopped=3) must not kill a reclaimed armed=1.
            if (realtimeMicActive && epoch > 0 && epoch != realtimeMicArmedEpoch) {
                Log.i(TAG, "realtime_mic ignore stop epoch=" + epoch
                        + " armed=" + realtimeMicArmedEpoch);
                return;
            }
            if (realtimeMicActive && epoch <= 0 && ep > 0 && ep < realtimeMicArmedEpoch) {
                Log.i(TAG, "realtime_mic ignore stale stop epoch=" + ep
                        + " armed=" + realtimeMicArmedEpoch);
                return;
            }
            boolean wasActive = realtimeMicActive || realtimeMicEndpoint != null || realtimeDuplexNative;
            stopNative = realtimeDuplexNative || DoubaoSeeduplexNativeSession.get().isActive();
            nativeStopEpoch = epoch > 0 ? epoch : 0;
            realtimeMicActive = false;
            realtimeMicEndpoint = null;
            realtimeDuplexNative = false;
            realtimeCallRouteAllowed = false;
            if (ep > realtimeMicStoppedEpoch) {
                realtimeMicStoppedEpoch = ep;
            }
            WakeSpeechHelper.class.notifyAll();
            if (wasActive) {
                Log.i(TAG, "realtime_mic stop requested epoch=" + ep);
            }
        }
        if (stopNative) {
            DuplexTimelineLogger.log(
                    realtimeMicContext,
                    nativeStopEpoch > 0 ? nativeStopEpoch : realtimeMicArmedEpoch,
                    DoubaoSeeduplexNativeSession.get().getCurrentSessionId(),
                    "duplex_stop_req",
                    "source=stop_realtime_mic reqEpoch=" + epoch
            );
            DoubaoSeeduplexNativeSession.get().stop(nativeStopEpoch);
        }
        stopRealtimeSpeakerDownlink(epoch);
    }

    private static int postRealtimeMicFrame(byte[] pcmBytes) {
        final String postEndpoint = realtimeMicEndpoint;
        if (postEndpoint == null || postEndpoint.isEmpty()) {
            return 400;
        }
        return postRealtimeMicPcm(postEndpoint, pcmBytes);
    }

    private static void releaseAudioRecord(AudioRecord rec) {
        if (rec == null) {
            return;
        }
        try {
            if (rec.getRecordingState() == AudioRecord.RECORDSTATE_RECORDING) {
                rec.stop();
            }
        } catch (Throwable ignored) {}
        try {
            rec.release();
        } catch (Throwable ignored) {}
    }

    private static int postRealtimeMicPcm(final String endpoint, final byte[] pcmBytes) {
        if (pcmBytes == null || pcmBytes.length == 0) {
            return 200;
        }
        HttpURLConnection conn = null;
        try {
            URL url = new URL(endpoint);
            conn = (HttpURLConnection) url.openConnection();
            conn.setConnectTimeout(2000);
            conn.setReadTimeout(3000);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "application/octet-stream");
            conn.setFixedLengthStreamingMode(pcmBytes.length);
            try (OutputStream os = conn.getOutputStream()) {
                os.write(pcmBytes);
            }
            int code = conn.getResponseCode();
            try (InputStream is = (code >= 200 && code < 300) ? conn.getInputStream() : conn.getErrorStream()) {
                if (is != null) {
                    byte[] drain = new byte[256];
                    while (is.read(drain) != -1) {
                        // Drain response to keep HTTP keep-alive clean.
                    }
                }
            } catch (Throwable ignored) {}
            return code;
        } catch (Throwable t) {
            return -1;
        } finally {
            if (conn != null) {
                conn.disconnect();
            }
        }
    }

    /**
     * Clear dual orb captions in WebView without opening SpeechRecognizer or AudioRecord.
     * Used by Path B (asr_mode=official_intercept) where host bridge drives ASR from logcat.
     */
    public static void clearCaptionsOnly(
            final WebView webView,
            final Handler uiHandler,
            final String state,
            final String subtitle
    ) {
        eval(webView, uiHandler, state, subtitle, "");
    }


    /**
     * Path B listen-only AudioRecord: push live RMS to the orb left bars without ASR upload.
     * Safe alongside official cloud ASR (no SpeechRecognizer / no host STT).
     */
    public static synchronized void startLevelMeterOnly(
            final MainActivity activity,
            final WebView webView,
            final Handler uiHandler
    ) {
        stopLevelMeterOnly();
        levelMeterActive = true;
        levelMeterThread = new Thread(() -> {
            AudioRecord rec = null;
            try {
                Log.i(TAG, "level_meter start (official_intercept listen-only)");
                rec = openAudioRecordWithRetry(sessionSeq);
                if (rec == null) {
                    Log.e(TAG, "level_meter AudioRecord unavailable");
                    return;
                }
                levelMeterRecord = rec;
                // Avoid getBufferSizeInFrames (API 23+); LX04 WebView stack is older.
                short[] buf = new short[2048];
                double noiseFloor = 40.0;
                int calib = 0;
                while (levelMeterActive) {
                    int n = rec.read(buf, 0, buf.length);
                    if (n <= 0) {
                        try { Thread.sleep(10); } catch (InterruptedException ie) { break; }
                        continue;
                    }
                    double sq = 0.0;
                    for (int i = 0; i < n; i++) {
                        double s = buf[i];
                        sq += s * s;
                    }
                    double rms = Math.sqrt(sq / n);
                    if (calib < 8) {
                        noiseFloor = Math.min(noiseFloor, Math.max(8.0, rms));
                        calib++;
                    }
                    double denom = Math.max(80.0, 900.0 - noiseFloor);
                    float lvl = (float) Math.max(0.0, Math.min(1.0, (rms - noiseFloor * 0.6) / denom));
                    if (lvl < 0.03f) lvl = 0f;
                    updateWaveLevel(webView, uiHandler, lvl);
                }
            } catch (Throwable t) {
                Log.e(TAG, "level_meter failed", t);
            } finally {
                try {
                    if (rec != null) {
                        try { rec.stop(); } catch (Throwable ignored) {}
                        try { rec.release(); } catch (Throwable ignored) {}
                    }
                } catch (Throwable ignored) {}
                if (levelMeterRecord == rec) levelMeterRecord = null;
                Log.i(TAG, "level_meter stopped");
            }
        }, "lx04-level-meter");
        levelMeterThread.start();
    }

    public static synchronized void stopLevelMeterOnly() {
        levelMeterActive = false;
        AudioRecord rec = levelMeterRecord;
        levelMeterRecord = null;
        if (rec != null) {
            try { rec.stop(); } catch (Throwable ignored) {}
            try { rec.release(); } catch (Throwable ignored) {}
        }
        Thread t = levelMeterThread;
        levelMeterThread = null;
        if (t != null) {
            try { t.interrupt(); } catch (Throwable ignored) {}
        }
    }

    /**
     * Play a host-generated TTS audio_url via Android MediaPlayer without starting AudioRecord capture.
     * Used by Path B (asr_mode=official_intercept) when device_wake_bridge drives /api/chat.
     */
    public static synchronized void playExternalTts(
            final MainActivity activity,
            final WebView webView,
            final Handler uiHandler,
            final String serviceUrl,
            final String audioUrl,
            final String replyText,
            final String userText
    ) {
        if (audioUrl == null || audioUrl.trim().isEmpty()) {
            Log.i(TAG, "external_tts skipped: empty audioUrl");
            return;
        }
        stop(activity);
        final int mySession = ++sessionSeq;
        activeSession = true;
        final String origin = extractOrigin(serviceUrl);
        final String cleanedAudio = audioUrl.trim();
        final String safeReply = replyText != null ? replyText : "";
        final String safeUser = userText != null ? userText : "";
        Log.i(TAG, "external_tts start session=" + mySession + " origin=" + origin + " audio=" + cleanedAudio);
        if (!safeReply.isEmpty() || !safeUser.isEmpty()) {
            eval(webView, uiHandler, "speaking", safeReply, safeUser);
        }
        playTtsAudio(mySession, activity, webView, uiHandler, origin, cleanedAudio, safeReply, safeUser);
    }

    /**
     * Play host-generated TTS audio_url directly from KioskKeepAliveService without launching
     * any overlay Activity over PhoneBox (used in PhoneBox Page mode).
     */
    public static synchronized void playExternalTtsService(
            final Context context,
            final String serviceUrl,
            final String audioUrl
    ) {
        playExternalTtsService(context, serviceUrl, audioUrl, null);
    }

    /**
     * Service-mode STREAM_ALARM TTS playback with an optional completion/error callback
     * (used by proactive HTTP /v1/speak to restore idle state and audio policy cleanly).
     */
    public static synchronized boolean playExternalTtsService(
            final Context context,
            final String serviceUrl,
            final String audioUrl,
            final Runnable onFinished
    ) {
        if (audioUrl == null || audioUrl.trim().isEmpty()) {
            Log.i(TAG, "external_tts_service skipped: empty audioUrl");
            return false;
        }
        stop(context);
        final int mySession = ++sessionSeq;
        activeSession = true;
        final String origin = extractOrigin(serviceUrl);
        final String cleanedAudio = audioUrl.trim();
        Log.i(TAG, "external_tts start session=" + mySession + " origin=" + origin + " audio=" + cleanedAudio + " host=service");
        playTtsAudio(mySession, context, null, null, origin, cleanedAudio, "", "", onFinished);
        return true;
    }

    private static void stopRecognizerLocked() {
        try {
            if (recognizer != null) {
                recognizer.cancel();
                recognizer.destroy();
            }
        } catch (Throwable ignored) {
        }
        recognizer = null;
    }

    private static void stopSpectrumSyncLocked() {
        spectrumSyncActive = false;
        Thread t = spectrumSyncThread;
        spectrumSyncThread = null;
        if (t != null) {
            try {
                t.interrupt();
            } catch (Throwable ignored) {
            }
        }
    }

    private static void abandonAudioFocusLocked() {
        AudioManager am = activeAudioManager;
        AudioManager.OnAudioFocusChangeListener listener = activeFocusListener;
        activeAudioManager = null;
        activeFocusListener = null;
        if (am != null) {
            try {
                am.abandonAudioFocus(listener);
            } catch (Throwable ignored) {
            }
        }
    }

    private static void stopPlayerLocked() {
        stopSpectrumSyncLocked();
        try {
            if (activePlayer != null) {
                try {
                    if (activePlayer.isPlaying()) activePlayer.stop();
                } catch (Throwable ignored) {
                }
                activePlayer.release();
            }
        } catch (Throwable ignored) {
        }
        activePlayer = null;
        abandonAudioFocusLocked();
    }

    public static synchronized void start(
            final MainActivity activity,
            final WebView webView,
            final Handler uiHandler,
            final String serviceUrl
    ) {
        final long now = SystemClock.elapsedRealtime();
        if (activeSession && (now - lastStartAtMs) < DUPLICATE_WAKE_DEBOUNCE_MS) {
            Log.i(TAG, "start() debounced duplicate wake within " + (now - lastStartAtMs) + "ms");
            return;
        }
        stop(activity);
        final int mySession = ++sessionSeq;
        activeSession = true;
        lastStartAtMs = now;

        final String origin = extractOrigin(serviceUrl);
        final boolean permOk = hasRecordAudioPermission(activity);
        final boolean srAvail = SpeechRecognizer.isRecognitionAvailable(activity);
        Log.i(TAG, "start() session=" + mySession
                + " origin=" + origin
                + " recordAudioPerm=" + permOk
                + " srAvailable=" + srAvail);

        // Immediately clear BOTH #orbUserLine and #orbAiLine on fresh wake and clear server preview captions.
        eval(webView, uiHandler, "listening", "", "");
        postOrbStateAsync(mySession, origin, "listening", "我在听…", "", true, "");

        if (!permOk) {
            activeSession = false;
            Log.i(TAG, "RECORD_AUDIO permission missing; aborting capture");
            eval(webView, uiHandler, "error", "缺少麦克风权限，请授权 RECORD_AUDIO", "");
            postOrbStateAsync(mySession, origin, "error", "缺少麦克风权限，请授权 RECORD_AUDIO", "", false, "perm_missing");
            return;
        }

        if (!srAvail) {
            Log.i(TAG, "SpeechRecognizer unavailable on device -> starting AudioRecord fallback");
            startAudioRecordFallback(mySession, activity, webView, uiHandler, origin, "sr_unavailable");
            return;
        }

        uiHandler.post(() -> {
            if (mySession != sessionSeq) {
                return;
            }
            try {
                final boolean[] srReady = new boolean[]{false};
                final boolean[] srFinished = new boolean[]{false};

                final Runnable watchdog = () -> {
                    if (mySession != sessionSeq || srReady[0] || srFinished[0]) {
                        return;
                    }
                    srFinished[0] = true;
                    Log.i(TAG, "SpeechRecognizer ready timeout (" + SR_READY_TIMEOUT_MS
                            + "ms) -> switching to AudioRecord fallback");
                    synchronized (WakeSpeechHelper.class) {
                        stopRecognizerLocked();
                    }
                    startAudioRecordFallback(mySession, activity, webView, uiHandler, origin, "sr_timeout");
                };
                synchronized (WakeSpeechHelper.class) {
                    pendingWatchdog = watchdog;
                }
                uiHandler.postDelayed(watchdog, SR_READY_TIMEOUT_MS);

                recognizer = SpeechRecognizer.createSpeechRecognizer(activity);
                recognizer.setRecognitionListener(new RecognitionListener() {
                    @Override public void onReadyForSpeech(Bundle params) {
                        if (mySession != sessionSeq) return;
                        srReady[0] = true;
                        uiHandler.removeCallbacks(watchdog);
                        Log.i(TAG, "SpeechRecognizer onReadyForSpeech session=" + mySession);
                        eval(webView, uiHandler, "listening", "我在听…", "");
                    }
                    @Override public void onBeginningOfSpeech() {
                        Log.i(TAG, "SpeechRecognizer onBeginningOfSpeech session=" + mySession);
                    }
                    @Override public void onRmsChanged(float rmsdB) {
                        final float lvl = Math.max(0f, Math.min(1f, (rmsdB + 2f) / 10f));
                        updateWaveLevel(webView, uiHandler, lvl);
                    }
                    @Override public void onBufferReceived(byte[] buffer) {}
                    @Override public void onEndOfSpeech() {
                        Log.i(TAG, "SpeechRecognizer onEndOfSpeech session=" + mySession);
                    }
                    @Override public void onError(int error) {
                        uiHandler.removeCallbacks(watchdog);
                        if (mySession != sessionSeq || srFinished[0]) return;
                        srFinished[0] = true;
                        Log.i(TAG, "SpeechRecognizer onError=" + error + " (" + srErrorName(error)
                                + ") session=" + mySession + " -> falling back to AudioRecord");
                        synchronized (WakeSpeechHelper.class) {
                            stopRecognizerLocked();
                        }
                        if (error == SpeechRecognizer.ERROR_NO_MATCH
                                || error == SpeechRecognizer.ERROR_SPEECH_TIMEOUT) {
                            if (srReady[0]) {
                                activeSession = false;
                                Log.i(TAG, "SpeechRecognizer user-visible error=" + srErrorName(error) + " session=" + mySession);
                                eval(webView, uiHandler, "error", "没听清，请再说一次", "");
                                postOrbStateAsync(mySession, origin, "error", "没听清，请再说一次", "", false, "stt_empty");
                                return;
                            }
                        }
                        startAudioRecordFallback(mySession, activity, webView, uiHandler, origin, "sr_error_" + error);
                    }
                    @Override public void onResults(Bundle results) {
                        uiHandler.removeCallbacks(watchdog);
                        if (mySession != sessionSeq || srFinished[0]) return;
                        srFinished[0] = true;
                        ArrayList<String> list = results != null
                                ? results.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION) : null;
                        if (list == null || list.isEmpty() || list.get(0) == null || list.get(0).trim().isEmpty()) {
                            activeSession = false;
                            Log.i(TAG, "SpeechRecognizer onResults empty session=" + mySession);
                            eval(webView, uiHandler, "error", "没听清，请再说一次", "");
                            postOrbStateAsync(mySession, origin, "error", "没听清，请再说一次", "", false, "stt_empty");
                            return;
                        }
                        final String text = list.get(0).trim();
                        Log.i(TAG, "SpeechRecognizer onResults text=" + text);
                        eval(webView, uiHandler, "thinking", text, text);
                        postChat(mySession, activity, webView, uiHandler, origin, text);
                    }
                    @Override public void onPartialResults(Bundle partialResults) {
                        ArrayList<String> list = partialResults != null
                                ? partialResults.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION) : null;
                        if (list == null || list.isEmpty()) return;
                        String partial = list.get(0);
                        if (partial != null && !partial.trim().isEmpty()) {
                            Log.i(TAG, "SpeechRecognizer partial=" + partial);
                            eval(webView, uiHandler, "listening", partial, partial);
                        }
                    }
                    @Override public void onEvent(int eventType, Bundle params) {}
                });
                Intent ri = new Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH);
                ri.putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM);
                ri.putExtra(RecognizerIntent.EXTRA_LANGUAGE, "zh-CN");
                ri.putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true);
                ri.putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 3);
                Log.i(TAG, "SpeechRecognizer startListening session=" + mySession);
                recognizer.startListening(ri);
            } catch (Throwable t) {
                Log.e(TAG, "SpeechRecognizer start failed -> AudioRecord fallback", t);
                synchronized (WakeSpeechHelper.class) {
                    stopRecognizerLocked();
                }
                startAudioRecordFallback(mySession, activity, webView, uiHandler, origin, "sr_exception");
            }
        });
    }

    private static String srErrorName(int code) {
        switch (code) {
            case SpeechRecognizer.ERROR_NETWORK_TIMEOUT: return "NETWORK_TIMEOUT";
            case SpeechRecognizer.ERROR_NETWORK: return "NETWORK";
            case SpeechRecognizer.ERROR_AUDIO: return "AUDIO";
            case SpeechRecognizer.ERROR_SERVER: return "SERVER";
            case SpeechRecognizer.ERROR_CLIENT: return "CLIENT";
            case SpeechRecognizer.ERROR_SPEECH_TIMEOUT: return "SPEECH_TIMEOUT";
            case SpeechRecognizer.ERROR_NO_MATCH: return "NO_MATCH";
            case SpeechRecognizer.ERROR_RECOGNIZER_BUSY: return "RECOGNIZER_BUSY";
            case SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS: return "INSUFFICIENT_PERMISSIONS";
            default: return "UNKNOWN";
        }
    }

    private static String audioSourceName(int src) {
        switch (src) {
            case MediaRecorder.AudioSource.MIC: return "MIC";
            case MediaRecorder.AudioSource.VOICE_RECOGNITION: return "VOICE_RECOGNITION";
            case MediaRecorder.AudioSource.VOICE_COMMUNICATION: return "VOICE_COMMUNICATION";
            case MediaRecorder.AudioSource.DEFAULT: return "DEFAULT";
            default: return "SRC_" + src;
        }
    }

    private interface CaptureContinueCheck {
        boolean shouldContinue();
    }

    private static AudioRecord openAudioRecordWithRetry(int mySession) {
        return openAudioRecordWithRetryInternal(
                () -> mySession == sessionSeq,
                "session=" + mySession
        );
    }

    private static AudioRecord openAudioRecordWithRetryInternal(
            CaptureContinueCheck continueCheck,
            String label
    ) {
        return openAudioRecordWithRetryInternal(continueCheck, label, 5, RETRY_SLEEP_MS);
    }

    private static AudioRecord openAudioRecordWithRetryInternal(
            CaptureContinueCheck continueCheck,
            String label,
            int maxAttempts,
            long retrySleepMs
    ) {
        return openAudioRecordWithRetryInternal(
                continueCheck, label, maxAttempts, retrySleepMs, MODE2_AUDIO_SOURCES, false);
    }

    private static AudioRecord openAudioRecordWithRetryInternal(
            CaptureContinueCheck continueCheck,
            String label,
            int maxAttempts,
            long retrySleepMs,
            int[] sources,
            boolean communicationEchoCancel
    ) {
        // Mode 2 prefers MIC before VOICE_RECOGNITION: on LX04, aivs loopback can
        // distort or attenuate VOICE_RECOGNITION. Realtime passes its own list.
        int[] candidateRates = new int[]{SAMPLE_RATE, 48000, 44100};

        final long openStartMs = SystemClock.elapsedRealtime();
        for (int attempt = 0; attempt < maxAttempts; attempt++) {
            if (!continueCheck.shouldContinue()) return null;
            int[] ratesForAttempt = (attempt < 3) ? new int[]{SAMPLE_RATE} : candidateRates;
            for (int reqRate : ratesForAttempt) {
                int minBuf = AudioRecord.getMinBufferSize(
                        reqRate,
                        AudioFormat.CHANNEL_IN_MONO,
                        AudioFormat.ENCODING_PCM_16BIT
                );
                if (minBuf <= 0) {
                    minBuf = (reqRate / 10) * 4;
                }
                int bufBytes = Math.max(minBuf * 2, (reqRate / 10) * 4);

                for (int src : sources) {
                    AudioRecord rec = null;
                    try {
                        rec = new AudioRecord(
                                src,
                                reqRate,
                                AudioFormat.CHANNEL_IN_MONO,
                                AudioFormat.ENCODING_PCM_16BIT,
                                bufBytes
                        );
                        if (rec.getState() != AudioRecord.STATE_INITIALIZED) {
                            rec.release();
                            continue;
                        }
                        if (communicationEchoCancel) {
                            attachRealtimeAcousticEchoCanceler(rec);
                        }
                        rec.startRecording();
                        if (rec.getRecordingState() == AudioRecord.RECORDSTATE_RECORDING) {
                            int actualRate = rec.getSampleRate();
                            int actualCh = rec.getChannelCount();
                            Log.i(TAG, "AudioRecord opened " + label
                                    + " attempt=" + (attempt + 1)
                                    + " source=" + audioSourceName(src) + "(" + src + ")"
                                    + " requestedRate=" + reqRate
                                    + " actualRate=" + actualRate
                                    + " channels=" + actualCh
                                    + " bufBytes=" + bufBytes
                                    + " openMs=" + (SystemClock.elapsedRealtime() - openStartMs));
                            if (actualRate <= 0) {
                                Log.i(TAG, "AudioRecord invalid actualRate=" + actualRate + ", retrying next source");
                                try { rec.stop(); } catch (Throwable ignored) {}
                                if (communicationEchoCancel) {
                                    releaseRealtimeAcousticEchoCanceler();
                                }
                                rec.release();
                                continue;
                            }
                            if (actualRate != SAMPLE_RATE) {
                                Log.i(TAG, "AudioRecord rate mismatch actualRate=" + actualRate
                                        + " != " + SAMPLE_RATE + " (will resample to " + SAMPLE_RATE + ")");
                            }
                            return rec;
                        }
                        if (communicationEchoCancel) {
                            releaseRealtimeAcousticEchoCanceler();
                        }
                        rec.release();
                    } catch (Throwable t) {
                        Log.i(TAG, "AudioRecord open error source=" + audioSourceName(src)
                                + " reqRate=" + reqRate
                                + " attempt=" + (attempt + 1)
                                + " err=" + t.getMessage());
                        if (communicationEchoCancel) {
                            releaseRealtimeAcousticEchoCanceler();
                        }
                        if (rec != null) {
                            try { rec.release(); } catch (Throwable ignored) {}
                        }
                    }
                }
            }
            if (label.startsWith("realtimeMic=") && (attempt == 0 || (attempt + 1) % 10 == 0)) {
                Log.i(TAG, "realtime_mic waiting for mic " + label
                        + " attempt=" + (attempt + 1)
                        + " elapsedMs=" + (SystemClock.elapsedRealtime() - openStartMs));
            }
            SystemClock.sleep(retrySleepMs);
        }
        return null;
    }

    private static void startAudioRecordFallback(
            final int mySession,
            final MainActivity activity,
            final WebView webView,
            final Handler uiHandler,
            final String origin,
            final String reason
    ) {
        new Thread(() -> {
            AudioRecord rec = null;
            try {
                Log.i(TAG, "AudioRecord fallback start session=" + mySession
                        + " reason=" + reason
                        + " settleMs=" + SETTLE_DELAY_MS);
                eval(webView, uiHandler, "listening", "我在听…", "");
                // Minimal settle delay; openAudioRecordWithRetry retries quickly if mic is briefly busy.
                if (SETTLE_DELAY_MS > 0L) {
                    SystemClock.sleep(SETTLE_DELAY_MS);
                }
                if (mySession != sessionSeq) return;

                rec = openAudioRecordWithRetry(mySession);
                if (rec == null) {
                    activeSession = false;
                    Log.e(TAG, "AudioRecord unavailable after retries session=" + mySession);
                    eval(webView, uiHandler, "error", "无法打开麦克风录音", "");
                    postOrbStateAsync(mySession, origin, "error", "无法打开麦克风录音", "", false, "mic_unavailable");
                    return;
                }

                final int captureRate = rec.getSampleRate() > 0 ? rec.getSampleRate() : SAMPLE_RATE;
                final int frameSamples = Math.max(320, captureRate / 10); // 100ms at captureRate
                final int maxAllPcmBytes = captureRate * 2 * 10; // 10.0s at captureRate
                short[] frame = new short[frameSamples];
                ArrayDeque<byte[]> preRoll = new ArrayDeque<>(PRE_ROLL_FRAMES + 2);
                ByteArrayOutputStream speechPcm = new ByteArrayOutputStream(captureRate * 2 * 5);
                ByteArrayOutputStream allPcm = new ByteArrayOutputStream(captureRate * 2 * 6);

                double minRms = Double.POSITIVE_INFINITY;
                double rmsSum = 0.0;
                int peakAbs = 0;
                int totalFrames = 0;
                int loudStreak = 0;
                int silenceFrames = 0;
                int speechFrames = 0;
                boolean speechStarted = false;
                String stopReason = "no_speech";
                double lastThreshold = VAD_MIN_THRESHOLD;

                while (mySession == sessionSeq) {
                    int n = rec.read(frame, 0, frame.length);
                    if (n <= 0) {
                        Log.i(TAG, "AudioRecord read returned " + n + " session=" + mySession);
                        SystemClock.sleep(40L);
                        totalFrames++;
                        if (totalFrames >= MAX_WAIT_NO_SPEECH_FRAMES) {
                            stopReason = "read_timeout";
                            break;
                        }
                        continue;
                    }
                    totalFrames++;

                    long sampleSum = 0L;
                    for (int i = 0; i < n; i++) {
                        sampleSum += frame[i];
                    }
                    int dcOffset = (int) (sampleSum / n);

                    long sqSum = 0L;
                    int framePeak = 0;
                    byte[] pcmBytes = new byte[n * 2];
                    for (int i = 0; i < n; i++) {
                        short s = frame[i];
                        int centered = (int) s - dcOffset;
                        int abs = Math.abs(centered);
                        if (abs > framePeak) framePeak = abs;
                        if (abs > peakAbs) peakAbs = abs;
                        sqSum += (long) centered * (long) centered;
                        pcmBytes[i * 2] = (byte) (s & 0xFF);
                        pcmBytes[i * 2 + 1] = (byte) ((s >> 8) & 0xFF);
                    }
                    double rms = Math.sqrt((double) sqSum / n);
                    rmsSum += rms;
                    if (!speechStarted && rms > 0.5) {
                        minRms = Math.min(minRms, rms);
                    }
                    double effectiveMinRms = Double.isFinite(minRms) ? minRms : 15.0;
                    double threshold = Math.max(
                            VAD_MIN_THRESHOLD,
                            Math.min(VAD_MAX_THRESHOLD, effectiveMinRms * VAD_NOISE_MULT)
                    );
                    lastThreshold = threshold;

                    if (totalFrames == 5) {
                        Log.i(TAG, "AudioRecord calibrated session=" + mySession
                                + " frame=" + totalFrames
                                + " minRms=" + Math.round(effectiveMinRms)
                                + " threshold=" + Math.round(threshold)
                                + " peak=" + peakAbs);
                    }

                    double waveDenom = Math.max(400.0, threshold * 6.0);
                    float waveLvl = (float) Math.max(0.05, Math.min(1.0, (rms - effectiveMinRms * 0.5) / waveDenom));
                    updateWaveLevel(webView, uiHandler, waveLvl);

                    if (allPcm.size() < maxAllPcmBytes) {
                        allPcm.write(pcmBytes, 0, pcmBytes.length);
                    }

                    if (!speechStarted) {
                        preRoll.addLast(pcmBytes);
                        while (preRoll.size() > PRE_ROLL_FRAMES) {
                            preRoll.removeFirst();
                        }
                        boolean lowGainVoice = (effectiveMinRms < VAD_LOW_GAIN_FLOOR_CUTOFF)
                                && (rms >= Math.max(VAD_LOW_GAIN_MIN_RMS, effectiveMinRms * VAD_LOW_GAIN_NOISE_MULT)
                                || framePeak >= VAD_LOW_GAIN_FRAME_PEAK);
                        boolean frameLoud = (rms >= threshold) || lowGainVoice;
                        if (frameLoud) {
                            loudStreak++;
                        } else {
                            loudStreak = 0;
                        }
                        String triggerReason = null;
                        if (loudStreak >= 2) {
                            triggerReason = lowGainVoice && rms < threshold ? "low_gain_streak" : "loud_streak";
                        } else if (rms >= threshold * 1.35) {
                            triggerReason = "rms_spike";
                        } else if (framePeak >= VAD_INSTANT_PEAK_START) {
                            triggerReason = "peak_trigger";
                        }

                        if (triggerReason != null) {
                            speechStarted = true;
                            silenceFrames = 0;
                            Log.i(TAG, "AudioRecord speech start session=" + mySession
                                    + " frame=" + totalFrames
                                    + " reason=" + triggerReason
                                    + " rms=" + Math.round(rms)
                                    + " framePeak=" + framePeak
                                    + " minRms=" + Math.round(effectiveMinRms)
                                    + " threshold=" + Math.round(threshold));
                            for (byte[] b : preRoll) {
                                speechPcm.write(b, 0, b.length);
                            }
                            preRoll.clear();
                            speechFrames = 1;
                        } else if (totalFrames >= MAX_WAIT_NO_SPEECH_FRAMES) {
                            stopReason = "wait_timeout";
                            break;
                        }
                    } else {
                        speechPcm.write(pcmBytes, 0, pcmBytes.length);
                        speechFrames++;
                        double silenceThreshold = (effectiveMinRms < VAD_LOW_GAIN_FLOOR_CUTOFF)
                                ? Math.max(14.0, Math.min(threshold * 0.55, effectiveMinRms * 1.65))
                                : (threshold * 0.62);
                        if (rms < silenceThreshold && framePeak < 95) {
                            silenceFrames++;
                        } else {
                            silenceFrames = 0;
                        }
                        if (speechFrames >= MIN_SPEECH_FRAMES_BEFORE_SILENCE_STOP
                                && silenceFrames >= SILENCE_STOP_FRAMES) {
                            stopReason = "silence";
                            break;
                        }
                        if (speechFrames >= MAX_SPEECH_FRAMES) {
                            stopReason = "max_len";
                            break;
                        }
                    }
                }

                if (mySession != sessionSeq) {
                    Log.i(TAG, "AudioRecord session superseded session=" + mySession);
                    return;
                }

                double avgRms = totalFrames > 0 ? (rmsSum / totalFrames) : 0.0;
                double finalMinRms = Double.isFinite(minRms) ? minRms : 0.0;
                byte[] chosenPcm = speechStarted ? speechPcm.toByteArray() : allPcm.toByteArray();
                Log.i(TAG, "AudioRecord capture done session=" + mySession
                        + " stopReason=" + stopReason
                        + " speechStarted=" + speechStarted
                        + " totalFrames=" + totalFrames
                        + " speechFrames=" + speechFrames
                        + " minRms=" + Math.round(finalMinRms)
                        + " threshold=" + Math.round(lastThreshold)
                        + " peak=" + peakAbs
                        + " avgRms=" + Math.round(avgRms)
                        + " pcmBytes=" + chosenPcm.length);

                boolean pcmLongEnough = chosenPcm.length >= captureRate / 2;
                boolean lowVadAudible = (peakAbs >= FALLBACK_UPLOAD_MIN_PEAK)
                        || (peakAbs >= FALLBACK_UPLOAD_SOFT_PEAK
                        && avgRms >= Math.max(12.0, finalMinRms * 1.45));

                if (!pcmLongEnough || (!speechStarted && !lowVadAudible)) {
                    activeSession = false;
                    String abortWhy = !pcmLongEnough ? "pcm_too_short" : "below_noise_floor";
                    Log.i(TAG, "AudioRecord abort no audible speech detected reason=" + abortWhy
                            + " minRms=" + Math.round(finalMinRms)
                            + " threshold=" + Math.round(lastThreshold)
                            + " peak=" + peakAbs
                            + " avgRms=" + Math.round(avgRms)
                            + " pcmBytes=" + chosenPcm.length);
                    eval(webView, uiHandler, "error", "没听清，请再说一次", "");
                    postOrbStateAsync(mySession, origin, "error", "没听清，请再说一次", "", true, "stt_empty");
                    return;
                }

                if (captureRate != SAMPLE_RATE) {
                    int inBytes = chosenPcm.length;
                    chosenPcm = resamplePcm16Mono(chosenPcm, captureRate, SAMPLE_RATE);
                    Log.i(TAG, "AudioRecord resampled session=" + mySession
                            + " from=" + captureRate + " to=" + SAMPLE_RATE
                            + " inBytes=" + inBytes + " outBytes=" + chosenPcm.length);
                }

                SpeechQuality quality = analyzeSpeechQuality(chosenPcm, SAMPLE_RATE);
                Log.i(TAG, "AudioRecord quality session=" + mySession
                        + " likelySpeech=" + quality.likelySpeech
                        + " peak=" + quality.peak
                        + " rms=" + Math.round(quality.rms)
                        + " zcrMean=" + String.format(Locale.US, "%.4f", quality.zcrMean)
                        + " activeZcr=" + String.format(Locale.US, "%.4f", quality.activeZcr)
                        + " zcrStd=" + String.format(Locale.US, "%.4f", quality.zcrStd)
                        + " dynRange=" + String.format(Locale.US, "%.2f", quality.rmsDynamicRange));

                boolean highZcrNoise = (quality.activeZcr > QUALITY_MAX_ZCR_MEAN)
                        || (quality.zcrMean > QUALITY_MAX_ZCR_MEAN && !quality.likelySpeech);
                boolean rejectLowVadNoise = !speechStarted && (!quality.likelySpeech || highZcrNoise);
                boolean rejectLowPeakNonSpeech = !quality.likelySpeech && peakAbs < NON_SPEECH_REJECT_PEAK_CEIL;
                if (rejectLowVadNoise || rejectLowPeakNonSpeech) {
                    activeSession = false;
                    String abortWhy = highZcrNoise ? "high_zcr_noise" : "non_speech_low_peak";
                    Log.i(TAG, "AudioRecord abort no audible speech detected reason=" + abortWhy
                            + " speechStarted=" + speechStarted
                            + " likelySpeech=" + quality.likelySpeech
                            + " zcrMean=" + String.format(Locale.US, "%.4f", quality.zcrMean)
                            + " activeZcr=" + String.format(Locale.US, "%.4f", quality.activeZcr)
                            + " minRms=" + Math.round(finalMinRms)
                            + " threshold=" + Math.round(lastThreshold)
                            + " peak=" + peakAbs
                            + " avgRms=" + Math.round(avgRms)
                            + " pcmBytes=" + chosenPcm.length);
                    eval(webView, uiHandler, "error", "没听清，请再说一次", "");
                    postOrbStateAsync(mySession, origin, "error", "没听清，请再说一次", "", true, "stt_empty");
                    return;
                }

                // Avoid over-amplifying tonal hum or stationary noise.
                double appliedGain = quality.likelySpeech
                        ? normalizeQuietPcm16InPlace(chosenPcm)
                        : normalizeQuietPcm16InPlace(chosenPcm, 6.0, 6000.0);
                if (speechStarted) {
                    Log.i(TAG, "AudioRecord upload speechStarted=true reason=" + stopReason
                            + " likelySpeech=" + quality.likelySpeech
                            + " minRms=" + Math.round(finalMinRms)
                            + " threshold=" + Math.round(lastThreshold)
                            + " peak=" + peakAbs
                            + " avgRms=" + Math.round(avgRms)
                            + " gain=" + String.format(Locale.US, "%.1f", appliedGain)
                            + " pcmBytes=" + chosenPcm.length);
                } else {
                    Log.i(TAG, "AudioRecord upload despite low VAD peak=" + peakAbs
                            + " likelySpeech=" + quality.likelySpeech
                            + " minRms=" + Math.round(finalMinRms)
                            + " threshold=" + Math.round(lastThreshold)
                            + " avgRms=" + Math.round(avgRms)
                            + " gain=" + String.format(Locale.US, "%.1f", appliedGain)
                            + " pcmBytes=" + chosenPcm.length);
                }

                byte[] wav = wrapPcmAsWav(chosenPcm, SAMPLE_RATE, 1, 16);
                dumpDebugWav(activity, mySession, wav);
                eval(webView, uiHandler, "thinking", "正在识别语音…", "");
                postAudioChat(mySession, activity, webView, uiHandler, origin, wav);
            } catch (Throwable t) {
                activeSession = false;
                Log.e(TAG, "AudioRecord fallback failed", t);
                eval(webView, uiHandler, "error", "录音识别失败", "");
            } finally {
                if (rec != null) {
                    try {
                        if (rec.getRecordingState() == AudioRecord.RECORDSTATE_RECORDING) {
                            rec.stop();
                        }
                    } catch (Throwable ignored) {
                    }
                    try {
                        rec.release();
                    } catch (Throwable ignored) {
                    }
                }
            }
        }, "lx04-wake-audio-" + mySession).start();
    }

    static final class SpeechQuality {
        final boolean likelySpeech;
        final int peak;
        final double rms;
        final double zcrMean;
        final double activeZcr;
        final double zcrStd;
        final double rmsDynamicRange;

        SpeechQuality(boolean likelySpeech, int peak, double rms, double zcrMean, double activeZcr, double zcrStd, double rmsDynamicRange) {
            this.likelySpeech = likelySpeech;
            this.peak = peak;
            this.rms = rms;
            this.zcrMean = zcrMean;
            this.activeZcr = activeZcr;
            this.zcrStd = zcrStd;
            this.rmsDynamicRange = rmsDynamicRange;
        }
    }

    /**
     * Lightweight speech-vs-noise heuristic: real speech has low voiced ZCR and alternates
     * voiced/unvoiced segments (ZCR variance / RMS dynamic range), whereas quiet-room hiss/white noise
     * exhibits high ZCR (zcrMean > 0.35) and flat dynamics.
     */
    static SpeechQuality analyzeSpeechQuality(byte[] pcm, int sampleRate) {
        if (pcm == null || pcm.length < 64) {
            return new SpeechQuality(false, 0, 0.0, 0.0, 0.0, 0.0, 1.0);
        }
        int totalSamples = pcm.length / 2;
        long sum = 0L;
        for (int i = 0; i < totalSamples; i++) {
            short s = (short) (((pcm[i * 2 + 1]) << 8) | (pcm[i * 2] & 0xFF));
            sum += s;
        }
        int dc = (int) (sum / totalSamples);

        int subLen = Math.max(80, sampleRate / 50); // 20ms subframes
        int numSubs = totalSamples / subLen;
        if (numSubs < 2) {
            return new SpeechQuality(false, 0, 0.0, 0.0, 0.0, 0.0, 1.0);
        }

        double[] subRms = new double[numSubs];
        double[] subZcr = new double[numSubs];
        int peak = 0;
        long totalSq = 0L;

        for (int f = 0; f < numSubs; f++) {
            int start = f * subLen;
            long sq = 0L;
            int zc = 0;
            int prev = 0;
            for (int j = 0; j < subLen; j++) {
                int idx = start + j;
                int s = (short) (((pcm[idx * 2 + 1]) << 8) | (pcm[idx * 2] & 0xFF)) - dc;
                int abs = Math.abs(s);
                if (abs > peak) peak = abs;
                sq += (long) s * (long) s;
                if (j > 0 && ((s >= 0 && prev < 0) || (s < 0 && prev >= 0))) {
                    zc++;
                }
                prev = s;
            }
            totalSq += sq;
            subRms[f] = Math.sqrt((double) sq / subLen);
            subZcr[f] = (double) zc / (double) Math.max(1, subLen - 1);
        }

        double rms = Math.sqrt((double) totalSq / totalSamples);
        double zcrMean = 0.0;
        double energySum = 0.0;
        double weightedZcrSum = 0.0;
        for (int f = 0; f < numSubs; f++) {
            double z = subZcr[f];
            double e = subRms[f] * subRms[f];
            zcrMean += z;
            energySum += e;
            weightedZcrSum += e * z;
        }
        zcrMean /= numSubs;
        double activeZcr = energySum > 0.0 ? (weightedZcrSum / energySum) : zcrMean;
        double zcrVar = 0.0;
        for (double z : subZcr) {
            double d = z - zcrMean;
            zcrVar += d * d;
        }
        double zcrStd = Math.sqrt(zcrVar / numSubs);

        double[] sortedRms = Arrays.copyOf(subRms, numSubs);
        Arrays.sort(sortedRms);
        double p20 = sortedRms[Math.min(numSubs - 1, (int) (numSubs * 0.20))];
        double p95 = sortedRms[Math.min(numSubs - 1, (int) (numSubs * 0.95))];
        double dynRange = p95 / Math.max(1.0, p20);

        boolean highZcrNoise = (activeZcr > QUALITY_MAX_ZCR_MEAN)
                || (zcrMean > QUALITY_MAX_ZCR_MEAN
                && !(activeZcr <= 0.25 && dynRange >= 3.5 && peak >= 250));
        boolean likelySpeech = !highZcrNoise
                && ((zcrStd >= QUALITY_MIN_ZCR_STD) || (dynRange >= QUALITY_MIN_DYN_RANGE));
        return new SpeechQuality(likelySpeech, peak, rms, zcrMean, activeZcr, zcrStd, dynRange);
    }

    static byte[] resamplePcm16Mono(byte[] pcm, int srcRate, int dstRate) {
        if (pcm == null || pcm.length < 4 || srcRate <= 0 || dstRate <= 0 || srcRate == dstRate) {
            return pcm;
        }
        int inSamples = pcm.length / 2;
        double ratio = (double) srcRate / (double) dstRate;
        int outSamples = Math.max(1, (int) Math.round(inSamples / ratio));
        byte[] out = new byte[outSamples * 2];
        int lastIdx = inSamples - 1;

        for (int i = 0; i < outSamples; i++) {
            double pos = i * ratio;
            int idx = (int) pos;
            int val;
            if (idx >= lastIdx) {
                val = (short) (((pcm[lastIdx * 2 + 1]) << 8) | (pcm[lastIdx * 2] & 0xFF));
            } else {
                double frac = pos - idx;
                int s0 = (short) (((pcm[idx * 2 + 1]) << 8) | (pcm[idx * 2] & 0xFF));
                int s1 = (short) (((pcm[(idx + 1) * 2 + 1]) << 8) | (pcm[(idx + 1) * 2] & 0xFF));
                val = (int) Math.round(s0 + (s1 - s0) * frac);
            }
            if (val > 32767) val = 32767;
            else if (val < -32768) val = -32768;
            out[i * 2] = (byte) (val & 0xFF);
            out[i * 2 + 1] = (byte) ((val >> 8) & 0xFF);
        }
        return out;
    }

    private static void dumpDebugWav(Context ctx, int mySession, byte[] wav) {
        if (wav == null || wav.length < 44) return;
        String stamp = new SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(new Date());
        // 1. App external files dir (works on Android 8.1+ without WRITE_EXTERNAL_STORAGE).
        if (ctx != null) {
            try {
                File dir = ctx.getExternalFilesDir("asr_debug");
                if (dir != null) {
                    if (!dir.exists()) dir.mkdirs();
                    File latest = new File(dir, "last.wav");
                    writeBytesQuietly(latest, wav);
                    File archived = new File(dir, "asr_" + stamp + "_s" + mySession + ".wav");
                    writeBytesQuietly(archived, wav);
                    Log.i(TAG, "AudioRecord dumped wav path=" + latest.getAbsolutePath()
                            + " archive=" + archived.getName() + " bytes=" + wav.length);
                    pruneOldWavs(dir, 12);
                }
            } catch (Throwable t) {
                Log.i(TAG, "AudioRecord dump externalFiles skipped: " + t.getMessage());
            }
        }
        // 2. Best-effort /sdcard/lx04-asr/last.wav for quick adb pull.
        try {
            File sdDir = new File("/sdcard/lx04-asr");
            if (sdDir.exists() || sdDir.mkdirs()) {
                File sdLast = new File(sdDir, "last.wav");
                writeBytesQuietly(sdLast, wav);
                Log.i(TAG, "AudioRecord dumped sdcard wav path=" + sdLast.getAbsolutePath());
            }
        } catch (Throwable ignored) {
            // Expected if WRITE_EXTERNAL_STORAGE is not granted.
        }
    }

    private static void writeBytesQuietly(File file, byte[] data) throws Exception {
        try (FileOutputStream fos = new FileOutputStream(file)) {
            fos.write(data);
        }
    }

    private static void pruneOldWavs(File dir, int keepMax) {
        try {
            File[] files = dir.listFiles((d, name) -> name.startsWith("asr_") && name.endsWith(".wav"));
            if (files == null || files.length <= keepMax) return;
            Arrays.sort(files, (a, b) -> Long.compare(a.lastModified(), b.lastModified()));
            for (int i = 0; i < files.length - keepMax; i++) {
                //noinspection ResultOfMethodCallIgnored
                files[i].delete();
            }
        } catch (Throwable ignored) {
        }
    }

    /**
     * Remove DC offset and boost low-gain LX04 PCM16 audio so host STT (Windows SAPI / Whisper)
     * receives clear speech amplitude instead of -40dBFS recordings.
     */
    static double normalizeQuietPcm16InPlace(byte[] pcm) {
        return normalizeQuietPcm16InPlace(pcm, 80.0, 18000.0);
    }

    static double normalizeQuietPcm16InPlace(byte[] pcm, double maxGain, double targetPeak) {
        if (pcm == null || pcm.length < 4) return 1.0;
        int n = pcm.length / 2;
        long sum = 0L;
        for (int i = 0; i < n; i++) {
            int lo = pcm[i * 2] & 0xFF;
            int hi = pcm[i * 2 + 1];
            short s = (short) ((hi << 8) | lo);
            sum += s;
        }
        int dc = (int) (sum / n);
        int peak = 0;
        for (int i = 0; i < n; i++) {
            int lo = pcm[i * 2] & 0xFF;
            int hi = pcm[i * 2 + 1];
            int centered = (short) ((hi << 8) | lo) - dc;
            int abs = Math.abs(centered);
            if (abs > peak) peak = abs;
        }
        if (peak < 40 || peak >= 12000) {
            return 1.0;
        }
        double gain = Math.min(maxGain, targetPeak / (double) peak);
        if (gain <= 1.05) {
            return 1.0;
        }
        for (int i = 0; i < n; i++) {
            int lo = pcm[i * 2] & 0xFF;
            int hi = pcm[i * 2 + 1];
            int centered = (short) ((hi << 8) | lo) - dc;
            int scaled = (int) Math.round(centered * gain);
            if (scaled > 32767) scaled = 32767;
            else if (scaled < -32768) scaled = -32768;
            pcm[i * 2] = (byte) (scaled & 0xFF);
            pcm[i * 2 + 1] = (byte) ((scaled >> 8) & 0xFF);
        }
        return gain;
    }

    static byte[] wrapPcmAsWav(byte[] pcm, int sampleRate, int channels, int bitsPerSample) {
        int byteRate = sampleRate * channels * bitsPerSample / 8;
        int blockAlign = channels * bitsPerSample / 8;
        int dataLen = pcm.length;
        int chunkLen = 36 + dataLen;
        byte[] out = new byte[44 + dataLen];
        out[0] = 'R'; out[1] = 'I'; out[2] = 'F'; out[3] = 'F';
        writeLeInt(out, 4, chunkLen);
        out[8] = 'W'; out[9] = 'A'; out[10] = 'V'; out[11] = 'E';
        out[12] = 'f'; out[13] = 'm'; out[14] = 't'; out[15] = ' ';
        writeLeInt(out, 16, 16);
        writeLeShort(out, 20, 1); // PCM
        writeLeShort(out, 22, channels);
        writeLeInt(out, 24, sampleRate);
        writeLeInt(out, 28, byteRate);
        writeLeShort(out, 32, blockAlign);
        writeLeShort(out, 34, bitsPerSample);
        out[36] = 'd'; out[37] = 'a'; out[38] = 't'; out[39] = 'a';
        writeLeInt(out, 40, dataLen);
        System.arraycopy(pcm, 0, out, 44, dataLen);
        return out;
    }

    private static void writeLeInt(byte[] buf, int offset, int v) {
        buf[offset] = (byte) (v & 0xFF);
        buf[offset + 1] = (byte) ((v >> 8) & 0xFF);
        buf[offset + 2] = (byte) ((v >> 16) & 0xFF);
        buf[offset + 3] = (byte) ((v >> 24) & 0xFF);
    }

    private static void writeLeShort(byte[] buf, int offset, int v) {
        buf[offset] = (byte) (v & 0xFF);
        buf[offset + 1] = (byte) ((v >> 8) & 0xFF);
    }

    private static void updateWaveBands(WebView webView, Handler uiHandler, final float[] bands) {
        if (webView == null || uiHandler == null || bands == null || bands.length < 5) return;
        final String jsArr = String.format(
                Locale.US,
                "[%.3f,%.3f,%.3f,%.3f,%.3f]",
                bands[0], bands[1], bands[2], bands[3], bands[4]
        );
        uiHandler.post(() -> {
            if (webView == null) return;
            webView.evaluateJavascript(
                    "(function(){try{if(window.Lx04OrbWave&&typeof Lx04OrbWave.setExternalBands==='function'){"
                            + "Lx04OrbWave.setExternalBands(" + jsArr + ");}}catch(e){}})();",
                    null);
        });
    }

    private static void resetWaveQuiet(WebView webView, Handler uiHandler) {
        if (webView == null || uiHandler == null) return;
        uiHandler.post(() -> {
            if (webView == null) return;
            webView.evaluateJavascript(
                    "(function(){try{if(window.Lx04OrbWave&&typeof Lx04OrbWave.resetQuiet==='function'){"
                            + "Lx04OrbWave.resetQuiet();}}catch(e){}})();",
                    null);
        });
    }

    private static void postTtsDoneAsync(final String origin, final String audioUrl, final String reason) {
        if (origin == null || origin.isEmpty()) return;
        new Thread(() -> {
            HttpURLConnection conn = null;
            try {
                URL url = new URL(origin + "/api/orb/tts-done");
                conn = (HttpURLConnection) url.openConnection();
                conn.setConnectTimeout(2000);
                conn.setReadTimeout(2000);
                conn.setRequestMethod("POST");
                conn.setDoOutput(true);
                conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                JSONObject obj = new JSONObject();
                obj.put("audio_url", audioUrl == null ? "" : audioUrl);
                obj.put("reason", reason == null ? "tts_done" : reason);
                byte[] body = obj.toString().getBytes("UTF-8");
                try (OutputStream os = conn.getOutputStream()) {
                    os.write(body);
                }
                conn.getResponseCode();
            } catch (Throwable ignored) {
            } finally {
                if (conn != null) conn.disconnect();
            }
        }, "lx04-tts-done").start();
    }

    private static void startTtsSpectrumSync(
            final int mySession,
            final MediaPlayer player,
            final WebView webView,
            final Handler uiHandler,
            final String fullAudioUrl
    ) {
        if (webView == null || uiHandler == null || fullAudioUrl == null || !fullAudioUrl.contains("/api/audio/")) {
            return;
        }
        final String spectrumUrl = fullAudioUrl.split("\\?", 2)[0] + "/spectrum";
        synchronized (WakeSpeechHelper.class) {
            stopSpectrumSyncLocked();
            spectrumSyncActive = true;
            spectrumSyncThread = new Thread(() -> {
                HttpURLConnection conn = null;
                try {
                    URL url = new URL(spectrumUrl);
                    conn = (HttpURLConnection) url.openConnection();
                    conn.setConnectTimeout(2000);
                    conn.setReadTimeout(3000);
                    conn.setRequestMethod("GET");
                    if (conn.getResponseCode() < 200 || conn.getResponseCode() >= 300) {
                        return;
                    }
                    String body = readAll(conn.getInputStream());
                    JSONObject obj = new JSONObject(body);
                    int frameMs = Math.max(20, obj.optInt("frame_ms", 50));
                    JSONArray frames = obj.optJSONArray("frames");
                    if (frames == null || frames.length() == 0) {
                        return;
                    }
                    float[] bands = new float[5];
                    while (spectrumSyncActive && mySession == sessionSeq) {
                        boolean playing;
                        int posMs;
                        try {
                            playing = player.isPlaying();
                            posMs = playing ? player.getCurrentPosition() : -1;
                        } catch (Throwable ignored) {
                            break;
                        }
                        if (!playing || posMs < 0) {
                            break;
                        }
                        int idx = posMs / frameMs;
                        if (idx >= 0 && idx < frames.length()) {
                            JSONArray row = frames.optJSONArray(idx);
                            if (row != null && row.length() >= 5) {
                                for (int i = 0; i < 5; i++) {
                                    bands[i] = (float) Math.max(0.0, Math.min(1.0, row.optDouble(i, 0.0)));
                                }
                                updateWaveBands(webView, uiHandler, bands);
                            }
                        }
                        try {
                            Thread.sleep(frameMs);
                        } catch (InterruptedException ie) {
                            break;
                        }
                    }
                } catch (Throwable ignored) {
                } finally {
                    if (conn != null) conn.disconnect();
                    if (mySession == sessionSeq) {
                        resetWaveQuiet(webView, uiHandler);
                    }
                }
            }, "lx04-tts-spectrum-" + mySession);
            spectrumSyncThread.setDaemon(true);
            spectrumSyncThread.start();
        }
    }

    private static void updateWaveLevel(WebView webView, Handler uiHandler, final float lvl) {
        uiHandler.post(() -> {
            if (webView == null) return;
            // Drive Lx04OrbWave with a real 0..1 level — never decorative Math.random.
            webView.evaluateJavascript(
                    "(function(){try{"
                            + "if(window.Lx04OrbWave&&typeof Lx04OrbWave.setExternalLevel==='function'){"
                            + "Lx04OrbWave.setExternalLevel(" + lvl + ");return;}"
                            + "var w=document.getElementById('orbFallbackWave');if(!w)return;"
                            + "w.classList.remove('is-quiet');w.dataset.waveActive='true';w.dataset.waveSource='external';"
                            + "var bars=w.querySelectorAll('.fallback-wave-bar');"
                            + "var v=Math.max(0,Math.min(1," + lvl + "));"
                            + "for(var i=0;i<bars.length;i++){"
                            + "var h=(0.18+0.82*v)*(i===2?1: (i===1||i===3?0.75:0.55));"
                            + "bars[i].style.transform='scaleY('+h.toFixed(2)+')';"
                            + "}})();",
                    null);
        });
    }

    private static void postOrbStateAsync(
            final int mySession,
            final String origin,
            final String state,
            final String subtitle,
            final String userText,
            final boolean clearCaptions,
            final String turnSource
    ) {
        if (origin == null || origin.isEmpty()) return;
        new Thread(() -> {
            if (mySession != sessionSeq) return;
            HttpURLConnection conn = null;
            try {
                URL url = new URL(origin + "/api/orb/state");
                conn = (HttpURLConnection) url.openConnection();
                conn.setConnectTimeout(2000);
                conn.setReadTimeout(2000);
                conn.setRequestMethod("POST");
                conn.setDoOutput(true);
                conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                JSONObject obj = new JSONObject();
                obj.put("state", state == null ? "idle" : state);
                obj.put("subtitle", subtitle == null ? "" : subtitle);
                obj.put("user_text", userText == null ? "" : userText);
                if (clearCaptions) {
                    obj.put("clear_captions", true);
                }
                if (turnSource != null && !turnSource.isEmpty()) {
                    obj.put("turn_source", turnSource);
                }
                byte[] body = obj.toString().getBytes("UTF-8");
                try (OutputStream os = conn.getOutputStream()) {
                    os.write(body);
                }
                conn.getResponseCode();
            } catch (Throwable ignored) {
                // Best-effort sync with host preview state; never disrupt capture.
            } finally {
                if (conn != null) conn.disconnect();
            }
        }, "lx04-orb-sync-" + mySession).start();
    }

    private static void eval(WebView webView, Handler uiHandler, String state, String subtitle, String userLine) {
        if (webView == null) return;
        final String st = state == null ? "idle" : state.replace("'", "\\'");
        final String sub = safe(subtitle);
        final String user = safe(userLine);
        uiHandler.post(() -> webView.evaluateJavascript(
                "(function(){try{"
                        + "if(window.Lx04WebApp&&Lx04WebApp.setOrbState){Lx04WebApp.setOrbState('" + st + "','" + sub + "',{enteredNew:false});}"
                        + "var u=document.getElementById('orbUserLine');var a=document.getElementById('orbAiLine');"
                        + "if(u){if('" + user + "'){u.textContent='" + user + "';u.removeAttribute('hidden');}else{u.textContent='';u.setAttribute('hidden','');}}"
                        + "if(a){if('" + sub + "'){a.textContent='" + sub + "';a.removeAttribute('hidden');}else{a.textContent='';a.setAttribute('hidden','');}}"
                        + "}catch(e){}})();",
                null));
    }

    private static String safe(String s) {
        if (s == null) return "";
        return s.replace("\\", "\\\\").replace("'", "\\'").replace("\n", " ").replace("\r", "");
    }

    private static String readAll(InputStream in) {
        if (in == null) return "";
        try (Scanner sc = new Scanner(in, "UTF-8").useDelimiter("\\A")) {
            return sc.hasNext() ? sc.next() : "";
        }
    }

    private static void postAudioChat(
            final int mySession,
            final MainActivity activity,
            final WebView webView,
            final Handler uiHandler,
            final String origin,
            final byte[] wavBytes
    ) {
        HttpURLConnection conn = null;
        try {
            String endpoint = origin + "/api/asr/chat";
            Log.i(TAG, "postAudioChat start url=" + endpoint + " wavBytes=" + wavBytes.length);
            URL url = new URL(endpoint);
            conn = (HttpURLConnection) url.openConnection();
            conn.setConnectTimeout(8000);
            conn.setReadTimeout(90000);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "audio/wav");
            conn.setRequestProperty("X-Play-Host-Speaker", "false");
            conn.setFixedLengthStreamingMode(wavBytes.length);
            try (OutputStream os = conn.getOutputStream()) {
                os.write(wavBytes);
            }
            int code = conn.getResponseCode();
            String resp = readAll(code >= 200 && code < 300 ? conn.getInputStream() : conn.getErrorStream());
            handleChatHttpResult(mySession, activity, webView, uiHandler, origin, "postAudioChat", code, resp, "");
        } catch (Throwable t) {
            if (mySession == sessionSeq) activeSession = false;
            Log.e(TAG, "postAudioChat failed", t);
            eval(webView, uiHandler, "error", "语音请求失败：" + t.getMessage(), "");
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private static void postChat(
            final int mySession,
            final MainActivity activity,
            final WebView webView,
            final Handler uiHandler,
            final String origin,
            final String text
    ) {
        new Thread(() -> {
            HttpURLConnection conn = null;
            try {
                String endpoint = origin + "/api/chat";
                Log.i(TAG, "postChat start url=" + endpoint + " text=" + text);
                URL url = new URL(endpoint);
                conn = (HttpURLConnection) url.openConnection();
                conn.setConnectTimeout(8000);
                conn.setReadTimeout(90000);
                conn.setRequestMethod("POST");
                conn.setDoOutput(true);
                conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                byte[] body = ("{\"text\":" + JSONObject.quote(text) + ",\"play_on_host_speaker\":false}").getBytes("UTF-8");
                try (OutputStream os = conn.getOutputStream()) {
                    os.write(body);
                }
                int code = conn.getResponseCode();
                String resp = readAll(code >= 200 && code < 300 ? conn.getInputStream() : conn.getErrorStream());
                handleChatHttpResult(mySession, activity, webView, uiHandler, origin, "postChat", code, resp, text);
            } catch (Throwable t) {
                if (mySession == sessionSeq) activeSession = false;
                Log.e(TAG, "postChat failed", t);
                eval(webView, uiHandler, "error", "请求失败：" + t.getMessage(), text);
            } finally {
                if (conn != null) conn.disconnect();
            }
        }, "lx04-wake-chat-" + mySession).start();
    }

    private static void handleChatHttpResult(
            final int mySession,
            final MainActivity activity,
            final WebView webView,
            final Handler uiHandler,
            final String origin,
            final String op,
            final int code,
            final String resp,
            final String fallbackUserText
    ) {
        if (code < 200 || code >= 300) {
            String errMsg = "HTTP " + code;
            try {
                JSONObject o = new JSONObject(resp);
                String e = o.optString("error", "");
                if (!e.isEmpty()) errMsg = e;
            } catch (Throwable ignored) {
                if (resp != null && !resp.trim().isEmpty()) {
                    errMsg = resp.trim().substring(0, Math.min(120, resp.trim().length()));
                }
            }
            Log.e(TAG, op + " HTTP error code=" + code + " error=" + errMsg);
            if (mySession == sessionSeq) activeSession = false;
            eval(webView, uiHandler, "error", errMsg, fallbackUserText);
            return;
        }

        boolean handled = true;
        String userText = fallbackUserText;
        String reply = "";
        String audioUrl = "";
        String source = "";
        try {
            JSONObject o = new JSONObject(resp);
            handled = o.optBoolean("handled", true);
            String u = o.optString("user_text", "");
            if (!u.isEmpty()) userText = u;
            reply = o.optString("reply_text", "");
            audioUrl = o.optString("audio_url", "");
            if ("null".equals(audioUrl)) audioUrl = "";
            source = o.optString("reply_source", "");
        } catch (Throwable t) {
            Log.e(TAG, op + " JSON parse error", t);
        }

        String preview = reply.length() > 80 ? reply.substring(0, 80) + "..." : reply;
        Log.i(TAG, op + " ok code=" + code + " handled=" + handled
                + " source=" + source
                + " user=" + userText
                + " reply=" + preview
                + " audio=" + audioUrl);

        if (!handled) {
            if (mySession == sessionSeq) activeSession = false;
            String msg = reply.isEmpty() ? "没听清，请再说一次" : reply;
            Log.i(TAG, op + " unhandled source=" + source + " msg=" + msg);
            eval(webView, uiHandler, "error", msg, userText);
            return;
        }

        eval(webView, uiHandler, "speaking", reply, userText);
        if (!audioUrl.isEmpty()) {
            playTtsAudio(mySession, activity, webView, uiHandler, origin, audioUrl, reply, userText);
        } else {
            if (mySession == sessionSeq) activeSession = false;
        }
    }

    private static final long STREAM_ALARM_PRE_START_SETTLE_MS = 100L;

    private static void playTtsAudio(
            final int mySession,
            final Context context,
            final WebView webView,
            final Handler uiHandler,
            final String origin,
            final String audioUrl,
            final String reply,
            final String userText
    ) {
        playTtsAudio(mySession, context, webView, uiHandler, origin, audioUrl, reply, userText, null);
    }

    private static void invokeFinishedQuietly(final Runnable onFinished) {
        if (onFinished == null) {
            return;
        }
        try {
            onFinished.run();
        } catch (Throwable ignored) {
        }
    }

    private static void playTtsAudio(
            final int mySession,
            final Context context,
            final WebView webView,
            final Handler uiHandler,
            final String origin,
            final String audioUrl,
            final String reply,
            final String userText,
            final Runnable onFinished
    ) {
        final String fullUrl = audioUrl.startsWith("http://") || audioUrl.startsWith("https://")
                ? audioUrl
                : (origin + (audioUrl.startsWith("/") ? audioUrl : ("/" + audioUrl)));
        if (webView != null && uiHandler != null) {
            final String safeAudio = safe(audioUrl);
            uiHandler.post(() -> webView.evaluateJavascript(
                    "window.__lx04LastPlayedAudioUrl='" + safeAudio + "';",
                    null
            ));
        }
        try {
            synchronized (WakeSpeechHelper.class) {
                if (mySession != sessionSeq) return;
                stopPlayerLocked();
                MediaPlayer mp = new MediaPlayer();
                activePlayer = mp;
                Context appCtx = context != null
                        ? context.getApplicationContext()
                        : (webView != null && webView.getContext() != null ? webView.getContext().getApplicationContext() : null);
                AudioManager am = null;
                try {
                    if (appCtx != null) {
                        am = (AudioManager) appCtx.getSystemService(Context.AUDIO_SERVICE);
                    }
                } catch (Throwable ignored) {}
                if (am != null) {
                    try {
                        AudioManager.OnAudioFocusChangeListener listener = focusChange -> {};
                        activeAudioManager = am;
                        activeFocusListener = listener;
                        am.requestAudioFocus(listener, AudioManager.STREAM_ALARM, AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE);
                    } catch (Throwable ignored) {}
                }
                mp.setAudioStreamType(AudioManager.STREAM_ALARM);
                mp.setDataSource(fullUrl);
                mp.setOnPreparedListener(player -> {
                    // Synchronize unmute + brief STREAM_ALARM HAL/DAC wake-up settle off the main
                    // thread before player.start(), preventing intermittent clipped first syllables.
                    // onCompletion remains unmodified so no tail clipping is introduced.
                    Thread startThread = new Thread(() -> {
                        try {
                            LocalAudioGate.get().ensureUnmutedForPlayback("tts_on_prepared");
                        } catch (Throwable t) {
                            Log.w(TAG, "tts_play ensureUnmutedForPlayback warn: " + t);
                        }
                        if (STREAM_ALARM_PRE_START_SETTLE_MS > 0L) {
                            try {
                                Thread.sleep(STREAM_ALARM_PRE_START_SETTLE_MS);
                            } catch (InterruptedException ignored) {
                                Thread.currentThread().interrupt();
                                return;
                            }
                        }
                        synchronized (WakeSpeechHelper.class) {
                            if (mySession != sessionSeq || activePlayer != player) {
                                Log.i(TAG, "tts_play start aborted (superseded/stopped) url=" + fullUrl);
                                return;
                            }
                            Log.i(TAG, "tts_play start url=" + fullUrl + " stream=ALARM settle_ms=" + STREAM_ALARM_PRE_START_SETTLE_MS);
                            try {
                                player.start();
                                startTtsSpectrumSync(mySession, player, webView, uiHandler, fullUrl);
                            } catch (Throwable t) {
                                Log.e(TAG, "tts_play start failed", t);
                            }
                        }
                    }, "lx04-tts-start");
                    startThread.setDaemon(true);
                    startThread.start();
                });
                mp.setOnCompletionListener(player -> {
                    Log.i(TAG, "tts_play completed url=" + fullUrl);
                    synchronized (WakeSpeechHelper.class) {
                        if (activePlayer == player) {
                            stopPlayerLocked();
                        }
                        if (mySession == sessionSeq) {
                            activeSession = false;
                        }
                    }
                    resetWaveQuiet(webView, uiHandler);
                    postTtsDoneAsync(origin, audioUrl, "tts_completed");
                    invokeFinishedQuietly(onFinished);
                    if (webView != null && uiHandler != null) {
                        if ((reply != null && !reply.isEmpty()) || (userText != null && !userText.isEmpty())) {
                            eval(webView, uiHandler, "idle", reply, userText);
                        }
                    }
                    if (context instanceof MainActivity) {
                        ((MainActivity) context).scheduleAutoStandbyAfterTts(mySession, 1800L);
                    }
                });
                mp.setOnErrorListener((player, what, extra) -> {
                    Log.e(TAG, "tts_play error what=" + what + " extra=" + extra + " url=" + fullUrl);
                    synchronized (WakeSpeechHelper.class) {
                        if (activePlayer == player) {
                            stopPlayerLocked();
                        }
                        if (mySession == sessionSeq) {
                            activeSession = false;
                        }
                    }
                    resetWaveQuiet(webView, uiHandler);
                    postTtsDoneAsync(origin, audioUrl, "tts_error_" + what);
                    invokeFinishedQuietly(onFinished);
                    if (webView != null && uiHandler != null) {
                        if ((reply != null && !reply.isEmpty()) || (userText != null && !userText.isEmpty())) {
                            eval(webView, uiHandler, "idle", reply, userText);
                        }
                    }
                    if (context instanceof MainActivity) {
                        ((MainActivity) context).scheduleAutoStandbyAfterTts(mySession, 1800L);
                    }
                    return true;
                });
                mp.prepareAsync();
            }
        } catch (Throwable t) {
            if (mySession == sessionSeq) activeSession = false;
            synchronized (WakeSpeechHelper.class) {
                abandonAudioFocusLocked();
            }
            postTtsDoneAsync(origin, audioUrl, "tts_setup_failed");
            invokeFinishedQuietly(onFinished);
            Log.e(TAG, "tts_play setup failed url=" + fullUrl, t);
        }
    }
}

package io.github.gundamff.lx04onebot;

import android.Manifest;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioRecord;
import android.media.MediaPlayer;
import android.media.MediaRecorder;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.SystemClock;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;
import android.util.Log;
import android.webkit.WebView;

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
    // Longer settle after wake so LX04 wake-chime / OEM audio HAL handoff stabilizes before opening mic.
    static final long SETTLE_DELAY_MS = 250L;
    // Quick probe duration on openAudioRecordWithRetry to log source+actualRate+peak+zcr per attempt.
    static final int PROBE_FRAME_MS = 80;
    // Optional brief flush of initial frames after open (set to 0 to disable) to drop HAL startup pop/noise.
    static final int INITIAL_FLUSH_FRAMES = 2;
    static final int FLUSH_FRAME_MS = 50;
    private static final long RETRY_SLEEP_MS = 80L;

    /**
     * Path A feature flag: AudioSource A/B trial order for LX04 AudioRecord capture.
     *
     * Default order: UNPROCESSED (API 24+), VOICE_COMMUNICATION, MIC, DEFAULT, VOICE_RECOGNITION.
     * Override at build time via env var PATH_A_AUDIO_SOURCE_ORDER or Gradle property
     * -PPATH_A_AUDIO_SOURCE_ORDER="VOICE_COMMUNICATION,MIC,DEFAULT,VOICE_RECOGNITION"
     * (wired into BuildConfig.PATH_A_AUDIO_SOURCE_ORDER in app/build.gradle), or at runtime via
     * process env PATH_A_AUDIO_SOURCE_ORDER.
     */
    static final String DEFAULT_PATH_A_AUDIO_SOURCE_ORDER =
            "UNPROCESSED,VOICE_COMMUNICATION,MIC,DEFAULT,VOICE_RECOGNITION";
    static final String PATH_A_AUDIO_SOURCE_ORDER = BuildConfig.PATH_A_AUDIO_SOURCE_ORDER;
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
    private static Runnable pendingWatchdog;
    private static volatile boolean activeSession = false;
    private static volatile int sessionSeq = 0;
    private static long lastStartAtMs = 0L;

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
        stopRecognizerLocked();
        stopPlayerLocked();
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

    private static void stopPlayerLocked() {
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
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N
                && src == MediaRecorder.AudioSource.UNPROCESSED) {
            return "UNPROCESSED";
        }
        switch (src) {
            case MediaRecorder.AudioSource.VOICE_COMMUNICATION: return "VOICE_COMMUNICATION";
            case MediaRecorder.AudioSource.MIC: return "MIC";
            case MediaRecorder.AudioSource.DEFAULT: return "DEFAULT";
            case MediaRecorder.AudioSource.VOICE_RECOGNITION: return "VOICE_RECOGNITION";
            case MediaRecorder.AudioSource.CAMCORDER: return "CAMCORDER";
            default: return "SRC_" + src;
        }
    }

    private static int parseAudioSourceToken(String token) {
        if (token == null) return -1;
        String norm = token.trim().toUpperCase(Locale.US);
        if (norm.isEmpty()) return -1;
        switch (norm) {
            case "UNPROCESSED":
                return (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N)
                        ? MediaRecorder.AudioSource.UNPROCESSED
                        : -1;
            case "VOICE_COMMUNICATION":
                return MediaRecorder.AudioSource.VOICE_COMMUNICATION;
            case "MIC":
                return MediaRecorder.AudioSource.MIC;
            case "DEFAULT":
                return MediaRecorder.AudioSource.DEFAULT;
            case "VOICE_RECOGNITION":
                return MediaRecorder.AudioSource.VOICE_RECOGNITION;
            case "CAMCORDER":
                return MediaRecorder.AudioSource.CAMCORDER;
            default:
                return -1;
        }
    }

    private static String activeAudioSourceOrderSpec() {
        try {
            String env = System.getenv("PATH_A_AUDIO_SOURCE_ORDER");
            if (env != null && !env.trim().isEmpty()) {
                return env.trim();
            }
        } catch (Throwable ignored) {
        }
        if (PATH_A_AUDIO_SOURCE_ORDER != null && !PATH_A_AUDIO_SOURCE_ORDER.trim().isEmpty()) {
            return PATH_A_AUDIO_SOURCE_ORDER.trim();
        }
        return DEFAULT_PATH_A_AUDIO_SOURCE_ORDER;
    }

    static int[] defaultAudioSourceOrder() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.N) {
            return new int[]{
                    MediaRecorder.AudioSource.UNPROCESSED,
                    MediaRecorder.AudioSource.VOICE_COMMUNICATION,
                    MediaRecorder.AudioSource.MIC,
                    MediaRecorder.AudioSource.DEFAULT,
                    MediaRecorder.AudioSource.VOICE_RECOGNITION,
            };
        }
        return new int[]{
                MediaRecorder.AudioSource.VOICE_COMMUNICATION,
                MediaRecorder.AudioSource.MIC,
                MediaRecorder.AudioSource.DEFAULT,
                MediaRecorder.AudioSource.VOICE_RECOGNITION,
        };
    }

    static int[] resolveAudioSourceOrder(String spec) {
        if (spec == null || spec.trim().isEmpty()) {
            return defaultAudioSourceOrder();
        }
        String[] tokens = spec.split(",");
        int[] parsed = new int[tokens.length];
        int count = 0;
        for (String tok : tokens) {
            int src = parseAudioSourceToken(tok);
            if (src < 0) continue;
            boolean dup = false;
            for (int i = 0; i < count; i++) {
                if (parsed[i] == src) {
                    dup = true;
                    break;
                }
            }
            if (!dup) {
                parsed[count++] = src;
            }
        }
        if (count == 0) {
            return defaultAudioSourceOrder();
        }
        return Arrays.copyOf(parsed, count);
    }

    private static String formatSourceOrder(int[] sources) {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < sources.length; i++) {
            if (i > 0) sb.append(',');
            sb.append(audioSourceName(sources[i])).append('(').append(sources[i]).append(')');
        }
        return sb.toString();
    }

    static final class ProbeMetrics {
        final int peak;
        final double rms;
        final double zcr;

        ProbeMetrics(int peak, double rms, double zcr) {
            this.peak = peak;
            this.rms = rms;
            this.zcr = zcr;
        }
    }

    static ProbeMetrics analyzeShortsQuick(short[] buf, int len) {
        if (buf == null || len <= 1) {
            return new ProbeMetrics(0, 0.0, 0.0);
        }
        int n = Math.min(buf.length, len);
        long sum = 0L;
        for (int i = 0; i < n; i++) {
            sum += buf[i];
        }
        int dc = (int) (sum / n);
        int peak = 0;
        long sq = 0L;
        int zc = 0;
        int prev = buf[0] - dc;
        peak = Math.abs(prev);
        sq += (long) prev * (long) prev;
        for (int i = 1; i < n; i++) {
            int c = buf[i] - dc;
            int abs = Math.abs(c);
            if (abs > peak) peak = abs;
            sq += (long) c * (long) c;
            if ((c >= 0 && prev < 0) || (c < 0 && prev >= 0)) {
                zc++;
            }
            prev = c;
        }
        double rms = Math.sqrt((double) sq / (double) n);
        double zcr = (double) zc / (double) Math.max(1, n - 1);
        return new ProbeMetrics(peak, rms, zcr);
    }

    static final class OpenedAudioRecord {
        final AudioRecord record;
        final int source;
        final String sourceName;
        final int actualRate;
        final int probePeak;
        final double probeRms;
        final double probeZcr;

        OpenedAudioRecord(
                AudioRecord record,
                int source,
                String sourceName,
                int actualRate,
                int probePeak,
                double probeRms,
                double probeZcr
        ) {
            this.record = record;
            this.source = source;
            this.sourceName = sourceName;
            this.actualRate = actualRate;
            this.probePeak = probePeak;
            this.probeRms = probeRms;
            this.probeZcr = probeZcr;
        }
    }

    private static OpenedAudioRecord openAudioRecordWithRetry(int mySession) {
        String orderSpec = activeAudioSourceOrderSpec();
        int[] sources = resolveAudioSourceOrder(orderSpec);
        int[] candidateRates = new int[]{SAMPLE_RATE, 48000, 44100};
        Log.i(TAG, "AudioRecord sourceOrder session=" + mySession
                + " flag=" + orderSpec
                + " resolved=" + formatSourceOrder(sources));

        final long openStartMs = SystemClock.elapsedRealtime();
        for (int attempt = 0; attempt < 5; attempt++) {
            if (mySession != sessionSeq) return null;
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
                    if (mySession != sessionSeq) return null;
                    AudioRecord rec = null;
                    String srcName = audioSourceName(src);
                    try {
                        rec = new AudioRecord(
                                src,
                                reqRate,
                                AudioFormat.CHANNEL_IN_MONO,
                                AudioFormat.ENCODING_PCM_16BIT,
                                bufBytes
                        );
                        if (rec.getState() != AudioRecord.STATE_INITIALIZED) {
                            Log.i(TAG, "AudioRecord probe session=" + mySession
                                    + " attempt=" + (attempt + 1)
                                    + " source=" + srcName + "(" + src + ")"
                                    + " reqRate=" + reqRate
                                    + " actualRate=0 opened=false peak=0 zcr=0.0000 reason=not_initialized");
                            rec.release();
                            continue;
                        }
                        rec.startRecording();
                        if (rec.getRecordingState() == AudioRecord.RECORDSTATE_RECORDING) {
                            int actualRate = rec.getSampleRate();
                            int actualCh = rec.getChannelCount();
                            if (actualRate <= 0) {
                                Log.i(TAG, "AudioRecord probe session=" + mySession
                                        + " attempt=" + (attempt + 1)
                                        + " source=" + srcName + "(" + src + ")"
                                        + " reqRate=" + reqRate
                                        + " actualRate=" + actualRate
                                        + " opened=false peak=0 zcr=0.0000 reason=invalid_rate");
                                try { rec.stop(); } catch (Throwable ignored) {}
                                rec.release();
                                continue;
                            }

                            int probeSamples = Math.max(320, (actualRate * PROBE_FRAME_MS) / 1000);
                            short[] probeBuf = new short[probeSamples];
                            int probeRead = rec.read(probeBuf, 0, probeBuf.length);
                            ProbeMetrics pm = analyzeShortsQuick(probeBuf, probeRead);
                            long elapsedOpenMs = SystemClock.elapsedRealtime() - openStartMs;
                            Log.i(TAG, "AudioRecord probe session=" + mySession
                                    + " attempt=" + (attempt + 1)
                                    + " source=" + srcName + "(" + src + ")"
                                    + " reqRate=" + reqRate
                                    + " actualRate=" + actualRate
                                    + " channels=" + actualCh
                                    + " opened=" + (probeRead > 0)
                                    + " probeRead=" + probeRead
                                    + " peak=" + pm.peak
                                    + " rms=" + Math.round(pm.rms)
                                    + " zcr=" + String.format(Locale.US, "%.4f", pm.zcr)
                                    + " openMs=" + elapsedOpenMs);
                            if (probeRead <= 0) {
                                try { rec.stop(); } catch (Throwable ignored) {}
                                rec.release();
                                continue;
                            }

                            Log.i(TAG, "AudioRecord opened session=" + mySession
                                    + " attempt=" + (attempt + 1)
                                    + " source=" + srcName + "(" + src + ")"
                                    + " requestedRate=" + reqRate
                                    + " actualRate=" + actualRate
                                    + " channels=" + actualCh
                                    + " bufBytes=" + bufBytes
                                    + " probePeak=" + pm.peak
                                    + " probeZcr=" + String.format(Locale.US, "%.4f", pm.zcr)
                                    + " openMs=" + elapsedOpenMs);
                            if (actualRate != SAMPLE_RATE) {
                                Log.i(TAG, "AudioRecord rate mismatch actualRate=" + actualRate
                                        + " != " + SAMPLE_RATE + " (will resample to " + SAMPLE_RATE + ")");
                            }
                            return new OpenedAudioRecord(rec, src, srcName, actualRate, pm.peak, pm.rms, pm.zcr);
                        }
                        Log.i(TAG, "AudioRecord probe session=" + mySession
                                + " attempt=" + (attempt + 1)
                                + " source=" + srcName + "(" + src + ")"
                                + " reqRate=" + reqRate
                                + " actualRate=" + rec.getSampleRate()
                                + " opened=false peak=0 zcr=0.0000 reason=not_recording");
                        rec.release();
                    } catch (Throwable t) {
                        Log.i(TAG, "AudioRecord probe session=" + mySession
                                + " attempt=" + (attempt + 1)
                                + " source=" + srcName + "(" + src + ")"
                                + " reqRate=" + reqRate
                                + " actualRate=0 opened=false peak=0 zcr=0.0000 err=" + t.getMessage());
                        if (rec != null) {
                            try { rec.release(); } catch (Throwable ignored) {}
                        }
                    }
                }
            }
            SystemClock.sleep(RETRY_SLEEP_MS);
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
                        + " settleMs=" + SETTLE_DELAY_MS
                        + " flushFrames=" + INITIAL_FLUSH_FRAMES);
                eval(webView, uiHandler, "listening", "我在听…", "");
                // Settle after wake so LX04 wake chime / OEM audio HAL route handoff finishes before opening mic.
                if (SETTLE_DELAY_MS > 0L) {
                    SystemClock.sleep(SETTLE_DELAY_MS);
                }
                if (mySession != sessionSeq) return;

                OpenedAudioRecord opened = openAudioRecordWithRetry(mySession);
                if (opened == null || opened.record == null) {
                    activeSession = false;
                    Log.e(TAG, "AudioRecord unavailable after retries session=" + mySession);
                    eval(webView, uiHandler, "error", "无法打开麦克风录音", "");
                    postOrbStateAsync(mySession, origin, "error", "无法打开麦克风录音", "", false, "mic_unavailable");
                    return;
                }
                rec = opened.record;

                final int captureRate = opened.actualRate > 0 ? opened.actualRate : SAMPLE_RATE;
                if (INITIAL_FLUSH_FRAMES > 0) {
                    int flushSamplesPerFrame = Math.max(160, (captureRate * FLUSH_FRAME_MS) / 1000);
                    short[] flushBuf = new short[flushSamplesPerFrame];
                    int flushedFrames = 0;
                    int flushedSamples = 0;
                    int flushPeak = 0;
                    double flushZcrSum = 0.0;
                    for (int f = 0; f < INITIAL_FLUSH_FRAMES && mySession == sessionSeq; f++) {
                        int fn = rec.read(flushBuf, 0, flushBuf.length);
                        if (fn > 0) {
                            ProbeMetrics fm = analyzeShortsQuick(flushBuf, fn);
                            flushedFrames++;
                            flushedSamples += fn;
                            if (fm.peak > flushPeak) flushPeak = fm.peak;
                            flushZcrSum += fm.zcr;
                        }
                    }
                    double flushZcr = flushedFrames > 0 ? (flushZcrSum / flushedFrames) : 0.0;
                    Log.i(TAG, "AudioRecord flush session=" + mySession
                            + " source=" + opened.sourceName
                            + " frames=" + flushedFrames + "/" + INITIAL_FLUSH_FRAMES
                            + " samples=" + flushedSamples
                            + " peak=" + flushPeak
                            + " zcr=" + String.format(Locale.US, "%.4f", flushZcr));
                }
                if (mySession != sessionSeq) return;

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
                chosenPcm = repairSparseInterleavePcm16Mono(chosenPcm);
                Log.i(TAG, "AudioRecord capture done session=" + mySession
                        + " source=" + opened.sourceName
                        + " actualRate=" + captureRate
                        + " stopReason=" + stopReason
                        + " speechStarted=" + speechStarted
                        + " totalFrames=" + totalFrames
                        + " speechFrames=" + speechFrames
                        + " minRms=" + Math.round(finalMinRms)
                        + " threshold=" + Math.round(lastThreshold)
                        + " peak=" + peakAbs
                        + " avgRms=" + Math.round(avgRms)
                        + " pcmBytes=" + chosenPcm.length);

                if (captureRate != SAMPLE_RATE && chosenPcm.length >= 4) {
                    int inBytes = chosenPcm.length;
                    chosenPcm = resamplePcm16Mono(chosenPcm, captureRate, SAMPLE_RATE);
                    Log.i(TAG, "AudioRecord resampled session=" + mySession
                            + " from=" + captureRate + " to=" + SAMPLE_RATE
                            + " inBytes=" + inBytes + " outBytes=" + chosenPcm.length);
                }

                // Analyze & log quality BEFORE normalize, and dump pre-gain PCM/WAV even if rejected.
                SpeechQuality quality = analyzeSpeechQuality(chosenPcm, SAMPLE_RATE);
                Log.i(TAG, "AudioRecord quality pre_gain session=" + mySession
                        + " source=" + opened.sourceName
                        + " actualRate=" + captureRate
                        + " likelySpeech=" + quality.likelySpeech
                        + " peak=" + quality.peak
                        + " rms=" + Math.round(quality.rms)
                        + " zcrMean=" + String.format(Locale.US, "%.4f", quality.zcrMean)
                        + " activeZcr=" + String.format(Locale.US, "%.4f", quality.activeZcr)
                        + " zcrStd=" + String.format(Locale.US, "%.4f", quality.zcrStd)
                        + " dynRange=" + String.format(Locale.US, "%.2f", quality.rmsDynamicRange));

                if (chosenPcm.length >= 4) {
                    byte[] preGainWav = wrapPcmAsWav(chosenPcm, SAMPLE_RATE, 1, 16);
                    dumpDebugAudio(activity, mySession, opened.sourceName, "pre_gain", chosenPcm, preGainWav);
                }

                boolean pcmLongEnough = chosenPcm.length >= SAMPLE_RATE / 2;
                boolean lowVadAudible = (peakAbs >= FALLBACK_UPLOAD_MIN_PEAK)
                        || (peakAbs >= FALLBACK_UPLOAD_SOFT_PEAK
                        && avgRms >= Math.max(12.0, finalMinRms * 1.45));

                if (!pcmLongEnough || (!speechStarted && !lowVadAudible)) {
                    activeSession = false;
                    String abortWhy = !pcmLongEnough ? "pcm_too_short" : "below_noise_floor";
                    Log.i(TAG, "AudioRecord abort no audible speech detected reason=" + abortWhy
                            + " source=" + opened.sourceName
                            + " minRms=" + Math.round(finalMinRms)
                            + " threshold=" + Math.round(lastThreshold)
                            + " peak=" + peakAbs
                            + " avgRms=" + Math.round(avgRms)
                            + " pcmBytes=" + chosenPcm.length);
                    eval(webView, uiHandler, "error", "没听清，请再说一次", "");
                    postOrbStateAsync(mySession, origin, "error", "没听清，请再说一次", "", true, "stt_empty");
                    return;
                }

                boolean highZcrNoise = (quality.activeZcr > QUALITY_MAX_ZCR_MEAN)
                        || (quality.zcrMean > QUALITY_MAX_ZCR_MEAN && !quality.likelySpeech);
                boolean rejectLowVadNoise = !speechStarted && (!quality.likelySpeech || highZcrNoise);
                boolean rejectLowPeakNonSpeech = !quality.likelySpeech && peakAbs < NON_SPEECH_REJECT_PEAK_CEIL;
                if (rejectLowVadNoise || rejectLowPeakNonSpeech) {
                    activeSession = false;
                    String abortWhy = highZcrNoise ? "high_zcr_noise" : "non_speech_low_peak";
                    Log.i(TAG, "AudioRecord abort no audible speech detected reason=" + abortWhy
                            + " source=" + opened.sourceName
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
                SpeechQuality postGainQuality = analyzeSpeechQuality(chosenPcm, SAMPLE_RATE);
                Log.i(TAG, "AudioRecord quality post_gain session=" + mySession
                        + " source=" + opened.sourceName
                        + " gain=" + String.format(Locale.US, "%.1f", appliedGain)
                        + " likelySpeech=" + postGainQuality.likelySpeech
                        + " peak=" + postGainQuality.peak
                        + " rms=" + Math.round(postGainQuality.rms)
                        + " zcrMean=" + String.format(Locale.US, "%.4f", postGainQuality.zcrMean)
                        + " activeZcr=" + String.format(Locale.US, "%.4f", postGainQuality.activeZcr)
                        + " zcrStd=" + String.format(Locale.US, "%.4f", postGainQuality.zcrStd)
                        + " dynRange=" + String.format(Locale.US, "%.2f", postGainQuality.rmsDynamicRange));
                if (speechStarted) {
                    Log.i(TAG, "AudioRecord upload speechStarted=true reason=" + stopReason
                            + " source=" + opened.sourceName
                            + " likelySpeech=" + quality.likelySpeech
                            + " minRms=" + Math.round(finalMinRms)
                            + " threshold=" + Math.round(lastThreshold)
                            + " peak=" + peakAbs
                            + " avgRms=" + Math.round(avgRms)
                            + " gain=" + String.format(Locale.US, "%.1f", appliedGain)
                            + " pcmBytes=" + chosenPcm.length);
                } else {
                    Log.i(TAG, "AudioRecord upload despite low VAD peak=" + peakAbs
                            + " source=" + opened.sourceName
                            + " likelySpeech=" + quality.likelySpeech
                            + " minRms=" + Math.round(finalMinRms)
                            + " threshold=" + Math.round(lastThreshold)
                            + " avgRms=" + Math.round(avgRms)
                            + " gain=" + String.format(Locale.US, "%.1f", appliedGain)
                            + " pcmBytes=" + chosenPcm.length);
                }

                byte[] wav = wrapPcmAsWav(chosenPcm, SAMPLE_RATE, 1, 16);
                dumpDebugWav(activity, mySession, opened.sourceName, wav);
                eval(webView, uiHandler, "thinking", "正在识别语音…", "");
                postAudioChat(mySession, activity, webView, uiHandler, origin, wav,
                        opened.sourceName, captureRate, quality.peak, quality.zcrMean, appliedGain);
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

        if (ratio > 1.5) {
            // Mild triangle anti-aliasing window when downsampling (e.g., 48k/44.1k -> 16k).
            int halfWin = Math.max(1, (int) (ratio * 0.5));
            double span = halfWin + 1.0;
            for (int i = 0; i < outSamples; i++) {
                double center = i * ratio;
                int lo = Math.max(0, ((int) center) - halfWin);
                int hi = Math.min(lastIdx, ((int) center) + halfWin);
                double acc = 0.0;
                double wSum = 0.0;
                for (int j = lo; j <= hi; j++) {
                    double w = span - Math.abs(j - center);
                    if (w > 0.0) {
                        int s = (short) (((pcm[j * 2 + 1]) << 8) | (pcm[j * 2] & 0xFF));
                        acc += s * w;
                        wSum += w;
                    }
                }
                int fallbackIdx = Math.min(lastIdx, (int) center);
                int val = wSum > 0.0
                        ? (int) Math.round(acc / wSum)
                        : (short) (((pcm[fallbackIdx * 2 + 1]) << 8) | (pcm[fallbackIdx * 2] & 0xFF));
                if (val > 32767) val = 32767;
                else if (val < -32768) val = -32768;
                out[i * 2] = (byte) (val & 0xFF);
                out[i * 2 + 1] = (byte) ((val >> 8) & 0xFF);
            }
            return out;
        }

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

    private static void dumpDebugWav(Context ctx, int mySession, String sourceName, byte[] wav) {
        dumpDebugAudio(ctx, mySession, sourceName, "post_gain", null, wav);
    }

    private static void dumpDebugAudio(
            Context ctx,
            int mySession,
            String sourceName,
            String stage,
            byte[] rawPcm,
            byte[] wav
    ) {
        if ((wav == null || wav.length < 44) && (rawPcm == null || rawPcm.length == 0)) return;
        String stamp = new SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(new Date());
        String safeSrc = (sourceName == null || sourceName.trim().isEmpty())
                ? "UNKNOWN"
                : sourceName.replaceAll("[^A-Za-z0-9_-]", "");
        String safeStage = (stage == null || stage.trim().isEmpty()) ? "post_gain" : stage.trim();
        boolean isPostGain = "post_gain".equals(safeStage);

        // 1. App external files dir (works on Android 8.1+ without WRITE_EXTERNAL_STORAGE).
        if (ctx != null) {
            try {
                File dir = ctx.getExternalFilesDir("asr_debug");
                if (dir != null) {
                    if (!dir.exists()) dir.mkdirs();
                    String baseName = "asr_" + stamp + "_s" + mySession + "_" + safeSrc + "_" + safeStage;
                    if (wav != null && wav.length >= 44) {
                        File stageLatest = new File(dir, "last_" + safeStage + ".wav");
                        writeBytesQuietly(stageLatest, wav);
                        if (isPostGain) {
                            writeBytesQuietly(new File(dir, "last.wav"), wav);
                        }
                        File archivedWav = new File(dir, baseName + ".wav");
                        writeBytesQuietly(archivedWav, wav);
                        Log.i(TAG, "AudioRecord dumped " + safeStage + " wav path=" + stageLatest.getAbsolutePath()
                                + " archive=" + archivedWav.getName() + " bytes=" + wav.length);
                    }
                    if (rawPcm != null && rawPcm.length > 0) {
                        File stageLatestPcm = new File(dir, "last_" + safeStage + ".pcm");
                        writeBytesQuietly(stageLatestPcm, rawPcm);
                        File archivedPcm = new File(dir, baseName + ".pcm");
                        writeBytesQuietly(archivedPcm, rawPcm);
                        Log.i(TAG, "AudioRecord dumped " + safeStage + " pcm path=" + stageLatestPcm.getAbsolutePath()
                                + " archive=" + archivedPcm.getName() + " bytes=" + rawPcm.length);
                    }
                    pruneOldWavs(dir, 36);
                }
            } catch (Throwable t) {
                Log.i(TAG, "AudioRecord dump externalFiles skipped: " + t.getMessage());
            }
        }
        // 2. Best-effort /sdcard/lx04-asr/last[_pre_gain|_post_gain].wav|.pcm for quick adb pull.
        try {
            File sdDir = new File("/sdcard/lx04-asr");
            if (sdDir.exists() || sdDir.mkdirs()) {
                if (wav != null && wav.length >= 44) {
                    File sdStage = new File(sdDir, "last_" + safeStage + ".wav");
                    writeBytesQuietly(sdStage, wav);
                    if (isPostGain) {
                        writeBytesQuietly(new File(sdDir, "last.wav"), wav);
                    }
                    Log.i(TAG, "AudioRecord dumped sdcard " + safeStage + " wav path=" + sdStage.getAbsolutePath());
                }
                if (rawPcm != null && rawPcm.length > 0) {
                    File sdPcm = new File(sdDir, "last_" + safeStage + ".pcm");
                    writeBytesQuietly(sdPcm, rawPcm);
                }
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
            File[] files = dir.listFiles((d, name) ->
                    name.startsWith("asr_") && (name.endsWith(".wav") || name.endsWith(".pcm")));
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


    /**
     * LX04 HAL sometimes returns CHANNEL_IN_MONO buffers that are actually L/R interleaved
     * with one near-silent channel (live 2026-12-05 19:19: mono zcr~0.50, even speech-like).
     * Keep the live channel before quality / upload so host STT is not high_zcr_noise_skipped.
     */
    static byte[] repairSparseInterleavePcm16Mono(byte[] pcm) {
        if (pcm == null || pcm.length < 128) return pcm;
        int n = pcm.length / 2;
        if (n < 64) return pcm;
        int evenCount = (n + 1) / 2;
        int oddCount = n / 2;
        int peakEven = 0, peakOdd = 0;
        int flipsMono = 0, flipsEven = 0, flipsOdd = 0;
        short prev = 0, prevEven = 0, prevOdd = 0;
        boolean havePrev = false, haveEven = false, haveOdd = false;
        long sumProd1 = 0, sumProd2 = 0;
        long sumA = 0, sumB1 = 0, sumB2 = 0;
        long sumA2 = 0, sumB1_2 = 0, sumB2_2 = 0;
        int pairs1 = 0, pairs2 = 0;
        for (int i = 0; i < n; i++) {
            int lo = pcm[i * 2] & 0xFF;
            int hi = pcm[i * 2 + 1] << 8;
            short s = (short) (lo | hi);
            int a = s >= 0 ? s : -s;
            if ((i & 1) == 0) {
                if (a > peakEven) peakEven = a;
                if (haveEven) {
                    if ((prevEven >= 0) != (s >= 0)) flipsEven++;
                }
                prevEven = s;
                haveEven = true;
            } else {
                if (a > peakOdd) peakOdd = a;
                if (haveOdd) {
                    if ((prevOdd >= 0) != (s >= 0)) flipsOdd++;
                }
                prevOdd = s;
                haveOdd = true;
            }
            if (havePrev) {
                if ((prev >= 0) != (s >= 0)) flipsMono++;
                // lag-1 / lag-2 style accumulators for crude ACF sign
                sumProd1 += (long) prev * (long) s;
                pairs1++;
            }
            if (i >= 2) {
                int lo2 = pcm[(i - 2) * 2] & 0xFF;
                int hi2 = pcm[(i - 2) * 2 + 1] << 8;
                short s2 = (short) (lo2 | hi2);
                sumProd2 += (long) s2 * (long) s;
                pairs2++;
            }
            prev = s;
            havePrev = true;
        }
        double zcrMono = flipsMono / (double) Math.max(1, n - 1);
        double zcrEven = flipsEven / (double) Math.max(1, evenCount - 1);
        double zcrOdd = flipsOdd / (double) Math.max(1, oddCount - 1);
        // Prefer energy+zcr heuristic; ACF products only as weak support.
        boolean interleavedLike = (zcrMono >= 0.42 && Math.min(zcrEven, zcrOdd) <= 0.20)
                || (sumProd2 > 0 && sumProd1 <= 0 && zcrMono >= 0.35);
        if (!interleavedLike) return pcm;

        String keep = null;
        if (peakEven >= Math.max(40, peakOdd * 6) && zcrEven <= 0.25) keep = "even";
        else if (peakOdd >= Math.max(40, peakEven * 6) && zcrOdd <= 0.25) keep = "odd";
        else if (peakEven >= peakOdd * 3 && zcrEven + 0.08 < zcrOdd) keep = "even";
        else if (peakOdd >= peakEven * 3 && zcrOdd + 0.08 < zcrEven) keep = "odd";
        if (keep == null) return pcm;

        int outSamples = keep.equals("even") ? evenCount : oddCount;
        byte[] out = new byte[outSamples * 2];
        int o = 0;
        for (int i = 0; i < n; i++) {
            boolean take = keep.equals("even") ? ((i & 1) == 0) : ((i & 1) == 1);
            if (!take) continue;
            out[o * 2] = pcm[i * 2];
            out[o * 2 + 1] = pcm[i * 2 + 1];
            o++;
        }
        Log.i(TAG, "AudioRecord repaired sparse-interleave keep=" + keep
                + " inSamples=" + n + " outSamples=" + o
                + " peakEven=" + peakEven + " peakOdd=" + peakOdd
                + " zcrMono=" + String.format(java.util.Locale.US, "%.3f", zcrMono)
                + " zcrEven=" + String.format(java.util.Locale.US, "%.3f", zcrEven)
                + " zcrOdd=" + String.format(java.util.Locale.US, "%.3f", zcrOdd));
        return out;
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

    private static void updateWaveLevel(WebView webView, Handler uiHandler, final float lvl) {
        uiHandler.post(() -> {
            if (webView == null) return;
            webView.evaluateJavascript(
                    "(function(){var w=document.getElementById('orbFallbackWave');if(!w)return;"
                            + "w.classList.remove('is-quiet');w.dataset.waveActive='true';w.dataset.waveSource='mic';"
                            + "var bars=w.querySelectorAll('.fallback-wave-bar');"
                            + "for(var i=0;i<bars.length;i++){bars[i].style.transform='scaleY('+"
                            + "Math.max(0.2,(" + lvl + "+Math.random()*0.35)).toFixed(2)+')';}})();",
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
            final byte[] wavBytes,
            final String audioSource,
            final int captureRate,
            final int preGainPeak,
            final double preGainZcr,
            final double appliedGain
    ) {
        HttpURLConnection conn = null;
        try {
            String endpoint = origin + "/api/asr/chat";
            Log.i(TAG, "postAudioChat start url=" + endpoint
                    + " wavBytes=" + wavBytes.length
                    + " source=" + audioSource
                    + " captureRate=" + captureRate
                    + " preGainPeak=" + preGainPeak
                    + " preGainZcr=" + String.format(Locale.US, "%.4f", preGainZcr)
                    + " gain=" + String.format(Locale.US, "%.1f", appliedGain));
            URL url = new URL(endpoint);
            conn = (HttpURLConnection) url.openConnection();
            conn.setConnectTimeout(8000);
            conn.setReadTimeout(90000);
            conn.setRequestMethod("POST");
            conn.setDoOutput(true);
            conn.setRequestProperty("Content-Type", "audio/wav");
            conn.setRequestProperty("X-Play-Host-Speaker", "false");
            if (audioSource != null && !audioSource.isEmpty()) {
                conn.setRequestProperty("X-Audio-Source", audioSource);
            }
            conn.setRequestProperty("X-Audio-Sample-Rate", String.valueOf(captureRate));
            conn.setRequestProperty("X-Pre-Gain-Peak", String.valueOf(preGainPeak));
            conn.setRequestProperty("X-Pre-Gain-Zcr", String.format(Locale.US, "%.4f", preGainZcr));
            conn.setRequestProperty("X-Applied-Gain", String.format(Locale.US, "%.1f", appliedGain));
            conn.setFixedLengthStreamingMode(wavBytes.length);
            try (OutputStream os = conn.getOutputStream()) {
                os.write(wavBytes);
            }
            int code = conn.getResponseCode();
            String resp = readAll(code >= 200 && code < 300 ? conn.getInputStream() : conn.getErrorStream());
            handleChatHttpResult(mySession, webView, uiHandler, origin, "postAudioChat", code, resp, "");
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
                handleChatHttpResult(mySession, webView, uiHandler, origin, "postChat", code, resp, text);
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
            playTtsAudio(mySession, webView, uiHandler, origin, audioUrl, reply, userText);
        } else {
            if (mySession == sessionSeq) activeSession = false;
        }
    }

    private static void playTtsAudio(
            final int mySession,
            final WebView webView,
            final Handler uiHandler,
            final String origin,
            final String audioUrl,
            final String reply,
            final String userText
    ) {
        final String fullUrl = audioUrl.startsWith("http://") || audioUrl.startsWith("https://")
                ? audioUrl
                : (origin + (audioUrl.startsWith("/") ? audioUrl : ("/" + audioUrl)));
        if (webView != null) {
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
                mp.setAudioStreamType(AudioManager.STREAM_MUSIC);
                mp.setDataSource(fullUrl);
                mp.setOnPreparedListener(player -> {
                    Log.i(TAG, "tts_play start url=" + fullUrl);
                    try {
                        player.start();
                    } catch (Throwable t) {
                        Log.e(TAG, "tts_play start failed", t);
                    }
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
                    eval(webView, uiHandler, "idle", reply, userText);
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
                    eval(webView, uiHandler, "idle", reply, userText);
                    return true;
                });
                mp.prepareAsync();
            }
        } catch (Throwable t) {
            if (mySession == sessionSeq) activeSession = false;
            Log.e(TAG, "tts_play setup failed url=" + fullUrl, t);
        }
    }
}

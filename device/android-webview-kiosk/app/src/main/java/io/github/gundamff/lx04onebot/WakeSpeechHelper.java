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
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayDeque;
import java.util.ArrayList;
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
    private static final int PRE_ROLL_FRAMES = 6;  // 600ms
    private static final int MAX_WAIT_NO_SPEECH_FRAMES = 90; // 9.0s
    private static final int SILENCE_STOP_FRAMES = 14; // 1.4s
    private static final int MAX_SPEECH_FRAMES = 100; // 10.0s
    private static final int MAX_ALL_PCM_BYTES = SAMPLE_RATE * 2 * 10; // 10.0s
    private static final long SETTLE_DELAY_MS = 35L;
    private static final long RETRY_SLEEP_MS = 80L;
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

        if (!permOk) {
            activeSession = false;
            Log.i(TAG, "RECORD_AUDIO permission missing; aborting capture");
            eval(webView, uiHandler, "error", "缺少麦克风权限，请授权 RECORD_AUDIO", "");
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

    private static AudioRecord openAudioRecordWithRetry(int mySession) {
        int minBuf = AudioRecord.getMinBufferSize(
                SAMPLE_RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT
        );
        if (minBuf <= 0) {
            minBuf = FRAME_SAMPLES * 4;
        }
        int bufBytes = Math.max(minBuf * 2, FRAME_SAMPLES * 4);
        int[] sources = new int[]{
                MediaRecorder.AudioSource.VOICE_RECOGNITION,
                MediaRecorder.AudioSource.MIC,
                MediaRecorder.AudioSource.DEFAULT
        };

        final long openStartMs = SystemClock.elapsedRealtime();
        for (int attempt = 0; attempt < 5; attempt++) {
            if (mySession != sessionSeq) return null;
            for (int src : sources) {
                AudioRecord rec = null;
                try {
                    rec = new AudioRecord(
                            src,
                            SAMPLE_RATE,
                            AudioFormat.CHANNEL_IN_MONO,
                            AudioFormat.ENCODING_PCM_16BIT,
                            bufBytes
                    );
                    if (rec.getState() != AudioRecord.STATE_INITIALIZED) {
                        rec.release();
                        continue;
                    }
                    rec.startRecording();
                    if (rec.getRecordingState() == AudioRecord.RECORDSTATE_RECORDING) {
                        Log.i(TAG, "AudioRecord opened session=" + mySession
                                + " attempt=" + (attempt + 1)
                                + " source=" + src
                                + " bufBytes=" + bufBytes
                                + " openMs=" + (SystemClock.elapsedRealtime() - openStartMs));
                        return rec;
                    }
                    rec.release();
                } catch (Throwable t) {
                    Log.i(TAG, "AudioRecord open error source=" + src + " attempt=" + (attempt + 1)
                            + " err=" + t.getMessage());
                    if (rec != null) {
                        try { rec.release(); } catch (Throwable ignored) {}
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
                    return;
                }

                short[] frame = new short[FRAME_SAMPLES];
                ArrayDeque<byte[]> preRoll = new ArrayDeque<>(PRE_ROLL_FRAMES + 2);
                ByteArrayOutputStream speechPcm = new ByteArrayOutputStream(SAMPLE_RATE * 2 * 5);
                ByteArrayOutputStream allPcm = new ByteArrayOutputStream(SAMPLE_RATE * 2 * 6);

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

                    if (allPcm.size() < MAX_ALL_PCM_BYTES) {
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
                                ? Math.max(16.0, Math.min(threshold * 0.65, effectiveMinRms * 1.9))
                                : (threshold * 0.72);
                        if (rms < silenceThreshold && framePeak < 110) {
                            silenceFrames++;
                        } else {
                            silenceFrames = 0;
                        }
                        if (silenceFrames >= SILENCE_STOP_FRAMES) {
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

                boolean pcmLongEnough = chosenPcm.length >= SAMPLE_RATE / 2;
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
                    return;
                }

                double appliedGain = normalizeQuietPcm16InPlace(chosenPcm);
                if (speechStarted) {
                    Log.i(TAG, "AudioRecord upload speechStarted=true reason=" + stopReason
                            + " minRms=" + Math.round(finalMinRms)
                            + " threshold=" + Math.round(lastThreshold)
                            + " peak=" + peakAbs
                            + " avgRms=" + Math.round(avgRms)
                            + " gain=" + String.format(java.util.Locale.US, "%.1f", appliedGain)
                            + " pcmBytes=" + chosenPcm.length);
                } else {
                    Log.i(TAG, "AudioRecord upload despite low VAD peak=" + peakAbs
                            + " minRms=" + Math.round(finalMinRms)
                            + " threshold=" + Math.round(lastThreshold)
                            + " avgRms=" + Math.round(avgRms)
                            + " gain=" + String.format(java.util.Locale.US, "%.1f", appliedGain)
                            + " pcmBytes=" + chosenPcm.length);
                }

                byte[] wav = wrapPcmAsWav(chosenPcm, SAMPLE_RATE, 1, 16);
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

    /**
     * Remove DC offset and boost low-gain LX04 PCM16 audio so host STT (Windows SAPI / Whisper)
     * receives clear speech amplitude instead of -40dBFS recordings.
     */
    static double normalizeQuietPcm16InPlace(byte[] pcm) {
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
        double gain = Math.min(80.0, 18000.0 / (double) peak);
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

    private static void eval(WebView webView, Handler uiHandler, String state, String subtitle, String userLine) {
        if (webView == null) return;
        final String st = state == null ? "idle" : state.replace("'", "\\'");
        final String sub = safe(subtitle);
        final String user = safe(userLine);
        uiHandler.post(() -> webView.evaluateJavascript(
                "(function(){try{"
                        + "if(window.Lx04WebApp&&Lx04WebApp.setOrbState){Lx04WebApp.setOrbState('" + st + "','" + sub + "',{enteredNew:false});}"
                        + "var u=document.getElementById('orbUserLine');var a=document.getElementById('orbAiLine');"
                        + "if(u){if('" + user + "'){u.textContent='" + user + "';u.removeAttribute('hidden');}}"
                        + "if(a&&'" + sub + "'){a.textContent='" + sub + "';a.removeAttribute('hidden');}"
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

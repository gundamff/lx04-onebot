package io.github.gundamff.lx04onebot;

import android.content.Context;
import android.media.AudioManager;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.lang.reflect.Method;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Goldloli-style on-device master playback mute (IAudioService tx 6/7).
     * Never touches microphone mute. Realtime calls temporarily zero only the
     * STREAM_MUSIC speaker index and restore it when the session ends, so stock
     * XiaoAI PromptSoundPlayer stays silent
 * without muting our own STREAM_VOICE_CALL downlink or official alarms.
 * Path B: mute locally on orb/wake so host ADB dumpsys latency cannot let stock Speak win.
 */
public final class LocalAudioGate {
    public static final String TAG = "Lx04AudioGate";
    public static final String ACTION_AUDIO_MUTE = "io.github.gundamff.lx04onebot.ACTION_AUDIO_MUTE";
    public static final String ACTION_AUDIO_RESTORE = "io.github.gundamff.lx04onebot.ACTION_AUDIO_RESTORE";

    private static final long DEFAULT_WATCHDOG_MS = 90_000L;
    private static final Pattern PARCEL = Pattern.compile(
            "Parcel\\(\\s*([0-9a-fA-F]{8})(?:\\s+([0-9a-fA-F]{8}))?",
            Pattern.CASE_INSENSITIVE);

    private static final LocalAudioGate INSTANCE = new LocalAudioGate();

    private final Object lock = new Object();
    private final ExecutorService io = Executors.newSingleThreadExecutor(r -> {
        Thread t = new Thread(r, "lx04-audio-gate");
        t.setDaemon(true);
        return t;
    });
    private final Handler main = new Handler(Looper.getMainLooper());
    private final AtomicBoolean active = new AtomicBoolean(false);
    private boolean originalMuted = false;
    private Runnable watchdog;
    private volatile Context appContext;
    private boolean realtimeStreamsSuppressed = false;
    private final Map<Integer, Integer> realtimeSavedSpeakerVolumes = new LinkedHashMap<>();

    private LocalAudioGate() {}

    public static LocalAudioGate get() {
        return INSTANCE;
    }

    public void init(Context context) {
        if (context == null) {
            return;
        }
        Context app = context.getApplicationContext();
        appContext = app != null ? app : context;
    }

    public boolean isMuted() {
        return active.get();
    }

    public void muteAsync(final String reason) {
        io.execute(() -> mute(reason));
    }

    public void restoreAsync(final String reason) {
        io.execute(() -> restore(reason));
    }

    public void suppressRealtimeStreamsAsync(final String reason) {
        io.execute(() -> suppressRealtimeStreams(reason));
    }

    public void restoreRealtimeStreamsAsync(final String reason) {
        io.execute(() -> restoreRealtimeStreams(reason));
    }

    /**
     * Realtime voice mode plays our own downlink on STREAM_VOICE_CALL. Stock
     * XiaoAI speaks its local/offline prompt (e.g. network-timeout notice) on
     * STREAM_MUSIC/STREAM_SYSTEM, which master_mute would also silence on our
     * own call stream. Suppress only non-voice, non-alarm streams while the
     * realtime session owns the speaker, then restore the exact speaker-device
     * volume indices. (AudioManager.setStreamMute is a no-op on this ROM, and
     * getStreamVolume returns the generic index instead of the speaker index.)
     */
    public boolean suppressRealtimeStreams(String reason) {
        synchronized (lock) {
            if (realtimeStreamsSuppressed) {
                return true;
            }
            Context ctx = appContext;
            if (ctx == null) {
                Log.w(TAG, "realtime stream suppress skipped: context missing reason=" + reason);
                return false;
            }
            AudioManager am = (AudioManager) ctx.getSystemService(Context.AUDIO_SERVICE);
            if (am == null) {
                Log.w(TAG, "realtime stream suppress skipped: AudioManager missing reason=" + reason);
                return false;
            }
            // Stock XiaoAI PromptSoundPlayer/MediaPlayer uses STREAM_MUSIC.
            // Only touch this stream: other streams' per-device indices are not
            // reliably writable through AudioManager on LX04 and must stay untouched.
            final int[] streams = {AudioManager.STREAM_MUSIC};
            realtimeSavedSpeakerVolumes.clear();
            for (int stream : streams) {
                try {
                    int current = readSpeakerVolume(am, stream);
                    if (current < 0) {
                        current = am.getStreamVolume(stream);
                    }
                    realtimeSavedSpeakerVolumes.put(stream, current);
                    if (current > 0) {
                        am.setStreamVolume(stream, 0, 0);
                    }
                } catch (Throwable t) {
                    Log.w(TAG, "realtime stream suppress failed stream=" + stream
                            + " reason=" + reason + " " + t);
                }
            }
            realtimeStreamsSuppressed = true;
            Log.i(TAG, "realtime non-voice streams suppressed reason=" + reason
                    + " streams=" + realtimeSavedSpeakerVolumes.size()
                    + " saved=" + realtimeSavedSpeakerVolumes);
            return true;
        }
    }

    public boolean restoreRealtimeStreams(String reason) {
        synchronized (lock) {
            return restoreRealtimeStreamsLocked(reason);
        }
    }

    /** Saved user STREAM_MUSIC speaker index while suppressed, for downlink gain scaling. */
    public int getSavedMusicSpeakerVolume(int fallback) {
        synchronized (lock) {
            Integer saved = realtimeSavedSpeakerVolumes.get(AudioManager.STREAM_MUSIC);
            return saved != null ? saved : fallback;
        }
    }

    private boolean restoreRealtimeStreamsLocked(String reason) {
        if (!realtimeStreamsSuppressed) {
            return false;
        }
        Context ctx = appContext;
        AudioManager am = ctx != null ? (AudioManager) ctx.getSystemService(Context.AUDIO_SERVICE) : null;
        if (am != null) {
            for (Map.Entry<Integer, Integer> entry : realtimeSavedSpeakerVolumes.entrySet()) {
                try {
                    am.setStreamVolume(entry.getKey(), entry.getValue(), 0);
                } catch (Throwable t) {
                    Log.w(TAG, "realtime stream restore failed stream=" + entry.getKey()
                            + " reason=" + reason + " " + t);
                }
            }
            for (Map.Entry<Integer, Integer> entry : realtimeSavedSpeakerVolumes.entrySet()) {
                int actual = readSpeakerVolume(am, entry.getKey());
                if (actual >= 0 && actual != entry.getValue()) {
                    Log.w(TAG, "realtime stream restore mismatch stream=" + entry.getKey()
                            + " expected=" + entry.getValue() + " actual=" + actual
                            + " reason=" + reason);
                }
            }
        }
        realtimeSavedSpeakerVolumes.clear();
        realtimeStreamsSuppressed = false;
        Log.i(TAG, "realtime non-voice streams restored reason=" + reason);
        return true;
    }

    private static int readSpeakerVolume(AudioManager am, int stream) {
        try {
            Class<?> audioSystem = Class.forName("android.media.AudioSystem");
            Method getIndex = audioSystem.getMethod(
                    "getStreamVolumeIndex", int.class, int.class);
            Object result = getIndex.invoke(null, stream, 2); // DEVICE_OUT_SPEAKER
            if (result instanceof Integer) {
                return (Integer) result;
            }
        } catch (Throwable ignored) {
            // Fall back to public AudioManager API below.
        }
        try {
            return am != null ? am.getStreamVolume(stream) : -1;
        } catch (Throwable ignored) {
            return -1;
        }
    }

    /**
     * Synchronously drain any prior queued mute/restore ops on the single-thread gate executor
     * and verify master_mute is OFF before MediaPlayer.start() begins playback.
     *
     * Must be called from a background thread (never main UI thread) to eliminate the race
     * where MediaPlayer.onPrepared starts audio while restoreAsync() is still running
     * `/system/bin/service call audio 7 i32 0`, which previously clipped leading TTS syllables.
     */
    public boolean ensureUnmutedForPlayback(final String reason) {
        try {
            Future<Boolean> fut = io.submit(() -> restore(reason));
            Boolean changed = fut.get(1500L, TimeUnit.MILLISECONDS);
            return Boolean.TRUE.equals(changed);
        } catch (Throwable t) {
            Log.w(TAG, "ensureUnmutedForPlayback fallback reason=" + reason + " " + t);
            return restore(reason + "_sync_fallback");
        }
    }

    public void bumpAsync(final String reason) {
        io.execute(() -> bump(reason));
    }

    public boolean mute(String reason) {
        synchronized (lock) {
            if (active.get()) {
                // Re-verify actual device master_mute on re-entry: host release or MicoLauncher
                // may have cleared master_mute since Round 1.
                boolean currentlyMuted = false;
                try {
                    currentlyMuted = queryMasterMute();
                } catch (Throwable t) {
                    Log.w(TAG, "queryMasterMute on re-entry failed reason=" + reason + " " + t);
                }
                if (!currentlyMuted) {
                    try {
                        setMasterMute(true);
                        originalMuted = false;
                        Log.i(TAG, "mute re-asserted (was cleared) reason=" + reason);
                    } catch (Throwable t) {
                        Log.e(TAG, "setMasterMute(true) re-assert failed reason=" + reason + " " + t);
                        return false;
                    }
                } else {
                    Log.i(TAG, "mute re-arm reason=" + reason);
                }
                armWatchdogLocked(reason);
                return true;
            }
            boolean was;
            try {
                was = queryMasterMute();
            } catch (Throwable t) {
                Log.w(TAG, "queryMasterMute failed reason=" + reason + " " + t);
                was = false;
            }
            originalMuted = was;
            if (!was) {
                try {
                    setMasterMute(true);
                } catch (Throwable t) {
                    Log.e(TAG, "setMasterMute(true) failed reason=" + reason + " " + t);
                    return false;
                }
            }
            active.set(true);
            armWatchdogLocked(reason);
            Log.i(TAG, "muted reason=" + reason + " already=" + was);
            return true;
        }
    }

    public boolean restore(String reason) {
        synchronized (lock) {
            cancelWatchdogLocked();
            restoreRealtimeStreamsLocked(reason);
            if (!active.getAndSet(false)) {
                // Even if our gate was inactive, force-unmute: LX04 master_mute also
                // silences STREAM_ALARM, and a stuck mute leaves Path B replies silent.
                try {
                    if (queryMasterMute()) {
                        setMasterMute(false);
                        Log.i(TAG, "restore forced unmute (gate inactive) reason=" + reason);
                        return true;
                    }
                } catch (Throwable t) {
                    Log.w(TAG, "restore force check failed reason=" + reason + " " + t);
                }
                Log.i(TAG, "restore noop reason=" + reason);
                return false;
            }
            // Always clear master_mute when releasing Path B gate. LX04 master_mute
            // mutes STREAM_ALARM too, so "keep-mute while playing ALARM" is inaudible.
            // Stock Speak remains held by micolauncher PLAY_AUDIO=ignore in Path B.
            originalMuted = false;
            try {
                setMasterMute(false);
                Log.i(TAG, "restored reason=" + reason);
                return true;
            } catch (Throwable t) {
                Log.e(TAG, "setMasterMute(false) failed reason=" + reason + " " + t);
                return false;
            }
        }
    }

    public void bump(String reason) {
        synchronized (lock) {
            if (!active.get()) {
                return;
            }
            armWatchdogLocked(reason);
            Log.i(TAG, "watchdog bump reason=" + reason);
        }
    }

    private void armWatchdogLocked(String reason) {
        cancelWatchdogLocked();
        final String r = reason;
        watchdog = () -> {
            Log.w(TAG, "watchdog fired after " + (DEFAULT_WATCHDOG_MS / 1000) + "s (last=" + r + ")");
            restore("watchdog");
        };
        main.postDelayed(watchdog, DEFAULT_WATCHDOG_MS);
    }

    private void cancelWatchdogLocked() {
        if (watchdog != null) {
            main.removeCallbacks(watchdog);
            watchdog = null;
        }
    }

    private static boolean queryMasterMute() throws Exception {
        String out = runService(new String[]{
                "/system/bin/service", "call", "audio", "6"
        });
        Matcher m = PARCEL.matcher(out);
        if (!m.find() || m.groupCount() < 2 || m.group(2) == null) {
            throw new IllegalStateException("unexpected parcel: " + out);
        }
        return "00000001".equalsIgnoreCase(m.group(2));
    }

    private static void setMasterMute(boolean mute) throws Exception {
        String flag = mute ? "1" : "0";
        String out = runService(new String[]{
                "/system/bin/service", "call", "audio", "7",
                "i32", flag, "i32", "0", "s16", "com.android.shell", "i32", "0"
        });
        Matcher m = PARCEL.matcher(out);
        if (!m.find() || !"00000000".equalsIgnoreCase(m.group(1))) {
            throw new IllegalStateException("setMasterMute parcel fail: " + out);
        }
    }

    private static String runService(String[] cmd) throws Exception {
        Process p = Runtime.getRuntime().exec(cmd);
        StringBuilder sb = new StringBuilder();
        try (BufferedReader br = new BufferedReader(new InputStreamReader(p.getInputStream()))) {
            String line;
            while ((line = br.readLine()) != null) {
                sb.append(line).append('\n');
            }
        }
        try (BufferedReader br = new BufferedReader(new InputStreamReader(p.getErrorStream()))) {
            String line;
            while ((line = br.readLine()) != null) {
                sb.append(line).append('\n');
            }
        }
        int code = p.waitFor();
        if (code != 0 && sb.length() == 0) {
            throw new IllegalStateException("service exit=" + code);
        }
        return sb.toString();
    }
}

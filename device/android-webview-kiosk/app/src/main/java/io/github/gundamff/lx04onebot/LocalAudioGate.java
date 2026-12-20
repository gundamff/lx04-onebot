package io.github.gundamff.lx04onebot;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.media.AudioManager;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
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
    private static final String PREFS_NAME = "lx04_local_audio_gate";
    private static final String PREF_RT_MUSIC_BASELINE = "rt_music_baseline";
    private static final String PREF_RT_SUPPRESSED = "rt_streams_suppressed";
    private static final String ACTION_VOLUME_CHANGED = "android.media.VOLUME_CHANGED_ACTION";
    private static final String EXTRA_VOLUME_STREAM_TYPE = "android.media.EXTRA_VOLUME_STREAM_TYPE";
    private static final String EXTRA_VOLUME_STREAM_VALUE = "android.media.EXTRA_VOLUME_STREAM_VALUE";
    private static final String EXTRA_PREV_VOLUME_STREAM_VALUE =
            "android.media.EXTRA_PREV_VOLUME_STREAM_VALUE";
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
    /** User-facing STREAM_MUSIC target while suppressed (survives re-clamp to mute stock prompts). */
    private int realtimeUserMusicVolume = -1;
    private boolean realtimeVolumeReceiverRegistered = false;
    /** Pending (oldHw,newHw) from our own setStreamVolume; VOLUME_CHANGED is async. */
    private int realtimePendingSelfOldVol = -1;
    private int realtimePendingSelfNewVol = -1;
    private long realtimePendingSelfUntilUptimeMs = 0L;
    private long realtimeLastProviderAdjustUptimeMs = 0L;
    private BroadcastReceiver realtimeVolumeReceiver;
    private RealtimeVolumeKeySession realtimeVolumeKeySession;

    private LocalAudioGate() {
        realtimeVolumeKeySession =
                new RealtimeVolumeKeySession(
                        new RealtimeVolumeKeySession.Listener() {
                            @Override
                            public void onVolumeKeyDirection(int direction) {
                                io.execute(() -> handleRealtimeVolumeKeyDirection(direction));
                            }

                            @Override
                            public int getUserMusicTarget() {
                                synchronized (lock) {
                                    return realtimeUserMusicVolume > 0 ? realtimeUserMusicVolume : 1;
                                }
                            }

                            @Override
                            public int getUserMusicMax() {
                                Context ctx = appContext;
                                AudioManager am =
                                        ctx != null
                                                ? (AudioManager)
                                                        ctx.getSystemService(Context.AUDIO_SERVICE)
                                                : null;
                                return RealtimeVolumeKeySession.resolveMusicMaxVolume(am);
                            }
                        });
    }

    public static LocalAudioGate get() {
        return INSTANCE;
    }

    public void init(Context context) {
        if (context == null) {
            return;
        }
        Context app = context.getApplicationContext();
        appContext = app != null ? app : context;
        recoverStaleRealtimeStreamSuppressLocked();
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
            Integer savedMusic = realtimeSavedSpeakerVolumes.get(AudioManager.STREAM_MUSIC);
            realtimeUserMusicVolume = savedMusic != null ? savedMusic : -1;
            persistRealtimeSuppressStateLocked();
            realtimeStreamsSuppressed = true;
            registerRealtimeVolumeListenerLocked();
            registerRealtimeVolumeKeySessionLocked();
            Log.i(TAG, "realtime non-voice streams suppressed reason=" + reason
                    + " streams=" + realtimeSavedSpeakerVolumes.size()
                    + " saved=" + realtimeSavedSpeakerVolumes
                    + " userMusicTarget=" + realtimeUserMusicVolume);
            return true;
        }
    }

    public boolean restoreRealtimeStreams(String reason) {
        synchronized (lock) {
            return restoreRealtimeStreamsLocked(reason);
        }
    }

    /**
     * Effective STREAM_MUSIC speaker index for downlink gain and end-of-session restore.
     * While suppressed this tracks in-session volume-key adjustments, not the muted hardware level.
     */
    public int getSavedMusicSpeakerVolume(int fallback) {
        synchronized (lock) {
            if (realtimeStreamsSuppressed && realtimeUserMusicVolume > 0) {
                return realtimeUserMusicVolume;
            }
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
        unregisterRealtimeVolumeListenerLocked();
        unregisterRealtimeVolumeKeySessionLocked();
        realtimeLastProviderAdjustUptimeMs = 0L;
        if (am != null) {
            for (Map.Entry<Integer, Integer> entry : realtimeSavedSpeakerVolumes.entrySet()) {
                int stream = entry.getKey();
                int baseline = entry.getValue();
                int restoreIndex = baseline;
                if (stream == AudioManager.STREAM_MUSIC && realtimeUserMusicVolume > 0) {
                    restoreIndex = realtimeUserMusicVolume;
                }
                try {
                    int curHw = readSpeakerVolume(am, stream);
                    if (curHw < 0) {
                        curHw = am.getStreamVolume(stream);
                    }
                    if (curHw >= 0 && curHw != restoreIndex) {
                        noteSelfInitiatedMusicVolumeWriteLocked(curHw, restoreIndex);
                    }
                    am.setStreamVolume(stream, restoreIndex, 0);
                } catch (Throwable t) {
                    Log.w(TAG, "realtime stream restore failed stream=" + stream
                            + " reason=" + reason + " " + t);
                }
                try {
                    int actual = readSpeakerVolume(am, stream);
                    if (actual >= 0 && actual != restoreIndex) {
                        Log.w(TAG, "realtime stream restore mismatch stream=" + stream
                                + " expected=" + restoreIndex + " baseline=" + baseline
                                + " actual=" + actual + " reason=" + reason);
                    }
                } catch (Throwable ignored) {
                }
            }
        }
        realtimeSavedSpeakerVolumes.clear();
        realtimeUserMusicVolume = -1;
        clearSelfInitiatedMusicVolumeWriteLocked();
        clearRealtimeSuppressPersistLocked();
        realtimeStreamsSuppressed = false;
        Log.i(TAG, "realtime non-voice streams restored reason=" + reason);
        return true;
    }

    private void registerRealtimeVolumeListenerLocked() {
        if (realtimeVolumeReceiverRegistered) {
            return;
        }
        Context ctx = appContext;
        if (ctx == null) {
            return;
        }
        if (realtimeVolumeReceiver == null) {
            realtimeVolumeReceiver = new BroadcastReceiver() {
                @Override
                public void onReceive(Context context, Intent intent) {
                    if (intent == null || !ACTION_VOLUME_CHANGED.equals(intent.getAction())) {
                        return;
                    }
                    int stream = intent.getIntExtra(EXTRA_VOLUME_STREAM_TYPE, -1);
                    if (stream != AudioManager.STREAM_MUSIC) {
                        return;
                    }
                    int newVol = intent.getIntExtra(EXTRA_VOLUME_STREAM_VALUE, -1);
                    int oldVol = intent.getIntExtra(EXTRA_PREV_VOLUME_STREAM_VALUE, -1);
                    if (newVol < 0 || oldVol < 0) {
                        return;
                    }
                    io.execute(() -> handleRealtimeMusicVolumeChanged(newVol, oldVol));
                }
            };
        }
        try {
            IntentFilter filter = new IntentFilter(ACTION_VOLUME_CHANGED);
            ctx.registerReceiver(realtimeVolumeReceiver, filter);
            realtimeVolumeReceiverRegistered = true;
        } catch (Throwable t) {
            Log.w(TAG, "realtime volume listener register failed " + t);
        }
    }

    private void unregisterRealtimeVolumeListenerLocked() {
        if (!realtimeVolumeReceiverRegistered) {
            return;
        }
        Context ctx = appContext;
        if (ctx != null && realtimeVolumeReceiver != null) {
            try {
                ctx.unregisterReceiver(realtimeVolumeReceiver);
            } catch (Throwable t) {
                Log.w(TAG, "realtime volume listener unregister failed " + t);
            }
        }
        realtimeVolumeReceiverRegistered = false;
    }

    private void registerRealtimeVolumeKeySessionLocked() {
        Context ctx = appContext;
        if (ctx == null || realtimeVolumeKeySession == null) {
            return;
        }
        try {
            realtimeVolumeKeySession.start(ctx);
        } catch (Throwable t) {
            Log.w(TAG, "realtime volume key session register failed " + t);
        }
    }

    private void unregisterRealtimeVolumeKeySessionLocked() {
        if (realtimeVolumeKeySession == null) {
            return;
        }
        try {
            realtimeVolumeKeySession.stop();
        } catch (Throwable t) {
            Log.w(TAG, "realtime volume key session unregister failed " + t);
        }
    }

    private void syncRealtimeVolumeKeySessionLocked(AudioManager am) {
        if (realtimeVolumeKeySession == null || !realtimeStreamsSuppressed) {
            return;
        }
        int max =
                am != null
                        ? RealtimeVolumeKeySession.resolveMusicMaxVolume(am)
                        : 20;
        int target = realtimeUserMusicVolume > 0 ? realtimeUserMusicVolume : 1;
        realtimeVolumeKeySession.syncUserTarget(target, max);
    }

    private void handleRealtimeVolumeKeyDirection(int direction) {
        synchronized (lock) {
            if (!realtimeStreamsSuppressed) {
                return;
            }
            Context ctx = appContext;
            AudioManager am =
                    ctx != null
                            ? (AudioManager) ctx.getSystemService(Context.AUDIO_SERVICE)
                            : null;
            if (am == null) {
                return;
            }
            int max = RealtimeVolumeKeySession.resolveMusicMaxVolume(am);
            int minTarget = 1;
            int prev = realtimeUserMusicVolume;
            int newTarget =
                    RealtimeMusicVolumeLogic.applyDirectionDeltaToTarget(
                            realtimeUserMusicVolume, direction, minTarget, max);
            if (newTarget == prev) {
                return;
            }
            realtimeLastProviderAdjustUptimeMs = SystemClock.uptimeMillis();
            realtimeUserMusicVolume = newTarget;
            persistRealtimeSuppressStateLocked();
            syncRealtimeVolumeKeySessionLocked(am);
            Log.i(TAG,
                    "realtime user music volume key dir=" + direction + " target=" + newTarget);
            try {
                reclampMusicStreamToSuppressFloorLocked(am);
            } catch (Throwable t) {
                Log.w(TAG, "realtime music re-clamp failed " + t);
            }
        }
    }

    private void handleRealtimeMusicVolumeChanged(int newVol, int oldVol) {
        synchronized (lock) {
            if (!realtimeStreamsSuppressed) {
                return;
            }
            if (newVol == oldVol) {
                return;
            }
            long now = SystemClock.uptimeMillis();
            if (RealtimeMusicVolumeLogic.shouldIgnoreVolumeBroadcastAfterProviderAdjust(
                    now,
                    realtimeLastProviderAdjustUptimeMs,
                    RealtimeMusicVolumeLogic.DEFAULT_PROVIDER_COALESCE_WINDOW_MS)) {
                return;
            }
            if (RealtimeMusicVolumeLogic.shouldIgnoreVolumeBroadcastAsSelfWrite(
                    oldVol,
                    newVol,
                    realtimePendingSelfOldVol,
                    realtimePendingSelfNewVol,
                    now,
                    realtimePendingSelfUntilUptimeMs)) {
                realtimePendingSelfUntilUptimeMs =
                        RealtimeMusicVolumeLogic.pendingAfterSelfWriteBroadcast(
                                oldVol,
                                newVol,
                                realtimePendingSelfOldVol,
                                realtimePendingSelfNewVol,
                                now,
                                realtimePendingSelfUntilUptimeMs);
                realtimePendingSelfOldVol = -1;
                realtimePendingSelfNewVol = -1;
                return;
            }
            Context ctx = appContext;
            AudioManager am = ctx != null
                    ? (AudioManager) ctx.getSystemService(Context.AUDIO_SERVICE) : null;
            if (am == null) {
                return;
            }
            int max = am.getStreamMaxVolume(AudioManager.STREAM_MUSIC);
            if (max <= 0) {
                max = 20;
            }
            int minTarget = 1;
            int newTarget = RealtimeMusicVolumeLogic.applyRelativeHwChangeToTarget(
                    realtimeUserMusicVolume, oldVol, newVol, minTarget, max);
            realtimeUserMusicVolume = newTarget;
            persistRealtimeSuppressStateLocked();
            syncRealtimeVolumeKeySessionLocked(am);
            Log.i(TAG, "realtime user music volume adjusted target=" + newTarget
                    + " hwChange=" + oldVol + "->" + newVol);
            try {
                reclampMusicStreamToSuppressFloorLocked(am);
            } catch (Throwable t) {
                Log.w(TAG, "realtime music re-clamp failed " + t);
            }
        }
    }

    private void noteSelfInitiatedMusicVolumeWriteLocked(int fromHw, int toHw) {
        realtimePendingSelfOldVol = fromHw;
        realtimePendingSelfNewVol = toHw;
        realtimePendingSelfUntilUptimeMs =
                SystemClock.uptimeMillis()
                        + RealtimeMusicVolumeLogic.DEFAULT_SELF_WRITE_IGNORE_WINDOW_MS;
    }

    private void clearSelfInitiatedMusicVolumeWriteLocked() {
        realtimePendingSelfOldVol = -1;
        realtimePendingSelfNewVol = -1;
        realtimePendingSelfUntilUptimeMs = 0L;
    }

    private int resolveSuppressFloorHwLocked(AudioManager am) {
        try {
            if (android.os.Build.VERSION.SDK_INT >= 28) {
                return am.getStreamMinVolume(AudioManager.STREAM_MUSIC);
            }
        } catch (Throwable ignored) {
        }
        return 1;
    }

    private void reclampMusicStreamToSuppressFloorLocked(AudioManager am) {
        int hw = readSpeakerVolume(am, AudioManager.STREAM_MUSIC);
        if (hw < 0) {
            hw = am.getStreamVolume(AudioManager.STREAM_MUSIC);
        }
        if (hw > 0) {
            int floor = resolveSuppressFloorHwLocked(am);
            noteSelfInitiatedMusicVolumeWriteLocked(hw, floor);
            am.setStreamVolume(AudioManager.STREAM_MUSIC, 0, 0);
        }
    }

    private SharedPreferences prefsLocked() {
        Context ctx = appContext;
        return ctx != null ? ctx.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE) : null;
    }

    private void persistRealtimeSuppressStateLocked() {
        SharedPreferences prefs = prefsLocked();
        if (prefs == null) {
            return;
        }
        Integer baseline = realtimeSavedSpeakerVolumes.get(AudioManager.STREAM_MUSIC);
        int target = realtimeUserMusicVolume > 0 ? realtimeUserMusicVolume
                : (baseline != null ? baseline : -1);
        prefs.edit()
                .putBoolean(PREF_RT_SUPPRESSED, true)
                .putInt(PREF_RT_MUSIC_BASELINE, baseline != null ? baseline : -1)
                .putInt("rt_music_user_target", target)
                .apply();
    }

    private void clearRealtimeSuppressPersistLocked() {
        SharedPreferences prefs = prefsLocked();
        if (prefs == null) {
            return;
        }
        prefs.edit()
                .remove(PREF_RT_SUPPRESSED)
                .remove(PREF_RT_MUSIC_BASELINE)
                .remove("rt_music_user_target")
                .apply();
    }

    /**
     * After process death, lift STREAM_MUSIC off the suppress floor using persisted user/baseline.
     * Skipped while a suppress session is active ({@link #realtimeStreamsSuppressed}). Does not run
     * on every {@link #init} when prefs are empty; only stale crash markers trigger a one-shot restore.
     */
    private void recoverStaleRealtimeStreamSuppressLocked() {
        if (realtimeStreamsSuppressed) {
            return;
        }
        SharedPreferences prefs = prefsLocked();
        if (prefs == null || !prefs.getBoolean(PREF_RT_SUPPRESSED, false)) {
            return;
        }
        int baseline = prefs.getInt(PREF_RT_MUSIC_BASELINE, -1);
        int userTarget = prefs.getInt("rt_music_user_target", baseline);
        int restoreIndex = userTarget > 0 ? userTarget : baseline;
        if (restoreIndex <= 0) {
            clearRealtimeSuppressPersistLocked();
            return;
        }
        Context ctx = appContext;
        AudioManager am = ctx != null
                ? (AudioManager) ctx.getSystemService(Context.AUDIO_SERVICE) : null;
        if (am == null) {
            return;
        }
        try {
            int cur = readSpeakerVolume(am, AudioManager.STREAM_MUSIC);
            if (cur < 0) {
                cur = am.getStreamVolume(AudioManager.STREAM_MUSIC);
            }
            if (cur >= 0 && cur != restoreIndex) {
                am.setStreamVolume(AudioManager.STREAM_MUSIC, restoreIndex, 0);
                Log.w(TAG, "recovered stale realtime STREAM_MUSIC suppress cur=" + cur
                        + " restored=" + restoreIndex);
            }
        } catch (Throwable t) {
            Log.w(TAG, "stale realtime suppress recovery failed " + t);
        } finally {
            clearRealtimeSuppressPersistLocked();
        }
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

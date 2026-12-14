package io.github.gundamff.lx04onebot;

import android.Manifest;
import android.content.Context;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.SystemClock;
import android.util.Log;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Lightweight on-device logcat watcher running inside {@link KioskKeepAliveService}.
 *
 * Uses a tightly filtered {@code /system/bin/logcat} tag spec (no shell, no pipes, no grep)
 * so CPU overhead on LX04 MT8167 stays minimal while catching official Xiaomi wake,
 * multi-device arbitration win/cancel, official alarms, ScrollText, and ASR final lines
 * directly on the speaker in ~1-5ms (eliminating the USB ADB -> PC bridge round-trip).
 *
 * Requires {@code android.permission.READ_LOGS} (granted via {@code pm grant}). When not
 * granted, reports {@link #isReadLogsGranted()} = false cleanly so the PC bridge fallback
 * remains active without crashing or busy-looping.
 */
final class LocalWakeWatcher {
    private static final String TAG = "Lx04LocalWake";
    private static final long MIN_RESTART_BACKOFF_MS = 1000L;
    private static final long MAX_RESTART_BACKOFF_MS = 8000L;
    // Skip any single buffered -T 1 line emitted right as logcat attaches so service restarts
    // never re-trigger an old wake from the ring buffer.
    private static final long INITIAL_FLUSH_SKIP_MS = 150L;

    private final Context appContext;
    private final LocalWakeStateMachine stateMachine;
    private final AtomicBoolean shouldRun = new AtomicBoolean(false);
    private volatile boolean activeStream = false;
    private volatile Process activeProcess;
    private volatile Thread watcherThread;

    LocalWakeWatcher(Context context, LocalWakeStateMachine stateMachine) {
        Context app = context != null ? context.getApplicationContext() : null;
        this.appContext = app != null ? app : context;
        this.stateMachine = stateMachine;
    }

    boolean isReadLogsGranted() {
        if (appContext == null) {
            return false;
        }
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) {
            return true;
        }
        try {
            return appContext.checkSelfPermission(Manifest.permission.READ_LOGS)
                    == PackageManager.PERMISSION_GRANTED;
        } catch (Throwable ignored) {
            return false;
        }
    }

    boolean isRunning() {
        Thread t = watcherThread;
        return shouldRun.get() && activeStream && t != null && t.isAlive();
    }

    synchronized void start() {
        if (shouldRun.get() && watcherThread != null && watcherThread.isAlive()) {
            return;
        }
        shouldRun.set(true);
        Thread t = new Thread(this::watchLoop, "lx04-local-wake-watch");
        t.setDaemon(true);
        watcherThread = t;
        t.start();
    }

    synchronized void stop() {
        shouldRun.set(false);
        activeStream = false;
        Process p = activeProcess;
        activeProcess = null;
        if (p != null) {
            try {
                p.destroy();
            } catch (Throwable ignored) {
            }
        }
        Thread t = watcherThread;
        watcherThread = null;
        if (t != null && t != Thread.currentThread()) {
            t.interrupt();
        }
    }

    private void watchLoop() {
        long backoffMs = MIN_RESTART_BACKOFF_MS;
        boolean permissionWaitLogged = false;
        while (shouldRun.get() && !Thread.currentThread().isInterrupted()) {
            boolean granted = isReadLogsGranted();
            if (!granted) {
                activeStream = false;
                if (!permissionWaitLogged) {
                    permissionWaitLogged = true;
                    Log.w(TAG, "READ_LOGS not granted yet; waiting before starting local wake logcat watcher");
                    SpeakerApiContract.SyncedDeviceConfig cfg = stateMachine.getConfig();
                    DuplexTimelineLogger.log(
                            appContext,
                            stateMachine.getCurrentEpoch(),
                            0L,
                            "local_wake_watcher_start",
                            "readLogsGranted=false mode=" + DuplexTimelineLogger.sanitizeToken(cfg.conversationMode)
                                    + " wakePolicy=" + DuplexTimelineLogger.sanitizeToken(cfg.wakeTriggerPolicy)
                    );
                }
                SystemClock.sleep(3000L);
                continue;
            }
            permissionWaitLogged = false;

            Process proc = null;
            try {
                SpeakerApiContract.SyncedDeviceConfig cfg = stateMachine.getConfig();
                ProcessBuilder pb = new ProcessBuilder(
                        "/system/bin/logcat",
                        "-b", "main",
                        "-v", "threadtime",
                        "-T", "1",
                        "VpmService:I",
                        "MICO.speech:D",
                        "MICO.wake:I",
                        "MICO.cap:I",
                        "MICO.alarm:I",
                        "MICO.reminder:I",
                        "MICO.alert:I",
                        "ActivityManager:I",
                        "mdspeech:I",
                        "XiaoAi:I",
                        "*:S"
                );
                pb.redirectErrorStream(true);
                proc = pb.start();
                activeProcess = proc;
                activeStream = true;
                backoffMs = MIN_RESTART_BACKOFF_MS;
                long attachedAtMs = SystemClock.elapsedRealtime();
                boolean skippedInitialBufferedLine = false;

                Log.i(TAG, "local wake logcat watcher started (READ_LOGS granted)");
                DuplexTimelineLogger.log(
                        appContext,
                        stateMachine.getCurrentEpoch(),
                        0L,
                        "local_wake_watcher_start",
                        "readLogsGranted=true mode=" + DuplexTimelineLogger.sanitizeToken(cfg.conversationMode)
                                + " wakePolicy=" + DuplexTimelineLogger.sanitizeToken(cfg.wakeTriggerPolicy)
                );

                try (BufferedReader br = new BufferedReader(
                        new InputStreamReader(proc.getInputStream(), StandardCharsets.UTF_8)
                )) {
                    String line;
                    while (shouldRun.get() && (line = br.readLine()) != null) {
                        if (line.isEmpty() || line.startsWith("--------- beginning of")) {
                            continue;
                        }
                        long nowMs = SystemClock.elapsedRealtime();
                        if (!skippedInitialBufferedLine && (nowMs - attachedAtMs) <= INITIAL_FLUSH_SKIP_MS) {
                            skippedInitialBufferedLine = true;
                            continue;
                        }
                        skippedInitialBufferedLine = true;
                        try {
                            stateMachine.onLogcatLine(line, nowMs);
                        } catch (Throwable lineErr) {
                            Log.w(TAG, "local wake line handling error: " + lineErr.getClass().getSimpleName());
                        }
                    }
                }
            } catch (Throwable t) {
                if (shouldRun.get()) {
                    Log.w(TAG, "local wake watcher stream error: " + t.getClass().getSimpleName());
                    DuplexTimelineLogger.log(
                            appContext,
                            stateMachine.getCurrentEpoch(),
                            0L,
                            "local_wake_watcher_error",
                            "errClass=" + DuplexTimelineLogger.sanitizeToken(t.getClass().getSimpleName())
                                    + " readLogsGranted=" + isReadLogsGranted()
                    );
                }
            } finally {
                activeStream = false;
                if (activeProcess == proc) {
                    activeProcess = null;
                }
                if (proc != null) {
                    try {
                        proc.destroy();
                    } catch (Throwable ignored) {
                    }
                }
            }

            if (shouldRun.get()) {
                SystemClock.sleep(backoffMs);
                backoffMs = Math.min(MAX_RESTART_BACKOFF_MS, backoffMs * 2L);
            }
        }
    }
}

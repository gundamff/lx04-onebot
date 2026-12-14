package io.github.gundamff.lx04onebot;

import android.app.AlarmManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.graphics.Color;
import android.graphics.PixelFormat;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;
import android.provider.Settings;
import android.util.Log;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;
import android.widget.TextView;

/**
 * Lightweight foreground keep-alive service for 老爱桌面 (io.github.gundamff.lx04onebot).
 *
 * Responsibilities:
 * 1. Keeps an ongoing foreground notification tapping back into MainActivity.
 * 2. stopWithTask=false + onTaskRemoved best-effort relaunch if the task is merely removed.
 * 3. Shows and periodically re-asserts an auxiliary SYSTEM_ALERT_WINDOW return bubble while
 *    MainActivity is backgrounded/unfocused (detecting torn-down or detached WindowManager views
 *    instead of skipping solely because a local View reference is non-null).
 * 4. Emits periodic heartbeats (with focused=true/false) to the separate-UID :reopen watchdog
 *    package (io.github.gundamff.lx04onebot.reopen) so cross-UID re-entry and force-stop recovery
 *    stay in sync.
 *
 * Honest limit: if com.xiaomi.micolauncher force-stops io.github.gundamff.lx04onebot,
 * Android terminates this entire UID (including START_STICKY, overlay, and own alarms).
 * Cross-UID recovery is handled by the companion :reopen APK.
 */
public class KioskKeepAliveService extends Service {
    public static final String ACTION_ACTIVITY_FOREGROUND = "io.github.gundamff.lx04onebot.ACTION_ACTIVITY_FOREGROUND";
    public static final String ACTION_ACTIVITY_BACKGROUND = "io.github.gundamff.lx04onebot.ACTION_ACTIVITY_BACKGROUND";
    public static final String ACTION_HEARTBEAT = "io.github.gundamff.lx04onebot.ACTION_HEARTBEAT";
    public static final String ACTION_RETURN_TO_ORB = MainActivity.ACTION_RETURN_TO_ORB;
    public static final String ACTION_AUDIO_MUTE = LocalAudioGate.ACTION_AUDIO_MUTE;
    public static final String ACTION_AUDIO_RESTORE = LocalAudioGate.ACTION_AUDIO_RESTORE;
    public static final String ACTION_PLAY_TTS = MainActivity.ACTION_PLAY_TTS;
    public static final String ACTION_STOP_TTS = "io.github.gundamff.lx04onebot.ACTION_STOP_TTS";
    public static final String ACTION_START_REALTIME_MIC =
            "io.github.gundamff.lx04onebot.ACTION_START_REALTIME_MIC";
    public static final String ACTION_STOP_REALTIME_MIC =
            "io.github.gundamff.lx04onebot.ACTION_STOP_REALTIME_MIC";
    public static final String ACTION_CONFIGURE_API = "io.github.gundamff.lx04onebot.ACTION_CONFIGURE_API";
    public static final String EXTRA_API_HTTP_PORT = "api_http_port";
    public static final String ACTION_SHOW_CONVERSATION_OVERLAY =
            "io.github.gundamff.lx04onebot.action.SHOW_CONVERSATION_OVERLAY";
    public static final String ACTION_HIDE_CONVERSATION_OVERLAY =
            "io.github.gundamff.lx04onebot.action.HIDE_CONVERSATION_OVERLAY";

    private static final String PREFS = "lx04_kiosk";
    private static final String KEY_URL = "ui_url";
    private static final String KEY_API_HTTP_PORT = "api_http_port";
    private static final String KEY_PHONEBOX_PACKAGE = "phonebox_package";
    private static final String TAG_API = "Lx04SpeakerApi";

    private static final String REOPEN_PACKAGE = "io.github.gundamff.lx04onebot.reopen";
    private static final String REOPEN_RECEIVER = "io.github.gundamff.lx04onebot.reopen.WatchdogReceiver";

    private static final String CHANNEL_ID = "lx04_kiosk_keepalive";
    private static final int NOTIFICATION_ID = 1004;
    private static final int TASK_REMOVED_REQUEST_CODE = 1041;
    private static final long HEARTBEAT_INTERVAL_MS = 15000L;
    private static final long OVERLAY_ASSERT_INTERVAL_MS = 4000L;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private WindowManager windowManager;
    private View overlayBubble;
    private WindowManager.LayoutParams overlayLayoutParams;
    private boolean mainFocused = false;
    private ConversationOverlayHelper conversationOverlay;
    private ProactiveSpeakCoordinator speakCoordinator;
    private SpeakerHttpServer speakerHttpServer;

    private final Runnable heartbeatTask = new Runnable() {
        @Override
        public void run() {
            sendHeartbeatToWatchdog();
            handler.postDelayed(this, HEARTBEAT_INTERVAL_MS);
        }
    };

    private final Runnable overlayAssertTask = new Runnable() {
        @Override
        public void run() {
            if (mainFocused) {
                return;
            }
            ensureReopenBubbleVisible();
            handler.postDelayed(this, OVERLAY_ASSERT_INTERVAL_MS);
        }
    };

    private static boolean isViewAttached(View view) {
        if (view == null) {
            return false;
        }
        if (!view.isAttachedToWindow()) {
            return false;
        }
        if (view.getWindowToken() == null || view.getParent() == null) {
            return false;
        }
        return view.getVisibility() == View.VISIBLE;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        DuplexTimelineLogger.init(this);
        windowManager = (WindowManager) getSystemService(Context.WINDOW_SERVICE);
        conversationOverlay = new ConversationOverlayHelper(this);
        conversationOverlay.setForegroundCallback(
                () -> new AndroidDeviceBridge().bringPhoneBoxToFrontBestEffort());
        promoteToForeground();
        // Capture thread exists before the first wake. Arming it later does not
        // wait on this main looper (XiaoAI defers startForegroundService until ASR ends).
        WakeSpeechHelper.ensureRealtimeMicWorker();
        initAndStartSpeakerHttpServer(false);
        handler.post(heartbeatTask);
    }

    private int readConfiguredHttpPort() {
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        int stored = prefs.getInt(KEY_API_HTTP_PORT, BuildConfig.DEFAULT_API_HTTP_PORT);
        return SpeakerApiContract.sanitizePort(stored);
    }

    private void persistHttpPort(int rawPort) {
        int safe = SpeakerApiContract.sanitizePort(rawPort);
        getSharedPreferences(PREFS, MODE_PRIVATE)
                .edit()
                .putInt(KEY_API_HTTP_PORT, safe)
                .commit();
    }

    private String readPersistedUiUrl() {
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        String stored = prefs.getString(KEY_URL, BuildConfig.DEFAULT_UI_URL);
        return (stored != null && !stored.trim().isEmpty()) ? stored.trim() : BuildConfig.DEFAULT_UI_URL;
    }

    private void maybeUpdatePersistedUiUrl(String candidateUrl, boolean force) {
        if (candidateUrl == null || candidateUrl.trim().isEmpty()) {
            return;
        }
        String origin = SpeakerApiContract.extractOrigin(candidateUrl);
        if (origin.isEmpty()) {
            return;
        }
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        String existing = prefs.getString(KEY_URL, null);
        boolean existingEmptyOrLoopback = existing == null
                || existing.trim().isEmpty()
                || SpeakerApiContract.isLoopbackOrigin(SpeakerApiContract.extractOrigin(existing));
        if (force || existingEmptyOrLoopback || !SpeakerApiContract.isLoopbackOrigin(origin)) {
            prefs.edit().putString(KEY_URL, candidateUrl.trim()).commit();
        }
    }

    private synchronized void initAndStartSpeakerHttpServer(boolean restartIfPortChanged) {
        int targetPort = readConfiguredHttpPort();
        if (speakerHttpServer != null && speakerHttpServer.isRunning()) {
            if (!restartIfPortChanged || speakerHttpServer.getPort() == targetPort) {
                return;
            }
            speakerHttpServer.stop();
            speakerHttpServer = null;
        }
        if (speakCoordinator == null) {
            speakCoordinator = new ProactiveSpeakCoordinator(new AndroidDeviceBridge(), new HostAssistClient());
        }
        SpeakerHttpServer server = new SpeakerHttpServer(
                "0.0.0.0",
                targetPort,
                speakCoordinator,
                new SpeakerHttpServer.Logger() {
                    @Override public void info(String msg) { Log.i(TAG_API, msg); }
                    @Override public void warn(String msg) { Log.w(TAG_API, msg); }
                },
                new SpeakerHttpServer.MicControl() {
                    @Override
                    public boolean arm(String startUrl, int epoch) {
                        return WakeSpeechHelper.armRealtimeMicUplink(
                                KioskKeepAliveService.this, startUrl, epoch);
                    }

                    @Override
                    public void disarm(int epoch) {
                        WakeSpeechHelper.stopRealtimeMicUplink(epoch);
                    }

                    @Override
                    public void setCallRouteAllowed(boolean allowed, int epoch) {
                        WakeSpeechHelper.setRealtimeCallRouteAllowed(allowed, epoch);
                    }

                    @Override
                    public boolean startNativeDuplex(java.util.Map<String, Object> body, int epoch) {
                        return WakeSpeechHelper.armRealtimeNativeDuplex(
                                KioskKeepAliveService.this,
                                body,
                                epoch,
                                conversationOverlay
                        );
                    }

                    @Override
                    public void stopNativeDuplex(int epoch) {
                        WakeSpeechHelper.stopRealtimeNativeDuplex(epoch);
                    }
                }
        );
        try {
            server.start();
            speakerHttpServer = server;
        } catch (Throwable t) {
            Log.e(TAG_API, "Failed to start SpeakerHttpServer on port " + targetPort, t);
        }
    }

    private synchronized void stopSpeakerHttpServer() {
        if (speakerHttpServer != null) {
            try {
                speakerHttpServer.stop();
            } catch (Throwable ignored) {
            }
            speakerHttpServer = null;
        }
    }

    private final class AndroidDeviceBridge implements ProactiveSpeakCoordinator.DeviceBridge {
        @Override
        public String getAppName() {
            return getString(R.string.app_name);
        }

        @Override
        public String getPackageName() {
            return KioskKeepAliveService.this.getPackageName();
        }

        @Override
        public String getVersionName() {
            return BuildConfig.VERSION_NAME;
        }

        @Override
        public String getPersistedUiUrl() {
            return readPersistedUiUrl();
        }

        @Override
        public int getHttpPort() {
            SpeakerHttpServer srv = speakerHttpServer;
            return srv != null ? srv.getPort() : readConfiguredHttpPort();
        }

        @Override
        public boolean isPhoneBoxInstalled() {
            try {
                PackageManager pm = getPackageManager();
                if (pm == null) {
                    return false;
                }
                String pkg = getSharedPreferences(PREFS, MODE_PRIVATE)
                        .getString(KEY_PHONEBOX_PACKAGE, BuildConfig.DEFAULT_PHONEBOX_PACKAGE);
                if (pkg == null || pkg.trim().isEmpty()) {
                    pkg = BuildConfig.DEFAULT_PHONEBOX_PACKAGE;
                }
                return pm.getLaunchIntentForPackage(pkg.trim()) != null;
            } catch (Throwable ignored) {
                return false;
            }
        }

        @Override
        public boolean isAudioMuted() {
            return LocalAudioGate.get().isMuted();
        }

        @Override
        public boolean isTtsPlaybackActive() {
            return WakeSpeechHelper.isActiveSession();
        }

        @Override
        public void restoreAudioGate(String reason) {
            LocalAudioGate.get().restore(reason);
        }

        @SuppressWarnings("deprecation")
        @Override
        public void wakeScreenBestEffort() {
            try {
                PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
                if (pm != null) {
                    PowerManager.WakeLock wl = pm.newWakeLock(
                            PowerManager.SCREEN_BRIGHT_WAKE_LOCK | PowerManager.ACQUIRE_CAUSES_WAKEUP,
                            "lx04onebot:proactive_wake"
                    );
                    wl.setReferenceCounted(false);
                    wl.acquire(4000L);
                }
            } catch (Throwable ignored) {
                // Best-effort screen wakeup on LX04.
            }
        }

        @Override
        public void bringPhoneBoxToFrontBestEffort() {
            try {
                PackageManager pm = getPackageManager();
                if (pm == null) {
                    return;
                }
                String pkg = getSharedPreferences(PREFS, MODE_PRIVATE)
                        .getString(KEY_PHONEBOX_PACKAGE, BuildConfig.DEFAULT_PHONEBOX_PACKAGE);
                if (pkg == null || pkg.trim().isEmpty()) {
                    pkg = BuildConfig.DEFAULT_PHONEBOX_PACKAGE;
                }
                Intent launch = pm.getLaunchIntentForPackage(pkg.trim());
                if (launch != null) {
                    launch.addFlags(
                            Intent.FLAG_ACTIVITY_NEW_TASK
                                    | Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED
                                    | Intent.FLAG_ACTIVITY_REORDER_TO_FRONT
                    );
                    startActivity(launch);
                }
            } catch (Throwable ignored) {
                // Best-effort foreground PhoneBox activation.
            }
        }

        @Override
        public void showLegacyOrbFallback(String state, String subtitle, String userText, String audioUrl) {
            try {
                Intent launch = buildMainLaunchIntent();
                boolean hasAudio = audioUrl != null && !audioUrl.trim().isEmpty();
                launch.setAction(hasAudio ? MainActivity.ACTION_PLAY_TTS : MainActivity.ACTION_RETURN_TO_ORB);
                launch.putExtra(MainActivity.EXTRA_STAGE, "orb");
                launch.putExtra(MainActivity.EXTRA_ASR_MODE, MainActivity.ASR_MODE_OFFICIAL_INTERCEPT);
                launch.putExtra(MainActivity.EXTRA_SKIP_WAKE_SPEECH, true);
                launch.putExtra(MainActivity.EXTRA_SKIP_AUDIO_MUTE, true);
                if (state != null && !state.isEmpty()) {
                    launch.putExtra(MainActivity.EXTRA_ORB_STATE, state);
                }
                if (subtitle != null) {
                    launch.putExtra(MainActivity.EXTRA_REPLY_TEXT, subtitle);
                }
                if (userText != null) {
                    launch.putExtra(MainActivity.EXTRA_USER_TEXT, userText);
                }
                if (hasAudio) {
                    launch.putExtra(MainActivity.EXTRA_TTS_AUDIO_URL, audioUrl.trim());
                }
                startActivity(launch);
            } catch (Throwable t) {
                Log.w(TAG_API, "showLegacyOrbFallback failed: " + t.getMessage());
            }
        }

        @Override
        public boolean playStreamAlarmTts(String hostOrigin, String audioUrl, final Runnable onFinished) {
            Runnable asyncFinish = null;
            if (onFinished != null) {
                asyncFinish = new Runnable() {
                    @Override
                    public void run() {
                        Thread t = new Thread(onFinished, "lx04-proactive-done");
                        t.setDaemon(true);
                        t.start();
                    }
                };
            }
            return WakeSpeechHelper.playExternalTtsService(
                    KioskKeepAliveService.this,
                    hostOrigin,
                    audioUrl,
                    asyncFinish
            );
        }

        @Override
        public void stopPlayback() {
            WakeSpeechHelper.stop(KioskKeepAliveService.this);
        }

        @Override
        public void logInfo(String message) {
            // Log under WakeSpeechHelper.TAG so device_wake_bridge logcat watcher shares session guards.
            Log.i(WakeSpeechHelper.TAG, message);
        }

        @Override
        public void logWarn(String message) {
            Log.w(WakeSpeechHelper.TAG, message);
        }
    }

    private void promoteToForeground() {
        ensureChannel();
        Intent launch = buildMainLaunchIntent();
        PendingIntent pending = PendingIntent.getActivity(
                this,
                0,
                launch,
                PendingIntent.FLAG_UPDATE_CURRENT | pendingImmutable()
        );
        Notification.Builder builder;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            builder = new Notification.Builder(this, CHANNEL_ID);
        } else {
            builder = new Notification.Builder(this);
        }
        Notification notification = builder
                .setContentTitle(getString(R.string.keepalive_notification_title))
                .setContentText(getString(R.string.keepalive_notification_text))
                .setSmallIcon(R.drawable.ic_lx04_notify)
                .setContentIntent(pending)
                .setOngoing(true)
                .build();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            int type = ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC;
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                type |= ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE;
            }
            try {
                startForeground(NOTIFICATION_ID, notification, type);
            } catch (Throwable t) {
                Log.w(WakeSpeechHelper.TAG, "startForeground mic type failed, dataSync only: " + t);
                startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
            }
        } else {
            startForeground(NOTIFICATION_ID, notification);
        }
    }

    private Intent buildMainLaunchIntent() {
        Intent launch = new Intent(this, MainActivity.class);
        launch.addFlags(
                Intent.FLAG_ACTIVITY_NEW_TASK
                        | Intent.FLAG_ACTIVITY_SINGLE_TOP
                        | Intent.FLAG_ACTIVITY_CLEAR_TOP
                        | Intent.FLAG_ACTIVITY_REORDER_TO_FRONT
        );
        return launch;
    }

    private Intent buildReturnToOrbIntent() {
        Intent launch = buildMainLaunchIntent();
        launch.setAction(MainActivity.ACTION_RETURN_TO_ORB);
        launch.putExtra(MainActivity.EXTRA_STAGE, "orb");
        return launch;
    }

    private void ensureChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) {
            return;
        }
        NotificationChannel channel = new NotificationChannel(
                CHANNEL_ID,
                getString(R.string.keepalive_channel_name),
                NotificationManager.IMPORTANCE_LOW
        );
        channel.setDescription(getString(R.string.keepalive_channel_desc));
        NotificationManager nm = getSystemService(NotificationManager.class);
        if (nm != null) {
            nm.createNotificationChannel(channel);
        }
    }

    private static int pendingImmutable() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            return PendingIntent.FLAG_IMMUTABLE;
        }
        return 0;
    }

    /**
     * Mic intents are handled before the speaker HTTP server init. A stuck
     * {@code AudioRecord.stop()} must not run on this main-thread call: official
     * XiaoAI can hold the mic for the whole utterance, and PLAY_TTS is queued
     * behind onStartCommand.
     */
    private void dispatchRealtimeMicCommand(Intent intent, String action) {
        int epoch = intent != null ? intent.getIntExtra("mic_epoch", 0) : 0;
        if (ACTION_STOP_REALTIME_MIC.equals(action)) {
            WakeSpeechHelper.stopRealtimeMicUplink(epoch);
            return;
        }
        String startUrl = intent != null ? intent.getStringExtra(MainActivity.EXTRA_START_URL) : null;
        if (startUrl != null && !startUrl.trim().isEmpty()) {
            maybeUpdatePersistedUiUrl(startUrl, false);
            // Device cannot POST mic frames to the host's loopback. Prefer the
            // persisted LAN origin when the intent still carries 127.0.0.1.
            String intentOrigin = SpeakerApiContract.extractOrigin(startUrl);
            String persisted = readPersistedUiUrl();
            String persistedOrigin = SpeakerApiContract.extractOrigin(persisted);
            if (SpeakerApiContract.isLoopbackOrigin(intentOrigin)
                    && !persistedOrigin.isEmpty()
                    && !SpeakerApiContract.isLoopbackOrigin(persistedOrigin)) {
                Log.i(WakeSpeechHelper.TAG,
                        "realtime_mic ignore loopback start_url=" + startUrl
                                + " use persisted=" + persisted);
                startUrl = persisted;
            }
        } else {
            startUrl = readPersistedUiUrl();
        }
        WakeSpeechHelper.startRealtimeMicUplink(this, startUrl, epoch);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        promoteToForeground();
        String action = intent != null ? intent.getAction() : null;
        // Log before any lock or HTTP-server work. The capture thread logs
        // "realtime_mic start" as soon as it runs; a blocked AudioRecord.stop
        // stays on that thread. Official recognizer release is the bridge's job
        // before this intent, and the capture loop retries until the mic opens.
        Log.i(WakeSpeechHelper.TAG, "keepalive onStartCommand action=" + action + " startId=" + startId);
        if (action != null && (ACTION_START_REALTIME_MIC.equals(action)
                || ACTION_STOP_REALTIME_MIC.equals(action)
                || ACTION_STOP_TTS.equals(action)
                || ACTION_AUDIO_MUTE.equals(action)
                || ACTION_AUDIO_RESTORE.equals(action)
                || ACTION_SHOW_CONVERSATION_OVERLAY.equals(action)
                || ACTION_HIDE_CONVERSATION_OVERLAY.equals(action)
                || ACTION_RETURN_TO_ORB.equals(action))) {
            int cmdEpoch = intent != null ? intent.getIntExtra("mic_epoch", 0) : 0;
            String shortAct = action.substring(action.lastIndexOf('.') + 1);
            DuplexTimelineLogger.log(
                    this,
                    cmdEpoch,
                    DoubaoSeeduplexNativeSession.get().getCurrentSessionId(),
                    "keepalive_cmd",
                    "action=" + DuplexTimelineLogger.sanitizeToken(shortAct) + " startId=" + startId
            );
        }
        if (ACTION_START_REALTIME_MIC.equals(action) || ACTION_STOP_REALTIME_MIC.equals(action)) {
            dispatchRealtimeMicCommand(intent, action);
            sendHeartbeatToWatchdog();
            return START_STICKY;
        }
        if (ACTION_CONFIGURE_API.equals(action)) {
            if (intent != null && intent.hasExtra(EXTRA_API_HTTP_PORT)) {
                persistHttpPort(intent.getIntExtra(EXTRA_API_HTTP_PORT, BuildConfig.DEFAULT_API_HTTP_PORT));
            }
            if (intent != null) {
                String startUrl = intent.getStringExtra(MainActivity.EXTRA_START_URL);
                if (startUrl != null && !startUrl.trim().isEmpty()) {
                    maybeUpdatePersistedUiUrl(startUrl, true);
                }
            }
            initAndStartSpeakerHttpServer(true);
            sendHeartbeatToWatchdog();
            return START_STICKY;
        }
        initAndStartSpeakerHttpServer(false);
        if (ACTION_AUDIO_MUTE.equals(action)) {
            LocalAudioGate.get().muteAsync("keepalive_mute");
        } else if (ACTION_AUDIO_RESTORE.equals(action)) {
            LocalAudioGate.get().restoreAsync("keepalive_restore");
        } else if (ACTION_PLAY_TTS.equals(action)) {
            // PhoneBox Page mode: play TTS directly on STREAM_ALARM inside this foreground service
            // without launching an overlay Activity over PhoneBox.
            // Kick off unmute immediately; WakeSpeechHelper.onPrepared also awaits
            // LocalAudioGate.ensureUnmutedForPlayback() + pre-start settle before player.start().
            LocalAudioGate.get().restoreAsync("service_play_tts_unmute");
            String audioUrl = intent != null ? intent.getStringExtra(MainActivity.EXTRA_TTS_AUDIO_URL) : null;
            String startUrl = intent != null ? intent.getStringExtra(MainActivity.EXTRA_START_URL) : null;
            if (startUrl != null && !startUrl.trim().isEmpty()) {
                maybeUpdatePersistedUiUrl(startUrl, false);
            } else {
                startUrl = readPersistedUiUrl();
            }
            if (audioUrl != null && !audioUrl.trim().isEmpty()) {
                WakeSpeechHelper.playExternalTtsService(this, startUrl, audioUrl.trim());
            }
        } else if (ACTION_STOP_TTS.equals(action)) {
            WakeSpeechHelper.stopPlaybackOnly(this);
        } else if (ACTION_SHOW_CONVERSATION_OVERLAY.equals(action)) {
            stopOverlayAssertLoop();
            hideReopenBubble();
            if (conversationOverlay != null) {
                conversationOverlay.show();
            }
            try {
                startActivity(buildReturnToOrbIntent());
            } catch (Exception ignored) {
            }
        } else if (ACTION_HIDE_CONVERSATION_OVERLAY.equals(action)) {
            if (conversationOverlay != null) {
                conversationOverlay.hide();
            }
            hideReopenBubble();
            stopOverlayAssertLoop();
        } else if (ACTION_RETURN_TO_ORB.equals(action)) {
            LocalAudioGate.get().muteAsync("keepalive_return_to_orb");
            stopOverlayAssertLoop();
            hideReopenBubble();
            if (conversationOverlay != null) {
                conversationOverlay.show();
            }
            try {
                startActivity(buildReturnToOrbIntent());
            } catch (Exception ignored) {
                // Best-effort foreground return on voice wake.
            }
        } else if (ACTION_ACTIVITY_FOREGROUND.equals(action)) {
            mainFocused = true;
            stopOverlayAssertLoop();
            hideReopenBubble();
        } else if (ACTION_ACTIVITY_BACKGROUND.equals(action)) {
            mainFocused = false;
            ensureReopenBubbleVisible();
            startOverlayAssertLoop();
        } else if (!mainFocused) {
            // Service started/restarted (e.g., START_STICKY or boot) without MainActivity focus.
            ensureReopenBubbleVisible();
            startOverlayAssertLoop();
        }
        sendHeartbeatToWatchdog();
        return START_STICKY;
    }

    @Override
    public void onTaskRemoved(Intent rootIntent) {
        super.onTaskRemoved(rootIntent);
        mainFocused = false;
        ensureReopenBubbleVisible();
        startOverlayAssertLoop();
        sendHeartbeatToWatchdog();

        // Best-effort relaunch when task is swiped/cleared without a UID force-stop.
        try {
            startActivity(buildMainLaunchIntent());
        } catch (Exception ignored) {
            // Fall through to short inexact alarm fallback below.
        }
        try {
            AlarmManager am = (AlarmManager) getSystemService(Context.ALARM_SERVICE);
            if (am != null) {
                PendingIntent pi = PendingIntent.getActivity(
                        getApplicationContext(),
                        TASK_REMOVED_REQUEST_CODE,
                        buildMainLaunchIntent(),
                        PendingIntent.FLAG_UPDATE_CURRENT | pendingImmutable()
                );
                am.set(
                        AlarmManager.ELAPSED_REALTIME,
                        SystemClock.elapsedRealtime() + 1500L,
                        pi
                );
            }
        } catch (Exception ignored) {
            // Best-effort only; force-stop clears same-UID alarms anyway.
        }
    }

    private void startOverlayAssertLoop() {
        handler.removeCallbacks(overlayAssertTask);
        handler.postDelayed(overlayAssertTask, OVERLAY_ASSERT_INTERVAL_MS);
    }

    private void stopOverlayAssertLoop() {
        handler.removeCallbacks(overlayAssertTask);
    }

    private void ensureReopenBubbleVisible() {
        // BUBBLE_DISABLED_FOR_PHONEBOX: PhoneBox is standby; never show 老爱桌面 pill.
        hideReopenBubble();
    }

    private void hideReopenBubble() {
        View viewToRemove = overlayBubble;
        overlayBubble = null;
        overlayLayoutParams = null;
        if (viewToRemove != null && windowManager != null) {
            try {
                windowManager.removeViewImmediate(viewToRemove);
            } catch (Exception ignored) {
                try {
                    windowManager.removeView(viewToRemove);
                } catch (Exception ignoredAgain) {
                    // View may already be detached.
                }
            }
        }
    }

    private void sendHeartbeatToWatchdog() {
        try {
            Intent hb = new Intent(ACTION_HEARTBEAT);
            hb.setComponent(new ComponentName(REOPEN_PACKAGE, REOPEN_RECEIVER));
            hb.putExtra("ts", System.currentTimeMillis());
            hb.putExtra("focused", mainFocused);
            sendBroadcast(hb);
        } catch (Exception ignored) {
            // Companion :reopen package is optional at runtime.
        }
    }

    private int dpToPx(int dp) {
        return Math.round(TypedValue.applyDimension(
                TypedValue.COMPLEX_UNIT_DIP,
                dp,
                getResources().getDisplayMetrics()
        ));
    }

    @Override
    public void onDestroy() {
        mainFocused = false;
        DuplexTimelineLogger.log(
                this,
                0,
                DoubaoSeeduplexNativeSession.get().getCurrentSessionId(),
                "keepalive_destroy",
                "duplexActive=" + DoubaoSeeduplexNativeSession.get().isActive()
        );
        WakeSpeechHelper.stopRealtimeNativeDuplex(0);
        WakeSpeechHelper.stopRealtimeMicUplink();
        stopSpeakerHttpServer();
        sendHeartbeatToWatchdog();
        handler.removeCallbacksAndMessages(null);
        hideReopenBubble();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}

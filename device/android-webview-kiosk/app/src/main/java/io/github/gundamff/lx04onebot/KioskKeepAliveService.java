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
import android.content.pm.ServiceInfo;
import android.graphics.Color;
import android.graphics.PixelFormat;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.SystemClock;
import android.provider.Settings;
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
    public static final String ACTION_SHOW_CONVERSATION_OVERLAY =
            "io.github.gundamff.lx04onebot.action.SHOW_CONVERSATION_OVERLAY";
    public static final String ACTION_HIDE_CONVERSATION_OVERLAY =
            "io.github.gundamff.lx04onebot.action.HIDE_CONVERSATION_OVERLAY";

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
        windowManager = (WindowManager) getSystemService(Context.WINDOW_SERVICE);
        conversationOverlay = new ConversationOverlayHelper(this);
        promoteToForeground();
        handler.post(heartbeatTask);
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
            startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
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

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        promoteToForeground();
        String action = intent != null ? intent.getAction() : null;
        if (ACTION_AUDIO_MUTE.equals(action)) {
            LocalAudioGate.get().muteAsync("keepalive_mute");
        } else if (ACTION_AUDIO_RESTORE.equals(action)) {
            LocalAudioGate.get().restoreAsync("keepalive_restore");
        } else if (ACTION_PLAY_TTS.equals(action)) {
            // PhoneBox Page mode: play TTS directly on STREAM_ALARM inside this foreground service
            // without launching an overlay Activity over PhoneBox.
            // LX04 master_mute also silences STREAM_ALARM — unmute before our reply.
            LocalAudioGate.get().restoreAsync("service_play_tts_unmute");
            String audioUrl = intent != null ? intent.getStringExtra(MainActivity.EXTRA_TTS_AUDIO_URL) : null;
            String startUrl = intent != null ? intent.getStringExtra(MainActivity.EXTRA_START_URL) : null;
            if (startUrl == null || startUrl.trim().isEmpty()) {
                startUrl = getSharedPreferences("lx04_kiosk", MODE_PRIVATE)
                        .getString("ui_url", BuildConfig.DEFAULT_UI_URL);
            }
            if (audioUrl != null && !audioUrl.trim().isEmpty()) {
                WakeSpeechHelper.playExternalTtsService(this, startUrl, audioUrl.trim());
            }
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

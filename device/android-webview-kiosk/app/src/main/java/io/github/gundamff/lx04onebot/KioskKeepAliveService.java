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
 * Lightweight foreground keep-alive service for the LX04 WebView shell.
 *
 * Responsibilities:
 * 1. Keeps an ongoing foreground notification tapping back into MainActivity.
 * 2. stopWithTask=false + onTaskRemoved best-effort relaunch if the task is merely removed.
 * 3. Shows a compact SYSTEM_ALERT_WINDOW reopen bubble while MainActivity is backgrounded
 *    (when overlay permission is granted).
 * 4. Emits a periodic lightweight heartbeat to the separate-UID :reopen watchdog package
 *    (io.github.gundamff.lx04onebot.reopen) if installed.
 *
 * Honest limit: if com.xiaomi.micolauncher force-stops io.github.gundamff.lx04onebot,
 * Android terminates this entire UID (including START_STICKY, overlay, and own alarms).
 * Cross-UID recovery is handled by the companion :reopen APK.
 */
public class KioskKeepAliveService extends Service {
    public static final String ACTION_ACTIVITY_FOREGROUND = "io.github.gundamff.lx04onebot.ACTION_ACTIVITY_FOREGROUND";
    public static final String ACTION_ACTIVITY_BACKGROUND = "io.github.gundamff.lx04onebot.ACTION_ACTIVITY_BACKGROUND";
    public static final String ACTION_HEARTBEAT = "io.github.gundamff.lx04onebot.ACTION_HEARTBEAT";

    private static final String REOPEN_PACKAGE = "io.github.gundamff.lx04onebot.reopen";
    private static final String REOPEN_RECEIVER = "io.github.gundamff.lx04onebot.reopen.WatchdogReceiver";

    private static final String CHANNEL_ID = "lx04_kiosk_keepalive";
    private static final int NOTIFICATION_ID = 1004;
    private static final int TASK_REMOVED_REQUEST_CODE = 1041;
    private static final long HEARTBEAT_INTERVAL_MS = 15000L;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private WindowManager windowManager;
    private View overlayBubble;
    private boolean mainFocused = true;

    private final Runnable heartbeatTask = new Runnable() {
        @Override
        public void run() {
            sendHeartbeatToWatchdog();
            handler.postDelayed(this, HEARTBEAT_INTERVAL_MS);
        }
    };

    @Override
    public void onCreate() {
        super.onCreate();
        windowManager = (WindowManager) getSystemService(Context.WINDOW_SERVICE);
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

    private void ensureChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) {
            return;
        }
        NotificationChannel channel = new NotificationChannel(
                CHANNEL_ID,
                getString(R.string.keepalive_channel_name),
                NotificationManager.IMPORTANCE_LOW
        );
        channel.setDescription("LX04-OneBot WebView foreground keep-alive");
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
        if (intent != null && intent.getAction() != null) {
            String action = intent.getAction();
            if (ACTION_ACTIVITY_FOREGROUND.equals(action)) {
                mainFocused = true;
                hideReopenBubble();
            } else if (ACTION_ACTIVITY_BACKGROUND.equals(action)) {
                mainFocused = false;
                showReopenBubbleIfAllowed();
            }
        }
        sendHeartbeatToWatchdog();
        return START_STICKY;
    }

    @Override
    public void onTaskRemoved(Intent rootIntent) {
        super.onTaskRemoved(rootIntent);
        mainFocused = false;
        showReopenBubbleIfAllowed();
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

    private void showReopenBubbleIfAllowed() {
        if (mainFocused || overlayBubble != null || windowManager == null) {
            return;
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M && !Settings.canDrawOverlays(this)) {
            return;
        }
        try {
            TextView pill = new TextView(this);
            pill.setText(R.string.reopen_bubble_label);
            pill.setTextColor(Color.parseColor("#E0F2FE"));
            pill.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11.5f);
            pill.setGravity(Gravity.CENTER);
            pill.setBackgroundResource(R.drawable.bg_reopen_bubble);
            int padH = dpToPx(12);
            int padV = dpToPx(6);
            pill.setPadding(padH, padV, padH, padV);
            pill.setOnClickListener(v -> {
                hideReopenBubble();
                try {
                    startActivity(buildMainLaunchIntent());
                } catch (Exception ignored) {
                    // Ignored if restricted by OEM window policy.
                }
            });

            int overlayType = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                    ? WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
                    : WindowManager.LayoutParams.TYPE_PHONE;

            WindowManager.LayoutParams lp = new WindowManager.LayoutParams(
                    WindowManager.LayoutParams.WRAP_CONTENT,
                    WindowManager.LayoutParams.WRAP_CONTENT,
                    overlayType,
                    WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE
                            | WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
                    PixelFormat.TRANSLUCENT
            );
            lp.gravity = Gravity.TOP | Gravity.END;
            lp.x = dpToPx(10);
            lp.y = dpToPx(12);

            windowManager.addView(pill, lp);
            overlayBubble = pill;
        } catch (Exception ignored) {
            overlayBubble = null;
        }
    }

    private void hideReopenBubble() {
        if (overlayBubble != null && windowManager != null) {
            try {
                windowManager.removeView(overlayBubble);
            } catch (Exception ignored) {
                // View may already be detached.
            }
            overlayBubble = null;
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
        handler.removeCallbacks(heartbeatTask);
        hideReopenBubble();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}

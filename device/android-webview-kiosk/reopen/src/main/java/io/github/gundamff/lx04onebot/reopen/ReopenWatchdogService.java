package io.github.gundamff.lx04onebot.reopen;

import android.app.AlarmManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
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
 * Cross-UID foreground watchdog running under io.github.gundamff.lx04onebot.reopen (老爱桌面·看护).
 *
 * Responsibilities:
 * 1. Background re-entry: whenever the main package is installed and NOT actively focused in the
 *    foreground (including merely returning to MicoLauncher or being covered by XiaoAI overlay),
 *    shows and periodically re-asserts a surviving cross-UID overlay return pill ("打开老爱桌面").
 *    Always verifies WindowManager attachment instead of skipping when overlayPill != null.
 * 2. Cross-UID force-stop recovery: when com.xiaomi.micolauncher force-stops the main package
 *    (FLAG_STOPPED) or heartbeats go stale, attempts to relaunch MainActivity with cooldown.
 * 3. Hides the overlay pill only when the main app is genuinely foreground/focused
 *    (fresh heartbeat with focused=true) or briefly right after user triggers open.
 *
 * Honest limit: if this watchdog package is also force-stopped or blocked by ROM policy,
 * neither package can self-revive until launched manually by the user.
 */
public class ReopenWatchdogService extends Service {
    public static final String ACTION_CHECK_NOW = "io.github.gundamff.lx04onebot.reopen.ACTION_CHECK_NOW";
    public static final String ACTION_HEARTBEAT_PING = "io.github.gundamff.lx04onebot.reopen.ACTION_HEARTBEAT_PING";
    public static final String ACTION_USER_OPENED_MAIN = "io.github.gundamff.lx04onebot.reopen.ACTION_USER_OPENED_MAIN";
    public static final String ACTION_ALARM_CHECK = "io.github.gundamff.lx04onebot.reopen.ACTION_ALARM_CHECK";
    public static final String EXTRA_MAIN_FOCUSED = "focused";

    private static final String CHANNEL_ID = "lx04_reopen_watchdog";
    private static final int NOTIFICATION_ID = 2004;
    private static final int ALARM_REQUEST_CODE = 2041;

    private static final long CHECK_INTERVAL_MS = 12000L;
    private static final long OVERLAY_ASSERT_INTERVAL_MS = 4000L;
    private static final long HEARTBEAT_STALE_MS = 45000L;
    private static final long MIN_RELAUNCH_COOLDOWN_MS = 20000L;
    private static final long ALARM_BACKUP_MS = 60000L;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private WindowManager windowManager;
    private View overlayPill;
    private WindowManager.LayoutParams overlayLayoutParams;

    private final Runnable periodicCheckTask = new Runnable() {
        @Override
        public void run() {
            checkMainAppAndRecover("PERIODIC");
            scheduleBackupAlarm();
            handler.postDelayed(this, CHECK_INTERVAL_MS);
        }
    };

    private final Runnable overlayAssertTask = new Runnable() {
        @Override
        public void run() {
            if (!shouldShowReturnPill(System.currentTimeMillis())) {
                hideOverlayPill();
                return;
            }
            ensureOverlayPillVisible();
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

    static Intent buildTargetLaunchIntent() {
        Intent intent = new Intent(Intent.ACTION_MAIN);
        intent.setComponent(new ComponentName(BuildConfig.TARGET_PACKAGE, BuildConfig.TARGET_ACTIVITY));
        intent.addFlags(
                Intent.FLAG_ACTIVITY_NEW_TASK
                        | Intent.FLAG_ACTIVITY_SINGLE_TOP
                        | Intent.FLAG_ACTIVITY_CLEAR_TOP
                        | Intent.FLAG_ACTIVITY_REORDER_TO_FRONT
        );
        return intent;
    }

    static boolean tryLaunchMainApp(Context context, String reason) {
        try {
            context.startActivity(buildTargetLaunchIntent());
            WatchdogPrefs.recordRelaunch(context, System.currentTimeMillis(), reason);
            return true;
        } catch (Exception ignored) {
            return false;
        }
    }

    static boolean isMainInstalled(Context context) {
        try {
            context.getPackageManager().getApplicationInfo(BuildConfig.TARGET_PACKAGE, 0);
            return true;
        } catch (PackageManager.NameNotFoundException e) {
            return false;
        }
    }

    static boolean isMainForceStopped(Context context) {
        try {
            ApplicationInfo info = context.getPackageManager().getApplicationInfo(BuildConfig.TARGET_PACKAGE, 0);
            return (info.flags & ApplicationInfo.FLAG_STOPPED) != 0;
        } catch (PackageManager.NameNotFoundException e) {
            return false;
        }
    }

    static boolean isHeartbeatFresh(Context context, long now) {
        long lastHeartbeat = WatchdogPrefs.getLastHeartbeatMs(context);
        return lastHeartbeat > 0L && (now - lastHeartbeat) <= HEARTBEAT_STALE_MS;
    }

    private boolean isMainActivelyFocused(long now) {
        if (!isMainInstalled(this) || isMainForceStopped(this)) {
            return false;
        }
        return isHeartbeatFresh(this, now) && WatchdogPrefs.isLastMainFocused(this);
    }

    private boolean shouldShowReturnPill(long now) {
        if (!isMainInstalled(this)) {
            return false;
        }
        return !isMainActivelyFocused(now);
    }

    @Override
    public void onCreate() {
        super.onCreate();
        windowManager = (WindowManager) getSystemService(Context.WINDOW_SERVICE);
        promoteToForeground();
        syncOverlayState();
        handler.postDelayed(periodicCheckTask, 3000L);
        scheduleBackupAlarm();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        promoteToForeground();
        String action = intent != null ? intent.getAction() : null;
        if (ACTION_HEARTBEAT_PING.equals(action)) {
            syncOverlayState();
        } else if (ACTION_USER_OPENED_MAIN.equals(action)) {
            // User explicitly tapped open; hide pill briefly, then re-verify focus in 2s.
            stopOverlayAssertLoop();
            hideOverlayPill();
            handler.postDelayed(this::syncOverlayState, 2000L);
        } else if (ACTION_CHECK_NOW.equals(action)) {
            checkMainAppAndRecover("TRIGGERED");
        } else {
            syncOverlayState();
        }
        scheduleBackupAlarm();
        return START_STICKY;
    }

    private void promoteToForeground() {
        ensureChannel();
        Intent statusPanel = new Intent(this, ReopenActivity.class);
        statusPanel.putExtra(ReopenActivity.EXTRA_STAY_OPEN, true);
        statusPanel.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP);

        PendingIntent pending = PendingIntent.getActivity(
                this,
                0,
                statusPanel,
                PendingIntent.FLAG_UPDATE_CURRENT | pendingImmutable()
        );
        Notification.Builder builder;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            builder = new Notification.Builder(this, CHANNEL_ID);
        } else {
            builder = new Notification.Builder(this);
        }
        Notification notification = builder
                .setContentTitle(getString(R.string.watchdog_notification_title))
                .setContentText(getString(R.string.watchdog_notification_text))
                .setSmallIcon(R.drawable.ic_reopen_notify)
                .setContentIntent(pending)
                .setOngoing(true)
                .build();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
        } else {
            startForeground(NOTIFICATION_ID, notification);
        }
    }

    private void ensureChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) {
            return;
        }
        NotificationChannel channel = new NotificationChannel(
                CHANNEL_ID,
                getString(R.string.watchdog_channel_name),
                NotificationManager.IMPORTANCE_LOW
        );
        channel.setDescription(getString(R.string.watchdog_channel_desc));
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

    private void syncOverlayState() {
        long now = System.currentTimeMillis();
        if (shouldShowReturnPill(now)) {
            ensureOverlayPillVisible();
            startOverlayAssertLoop();
        } else {
            stopOverlayAssertLoop();
            hideOverlayPill();
        }
    }

    private void startOverlayAssertLoop() {
        handler.removeCallbacks(overlayAssertTask);
        handler.postDelayed(overlayAssertTask, OVERLAY_ASSERT_INTERVAL_MS);
    }

    private void stopOverlayAssertLoop() {
        handler.removeCallbacks(overlayAssertTask);
    }

    private void checkMainAppAndRecover(String trigger) {
        if (!isMainInstalled(this)) {
            stopOverlayAssertLoop();
            hideOverlayPill();
            return;
        }

        // Always keep return pill synced: show when backgrounded, unfocused, stale, or stopped;
        // hide only when main is actively focused in the foreground.
        syncOverlayState();

        long now = System.currentTimeMillis();
        boolean forceStopped = isMainForceStopped(this);
        long lastHeartbeat = WatchdogPrefs.getLastHeartbeatMs(this);
        boolean heartbeatStale = lastHeartbeat > 0L && (now - lastHeartbeat) > HEARTBEAT_STALE_MS;

        // Only auto-relaunch when main is force-stopped or dead/stale.
        // When user merely went back to MicoLauncher (alive + unfocused), keep the return pill
        // visible rather than aggressively hijacking the screen.
        if (!forceStopped && !heartbeatStale) {
            return;
        }

        if (!WatchdogPrefs.isAutoReopenEnabled(this)) {
            return;
        }

        long lastRelaunch = WatchdogPrefs.getLastRelaunchMs(this);
        if (now - lastRelaunch < MIN_RELAUNCH_COOLDOWN_MS) {
            return;
        }

        String reason = forceStopped ? ("FLAG_STOPPED/" + trigger) : ("HEARTBEAT_STALE/" + trigger);
        tryLaunchMainApp(this, reason);
    }

    private void scheduleBackupAlarm() {
        try {
            AlarmManager am = (AlarmManager) getSystemService(Context.ALARM_SERVICE);
            if (am == null) {
                return;
            }
            Intent alarmIntent = new Intent(this, WatchdogReceiver.class);
            alarmIntent.setAction(ACTION_ALARM_CHECK);
            PendingIntent pi = PendingIntent.getBroadcast(
                    getApplicationContext(),
                    ALARM_REQUEST_CODE,
                    alarmIntent,
                    PendingIntent.FLAG_UPDATE_CURRENT | pendingImmutable()
            );
            am.set(
                    AlarmManager.ELAPSED_REALTIME,
                    SystemClock.elapsedRealtime() + ALARM_BACKUP_MS,
                    pi
            );
        } catch (Exception ignored) {
            // Best-effort backup alarm.
        }
    }

    private void ensureOverlayPillVisible() {
        if (windowManager == null) {
            return;
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M && !Settings.canDrawOverlays(this)) {
            hideOverlayPill();
            return;
        }

        // Verify the existing view is still genuinely attached in WindowManager.
        // Never skip solely because overlayPill != null.
        if (overlayPill != null) {
            if (isViewAttached(overlayPill) && overlayLayoutParams != null) {
                try {
                    windowManager.updateViewLayout(overlayPill, overlayLayoutParams);
                    return;
                } catch (Exception ignored) {
                    // Window token torn down; clear and recreate below.
                }
            }
            hideOverlayPill();
        }

        try {
            final TextView pill = new TextView(this);
            pill.setText(R.string.reopen_overlay_label);
            pill.setTextColor(Color.parseColor("#A7F3D0"));
            pill.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11.5f);
            pill.setGravity(Gravity.CENTER);
            pill.setBackgroundResource(R.drawable.bg_reopen_pill);
            int padH = dpToPx(12);
            int padV = dpToPx(6);
            pill.setPadding(padH, padV, padH, padV);
            pill.addOnAttachStateChangeListener(new View.OnAttachStateChangeListener() {
                @Override
                public void onViewAttachedToWindow(View v) {
                    // Attached cleanly.
                }

                @Override
                public void onViewDetachedFromWindow(View v) {
                    if (overlayPill == v) {
                        overlayPill = null;
                        overlayLayoutParams = null;
                    }
                }
            });
            pill.setOnClickListener(v -> {
                hideOverlayPill();
                tryLaunchMainApp(ReopenWatchdogService.this, "OVERLAY_TAP");
                // Re-verify focus after 2s in case launch was blocked or dismissed immediately.
                handler.postDelayed(ReopenWatchdogService.this::syncOverlayState, 2000L);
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
            lp.gravity = Gravity.BOTTOM | Gravity.END;
            lp.x = dpToPx(10);
            lp.y = dpToPx(14);

            windowManager.addView(pill, lp);
            overlayPill = pill;
            overlayLayoutParams = lp;
        } catch (Exception ignored) {
            overlayPill = null;
            overlayLayoutParams = null;
        }
    }

    private void hideOverlayPill() {
        View viewToRemove = overlayPill;
        overlayPill = null;
        overlayLayoutParams = null;
        if (viewToRemove != null && windowManager != null) {
            try {
                windowManager.removeViewImmediate(viewToRemove);
            } catch (Exception ignored) {
                try {
                    windowManager.removeView(viewToRemove);
                } catch (Exception ignoredAgain) {
                    // Already detached.
                }
            }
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
        handler.removeCallbacksAndMessages(null);
        hideOverlayPill();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}

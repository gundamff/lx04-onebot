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
 * Cross-UID foreground watchdog running under io.github.gundamff.lx04onebot.reopen.
 *
 * When com.xiaomi.micolauncher force-stops io.github.gundamff.lx04onebot, Android marks
 * that package with ApplicationInfo.FLAG_STOPPED and terminates its entire UID. Because
 * this watchdog runs in a separate UID, it can detect FLAG_STOPPED or a stale heartbeat
 * from KioskKeepAliveService and attempt to relaunch MainActivity (plus optionally show
 * a surviving cross-UID overlay reopen pill if SYSTEM_ALERT_WINDOW is granted).
 *
 * Honest limit: if this watchdog package is also force-stopped or blocked by ROM policy,
 * neither package can self-revive until launched manually by the user.
 */
public class ReopenWatchdogService extends Service {
    public static final String ACTION_CHECK_NOW = "io.github.gundamff.lx04onebot.reopen.ACTION_CHECK_NOW";
    public static final String ACTION_HEARTBEAT_PING = "io.github.gundamff.lx04onebot.reopen.ACTION_HEARTBEAT_PING";
    public static final String ACTION_ALARM_CHECK = "io.github.gundamff.lx04onebot.reopen.ACTION_ALARM_CHECK";

    private static final String CHANNEL_ID = "lx04_reopen_watchdog";
    private static final int NOTIFICATION_ID = 2004;
    private static final int ALARM_REQUEST_CODE = 2041;

    private static final long CHECK_INTERVAL_MS = 12000L;
    private static final long HEARTBEAT_STALE_MS = 45000L;
    private static final long MIN_RELAUNCH_COOLDOWN_MS = 20000L;
    private static final long ALARM_BACKUP_MS = 60000L;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private WindowManager windowManager;
    private View overlayPill;

    private final Runnable periodicCheckTask = new Runnable() {
        @Override
        public void run() {
            checkMainAppAndRecover("PERIODIC");
            scheduleBackupAlarm();
            handler.postDelayed(this, CHECK_INTERVAL_MS);
        }
    };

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

    @Override
    public void onCreate() {
        super.onCreate();
        windowManager = (WindowManager) getSystemService(Context.WINDOW_SERVICE);
        promoteToForeground();
        handler.postDelayed(periodicCheckTask, 3000L);
        scheduleBackupAlarm();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        promoteToForeground();
        String action = intent != null ? intent.getAction() : null;
        if (ACTION_HEARTBEAT_PING.equals(action)) {
            hideOverlayPill();
        } else if (ACTION_CHECK_NOW.equals(action)) {
            checkMainAppAndRecover("TRIGGERED");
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
        channel.setDescription("Cross-UID watchdog for LX04-OneBot");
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

    private void checkMainAppAndRecover(String trigger) {
        if (!isMainInstalled(this)) {
            hideOverlayPill();
            return;
        }

        long now = System.currentTimeMillis();
        boolean forceStopped = isMainForceStopped(this);
        long lastHeartbeat = WatchdogPrefs.getLastHeartbeatMs(this);
        boolean heartbeatStale = lastHeartbeat > 0L && (now - lastHeartbeat) > HEARTBEAT_STALE_MS;

        if (!forceStopped && !heartbeatStale) {
            hideOverlayPill();
            return;
        }

        // Main app appears dead or force-stopped: show surviving cross-UID overlay pill if permitted.
        showOverlayPillIfAllowed();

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

    private void showOverlayPillIfAllowed() {
        if (overlayPill != null || windowManager == null) {
            return;
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M && !Settings.canDrawOverlays(this)) {
            return;
        }
        try {
            TextView pill = new TextView(this);
            pill.setText(R.string.reopen_overlay_label);
            pill.setTextColor(Color.parseColor("#A7F3D0"));
            pill.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11.5f);
            pill.setGravity(Gravity.CENTER);
            pill.setBackgroundResource(R.drawable.bg_reopen_pill);
            int padH = dpToPx(12);
            int padV = dpToPx(6);
            pill.setPadding(padH, padV, padH, padV);
            pill.setOnClickListener(v -> {
                hideOverlayPill();
                tryLaunchMainApp(ReopenWatchdogService.this, "OVERLAY_TAP");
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
            lp.y = dpToPx(12);

            windowManager.addView(pill, lp);
            overlayPill = pill;
        } catch (Exception ignored) {
            overlayPill = null;
        }
    }

    private void hideOverlayPill() {
        if (overlayPill != null && windowManager != null) {
            try {
                windowManager.removeView(overlayPill);
            } catch (Exception ignored) {
                // Already detached.
            }
            overlayPill = null;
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
        handler.removeCallbacks(periodicCheckTask);
        hideOverlayPill();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}

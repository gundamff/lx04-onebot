package io.github.gundamff.lx04onebot.reopen;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.Build;

/**
 * Receives BOOT_COMPLETED, periodic AlarmManager wakeups, and heartbeats from the
 * main LX04-OneBot shell (io.github.gundamff.lx04onebot).
 */
public class WatchdogReceiver extends BroadcastReceiver {
    private static final String ACTION_MAIN_HEARTBEAT = "io.github.gundamff.lx04onebot.ACTION_HEARTBEAT";

    @Override
    public void onReceive(Context context, Intent intent) {
        if (intent == null || intent.getAction() == null) {
            return;
        }
        String action = intent.getAction();
        Intent serviceIntent = new Intent(context, ReopenWatchdogService.class);

        if (ACTION_MAIN_HEARTBEAT.equals(action)) {
            long ts = intent.getLongExtra("ts", System.currentTimeMillis());
            WatchdogPrefs.recordHeartbeat(context, ts);
            serviceIntent.setAction(ReopenWatchdogService.ACTION_HEARTBEAT_PING);
        } else if (Intent.ACTION_BOOT_COMPLETED.equals(action)
                || Intent.ACTION_MY_PACKAGE_REPLACED.equals(action)
                || ReopenWatchdogService.ACTION_ALARM_CHECK.equals(action)) {
            serviceIntent.setAction(ReopenWatchdogService.ACTION_CHECK_NOW);
        } else {
            return;
        }

        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(serviceIntent);
            } else {
                context.startService(serviceIntent);
            }
        } catch (Exception ignored) {
            // Best-effort watchdog startup; ROM restrictions may apply on unverified devices.
        }
    }
}

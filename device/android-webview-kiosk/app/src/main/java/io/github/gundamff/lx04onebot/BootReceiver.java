package io.github.gundamff.lx04onebot;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.os.Build;

/**
 * Best-effort auto-start after reboot or package update.
 * Behavior on SP5.5 is unverified; some ROMs restrict boot receivers.
 * Uses startForegroundService on Android 8+ to avoid background service start exceptions.
 */
public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        if (intent == null || intent.getAction() == null) {
            return;
        }
        String action = intent.getAction();
        if (!Intent.ACTION_BOOT_COMPLETED.equals(action)
                && !Intent.ACTION_MY_PACKAGE_REPLACED.equals(action)) {
            return;
        }
        try {
            Intent serviceIntent = new Intent(context, KioskKeepAliveService.class);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                context.startForegroundService(serviceIntent);
            } else {
                context.startService(serviceIntent);
            }
        } catch (Exception ignored) {
            // Best-effort service boot.
        }
        // Do not launch any UI here. When the PC host is reachable the keep-alive
        // service will bring PhoneBox to the front; when it is unreachable the
        // service returns the speaker to the native Xiaomi Xiaoai launcher.
    }
}

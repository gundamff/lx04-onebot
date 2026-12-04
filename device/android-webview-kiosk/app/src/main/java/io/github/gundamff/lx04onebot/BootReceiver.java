package io.github.gundamff.lx04onebot;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/**
 * Best-effort auto-start after reboot. Behavior on SP5.5 is unverified;
 * some community ROMs restrict boot receivers.
 */
public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        if (intent == null || intent.getAction() == null) {
            return;
        }
        if (!Intent.ACTION_BOOT_COMPLETED.equals(intent.getAction())) {
            return;
        }
        Intent launch = new Intent(context, MainActivity.class);
        launch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
        context.startActivity(launch);
        context.startService(new Intent(context, KioskKeepAliveService.class));
    }
}

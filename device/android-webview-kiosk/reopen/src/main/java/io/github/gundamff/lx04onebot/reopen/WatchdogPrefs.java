package io.github.gundamff.lx04onebot.reopen;

import android.content.Context;
import android.content.SharedPreferences;

/**
 * Lightweight SharedPreferences state for the cross-UID reopen watchdog.
 */
final class WatchdogPrefs {
    private static final String PREFS_NAME = "lx04_reopen_watchdog";
    private static final String KEY_AUTO_REOPEN = "auto_reopen_enabled";
    private static final String KEY_LAST_HEARTBEAT_MS = "last_heartbeat_ms";
    private static final String KEY_LAST_MAIN_FOCUSED = "last_main_focused";
    private static final String KEY_LAST_RELAUNCH_MS = "last_relaunch_ms";
    private static final String KEY_RELAUNCH_COUNT = "relaunch_count";
    private static final String KEY_LAST_REASON = "last_reason";

    private WatchdogPrefs() {
    }

    private static SharedPreferences prefs(Context context) {
        return context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE);
    }

    static boolean isAutoReopenEnabled(Context context) {
        return prefs(context).getBoolean(KEY_AUTO_REOPEN, true);
    }

    static void setAutoReopenEnabled(Context context, boolean enabled) {
        prefs(context).edit().putBoolean(KEY_AUTO_REOPEN, enabled).apply();
    }

    static long getLastHeartbeatMs(Context context) {
        return prefs(context).getLong(KEY_LAST_HEARTBEAT_MS, 0L);
    }

    static boolean isLastMainFocused(Context context) {
        return prefs(context).getBoolean(KEY_LAST_MAIN_FOCUSED, false);
    }

    static void recordHeartbeat(Context context, long timestampMs, boolean focused) {
        prefs(context).edit()
                .putLong(KEY_LAST_HEARTBEAT_MS, timestampMs)
                .putBoolean(KEY_LAST_MAIN_FOCUSED, focused)
                .apply();
    }

    static long getLastRelaunchMs(Context context) {
        return prefs(context).getLong(KEY_LAST_RELAUNCH_MS, 0L);
    }

    static int getRelaunchCount(Context context) {
        return prefs(context).getInt(KEY_RELAUNCH_COUNT, 0);
    }

    static String getLastReason(Context context) {
        return prefs(context).getString(KEY_LAST_REASON, "none");
    }

    static void recordRelaunch(Context context, long timestampMs, String reason) {
        SharedPreferences p = prefs(context);
        int nextCount = p.getInt(KEY_RELAUNCH_COUNT, 0) + 1;
        p.edit()
                .putLong(KEY_LAST_RELAUNCH_MS, timestampMs)
                .putInt(KEY_RELAUNCH_COUNT, nextCount)
                .putString(KEY_LAST_REASON, reason != null ? reason : "unknown")
                .apply();
    }
}

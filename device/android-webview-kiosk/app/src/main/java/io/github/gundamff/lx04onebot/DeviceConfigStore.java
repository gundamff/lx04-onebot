package io.github.gundamff.lx04onebot;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.SystemClock;
import android.util.Log;

import java.io.BufferedReader;
import java.io.InputStreamReader;

/**
 * Persistent app-private configuration store on the LX04 speaker.
 *
 * Uses {@link Context#MODE_PRIVATE} SharedPreferences (with {@code android:allowBackup="false"}
 * in AndroidManifest.xml) so Doubao credentials and mode settings survive restarts on-device
 * without ever entering git, external storage, HTTP GET responses, or logs.
 */
final class DeviceConfigStore {
    private static final String TAG = "Lx04DeviceCfg";
    private static final String PREFS_NAME = "lx04_device_sync_cfg";
    private static final String KEY_CONFIG_JSON = "synced_config_json";
    private static final String KEY_WAKE_EPOCH = "wake_epoch_watermark";

    private static final long AIVS_PROP_CACHE_MS = 10_000L;
    static final long DEFAULT_SETTLE_AIVS_LOOPBACK_MS = 350L;
    static final long DEFAULT_SETTLE_CONSERVATIVE_MS = 1600L;

    private final Context appContext;
    private final Object lock = new Object();
    private SpeakerApiContract.SyncedDeviceConfig cachedConfig;
    private int cachedEpoch;
    private String cachedAivsIp = null;
    private long cachedAivsIpAtMs = 0L;

    DeviceConfigStore(Context context) {
        Context app = context != null ? context.getApplicationContext() : null;
        this.appContext = app != null ? app : context;
        this.cachedConfig = loadConfigFromPrefs();
        this.cachedEpoch = Math.max(
                loadEpochFromPrefs(),
                this.cachedConfig.wakeEpochFloor
        );
    }

    SpeakerApiContract.SyncedDeviceConfig getConfig() {
        synchronized (lock) {
            return cachedConfig;
        }
    }

    int getEpochWatermark() {
        synchronized (lock) {
            return cachedEpoch;
        }
    }

    void persistEpochWatermark(int epoch) {
        synchronized (lock) {
            if (epoch <= cachedEpoch) {
                return;
            }
            cachedEpoch = epoch;
        }
        try {
            if (appContext != null) {
                appContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                        .edit()
                        .putInt(KEY_WAKE_EPOCH, epoch)
                        .apply();
            }
        } catch (Throwable t) {
            Log.w(TAG, "persist epoch failed: " + t.getClass().getSimpleName());
        }
    }

    SpeakerApiContract.SyncedDeviceConfig saveSyncConfig(SpeakerApiContract.SyncedDeviceConfig next) {
        if (next == null) {
            return getConfig();
        }
        synchronized (lock) {
            cachedConfig = next;
            if (next.wakeEpochFloor > cachedEpoch) {
                cachedEpoch = next.wakeEpochFloor;
            }
        }
        try {
            if (appContext != null) {
                SharedPreferences.Editor ed = appContext
                        .getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                        .edit()
                        .putString(KEY_CONFIG_JSON, next.toStorageJson());
                if (next.wakeEpochFloor > 0) {
                    ed.putInt(KEY_WAKE_EPOCH, Math.max(cachedEpoch, next.wakeEpochFloor));
                }
                ed.commit();
            }
        } catch (Throwable t) {
            Log.w(TAG, "save synced config failed: " + t.getClass().getSimpleName());
        }
        return next;
    }

    /**
     * Resolve settle floor before MODE_IN_COMMUNICATION without modifying persist.mi.aivs.ip.
     * Explicit synced min_settle_ms (>=0) wins; otherwise reads getprop persist.mi.aivs.ip.
     */
    long resolveEffectiveMinSettleMs(SpeakerApiContract.SyncedDeviceConfig cfg) {
        if (cfg != null && cfg.realtimeMinSettleMs >= 0L) {
            return cfg.realtimeMinSettleMs;
        }
        String aivsIp = readAivsIpCached();
        if ("127.0.0.1".equals(aivsIp)) {
            return DEFAULT_SETTLE_AIVS_LOOPBACK_MS;
        }
        return DEFAULT_SETTLE_CONSERVATIVE_MS;
    }

    String readAivsIpCached() {
        long now = SystemClock.elapsedRealtime();
        synchronized (lock) {
            if (cachedAivsIp != null && (now - cachedAivsIpAtMs) < AIVS_PROP_CACHE_MS) {
                return cachedAivsIp;
            }
        }
        String val = readSystemProp("persist.mi.aivs.ip");
        synchronized (lock) {
            cachedAivsIp = val;
            cachedAivsIpAtMs = now;
        }
        return val;
    }

    void invalidateAivsIpCache() {
        synchronized (lock) {
            cachedAivsIp = null;
            cachedAivsIpAtMs = 0L;
        }
    }

    private SpeakerApiContract.SyncedDeviceConfig loadConfigFromPrefs() {
        if (appContext == null) {
            return SpeakerApiContract.SyncedDeviceConfig.empty();
        }
        try {
            String raw = appContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                    .getString(KEY_CONFIG_JSON, "");
            return SpeakerApiContract.SyncedDeviceConfig.fromStorageJson(raw);
        } catch (Throwable t) {
            Log.w(TAG, "load synced config failed: " + t.getClass().getSimpleName());
            return SpeakerApiContract.SyncedDeviceConfig.empty();
        }
    }

    private int loadEpochFromPrefs() {
        if (appContext == null) {
            return 0;
        }
        try {
            return Math.max(0, appContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
                    .getInt(KEY_WAKE_EPOCH, 0));
        } catch (Throwable ignored) {
            return 0;
        }
    }

    private static String readSystemProp(String key) {
        Process p = null;
        try {
            p = new ProcessBuilder("/system/bin/getprop", key).redirectErrorStream(true).start();
            try (BufferedReader br = new BufferedReader(new InputStreamReader(p.getInputStream()))) {
                String line = br.readLine();
                p.waitFor();
                return line != null ? line.trim() : "";
            }
        } catch (Throwable ignored) {
            return "";
        } finally {
            if (p != null) {
                try {
                    p.destroy();
                } catch (Throwable ignored) {
                }
            }
        }
    }
}

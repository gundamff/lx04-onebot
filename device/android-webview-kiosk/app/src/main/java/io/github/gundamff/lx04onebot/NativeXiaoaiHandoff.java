package io.github.gundamff.lx04onebot;

/**
 * Release Mode 3 device policy so stock XiaoAI can reach the cloud after the PC host is offline,
 * and re-apply realtime loopback suppression when the host returns.
 *
 * <p>LX04 ships our APK as {@code u:r:untrusted_app} under SELinux Enforcing: {@code setprop
 * persist.*}, {@code am force-stop} for micolauncher, {@code cmd appops} for other UIDs, and
 * binding {@code 127.0.0.1:80} are not available without root/shell (verified on-device,
 * 2025-12-20). {@link AivsLoopbackRelay} and verified {@code setprop}/{@code su} paths are
 * attempted on host-offline handoff but typically fail on stock LX04; restoring stock cloud
 * while {@code persist.mi.aivs.ip=127.0.0.1} requires a privileged sidecar (root-deployed
 * {@code scripts/deploy-aivs-backend-guard.ps1} or listener on :80 outside this APK).
 * The APK does not substitute Doubao duplex for native reply.
 */
final class NativeXiaoaiHandoff {
    static final String MICO_LAUNCHER_PACKAGE = "com.xiaomi.micolauncher";
    static final String AIVS_PERSIST_KEY = "persist.mi.aivs.ip";
    /** Set to {@code 1} when the root aivs-backend-guard sidecar owns {@link #AIVS_PERSIST_KEY}. */
    static final String AIVS_GUARD_ENABLED_PROP = "persist.lx04.onebot.aivs_guard.enabled";
    static final String AIVS_GUARD_BOOT_HOOK_PROP = "persist.lx04.onebot.aivs_guard.boot_hook";
    static final String AIVS_GUARD_START_SCRIPT =
            "/data/local/lx04-onebot/aivs-backend-guard/start-guard-daemon.sh";
    static final String AIVS_REALTIME_LOOPBACK = "127.0.0.1";

    private static final String[] STOCK_AIVS_UPSTREAM_PROP_KEYS = {
            "persist.mi.aivs.default.ip",
            "persist.mi.aivs.default.host",
            "persist.mi.aivs.host",
            "ro.mi.aivs.host",
            "ro.miui.aivs.host",
    };

    private static final String[] STOCK_AIVS_UPSTREAM_FALLBACKS = {
            "access.speech.ai.xiaomi.com",
            "speech.ai.xiaomi.com",
    };

    /** Last-resort hostname when props/sync hint are absent (stock cloud, not loopback). */
    static final String STOCK_AIVS_UPSTREAM_FALLBACK = STOCK_AIVS_UPSTREAM_FALLBACKS[0];

    private static final String[] SU_CANDIDATES = {"/system/xbin/su", "/system/bin/su"};

    private static final String MICO_LAUNCHER_ACTIVITY = MICO_LAUNCHER_PACKAGE + "/.Launcher";

    private NativeXiaoaiHandoff() {}

    /** True when deploy-aivs-backend-guard sidecar is enabled on device (APK skips setprop/restart). */
    static boolean isAivsPersistManagedByRootGuard() {
        String v = readSystemPropBestEffort(AIVS_GUARD_ENABLED_PROP);
        return "1".equals(v != null ? v.trim() : "");
    }

    /**
     * Idempotent start for the root-deployed guard loop (via {@code su}).
     * Used after reboot when vendor init RC is missing ({@code boot_hook=apk_boot}) and after APK boot.
     */
    static void ensureAivsBackendGuardRunningBestEffort() {
        if (!isAivsPersistManagedByRootGuard()) {
            return;
        }
        for (String su : SU_CANDIDATES) {
            int code = runProcessBestEffort(new String[]{su, "0", "sh", AIVS_GUARD_START_SCRIPT});
            if (code == 0) {
                return;
            }
            code = runProcessBestEffort(new String[]{su, "-c", "sh " + AIVS_GUARD_START_SCRIPT});
            if (code == 0) {
                return;
            }
        }
    }

    /**
     * True when an HTTP body looks like the lx04-onebot {@code GET /api/orb} JSON snapshot
     * (not merely any TCP listener on the configured port).
     */
    static boolean orbProbeBodyLooksValid(String body) {
        if (body == null || body.isEmpty()) {
            return false;
        }
        String trimmed = body.trim();
        if (!trimmed.startsWith("{") || !trimmed.contains("\"orb_state\"")) {
            return false;
        }
        try {
            java.util.Map<String, Object> parsed = MiniJson.parseObject(trimmed);
            String state = MiniJson.getString(parsed, "orb_state", "").trim();
            return !state.isEmpty();
        } catch (Throwable ignored) {
            return false;
        }
    }

    /** Mode 3 realtime keeps aivs on loopback; native cloud needs it cleared while host is down. */
    static boolean shouldClearAivsLoopbackForStockCloud(String currentAivsIp) {
        return AIVS_REALTIME_LOOPBACK.equals(currentAivsIp != null ? currentAivsIp.trim() : "");
    }

    /**
     * Re-apply loopback only when we cleared it during host-offline handoff and lx04 is back
     * in {@code realtime_voice} (Mode 3). Path B / stock modes keep cleared aivs.
     */
    static boolean shouldRestoreRealtimeAivsLoopback(String conversationMode, boolean clearedForOfflineHandoff) {
        if (!clearedForOfflineHandoff) {
            return false;
        }
        return "realtime_voice".equals(conversationMode != null ? conversationMode.trim() : "");
    }

    static String[] buildAllowMicolauncherPlayAudioCommand() {
        return new String[]{
                "/system/bin/cmd",
                "appops",
                "set",
                MICO_LAUNCHER_PACKAGE,
                "PLAY_AUDIO",
                "allow"
        };
    }

    static String[] buildSetPersistAivsIpCommand(String value) {
        String v = value != null ? value : "";
        return new String[]{"/system/bin/setprop", AIVS_PERSIST_KEY, v};
    }

    static String[] buildForceStopMicoLauncherCommand() {
        return new String[]{"/system/bin/am", "force-stop", MICO_LAUNCHER_PACKAGE};
    }

    static String[] buildStartMicoLauncherCommand() {
        return new String[]{"/system/bin/am", "start", "-n", MICO_LAUNCHER_ACTIVITY};
    }

    static String readPersistAivsIpBestEffort() {
        return readSystemPropBestEffort(AIVS_PERSIST_KEY);
    }

    static int writePersistAivsIpBestEffort(String value) {
        return runProcessBestEffort(buildSetPersistAivsIpCommand(value));
    }

    /** {@code true} only when {@code getprop} matches the intended value after {@code setprop}. */
    static boolean writePersistAivsIpVerified(String value) {
        writePersistAivsIpBestEffort(value);
        String intended = value != null ? value.trim() : "";
        String after = readPersistAivsIpBestEffort();
        return intended.equals(after);
    }

    static String resolveStockAivsUpstreamHost(String syncedHint) {
        String hint = normalizeUpstream(syncedHint);
        if (!hint.isEmpty()) {
            return hint;
        }
        for (String key : STOCK_AIVS_UPSTREAM_PROP_KEYS) {
            String val = normalizeUpstream(readSystemPropBestEffort(key));
            if (!val.isEmpty()) {
                return val;
            }
        }
        for (String fallback : STOCK_AIVS_UPSTREAM_FALLBACKS) {
            if (!fallback.isEmpty()) {
                return fallback;
            }
        }
        return STOCK_AIVS_UPSTREAM_FALLBACK;
    }

    private static String normalizeUpstream(String raw) {
        if (raw == null) {
            return "";
        }
        String h = raw.trim();
        if (h.isEmpty() || AIVS_REALTIME_LOOPBACK.equals(h)) {
            return "";
        }
        return h;
    }

    /**
     * Restore micolauncher PLAY_AUDIO when a previous bridge/script set it to {@code ignore}.
     * Best-effort: non-root APK usually cannot change another package's appops (see project docs).
     */
    static boolean allowMicolauncherPlayAudioBestEffort(String reason) {
        return runProcessBestEffort(buildAllowMicolauncherPlayAudioCommand()) == 0;
    }

    /**
     * Match {@code scripts/mode3-realtime-enable.ps1} / probe_sp55: force-stop then start Launcher
     * so MicoLauncher picks up {@code persist.mi.aivs.ip} changes.
     */
    static boolean restartMicoLauncherBestEffort(long interCommandSleepMs) {
        int stop = runProcessBestEffort(buildForceStopMicoLauncherCommand());
        if (interCommandSleepMs > 0L) {
            try {
                Thread.sleep(interCommandSleepMs);
            } catch (InterruptedException ie) {
                Thread.currentThread().interrupt();
                return false;
            }
        }
        int start = runProcessBestEffort(buildStartMicoLauncherCommand());
        return stop == 0 && start == 0;
    }

    /**
     * Clear realtime aivs loopback and restart MicoLauncher when {@code setprop} is verified.
     * Returns {@code false} on typical untrusted_app deployments — use {@link AivsLoopbackRelay}.
     */
    static boolean clearAivsLoopbackForStockCloudBestEffort(long interCommandSleepMs) {
        if (!shouldClearAivsLoopbackForStockCloud(readPersistAivsIpBestEffort())) {
            return false;
        }
        boolean cleared = writePersistAivsIpVerified("");
        if (!cleared) {
            cleared = clearAivsLoopbackViaSuVerified();
        }
        if (!cleared) {
            return false;
        }
        restartMicoLauncherBestEffort(interCommandSleepMs);
        return true;
    }

    /**
     * Best-effort {@code su -c setprop} when direct {@code setprop} is blocked for untrusted_app.
     * Verified via {@code getprop} only — does not assume su works from third-party UID on LX04.
     */
    static boolean clearAivsLoopbackViaSuVerified() {
        String quoted = "setprop " + AIVS_PERSIST_KEY + " ''";
        for (String su : SU_CANDIDATES) {
            int code = runProcessBestEffort(new String[]{su, "-c", quoted});
            if (code != 0) {
                continue;
            }
            String after = readPersistAivsIpBestEffort();
            if (after.isEmpty()) {
                return true;
            }
        }
        return false;
    }

    static boolean restoreRealtimeAivsLoopbackBestEffort(long interCommandSleepMs) {
        if (!writePersistAivsIpVerified(AIVS_REALTIME_LOOPBACK)) {
            return false;
        }
        restartMicoLauncherBestEffort(interCommandSleepMs);
        return true;
    }

    static int runProcessBestEffort(String[] cmd) {
        Process p = null;
        try {
            p = new ProcessBuilder(cmd).redirectErrorStream(true).start();
            return p.waitFor();
        } catch (Throwable ignored) {
            return -1;
        } finally {
            if (p != null) {
                try {
                    p.destroy();
                } catch (Throwable ignored) {
                }
            }
        }
    }

    private static String readSystemPropBestEffort(String key) {
        Process p = null;
        try {
            p = new ProcessBuilder("/system/bin/getprop", key).redirectErrorStream(true).start();
            java.io.BufferedReader br =
                    new java.io.BufferedReader(new java.io.InputStreamReader(p.getInputStream()));
            String line = br.readLine();
            p.waitFor();
            return line != null ? line.trim() : "";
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
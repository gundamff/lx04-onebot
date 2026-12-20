package io.github.gundamff.lx04onebot;

/**
 * Best-effort release of Mode 3 / Path B device policy so stock XiaoAI can reach the
 * cloud after the PC lx04-onebot host is offline, and re-apply realtime loopback when the
 * host returns.
 *
 * Pure Java helpers (no Android imports) are JVM-testable for probe validation and policy
 * decisions; shell I/O is best-effort and may fail without ADB/shell privileges (documented).
 */
final class NativeXiaoaiHandoff {
    static final String MICO_LAUNCHER_PACKAGE = "com.xiaomi.micolauncher";
    static final String AIVS_PERSIST_KEY = "persist.mi.aivs.ip";
    static final String AIVS_REALTIME_LOOPBACK = "127.0.0.1";

    private static final String MICO_LAUNCHER_ACTIVITY = MICO_LAUNCHER_PACKAGE + "/.Launcher";

    private NativeXiaoaiHandoff() {}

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
     * Clear realtime aivs loopback and restart MicoLauncher. Returns {@code true} when setprop exited 0.
     */
    static boolean clearAivsLoopbackForStockCloudBestEffort(long interCommandSleepMs) {
        if (!shouldClearAivsLoopbackForStockCloud(readPersistAivsIpBestEffort())) {
            return false;
        }
        int set = writePersistAivsIpBestEffort("");
        if (set != 0) {
            return false;
        }
        restartMicoLauncherBestEffort(interCommandSleepMs);
        return true;
    }

    static boolean restoreRealtimeAivsLoopbackBestEffort(long interCommandSleepMs) {
        int set = writePersistAivsIpBestEffort(AIVS_REALTIME_LOOPBACK);
        if (set != 0) {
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
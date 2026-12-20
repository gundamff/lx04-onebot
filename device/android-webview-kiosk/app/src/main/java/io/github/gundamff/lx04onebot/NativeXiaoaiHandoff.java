package io.github.gundamff.lx04onebot;

/**
 * Best-effort release of playback suppression left by Path B / Mode 3 so stock
 * XiaoAI can speak after the PC lx04-onebot host is offline.
 *
 * Pure Java (no Android imports) for JVM unit tests of probe-body validation.
 */
final class NativeXiaoaiHandoff {
    static final String MICO_LAUNCHER_PACKAGE = "com.xiaomi.micolauncher";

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

    /**
     * Restore micolauncher PLAY_AUDIO when a previous bridge/script set it to {@code ignore}.
     * Best-effort: same shell privilege model as {@link LocalAudioGate}.
     */
    static boolean allowMicolauncherPlayAudioBestEffort(String reason) {
        Process p = null;
        try {
            p = new ProcessBuilder(buildAllowMicolauncherPlayAudioCommand())
                    .redirectErrorStream(true)
                    .start();
            int code = p.waitFor();
            return code == 0;
        } catch (Throwable ignored) {
            return false;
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
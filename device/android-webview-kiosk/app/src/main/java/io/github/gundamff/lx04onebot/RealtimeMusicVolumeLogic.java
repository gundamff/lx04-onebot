package io.github.gundamff.lx04onebot;

/**
 * Pure volume-target math for realtime STREAM_MUSIC suppress. Hardware stays at the
 * suppress floor while the user target moves by broadcast deltas (not absolute hw level).
 */
public final class RealtimeMusicVolumeLogic {

    public static final long DEFAULT_SELF_WRITE_IGNORE_WINDOW_MS = 1000L;

    private RealtimeMusicVolumeLogic() {}

    /** Apply hardware delta to the user-facing speaker index target. */
    public static int applyRelativeHwChangeToTarget(
            int currentTarget, int hwOldVol, int hwNewVol, int minTarget, int maxTarget) {
        if (currentTarget <= 0) {
            return currentTarget;
        }
        int delta = hwNewVol - hwOldVol;
        return clampTarget(currentTarget + delta, minTarget, maxTarget);
    }

    public static int clampTarget(int target, int minTarget, int maxTarget) {
        if (maxTarget < minTarget) {
            return target;
        }
        return Math.max(minTarget, Math.min(maxTarget, target));
    }

    /**
     * True when this broadcast matches a volume index we just wrote (async VOLUME_CHANGED).
     */
    public static boolean shouldIgnoreVolumeBroadcastAsSelfWrite(
            int hwOldVol,
            int hwNewVol,
            int pendingOldVol,
            int pendingNewVol,
            long nowUptimeMs,
            long pendingUntilUptimeMs) {
        if (pendingUntilUptimeMs <= 0 || nowUptimeMs > pendingUntilUptimeMs) {
            return false;
        }
        if (pendingOldVol < 0 || pendingNewVol < 0) {
            return false;
        }
        return hwOldVol == pendingOldVol && hwNewVol == pendingNewVol;
    }

    /**
     * Clear pending self-write marker when the matching broadcast is consumed.
     *
     * @return 0 if consumed, else unchanged pendingUntilUptimeMs
     */
    public static long pendingAfterSelfWriteBroadcast(
            int hwOldVol,
            int hwNewVol,
            int pendingOldVol,
            int pendingNewVol,
            long nowUptimeMs,
            long pendingUntilUptimeMs) {
        if (shouldIgnoreVolumeBroadcastAsSelfWrite(
                hwOldVol, hwNewVol, pendingOldVol, pendingNewVol, nowUptimeMs, pendingUntilUptimeMs)) {
            return 0L;
        }
        return pendingUntilUptimeMs;
    }

    public static int restoreIndexForEndOfSession(int baseline, int userTarget) {
        if (userTarget > 0) {
            return userTarget;
        }
        return baseline;
    }
}
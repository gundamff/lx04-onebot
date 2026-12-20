package io.github.gundamff.lx04onebot;

/**
 * Pure volume-target math for realtime STREAM_MUSIC suppress. Hardware stays at the
 * suppress floor while the user target moves by broadcast deltas (not absolute hw level).
 */
public final class RealtimeMusicVolumeLogic {

    public static final long DEFAULT_SELF_WRITE_IGNORE_WINDOW_MS = 1000L;
    /** Ignore hardware VOLUME_CHANGED shortly after VolumeProvider handled the same key. */
    public static final long DEFAULT_PROVIDER_COALESCE_WINDOW_MS = 800L;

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
     * One stream-index step from a volume-key direction ({@link android.media.VolumeProvider}).
     */
    public static int applyDirectionDeltaToTarget(
            int currentTarget, int direction, int minTarget, int maxTarget) {
        if (currentTarget <= 0 || direction == 0) {
            return currentTarget;
        }
        int delta = direction > 0 ? 1 : -1;
        return clampTarget(currentTarget + delta, minTarget, maxTarget);
    }

    /**
     * When VolumeProvider already applied the user step, skip a duplicate hardware broadcast.
     */
    public static boolean shouldIgnoreVolumeBroadcastAfterProviderAdjust(
            long nowUptimeMs, long lastProviderAdjustUptimeMs, long coalesceWindowMs) {
        if (lastProviderAdjustUptimeMs <= 0 || coalesceWindowMs <= 0) {
            return false;
        }
        long age = nowUptimeMs - lastProviderAdjustUptimeMs;
        return age >= 0 && age <= coalesceWindowMs;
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
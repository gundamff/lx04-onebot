package io.github.gundamff.lx04onebot;

import android.content.Context;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.util.Log;

/**
 * Keeps PhoneBox orb / dsh-pet visible during on-device realtime duplex without drawing an opaque
 * overlay (that would hide the pet). Brings PhoneBox to front once on call entry and on demand
 * with debounce instead of polling startActivity on a repeating timer.
 */
public final class ConversationOverlayHelper {
    private static final String TAG = "Lx04ConvOverlay";
    private static final long ON_DEMAND_DEBOUNCE_MS = 1500L;

    private final Handler mainHandler;

    private ForegroundCallback foregroundCallback;
    private boolean realtimeUiGuardActive;
    private long lastFrontBringElapsedMs;

    public interface ForegroundCallback {
        void bringPhoneBoxToFront();
    }

    public ConversationOverlayHelper(Context context) {
        this.mainHandler = new Handler(Looper.getMainLooper());
    }

    public void setForegroundCallback(ForegroundCallback callback) {
        this.foregroundCallback = callback;
    }

    public synchronized boolean isShowingRealtimeShield() {
        return realtimeUiGuardActive;
    }

    /** Legacy Path-B hook: no fullscreen layer over PhoneBox. */
    public synchronized void show() {
        Log.i(TAG, "show(): legacy no-op; PhoneBox stays visible during device duplex");
    }

    public synchronized void hide() {
        hideRealtimeCallShield();
    }

    public void showRealtimeCallShield() {
        mainHandler.post(this::showRealtimeCallShieldOnMain);
    }

    public void reassertPhoneBoxOnDemand() {
        mainHandler.post(this::reassertPhoneBoxOnDemandOnMain);
    }

    public void hideRealtimeCallShield() {
        mainHandler.post(this::hideRealtimeCallShieldOnMain);
    }

    private synchronized void showRealtimeCallShieldOnMain() {
        if (realtimeUiGuardActive) {
            reassertPhoneBoxOnDemandOnMain();
            return;
        }
        realtimeUiGuardActive = true;
        lastFrontBringElapsedMs = SystemClock.elapsedRealtime();
        bringPhoneBoxToFrontBestEffort();
        Log.i(TAG, "realtime call ui guard active (on-demand PhoneBox foreground, no opaque overlay)");
    }

    private synchronized void reassertPhoneBoxOnDemandOnMain() {
        if (!realtimeUiGuardActive) {
            return;
        }
        long now = SystemClock.elapsedRealtime();
        if (now - lastFrontBringElapsedMs < ON_DEMAND_DEBOUNCE_MS) {
            return;
        }
        lastFrontBringElapsedMs = now;
        bringPhoneBoxToFrontBestEffort();
    }

    private synchronized void hideRealtimeCallShieldOnMain() {
        if (!realtimeUiGuardActive) {
            return;
        }
        realtimeUiGuardActive = false;
        Log.i(TAG, "realtime call ui guard cleared");
    }

    private void bringPhoneBoxToFrontBestEffort() {
        ForegroundCallback cb = foregroundCallback;
        if (cb != null) {
            try {
                cb.bringPhoneBoxToFront();
            } catch (Throwable t) {
                Log.w(TAG, "bring PhoneBox front failed", t);
            }
        }
    }
}

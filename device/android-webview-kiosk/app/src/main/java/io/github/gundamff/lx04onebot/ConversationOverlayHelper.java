package io.github.gundamff.lx04onebot;

import android.content.Context;
import android.os.Handler;
import android.os.Looper;
import android.util.Log;

/**
 * Keeps PhoneBox orb / dsh-pet visible during on-device realtime duplex. Does not draw an opaque
 * overlay (that would hide the pet). ScrollText is beaten by re-ordering PhoneBox to the front.
 */
public final class ConversationOverlayHelper {
    private static final String TAG = "Lx04ConvOverlay";
    private static final long PHONEBOX_REASSERT_MS = 1800L;

    private final Handler mainHandler;

    private ForegroundCallback foregroundCallback;
    private boolean realtimeUiGuardActive;
    private final Runnable reassertPhoneBoxRunnable = new Runnable() {
        @Override
        public void run() {
            if (!realtimeUiGuardActive) {
                return;
            }
            bringPhoneBoxToFrontBestEffort();
            mainHandler.postDelayed(this, PHONEBOX_REASSERT_MS);
        }
    };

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

    public void hideRealtimeCallShield() {
        mainHandler.post(this::hideRealtimeCallShieldOnMain);
    }

    private synchronized void showRealtimeCallShieldOnMain() {
        if (realtimeUiGuardActive) {
            bringPhoneBoxToFrontBestEffort();
            return;
        }
        realtimeUiGuardActive = true;
        bringPhoneBoxToFrontBestEffort();
        mainHandler.removeCallbacks(reassertPhoneBoxRunnable);
        mainHandler.postDelayed(reassertPhoneBoxRunnable, PHONEBOX_REASSERT_MS);
        Log.i(TAG, "realtime call ui guard active (PhoneBox foreground, no opaque overlay)");
    }

    private synchronized void hideRealtimeCallShieldOnMain() {
        if (!realtimeUiGuardActive) {
            return;
        }
        realtimeUiGuardActive = false;
        mainHandler.removeCallbacks(reassertPhoneBoxRunnable);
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

package io.github.gundamff.lx04onebot;

import android.content.Context;
import android.graphics.Color;
import android.graphics.PixelFormat;
import android.os.Build;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.util.Log;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;

/**
 * Fullscreen call shield (TYPE_APPLICATION_OVERLAY) during on-device realtime duplex only.
 * Opaque, not focusable, not touchable — blocks ScrollText Activity visually while PhoneBox
 * stays underneath; round-turn / PhoneBox standby does not use this layer.
 */
public final class ConversationOverlayHelper {
    private static final String TAG = "Lx04ConvOverlay";
    private static final String OVERLAY_TITLE = "LX04 Realtime Call";
    private static final int SHIELD_COLOR = 0xFF141720;

    private final Context appContext;
    private final Handler mainHandler;
    private final WindowManager windowManager;

    private View realtimeShield;
    private WindowManager.LayoutParams realtimeShieldLp;

    public ConversationOverlayHelper(Context context) {
        Context app = context.getApplicationContext();
        this.appContext = app != null ? app : context;
        this.mainHandler = new Handler(Looper.getMainLooper());
        this.windowManager = (WindowManager) this.appContext.getSystemService(Context.WINDOW_SERVICE);
    }

    public synchronized boolean isShowingRealtimeShield() {
        return realtimeShield != null && isViewAttached(realtimeShield);
    }

    /** Legacy hook: realtime shield is separate from Path-B MainActivity orb front. */
    public synchronized void show() {
        Log.i(TAG, "show(): legacy no-op; use showRealtimeCallShield during device duplex");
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
        if (windowManager == null) {
            return;
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M && !Settings.canDrawOverlays(appContext)) {
            Log.w(TAG, "realtime shield skipped: overlay permission missing");
            return;
        }
        if (realtimeShield != null && isViewAttached(realtimeShield) && realtimeShieldLp != null) {
            try {
                windowManager.updateViewLayout(realtimeShield, realtimeShieldLp);
            } catch (Throwable ignored) {
            }
            return;
        }
        hideRealtimeCallShieldOnMain();
        try {
            View shield = new View(appContext);
            shield.setBackgroundColor(SHIELD_COLOR);
            int overlayType = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                    ? WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
                    : WindowManager.LayoutParams.TYPE_PHONE;
            WindowManager.LayoutParams lp = new WindowManager.LayoutParams(
                    WindowManager.LayoutParams.MATCH_PARENT,
                    WindowManager.LayoutParams.MATCH_PARENT,
                    overlayType,
                    WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE
                            | WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE
                            | WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN
                            | WindowManager.LayoutParams.FLAG_FULLSCREEN
                            | WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON,
                    PixelFormat.OPAQUE
            );
            lp.gravity = Gravity.TOP | Gravity.START;
            lp.setTitle(OVERLAY_TITLE);
            windowManager.addView(shield, lp);
            realtimeShield = shield;
            realtimeShieldLp = lp;
            Log.i(TAG, "realtime call shield shown");
        } catch (Throwable t) {
            Log.w(TAG, "realtime shield add failed", t);
            realtimeShield = null;
            realtimeShieldLp = null;
        }
    }

    private synchronized void hideRealtimeCallShieldOnMain() {
        View v = realtimeShield;
        realtimeShield = null;
        realtimeShieldLp = null;
        if (v != null && windowManager != null) {
            try {
                windowManager.removeViewImmediate(v);
            } catch (Throwable ignored) {
            }
        }
    }

    private static boolean isViewAttached(View view) {
        if (view == null) {
            return false;
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.KITKAT) {
            return view.isAttachedToWindow();
        }
        return view.getWindowToken() != null;
    }
}
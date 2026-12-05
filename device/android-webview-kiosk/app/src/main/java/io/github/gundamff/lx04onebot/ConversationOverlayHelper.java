package io.github.gundamff.lx04onebot;

import android.content.Context;
import android.util.Log;

/**
 * Conversation overlay helper.
 *
 * We intentionally do NOT add a second fullscreen SYSTEM_ALERT_WINDOW WebView on top of
 * MainActivity: that stole focus/touches (「返回待机卡片」dead) and showed a cold/laggy
 * second orb without the JS shell bridge (captions/waveform/return).
 *
 * Mode-2 coverage of stock UI is done by bringing MainActivity to front while
 * MicoLauncher PLAY_AUDIO + SYSTEM_ALERT_WINDOW stay ignore.
 */
public final class ConversationOverlayHelper {
    private static final String TAG = "Lx04ConvOverlay";

    public ConversationOverlayHelper(Context context) {
        // retained for KeepAlive wiring / future non-touch visual layers
    }

    public synchronized boolean isShowing() {
        return false;
    }

    public synchronized void show() {
        // No-op: MainActivity is the conversation surface.
        Log.i(TAG, "show(): skipped touch WebView overlay; use MainActivity orb");
        hide();
    }

    public synchronized void hide() {
        // Nothing attached.
    }
}
package io.github.gundamff.lx04onebot;

import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.graphics.PixelFormat;
import android.os.Build;
import android.provider.Settings;
import android.view.Gravity;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;

/**
 * Conversation-only SYSTEM_ALERT_WINDOW orb overlay.
 * Shown while a mode-2 call is active; must be hidden on hangup / return to PhoneBox standby.
 * Never used for the permanent 「老爱桌面」pill.
 */
public final class ConversationOverlayHelper {
    private static final String PREFS = "lx04_kiosk";
    private static final String KEY_URL = "ui_url";

    private final Context appContext;
    private final WindowManager windowManager;
    private FrameLayout root;
    private WebView webView;
    private WindowManager.LayoutParams layoutParams;

    public ConversationOverlayHelper(Context context) {
        this.appContext = context.getApplicationContext();
        this.windowManager = (WindowManager) appContext.getSystemService(Context.WINDOW_SERVICE);
    }

    public synchronized boolean isShowing() {
        return root != null && root.isAttachedToWindow();
    }

    public synchronized void show() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M && !Settings.canDrawOverlays(appContext)) {
            return;
        }
        if (isShowing()) {
            try {
                windowManager.updateViewLayout(root, layoutParams);
            } catch (Exception ignored) {
            }
            return;
        }
        hide();
        root = new FrameLayout(appContext);
        root.setBackgroundColor(Color.BLACK);
        webView = new WebView(appContext);
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        webView.setWebViewClient(new WebViewClient());
        root.addView(webView, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        int type = Build.VERSION.SDK_INT >= Build.VERSION_CODES.O
                ? WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
                : WindowManager.LayoutParams.TYPE_PHONE;
        layoutParams = new WindowManager.LayoutParams(
                WindowManager.LayoutParams.MATCH_PARENT,
                WindowManager.LayoutParams.MATCH_PARENT,
                type,
                WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL
                        | WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN
                        | WindowManager.LayoutParams.FLAG_HARDWARE_ACCELERATED,
                PixelFormat.TRANSLUCENT);
        layoutParams.gravity = Gravity.TOP | Gravity.START;
        try {
            windowManager.addView(root, layoutParams);
            webView.loadUrl(resolveOrbUrl());
        } catch (Exception e) {
            hide();
        }
    }

    public synchronized void hide() {
        if (webView != null) {
            try {
                webView.stopLoading();
                webView.destroy();
            } catch (Exception ignored) {
            }
            webView = null;
        }
        if (root != null) {
            try {
                if (root.isAttachedToWindow()) {
                    windowManager.removeView(root);
                }
            } catch (Exception ignored) {
            }
            root = null;
        }
        layoutParams = null;
    }

    private String resolveOrbUrl() {
        SharedPreferences prefs = appContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        String base = prefs.getString(KEY_URL, null);
        if (base == null || base.trim().isEmpty()) {
            base = BuildConfig.DEFAULT_UI_URL;
        }
        base = base.trim();
        if (base.endsWith("/")) {
            base = base.substring(0, base.length() - 1);
        }
        // Prefer /orb embed path for conversation overlay.
        if (base.contains("/orb")) {
            return base.contains("?") ? base + "&device=1" : base + "?device=1";
        }
        if (base.contains("?")) {
            return base.replaceFirst("\\?.*$", "") + "/orb?device=1";
        }
        return base + "/orb?device=1";
    }
}
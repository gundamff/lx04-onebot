package io.github.gundamff.lx04onebot;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.os.Build;
import android.os.Bundle;
import android.os.PowerManager;
import android.view.View;
import android.view.WindowManager;
import android.view.inputmethod.InputMethodManager;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.Toast;

/**
 * Thin landscape WebView shell for the 800x480 LX04 panel.
 * Loads the same PC/LAN Python UI (/orb, /settings, /status).
 * Does NOT implement OneBot, TTS, or wake/ASR logic.
 *
 * Keepalive honesty:
 * - Never calls finish() in onPause/onStop.
 * - Coordinates with KioskKeepAliveService for foreground notification + optional
 *   SYSTEM_ALERT_WINDOW reopen bubble when merely backgrounded.
 * - If com.xiaomi.micolauncher force-stops this package, this UID is terminated
 *   and same-app mechanisms cannot self-revive; install the companion :reopen
 *   watchdog APK (io.github.gundamff.lx04onebot.reopen) for cross-UID recovery.
 */
public class MainActivity extends Activity {
    public static final String EXTRA_START_URL = "start_url";
    private static final String PREFS = "lx04_kiosk";
    private static final String KEY_URL = "ui_url";

    private View rootView;
    private WebView webView;
    private EditText urlInput;
    private LinearLayout errorPanel;
    private Button btnOrb;
    private Button btnSettings;
    private Button btnStatus;
    private PowerManager.WakeLock wakeLock;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        setContentView(R.layout.activity_main);

        rootView = findViewById(R.id.root);
        webView = findViewById(R.id.webView);
        urlInput = findViewById(R.id.urlInput);
        errorPanel = findViewById(R.id.errorPanel);
        Button btnReload = findViewById(R.id.btnReload);
        Button btnErrorRetry = findViewById(R.id.btnErrorRetry);
        btnOrb = findViewById(R.id.btnOrb);
        btnSettings = findViewById(R.id.btnSettings);
        btnStatus = findViewById(R.id.btnStatus);

        configureWebView();

        String initial = resolveStartUrl(getIntent());
        urlInput.setText(initial);
        updateActiveNavTab(initial);

        btnReload.setOnClickListener(v -> loadCurrentUrl());
        if (btnErrorRetry != null) {
            btnErrorRetry.setOnClickListener(v -> loadCurrentUrl());
        }
        btnOrb.setOnClickListener(v -> navigateToPath("/orb"));
        btnSettings.setOnClickListener(v -> navigateToPath("/settings"));
        btnStatus.setOnClickListener(v -> navigateToPath("/status"));
        urlInput.setOnEditorActionListener((v, actionId, event) -> {
            loadCurrentUrl();
            return true;
        });

        acquireWakeLock();
        notifyKeepAliveService(KioskKeepAliveService.ACTION_ACTIVITY_FOREGROUND);
        loadCurrentUrl();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        if (intent != null) {
            String extraUrl = intent.getStringExtra(EXTRA_START_URL);
            if (extraUrl != null && extraUrl.trim().length() > 0) {
                urlInput.setText(extraUrl.trim());
                loadCurrentUrl();
            }
        }
        notifyKeepAliveService(KioskKeepAliveService.ACTION_ACTIVITY_FOREGROUND);
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (webView != null) {
            webView.onResume();
        }
        notifyKeepAliveService(KioskKeepAliveService.ACTION_ACTIVITY_FOREGROUND);
    }

    @Override
    protected void onPause() {
        // Deliberately do NOT call finish(): keep activity + WebView warm when backgrounded.
        if (webView != null) {
            webView.onPause();
        }
        if (!isFinishing()) {
            notifyKeepAliveService(KioskKeepAliveService.ACTION_ACTIVITY_BACKGROUND);
        }
        super.onPause();
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) {
            notifyKeepAliveService(KioskKeepAliveService.ACTION_ACTIVITY_FOREGROUND);
        } else if (!isFinishing()) {
            notifyKeepAliveService(KioskKeepAliveService.ACTION_ACTIVITY_BACKGROUND);
        }
    }

    private void notifyKeepAliveService(String action) {
        try {
            Intent serviceIntent = new Intent(this, KioskKeepAliveService.class);
            serviceIntent.setAction(action);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                startForegroundService(serviceIntent);
            } else {
                startService(serviceIntent);
            }
        } catch (Exception ignored) {
            // Best-effort keepalive notification; never crash the UI shell.
        }
    }

    private String resolveStartUrl(Intent intent) {
        if (intent != null) {
            String fromExtra = intent.getStringExtra(EXTRA_START_URL);
            if (fromExtra != null && fromExtra.trim().length() > 0) {
                return fromExtra.trim();
            }
        }
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        return prefs.getString(KEY_URL, BuildConfig.DEFAULT_UI_URL);
    }

    @SuppressLint("SetJavaScriptEnabled")
    private void configureWebView() {
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setMediaPlaybackRequiresUserGesture(false);
        settings.setLoadWithOverviewMode(true);
        settings.setUseWideViewPort(true);
        settings.setSupportZoom(false);
        settings.setBuiltInZoomControls(false);
        settings.setDisplayZoomControls(false);
        settings.setTextZoom(100);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        settings.setLayoutAlgorithm(WebSettings.LayoutAlgorithm.NORMAL);
        webView.setBackgroundColor(Color.parseColor("#05070C"));
        webView.setWebChromeClient(new WebChromeClient());
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageFinished(WebView view, String url) {
                errorPanel.setVisibility(View.GONE);
                if (url != null && url.startsWith("http")) {
                    getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString(KEY_URL, url).apply();
                    urlInput.setText(url);
                    updateActiveNavTab(url);
                }
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request != null && request.isForMainFrame()) {
                    errorPanel.setVisibility(View.VISIBLE);
                }
            }

            @SuppressWarnings("deprecation")
            @Override
            public void onReceivedError(WebView view, int errorCode, String description, String failingUrl) {
                if (failingUrl == null || failingUrl.equals(view.getUrl())) {
                    errorPanel.setVisibility(View.VISIBLE);
                }
            }
        });
    }

    private void updateActiveNavTab(String url) {
        String lower = url != null ? url.toLowerCase() : "";
        boolean isSettings = lower.contains("/settings");
        boolean isStatus = lower.contains("/status");
        boolean isOrb = !isSettings && !isStatus;
        styleTabButton(btnOrb, isOrb);
        styleTabButton(btnSettings, isSettings);
        styleTabButton(btnStatus, isStatus);
    }

    private void styleTabButton(Button button, boolean active) {
        if (button == null) {
            return;
        }
        button.setBackgroundResource(active ? R.drawable.bg_shell_tab_active : R.drawable.bg_shell_tab);
        button.setTextColor(active ? Color.parseColor("#E0F2FE") : Color.parseColor("#94A3B8"));
    }

    private void clearUrlFocus() {
        if (urlInput != null) {
            urlInput.clearFocus();
            InputMethodManager imm = (InputMethodManager) getSystemService(Context.INPUT_METHOD_SERVICE);
            if (imm != null) {
                imm.hideSoftInputFromWindow(urlInput.getWindowToken(), 0);
            }
        }
        if (rootView != null) {
            rootView.requestFocus();
        }
    }

    private void loadCurrentUrl() {
        String url = urlInput.getText() != null ? urlInput.getText().toString().trim() : "";
        if (url.length() == 0) {
            Toast.makeText(this, R.string.url_hint, Toast.LENGTH_SHORT).show();
            return;
        }
        if (!url.startsWith("http://") && !url.startsWith("https://")) {
            url = "http://" + url;
            urlInput.setText(url);
        }
        clearUrlFocus();
        errorPanel.setVisibility(View.GONE);
        updateActiveNavTab(url);
        getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString(KEY_URL, url).apply();
        webView.loadUrl(url);
    }

    private void navigateToPath(String path) {
        String current = urlInput.getText() != null ? urlInput.getText().toString().trim() : "";
        if (current.length() == 0) {
            current = BuildConfig.DEFAULT_UI_URL;
        }
        String base = current;
        int scheme = base.indexOf("://");
        if (scheme > 0) {
            int pathStart = base.indexOf('/', scheme + 3);
            if (pathStart > 0) {
                base = base.substring(0, pathStart);
            }
        }
        urlInput.setText(base + path);
        loadCurrentUrl();
    }

    @SuppressWarnings("deprecation")
    private void acquireWakeLock() {
        PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
        if (pm == null) {
            return;
        }
        wakeLock = pm.newWakeLock(
                PowerManager.SCREEN_BRIGHT_WAKE_LOCK | PowerManager.ON_AFTER_RELEASE,
                "lx04onebot:webview"
        );
        wakeLock.setReferenceCounted(false);
        if (!wakeLock.isHeld()) {
            wakeLock.acquire();
        }
    }

    @Override
    protected void onDestroy() {
        if (wakeLock != null && wakeLock.isHeld()) {
            wakeLock.release();
        }
        if (webView != null) {
            webView.destroy();
        }
        super.onDestroy();
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
            return;
        }
        // Keep the shell task warm rather than destroying MainActivity on back press.
        moveTaskToBack(true);
    }
}

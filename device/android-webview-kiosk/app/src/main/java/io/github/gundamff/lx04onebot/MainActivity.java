package io.github.gundamff.lx04onebot;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.os.Bundle;
import android.os.PowerManager;
import android.view.View;
import android.view.WindowManager;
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
 * Thin landscape WebView shell for the 800×480 LX04 panel.
 * Loads the same PC/LAN Python UI (/orb, /settings, /status).
 * Does NOT implement OneBot, TTS, or wake/ASR logic.
 *
 * STATUS: buildable scaffold — NOT verified on real LX04 / SP5.5 hardware.
 */
public class MainActivity extends Activity {
    public static final String EXTRA_START_URL = "start_url";
    private static final String PREFS = "lx04_kiosk";
    private static final String KEY_URL = "ui_url";

    private WebView webView;
    private EditText urlInput;
    private LinearLayout errorPanel;
    private PowerManager.WakeLock wakeLock;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        setContentView(R.layout.activity_main);

        webView = findViewById(R.id.webView);
        urlInput = findViewById(R.id.urlInput);
        errorPanel = findViewById(R.id.errorPanel);
        Button btnReload = findViewById(R.id.btnReload);
        Button btnOrb = findViewById(R.id.btnOrb);
        Button btnSettings = findViewById(R.id.btnSettings);
        Button btnStatus = findViewById(R.id.btnStatus);

        configureWebView();

        String initial = resolveStartUrl();
        urlInput.setText(initial);

        btnReload.setOnClickListener(v -> loadCurrentUrl());
        btnOrb.setOnClickListener(v -> navigateToPath("/orb"));
        btnSettings.setOnClickListener(v -> navigateToPath("/settings"));
        btnStatus.setOnClickListener(v -> navigateToPath("/status"));
        urlInput.setOnEditorActionListener((v, actionId, event) -> {
            loadCurrentUrl();
            return true;
        });

        acquireWakeLock();
        startService(new Intent(this, KioskKeepAliveService.class));
        loadCurrentUrl();
    }

    private String resolveStartUrl() {
        Intent intent = getIntent();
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
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        settings.setLayoutAlgorithm(WebSettings.LayoutAlgorithm.TEXT_AUTOSIZING);
        webView.setBackgroundColor(Color.BLACK);
        webView.setWebChromeClient(new WebChromeClient());
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageFinished(WebView view, String url) {
                errorPanel.setVisibility(View.GONE);
                if (url != null && url.startsWith("http")) {
                    getSharedPreferences(PREFS, MODE_PRIVATE).edit().putString(KEY_URL, url).apply();
                    urlInput.setText(url);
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
                errorPanel.setVisibility(View.VISIBLE);
            }
        });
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
        errorPanel.setVisibility(View.GONE);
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
        super.onBackPressed();
    }
}

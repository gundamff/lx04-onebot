package io.github.gundamff.lx04onebot;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.pm.ShortcutInfo;
import android.content.pm.ShortcutManager;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.graphics.drawable.Icon;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;
import android.util.Log;
import android.view.View;
import android.view.WindowManager;
import android.view.inputmethod.InputMethodManager;
import android.speech.RecognitionListener;
import android.speech.RecognizerIntent;
import android.speech.SpeechRecognizer;
import android.os.Bundle;
import android.webkit.JavascriptInterface;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.ArrayList;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.ImageButton;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.util.List;
import java.util.Locale;

/**
 * Fullscreen landscape WebView shell for 老爱桌面 on 800x480 LX04 panels.
 *
 * Architectural note (2026-12-05):
 * - Preferred direction: the orb lives as an official PhoneBox page (/phonebox/orb) and
 *   configuration lives in PC PhoneBox admin (:8765/settings -> :8875/phonebox/settings);
 *   KioskKeepAliveService handles on-device mute (LocalAudioGate) and background STREAM_ALARM TTS
 *   without covering PhoneBox with an overlay Activity.
 * - Legacy compatibility path retained here: startPhoneBoxStandby + returnToOrb.
 * - Does NOT implement OneBot or /status directly on-device; only hosts thin WebView routes
 *   (/orb, /settings redirect notice, /status preview when explicitly requested) on :8875.
 * - Keeps MAIN+LAUNCHER as the entry; HomeLauncherAlias stays disabled so MicoLauncher remains
 *   the system HOME (preserving OEM arbitration/audio). Never modifies app-ops.
 */
public class MainActivity extends Activity {
    public static final String EXTRA_START_URL = "start_url";
    public static final String EXTRA_STAGE = "stage";
    public static final String EXTRA_PHONEBOX_PACKAGE = "phonebox_package";
    public static final String EXTRA_PHONEBOX_ACTIVITY = "phonebox_activity";
    public static final String EXTRA_PHONEBOX_ENABLED = "phonebox_enabled";
    public static final String EXTRA_ASR_MODE = "asr_mode";
    public static final String EXTRA_SKIP_WAKE_SPEECH = "skip_wake_speech";
    public static final String EXTRA_SKIP_AUDIO_MUTE = "skip_audio_mute";
    public static final String EXTRA_ORB_STATE = "orb_state";
    public static final String EXTRA_TTS_AUDIO_URL = "tts_audio_url";
    public static final String EXTRA_USER_TEXT = "user_text";
    public static final String EXTRA_REPLY_TEXT = "reply_text";
    public static final String ACTION_START_PHONEBOX_STANDBY = "io.github.gundamff.lx04onebot.ACTION_START_PHONEBOX_STANDBY";
    public static final String ACTION_RETURN_TO_ORB = "io.github.gundamff.lx04onebot.ACTION_RETURN_TO_ORB";
    public static final String ACTION_AUDIO_MUTE = LocalAudioGate.ACTION_AUDIO_MUTE;
    public static final String ACTION_AUDIO_RESTORE = LocalAudioGate.ACTION_AUDIO_RESTORE;
    public static final String ACTION_PLAY_TTS = "io.github.gundamff.lx04onebot.ACTION_PLAY_TTS";
    public static final String ASR_MODE_AUDIORECORD = "audiorecord";
    public static final String ASR_MODE_OFFICIAL_INTERCEPT = "official_intercept";

    private static final String PREFS = "lx04_kiosk";
    private static final String KEY_URL = "ui_url";
    private static final String KEY_DISPLAY_NAME = "display_name";
    private static final String KEY_WAKE_PREFS = "wake_takeover_prefs";
    private static final String KEY_PHONEBOX_ENABLED = "phonebox_standby_enabled";
    private static final String KEY_PHONEBOX_PACKAGE = "phonebox_package";
    private static final String KEY_PHONEBOX_ACTIVITY = "phonebox_activity";
    private static final String KEY_PIN_SHORTCUT_REQUESTED = "pin_shortcut_requested";
    private static final String SHORTCUT_ID_MAIN = "laoaizhuomian_main";
    private static final String KIOSK_UA_TOKEN = "Lx04Kiosk/1";

    private final Handler uiHandler = new Handler(Looper.getMainLooper());

    private View rootView;
    private WebView webView;
    private EditText urlInput;
    private LinearLayout errorPanel;
    private TextView errorUrlText;
    private LinearLayout urlOverlay;
    private PowerManager.WakeLock wakeLock;

    private String savedServiceUrl;
    private boolean mainFrameLoadError = false;
    private volatile boolean activityResumed = false;
    private volatile boolean windowFocused = false;
    private volatile boolean inPhoneBoxStandby = false;
    private volatile long phoneBoxLaunchedAtMs = 0L;
    private static final long PHONEBOX_LAUNCH_GRACE_MS = 1200L;
    private Runnable pendingAutoStandbyTask = null;

    private final Runnable focusVerifyTask = new Runnable() {
        @Override
        public void run() {
            if (!isFinishing() && (!activityResumed || !windowFocused)) {
                notifyKeepAliveService(KioskKeepAliveService.ACTION_ACTIVITY_BACKGROUND);
            }
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        LocalAudioGate.get().init(this);
        getWindow().addFlags(
                WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON
                        | WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON
                        | WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED
                        | WindowManager.LayoutParams.FLAG_DISMISS_KEYGUARD
        );
        if (Build.VERSION.SDK_INT >= 27) {
            setShowWhenLocked(true);
            setTurnScreenOn(true);
        }
        setContentView(R.layout.activity_main);
        enterImmersiveFullscreen();

        rootView = findViewById(R.id.root);
        webView = findViewById(R.id.webView);
        urlInput = findViewById(R.id.urlInput);
        errorPanel = findViewById(R.id.errorPanel);
        errorUrlText = findViewById(R.id.errorUrlText);
        urlOverlay = findViewById(R.id.shellUrlOverlay);

        Button btnUrlApply = findViewById(R.id.btnUrlApply);
        Button btnUrlClose = findViewById(R.id.btnUrlClose);
        Button btnErrorRetry = findViewById(R.id.btnErrorRetry);
        Button btnErrorChangeUrl = findViewById(R.id.btnErrorChangeUrl);
        ImageButton shellCornerBtn = findViewById(R.id.shellCornerBtn);

        configureWebView();

        Intent launchIntent = getIntent();
        applyPhoneBoxExtras(launchIntent);
        savedServiceUrl = resolveStartUrl(launchIntent);
        if (urlInput != null) {
            urlInput.setText(savedServiceUrl);
        }

        if (btnUrlApply != null) {
            btnUrlApply.setOnClickListener(v -> applyUrlFromInput(true));
        }
        if (btnUrlClose != null) {
            btnUrlClose.setOnClickListener(v -> setUrlOverlayVisible(false));
        }
        if (btnErrorRetry != null) {
            btnErrorRetry.setOnClickListener(v -> loadUrlIntoWebView(withDeviceQuery(readPersistedServiceUrl())));
        }
        if (btnErrorChangeUrl != null) {
            btnErrorChangeUrl.setOnClickListener(v -> {
                if (urlInput != null) {
                    urlInput.setText(readPersistedServiceUrl());
                }
                setUrlOverlayVisible(true);
                if (urlInput != null) {
                    urlInput.requestFocus();
                }
            });
        }
        if (urlInput != null) {
            urlInput.setOnEditorActionListener((v, actionId, event) -> {
                applyUrlFromInput(true);
                return true;
            });
        }
        if (shellCornerBtn != null) {
            shellCornerBtn.setOnClickListener(v -> onCornerButtonTap());
        }

        acquireWakeLock();
        requestPinLauncherShortcutOnce();
        notifyKeepAliveService(KioskKeepAliveService.ACTION_ACTIVITY_FOREGROUND);

        String initialAction = launchIntent != null ? launchIntent.getAction() : null;
        String initialStage = launchIntent != null ? launchIntent.getStringExtra(EXTRA_STAGE) : null;
        String initialTtsUrl = launchIntent != null ? launchIntent.getStringExtra(EXTRA_TTS_AUDIO_URL) : null;
        boolean wantPlayTts = ACTION_PLAY_TTS.equals(initialAction)
                || (initialTtsUrl != null && !initialTtsUrl.trim().isEmpty());
        String initialLoadUrl = withDeviceQuery(savedServiceUrl);
        boolean wantOrb = ACTION_RETURN_TO_ORB.equals(initialAction) || wantPlayTts || "orb".equalsIgnoreCase(initialStage);
        boolean wantSettings = "settings".equalsIgnoreCase(initialStage);
        // Default idle path (null/cards/phonebox) launches official PhoneBox standby when installed.
        boolean launchPhoneBoxNow = ACTION_START_PHONEBOX_STANDBY.equals(initialAction)
                || "phonebox".equalsIgnoreCase(initialStage)
                || "cards".equalsIgnoreCase(initialStage)
                || (initialStage == null || initialStage.trim().isEmpty());
        if (wantOrb) {
            inPhoneBoxStandby = false;
            phoneBoxLaunchedAtMs = 0L;
            launchPhoneBoxNow = false;
            initialLoadUrl = withStageQuery(initialLoadUrl, "orb");
        } else if (wantSettings) {
            inPhoneBoxStandby = false;
            phoneBoxLaunchedAtMs = 0L;
            launchPhoneBoxNow = false;
            initialLoadUrl = withStageQuery(initialLoadUrl, "settings");
        } else {
            initialLoadUrl = withStageQuery(initialLoadUrl, "cards");
        }

        boolean prewarmOnly = launchIntent != null && launchIntent.getBooleanExtra("prewarm", false);
        if (prewarmOnly && launchIntent != null) {
            launchIntent.removeExtra("prewarm");
            setIntent(launchIntent);
        }

        boolean officialIntercept = isOfficialInterceptIntent(launchIntent);
        if (wantOrb && !prewarmOnly && !officialIntercept && !wantPlayTts) {
            Log.i(WakeSpeechHelper.TAG, "MainActivity.onCreate wantOrb -> WakeSpeechHelper.start");
            WakeSpeechHelper.start(this, webView, uiHandler, extractOrigin(readPersistedServiceUrl()));
        } else if (wantOrb && !prewarmOnly && (officialIntercept || wantPlayTts)) {
            Log.i(WakeSpeechHelper.TAG, "MainActivity.onCreate asr_mode=official_intercept -> skip WakeSpeechHelper");
            WakeSpeechHelper.stop(this);
            // Path B: do NOT open AudioRecord(MIC) here so official Xiaoai ASR has uncontested mic access.
            if (initialTtsUrl != null && !initialTtsUrl.trim().isEmpty()) {
                WakeSpeechHelper.playExternalTts(
                        this,
                        webView,
                        uiHandler,
                        extractOrigin(readPersistedServiceUrl()),
                        initialTtsUrl.trim(),
                        launchIntent != null ? launchIntent.getStringExtra(EXTRA_REPLY_TEXT) : "",
                        launchIntent != null ? launchIntent.getStringExtra(EXTRA_USER_TEXT) : ""
                );
            }
        } else if (wantOrb) {
            Log.i(WakeSpeechHelper.TAG, "MainActivity.onCreate prewarm=true -> skip WakeSpeechHelper");
        }
        loadUrlIntoWebView(initialLoadUrl);
        if (launchPhoneBoxNow) {
            if (!startPhoneBoxStandby()) {
                Toast.makeText(this, R.string.phonebox_fallback_toast, Toast.LENGTH_SHORT).show();
            }
        }
    }

    @SuppressWarnings("deprecation")
    private void enterImmersiveFullscreen() {
        try {
            View decor = getWindow().getDecorView();
            if (decor != null) {
                decor.setSystemUiVisibility(
                        View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                                | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                                | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                                | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                                | View.SYSTEM_UI_FLAG_FULLSCREEN
                                | View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                );
            }
        } catch (Throwable ignored) {
            // Best-effort immersive flags across Android 8.1+ devices.
        }
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        applyPhoneBoxExtras(intent);

        boolean loadedCustomUrl = false;
        if (intent != null) {
            String extraUrl = intent.getStringExtra(EXTRA_START_URL);
            String normalized = normalizeServiceUrl(extraUrl);
            if (normalized != null) {
                persistServiceUrl(normalized);
                if (urlInput != null) {
                    urlInput.setText(normalized);
                }
                loadUrlIntoWebView(withDeviceQuery(normalized));
                loadedCustomUrl = true;
            }
        }

        String action = intent != null ? intent.getAction() : null;
        String stage = intent != null ? intent.getStringExtra(EXTRA_STAGE) : null;
        String externalTtsUrl = intent != null ? intent.getStringExtra(EXTRA_TTS_AUDIO_URL) : null;
        if (ACTION_START_PHONEBOX_STANDBY.equals(action) || "phonebox".equalsIgnoreCase(stage)) {
            showFallbackCardsInWebView();
            if (!startPhoneBoxStandby()) {
                Toast.makeText(this, R.string.phonebox_fallback_toast, Toast.LENGTH_SHORT).show();
            }
            return;
        }
        if (ACTION_AUDIO_MUTE.equals(action)) {
            LocalAudioGate.get().muteAsync("intent_mute");
            return;
        }
        if (ACTION_AUDIO_RESTORE.equals(action)) {
            LocalAudioGate.get().restoreAsync("intent_restore");
            return;
        }
        if (ACTION_PLAY_TTS.equals(action) || (externalTtsUrl != null && !externalTtsUrl.trim().isEmpty())) {
            cancelPendingAutoStandby();
            // Kick off unmute immediately; WakeSpeechHelper.onPrepared also awaits
            // LocalAudioGate.ensureUnmutedForPlayback() + pre-start settle before player.start().
            LocalAudioGate.get().restoreAsync("play_tts_unmute");
            
            notifyKeepAliveService(KioskKeepAliveService.ACTION_ACTIVITY_FOREGROUND);
            // Show orb stage WITHOUT calling returnToOrb(true) (which would clobber reply captions to "我在")
            // and WITHOUT opening AudioRecord(MIC).
            switchToOrbForTts();
            if (externalTtsUrl != null && !externalTtsUrl.trim().isEmpty()) {
                WakeSpeechHelper.playExternalTts(
                        this,
                        webView,
                        uiHandler,
                        extractOrigin(readPersistedServiceUrl()),
                        externalTtsUrl.trim(),
                        intent != null ? intent.getStringExtra(EXTRA_REPLY_TEXT) : "",
                        intent != null ? intent.getStringExtra(EXTRA_USER_TEXT) : ""
                );
            }
            return;
        }
        if (ACTION_RETURN_TO_ORB.equals(action) || "orb".equalsIgnoreCase(stage)) {
            cancelPendingAutoStandby();
            // Already being brought to front by this intent — only switch UI.
            // Calling returnToOrb()/startActivity here re-enters onNewIntent and storms.
            boolean skipWakeSpeech = isOfficialInterceptIntent(intent);
            boolean skipAudioMute = intent != null && intent.getBooleanExtra(EXTRA_SKIP_AUDIO_MUTE, false);
            if (skipWakeSpeech && !skipAudioMute) {
                LocalAudioGate.get().muteAsync("return_to_orb");
            }
            notifyKeepAliveService(KioskKeepAliveService.ACTION_ACTIVITY_FOREGROUND);
            switchToOrbUi(false, skipWakeSpeech, !skipAudioMute);
            if (skipAudioMute && intent != null) {
                String stateExtra = intent.getStringExtra(EXTRA_ORB_STATE);
                String replyExtra = intent.getStringExtra(EXTRA_REPLY_TEXT);
                String userExtra = intent.getStringExtra(EXTRA_USER_TEXT);
                if (stateExtra != null || replyExtra != null || userExtra != null) {
                    WakeSpeechHelper.clearCaptionsOnly(
                            webView,
                            uiHandler,
                            stateExtra != null && !stateExtra.trim().isEmpty() ? stateExtra.trim() : "thinking",
                            replyExtra != null ? replyExtra : ""
                    );
                }
            }
            return;
        }
        if ("settings".equalsIgnoreCase(stage)) {
            inPhoneBoxStandby = false;
            phoneBoxLaunchedAtMs = 0L;
            notifyKeepAliveService(KioskKeepAliveService.ACTION_ACTIVITY_FOREGROUND);
            navigateToRoute("/settings");
            return;
        }
        if ("cards".equalsIgnoreCase(stage)) {
            notifyKeepAliveService(KioskKeepAliveService.ACTION_ACTIVITY_FOREGROUND);
            showFallbackCardsInWebView();
            if (!startPhoneBoxStandby()) {
                inPhoneBoxStandby = false;
                phoneBoxLaunchedAtMs = 0L;
                Toast.makeText(this, R.string.phonebox_fallback_toast, Toast.LENGTH_SHORT).show();
            }
            return;
        }
        if (!loadedCustomUrl && inPhoneBoxStandby) {
            // Returning from PhoneBox standby via return pill / notification / launcher tap -> Orb.
            // Intent already foregrounded MainActivity; do not startActivity again.
            notifyKeepAliveService(KioskKeepAliveService.ACTION_ACTIVITY_FOREGROUND);
            switchToOrbUi(false);
            return;
        }
        notifyKeepAliveService(KioskKeepAliveService.ACTION_ACTIVITY_FOREGROUND);
    }

    @Override
    protected void onResume() {
        super.onResume();
        activityResumed = true;
        if (inPhoneBoxStandby && (SystemClock.elapsedRealtime() - phoneBoxLaunchedAtMs) > PHONEBOX_LAUNCH_GRACE_MS) {
            inPhoneBoxStandby = false;
            phoneBoxLaunchedAtMs = 0L;
        }
        enterImmersiveFullscreen();
        if (webView != null) {
            webView.onResume();
        }
        uiHandler.removeCallbacks(focusVerifyTask);
        if (hasWindowFocus()) {
            windowFocused = true;
            notifyKeepAliveService(KioskKeepAliveService.ACTION_ACTIVITY_FOREGROUND);
        } else {
            uiHandler.postDelayed(focusVerifyTask, 900L);
        }
    }

    @Override
    protected void onPause() {
        // Deliberately do NOT call finish(): keep activity + WebView warm when backgrounded.
        activityResumed = false;
        windowFocused = false;
        uiHandler.removeCallbacks(focusVerifyTask);
        if (webView != null) {
            webView.onPause();
        }
        if (!isFinishing()) {
            notifyKeepAliveService(KioskKeepAliveService.ACTION_ACTIVITY_BACKGROUND);
        }
        super.onPause();
    }

    @Override
    protected void onStop() {
        activityResumed = false;
        windowFocused = false;
        uiHandler.removeCallbacks(focusVerifyTask);
        if (!isFinishing()) {
            notifyKeepAliveService(KioskKeepAliveService.ACTION_ACTIVITY_BACKGROUND);
        }
        super.onStop();
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        windowFocused = hasFocus;
        uiHandler.removeCallbacks(focusVerifyTask);
        if (hasFocus) {
            enterImmersiveFullscreen();
        }
        if (hasFocus && activityResumed) {
            notifyKeepAliveService(KioskKeepAliveService.ACTION_ACTIVITY_FOREGROUND);
        } else if (!hasFocus && !isFinishing()) {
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

    /**
     * Best-effort request to pin a launcher shortcut on Android 8.0+ launchers that support it.
     * MicoLauncher typically ignores or declines third-party pin requests; failures are caught cleanly.
     */
    private void requestPinLauncherShortcutOnce() {
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        if (prefs.getBoolean(KEY_PIN_SHORTCUT_REQUESTED, false)) {
            return;
        }
        prefs.edit().putBoolean(KEY_PIN_SHORTCUT_REQUESTED, true).apply();

        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) {
            return;
        }
        try {
            ShortcutManager sm = getSystemService(ShortcutManager.class);
            if (sm == null || !sm.isRequestPinShortcutSupported()) {
                return;
            }
            List<ShortcutInfo> pinned = sm.getPinnedShortcuts();
            if (pinned != null) {
                for (ShortcutInfo item : pinned) {
                    if (item != null && SHORTCUT_ID_MAIN.equals(item.getId())) {
                        return;
                    }
                }
            }
            Intent launchIntent = new Intent(this, MainActivity.class);
            launchIntent.setAction(Intent.ACTION_MAIN);
            launchIntent.addCategory(Intent.CATEGORY_LAUNCHER);

            ShortcutInfo shortcut = new ShortcutInfo.Builder(this, SHORTCUT_ID_MAIN)
                    .setShortLabel(getString(R.string.shortcut_short_label))
                    .setLongLabel(getString(R.string.shortcut_long_label))
                    .setIcon(Icon.createWithResource(this, R.mipmap.ic_launcher))
                    .setIntent(launchIntent)
                    .build();
            sm.requestPinShortcut(shortcut, null);
        } catch (Throwable ignored) {
            // Best-effort only; never interrupt launch on custom OEM launchers.
        }
    }

    private String resolveStartUrl(Intent intent) {
        if (intent != null) {
            String fromExtra = normalizeServiceUrl(intent.getStringExtra(EXTRA_START_URL));
            if (fromExtra != null) {
                persistServiceUrl(fromExtra);
                return fromExtra;
            }
        }
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        String stored = normalizeServiceUrl(prefs.getString(KEY_URL, null));
        if (stored != null) {
            return stored;
        }
        return BuildConfig.DEFAULT_UI_URL;
    }

    private void persistServiceUrl(String normalizedUrl) {
        savedServiceUrl = normalizedUrl;
        getSharedPreferences(PREFS, MODE_PRIVATE)
                .edit()
                .putString(KEY_URL, normalizedUrl)
                .commit();
    }

    private String readPersistedServiceUrl() {
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        String stored = normalizeServiceUrl(prefs.getString(KEY_URL, null));
        if (stored != null) {
            return stored;
        }
        return savedServiceUrl != null ? savedServiceUrl : BuildConfig.DEFAULT_UI_URL;
    }

    private String readPersistedDisplayName() {
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        String stored = prefs.getString(KEY_DISPLAY_NAME, null);
        if (stored != null && stored.trim().length() > 0) {
            return stored.trim();
        }
        return getString(R.string.app_name);
    }

    private String persistDisplayName(String rawName) {
        String cleaned = rawName != null ? rawName.trim() : "";
        if (cleaned.length() == 0) {
            cleaned = getString(R.string.app_name);
        }
        if (cleaned.length() > 24) {
            cleaned = cleaned.substring(0, 24);
        }
        getSharedPreferences(PREFS, MODE_PRIVATE)
                .edit()
                .putString(KEY_DISPLAY_NAME, cleaned)
                .commit();
        return cleaned;
    }

    private String readPersistedWakePrefsJson() {
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        String stored = prefs.getString(KEY_WAKE_PREFS, null);
        return (stored != null && stored.trim().length() > 0) ? stored : "{}";
    }

    private boolean persistWakePrefsJson(String rawJson) {
        String cleaned = rawJson != null ? rawJson.trim() : "{}";
        if (cleaned.length() == 0 || cleaned.length() > 2048) {
            return false;
        }
        getSharedPreferences(PREFS, MODE_PRIVATE)
                .edit()
                .putString(KEY_WAKE_PREFS, cleaned)
                .commit();
        return true;
    }

    private void applyPhoneBoxExtras(Intent intent) {
        if (intent == null) {
            return;
        }
        if (intent.hasExtra(EXTRA_PHONEBOX_PACKAGE)) {
            persistPhoneBoxPackage(intent.getStringExtra(EXTRA_PHONEBOX_PACKAGE));
        }
        if (intent.hasExtra(EXTRA_PHONEBOX_ACTIVITY)) {
            persistPhoneBoxActivity(intent.getStringExtra(EXTRA_PHONEBOX_ACTIVITY));
        }
        if (intent.hasExtra(EXTRA_PHONEBOX_ENABLED)) {
            persistPhoneBoxEnabled(intent.getBooleanExtra(EXTRA_PHONEBOX_ENABLED, true));
        }
    }

    static String sanitizePackageName(String raw) {
        if (raw == null) {
            return null;
        }
        String trimmed = raw.trim();
        if (trimmed.length() == 0) {
            return "";
        }
        if (trimmed.length() > 128 || trimmed.startsWith(".") || trimmed.endsWith(".") || trimmed.contains("..")) {
            return null;
        }
        int dotCount = 0;
        for (int i = 0; i < trimmed.length(); i++) {
            char ch = trimmed.charAt(i);
            boolean ok = (ch >= 'a' && ch <= 'z')
                    || (ch >= 'A' && ch <= 'Z')
                    || (ch >= '0' && ch <= '9')
                    || ch == '_'
                    || ch == '.';
            if (!ok) {
                return null;
            }
            if (ch == '.') {
                dotCount++;
            }
        }
        return dotCount >= 1 ? trimmed : null;
    }

    static String sanitizeActivityName(String raw) {
        if (raw == null) {
            return "";
        }
        String trimmed = raw.trim();
        if (trimmed.length() == 0) {
            return "";
        }
        if (trimmed.length() > 200 || trimmed.contains("..")) {
            return null;
        }
        int slashCount = 0;
        for (int i = 0; i < trimmed.length(); i++) {
            char ch = trimmed.charAt(i);
            boolean ok = (ch >= 'a' && ch <= 'z')
                    || (ch >= 'A' && ch <= 'Z')
                    || (ch >= '0' && ch <= '9')
                    || ch == '_'
                    || ch == '.'
                    || ch == '$'
                    || ch == '/';
            if (!ok) {
                return null;
            }
            if (ch == '/') {
                slashCount++;
                if (slashCount > 1) {
                    return null;
                }
            }
        }
        return trimmed;
    }

    static ComponentName resolvePhoneBoxComponent(String pkg, String activity) {
        if (activity == null || activity.length() == 0) {
            return null;
        }
        if (activity.indexOf('/') >= 0) {
            return ComponentName.unflattenFromString(activity);
        }
        if (pkg == null || pkg.length() == 0) {
            return null;
        }
        if (activity.startsWith(".")) {
            return new ComponentName(pkg, pkg + activity);
        }
        if (activity.indexOf('.') < 0) {
            return new ComponentName(pkg, pkg + "." + activity);
        }
        return new ComponentName(pkg, activity);
    }

    private boolean readPhoneBoxEnabled() {
        return getSharedPreferences(PREFS, MODE_PRIVATE)
                .getBoolean(KEY_PHONEBOX_ENABLED, true);
    }

    private boolean persistPhoneBoxEnabled(boolean enabled) {
        getSharedPreferences(PREFS, MODE_PRIVATE)
                .edit()
                .putBoolean(KEY_PHONEBOX_ENABLED, enabled)
                .commit();
        return enabled;
    }

    private String readPhoneBoxPackage() {
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        String stored = sanitizePackageName(prefs.getString(KEY_PHONEBOX_PACKAGE, null));
        if (stored != null && stored.length() > 0) {
            return stored;
        }
        return BuildConfig.DEFAULT_PHONEBOX_PACKAGE;
    }

    private boolean persistPhoneBoxPackage(String rawPkg) {
        String cleaned = sanitizePackageName(rawPkg);
        if (cleaned == null) {
            return false;
        }
        String toStore = cleaned.length() == 0 ? BuildConfig.DEFAULT_PHONEBOX_PACKAGE : cleaned;
        getSharedPreferences(PREFS, MODE_PRIVATE)
                .edit()
                .putString(KEY_PHONEBOX_PACKAGE, toStore)
                .commit();
        return true;
    }

    private String readPhoneBoxActivity() {
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        String stored = sanitizeActivityName(prefs.getString(KEY_PHONEBOX_ACTIVITY, null));
        if (stored != null) {
            return stored;
        }
        return BuildConfig.DEFAULT_PHONEBOX_ACTIVITY;
    }

    private boolean persistPhoneBoxActivity(String rawActivity) {
        String cleaned = sanitizeActivityName(rawActivity);
        if (cleaned == null) {
            return false;
        }
        getSharedPreferences(PREFS, MODE_PRIVATE)
                .edit()
                .putString(KEY_PHONEBOX_ACTIVITY, cleaned)
                .commit();
        return true;
    }

    @SuppressWarnings("deprecation")
    private Intent buildPhoneBoxStandbyIntent() {
        String pkg = readPhoneBoxPackage();
        String activity = readPhoneBoxActivity();
        if (pkg == null || pkg.length() == 0) {
            return null;
        }
        PackageManager pm = getPackageManager();
        if (pm == null) {
            return null;
        }
        if (activity != null && activity.length() > 0) {
            ComponentName cn = resolvePhoneBoxComponent(pkg, activity);
            if (cn != null) {
                Intent explicit = new Intent(Intent.ACTION_MAIN);
                explicit.setComponent(cn);
                explicit.addCategory(Intent.CATEGORY_LAUNCHER);
                if (pm.resolveActivity(explicit, 0) != null) {
                    explicit.addFlags(
                            Intent.FLAG_ACTIVITY_NEW_TASK
                                    | Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED
                                    | Intent.FLAG_ACTIVITY_REORDER_TO_FRONT
                    );
                    return explicit;
                }
                Intent explicitDirect = new Intent();
                explicitDirect.setComponent(cn);
                if (pm.resolveActivity(explicitDirect, 0) != null) {
                    explicitDirect.addFlags(
                            Intent.FLAG_ACTIVITY_NEW_TASK
                                    | Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED
                                    | Intent.FLAG_ACTIVITY_REORDER_TO_FRONT
                    );
                    return explicitDirect;
                }
            }
        }
        Intent launch = pm.getLaunchIntentForPackage(pkg);
        if (launch != null) {
            launch.addFlags(
                    Intent.FLAG_ACTIVITY_NEW_TASK
                            | Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED
                            | Intent.FLAG_ACTIVITY_REORDER_TO_FRONT
            );
            return launch;
        }
        return null;
    }

    public boolean isPhoneBoxInstalled() {
        try {
            return buildPhoneBoxStandbyIntent() != null;
        } catch (Throwable ignored) {
            return false;
        }
    }

    public void cancelPendingAutoStandby() {
        uiHandler.post(() -> {
            if (pendingAutoStandbyTask != null) {
                uiHandler.removeCallbacks(pendingAutoStandbyTask);
                pendingAutoStandbyTask = null;
            }
        });
    }

    /**
     * Automatically return to PhoneBox standby after legacy Activity TTS completes,
     * unless a newer wake/TTS session has superseded this sessionSeq.
     */
    public void scheduleAutoStandbyAfterTts(final int ttsSessionSeq, final long delayMs) {
        uiHandler.post(() -> {
            if (pendingAutoStandbyTask != null) {
                uiHandler.removeCallbacks(pendingAutoStandbyTask);
                pendingAutoStandbyTask = null;
            }
            final long waitMs = Math.max(800L, delayMs);
            pendingAutoStandbyTask = () -> {
                pendingAutoStandbyTask = null;
                if (isFinishing() || WakeSpeechHelper.currentSessionSeq() != ttsSessionSeq) {
                    return;
                }
                Log.i(WakeSpeechHelper.TAG, "auto_standby after TTS session=" + ttsSessionSeq + " -> PhoneBox");
                startPhoneBoxStandby();
            };
            uiHandler.postDelayed(pendingAutoStandbyTask, waitMs);
        });
    }

    /**
     * Legacy overlay standby transition (deprecated in favor of PhoneBox page /phonebox/orb + idleSec).
     * Launch the configured official PhoneBox APK in user-space for standby.
     * Returns true when PhoneBox was launched; returns false (so caller degrades to the
     * built-in card standby) when disabled, uninstalled, or unresolvable.
     * Never sets default HOME, and never modifies app-ops.
     */
    public boolean startPhoneBoxStandby() {
        cancelPendingAutoStandby();
        WakeSpeechHelper.stop(this);
        try {
            Intent hide = new Intent(this, KioskKeepAliveService.class);
            hide.setAction(KioskKeepAliveService.ACTION_HIDE_CONVERSATION_OVERLAY);
            if (android.os.Build.VERSION.SDK_INT >= 26) startForegroundService(hide); else startService(hide);
        } catch (Throwable ignored) {}
        if (!readPhoneBoxEnabled()) {
            inPhoneBoxStandby = false;
            phoneBoxLaunchedAtMs = 0L;
            return false;
        }
        Intent launch = buildPhoneBoxStandbyIntent();
        if (launch == null) {
            inPhoneBoxStandby = false;
            phoneBoxLaunchedAtMs = 0L;
            return false;
        }
        try {
            getApplicationContext().startActivity(launch);
            inPhoneBoxStandby = true;
            phoneBoxLaunchedAtMs = SystemClock.elapsedRealtime();
            return true;
        } catch (Throwable ignored) {
            inPhoneBoxStandby = false;
            phoneBoxLaunchedAtMs = 0L;
            return false;
        }
    }

    private Intent buildReturnToOrbIntent() {
        Intent intent = new Intent(this, MainActivity.class);
        intent.setAction(ACTION_RETURN_TO_ORB);
        intent.putExtra(EXTRA_STAGE, "orb");
        intent.addFlags(
                Intent.FLAG_ACTIVITY_NEW_TASK
                        | Intent.FLAG_ACTIVITY_SINGLE_TOP
                        | Intent.FLAG_ACTIVITY_CLEAR_TOP
                        | Intent.FLAG_ACTIVITY_REORDER_TO_FRONT
        );
        return intent;
    }

    /**
     * Bring 老爱桌面 to foreground and switch to the Aora / monochrome Orb stage.
     * Used on voice wake handoff or when returning from official PhoneBox standby.
     */
    public boolean returnToOrb() {
        return returnToOrbInternal(false);
    }

    private boolean returnToOrbInternal(final boolean fromJs) {
        // Bring ourselves forward only when truly backgrounded and the caller is not
        // already delivering an Activity intent (onNewIntent must call switchToOrbUi).
        // Using !windowFocused here caused an ACTION_RETURN_TO_ORB startActivity storm.
        if (!fromJs && !activityResumed) {
            try {
                getApplicationContext().startActivity(buildReturnToOrbIntent());
            } catch (Throwable ignored) {
                // Best-effort foreground return.
            }
        }
        return switchToOrbUi(fromJs);
    }

    static boolean isOfficialInterceptIntent(Intent intent) {
        if (intent == null) {
            return false;
        }
        if (intent.getBooleanExtra(EXTRA_SKIP_WAKE_SPEECH, false)) {
            return true;
        }
        String mode = intent.getStringExtra(EXTRA_ASR_MODE);
        return mode != null && ASR_MODE_OFFICIAL_INTERCEPT.equalsIgnoreCase(mode.trim());
    }

    /**
     * Switch WebView/UI to the monochrome orb without startActivity.
     * Safe to call from onNewIntent to avoid re-entrancy storms.
     */
    private boolean switchToOrbUi(final boolean fromJs) {
        return switchToOrbUi(fromJs, false, true);
    }

    /**
     * Ensure orb stage is visible for TTS playback WITHOUT resetting captions to "我在"
     * and WITHOUT opening AudioRecord(MIC).
     */
    private void switchToOrbForTts() {
        inPhoneBoxStandby = false;
        phoneBoxLaunchedAtMs = 0L;
        uiHandler.post(() -> {
            setUrlOverlayVisible(false);
            enterImmersiveFullscreen();
            if (webView != null && !mainFrameLoadError) {
                webView.evaluateJavascript(
                        "(function(){if(window.LaoAiStage&&typeof window.LaoAiStage.showOrb==='function'){window.LaoAiStage.showOrb();return 'ok';}return 'fallback';})()",
                        value -> {
                            if (value == null || !value.contains("ok")) {
                                navigateToRoute("/orb?device=1&stage=orb");
                            }
                        }
                );
            } else {
                navigateToRoute("/orb?device=1&stage=orb");
            }
        });
    }

    private boolean switchToOrbUi(final boolean fromJs, final boolean skipWakeSpeech, final boolean clearCaptionsOnSkip) {
        cancelPendingAutoStandby();
        inPhoneBoxStandby = false;
        phoneBoxLaunchedAtMs = 0L;
        if (!fromJs) {
            boolean prewarmOnly = false;
            boolean officialIntercept = skipWakeSpeech;
            boolean skipAudioMute = false;
            try {
                Intent it = getIntent();
                prewarmOnly = it != null && it.getBooleanExtra("prewarm", false);
                skipAudioMute = it != null && it.getBooleanExtra(EXTRA_SKIP_AUDIO_MUTE, false);
                if (prewarmOnly) {
                    it.removeExtra("prewarm");
                    setIntent(it);
                }
                if (!officialIntercept) {
                    officialIntercept = isOfficialInterceptIntent(it);
                }
            } catch (Throwable ignored) {}
            if (!prewarmOnly && !officialIntercept) {
                Log.i(WakeSpeechHelper.TAG, "MainActivity.switchToOrbUi -> WakeSpeechHelper.start");
                WakeSpeechHelper.start(MainActivity.this, webView, uiHandler, extractOrigin(readPersistedServiceUrl()));
            } else if (!prewarmOnly) {
                Log.i(WakeSpeechHelper.TAG, "MainActivity.switchToOrbUi asr_mode=official_intercept -> skip WakeSpeechHelper");
                // Device-local mute BEFORE UI work (Goldloli AudioGate timing),
                // skipped for proactive announcements so official alarms/reminders stay audible.
                if (!skipAudioMute) {
                    LocalAudioGate.get().muteAsync("switchToOrbUi");
                }
                WakeSpeechHelper.stop(MainActivity.this);
                if (clearCaptionsOnSkip) {
                    WakeSpeechHelper.clearCaptionsOnly(webView, uiHandler, "listening", "我在");
                }
                // Path B: keep AudioRecord closed while official Xiaoai captures speech (no mic contention on Round 2).
            } else {
                Log.i(WakeSpeechHelper.TAG, "MainActivity.switchToOrbUi prewarm=true -> skip WakeSpeechHelper");
            }
        }
        uiHandler.post(() -> {
            setUrlOverlayVisible(false);
            enterImmersiveFullscreen();
            if (fromJs) {
                return;
            }
            if (webView != null && !mainFrameLoadError) {
                webView.evaluateJavascript(
                        "(function(){if(window.LaoAiStage&&typeof window.LaoAiStage.returnToOrb==='function'){window.LaoAiStage.returnToOrb(true);return 'ok';}if(window.LaoAiStage&&typeof window.LaoAiStage.showOrb==='function'){window.LaoAiStage.showOrb();return 'ok';}return 'fallback';})()",
                        value -> {
                            if (value == null || !value.contains("ok")) {
                                navigateToRoute("/orb?device=1&stage=orb");
                            }
                        }
                );
            } else {
                navigateToRoute("/orb?device=1&stage=orb");
            }
        });
        return true;
    }

    private void showFallbackCardsInWebView() {
        uiHandler.post(() -> {
            if (webView != null && !mainFrameLoadError) {
                webView.evaluateJavascript(
                        "(function(){if(window.LaoAiStage&&typeof window.LaoAiStage.showCards==='function'){window.LaoAiStage.showCards();return 'ok';}return 'fallback';})()",
                        value -> {
                            if (value == null || !value.contains("ok")) {
                                navigateToRoute("/orb?device=1&stage=cards");
                            }
                        }
                );
            } else {
                navigateToRoute("/orb?device=1&stage=cards");
            }
        });
    }

    private String buildPhoneBoxConfigJson() {
        JSONObject obj = new JSONObject();
        try {
            obj.put("enabled", readPhoneBoxEnabled());
            obj.put("package", readPhoneBoxPackage());
            obj.put("activity", readPhoneBoxActivity());
            obj.put("installed", isPhoneBoxInstalled());
            obj.put("inStandby", inPhoneBoxStandby);
        } catch (Throwable ignored) {
            return "{\"enabled\":true,\"package\":\"net.oxog.phonebox.deskpanel\",\"activity\":\"\",\"installed\":false,\"inStandby\":false}";
        }
        return obj.toString();
    }

    static String withStageQuery(String url, String stage) {
        if (url == null || stage == null || stage.length() == 0) {
            return url;
        }
        String fragment = "";
        int hashIdx = url.indexOf('#');
        if (hashIdx >= 0) {
            fragment = url.substring(hashIdx);
            url = url.substring(0, hashIdx);
        }
        String lower = url.toLowerCase(Locale.US);
        if (!lower.contains("stage=")) {
            url = url + (url.contains("?") ? "&stage=" + stage : "?stage=" + stage);
        }
        return url + fragment;
    }

    static String normalizeServiceUrl(String raw) {
        if (raw == null) {
            return null;
        }
        String trimmed = raw.trim();
        if (trimmed.length() == 0) {
            return null;
        }
        String lower = trimmed.toLowerCase(Locale.US);
        if (lower.startsWith("javascript:") || lower.startsWith("file:") || lower.startsWith("content:")) {
            return null;
        }
        if (!lower.startsWith("http://") && !lower.startsWith("https://")) {
            trimmed = "http://" + trimmed;
            lower = trimmed.toLowerCase(Locale.US);
        }
        int schemeIdx = lower.indexOf("://");
        if (schemeIdx < 0 || trimmed.length() <= schemeIdx + 3) {
            return null;
        }
        return trimmed;
    }

    static String extractOrigin(String url) {
        String normalized = normalizeServiceUrl(url);
        if (normalized == null) {
            normalized = BuildConfig.DEFAULT_UI_URL;
        }
        int scheme = normalized.indexOf("://");
        if (scheme > 0) {
            int pathStart = normalized.indexOf('/', scheme + 3);
            if (pathStart > 0) {
                return normalized.substring(0, pathStart);
            }
            int queryStart = normalized.indexOf('?', scheme + 3);
            if (queryStart > 0) {
                return normalized.substring(0, queryStart);
            }
        }
        return normalized;
    }

    static String withDeviceQuery(String rawUrl) {
        String url = normalizeServiceUrl(rawUrl);
        if (url == null) {
            url = BuildConfig.DEFAULT_UI_URL;
        }
        String fragment = "";
        int hashIdx = url.indexOf('#');
        if (hashIdx >= 0) {
            fragment = url.substring(hashIdx);
            url = url.substring(0, hashIdx);
        }

        int scheme = url.indexOf("://");
        int pathStart = scheme > 0 ? url.indexOf('/', scheme + 3) : -1;
        int queryStart = url.indexOf('?');
        if (pathStart < 0 && queryStart < 0) {
            url = url + "/orb";
        } else if (pathStart == url.length() - 1 && queryStart < 0) {
            url = url + "orb";
        }

        String lower = url.toLowerCase(Locale.US);
        if (!lower.contains("device=") && !lower.contains("kiosk=")) {
            url = url + (url.contains("?") ? "&device=1" : "?device=1");
        }
        return url + fragment;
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

        String defaultUa = settings.getUserAgentString();
        if (defaultUa != null && !defaultUa.contains(KIOSK_UA_TOKEN)) {
            settings.setUserAgentString(defaultUa + " " + KIOSK_UA_TOKEN);
        }

        webView.setBackgroundColor(Color.parseColor("#05070C"));
        webView.addJavascriptInterface(new KioskJsBridge(), "Lx04KioskShell");
        webView.setWebChromeClient(new WebChromeClient());
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageStarted(WebView view, String url, Bitmap favicon) {
                super.onPageStarted(view, url, favicon);
                mainFrameLoadError = false;
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                if (!mainFrameLoadError && errorPanel != null) {
                    errorPanel.setVisibility(View.GONE);
                }
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request != null && request.isForMainFrame()) {
                    mainFrameLoadError = true;
                    showLoadErrorPanel();
                }
            }

            @SuppressWarnings("deprecation")
            @Override
            public void onReceivedError(WebView view, int errorCode, String description, String failingUrl) {
                if (failingUrl == null || failingUrl.equals(view.getUrl())) {
                    mainFrameLoadError = true;
                    showLoadErrorPanel();
                }
            }
        });
    }

    private void showLoadErrorPanel() {
        if (errorUrlText != null) {
            errorUrlText.setText(readPersistedServiceUrl());
        }
        if (errorPanel != null) {
            errorPanel.setVisibility(View.VISIBLE);
        }
    }

    private void setUrlOverlayVisible(boolean visible) {
        if (urlOverlay == null) {
            return;
        }
        urlOverlay.setVisibility(visible ? View.VISIBLE : View.GONE);
        if (!visible) {
            clearUrlFocus();
            enterImmersiveFullscreen();
        }
    }

    private void onCornerButtonTap() {
        if (mainFrameLoadError || (errorPanel != null && errorPanel.getVisibility() == View.VISIBLE)) {
            if (urlInput != null) {
                urlInput.setText(readPersistedServiceUrl());
            }
            setUrlOverlayVisible(true);
            return;
        }

        // Formal configuration moved to PC PhoneBox admin (:8765/settings -> :8875/phonebox/settings);
        // the 4-inch speaker screen no longer hosts configuration entry.
        Toast.makeText(this, "请在电脑 PhoneBox 管理页配置 (:8765 / :8875)", Toast.LENGTH_SHORT).show();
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

    private void applyUrlFromInput(boolean hideOverlayAfter) {
        String raw = urlInput != null && urlInput.getText() != null ? urlInput.getText().toString() : "";
        String normalized = normalizeServiceUrl(raw);
        if (normalized == null) {
            Toast.makeText(this, R.string.url_invalid_toast, Toast.LENGTH_SHORT).show();
            return;
        }
        if (urlInput != null) {
            urlInput.setText(normalized);
        }
        persistServiceUrl(normalized);
        clearUrlFocus();
        if (hideOverlayAfter) {
            setUrlOverlayVisible(false);
        }
        Toast.makeText(this, R.string.url_saved_toast, Toast.LENGTH_SHORT).show();
        loadUrlIntoWebView(withDeviceQuery(normalized));
    }

    private String ensureDeviceFlag(String url) {
        if (url == null || url.length() == 0) {
            return "http://127.0.0.1:8875/orb?device=1";
        }
        if (url.contains("device=") || url.contains("kiosk=")) {
            return url;
        }
        return url.contains("?") ? (url + "&device=1") : (url + "?device=1");
    }

    private void loadUrlIntoWebView(String url) {
        url = ensureDeviceFlag(url);
        if (webView == null || url == null) {
            return;
        }
        mainFrameLoadError = false;
        if (errorPanel != null) {
            errorPanel.setVisibility(View.GONE);
        }
        webView.loadUrl(url);
    }

    private void navigateToRoute(String path) {
        String origin = extractOrigin(readPersistedServiceUrl());
        String target = origin + path;
        loadUrlIntoWebView(withDeviceQuery(target));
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
        WakeSpeechHelper.stop(this);
        uiHandler.removeCallbacksAndMessages(null);
        if (wakeLock != null && wakeLock.isHeld()) {
            wakeLock.release();
        }
        if (webView != null) {
            webView.removeJavascriptInterface("Lx04KioskShell");
            webView.destroy();
        }
        super.onDestroy();
    }

    @Override
    public void onBackPressed() {
        if (urlOverlay != null && urlOverlay.getVisibility() == View.VISIBLE) {
            setUrlOverlayVisible(false);
            return;
        }
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
            return;
        }
        // Keep the shell task warm rather than destroying MainActivity on back press.
        moveTaskToBack(true);
    }

    /**
     * WebView JavaScript bridge allowing Web /settings to read and persist the service URL,
     * display name, and Mode-1 UI preference flags cleanly in Android SharedPreferences.
     * Prefs-only: never executes appops, setprop, or force-stop commands.
     */
    private final class KioskJsBridge {
        @JavascriptInterface
        public boolean isKioskShell() {
            return true;
        }

        @JavascriptInterface
        public String getServiceUrl() {
            return readPersistedServiceUrl();
        }

        @JavascriptInterface
        public String getServiceBaseUrl() {
            return extractOrigin(readPersistedServiceUrl());
        }

        @JavascriptInterface
        public boolean setServiceUrl(final String rawUrl) {
            return setServiceUrl(rawUrl, true);
        }

        @JavascriptInterface
        public boolean setServiceUrl(final String rawUrl, final boolean reloadNow) {
            final String normalized = normalizeServiceUrl(rawUrl);
            if (normalized == null) {
                return false;
            }
            persistServiceUrl(normalized);
            uiHandler.post(() -> {
                if (urlInput != null) {
                    urlInput.setText(normalized);
                }
                if (reloadNow) {
                    setUrlOverlayVisible(false);
                    loadUrlIntoWebView(withDeviceQuery(normalized));
                }
            });
            return true;
        }

        @JavascriptInterface
        public String getDisplayName() {
            return readPersistedDisplayName();
        }

        @JavascriptInterface
        public String setDisplayName(final String rawName) {
            return persistDisplayName(rawName);
        }

        @JavascriptInterface
        public String getWakePrefsJson() {
            return readPersistedWakePrefsJson();
        }

        @JavascriptInterface
        public boolean setWakePrefsJson(final String rawJson) {
            return persistWakePrefsJson(rawJson);
        }

        @JavascriptInterface
        public boolean isPhoneBoxEnabled() {
            return readPhoneBoxEnabled();
        }

        @JavascriptInterface
        public boolean setPhoneBoxEnabled(final boolean enabled) {
            return persistPhoneBoxEnabled(enabled);
        }

        @JavascriptInterface
        public String getPhoneBoxPackage() {
            return readPhoneBoxPackage();
        }

        @JavascriptInterface
        public boolean setPhoneBoxPackage(final String rawPackage) {
            return persistPhoneBoxPackage(rawPackage);
        }

        @JavascriptInterface
        public String getPhoneBoxActivity() {
            return readPhoneBoxActivity();
        }

        @JavascriptInterface
        public boolean setPhoneBoxActivity(final String rawActivity) {
            return persistPhoneBoxActivity(rawActivity);
        }

        @JavascriptInterface
        public boolean setPhoneBoxConfig(final String rawPackage, final String rawActivity, final boolean enabled) {
            boolean pkgOk = persistPhoneBoxPackage(rawPackage);
            boolean actOk = persistPhoneBoxActivity(rawActivity);
            if (!pkgOk || !actOk) {
                return false;
            }
            persistPhoneBoxEnabled(enabled);
            return true;
        }

        @JavascriptInterface
        public String getPhoneBoxConfigJson() {
            return buildPhoneBoxConfigJson();
        }

        @JavascriptInterface
        public boolean isPhoneBoxInstalled() {
            return MainActivity.this.isPhoneBoxInstalled();
        }

        @JavascriptInterface
        public boolean startPhoneBoxStandby() {
            return MainActivity.this.startPhoneBoxStandby();
        }

        @JavascriptInterface
        public boolean returnToOrb() {
            return MainActivity.this.returnToOrbInternal(true);
        }

        @JavascriptInterface
        public void openShellUrlBar() {
            uiHandler.post(() -> {
                if (urlInput != null) {
                    urlInput.setText(readPersistedServiceUrl());
                }
                setUrlOverlayVisible(true);
                if (urlInput != null) {
                    urlInput.requestFocus();
                }
            });
        }
    }
}

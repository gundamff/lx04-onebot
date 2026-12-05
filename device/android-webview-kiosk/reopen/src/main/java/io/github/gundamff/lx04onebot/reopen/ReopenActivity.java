package io.github.gundamff.lx04onebot.reopen;

import android.app.Activity;
import android.content.Intent;
import android.os.Build;
import android.os.Bundle;
import android.widget.Button;
import android.widget.TextView;
import android.widget.Toast;

/**
 * Standalone cross-UID watchdog entry ("老爱桌面·看护") living in the separate :reopen UID.
 *
 * - Normal launcher tap: ensures ReopenWatchdogService is running and immediately opens
 *   io.github.gundamff.lx04onebot/.MainActivity, then finishes cleanly.
 * - Opened with EXTRA_STAY_OPEN=true (e.g. from the watchdog notification) or when the
 *   main APK is missing: displays a compact landscape control panel to inspect status
 *   and pause/resume auto-reopen.
 */
public class ReopenActivity extends Activity {
    public static final String EXTRA_STAY_OPEN = "stay_open";

    private TextView statusText;
    private Button btnToggleAuto;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        ensureWatchdogStarted(null);

        boolean stayOpen = getIntent() != null && getIntent().getBooleanExtra(EXTRA_STAY_OPEN, false);
        if (!stayOpen && ReopenWatchdogService.isMainInstalled(this)) {
            if (ReopenWatchdogService.tryLaunchMainApp(this, "LAUNCHER_TAP")) {
                ensureWatchdogStarted(ReopenWatchdogService.ACTION_USER_OPENED_MAIN);
                finish();
                return;
            }
        }

        setContentView(R.layout.activity_reopen);
        statusText = findViewById(R.id.watchdogStatusText);
        Button btnOpenMain = findViewById(R.id.btnOpenMain);
        btnToggleAuto = findViewById(R.id.btnToggleAuto);
        Button btnClose = findViewById(R.id.btnClose);

        btnOpenMain.setOnClickListener(v -> {
            if (ReopenWatchdogService.tryLaunchMainApp(this, "PANEL_OPEN")) {
                ensureWatchdogStarted(ReopenWatchdogService.ACTION_USER_OPENED_MAIN);
                finish();
            } else {
                Toast.makeText(this, R.string.status_main_missing, Toast.LENGTH_LONG).show();
                refreshStatusUi();
            }
        });

        btnToggleAuto.setOnClickListener(v -> {
            boolean next = !WatchdogPrefs.isAutoReopenEnabled(this);
            WatchdogPrefs.setAutoReopenEnabled(this, next);
            refreshStatusUi();
        });

        btnClose.setOnClickListener(v -> finish());
        refreshStatusUi();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        ensureWatchdogStarted(null);
        boolean stayOpen = intent != null && intent.getBooleanExtra(EXTRA_STAY_OPEN, false);
        if (!stayOpen && ReopenWatchdogService.isMainInstalled(this)) {
            if (ReopenWatchdogService.tryLaunchMainApp(this, "LAUNCHER_TAP")) {
                ensureWatchdogStarted(ReopenWatchdogService.ACTION_USER_OPENED_MAIN);
                finish();
                return;
            }
        }
        refreshStatusUi();
    }

    private void ensureWatchdogStarted(String action) {
        try {
            Intent svc = new Intent(this, ReopenWatchdogService.class);
            if (action != null) {
                svc.setAction(action);
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                startForegroundService(svc);
            } else {
                startService(svc);
            }
        } catch (Exception ignored) {
            // Best-effort start.
        }
    }

    private void refreshStatusUi() {
        if (statusText == null || btnToggleAuto == null) {
            return;
        }
        boolean installed = ReopenWatchdogService.isMainInstalled(this);
        boolean autoOn = WatchdogPrefs.isAutoReopenEnabled(this);
        btnToggleAuto.setText(autoOn ? R.string.btn_toggle_watchdog_on : R.string.btn_toggle_watchdog_off);

        if (!installed) {
            statusText.setText(R.string.status_main_missing);
            return;
        }
        long now = System.currentTimeMillis();
        boolean stopped = ReopenWatchdogService.isMainForceStopped(this);
        long lastHb = WatchdogPrefs.getLastHeartbeatMs(this);
        boolean hbFresh = ReopenWatchdogService.isHeartbeatFresh(this, now);
        boolean focused = WatchdogPrefs.isLastMainFocused(this);

        String stateDesc;
        if (stopped) {
            stateDesc = getString(R.string.status_state_stopped);
        } else if (hbFresh && focused) {
            stateDesc = getString(R.string.status_state_foreground);
        } else if (hbFresh) {
            stateDesc = getString(R.string.status_state_background);
        } else {
            stateDesc = getString(R.string.status_state_installed);
        }

        String hbDesc = lastHb > 0L
                ? getString(R.string.status_seconds_ago, Math.max(0L, now - lastHb) / 1000L)
                : getString(R.string.status_no_heartbeat);

        String summary = getString(
                R.string.status_summary_format,
                stateDesc,
                hbDesc,
                WatchdogPrefs.getRelaunchCount(this),
                WatchdogPrefs.getLastReason(this)
        );
        statusText.setText(summary);
    }
}

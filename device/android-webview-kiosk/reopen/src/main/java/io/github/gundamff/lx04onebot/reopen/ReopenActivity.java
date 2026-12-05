package io.github.gundamff.lx04onebot.reopen;

import android.app.Activity;
import android.content.Intent;
import android.os.Build;
import android.os.Bundle;
import android.widget.Button;
import android.widget.TextView;
import android.widget.Toast;

/**
 * Standalone desktop entry ("打开 LX04-OneBot") living in the separate :reopen UID.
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
        ensureWatchdogStarted();

        boolean stayOpen = getIntent() != null && getIntent().getBooleanExtra(EXTRA_STAY_OPEN, false);
        if (!stayOpen && ReopenWatchdogService.isMainInstalled(this)) {
            if (ReopenWatchdogService.tryLaunchMainApp(this, "LAUNCHER_TAP")) {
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
        ensureWatchdogStarted();
        boolean stayOpen = intent != null && intent.getBooleanExtra(EXTRA_STAY_OPEN, false);
        if (!stayOpen && ReopenWatchdogService.isMainInstalled(this)) {
            if (ReopenWatchdogService.tryLaunchMainApp(this, "LAUNCHER_TAP")) {
                finish();
                return;
            }
        }
        refreshStatusUi();
    }

    private void ensureWatchdogStarted() {
        try {
            Intent svc = new Intent(this, ReopenWatchdogService.class);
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
        boolean stopped = ReopenWatchdogService.isMainForceStopped(this);
        long lastHb = WatchdogPrefs.getLastHeartbeatMs(this);
        String hbDesc = lastHb > 0L
                ? ((Math.max(0L, System.currentTimeMillis() - lastHb) / 1000L) + "s 前")
                : "尚无心跳";
        String summary = "主包状态：" + (stopped ? "已停止 (FLAG_STOPPED)" : "已安装/活跃")
                + " · 最近心跳：" + hbDesc
                + " · 累计拉起：" + WatchdogPrefs.getRelaunchCount(this)
                + " (" + WatchdogPrefs.getLastReason(this) + ")";
        statusText.setText(summary);
    }
}

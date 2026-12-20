package io.github.gundamff.lx04onebot;

import android.app.AlarmManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.graphics.Color;
import android.graphics.PixelFormat;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;
import android.provider.Settings;
import android.util.Log;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;
import android.widget.TextView;

import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

/**
 * Lightweight foreground keep-alive service for 老爱桌面 (io.github.gundamff.lx04onebot).
 *
 * Responsibilities:
 * 1. Keeps an ongoing foreground notification tapping back into MainActivity.
 * 2. stopWithTask=false; task removal keeps the service alive and never relaunches legacy WebView UI.
 * 3. Shows and periodically re-asserts an auxiliary SYSTEM_ALERT_WINDOW return bubble while
 *    MainActivity is backgrounded/unfocused (detecting torn-down or detached WindowManager views
 *    instead of skipping solely because a local View reference is non-null).
 * 4. Emits periodic heartbeats (with focused=true/false) to the separate-UID :reopen watchdog
 *    package (io.github.gundamff.lx04onebot.reopen) so cross-UID re-entry and force-stop recovery
 *    stay in sync.
 *
 * Honest limit: if com.xiaomi.micolauncher force-stops io.github.gundamff.lx04onebot,
 * Android terminates this entire UID (including START_STICKY, overlay, and own alarms).
 * Cross-UID recovery is handled by the companion :reopen APK.
 */
public class KioskKeepAliveService extends Service {
    public static final String ACTION_ACTIVITY_FOREGROUND = "io.github.gundamff.lx04onebot.ACTION_ACTIVITY_FOREGROUND";
    public static final String ACTION_ACTIVITY_BACKGROUND = "io.github.gundamff.lx04onebot.ACTION_ACTIVITY_BACKGROUND";
    public static final String ACTION_HEARTBEAT = "io.github.gundamff.lx04onebot.ACTION_HEARTBEAT";
    public static final String ACTION_RETURN_TO_ORB = MainActivity.ACTION_RETURN_TO_ORB;
    public static final String ACTION_AUDIO_MUTE = LocalAudioGate.ACTION_AUDIO_MUTE;
    public static final String ACTION_AUDIO_RESTORE = LocalAudioGate.ACTION_AUDIO_RESTORE;
    public static final String ACTION_PLAY_TTS = MainActivity.ACTION_PLAY_TTS;
    public static final String ACTION_STOP_TTS = "io.github.gundamff.lx04onebot.ACTION_STOP_TTS";
    public static final String ACTION_START_REALTIME_MIC =
            "io.github.gundamff.lx04onebot.ACTION_START_REALTIME_MIC";
    public static final String ACTION_STOP_REALTIME_MIC =
            "io.github.gundamff.lx04onebot.ACTION_STOP_REALTIME_MIC";
    public static final String ACTION_CONFIGURE_API = "io.github.gundamff.lx04onebot.ACTION_CONFIGURE_API";
    public static final String EXTRA_API_HTTP_PORT = "api_http_port";
    public static final String ACTION_SHOW_CONVERSATION_OVERLAY =
            "io.github.gundamff.lx04onebot.action.SHOW_CONVERSATION_OVERLAY";
    public static final String ACTION_HIDE_CONVERSATION_OVERLAY =
            "io.github.gundamff.lx04onebot.action.HIDE_CONVERSATION_OVERLAY";

    private static final String PREFS = "lx04_kiosk";
    private static final String KEY_URL = "ui_url";
    private static final String KEY_API_HTTP_PORT = "api_http_port";
    private static final String KEY_PHONEBOX_PACKAGE = "phonebox_package";
    private static final String TAG_API = "Lx04SpeakerApi";

    private static final String REOPEN_PACKAGE = "io.github.gundamff.lx04onebot.reopen";
    private static final String REOPEN_RECEIVER = "io.github.gundamff.lx04onebot.reopen.WatchdogReceiver";

    private static final String CHANNEL_ID = "lx04_kiosk_keepalive";
    private static final int NOTIFICATION_ID = 1004;
    private static final long HEARTBEAT_INTERVAL_MS = 15000L;
    private static final long OVERLAY_ASSERT_INTERVAL_MS = 4000L;

    private final Handler handler = new Handler(Looper.getMainLooper());
    private WindowManager windowManager;
    private View overlayBubble;
    private WindowManager.LayoutParams overlayLayoutParams;
    private boolean mainFocused = false;
    private ConversationOverlayHelper conversationOverlay;
    private ProactiveSpeakCoordinator speakCoordinator;
    private SpeakerHttpServer speakerHttpServer;
    private HostAssistClient hostAssistClient;
    private DeviceConfigStore deviceConfigStore;
    private LocalWakeStateMachine localWakeStateMachine;
    private LocalWakeWatcher localWakeWatcher;
    private ExecutorService localVoiceExecutor;
    private ExecutorService localUiExecutor;
    private ScheduledExecutorService localWakeScheduler;
    private ScheduledExecutorService hostWatchScheduler;
    private boolean hostReachabilityKnown = false;
    private boolean hostOnline = false;
    private volatile boolean nativeFallbackActive = false;
    /**
     * Host-offline handoff enabled {@link AivsLoopbackRelay} PASSTHROUGH (persist aivs stays
     * {@code 127.0.0.1} on untrusted_app).
     */
    private volatile boolean aivsRelayPassthroughForNativeFallback = false;
    /** True when persist was cleared or loopback :80 relay is listening — stock native cloud can work. */
    private volatile boolean nativeStockCloudHandoffReady = false;
    private final AivsLoopbackRelay aivsLoopbackRelay = new AivsLoopbackRelay();
    private static final long HOST_WATCH_INITIAL_DELAY_MS = 800L;
    private static final long HOST_WATCH_INTERVAL_MS = 4000L;
    private static final long NATIVE_HANDOFF_MICO_RESTART_SLEEP_MS = 1000L;
    private static final long NATIVE_HANDOFF_POLICY_TIMEOUT_MS = 8000L;

    private final Runnable heartbeatTask = new Runnable() {
        @Override
        public void run() {
            sendHeartbeatToWatchdog();
            handler.postDelayed(this, HEARTBEAT_INTERVAL_MS);
        }
    };

    private final Runnable overlayAssertTask = new Runnable() {
        @Override
        public void run() {
            if (mainFocused) {
                return;
            }
            ensureReopenBubbleVisible();
            handler.postDelayed(this, OVERLAY_ASSERT_INTERVAL_MS);
        }
    };

    private static boolean isViewAttached(View view) {
        if (view == null) {
            return false;
        }
        if (!view.isAttachedToWindow()) {
            return false;
        }
        if (view.getWindowToken() == null || view.getParent() == null) {
            return false;
        }
        return view.getVisibility() == View.VISIBLE;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        DuplexTimelineLogger.init(this);
        LocalAudioGate.get().init(this);
        windowManager = (WindowManager) getSystemService(Context.WINDOW_SERVICE);
        conversationOverlay = new ConversationOverlayHelper(this);
        conversationOverlay.setForegroundCallback(
                () -> new AndroidDeviceBridge().bringPhoneBoxToFrontBestEffort());
        hostAssistClient = new HostAssistClient();
        deviceConfigStore = new DeviceConfigStore(this);
        if (deviceConfigStore.getConfig() != null && deviceConfigStore.getConfig().isRealtimeDoubaoReady()) {
            DoubaoSeeduplexNativeSession.get().prewarmEndpoint(
                    deviceConfigStore.getConfig().realtimeEndpointUrl);
        }
        localVoiceExecutor = Executors.newSingleThreadExecutor(r -> {
            Thread t = new Thread(r, "lx04-local-voice");
            t.setDaemon(true);
            return t;
        });
        localUiExecutor = Executors.newSingleThreadExecutor(r -> {
            Thread t = new Thread(r, "lx04-local-ui");
            t.setDaemon(true);
            return t;
        });
        localWakeScheduler = Executors.newSingleThreadScheduledExecutor(r -> {
            Thread t = new Thread(r, "lx04-local-wake-sched");
            t.setDaemon(true);
            return t;
        });
        initLocalWakeSubsystem();
        promoteToForeground();
        // Capture thread exists before the first wake. Arming it later does not
        // wait on this main looper (XiaoAI defers startForegroundService until ASR ends).
        WakeSpeechHelper.ensureRealtimeMicWorker();
        initAndStartSpeakerHttpServer(false);
        startHostReachabilityMonitor();
        handler.post(heartbeatTask);
    }

    private void initLocalWakeSubsystem() {
        final AndroidDeviceBridge deviceBridge = new AndroidDeviceBridge();
        final LocalWakeStateMachine.Scheduler sched = (delayMs, task) -> {
            ScheduledExecutorService ses = localWakeScheduler;
            if (ses == null || ses.isShutdown()) {
                return () -> {};
            }
            final ScheduledFuture<?> fut = ses.schedule(task, Math.max(0L, delayMs), TimeUnit.MILLISECONDS);
            return () -> fut.cancel(false);
        };
        final LocalWakeStateMachine.Actions actions = new LocalWakeStateMachine.Actions() {
            @Override
            public boolean isDuplexActive() {
                return DoubaoSeeduplexNativeSession.get().isActive();
            }

            @Override
            public boolean isTurnSpeechActive() {
                return WakeSpeechHelper.isActiveSession();
            }

            @Override
            public void startRealtimeDuplexAsync(
                    final SpeakerApiContract.SyncedDeviceConfig cfg,
                    final int epoch,
                    final Runnable onEnded
            ) {
                ExecutorService exec = localVoiceExecutor;
                if (exec == null || exec.isShutdown()) {
                    return;
                }
                exec.execute(() -> {
                    if (nativeFallbackActive) {
                        Log.i(TAG_API, "skip local realtime start: native fallback active");
                        return;
                    }
                    try {
                        long settleMs = deviceConfigStore != null
                                ? deviceConfigStore.resolveEffectiveMinSettleMs(cfg)
                                : DeviceConfigStore.DEFAULT_SETTLE_CONSERVATIVE_MS;
                        String telemetryOrigin = SpeakerApiContract.firstNonEmpty(
                                cfg.hostOrigin,
                                SpeakerApiContract.extractOrigin(readPersistedUiUrl())
                        );
                        Map<String, Object> duplexBody = cfg.toDuplexStartBody(settleMs, telemetryOrigin);
                        boolean started = WakeSpeechHelper.armRealtimeNativeDuplex(
                                KioskKeepAliveService.this,
                                duplexBody,
                                epoch,
                                conversationOverlay,
                                onEnded
                        );
                        if (!started) {
                            DuplexTimelineLogger.log(
                                    KioskKeepAliveService.this,
                                    epoch,
                                    DoubaoSeeduplexNativeSession.get().getCurrentSessionId(),
                                    "local_realtime_start_failed",
                                    "reason=arm_returned_false"
                            );
                            if (localWakeStateMachine != null) {
                                localWakeStateMachine.onLocalRealtimeStartFailed(epoch);
                            }
                        }
                    } catch (Throwable t) {
                        Log.w(TAG_API, "local realtime duplex launch failed: " + t.getClass().getSimpleName());
                        DuplexTimelineLogger.log(
                                KioskKeepAliveService.this,
                                epoch,
                                DoubaoSeeduplexNativeSession.get().getCurrentSessionId(),
                                "local_realtime_start_failed",
                                "errClass=" + t.getClass().getSimpleName()
                        );
                        if (localWakeStateMachine != null) {
                            localWakeStateMachine.onLocalRealtimeStartFailed(epoch);
                        }
                    }
                });
            }

            @Override
            public void stopRealtimeDuplexAsync(final int epoch, final String reason) {
                ExecutorService exec = localVoiceExecutor;
                if (exec == null || exec.isShutdown()) {
                    WakeSpeechHelper.stopRealtimeNativeDuplex(epoch);
                    return;
                }
                exec.execute(() -> WakeSpeechHelper.stopRealtimeNativeDuplex(epoch));
            }

            @Override
            public void prepareTurnVoiceAsync(
                    final SpeakerApiContract.SyncedDeviceConfig cfg,
                    final int epoch
            ) {
                ExecutorService exec = localVoiceExecutor;
                if (exec == null || exec.isShutdown()) {
                    return;
                }
                exec.execute(() -> {
                    if (nativeFallbackActive) {
                        return;
                    }
                    try {
                        if ("official_intercept".equals(cfg.asrMode)) {
                            if ("suppress".equals(cfg.wakeAckMode)) {
                                LocalAudioGate.get().muteAsync("local_wake_suppress");
                            } else if (LocalAudioGate.get().isMuted()) {
                                LocalAudioGate.get().restoreAsync("local_wake_allow_short");
                            }
                        } else {
                            // Path A (audiorecord): start local orb activity to open AudioRecord capture immediately.
                            Intent launch = buildReturnToOrbIntent();
                            launch.putExtra(MainActivity.EXTRA_ASR_MODE, MainActivity.ASR_MODE_AUDIORECORD);
                            launch.putExtra(MainActivity.EXTRA_SKIP_WAKE_SPEECH, false);
                            startActivity(launch);
                        }
                    } catch (Throwable t) {
                        Log.w(TAG_API, "local turn voice prep failed: " + t.getClass().getSimpleName());
                    }
                });
            }

            @Override
            public void triggerTurnWakeAckMute(final int epoch, final String reason) {
                LocalAudioGate.get().muteAsync(reason != null ? reason : "local_post_wake_ack");
            }

            @Override
            public void restoreAudioGateAsync(final String reason) {
                LocalAudioGate.get().restoreAsync(reason != null ? reason : "local_wake_restore");
            }

            @Override
            public void switchUiToWakePageAsync(
                    final SpeakerApiContract.SyncedDeviceConfig cfg,
                    final int epoch,
                    final String mode,
                    final String initialSubtitle
            ) {
                ExecutorService exec = localUiExecutor;
                if (exec == null || exec.isShutdown()) {
                    return;
                }
                exec.execute(() -> {
                    if (nativeFallbackActive) {
                        return;
                    }
                    long t0 = SystemClock.elapsedRealtime();
                    String targetPage = SpeakerApiContract.firstNonEmpty(
                            cfg.phoneboxOrbPage,
                            SpeakerApiContract.DEFAULT_PHONEBOX_ORB_PAGE
                    );
                    DuplexTimelineLogger.log(
                            KioskKeepAliveService.this,
                            epoch,
                            DoubaoSeeduplexNativeSession.get().getCurrentSessionId(),
                            "local_ui_switch_start",
                            "targetPage=" + DuplexTimelineLogger.sanitizeToken(targetPage)
                                    + " uiMode=" + DuplexTimelineLogger.sanitizeToken(cfg.uiMode)
                                    + " mode=" + DuplexTimelineLogger.sanitizeToken(mode)
                    );
                    deviceBridge.wakeScreenBestEffort();
                    boolean preferPhoneBox = !"kiosk_activity".equals(cfg.uiMode)
                            && deviceBridge.isPhoneBoxInstalled();
                    boolean directPbOk = false;
                    boolean hostAssistOk = false;
                    boolean fallbackActivity = false;

                    if (preferPhoneBox) {
                        // Immediately raise PhoneBox on-device (0ms network wait, no opaque blue mask).
                        deviceBridge.bringPhoneBoxToFrontBestEffort();
                        if (hostAssistClient != null && !cfg.phoneboxAgentUrl.isEmpty()) {
                            directPbOk = hostAssistClient.tryDirectPhoneBoxGoto(cfg.phoneboxAgentUrl, targetPage);
                            if (directPbOk) {
                                hostAssistClient.tryDirectPhoneBoxPushOrb(
                                        cfg.phoneboxAgentUrl,
                                        "listening",
                                        initialSubtitle,
                                        true
                                );
                            }
                        }
                        List<String> origins = SpeakerApiContract.resolveHostOriginCandidates(
                                cfg.hostOrigin,
                                readPersistedUiUrl(),
                                ""
                        );
                        if (hostAssistClient != null && !origins.isEmpty()) {
                            HostAssistClient.OrbAssistResult res = hostAssistClient.assistShowOrb(
                                    origins,
                                    new HostAssistClient.OrbAssistRequest(
                                            "listening",
                                            initialSubtitle,
                                            "",
                                            "local_wake",
                                            true,
                                            !directPbOk,
                                            "",
                                            0L,
                                            0L,
                                            "",
                                            "",
                                            0L
                                    )
                            );
                            hostAssistOk = res.ok && (directPbOk || res.phoneboxGotoOk);
                        }
                        if (!directPbOk && !hostAssistOk && !"phonebox_page".equals(cfg.uiMode)) {
                            deviceBridge.showLegacyOrbFallback("listening", initialSubtitle, "", null);
                            fallbackActivity = true;
                        }
                    } else if (!"audiorecord".equals(cfg.asrMode) || !"onebot".equals(mode)) {
                        deviceBridge.showLegacyOrbFallback("listening", initialSubtitle, "", null);
                        fallbackActivity = true;
                    }

                    long costMs = Math.max(0L, SystemClock.elapsedRealtime() - t0);
                    DuplexTimelineLogger.log(
                            KioskKeepAliveService.this,
                            epoch,
                            DoubaoSeeduplexNativeSession.get().getCurrentSessionId(),
                            "local_ui_switch_done",
                            "targetPage=" + DuplexTimelineLogger.sanitizeToken(targetPage)
                                    + " directPbOk=" + directPbOk
                                    + " hostAssistOk=" + hostAssistOk
                                    + " fallbackActivity=" + fallbackActivity
                                    + " costMs=" + costMs
                    );
                });
            }

            @Override
            public void returnUiToStandbyAsync(
                    final SpeakerApiContract.SyncedDeviceConfig cfg,
                    final int epoch,
                    final String reason
            ) {
                ExecutorService exec = localUiExecutor;
                if (exec == null || exec.isShutdown()) {
                    return;
                }
                exec.execute(() -> {
                    if (nativeFallbackActive) {
                        return;
                    }
                    long t0 = SystemClock.elapsedRealtime();
                    String homePage = SpeakerApiContract.firstNonEmpty(
                            cfg.phoneboxHomePage,
                            SpeakerApiContract.DEFAULT_PHONEBOX_HOME_PAGE
                    );
                    boolean directPbOk = false;
                    boolean hostAssistOk = false;
                    if (hostAssistClient != null && !cfg.phoneboxAgentUrl.isEmpty()) {
                        directPbOk = hostAssistClient.tryDirectPhoneBoxGoto(cfg.phoneboxAgentUrl, homePage);
                        hostAssistClient.tryDirectPhoneBoxPushOrb(cfg.phoneboxAgentUrl, "idle", "", false);
                    }
                    List<String> origins = SpeakerApiContract.resolveHostOriginCandidates(
                            cfg.hostOrigin,
                            readPersistedUiUrl(),
                            ""
                    );
                    if (hostAssistClient != null && !origins.isEmpty()) {
                        if (!directPbOk) {
                            hostAssistOk = hostAssistClient.assistHostPhoneBoxGoto(origins, homePage);
                        } else {
                            hostAssistOk = true;
                        }
                        hostAssistClient.assistShowOrb(
                                origins,
                                new HostAssistClient.OrbAssistRequest(
                                        "idle",
                                        "",
                                        "",
                                        "local_wake_end",
                                        false,
                                        false,
                                        "",
                                        0L,
                                        0L,
                                        "",
                                        "",
                                        0L
                                )
                        );
                    }
                    if (deviceBridge.isPhoneBoxInstalled()) {
                        deviceBridge.bringPhoneBoxToFrontBestEffort();
                    }
                    long costMs = Math.max(0L, SystemClock.elapsedRealtime() - t0);
                    DuplexTimelineLogger.log(
                            KioskKeepAliveService.this,
                            epoch,
                            DoubaoSeeduplexNativeSession.get().getCurrentSessionId(),
                            "local_session_end_standby",
                            "reason=" + DuplexTimelineLogger.sanitizeToken(reason)
                                    + " homePage=" + DuplexTimelineLogger.sanitizeToken(homePage)
                                    + " directPbOk=" + directPbOk
                                    + " hostAssistOk=" + hostAssistOk
                                    + " costMs=" + costMs
                    );
                });
            }

            @Override
            public void reassertPhoneBoxOnDemand() {
                if (nativeFallbackActive) {
                    return;
                }
                if (conversationOverlay != null) {
                    conversationOverlay.reassertPhoneBoxOnDemand();
                } else {
                    deviceBridge.bringPhoneBoxToFrontBestEffort();
                }
            }

            @Override
            public void onEpochAllocated(int epoch) {
                if (deviceConfigStore != null) {
                    deviceConfigStore.persistEpochWatermark(epoch);
                }
            }

            @Override
            public void logTimeline(int epoch, String event, String details) {
                DuplexTimelineLogger.log(
                        KioskKeepAliveService.this,
                        epoch,
                        DoubaoSeeduplexNativeSession.get().getCurrentSessionId(),
                        event,
                        details
                );
            }
        };

        localWakeStateMachine = new LocalWakeStateMachine(
                deviceConfigStore.getConfig(),
                deviceConfigStore.getEpochWatermark(),
                actions,
                sched,
                SystemClock::elapsedRealtime,
                LocalWakeStateMachine.DEFAULT_TURN_WAKE_ACK_GRACE_MS
        );
        localWakeWatcher = new LocalWakeWatcher(this, localWakeStateMachine);
    }

    private int readConfiguredHttpPort() {
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        int stored = prefs.getInt(KEY_API_HTTP_PORT, BuildConfig.DEFAULT_API_HTTP_PORT);
        return SpeakerApiContract.sanitizePort(stored);
    }

    private void persistHttpPort(int rawPort) {
        int safe = SpeakerApiContract.sanitizePort(rawPort);
        getSharedPreferences(PREFS, MODE_PRIVATE)
                .edit()
                .putInt(KEY_API_HTTP_PORT, safe)
                .commit();
    }

    private String readPersistedUiUrl() {
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        String stored = prefs.getString(KEY_URL, BuildConfig.DEFAULT_UI_URL);
        return (stored != null && !stored.trim().isEmpty()) ? stored.trim() : BuildConfig.DEFAULT_UI_URL;
    }

    private void maybeUpdatePersistedUiUrl(String candidateUrl, boolean force) {
        if (candidateUrl == null || candidateUrl.trim().isEmpty()) {
            return;
        }
        String origin = SpeakerApiContract.extractOrigin(candidateUrl);
        if (origin.isEmpty()) {
            return;
        }
        SharedPreferences prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        String existing = prefs.getString(KEY_URL, null);
        boolean existingEmptyOrLoopback = existing == null
                || existing.trim().isEmpty()
                || SpeakerApiContract.isLoopbackOrigin(SpeakerApiContract.extractOrigin(existing));
        if (force || existingEmptyOrLoopback || !SpeakerApiContract.isLoopbackOrigin(origin)) {
            prefs.edit().putString(KEY_URL, candidateUrl.trim()).commit();
        }
    }

    private synchronized void initAndStartSpeakerHttpServer(boolean restartIfPortChanged) {
        int targetPort = readConfiguredHttpPort();
        if (speakerHttpServer != null && speakerHttpServer.isRunning()) {
            if (!restartIfPortChanged || speakerHttpServer.getPort() == targetPort) {
                return;
            }
            speakerHttpServer.stop();
            speakerHttpServer = null;
        }
        if (speakCoordinator == null) {
            speakCoordinator = new ProactiveSpeakCoordinator(
                    new AndroidDeviceBridge(),
                    hostAssistClient != null ? hostAssistClient : new HostAssistClient()
            );
        }
        SpeakerHttpServer server = new SpeakerHttpServer(
                "0.0.0.0",
                targetPort,
                speakCoordinator,
                new SpeakerHttpServer.Logger() {
                    @Override public void info(String msg) { Log.i(TAG_API, msg); }
                    @Override public void warn(String msg) { Log.w(TAG_API, msg); }
                },
                new SpeakerHttpServer.MicControl() {
                    @Override
                    public boolean arm(String startUrl, int epoch) {
                        return WakeSpeechHelper.armRealtimeMicUplink(
                                KioskKeepAliveService.this, startUrl, epoch);
                    }

                    @Override
                    public void disarm(int epoch) {
                        WakeSpeechHelper.stopRealtimeMicUplink(epoch);
                    }

                    @Override
                    public void setCallRouteAllowed(boolean allowed, int epoch) {
                        WakeSpeechHelper.setRealtimeCallRouteAllowed(allowed, epoch);
                    }

                    @Override
                    public boolean startNativeDuplex(java.util.Map<String, Object> body, int epoch) {
                        if (localWakeStateMachine != null && epoch > 0) {
                            localWakeStateMachine.bumpEpochAtLeast(epoch);
                        }
                        if (deviceConfigStore != null && epoch > 0) {
                            deviceConfigStore.persistEpochWatermark(epoch);
                        }
                        return WakeSpeechHelper.armRealtimeNativeDuplex(
                                KioskKeepAliveService.this,
                                body,
                                epoch,
                                conversationOverlay
                        );
                    }

                    @Override
                    public void stopNativeDuplex(int epoch) {
                        WakeSpeechHelper.stopRealtimeNativeDuplex(epoch);
                    }
                },
                new SpeakerHttpServer.ConfigControl() {
                    @Override
                    public Map<String, Object> syncConfig(Map<String, Object> body, String clientIp) {
                        SpeakerApiContract.SyncedDeviceConfig prev = deviceConfigStore != null
                                ? deviceConfigStore.getConfig()
                                : SpeakerApiContract.SyncedDeviceConfig.empty();
                        SpeakerApiContract.SyncedDeviceConfig next =
                                SpeakerApiContract.SyncedDeviceConfig.fromSyncJson(body, prev, clientIp);
        if (deviceConfigStore != null) {
            deviceConfigStore.saveSyncConfig(next);
            if (next.isRealtimeDoubaoReady()) {
                DoubaoSeeduplexNativeSession.get().prewarmEndpoint(next.realtimeEndpointUrl);
            }
        }
                        if (localWakeStateMachine != null) {
                            localWakeStateMachine.updateConfig(next);
                        }
                        if (!next.hostOrigin.isEmpty() && !SpeakerApiContract.isLoopbackOrigin(next.hostOrigin)) {
                            maybeUpdatePersistedUiUrl(next.hostOrigin + "/orb", false);
                        }
                        boolean running = localWakeWatcher != null && localWakeWatcher.isRunning();
                        boolean granted = localWakeWatcher != null && localWakeWatcher.isReadLogsGranted();
                        int curEp = localWakeStateMachine != null
                                ? localWakeStateMachine.getCurrentEpoch()
                                : (deviceConfigStore != null ? deviceConfigStore.getEpochWatermark() : 0);
                        DuplexTimelineLogger.log(
                                KioskKeepAliveService.this,
                                curEp,
                                DoubaoSeeduplexNativeSession.get().getCurrentSessionId(),
                                "config_synced",
                                "ver=" + next.configVersion
                                        + " mode=" + DuplexTimelineLogger.sanitizeToken(next.conversationMode)
                                        + " provider=" + DuplexTimelineLogger.sanitizeToken(next.realtimeProvider)
                                        + " localWake=" + next.localWakeEnabled
                                        + " wakePolicy=" + DuplexTimelineLogger.sanitizeToken(next.wakeTriggerPolicy)
                                        + " hasApiKey=" + (!next.realtimeApiKey.isEmpty())
                                        + " promptLen=" + next.realtimeSystemPrompt.length()
                                        + " orbPage=" + DuplexTimelineLogger.sanitizeToken(next.phoneboxOrbPage)
                                        + " hasDirectPb=" + (!next.phoneboxAgentUrl.isEmpty())
                                        + " watcherRunning=" + running
                                        + " readLogsGranted=" + granted
                        );
                        return next.toPublicStatusMap(running, granted, curEp);
                    }

                    @Override
                    public Map<String, Object> getConfigStatus(String clientIp) {
                        SpeakerApiContract.SyncedDeviceConfig cur = deviceConfigStore != null
                                ? deviceConfigStore.getConfig()
                                : SpeakerApiContract.SyncedDeviceConfig.empty();
                        boolean running = localWakeWatcher != null && localWakeWatcher.isRunning();
                        boolean granted = localWakeWatcher != null && localWakeWatcher.isReadLogsGranted();
                        int curEp = localWakeStateMachine != null
                                ? localWakeStateMachine.getCurrentEpoch()
                                : (deviceConfigStore != null ? deviceConfigStore.getEpochWatermark() : 0);
                        return cur.toPublicStatusMap(running, granted, curEp);
                    }
                }
        );
        try {
            server.start();
            speakerHttpServer = server;
        } catch (Throwable t) {
            Log.e(TAG_API, "Failed to start SpeakerHttpServer on port " + targetPort, t);
        }
    }

    private synchronized void stopSpeakerHttpServer() {
        if (speakerHttpServer != null) {
            try {
                speakerHttpServer.stop();
            } catch (Throwable ignored) {
            }
            speakerHttpServer = null;
        }
    }

    private final class AndroidDeviceBridge implements ProactiveSpeakCoordinator.DeviceBridge {
        @Override
        public String getAppName() {
            return getString(R.string.app_name);
        }

        @Override
        public String getPackageName() {
            return KioskKeepAliveService.this.getPackageName();
        }

        @Override
        public String getVersionName() {
            return BuildConfig.VERSION_NAME;
        }

        @Override
        public String getPersistedUiUrl() {
            return readPersistedUiUrl();
        }

        @Override
        public int getHttpPort() {
            SpeakerHttpServer srv = speakerHttpServer;
            return srv != null ? srv.getPort() : readConfiguredHttpPort();
        }

        @Override
        public boolean isPhoneBoxInstalled() {
            try {
                PackageManager pm = getPackageManager();
                if (pm == null) {
                    return false;
                }
                String pkg = getSharedPreferences(PREFS, MODE_PRIVATE)
                        .getString(KEY_PHONEBOX_PACKAGE, BuildConfig.DEFAULT_PHONEBOX_PACKAGE);
                if (pkg == null || pkg.trim().isEmpty()) {
                    pkg = BuildConfig.DEFAULT_PHONEBOX_PACKAGE;
                }
                return pm.getLaunchIntentForPackage(pkg.trim()) != null;
            } catch (Throwable ignored) {
                return false;
            }
        }

        @Override
        public boolean isAudioMuted() {
            return LocalAudioGate.get().isMuted();
        }

        @Override
        public boolean isTtsPlaybackActive() {
            return WakeSpeechHelper.isActiveSession();
        }

        @Override
        public void restoreAudioGate(String reason) {
            LocalAudioGate.get().restore(reason);
        }

        @SuppressWarnings("deprecation")
        @Override
        public void wakeScreenBestEffort() {
            try {
                PowerManager pm = (PowerManager) getSystemService(Context.POWER_SERVICE);
                if (pm != null) {
                    PowerManager.WakeLock wl = pm.newWakeLock(
                            PowerManager.SCREEN_BRIGHT_WAKE_LOCK | PowerManager.ACQUIRE_CAUSES_WAKEUP,
                            "lx04onebot:proactive_wake"
                    );
                    wl.setReferenceCounted(false);
                    wl.acquire(4000L);
                }
            } catch (Throwable ignored) {
                // Best-effort screen wakeup on LX04.
            }
        }

        @Override
        public void bringPhoneBoxToFrontBestEffort() {
            try {
                PackageManager pm = getPackageManager();
                if (pm == null) {
                    return;
                }
                String pkg = getSharedPreferences(PREFS, MODE_PRIVATE)
                        .getString(KEY_PHONEBOX_PACKAGE, BuildConfig.DEFAULT_PHONEBOX_PACKAGE);
                if (pkg == null || pkg.trim().isEmpty()) {
                    pkg = BuildConfig.DEFAULT_PHONEBOX_PACKAGE;
                }
                Intent launch = pm.getLaunchIntentForPackage(pkg.trim());
                if (launch != null) {
                    launch.addFlags(
                            Intent.FLAG_ACTIVITY_NEW_TASK
                                    | Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED
                                    | Intent.FLAG_ACTIVITY_REORDER_TO_FRONT
                    );
                    startActivity(launch);
                }
            } catch (Throwable ignored) {
                // Best-effort foreground PhoneBox activation.
            }
        }

        @Override
        public void showLegacyOrbFallback(String state, String subtitle, String userText, String audioUrl) {
            try {
                Intent launch = buildMainLaunchIntent();
                boolean hasAudio = audioUrl != null && !audioUrl.trim().isEmpty();
                launch.setAction(hasAudio ? MainActivity.ACTION_PLAY_TTS : MainActivity.ACTION_RETURN_TO_ORB);
                launch.putExtra(MainActivity.EXTRA_STAGE, "orb");
                launch.putExtra(MainActivity.EXTRA_ASR_MODE, MainActivity.ASR_MODE_OFFICIAL_INTERCEPT);
                launch.putExtra(MainActivity.EXTRA_SKIP_WAKE_SPEECH, true);
                launch.putExtra(MainActivity.EXTRA_SKIP_AUDIO_MUTE, true);
                if (state != null && !state.isEmpty()) {
                    launch.putExtra(MainActivity.EXTRA_ORB_STATE, state);
                }
                if (subtitle != null) {
                    launch.putExtra(MainActivity.EXTRA_REPLY_TEXT, subtitle);
                }
                if (userText != null) {
                    launch.putExtra(MainActivity.EXTRA_USER_TEXT, userText);
                }
                if (hasAudio) {
                    launch.putExtra(MainActivity.EXTRA_TTS_AUDIO_URL, audioUrl.trim());
                }
                startActivity(launch);
            } catch (Throwable t) {
                Log.w(TAG_API, "showLegacyOrbFallback failed: " + t.getMessage());
            }
        }

        @Override
        public boolean playStreamAlarmTts(String hostOrigin, String audioUrl, final Runnable onFinished) {
            Runnable asyncFinish = null;
            if (onFinished != null) {
                asyncFinish = new Runnable() {
                    @Override
                    public void run() {
                        Thread t = new Thread(onFinished, "lx04-proactive-done");
                        t.setDaemon(true);
                        t.start();
                    }
                };
            }
            return WakeSpeechHelper.playExternalTtsService(
                    KioskKeepAliveService.this,
                    hostOrigin,
                    audioUrl,
                    asyncFinish
            );
        }

        @Override
        public void stopPlayback() {
            WakeSpeechHelper.stop(KioskKeepAliveService.this);
        }

        @Override
        public void logInfo(String message) {
            // Log under WakeSpeechHelper.TAG so device_wake_bridge logcat watcher shares session guards.
            Log.i(WakeSpeechHelper.TAG, message);
        }

        @Override
        public void logWarn(String message) {
            Log.w(WakeSpeechHelper.TAG, message);
        }
    }

    private void promoteToForeground() {
        ensureChannel();
        Intent launch = buildMainLaunchIntent();
        PendingIntent pending = PendingIntent.getActivity(
                this,
                0,
                launch,
                PendingIntent.FLAG_UPDATE_CURRENT | pendingImmutable()
        );
        Notification.Builder builder;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            builder = new Notification.Builder(this, CHANNEL_ID);
        } else {
            builder = new Notification.Builder(this);
        }
        Notification notification = builder
                .setContentTitle(getString(R.string.keepalive_notification_title))
                .setContentText(getString(R.string.keepalive_notification_text))
                .setSmallIcon(R.drawable.ic_lx04_notify)
                .setContentIntent(pending)
                .setOngoing(true)
                .build();
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            int type = ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC;
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                type |= ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE;
            }
            try {
                startForeground(NOTIFICATION_ID, notification, type);
            } catch (Throwable t) {
                Log.w(WakeSpeechHelper.TAG, "startForeground mic type failed, dataSync only: " + t);
                startForeground(NOTIFICATION_ID, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
            }
        } else {
            startForeground(NOTIFICATION_ID, notification);
        }
    }

    private Intent buildMainLaunchIntent() {
        Intent launch = new Intent(this, MainActivity.class);
        launch.addFlags(
                Intent.FLAG_ACTIVITY_NEW_TASK
                        | Intent.FLAG_ACTIVITY_SINGLE_TOP
                        | Intent.FLAG_ACTIVITY_CLEAR_TOP
                        | Intent.FLAG_ACTIVITY_REORDER_TO_FRONT
        );
        return launch;
    }

    private Intent buildReturnToOrbIntent() {
        Intent launch = buildMainLaunchIntent();
        launch.setAction(MainActivity.ACTION_RETURN_TO_ORB);
        launch.putExtra(MainActivity.EXTRA_STAGE, "orb");
        return launch;
    }

    private void ensureChannel() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) {
            return;
        }
        NotificationChannel channel = new NotificationChannel(
                CHANNEL_ID,
                getString(R.string.keepalive_channel_name),
                NotificationManager.IMPORTANCE_LOW
        );
        channel.setDescription(getString(R.string.keepalive_channel_desc));
        NotificationManager nm = getSystemService(NotificationManager.class);
        if (nm != null) {
            nm.createNotificationChannel(channel);
        }
    }

    private static int pendingImmutable() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            return PendingIntent.FLAG_IMMUTABLE;
        }
        return 0;
    }

    /**
     * Mic intents are handled before the speaker HTTP server init. A stuck
     * {@code AudioRecord.stop()} must not run on this main-thread call: official
     * XiaoAI can hold the mic for the whole utterance, and PLAY_TTS is queued
     * behind onStartCommand.
     */
    private void dispatchRealtimeMicCommand(Intent intent, String action) {
        int epoch = intent != null ? intent.getIntExtra("mic_epoch", 0) : 0;
        if (ACTION_STOP_REALTIME_MIC.equals(action)) {
            WakeSpeechHelper.stopRealtimeMicUplink(epoch);
            return;
        }
        String startUrl = intent != null ? intent.getStringExtra(MainActivity.EXTRA_START_URL) : null;
        if (startUrl != null && !startUrl.trim().isEmpty()) {
            maybeUpdatePersistedUiUrl(startUrl, false);
            // Device cannot POST mic frames to the host's loopback. Prefer the
            // persisted LAN origin when the intent still carries 127.0.0.1.
            String intentOrigin = SpeakerApiContract.extractOrigin(startUrl);
            String persisted = readPersistedUiUrl();
            String persistedOrigin = SpeakerApiContract.extractOrigin(persisted);
            if (SpeakerApiContract.isLoopbackOrigin(intentOrigin)
                    && !persistedOrigin.isEmpty()
                    && !SpeakerApiContract.isLoopbackOrigin(persistedOrigin)) {
                Log.i(WakeSpeechHelper.TAG,
                        "realtime_mic ignore loopback start_url=" + startUrl
                                + " use persisted=" + persisted);
                startUrl = persisted;
            }
        } else {
            startUrl = readPersistedUiUrl();
        }
        WakeSpeechHelper.startRealtimeMicUplink(this, startUrl, epoch);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        promoteToForeground();
        NativeXiaoaiHandoff.ensureAivsBackendGuardRunningBestEffort();
        String action = intent != null ? intent.getAction() : null;
        // Log before any lock or HTTP-server work. The capture thread logs
        // "realtime_mic start" as soon as it runs; a blocked AudioRecord.stop
        // stays on that thread. Official recognizer release is the bridge's job
        // before this intent, and the capture loop retries until the mic opens.
        Log.i(WakeSpeechHelper.TAG, "keepalive onStartCommand action=" + action + " startId=" + startId);
        if (action != null && (ACTION_START_REALTIME_MIC.equals(action)
                || ACTION_STOP_REALTIME_MIC.equals(action)
                || ACTION_STOP_TTS.equals(action)
                || ACTION_AUDIO_MUTE.equals(action)
                || ACTION_AUDIO_RESTORE.equals(action)
                || ACTION_SHOW_CONVERSATION_OVERLAY.equals(action)
                || ACTION_HIDE_CONVERSATION_OVERLAY.equals(action)
                || ACTION_RETURN_TO_ORB.equals(action))) {
            int cmdEpoch = intent != null ? intent.getIntExtra("mic_epoch", 0) : 0;
            String shortAct = action.substring(action.lastIndexOf('.') + 1);
            DuplexTimelineLogger.log(
                    this,
                    cmdEpoch,
                    DoubaoSeeduplexNativeSession.get().getCurrentSessionId(),
                    "keepalive_cmd",
                    "action=" + DuplexTimelineLogger.sanitizeToken(shortAct) + " startId=" + startId
            );
        }
        if (ACTION_START_REALTIME_MIC.equals(action) || ACTION_STOP_REALTIME_MIC.equals(action)) {
            dispatchRealtimeMicCommand(intent, action);
            sendHeartbeatToWatchdog();
            return START_STICKY;
        }
        if (ACTION_CONFIGURE_API.equals(action)) {
            if (intent != null && intent.hasExtra(EXTRA_API_HTTP_PORT)) {
                persistHttpPort(intent.getIntExtra(EXTRA_API_HTTP_PORT, BuildConfig.DEFAULT_API_HTTP_PORT));
            }
            if (intent != null) {
                String startUrl = intent.getStringExtra(MainActivity.EXTRA_START_URL);
                if (startUrl != null && !startUrl.trim().isEmpty()) {
                    maybeUpdatePersistedUiUrl(startUrl, true);
                }
            }
            initAndStartSpeakerHttpServer(true);
            sendHeartbeatToWatchdog();
            return START_STICKY;
        }
        initAndStartSpeakerHttpServer(false);
        if (ACTION_AUDIO_MUTE.equals(action)) {
            if (localWakeStateMachine != null) {
                localWakeStateMachine.cancelPendingWakeAckMute("keepalive_mute");
            }
            LocalAudioGate.get().muteAsync("keepalive_mute");
        } else if (ACTION_AUDIO_RESTORE.equals(action)) {
            if (localWakeStateMachine != null) {
                localWakeStateMachine.cancelPendingWakeAckMute("keepalive_restore");
            }
            LocalAudioGate.get().restoreAsync("keepalive_restore");
        } else if (ACTION_PLAY_TTS.equals(action)) {
            if (localWakeStateMachine != null) {
                localWakeStateMachine.cancelPendingWakeAckMute("service_play_tts");
            }
            // PhoneBox Page mode: play TTS directly on STREAM_ALARM inside this foreground service
            // without launching an overlay Activity over PhoneBox.
            // Kick off unmute immediately; WakeSpeechHelper.onPrepared also awaits
            // LocalAudioGate.ensureUnmutedForPlayback() + pre-start settle before player.start().
            LocalAudioGate.get().restoreAsync("service_play_tts_unmute");
            String audioUrl = intent != null ? intent.getStringExtra(MainActivity.EXTRA_TTS_AUDIO_URL) : null;
            String startUrl = intent != null ? intent.getStringExtra(MainActivity.EXTRA_START_URL) : null;
            if (startUrl != null && !startUrl.trim().isEmpty()) {
                maybeUpdatePersistedUiUrl(startUrl, false);
            } else {
                startUrl = readPersistedUiUrl();
            }
            if (audioUrl != null && !audioUrl.trim().isEmpty()) {
                WakeSpeechHelper.playExternalTtsService(this, startUrl, audioUrl.trim());
            }
        } else if (ACTION_STOP_TTS.equals(action)) {
            if (localWakeStateMachine != null) {
                localWakeStateMachine.cancelPendingWakeAckMute("service_stop_tts");
            }
            WakeSpeechHelper.stopPlaybackOnly(this);
        } else if (ACTION_SHOW_CONVERSATION_OVERLAY.equals(action)) {
            stopOverlayAssertLoop();
            hideReopenBubble();
            if (conversationOverlay != null) {
                conversationOverlay.show();
            }
            try {
                startActivity(buildReturnToOrbIntent());
            } catch (Exception ignored) {
            }
        } else if (ACTION_HIDE_CONVERSATION_OVERLAY.equals(action)) {
            if (conversationOverlay != null) {
                conversationOverlay.hide();
            }
            hideReopenBubble();
            stopOverlayAssertLoop();
        } else if (ACTION_RETURN_TO_ORB.equals(action)) {
            LocalAudioGate.get().muteAsync("keepalive_return_to_orb");
            stopOverlayAssertLoop();
            hideReopenBubble();
            if (conversationOverlay != null) {
                conversationOverlay.show();
            }
            try {
                startActivity(buildReturnToOrbIntent());
            } catch (Exception ignored) {
                // Best-effort foreground return on voice wake.
            }
        } else if (ACTION_ACTIVITY_FOREGROUND.equals(action)) {
            mainFocused = true;
            stopOverlayAssertLoop();
            hideReopenBubble();
        } else if (ACTION_ACTIVITY_BACKGROUND.equals(action)) {
            mainFocused = false;
            ensureReopenBubbleVisible();
            startOverlayAssertLoop();
        } else if (!mainFocused) {
            // Service started/restarted (e.g., START_STICKY or boot) without MainActivity focus.
            ensureReopenBubbleVisible();
            startOverlayAssertLoop();
        }
        sendHeartbeatToWatchdog();
        return START_STICKY;
    }

    @Override
    public void onTaskRemoved(Intent rootIntent) {
        super.onTaskRemoved(rootIntent);
        mainFocused = false;
        ensureReopenBubbleVisible();
        startOverlayAssertLoop();
        sendHeartbeatToWatchdog();
    }

    private void startHostReachabilityMonitor() {
        if (hostWatchScheduler != null) {
            return;
        }
        hostWatchScheduler = Executors.newSingleThreadScheduledExecutor(r -> {
            Thread t = new Thread(r, "lx04-host-watch");
            t.setDaemon(true);
            return t;
        });
        hostWatchScheduler.scheduleWithFixedDelay(
                this::probeHostReachability,
                HOST_WATCH_INITIAL_DELAY_MS,
                HOST_WATCH_INTERVAL_MS,
                TimeUnit.MILLISECONDS
        );
    }

    private void probeHostReachability() {
        boolean reachable = false;
        try {
            DeviceConfigStore store = deviceConfigStore;
            SpeakerApiContract.SyncedDeviceConfig cfg = store != null ? store.getConfig() : null;
            String origin = "";
            if (cfg != null) {
                // Liveness is the lx04-onebot host orb API, not merely the PhoneBox agent port.
                origin = SpeakerApiContract.firstNonEmpty(cfg.hostOrigin, cfg.phoneboxAgentUrl);
            }
            if (origin == null || origin.trim().isEmpty()) {
                origin = SpeakerApiContract.extractOrigin(readPersistedUiUrl());
            }
            HostAssistClient client = hostAssistClient;
            reachable = client != null && client.probeHostReachable(origin, 1000);
        } catch (Throwable ignored) {
            reachable = false;
        }
        final boolean result = reachable;
        handler.post(() -> onHostReachability(result));
    }

    private void onHostReachability(boolean reachable) {
        if (reachable) {
            aivsRelayPassthroughForNativeFallback = false;
            try {
                aivsLoopbackRelay.stop();
            } catch (Throwable ignored) {
            }
            boolean firstKnown = !hostReachabilityKnown;
            boolean wasOffline = hostReachabilityKnown && !hostOnline;
            hostReachabilityKnown = true;
            hostOnline = true;
            if (firstKnown || wasOffline || nativeFallbackActive) {
                boolean wasNativeFallback = nativeFallbackActive;
                nativeFallbackActive = false;
                nativeStockCloudHandoffReady = false;
                if (localWakeStateMachine != null) {
                    localWakeStateMachine.exitHostOfflineNativeHandoff("host_online");
                }
                if (localWakeWatcher != null) {
                    localWakeWatcher.start();
                }
                if (wasNativeFallback) {
                    scheduleRestoreRealtimeNativeSuppression("host_online");
                }
                Log.i(TAG_API, "host reachable; local wake resumed and PhoneBox standby requested"
                        + " wasOffline=" + wasOffline
                        + " wasNativeFallback=" + wasNativeFallback);
                try {
                    new AndroidDeviceBridge().bringPhoneBoxToFrontBestEffort();
                } catch (Throwable ignored) {
                }
                DuplexTimelineLogger.log(
                        this,
                        localWakeStateMachine != null ? localWakeStateMachine.getCurrentEpoch() : 0,
                        0L,
                        "host_online_resume",
                        "wasOffline=" + wasOffline
                                + " wasNativeFallback=" + wasNativeFallback
                                + " action=local_wake_start+phonebox_front"
                );
            }
            return;
        }
        hostReachabilityKnown = true;
        hostOnline = false;
        if (!nativeFallbackActive) {
            enterNativeXiaomiFallback("host_unreachable");
        } else {
            reinforceNativeXiaoaiHandoff("host_still_unreachable");
        }
    }

    private void enterNativeXiaomiFallback(String reason) {
        nativeFallbackActive = true;
        try {
            if (localWakeStateMachine != null) {
                localWakeStateMachine.enterHostOfflineNativeHandoff(reason);
                localWakeStateMachine.cancelPendingWakeAckMute("host_offline_native");
            }
        } catch (Throwable ignored) {
        }
        try {
            WakeSpeechHelper.stopRealtimeNativeDuplex(0);
        } catch (Throwable ignored) {
        }
        try {
            WakeSpeechHelper.stopRealtimeMicUplink();
        } catch (Throwable ignored) {
        }
        try {
            WakeSpeechHelper.stopPlaybackOnly(this);
        } catch (Throwable ignored) {
        }
        runNativeXiaoaiHandoffPolicyBlocking("host_offline_native");
        syncHostOfflineWakeWatcherPolicy();
        Log.i(TAG_API, "host unreachable; returning to native Xiaomi Xiaoai launcher");
        DuplexTimelineLogger.log(
                this,
                localWakeStateMachine != null ? localWakeStateMachine.getCurrentEpoch() : 0,
                0L,
                "host_offline_native_fallback",
                "reason=" + DuplexTimelineLogger.sanitizeToken(reason)
                        + " nativeStockCloudReady=" + nativeStockCloudHandoffReady
                        + " localWake=stopped"
                        + " action=launch_mico_launcher+release_playback"
                        + " aivsRelayPassthrough=" + aivsRelayPassthroughForNativeFallback
        );
        launchNativeXiaomiHome();
    }

    private void syncHostOfflineWakeWatcherPolicy() {
        try {
            if (localWakeWatcher == null) {
                return;
            }
            if (nativeFallbackActive) {
                localWakeWatcher.stop();
            }
        } catch (Throwable ignored) {
        }
    }

    private void reinforceNativeXiaoaiHandoff(String reason) {
        releaseNativeXiaoaiPlaybackBestEffort(reason);
        DuplexTimelineLogger.log(
                this,
                localWakeStateMachine != null ? localWakeStateMachine.getCurrentEpoch() : 0,
                0L,
                "host_offline_native_reinforce",
                "reason=" + DuplexTimelineLogger.sanitizeToken(reason)
        );
    }

    /**
     * Clear master_mute / STREAM_MUSIC suppression, undo micolauncher PLAY_AUDIO=ignore when
     * allowed, and expose stock AIVS via {@link AivsLoopbackRelay} while the PC host is down.
     */
    private void releaseNativeXiaoaiPlaybackBestEffort(final String reason) {
        final String r = reason != null ? reason : "native_handoff";
        ExecutorService exec = localVoiceExecutor;
        if (exec != null && !exec.isShutdown()) {
            exec.execute(() -> applyNativeXiaoaiHandoffDevicePolicy(r));
        } else {
            applyNativeXiaoaiHandoffDevicePolicy(r);
        }
    }

    private void runNativeXiaoaiHandoffPolicyBlocking(String reason) {
        ExecutorService exec = localVoiceExecutor;
        if (exec == null || exec.isShutdown()) {
            applyNativeXiaoaiHandoffDevicePolicy(reason);
            return;
        }
        try {
            Future<?> f = exec.submit(() -> applyNativeXiaoaiHandoffDevicePolicy(reason));
            f.get(NATIVE_HANDOFF_POLICY_TIMEOUT_MS, TimeUnit.MILLISECONDS);
        } catch (TimeoutException te) {
            Log.w(TAG_API, "native handoff device policy timed out reason=" + reason);
        } catch (Throwable t) {
            Log.w(TAG_API, "native handoff device policy failed reason=" + reason + " " + t);
        }
    }

    private void scheduleRestoreRealtimeNativeSuppression(String reason) {
        ExecutorService exec = localVoiceExecutor;
        Runnable task = () -> applyRestoreRealtimeAivsLoopback(reason);
        if (exec != null && !exec.isShutdown()) {
            exec.execute(task);
        } else {
            task.run();
        }
    }

    private void applyNativeXiaoaiHandoffDevicePolicy(String reason) {
        try {
            LocalAudioGate.get().restore(reason);
        } catch (Throwable ignored) {
        }
        boolean playAudioOk = false;
        try {
            playAudioOk = NativeXiaoaiHandoff.allowMicolauncherPlayAudioBestEffort(reason);
        } catch (Throwable ignored) {
        }
        boolean guardOwnsAivs = NativeXiaoaiHandoff.isAivsPersistManagedByRootGuard();
        String aivsBefore = NativeXiaoaiHandoff.readPersistAivsIpBestEffort();
        boolean propCleared = false;
        boolean relayPassthrough = false;
        boolean relayBindOk = false;
        String relayBindFailure = "";
        if (guardOwnsAivs) {
            try {
                aivsLoopbackRelay.stop();
            } catch (Throwable ignored) {
            }
            propCleared = aivsBefore.isEmpty();
        } else {
            try {
                propCleared = NativeXiaoaiHandoff.clearAivsLoopbackForStockCloudBestEffort(
                        NATIVE_HANDOFF_MICO_RESTART_SLEEP_MS);
            } catch (Throwable ignored) {
            }
            if (!propCleared
                    && NativeXiaoaiHandoff.shouldClearAivsLoopbackForStockCloud(aivsBefore)) {
                try {
                    aivsLoopbackRelay.stop();
                    String upstream = resolveStockAivsUpstreamForRelay();
                    relayBindOk = aivsLoopbackRelay.startPassthrough(upstream);
                    relayBindFailure = aivsLoopbackRelay.lastBindFailure();
                    relayPassthrough = relayBindOk;
                } catch (Throwable ignored) {
                }
            } else if (propCleared) {
                try {
                    aivsLoopbackRelay.stop();
                } catch (Throwable ignored) {
                }
            }
        }
        aivsRelayPassthroughForNativeFallback = relayPassthrough;
        nativeStockCloudHandoffReady = propCleared || relayPassthrough;
        if (propCleared) {
            DeviceConfigStore store = deviceConfigStore;
            if (store != null) {
                store.invalidateAivsIpCache();
            }
        }
        Log.i(
                TAG_API,
                "native handoff policy reason=" + reason
                        + " aivsGuardManaged=" + guardOwnsAivs
                        + " playAudioCmdOk=" + playAudioOk
                        + " aivsBefore=" + aivsBefore
                        + " aivsPropCleared=" + propCleared
                        + " aivsRelayPassthrough=" + relayPassthrough
                        + " aivsRelayListening=" + aivsLoopbackRelay.isListening()
                        + " aivsRelayBindOk=" + relayBindOk
                        + " aivsRelayBindFailure=" + relayBindFailure
                        + " nativeStockCloudReady=" + nativeStockCloudHandoffReady
                        + " loopbackBindProbeOk=" + AivsLoopbackRelay.probeLoopbackBindOk()
                        + " aivsNow=" + NativeXiaoaiHandoff.readPersistAivsIpBestEffort()
        );
        if (nativeFallbackActive) {
            syncHostOfflineWakeWatcherPolicy();
        }
    }

    private String resolveStockAivsUpstreamForRelay() {
        return NativeXiaoaiHandoff.resolveStockAivsUpstreamHost("");
    }

    private void applyRestoreRealtimeAivsLoopback(String reason) {
        if (NativeXiaoaiHandoff.isAivsPersistManagedByRootGuard()) {
            aivsRelayPassthroughForNativeFallback = false;
            try {
                aivsLoopbackRelay.stop();
            } catch (Throwable ignored) {
            }
            Log.i(TAG_API, "host online: aivs guard sidecar owns persist; skip APK loopback restore");
            DuplexTimelineLogger.log(
                    this,
                    localWakeStateMachine != null ? localWakeStateMachine.getCurrentEpoch() : 0,
                    0L,
                    "host_online_restore_aivs_loopback",
                    "skipped=aivs_root_guard"
            );
            return;
        }
        boolean hadPassthrough = aivsRelayPassthroughForNativeFallback;
        SpeakerApiContract.SyncedDeviceConfig cfg =
                deviceConfigStore != null ? deviceConfigStore.getConfig() : null;
        String mode = cfg != null ? cfg.conversationMode : "";
        if (!NativeXiaoaiHandoff.shouldRestoreRealtimeAivsLoopback(mode, hadPassthrough)) {
            aivsRelayPassthroughForNativeFallback = false;
            if (hadPassthrough) {
                aivsLoopbackRelay.stop();
            }
            return;
        }
        boolean propRestored = false;
        boolean relaySink = false;
        try {
            propRestored = NativeXiaoaiHandoff.restoreRealtimeAivsLoopbackBestEffort(
                    NATIVE_HANDOFF_MICO_RESTART_SLEEP_MS);
        } catch (Throwable ignored) {
        }
        aivsRelayPassthroughForNativeFallback = false;
        if (!propRestored
                && NativeXiaoaiHandoff.AIVS_REALTIME_LOOPBACK.equals(
                        NativeXiaoaiHandoff.readPersistAivsIpBestEffort())) {
            relaySink = aivsLoopbackRelay.startSink();
        } else {
            aivsLoopbackRelay.stop();
        }
        DeviceConfigStore store = deviceConfigStore;
        if (store != null) {
            store.invalidateAivsIpCache();
        }
        Log.i(
                TAG_API,
                "host online: restore realtime aivs loopback reason=" + reason
                        + " propRestored=" + propRestored
                        + " relaySink=" + relaySink
                        + " relayListening=" + aivsLoopbackRelay.isListening()
                        + " mode=" + mode
                        + " aivsNow=" + NativeXiaoaiHandoff.readPersistAivsIpBestEffort()
        );
        DuplexTimelineLogger.log(
                this,
                localWakeStateMachine != null ? localWakeStateMachine.getCurrentEpoch() : 0,
                0L,
                "host_online_restore_aivs_loopback",
                "propRestored=" + propRestored
                        + " relaySink=" + relaySink
                        + " mode=" + DuplexTimelineLogger.sanitizeToken(mode)
        );
    }

    private void launchNativeXiaomiHome() {
        try {
            Intent home = new Intent(Intent.ACTION_MAIN);
            home.addCategory(Intent.CATEGORY_HOME);
            home.setComponent(new ComponentName(
                    "com.xiaomi.micolauncher",
                    "com.xiaomi.micolauncher.Launcher"
            ));
            home.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_RESET_TASK_IF_NEEDED);
            startActivity(home);
        } catch (Throwable t) {
            try {
                Intent fallback = new Intent(Intent.ACTION_MAIN);
                fallback.addCategory(Intent.CATEGORY_HOME);
                fallback.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                startActivity(fallback);
            } catch (Throwable ignored) {
            }
        }
    }

    private void startOverlayAssertLoop() {
        handler.removeCallbacks(overlayAssertTask);
        handler.postDelayed(overlayAssertTask, OVERLAY_ASSERT_INTERVAL_MS);
    }

    private void stopOverlayAssertLoop() {
        handler.removeCallbacks(overlayAssertTask);
    }

    private void ensureReopenBubbleVisible() {
        // BUBBLE_DISABLED_FOR_PHONEBOX: PhoneBox is standby; never show 老爱桌面 pill.
        hideReopenBubble();
    }

    private void hideReopenBubble() {
        View viewToRemove = overlayBubble;
        overlayBubble = null;
        overlayLayoutParams = null;
        if (viewToRemove != null && windowManager != null) {
            try {
                windowManager.removeViewImmediate(viewToRemove);
            } catch (Exception ignored) {
                try {
                    windowManager.removeView(viewToRemove);
                } catch (Exception ignoredAgain) {
                    // View may already be detached.
                }
            }
        }
    }

    private void sendHeartbeatToWatchdog() {
        try {
            Intent hb = new Intent(ACTION_HEARTBEAT);
            hb.setComponent(new ComponentName(REOPEN_PACKAGE, REOPEN_RECEIVER));
            hb.putExtra("ts", System.currentTimeMillis());
            hb.putExtra("focused", mainFocused);
            sendBroadcast(hb);
        } catch (Exception ignored) {
            // Companion :reopen package is optional at runtime.
        }
    }

    private int dpToPx(int dp) {
        return Math.round(TypedValue.applyDimension(
                TypedValue.COMPLEX_UNIT_DIP,
                dp,
                getResources().getDisplayMetrics()
        ));
    }

    @Override
    public void onDestroy() {
        mainFocused = false;
        DuplexTimelineLogger.log(
                this,
                0,
                DoubaoSeeduplexNativeSession.get().getCurrentSessionId(),
                "keepalive_destroy",
                "duplexActive=" + DoubaoSeeduplexNativeSession.get().isActive()
        );
        if (localWakeWatcher != null) {
            localWakeWatcher.stop();
        }
        if (localWakeScheduler != null) {
            localWakeScheduler.shutdownNow();
        }
        if (hostWatchScheduler != null) {
            hostWatchScheduler.shutdownNow();
        }
        if (localVoiceExecutor != null) {
            localVoiceExecutor.shutdownNow();
        }
        if (localUiExecutor != null) {
            localUiExecutor.shutdownNow();
        }
        WakeSpeechHelper.stopRealtimeNativeDuplex(0);
        WakeSpeechHelper.stopRealtimeMicUplink();
        stopSpeakerHttpServer();
        aivsLoopbackRelay.stop();
        sendHeartbeatToWatchdog();
        handler.removeCallbacksAndMessages(null);
        hideReopenBubble();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }
}

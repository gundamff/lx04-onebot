"""Legacy WebView desktop must never surface behind PhoneBox or the system launcher."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
APK_JAVA_DIR = (
    REPO_ROOT
    / "device"
    / "android-webview-kiosk"
    / "app"
    / "src"
    / "main"
    / "java"
    / "io"
    / "github"
    / "gundamff"
    / "lx04onebot"
)


def test_standby_launch_skips_legacy_ui_and_finishes_task() -> None:
    main_src = (APK_JAVA_DIR / "MainActivity.java").read_text(encoding="utf-8")
    assert "MainActivity legacy desktop fallback disabled; launching PhoneBox standby only" in main_src
    assert "finishAndRemoveTask();" in main_src
    assert "showFallbackCardsInWebView" not in main_src
    assert "launchPhoneBoxNow" not in main_src
    assert 'navigateToRoute("/orb?device=1&stage=cards")' not in main_src

    # The early standby branch must run before setContentView so the legacy desktop is never drawn.
    early_idx = main_src.index("MainActivity legacy desktop fallback disabled")
    set_content_idx = main_src.index("setContentView(R.layout.activity_main);")
    assert early_idx < set_content_idx


def test_task_removal_does_not_relaunch_legacy_activity() -> None:
    keepalive_src = (APK_JAVA_DIR / "KioskKeepAliveService.java").read_text(encoding="utf-8")
    start = keepalive_src.index("public void onTaskRemoved")
    end = keepalive_src.index("private void startOverlayAssertLoop", start)
    on_task_removed = keepalive_src[start:end]
    assert "startActivity(buildMainLaunchIntent())" not in on_task_removed
    assert "TASK_REMOVED_REQUEST_CODE" not in on_task_removed


def test_boot_does_not_launch_ui_and_host_watch_returns_to_native_xiaomi() -> None:
    boot_src = (APK_JAVA_DIR / "BootReceiver.java").read_text(encoding="utf-8")
    service_src = (APK_JAVA_DIR / "KioskKeepAliveService.java").read_text(encoding="utf-8")
    host_src = (APK_JAVA_DIR / "HostAssistClient.java").read_text(encoding="utf-8")

    assert "startForegroundService(serviceIntent)" in boot_src
    assert "startActivity" not in boot_src
    assert "MainActivity" not in boot_src

    assert "probeHostReachable(origin, 1000)" in service_src
    assert "startHostReachabilityMonitor();" in service_src
    assert '"com.xiaomi.micolauncher"' in service_src
    assert '"com.xiaomi.micolauncher.Launcher"' in service_src
    assert '"host_offline_native_fallback"' in service_src
    assert '"host_online_resume"' in service_src
    assert "localWakeWatcher.stop();" in service_src
    assert "if (localWakeWatcher != null) {\n                    localWakeWatcher.start();" in service_src

    # The keep-alive onCreate must not start the local wake watcher before the
    # host reachability probe; it starts via onHostReachability when PC is online.
    onCreate = service_src[service_src.index("public void onCreate"):service_src.index("private void initLocalWakeSubsystem")]
    assert "localWakeWatcher.start()" not in onCreate
    assert "startHostReachabilityMonitor();" in onCreate

    assert "boolean probeHostReachable(String baseUrl, int timeoutMs)" in host_src
    assert 'base + "/api/orb"' in host_src
    assert "NativeXiaoaiHandoff.orbProbeBodyLooksValid(body)" in host_src
    assert "code != 200" in host_src

    handoff_src = (APK_JAVA_DIR / "NativeXiaoaiHandoff.java").read_text(encoding="utf-8")
    assert "PLAY_AUDIO" in handoff_src
    assert "allowMicolauncherPlayAudioBestEffort" in handoff_src
    assert "clearAivsLoopbackForStockCloudBestEffort" in handoff_src
    assert "restoreRealtimeAivsLoopbackBestEffort" in handoff_src
    assert "restartMicoLauncherBestEffort" in handoff_src

    assert "firstNonEmpty(cfg.hostOrigin, cfg.phoneboxAgentUrl)" in service_src
    assert "releaseNativeXiaoaiPlaybackBestEffort" in service_src
    assert "reinforceNativeXiaoaiHandoff" in service_src
    assert "aivsRelayPassthroughForNativeFallback" in service_src
    assert "AivsLoopbackRelay" in service_src
    assert "host_online_restore_aivs_loopback" in service_src
    assert "applyRestoreRealtimeAivsLoopback" in service_src
    assert "aivsRelayPassthrough=" in service_src
    assert "nativeStockCloudHandoffReady" in service_src
    assert "continues_for_duplex_fallback" not in service_src
    assert "clearAivsLoopbackViaSuVerified" in handoff_src
    assert "isAivsPersistManagedByRootGuard" in handoff_src
    assert "aivsGuardManaged" in service_src
    assert "skipped=aivs_root_guard" in service_src

    relay_src = (APK_JAVA_DIR / "AivsLoopbackRelay.java").read_text(encoding="utf-8")
    assert "probeLoopbackBindOk" in relay_src
    assert "relayBidirectional" in relay_src or "AivsRelay-c2u" in relay_src
    assert "untrusted_app" in handoff_src or "AivsLoopbackRelay" in handoff_src
    assert "PASSTHROUGH" in relay_src
    assert "SINK" in relay_src
    assert "writePersistAivsIpVerified" in handoff_src
    assert "enterHostOfflineNativeHandoff" in service_src
    assert "exitHostOfflineNativeHandoff" in service_src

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

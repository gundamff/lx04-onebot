"""Device-free checks for older-WebView fallbacks and Android kiosk packaging paths."""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
STATIC = REPO_ROOT / "src" / "lx04_onebot" / "web" / "static"
DEVICE_APP = REPO_ROOT / "device" / "android-webview-kiosk"


def _strip_js_comments_and_strings(source: str) -> str:
    """Remove comments/strings so feature-probe string literals do not false-positive."""
    no_block = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
    no_line = re.sub(r"(^|[^:])//.*?$", r"\1", no_block, flags=re.M)
    no_dq = re.sub(r'"(?:\\.|[^"\\])*"', '""', no_line)
    no_sq = re.sub(r"'(?:\\.|[^'\\])*'", "''", no_dq)
    return no_sq


def test_app_js_avoids_syntax_too_new_for_android81_webview() -> None:
    app_js = (STATIC / "app.js").read_text(encoding="utf-8")
    compat_js = (STATIC / "webview-compat.js").read_text(encoding="utf-8")

    for name, source in (("app.js", app_js), ("webview-compat.js", compat_js)):
        code = _strip_js_comments_and_strings(source)
        assert "?." not in code, f"{name} must not use optional chaining outside string literals"
        assert "??" not in code, f"{name} must not use nullish coalescing outside string literals"
        if name == "app.js":
            assert "replaceAll(" not in code, "app.js must not call replaceAll"

    assert "LX04Compat" in app_js
    assert "usingFallbackOrb" in app_js
    assert "useCssCarousel" in app_js
    assert "useCssCharts" in app_js
    assert "readFileAsText" in app_js
    assert "privateFields" in compat_js
    assert "String.prototype.replaceAll" in compat_js


def test_compat_bootstrap_documents_and_loads_vendors_conditionally() -> None:
    compat = (STATIC / "webview-compat.js").read_text(encoding="utf-8")
    assert "privateFields" in compat
    assert "optionalChaining" in compat
    assert "/static/vendor/aora-bot/aora-bot.js" in compat
    assert "activateFallbackOrb" in compat
    assert "aora-fallback-active" in compat

    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'src="/static/webview-compat.js"' in html
    assert 'href="/static/aora-fallback.css"' in html
    assert 'id="aoraFallbackMain"' in html
    assert 'id="quotaCompareCss"' in html

    css = (STATIC / "app.css").read_text(encoding="utf-8")
    assert "html.no-color-mix" in css
    assert ".mode-card.is-checked" in css
    assert "html.css-carousel" in css
    assert ".css-gauge" in css

    fallback_css = (STATIC / "aora-fallback.css").read_text(encoding="utf-8")
    assert "fallback-orb" in fallback_css
    assert "state-listening" in fallback_css
    assert "@keyframes fallback-breathe" in fallback_css


def test_device_webview_kiosk_manifest_and_package_paths() -> None:
    assert (DEVICE_APP / "README.md").is_file()
    assert (DEVICE_APP / "settings.gradle").is_file()
    assert (DEVICE_APP / "build.gradle").is_file()
    assert (DEVICE_APP / "app" / "build.gradle").is_file()

    manifest = (DEVICE_APP / "app" / "src" / "main" / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert "io.github.gundamff.lx04onebot" in (DEVICE_APP / "app" / "build.gradle").read_text(encoding="utf-8")
    assert "MainActivity" in manifest
    assert "KioskKeepAliveService" in manifest
    assert "NOT verified" in manifest or "尚未" in (DEVICE_APP / "README.md").read_text(encoding="utf-8")
    assert "screenOrientation=\"landscape\"" in manifest

    main_java = (
        DEVICE_APP
        / "app"
        / "src"
        / "main"
        / "java"
        / "io"
        / "github"
        / "gundamff"
        / "lx04onebot"
        / "MainActivity.java"
    ).read_text(encoding="utf-8")
    assert "/orb" in main_java
    assert "/settings" in main_java
    assert "/status" in main_java
    assert "OneBot" in main_java  # documents that it does NOT implement OneBot
    assert "Does NOT implement" in main_java or "不" in (DEVICE_APP / "README.md").read_text(encoding="utf-8")

    # No committed APK binary under device/ (local gitignored build outputs are allowed)
    import subprocess

    git_proc = subprocess.run(
        ["git", "ls-files", "--", "device/*.apk", "device/**/*.apk"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    tracked_apks = [line.strip() for line in git_proc.stdout.splitlines() if line.strip()]
    assert tracked_apks == []

    device_readme = (REPO_ROOT / "device" / "README.md").read_text(encoding="utf-8")
    assert "android-webview-kiosk" in device_readme
    assert "尚未实机验证" in device_readme or "尚未在 LX04 实机验证" in device_readme
    assert "不编造" in device_readme or "绝不可假定" in device_readme


def test_device_kiosk_docs_point_to_lx04_flash_and_stay_unverified() -> None:
    kiosk_readme = (DEVICE_APP / "README.md").read_text(encoding="utf-8")
    assert "io.github.gundamff.lx04onebot" in kiosk_readme
    assert "app-debug.apk" in kiosk_readme
    assert "https://github.com/gundamff/lx04-flash" in kiosk_readme
    assert "04-install-app-and-grant.ps1" in kiosk_readme
    assert "DryRun" in kiosk_readme
    assert "X08E" in kiosk_readme
    assert "尚未" in kiosk_readme or "未验证" in kiosk_readme


def test_roadmap_m2_prep_checked_without_claiming_m1_m2_device_done() -> None:
    roadmap = (REPO_ROOT / "docs" / "roadmap.md").read_text(encoding="utf-8")
    assert "M2 预备" in roadmap
    assert "webview-compat.md" in roadmap
    assert "android-webview-kiosk" in roadmap

    # Real-device M1 / M2 checklist items must remain unchecked.
    m1_block = roadmap.split("## M1：", 1)[1].split("## M2 预备", 1)[0]
    assert re.search(r"^- \[x\]", m1_block, flags=re.M) is None

    m2_block = roadmap.split("## M2：LX04 实机主体应用闭环", 1)[1].split("## M3：", 1)[0]
    assert re.search(r"^- \[x\]", m2_block, flags=re.M) is None


def test_no_root_license_and_third_party_notices_intact() -> None:
    assert not (REPO_ROOT / "LICENSE").exists()
    assert not (REPO_ROOT / "NOTICE").exists()
    assert (REPO_ROOT / "third_party" / "aora-bot" / "LICENSE").is_file()
    assert (REPO_ROOT / "docs" / "webview-compat.md").is_file()

"""Tests for device-local wake startup, config sync, parallel UI/Doubao launch, and multi-device safety.

Covers:
1. Compiled-Java JVM integration tests of the ACTUAL APK pure-Java classes:
   - SpeakerHttpServer (/v1/config/sync, /v1/config) + SyncedDeviceConfig secret safety & persistence
   - LocalWakeParser + LocalWakeStateMachine:
     * Default multi-device safe policy ('arbitration_won'): ignores VPM local wake, launches voice + UI
       strictly in parallel on MDSPPECH WAKEUP_NORMAL (slow UI never delays Doubao start and vice versa).
     * Single-device opt-in ('local_vpm_single_device'): launches on VPM, deduplicates MDSPPECH WAKEUP_NORMAL,
       immediately aborts & returns to standby on WAKEUP_CANCEL or postEventFromNative.msg=5009.
     * Official alarm priority window (stops active duplex, restores audio gate, suppresses wakes for 30s,
       ignores non-ringing deny-list lines like storeAlerts/refreshToken).
     * Turn-based ('onebot') local wake: parallel UI switch + local audio gate prep + ASR_FINAL immediate mute
       + grace mute cancellation on fast TTS reply.
2. Android source invariants (pure-Java boundary, no opaque blue mask, separate voice/UI executors, DUPLEX_TL).
3. Host config ('wake_trigger_policy'), PreviewRuntime.build_device_sync_config + /api/device/sync-config
   (secret-free host_realtime_tl), telemetry auto-attach for local_initiated sessions, and direct-IP stop fallback.
4. Wake bridge: sync_config_to_device, bridge control /v1/sync-config, realtime local delegation,
   parallel bridge fallback (slow show_orb never delays start_realtime_handoff_session), and turn-mode delegation
   keeping PC ASR -> handle_query intact.
"""

from __future__ import annotations

import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.config import (
    AppConfig,
    ConfigError,
    ConversationConfig,
    PhoneBoxConfig,
    PipelineConfig,
    RealtimeVoiceConfig,
    load_config,
    save_config_toml,
    save_local_secrets,
    validate_config,
)
from lx04_onebot.phonebox import DEFAULT_ORB_PAGE_ID
from lx04_onebot.speaker_client import SpeakerApkClient
from lx04_onebot.web import PreviewRuntime, create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
APK_APP_DIR = REPO_ROOT / "device" / "android-webview-kiosk" / "app"
APK_JAVA_DIR = APK_APP_DIR / "src" / "main" / "java" / "io" / "github" / "gundamff" / "lx04onebot"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import device_wake_bridge  # noqa: E402


def _find_jdk_tools() -> tuple[str, str] | None:
    javac = shutil.which("javac")
    java = shutil.which("java")
    if javac and java:
        return javac, java
    for env_key in ("JAVA_HOME", "JDK_HOME"):
        root = os.environ.get(env_key, "").strip()
        if not root:
            continue
        jc = Path(root) / "bin" / ("javac.exe" if os.name == "nt" else "javac")
        jv = Path(root) / "bin" / ("java.exe" if os.name == "nt" else "java")
        if jc.is_file() and jv.is_file():
            return str(jc), str(jv)
    return None


def _compile_apk_pure_java(tmp_path: Path, harness_name: str, harness_code: str) -> tuple[str, Path]:
    jdk = _find_jdk_tools()
    if jdk is None:
        pytest.skip("JDK (javac/java) not available on PATH or JAVA_HOME")
    javac_bin, java_bin = jdk
    classes_dir = tmp_path / f"classes_{harness_name}"
    src_dir = tmp_path / f"src_{harness_name}" / "io" / "github" / "gundamff" / "lx04onebot"
    classes_dir.mkdir(parents=True, exist_ok=True)
    src_dir.mkdir(parents=True, exist_ok=True)
    harness_file = src_dir / f"{harness_name}.java"
    harness_file.write_text(harness_code, encoding="utf-8")

    sources = [
        str(APK_JAVA_DIR / "MiniJson.java"),
        str(APK_JAVA_DIR / "SpeakerApiContract.java"),
        str(APK_JAVA_DIR / "NativeXiaoaiHandoff.java"),
        str(APK_JAVA_DIR / "HostAssistClient.java"),
        str(APK_JAVA_DIR / "ProactiveSpeakCoordinator.java"),
        str(APK_JAVA_DIR / "SpeakerHttpServer.java"),
        str(APK_JAVA_DIR / "LocalWakeParser.java"),
        str(APK_JAVA_DIR / "LocalWakeStateMachine.java"),
        str(harness_file),
    ]
    res = subprocess.run(
        [javac_bin, "-encoding", "UTF-8", "-d", str(classes_dir), *sources],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert res.returncode == 0, f"javac failed:\n{res.stdout}\n{res.stderr}"
    return java_bin, classes_dir


def _http_json(url: str, payload: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"} if data is not None else {},
        method="POST" if data is not None else "GET",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=10) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        return exc.code, json.loads(raw) if raw.strip() else {}


def _cp(stdout: str = "", returncode: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["adb"], returncode=returncode, stdout=stdout, stderr="")


def _reset_bridge() -> None:
    device_wake_bridge.reset_realtime_handoff_state(clear_cached_mode=True)
    device_wake_bridge.set_realtime_mic_uplink_factory(None)
    device_wake_bridge._last_won = 0.0
    device_wake_bridge._last_hangup_at = 0.0
    device_wake_bridge._in_call = False
    device_wake_bridge._device_speech_active = False
    device_wake_bridge._turn_complete = True
    device_wake_bridge._last_text = ""
    device_wake_bridge._last_at = 0.0
    device_wake_bridge._official_alarm_until = 0.0
    device_wake_bridge._set_phonebox_current_page(None)


def _make_runtime(
    tmp_path: Path,
    *,
    mode: str = "realtime_voice",
    provider: str = "doubao_seeduplex",
    handoff: bool = True,
    wake_trigger_policy: str = "arbitration_won",
    api_key: str = "",
    access_key: str = "",
    system_prompt: str = "",
) -> PreviewRuntime:
    cfg = AppConfig(
        conversation=ConversationConfig(mode=mode),
        pipeline=PipelineConfig(wake_trigger_policy=wake_trigger_policy),
        realtime=RealtimeVoiceConfig(
            provider=provider,
            model="doubao-seeduplex-test",
            voice="zh_female_test",
            system_prompt=system_prompt,
            handoff_after_xiaoai_wake=handoff,
        ),
        phonebox=PhoneBoxConfig(
            enabled=True,
            agent_url="http://127.0.0.1:8765",
            orb_page_id="laoai-dsh-pet",
            home_page="1",
            public_base_url="http://192.168.10.20:8875",
        ),
    )
    local_cfg = tmp_path / "config.local.toml"
    secrets_file = tmp_path / "secrets.local.json"
    save_config_toml(cfg, local_cfg)
    if api_key or access_key:
        updates: dict[str, str | None] = {}
        if api_key:
            updates["realtime_api_key"] = api_key
        if access_key:
            updates["doubao_access_key"] = access_key
        save_local_secrets(updates, secrets_file=secrets_file)
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=local_cfg,
        secrets_path=secrets_file,
        plugins_dir=REPO_ROOT / "plugins",
        asr_debug_dir=tmp_path / "asr_debug",
    )
    runtime.config = cfg
    return runtime


# ==================== 1. Live Compiled-Java JVM Tests ====================

_CONFIG_HTTP_HARNESS_JAVA = r"""
package io.github.gundamff.lx04onebot;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.util.Map;

public final class ConfigSyncHttpHarness {
    public static void main(String[] args) throws Exception {
        final SpeakerApiContract.SyncedDeviceConfig[] cfgHolder =
                new SpeakerApiContract.SyncedDeviceConfig[] { SpeakerApiContract.SyncedDeviceConfig.empty() };
        final int[] epochHolder = new int[] { 7 };

        ProactiveSpeakCoordinator.DeviceBridge bridge = new ProactiveSpeakCoordinator.DeviceBridge() {
            @Override public String getAppName() { return "老爱桌面"; }
            @Override public String getPackageName() { return "io.github.gundamff.lx04onebot"; }
            @Override public String getVersionName() { return "1.0.0"; }
            @Override public String getPersistedUiUrl() { return "http://127.0.0.1:8875/phonebox/orb"; }
            @Override public int getHttpPort() { return 0; }
            @Override public boolean isPhoneBoxInstalled() { return true; }
            @Override public boolean isAudioMuted() { return false; }
            @Override public boolean isTtsPlaybackActive() { return false; }
            @Override public void restoreAudioGate(String reason) {}
            @Override public void wakeScreenBestEffort() {}
            @Override public void bringPhoneBoxToFrontBestEffort() {}
            @Override public void showLegacyOrbFallback(String s, String sub, String u, String a) {}
            @Override public boolean playStreamAlarmTts(String o, String a, Runnable done) { return true; }
            @Override public void stopPlayback() {}
            @Override public void logInfo(String message) {}
            @Override public void logWarn(String message) {}
        };

        SpeakerHttpServer.ConfigControl configControl = new SpeakerHttpServer.ConfigControl() {
            @Override
            public Map<String, Object> syncConfig(Map<String, Object> body, String clientRemoteIp) {
                SpeakerApiContract.SyncedDeviceConfig next =
                        SpeakerApiContract.SyncedDeviceConfig.fromSyncJson(body, cfgHolder[0], clientRemoteIp);
                // Verify storage JSON roundtrip preserves every field accurately.
                String stored = next.toStorageJson();
                SpeakerApiContract.SyncedDeviceConfig reloaded =
                        SpeakerApiContract.SyncedDeviceConfig.fromStorageJson(stored);
                cfgHolder[0] = reloaded;
                if (reloaded.wakeEpochFloor > epochHolder[0]) {
                    epochHolder[0] = reloaded.wakeEpochFloor;
                }
                return reloaded.toPublicStatusMap(true, true, epochHolder[0]);
            }

            @Override
            public Map<String, Object> getConfigStatus(String clientRemoteIp) {
                return cfgHolder[0].toPublicStatusMap(true, true, epochHolder[0]);
            }
        };

        ProactiveSpeakCoordinator coordinator = new ProactiveSpeakCoordinator(bridge, new HostAssistClient());
        SpeakerHttpServer server = new SpeakerHttpServer("127.0.0.1", 0, coordinator, null, null, configControl);
        server.start();
        System.out.println("READY " + server.getPort());
        System.out.flush();

        BufferedReader br = new BufferedReader(new InputStreamReader(System.in, "UTF-8"));
        String line;
        while ((line = br.readLine()) != null) {
            if ("QUIT".equals(line.trim())) {
                break;
            }
        }
        server.stop();
    }
}
"""


def test_java_speaker_config_sync_http_and_secret_safety(tmp_path: Path) -> None:
    """Real APK SpeakerHttpServer /v1/config/sync & /v1/config persist config and never leak secrets."""
    java_bin, classes_dir = _compile_apk_pure_java(tmp_path, "ConfigSyncHttpHarness", _CONFIG_HTTP_HARNESS_JAVA)
    proc = subprocess.Popen(
        [java_bin, "-cp", str(classes_dir), "io.github.gundamff.lx04onebot.ConfigSyncHttpHarness"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    assert proc.stdout is not None and proc.stdin is not None
    try:
        ready = proc.stdout.readline().strip()
        assert ready.startswith("READY "), f"unexpected harness startup: {ready}"
        port = int(ready.split()[1])
        client = SpeakerApkClient(f"http://127.0.0.1:{port}", timeout=5.0)

        api_secret = "DOUBAO_SUPER_SECRET_KEY_987654"
        acc_secret = "DOUBAO_ACCESS_SECRET_112233"
        prompt_secret = "PRIVATE_SYSTEM_PROMPT_SENTINEL_XYZ"

        # 1. Initial sync with full Doubao credentials
        res1 = client.sync_config(
            {
                "conversation_mode": "realtime_voice",
                "handoff_after_xiaoai_wake": True,
                "local_wake_enabled": True,
                "wake_trigger_policy": "arbitration_won",
                "host_origin": "http://192.168.1.99:8875",
                "phonebox_agent_url": "http://192.168.1.99:8765",
                "phonebox_orb_page": "laoai-orb",
                "phonebox_home_page": "1",
                "wake_epoch_floor": 12,
                "realtime": {
                    "provider": "doubao_seeduplex",
                    "model": "doubao-m",
                    "voice": "zh_female_vv",
                    "system_prompt": prompt_secret,
                    "api_key": api_secret,
                    "access_key": acc_secret,
                    "min_settle_ms": 350,
                },
            }
        )
        raw1 = json.dumps(res1, ensure_ascii=False)
        assert res1["ok"] is True
        assert res1["synced"] is True
        assert res1["local_wake_active"] is True
        assert res1["realtime_doubao_ready"] is True
        assert res1["has_api_key"] is True
        assert res1["has_access_key"] is True
        assert res1["has_system_prompt"] is True
        assert res1["prompt_len"] == len(prompt_secret)
        assert res1["current_epoch"] == 12
        assert api_secret not in raw1
        assert acc_secret not in raw1
        assert prompt_secret not in raw1

        # 2. Partial update (change wake page to desktop pet) preserves existing Doubao keys
        res2 = client.sync_config(
            {
                "phonebox_orb_page": "laoai-dsh-pet",
                "wake_trigger_policy": "local_vpm_single_device",
                "realtime": {"provider": "doubao_seeduplex"},
            }
        )
        assert res2["phonebox_orb_page"] == "laoai-dsh-pet"
        assert res2["wake_trigger_policy"] == "local_vpm_single_device"
        assert res2["has_api_key"] is True
        assert res2["realtime_doubao_ready"] is True

        # 3. GET /v1/config status is secret-free and matches
        st = client.config_status()
        raw_st = json.dumps(st, ensure_ascii=False)
        assert st["phonebox_orb_page"] == "laoai-dsh-pet"
        assert st["has_api_key"] is True
        assert api_secret not in raw_st
        assert acc_secret not in raw_st
        assert prompt_secret not in raw_st

        # 4. clear_api_key=True clears credentials and marks realtime_doubao_ready=False
        res3 = client.sync_config(
            {
                "realtime": {
                    "provider": "doubao_seeduplex",
                    "clear_api_key": True,
                }
            }
        )
        assert res3["has_api_key"] is False
        assert res3["has_access_key"] is False
        assert res3["realtime_doubao_ready"] is False
    finally:
        try:
            proc.stdin.write("QUIT\n")
            proc.stdin.flush()
        except Exception:
            pass
        proc.wait(timeout=5)


_WAKE_SM_HARNESS_JAVA = r"""
package io.github.gundamff.lx04onebot;

import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;

public final class WakeStateMachineHarness {
    static final class FakeTask implements LocalWakeStateMachine.Cancellable {
        final long dueMs;
        final Runnable task;
        volatile boolean cancelled = false;
        boolean ran = false;

        FakeTask(long dueMs, Runnable task) {
            this.dueMs = dueMs;
            this.task = task;
        }

        @Override
        public void cancel() {
            cancelled = true;
        }
    }

    static final class FakeClockAndScheduler implements LocalWakeStateMachine.Clock, LocalWakeStateMachine.Scheduler {
        final AtomicLong now = new AtomicLong(10_000L);
        final List<FakeTask> tasks = new ArrayList<>();

        @Override
        public long nowMs() {
            return now.get();
        }

        @Override
        public synchronized LocalWakeStateMachine.Cancellable schedule(long delayMs, Runnable task) {
            FakeTask t = new FakeTask(now.get() + Math.max(0L, delayMs), task);
            tasks.add(t);
            return t;
        }

        void advanceTo(long targetMs) {
            now.set(targetMs);
            List<FakeTask> toRun = new ArrayList<>();
            synchronized (this) {
                for (FakeTask t : tasks) {
                    if (!t.cancelled && !t.ran && t.dueMs <= targetMs) {
                        t.ran = true;
                        toRun.add(t);
                    }
                }
            }
            for (FakeTask t : toRun) {
                if (!t.cancelled) {
                    t.task.run();
                }
            }
        }
    }

    static SpeakerApiContract.SyncedDeviceConfig makeRealtimeConfig(String wakePolicy) {
        Map<String, Object> body = new HashMap<>();
        body.put("conversation_mode", "realtime_voice");
        body.put("handoff_after_xiaoai_wake", true);
        body.put("local_wake_enabled", true);
        body.put("wake_trigger_policy", wakePolicy);
        body.put("phonebox_orb_page", "laoai-dsh-pet");
        body.put("phonebox_home_page", "1");
        Map<String, Object> rt = new HashMap<>();
        rt.put("provider", "doubao_seeduplex");
        rt.put("api_key", "TEST_KEY_NOT_LOGGED");
        body.put("realtime", rt);
        return SpeakerApiContract.SyncedDeviceConfig.fromSyncJson(body, null, "");
    }

    static SpeakerApiContract.SyncedDeviceConfig makeTurnConfig(String wakeAckMode) {
        Map<String, Object> body = new HashMap<>();
        body.put("conversation_mode", "onebot");
        body.put("handoff_after_xiaoai_wake", false);
        body.put("local_wake_enabled", true);
        body.put("wake_trigger_policy", SpeakerApiContract.WAKE_POLICY_ARBITRATION_WON);
        body.put("asr_mode", "official_intercept");
        body.put("wake_ack_mode", wakeAckMode);
        body.put("phonebox_orb_page", "laoai-orb");
        body.put("phonebox_home_page", "1");
        return SpeakerApiContract.SyncedDeviceConfig.fromSyncJson(body, null, "");
    }

    static void check(boolean cond, String msg) {
        if (!cond) {
            throw new AssertionError("FAILED: " + msg);
        }
    }

    public static void main(String[] args) throws Exception {
        ExecutorService voicePool = Executors.newSingleThreadExecutor();
        ExecutorService uiPool = Executors.newSingleThreadExecutor();
        try {
            FakeClockAndScheduler clock = new FakeClockAndScheduler();
            final List<String> log = Collections.synchronizedList(new ArrayList<String>());
            final boolean[] duplexActive = new boolean[] { false };
            final boolean[] turnSpeechActive = new boolean[] { false };
            final Runnable[] lastOnEnded = new Runnable[1];
            final CountDownLatch[] uiBlocker = new CountDownLatch[1];
            final CountDownLatch[] voiceStarted = new CountDownLatch[1];
            final CountDownLatch[] uiStarted = new CountDownLatch[1];
            final AtomicLong voiceStartWallNs = new AtomicLong(0L);
            final AtomicLong uiFinishWallNs = new AtomicLong(0L);

            LocalWakeStateMachine.Actions actions = new LocalWakeStateMachine.Actions() {
                @Override public boolean isDuplexActive() { return duplexActive[0]; }
                @Override public boolean isTurnSpeechActive() { return turnSpeechActive[0]; }

                @Override
                public void startRealtimeDuplexAsync(
                        SpeakerApiContract.SyncedDeviceConfig cfg,
                        int epoch,
                        Runnable onEnded
                ) {
                    duplexActive[0] = true;
                    lastOnEnded[0] = onEnded;
                    voicePool.execute(() -> {
                        voiceStartWallNs.set(System.nanoTime());
                        log.add("voice_rt_start:" + epoch);
                        if (voiceStarted[0] != null) voiceStarted[0].countDown();
                    });
                }

                @Override
                public void stopRealtimeDuplexAsync(int epoch, String reason) {
                    duplexActive[0] = false;
                    log.add("voice_rt_stop:" + epoch + ":" + reason);
                }

                @Override
                public void prepareTurnVoiceAsync(SpeakerApiContract.SyncedDeviceConfig cfg, int epoch) {
                    voicePool.execute(() -> log.add("turn_prep:" + epoch + ":" + cfg.wakeAckMode));
                }

                @Override
                public void triggerTurnWakeAckMute(int epoch, String reason) {
                    log.add("gate_mute:" + epoch + ":" + reason);
                }

                @Override
                public void restoreAudioGateAsync(String reason) {
                    log.add("gate_restore:" + reason);
                }

                @Override
                public void switchUiToWakePageAsync(
                        SpeakerApiContract.SyncedDeviceConfig cfg,
                        int epoch,
                        String mode,
                        String initialSubtitle
                ) {
                    uiPool.execute(() -> {
                        log.add("ui_wake_start:" + epoch + ":" + mode);
                        if (uiStarted[0] != null) uiStarted[0].countDown();
                        CountDownLatch b = uiBlocker[0];
                        if (b != null) {
                            try { b.await(2, TimeUnit.SECONDS); } catch (InterruptedException ignored) {}
                        }
                        uiFinishWallNs.set(System.nanoTime());
                        log.add("ui_wake_done:" + epoch);
                    });
                }

                @Override
                public void returnUiToStandbyAsync(
                        SpeakerApiContract.SyncedDeviceConfig cfg,
                        int epoch,
                        String reason
                ) {
                    log.add("ui_standby:" + epoch + ":" + reason);
                }

                @Override
                public void reassertPhoneBoxOnDemand() {
                    log.add("phonebox_reassert");
                }

                @Override
                public void onEpochAllocated(int epoch) {
                    log.add("epoch_alloc:" + epoch);
                }

                @Override
                public void logTimeline(int epoch, String event, String detail) {
                    log.add("tl:" + epoch + ":" + event);
                }
            };

            LocalWakeStateMachine sm = new LocalWakeStateMachine(
                    makeRealtimeConfig(SpeakerApiContract.WAKE_POLICY_ARBITRATION_WON),
                    10,
                    actions,
                    clock,
                    clock,
                    1500L
            );

            // --- Case 1: Multi-device safe default (arbitration_won) ---
            // Local VPM MUST NOT trigger under arbitration_won!
            String rVpm = sm.onLogcatLine("12-14 17:57:57.870  1000  1001 I VpmService: from(0)=VPM WAKEUP_NORMAL", clock.nowMs());
            check("vpm_recorded".equals(rVpm), "arbitration_won must only record VPM, got=" + rVpm);
            check(!log.contains("voice_rt_start:11"), "arbitration_won must NOT launch voice on VPM");

            // MDSPPECH WAKEUP_NORMAL MUST launch Voice & UI strictly in parallel!
            uiBlocker[0] = new CountDownLatch(1);
            voiceStarted[0] = new CountDownLatch(1);
            uiStarted[0] = new CountDownLatch(1);
            sm.onLogcatLine("12-14 17:57:58.378  1000  1001 I MICO.wake: from(1)=MDSPPECH WAKEUP_NORMAL", clock.nowMs());
            check(voiceStarted[0].await(1, TimeUnit.SECONDS), "voice must start even while UI is blocked!");
            check(uiStarted[0].await(1, TimeUnit.SECONDS), "UI must start in parallel!");
            check(uiFinishWallNs.get() == 0L, "UI should still be blocked while voice already started!");
            uiBlocker[0].countDown();
            Thread.sleep(50);
            check(voiceStartWallNs.get() < uiFinishWallNs.get(), "Voice started before blocked UI finished");

            // Secondary wake while active is ignored (single-flight)
            clock.advanceTo(clock.nowMs() + 5000L);
            sm.onLogcatLine("12-14 17:58:03.378  1000  1001 I MICO.wake: from(1)=MDSPPECH WAKEUP_NORMAL", clock.nowMs());
            check(log.contains("tl:11:local_wake_ignored"), "secondary wake while active must be ignored");
            check(sm.getCurrentEpoch() == 11, "epoch must not advance on secondary wake");

            // Ending session returns UI to standby
            duplexActive[0] = false;
            lastOnEnded[0].run();
            check(log.contains("ui_standby:11:local_duplex_ended"), "session end must return UI to standby, log=" + log);

            // --- Case 2: Single-device fast wake (local_vpm_single_device) + WAKEUP_CANCEL abort ---
            log.clear();
            uiBlocker[0] = null;
            sm.updateConfig(makeRealtimeConfig(SpeakerApiContract.WAKE_POLICY_LOCAL_VPM_SINGLE_DEVICE));
            clock.advanceTo(clock.nowMs() + 5000L);
            voiceStarted[0] = new CountDownLatch(1);
            uiStarted[0] = new CountDownLatch(1);
            sm.onLogcatLine("12-14 18:00:00.100  1000  1001 I VpmService: from(0)=VPM WAKEUP_NORMAL", clock.nowMs());
            check(voiceStarted[0].await(1, TimeUnit.SECONDS), "VPM single-device must start voice immediately");
            check(uiStarted[0].await(1, TimeUnit.SECONDS), "VPM single-device must start UI immediately");
            check(sm.getCurrentEpoch() == 12, "epoch should be 12");

            // Confirming MDSPPECH WAKEUP_NORMAL 300ms later is deduplicated (does NOT relaunch!)
            clock.advanceTo(clock.nowMs() + 300L);
            String rConfirm = sm.onLogcatLine("12-14 18:00:00.400  1000  1001 I MICO.wake: from(1)=MDSPPECH WAKEUP_NORMAL", clock.nowMs());
            check("arb_confirmed_after_vpm".equals(rConfirm), "confirming MDSPPECH must deduplicate VPM wake, got=" + rConfirm);
            check(sm.getCurrentEpoch() == 12, "epoch must remain 12 on confirming MDSPPECH");
            duplexActive[0] = false;
            lastOnEnded[0].run();

            // Now test losing arbitration: VPM starts -> MDSPPECH WAKEUP_CANCEL aborts immediately!
            log.clear();
            clock.advanceTo(clock.nowMs() + 5000L);
            voiceStarted[0] = new CountDownLatch(1);
            sm.onLogcatLine("12-14 18:00:05.100  1000  1001 I VpmService: from(0)=VPM WAKEUP_NORMAL", clock.nowMs());
            check(voiceStarted[0].await(1, TimeUnit.SECONDS), "VPM started epoch 13");
            clock.advanceTo(clock.nowMs() + 200L);
            sm.onLogcatLine("12-14 18:00:05.300  1000  1001 I MICO.wake: from(1)=MDSPPECH WAKEUP_CANCEL", clock.nowMs());
            check(log.contains("voice_rt_stop:13:arbitration_cancelled"), "WAKEUP_CANCEL must stop VPM duplex, log=" + log);
            check(log.contains("ui_standby:13:arbitration_cancelled"), "WAKEUP_CANCEL must return UI to standby, log=" + log);

            // Also test postEventFromNative.msg=5009 cancel!
            log.clear();
            clock.advanceTo(clock.nowMs() + 5000L);
            voiceStarted[0] = new CountDownLatch(1);
            sm.onLogcatLine("12-14 18:00:10.100  1000  1001 I VpmService: from(0)=VPM WAKEUP_NORMAL", clock.nowMs());
            check(voiceStarted[0].await(1, TimeUnit.SECONDS), "VPM started epoch 14");
            clock.advanceTo(clock.nowMs() + 150L);
            sm.onLogcatLine("12-14 18:00:10.250  1000  1001 I mdspeech: postEventFromNative.msg=5009", clock.nowMs());
            check(log.contains("voice_rt_stop:14:arbitration_cancelled"), "msg=5009 must stop VPM duplex, log=" + log);

            // --- Case 3: Official alarm protection & deny-list ---
            log.clear();
            sm.updateConfig(makeRealtimeConfig(SpeakerApiContract.WAKE_POLICY_ARBITRATION_WON));
            clock.advanceTo(clock.nowMs() + 5000L);
            // Non-ringing storeAlerts must NOT trigger alarm!
            sm.onLogcatLine("12-14 18:01:00.000  1000  1001 I MICO.alarm: storeAlerts com.xiaomi.Alerts$StoreAlerts", clock.nowMs());
            check(!sm.isOfficialAlarmActive(clock.nowMs()), "storeAlerts must not trigger alarm window");

            voiceStarted[0] = new CountDownLatch(1);
            sm.onLogcatLine("12-14 18:01:00.500  1000  1001 I MICO.wake: from(1)=MDSPPECH WAKEUP_NORMAL", clock.nowMs());
            check(voiceStarted[0].await(1, TimeUnit.SECONDS), "epoch 15 started");

            // Real official alarm fires -> stops active duplex, restores audio gate, suppresses wakes for 30s
            sm.onLogcatLine("12-14 18:01:02.000  1000  1001 I ActivityManager: START u0 {cmp=com.xiaomi.micolauncher/.module.alarm.AlarmBoomActivity}", clock.nowMs());
            check(sm.isOfficialAlarmActive(clock.nowMs()), "AlarmBoomActivity must activate alarm window");
            check(log.contains("voice_rt_stop:0:official_alarm"), "alarm must stop active duplex, log=" + log);
            check(log.contains("gate_restore:local_official_alarm"), "alarm must restore audio gate, log=" + log);

            int epDuringAlarm = sm.getCurrentEpoch();
            clock.advanceTo(clock.nowMs() + 5000L);
            sm.onLogcatLine("12-14 18:01:07.000  1000  1001 I MICO.wake: from(1)=MDSPPECH WAKEUP_NORMAL", clock.nowMs());
            check(sm.getCurrentEpoch() == epDuringAlarm, "wake during 30s alarm window must be ignored");

            // --- Case 4: Turn-based (onebot) local wake + grace mute cancellation & ASR_FINAL mute ---
            log.clear();
            sm.updateConfig(makeTurnConfig("allow_short"));
            clock.advanceTo(clock.nowMs() + 31_000L); // past 30s alarm window
            uiStarted[0] = new CountDownLatch(1);
            sm.onLogcatLine("12-14 18:02:00.000  1000  1001 I MICO.wake: from(1)=MDSPPECH WAKEUP_NORMAL", clock.nowMs());
            check(uiStarted[0].await(1, TimeUnit.SECONDS), "turn mode must launch UI");
            Thread.sleep(50);
            check(log.contains("turn_prep:16:allow_short"), "turn mode must run local audio prep, log=" + log);
            // Fast TTS reply cancels pending grace mute
            sm.cancelPendingWakeAckMute("service_play_tts");
            clock.advanceTo(clock.nowMs() + 2000L);
            check(!log.contains("gate_mute:16:local_post_wake_ack"), "cancelled grace mute must not fire");

            // Next turn wake: ASR_FINAL triggers immediate local gate mute
            log.clear();
            clock.advanceTo(clock.nowMs() + 5000L);
            uiStarted[0] = new CountDownLatch(1);
            sm.onLogcatLine("12-14 18:02:10.000  1000  1001 I MICO.wake: from(1)=MDSPPECH WAKEUP_NORMAL", clock.nowMs());
            check(uiStarted[0].await(1, TimeUnit.SECONDS), "turn mode epoch 17 UI launched");
            sm.onLogcatLine("12-14 18:02:11.000  1000  1001 D MICO.speech: MSG_ASR_FINAL_RESULT: 今天天气怎么样", clock.nowMs());
            check(log.contains("gate_mute:17:local_asr_final"), "ASR_FINAL must trigger immediate local gate mute, log=" + log);

            // --- Case: PC host offline handoff must ignore further logcat wake lines ---
            sm.enterHostOfflineNativeHandoff("test_host_offline");
            String rNative = sm.onLogcatLine(
                    "12-14 18:03:00.000  1000  1001 I MICO.wake: from(1)=MDSPPECH WAKEUP_NORMAL",
                    clock.nowMs()
            );
            check("native_handoff_ignored".equals(rNative), "host offline handoff must ignore wake logcat, got=" + rNative);
            sm.exitHostOfflineNativeHandoff("test_host_online");

            sm.updateConfig(makeRealtimeConfig(SpeakerApiContract.WAKE_POLICY_ARBITRATION_WON));
            clock.advanceTo(clock.nowMs() + 5000L);
            sm.enterHostOfflineNativeHandoff("test_host_offline_no_stock");
            sm.setHostOfflineNativeStockCloudExpected(false);
            voiceStarted[0] = new CountDownLatch(1);
            String rDuplex = sm.onLogcatLine(
                    "12-14 18:03:10.000  1000  1001 I MICO.wake: from(1)=MDSPPECH WAKEUP_NORMAL",
                    clock.nowMs() + 10_000L
            );
            check(!"native_handoff_ignored".equals(rDuplex), "duplex fallback must not ignore wake, got=" + rDuplex);
            check(voiceStarted[0].await(2, TimeUnit.SECONDS), "duplex fallback must start realtime voice");
            sm.exitHostOfflineNativeHandoff("test_host_online_duplex");

            System.out.println("ALL_JAVA_WAKE_SM_CHECKS_OK");
        } finally {
            voicePool.shutdownNow();
            uiPool.shutdownNow();
        }
    }
}
"""


def test_java_local_wake_state_machine_parallel_realtime_and_multidevice_safety(tmp_path: Path) -> None:
    """Compile and run real APK LocalWakeParser + LocalWakeStateMachine on desktop JVM."""
    java_bin, classes_dir = _compile_apk_pure_java(tmp_path, "WakeStateMachineHarness", _WAKE_SM_HARNESS_JAVA)
    res = subprocess.run(
        [java_bin, "-cp", str(classes_dir), "io.github.gundamff.lx04onebot.WakeStateMachineHarness"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
    )
    assert res.returncode == 0, f"JVM harness failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert "ALL_JAVA_WAKE_SM_CHECKS_OK" in res.stdout


def test_android_source_invariants_for_local_wake_and_no_opaque_overlay() -> None:
    """Verify pure-Java boundaries, non-opaque realtime UI, allowBackup=false, and parallel executors."""
    for fname in (
        "MiniJson.java",
        "SpeakerApiContract.java",
        "HostAssistClient.java",
        "ProactiveSpeakCoordinator.java",
        "SpeakerHttpServer.java",
        "LocalWakeParser.java",
        "LocalWakeStateMachine.java",
    ):
        src = (APK_JAVA_DIR / fname).read_text(encoding="utf-8")
        assert "import android." not in src, f"{fname} must remain pure Java for desktop JVM testing"

    overlay_src = (APK_JAVA_DIR / "ConversationOverlayHelper.java").read_text(encoding="utf-8")
    assert "0xFF141720" not in overlay_src
    assert "PixelFormat.OPAQUE" not in overlay_src

    manifest_src = (APK_APP_DIR / "src" / "main" / "AndroidManifest.xml").read_text(encoding="utf-8")
    assert 'android:allowBackup="false"' in manifest_src

    svc_src = (APK_JAVA_DIR / "KioskKeepAliveService.java").read_text(encoding="utf-8")
    assert "localVoiceExecutor" in svc_src
    assert "localUiExecutor" in svc_src
    for event_name in (
        "config_synced",
        "local_wake_detected",
        "local_realtime_launch",
        "local_ui_switch_start",
        "local_official_alarm_detected",
        "local_session_end_standby",
        "local_wake_cancelled_by_arbitration",
    ):
        assert event_name in svc_src or event_name in (APK_JAVA_DIR / "LocalWakeStateMachine.java").read_text(
            encoding="utf-8"
        )


# ==================== 2. Python Config, Runtime & Server Tests ====================


def test_config_wake_trigger_policy_validation_and_toml_roundtrip(tmp_path: Path) -> None:
    cfg = AppConfig()
    assert cfg.pipeline.wake_trigger_policy == "arbitration_won"
    validate_config(cfg)

    cfg_fast = replace(cfg, pipeline=replace(cfg.pipeline, wake_trigger_policy="local_vpm_single_device"))
    validate_config(cfg_fast)
    toml_path = tmp_path / "cfg.toml"
    save_config_toml(cfg_fast, toml_path)
    loaded = load_config(toml_path)
    assert loaded.pipeline.wake_trigger_policy == "local_vpm_single_device"

    bad = replace(cfg, pipeline=replace(cfg.pipeline, wake_trigger_policy="invalid_policy"))
    with pytest.raises(ConfigError):
        validate_config(bad)


def test_runtime_build_device_sync_config_and_http_endpoint_secret_safety(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    api_secret = "SECRET_SYNC_DOUBAO_KEY_42"
    acc_secret = "SECRET_SYNC_ACCESS_KEY_99"
    prompt_secret = "SECRET_SYSTEM_PROMPT_CONTENT_ABC"
    rt = _make_runtime(
        tmp_path,
        mode="realtime_voice",
        provider="doubao_seeduplex",
        handoff=True,
        wake_trigger_policy="arbitration_won",
        api_key=api_secret,
        access_key=acc_secret,
        system_prompt=prompt_secret,
    )
    server = create_web_server(rt, host="127.0.0.1", port=0)
    _, port = server.server_address
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        code, body = _http_json(
            f"http://127.0.0.1:{port}/api/device/sync-config",
            {
                "service_origin": "http://192.168.10.20:8875",
                "phonebox_agent_url": "http://127.0.0.1:8765",
                "asr_mode": "official_intercept",
                "ui_mode": "phonebox_page",
                "wake_ack_mode": "allow_short",
                "min_settle_ms": 350,
                "wake_epoch_floor": 18,
            },
        )
        assert code == 200
        assert body["conversation_mode"] == "realtime_voice"
        assert body["handoff_after_xiaoai_wake"] is True
        assert body["local_wake_enabled"] is True
        assert body["wake_trigger_policy"] == "arbitration_won"
        assert body["host_origin"] == "http://192.168.10.20:8875"
        # PhoneBox-compatible routes are proxied via lx04 host :8875 (forwards to local :8765).
        assert body["phonebox_agent_url"] == "http://192.168.10.20:8875"
        assert body["phonebox_orb_page"] == "laoai-dsh-pet"
        assert body["wake_epoch_floor"] == 18
        assert body["realtime"]["provider"] == "doubao_seeduplex"
        assert body["realtime"]["api_key"] == api_secret
        assert body["realtime"]["access_key"] == acc_secret
        assert body["realtime"]["system_prompt"] == prompt_secret
        assert body["realtime"]["min_settle_ms"] == 350

        # Host diagnostic logs must emit device_config_payload_built and NEVER leak secrets!
        captured = capsys.readouterr().out
        all_logs = captured + "\n" + "\n".join(str(x) for x in rt.get_logs())
        assert "device_config_payload_built" in all_logs
        assert api_secret not in all_logs
        assert acc_secret not in all_logs
        assert prompt_secret not in all_logs
    finally:
        server.shutdown()
        server.server_close()
        rt.close()


def test_runtime_telemetry_auto_attaches_local_initiated_session_and_remembers_speaker_ip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rt = _make_runtime(
        tmp_path,
        mode="realtime_voice",
        provider="doubao_seeduplex",
        handoff=True,
        api_key="DUMMY_KEY",
    )
    try:
        # 1. Without local_initiated=True, telemetry when no session exists is still dropped.
        r_drop = rt.ingest_device_native_telemetry(
            {"mic_epoch": 5, "orb_state": "listening", "mic_frames_sent": 1},
            client_ip="192.168.10.55",
        )
        assert r_drop["ok"] is False
        assert r_drop["error"] == "no_active_session"

        # 2. With local_initiated=True, host auto-attaches a telemetry-only device_native session!
        r_attach = rt.ingest_device_native_telemetry(
            {
                "mic_epoch": 6,
                "local_initiated": True,
                "orb_state": "listening",
                "running": True,
                "ready": True,
                "mic_frames_sent": 2,
                "mic_bytes_sent": 1280,
            },
            client_ip="::ffff:192.168.10.55",
        )
        assert r_attach["ok"] is True
        st = rt.realtime_host_status()
        assert st["running"] is True
        assert st["playback_sink"] == "device_native"
        assert rt._last_speaker_client_ip == "192.168.10.55"

        # 3. User Stop button stops speaker duplex via remembered LAN IP when bridge is unavailable!
        stopped_targets: list[str] = []

        class _FakeSpeakerClient:
            def __init__(self, base_url: str, timeout: float = 2.0) -> None:
                self.base_url = base_url

            def stop_realtime_duplex(self, *, mic_epoch: int = 0) -> dict[str, Any]:
                stopped_targets.append(f"{self.base_url}:{mic_epoch}")
                return {"ok": True}

            def stop(self) -> dict[str, Any]:
                return {"ok": True}

        monkeypatch.setattr("lx04_onebot.web.runtime.SpeakerApkClient", _FakeSpeakerClient)
        monkeypatch.setattr(
            "lx04_onebot.wake_bridge_control.request_wake_bridge_stop_turn",
            lambda _reason: False,
        )
        stop_res = rt.stop_active_turn(reason="ui_stop", push_phonebox=False, stop_speaker=True)
        assert stop_res["ok"] is True
        assert stop_res["device_duplex_stopped"] is True
        assert stopped_targets == ["http://192.168.10.55:8876:0"]
    finally:
        rt.close()


# ==================== 3. Wake Bridge Sync, Delegation & Parallel Fallback Tests ====================


def test_bridge_sync_config_to_device_and_control_server_route(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _reset_bridge()
    api_secret = "BRIDGE_SYNC_SECRET_KEY_777"
    rt = _make_runtime(
        tmp_path,
        mode="realtime_voice",
        provider="doubao_seeduplex",
        handoff=True,
        api_key=api_secret,
        system_prompt="BRIDGE_PROMPT_SECRET_888",
    )
    host_server = create_web_server(rt, host="127.0.0.1", port=0)
    _, host_port = host_server.server_address
    host_base = f"http://127.0.0.1:{host_port}"
    threading.Thread(target=host_server.serve_forever, daemon=True).start()

    received_syncs: list[dict[str, Any]] = []

    class _FakeSpeakerHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:  # noqa: N802
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n).decode("utf-8"))
            received_syncs.append(body)
            resp = json.dumps(
                {
                    "ok": True,
                    "synced": True,
                    "conversation_mode": body["conversation_mode"],
                    "local_wake_active": True,
                    "read_logs_granted": True,
                    "realtime_doubao_ready": True,
                    "provider": body["realtime"]["provider"],
                    "wake_trigger_policy": body["wake_trigger_policy"],
                    "has_api_key": bool(body["realtime"].get("api_key")),
                    "prompt_len": len(body["realtime"].get("system_prompt") or ""),
                    "phonebox_orb_page": body["phonebox_orb_page"],
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    spk_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeSpeakerHandler)
    _, spk_port = spk_server.server_address
    threading.Thread(target=spk_server.serve_forever, daemon=True).start()

    monkeypatch.setattr(device_wake_bridge, "_ensure_device_mic_http_forward", lambda: spk_port)
    monkeypatch.setattr(device_wake_bridge, "_compute_realtime_min_settle_ms", lambda use_adb=True: 350)
    monkeypatch.setattr(device_wake_bridge, "_device_reachable_service_origin", lambda _base: "http://192.168.10.20:8875")

    try:
        ok = device_wake_bridge.sync_config_to_device(api_base=host_base, use_adb=True, reason="unit_test")
        assert ok is True
        assert len(received_syncs) == 1
        assert received_syncs[0]["realtime"]["api_key"] == api_secret
        assert device_wake_bridge._device_local_wake_synced is True
        assert device_wake_bridge._device_local_wake_active is True
        assert device_wake_bridge._device_local_wake_doubao_ready is True

        captured = capsys.readouterr().out
        assert "event=device_config_sync" in captured
        assert api_secret not in captured
        assert "BRIDGE_PROMPT_SECRET_888" not in captured
    finally:
        spk_server.shutdown()
        spk_server.server_close()
        host_server.shutdown()
        host_server.server_close()
        rt.close()
        _reset_bridge()


def test_bridge_realtime_delegates_to_speaker_local_start_and_cleans_on_session_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When speaker local wake already started Doubao + UI, bridge delegates without duplicate handoff."""
    _reset_bridge()
    with device_wake_bridge._lock:
        device_wake_bridge._runtime_conversation_mode = device_wake_bridge.REALTIME_CONVERSATION_MODE
        device_wake_bridge._runtime_realtime_handoff = True
        device_wake_bridge._device_local_wake_synced = True
        device_wake_bridge._device_local_wake_active = True
        device_wake_bridge._device_local_wake_mode = device_wake_bridge.REALTIME_CONVERSATION_MODE
        device_wake_bridge._device_local_wake_doubao_ready = True
        device_wake_bridge._device_local_wake_policy = "arbitration_won"

    show_orb_calls: list[dict[str, Any]] = []
    start_session_calls: list[dict[str, Any]] = []
    monkeypatch.setattr(device_wake_bridge, "SERIAL", "TEST-LOCAL-RT")
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: _cp())
    monkeypatch.setattr(device_wake_bridge, "show_orb", lambda **kw: show_orb_calls.append(kw) or {})
    monkeypatch.setattr(
        device_wake_bridge,
        "start_realtime_handoff_session",
        lambda **kw: start_session_calls.append(kw) or {"running": True},
    )
    monkeypatch.setattr(device_wake_bridge, "_suppress_competing_playback", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_schedule_realtime_native_resuppress", lambda **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_restore_official_record_audio", lambda *_a, **_kw: None)

    try:
        # 1. Speaker emits local_wake_detected + local_realtime_launch right on MDSPPECH
        res1 = device_wake_bridge.process_logcat_line(
            "12-14 18:10:00.100  2000  2001 I Lx04DoubaoNative: DUPLEX_TL epoch=21 sid=0 event=local_wake_detected monoMs=1000 wall=2026-12-14T18:10:00.100 mode=realtime_voice trigger=arbitration_won",
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=device_wake_bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            dispatch_async=False,
        )
        assert res1 == "device_duplex_tl"

        # 2. Bridge sees MDSPPECH WAKEUP_NORMAL -> delegates cleanly!
        accepted = device_wake_bridge.on_arbitration_won(
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        )
        assert accepted is True
        assert show_orb_calls == []
        assert start_session_calls == []
        assert device_wake_bridge.is_realtime_session_active() is True
        assert device_wake_bridge._device_local_duplex_owned is True
        assert device_wake_bridge._realtime_session_epoch == 21

        # 3. Speaker emits local_session_end_standby -> bridge clears local duplex state
        res2 = device_wake_bridge.process_logcat_line(
            "12-14 18:10:45.100  2000  2001 I Lx04DoubaoNative: DUPLEX_TL epoch=21 sid=1 event=local_session_end_standby monoMs=46000 wall=2026-12-14T18:10:45.100 reason=local_duplex_ended",
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=device_wake_bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            dispatch_async=False,
        )
        assert res2 == "device_duplex_tl"
        assert device_wake_bridge.is_realtime_session_active() is False
        assert device_wake_bridge._device_local_duplex_owned is False
    finally:
        _reset_bridge()


def test_bridge_realtime_fallback_runs_show_orb_and_start_session_strictly_in_parallel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In bridge-driven fallback, a slow show_orb() MUST NOT delay start_realtime_handoff_session()."""
    _reset_bridge()
    with device_wake_bridge._lock:
        device_wake_bridge._runtime_conversation_mode = device_wake_bridge.REALTIME_CONVERSATION_MODE
        device_wake_bridge._runtime_realtime_handoff = True
        device_wake_bridge._device_local_wake_synced = False

    monkeypatch.setattr(device_wake_bridge, "SERIAL", "TEST-PARALLEL-FALLBACK")
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: _cp())
    monkeypatch.setattr(device_wake_bridge, "_suppress_competing_playback", lambda: None)
    monkeypatch.setattr(device_wake_bridge, "_schedule_realtime_native_resuppress", lambda **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_device_reachable_service_origin", lambda *_: "")

    ui_entered = threading.Event()
    voice_started_at = [0.0]
    ui_finished_at = [0.0]

    def _slow_show_orb(**_kw: Any) -> dict[str, Any]:
        ui_entered.set()
        time.sleep(0.35)
        ui_finished_at[0] = time.monotonic()
        return {"conversation_mode": "realtime_voice", "realtime_handoff_after_xiaoai_wake": True}

    def _fast_start_session(**_kw: Any) -> dict[str, Any]:
        voice_started_at[0] = time.monotonic()
        return {"running": True}

    monkeypatch.setattr(device_wake_bridge, "show_orb", _slow_show_orb)
    monkeypatch.setattr(device_wake_bridge, "start_realtime_handoff_session", _fast_start_session)

    try:
        ok = device_wake_bridge.on_arbitration_won(
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        )
        assert ok is True
        assert ui_entered.is_set()
        assert voice_started_at[0] > 0.0
        assert ui_finished_at[0] > 0.0
        # Voice handoff MUST have started WELL BEFORE the 350ms slow show_orb() finished!
        assert (ui_finished_at[0] - voice_started_at[0]) >= 0.15
    finally:
        _reset_bridge()


def test_bridge_turn_mode_delegates_wake_ui_to_speaker_while_keeping_pc_asr_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In Path B turn mode, speaker handles wake+UI switch while PC bridge still routes official ASR -> handle_query."""
    _reset_bridge()
    with device_wake_bridge._lock:
        device_wake_bridge._runtime_conversation_mode = "onebot"
        device_wake_bridge._runtime_realtime_handoff = False
        device_wake_bridge._device_local_wake_synced = True
        device_wake_bridge._device_local_wake_active = True
        device_wake_bridge._device_local_wake_mode = "onebot"

    show_orb_calls: list[dict[str, Any]] = []
    handled_queries: list[str] = []
    monkeypatch.setattr(device_wake_bridge, "SERIAL", "TEST-LOCAL-TURN")
    monkeypatch.setattr(device_wake_bridge, "adb", lambda *args: _cp())
    monkeypatch.setattr(device_wake_bridge, "show_orb", lambda **kw: show_orb_calls.append(kw) or {})
    monkeypatch.setattr(device_wake_bridge, "set_orb", lambda *a, **kw: {})
    monkeypatch.setattr(device_wake_bridge, "_schedule_wake_ack_mute", lambda *a, **kw: None)
    monkeypatch.setattr(device_wake_bridge, "_schedule_no_asr_hangup", lambda *a, **kw: None)
    monkeypatch.setattr(
        device_wake_bridge,
        "handle_query",
        lambda text, **kw: handled_queries.append(text) or {"handled": True, "reply_text": "晴天"},
    )

    try:
        # 1. Speaker emits local_wake_detected for turn mode
        device_wake_bridge.process_logcat_line(
            "12-14 18:15:00.100  2000  2001 I Lx04DoubaoNative: DUPLEX_TL epoch=30 sid=0 event=local_wake_detected monoMs=1000 wall=2026-12-14T18:15:00.100 mode=onebot trigger=arbitration_won",
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=device_wake_bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            dispatch_async=False,
        )

        # 2. Bridge sees MDSPPECH -> delegates UI switch (no duplicate show_orb!)
        ok = device_wake_bridge.on_arbitration_won(
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
        )
        assert ok is True
        assert show_orb_calls == []

        # 3. Official ASR final arrives -> PC bridge still executes handle_query -> OneBot/Agent!
        res = device_wake_bridge.process_logcat_line(
            "12-14 18:15:02.200  1000  1001 D MICO.speech: MSG_ASR_FINAL_RESULT: 明天气温多少度",
            asr_mode=device_wake_bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            mute_hold_mode=device_wake_bridge.MUTE_HOLD_UNTIL_OUR_TTS,
            ui_mode=device_wake_bridge.UI_MODE_PHONEBOX_PAGE,
            api_base="http://127.0.0.1:8875",
            use_adb=True,
            dispatch_async=False,
        )
        assert res == "asr_dispatched"
        assert handled_queries == ["明天气温多少度"]
    finally:
        _reset_bridge()

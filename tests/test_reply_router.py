"""Unit & integration tests for the optional Jev pre-reply pacing router ([reply_router]).

Strictly offline: uses injected HTTP transport & synthetic fake keys in tmp_path.
Never reads real user secrets or issues real network requests.
"""

from __future__ import annotations

import json
import logging
import socket
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.config import (
    AppConfig,
    ConfigError,
    EarlyFeedbackConfig,
    ReplyRouterConfig,
    dump_config_toml,
    load_config,
    save_config_toml,
    validate_config,
)
from lx04_onebot.reply_router import (
    DEFAULT_JEV_ENDPOINT,
    ROUTE_FAST_REPLY,
    ROUTE_FILLER_THEN_DEEP,
    ROUTE_SILENT_THINK,
    JevReplyRouter,
    build_jev_route_payload,
    parse_jev_route_response,
    resolve_reply_router_api_key,
)
from lx04_onebot.web import PreviewRuntime, create_web_server

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO_ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import device_wake_bridge as bridge  # noqa: E402


def _make_runtime(
    tmp_path: Path,
    *,
    router_cfg: ReplyRouterConfig | None = None,
    early_cfg: EarlyFeedbackConfig | None = None,
) -> PreviewRuntime:
    rt = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
        asr_debug_dir=tmp_path / "asr_debug",
    )
    cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
    rt.config = replace(
        cfg,
        conversation=replace(cfg.conversation, mode="onebot"),
        onebot=replace(cfg.onebot, mode="mock"),
        tts=replace(
            cfg.tts,
            output_dir=str(tmp_path / "audio_cache"),
            play_audio=False,
            provider="wav_fallback",
        ),
        early_feedback=early_cfg or replace(cfg.early_feedback, enabled=True, speak_filler=True, min_expected_wait_ms=40),
        reply_router=router_cfg
        or replace(
            cfg.reply_router,
            enabled=False,
            key_file_path=str(tmp_path / "missing-jev.env"),
        ),
    )
    return rt


def test_example_config_reply_router_defaults_disabled_and_roundtrips(tmp_path: Path) -> None:
    cfg = load_config(REPO_ROOT / "config" / "config.example.toml")
    assert cfg.reply_router.enabled is False
    assert cfg.reply_router.provider == "jev"
    assert cfg.reply_router.endpoint_url == DEFAULT_JEV_ENDPOINT
    assert cfg.reply_router.model == "jev-latest"
    assert cfg.reply_router.timeout_ms > 0
    assert 0.0 <= cfg.reply_router.min_confidence <= 1.0

    saved = save_config_toml(cfg, tmp_path / "config.local.toml")
    reloaded = load_config(saved)
    assert reloaded.reply_router == cfg.reply_router

    with pytest.raises(ConfigError):
        validate_config(AppConfig(reply_router=ReplyRouterConfig(timeout_ms=0)))
    with pytest.raises(ConfigError):
        validate_config(AppConfig(reply_router=ReplyRouterConfig(min_confidence=1.5)))
    with pytest.raises(ConfigError):
        validate_config(AppConfig(reply_router=ReplyRouterConfig(provider="unknown")))


def test_disabled_or_no_key_makes_zero_network_requests(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("JEV_API_KEY", raising=False)
    monkeypatch.delenv("LX04_JEV_ENV_FILE", raising=False)

    calls: list[str] = []

    def _forbid_http(url: str, headers: dict[str, str], body: bytes, timeout: float) -> tuple[int, bytes]:
        calls.append(url)
        raise AssertionError("HTTP must not be called when disabled or without API key")

    # 1. Disabled by default -> zero network
    cfg_off = ReplyRouterConfig(enabled=False, key_file_path=str(tmp_path / "nonexistent.env"))
    router_off = JevReplyRouter(cfg_off, secrets_file=tmp_path / "secrets.local.json", http_post_fn=_forbid_http)
    assert router_off.is_active() is False
    dec_off = router_off.classify("帮我规划周末杭州行程")
    assert dec_off.degraded is True
    assert dec_off.degrade_reason == "disabled"
    assert dec_off.route is None
    assert calls == []

    # 2. Enabled=True but NO key anywhere -> zero network
    cfg_nokey = ReplyRouterConfig(enabled=True, key_file_path=str(tmp_path / "nonexistent.env"))
    router_nokey = JevReplyRouter(cfg_nokey, secrets_file=tmp_path / "secrets.local.json", http_post_fn=_forbid_http)
    assert router_nokey.is_active() is False
    dec_nokey = router_nokey.classify("帮我规划周末杭州行程")
    assert dec_nokey.degraded is True
    assert dec_nokey.degrade_reason == "no_key"
    assert dec_nokey.route is None
    assert calls == []


def test_key_lookup_precedence_env_then_dotenv_then_secrets_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("JEV_API_KEY", raising=False)
    monkeypatch.delenv("LX04_JEV_ENV_FILE", raising=False)

    secrets_file = tmp_path / "secrets.local.json"
    secrets_file.write_text(json.dumps({"jev_api_key": "fake-key-from-secrets"}), encoding="utf-8")

    dotenv_default = tmp_path / "default.env"
    dotenv_override = tmp_path / "override.env"

    cfg = ReplyRouterConfig(enabled=True, key_file_path=str(dotenv_default))

    # 3rd priority: secrets.local.json
    assert resolve_reply_router_api_key(cfg, secrets_file=secrets_file) == "fake-key-from-secrets"

    # 2nd priority: configured key_file_path (.env)
    dotenv_default.write_text('# comment\nJEV_API_KEY="fake-key-from-default-env"\n', encoding="utf-8")
    assert resolve_reply_router_api_key(cfg, secrets_file=secrets_file) == "fake-key-from-default-env"

    # 2nd priority override via LX04_JEV_ENV_FILE env var
    dotenv_override.write_text("export JEV_API_KEY=fake-key-from-override-env\n", encoding="utf-8")
    monkeypatch.setenv("LX04_JEV_ENV_FILE", str(dotenv_override))
    assert resolve_reply_router_api_key(cfg, secrets_file=secrets_file) == "fake-key-from-override-env"

    # 1st priority: explicit JEV_API_KEY env var
    monkeypatch.setenv("JEV_API_KEY", "fake-key-from-env")
    assert resolve_reply_router_api_key(cfg, secrets_file=secrets_file) == "fake-key-from-env"


@pytest.mark.parametrize(
    ("label", "confidence"),
    [
        (ROUTE_FAST_REPLY, 0.92),
        (ROUTE_FILLER_THEN_DEEP, 0.87),
        (ROUTE_SILENT_THINK, 0.78),
    ],
)
def test_jev_router_parses_all_three_labels_and_sends_valid_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    label: str,
    confidence: float,
) -> None:
    monkeypatch.setenv("JEV_API_KEY", "fake-synthetic-bearer-999")
    captured: dict[str, Any] = {}

    def _mock_post(url: str, headers: dict[str, str], body: bytes, timeout: float) -> tuple[int, bytes]:
        captured["url"] = url
        captured["headers"] = dict(headers)
        captured["body"] = json.loads(body.decode("utf-8"))
        captured["timeout"] = timeout
        resp = {"answers": {"route": {"choice": label, "confidence": confidence}}}
        return 200, json.dumps(resp).encode("utf-8")

    cfg = ReplyRouterConfig(
        enabled=True,
        endpoint_url="https://router.example.test/v1/systemone",
        model="jev-latest",
        timeout_ms=250,
        min_confidence=0.65,
        key_file_path=str(tmp_path / "unused.env"),
    )
    router = JevReplyRouter(cfg, secrets_file=tmp_path / "secrets.local.json", http_post_fn=_mock_post)
    secret_utterance = "张鹏的私密测试原话绝不能进日志"
    with caplog.at_level(logging.INFO, logger="lx04_onebot.reply_router"):
        dec = router.classify(secret_utterance)

    assert dec.degraded is False
    assert dec.route == label
    assert dec.confidence == pytest.approx(confidence)
    assert dec.provider == "jev"
    assert captured["url"] == "https://router.example.test/v1/systemone"
    assert captured["headers"]["Authorization"] == "Bearer fake-synthetic-bearer-999"
    assert captured["body"]["model"] == "jev-latest"
    assert set(captured["body"]["questions"]["route"]["criteria"].keys()) == {
        ROUTE_FAST_REPLY,
        ROUTE_FILLER_THEN_DEEP,
        ROUTE_SILENT_THINK,
    }
    # Privacy & secret guardrails: logs MUST NOT contain plaintext utterance or API key
    log_text = "\n".join(r.getMessage() for r in caplog.records)
    assert label in log_text
    assert secret_utterance not in log_text
    assert "fake-synthetic-bearer-999" not in log_text


def test_jev_router_rejects_invalid_schemas_and_degrades_on_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("JEV_API_KEY", "fake-synthetic-key-abc")
    cfg = ReplyRouterConfig(enabled=True, timeout_ms=200, min_confidence=0.65)

    # 1. Timeout
    def _timeout(*_a: Any) -> tuple[int, bytes]:
        raise socket.timeout("timed out")

    r_to = JevReplyRouter(cfg, http_post_fn=_timeout)
    d_to = r_to.classify("请详细分析下季度计划")
    assert d_to.degraded is True and d_to.degrade_reason == "timeout" and d_to.route is None

    # 2. HTTP 500 & 429
    r_500 = JevReplyRouter(cfg, http_post_fn=lambda *_: (500, b"server err"))
    d_500 = r_500.classify("测试")
    assert d_500.degraded is True and d_500.degrade_reason == "http_500"

    r_429 = JevReplyRouter(cfg, http_post_fn=lambda *_: (429, b"rate limit"))
    d_429 = r_429.classify("测试")
    assert d_429.degraded is True and d_429.degrade_reason == "http_429"

    # 3. Invalid JSON
    r_json = JevReplyRouter(cfg, http_post_fn=lambda *_: (200, b"not-json"))
    d_json = r_json.classify("测试")
    assert d_json.degraded is True and d_json.degrade_reason == "invalid_json"

    # 4. Schema contract rejections
    bad_payloads = [
        None,
        [],
        {},
        {"answers": {}},
        {"answers": {"route": {}}},
        {"answers": {"route": {"choice": "unknown_route", "confidence": 0.99}}},
        {"answers": {"route": {"choice": "今天天气晴朗，气温22度", "confidence": 0.95}}},
        {"answers": {"route": {"choice": 123, "confidence": 0.9}}},
        {"answers": {"route": {"choice": ROUTE_FAST_REPLY, "confidence": 1.5}}},
        {"answers": {"route": {"choice": ROUTE_FAST_REPLY, "confidence": -0.1}}},
        {"answers": {"route": {"choice": ROUTE_FAST_REPLY, "confidence": True}}},
        {"answers": {"route": {"choice": ROUTE_FAST_REPLY, "confidence": "high"}}},
    ]
    for payload in bad_payloads:
        route, conf, reason = parse_jev_route_response(payload, min_confidence=0.65)
        assert route is None
        assert reason == "invalid_schema", f"expected invalid_schema for {payload!r}, got {reason!r}"

    # 5. Low confidence degrades cleanly
    route_low, conf_low, reason_low = parse_jev_route_response(
        {"answers": {"route": {"choice": ROUTE_FAST_REPLY, "confidence": 0.42}}},
        min_confidence=0.65,
    )
    assert route_low is None
    assert conf_low == pytest.approx(0.42)
    assert reason_low == "low_confidence"


def test_secrets_never_appear_in_settings_orb_or_toml(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_secret = "fake-jev-super-secret-do-not-expose"
    monkeypatch.setenv("JEV_API_KEY", fake_secret)
    rt = _make_runtime(
        tmp_path,
        router_cfg=ReplyRouterConfig(enabled=True, key_file_path=str(tmp_path / "unused.env")),
    )
    try:
        settings_dump = json.dumps(rt.get_basic_settings_payload(), ensure_ascii=False)
        orb_dump = json.dumps(rt.get_orb_snapshot(), ensure_ascii=False)
        toml_dump = dump_config_toml(rt.config)
        assert fake_secret not in settings_dump
        assert fake_secret not in orb_dump
        assert fake_secret not in toml_dump
        assert rt.get_basic_settings_payload()["reply_router"]["has_api_key"] is True
        assert rt.get_orb_snapshot()["reply_router"]["active"] is True
    finally:
        rt.close()


@pytest.mark.parametrize(
    ("router_enabled", "mock_route", "mock_status", "expect_route_called", "expect_filler"),
    [
        (False, ROUTE_FAST_REPLY, 200, False, True),          # Disabled -> zero route call, normal early_feedback filler
        (True, ROUTE_FAST_REPLY, 200, True, False),           # fast_reply -> skips filler, waits backend directly
        (True, ROUTE_SILENT_THINK, 200, True, False),         # silent_think -> skips filler, keeps thinking orb
        (True, ROUTE_FILLER_THEN_DEEP, 200, True, True),      # filler_then_deep -> plays filler
        (True, ROUTE_FAST_REPLY, 500, True, True),            # router HTTP 500 -> silent degrade to early_feedback filler
    ],
)
def test_path_b_handle_query_integrates_reply_router_and_degrades_safely(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    router_enabled: bool,
    mock_route: str,
    mock_status: int,
    expect_route_called: bool,
    expect_filler: bool,
) -> None:
    bridge.reset_early_feedback_state()
    bridge.reset_realtime_handoff_state(clear_cached_mode=True)
    bridge.clear_official_alarm_state()
    monkeypatch.setenv("JEV_API_KEY", "fake-bridge-route-key")

    route_http_calls: list[str] = []

    def _mock_jev_post(url: str, headers: dict[str, str], body: bytes, timeout: float) -> tuple[int, bytes]:
        route_http_calls.append(url)
        if mock_status != 200:
            return mock_status, b"err"
        return 200, json.dumps({"answers": {"route": {"choice": mock_route, "confidence": 0.91}}}).encode("utf-8")

    router_cfg = ReplyRouterConfig(
        enabled=router_enabled,
        timeout_ms=300,
        min_confidence=0.65,
        key_file_path=str(tmp_path / "unused.env"),
    )
    rt = _make_runtime(
        tmp_path,
        router_cfg=router_cfg,
        early_cfg=EarlyFeedbackConfig(enabled=True, speak_filler=True, min_expected_wait_ms=30),
    )
    rt.set_reply_router(JevReplyRouter(router_cfg, secrets_file=tmp_path / "secrets.local.json", http_post_fn=_mock_jev_post))

    # Slow down /api/chat slightly so filler window fires reliably when expected
    orig_run_text_turn = rt.run_text_turn

    def _slow_turn(text: str, **kw: Any) -> dict[str, Any]:
        time.sleep(0.45)
        return orig_run_text_turn(text, **kw)

    monkeypatch.setattr(rt, "run_text_turn", _slow_turn)

    server = create_web_server(rt, host="127.0.0.1", port=0)
    _, port = server.server_address
    base = f"http://127.0.0.1:{port}"
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    played_urls: list[str] = []
    monkeypatch.setattr(bridge, "_try_phonebox_goto", lambda *a, **k: True)
    monkeypatch.setattr(bridge, "_try_phonebox_push_orb", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_try_phonebox_push_orb_snapshot", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_ensure_phonebox_idle_for_duration", lambda *a, **k: None)
    monkeypatch.setattr(bridge, "_bring_phonebox_to_front", lambda: None)
    monkeypatch.setattr(
        bridge,
        "play_tts_on_device",
        lambda url, **kw: played_urls.append(url) or True,
    )

    try:
        with bridge._lock:
            bridge._in_call = True
            bridge._device_speech_active = False
            bridge._wake_epoch += 1
        res = bridge.handle_query(
            "帮我查一下今天的安排",
            use_adb=False,
            schedule_hangup=False,
            api_base=base,
            bypass_dedup=True,
            asr_mode=bridge.ASR_MODE_OFFICIAL_INTERCEPT,
            ui_mode=bridge.UI_MODE_PHONEBOX_PAGE,
        )
        assert res is not None and res.get("handled") is True
        assert bool(route_http_calls) is expect_route_called
        filler_played = any("early_filler_" in u for u in played_urls)
        assert filler_played is expect_filler
    finally:
        bridge.reset_early_feedback_state()
        server.shutdown()
        server.server_close()
        t.join(timeout=3)
        rt.close()

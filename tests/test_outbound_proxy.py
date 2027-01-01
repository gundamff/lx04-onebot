import asyncio
import json
import re
import shutil
import subprocess
import sys
import threading
import tomllib
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from lx04_onebot.config import (
    AppConfig,
    ConfigError,
    MaintenanceConfig,
    RealtimeVoiceConfig,
    TTSConfig,
    save_config_toml,
    save_local_secrets,
)
from lx04_onebot.realtime import doubao_seeduplex, gemini_live
from lx04_onebot.web.runtime import PreviewRuntime
from lx04_onebot.web.server import create_web_server

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def isolate_proxy_bypass(monkeypatch):
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)


def test_proxy_dependency_is_opt_in():
    extras = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["optional-dependencies"]
    assert extras["ws"] == ["websockets>=12.0"]
    assert extras["ws-proxy"] == ["websockets>=15.0"]


@pytest.mark.parametrize("configured", [False, True])
def test_google_live_passes_only_configured_proxy_to_websockets(monkeypatch, tmp_path, configured):
    secrets = tmp_path / "secrets.local.json"
    proxy = "http://proxy.example.test:8080"
    if configured:
        save_local_secrets({"outbound_proxy_url": proxy}, secrets)
    calls = []

    async def connect(url, *, proxy=True, **kwargs):
        calls.append((url, proxy))

    monkeypatch.setattr(gemini_live, "_import_websockets", lambda: SimpleNamespace(connect=connect))
    backend = gemini_live.GeminiLiveRealtimeBackend(
        RealtimeVoiceConfig(provider="gemini_live"), secrets_file=secrets
    )
    asyncio.run(backend._connect_ws(backend.active_endpoint_url))
    assert calls == [(backend.active_endpoint_url, proxy if configured else True)]


def test_legacy_websockets_only_requires_upgrade_for_proxied_connections(tmp_path):
    from lx04_onebot.outbound_proxy import connect_outbound_websocket

    secrets = tmp_path / "secrets.local.json"
    public = "wss://public.example.test/live"
    local = "ws://speaker.local/live"

    async def legacy_connect(url):
        return url

    assert asyncio.run(connect_outbound_websocket(legacy_connect, public, secrets_file=secrets)) == public
    save_local_secrets({"outbound_proxy_url": "http://proxy.example.test:8080"}, secrets)
    assert asyncio.run(connect_outbound_websocket(legacy_connect, local, secrets_file=secrets)) == local
    with pytest.raises(ConfigError, match="ws-proxy"):
        asyncio.run(connect_outbound_websocket(legacy_connect, public, secrets_file=secrets))


@pytest.mark.parametrize(
    ("endpoint", "expected"),
    [
        ("wss://openspeech.bytedance.com/realtime", "http://proxy.example.test:8080"),
        ("ws://192.168.10.5/realtime", None),
        ("ws://[fd00::1]/realtime", None),
        ("ws://localhost/realtime", None),
        ("ws://speaker.local/realtime", None),
        ("ws://phonebox/realtime", None),
        ("wss://tts.corp.example/realtime", None),
        ("wss://tts.corp.example.invalid/realtime", "http://proxy.example.test:8080"),
    ],
)
def test_doubao_routes_public_websocket_and_bypasses_lan(monkeypatch, tmp_path, endpoint, expected):
    monkeypatch.setenv("NO_PROXY", "corp.example")
    secrets = tmp_path / "secrets.local.json"
    save_local_secrets({"outbound_proxy_url": "http://proxy.example.test:8080"}, secrets)
    calls = []

    async def connect(url, *, proxy=True, additional_headers, **kwargs):
        calls.append((url, proxy, additional_headers))

    monkeypatch.setattr(doubao_seeduplex, "_import_websockets", lambda: SimpleNamespace(connect=connect))
    backend = doubao_seeduplex.DoubaoSeeduplexRealtimeBackend(
        RealtimeVoiceConfig(provider="doubao_seeduplex", endpoint_url=endpoint), secrets_file=secrets
    )
    asyncio.run(backend._connect_ws(endpoint, {"X-Test": "value"}))
    assert calls == [(endpoint, expected, {"X-Test": "value"})]


def test_proxy_settings_persist_without_echo_and_can_be_cleared(monkeypatch, tmp_path):
    config = tmp_path / "config.local.toml"
    secrets = tmp_path / "secrets.local.json"
    example = tmp_path / "missing-example.toml"
    # Synthetic credentials assembled for this test only.
    proxy = "http://" + "test-user" + ":" + "test-password" + "@proxy.example.test:8080"
    runtime = PreviewRuntime(local_config_path=config, example_config_path=example, secrets_path=secrets)
    monkeypatch.setattr(runtime, "_schedule_device_config_sync", lambda _: None)
    try:
        assert runtime.get_basic_settings_payload()["proxy"] == {"enabled": False}
        saved = runtime.update_basic_settings({"proxy": {"http_url": proxy}})
        assert saved["proxy"] == {"enabled": True}
        assert json.loads(secrets.read_text(encoding="utf-8"))["outbound_proxy_url"] == proxy
        assert runtime.update_basic_settings({"proxy": {"http_url": " "}})["proxy"] == {"enabled": True}
        with pytest.raises(ConfigError) as rejected:
            runtime.update_basic_settings({"proxy": {"http_url": proxy + "/bad-path"}})
        for output in (json.dumps(saved), str(rejected.value), config.read_text(encoding="utf-8"),
                       json.dumps(runtime.build_device_sync_config())):
            assert "test-user" not in output
            assert "test-password" not in output
        assert runtime.get_basic_settings_payload()["proxy"] == {"enabled": True}
    finally:
        runtime.close()

    restarted = PreviewRuntime(local_config_path=config, example_config_path=example, secrets_path=secrets)
    monkeypatch.setattr(restarted, "_schedule_device_config_sync", lambda _: None)
    try:
        assert restarted.get_basic_settings_payload()["proxy"] == {"enabled": True}
        assert restarted.update_basic_settings({"proxy": {"clear": True}})["proxy"] == {"enabled": False}
        assert "outbound_proxy_url" not in json.loads(secrets.read_text(encoding="utf-8"))
    finally:
        restarted.close()


def test_http_proxy_auth_is_not_forwarded_on_redirect_to_loopback(monkeypatch):
    from lx04_onebot.outbound_proxy import open_outbound_http

    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append((self.path, bool(self.headers.get("Proxy-Authorization"))))
            if self.path.startswith("http://"):
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/lan")
            else:
                self.send_response(200)
            self.end_headers()

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            proxy = f"http://{':'.join(('test-user', 'test-password'))}@127.0.0.1:{server.server_port}"
            with open_outbound_http(Request("http://example.test/cloud"), 2, proxy=proxy) as response:
                assert response.status == 200
            assert requests == [("http://example.test/cloud", True), ("/lan", False)]
        finally:
            server.shutdown()
            thread.join()


def test_google_live_uses_real_http_connect_without_exposing_credentials(tmp_path):
    pytest.importorskip("websockets", minversion="15.0")
    secrets = tmp_path / "secrets.local.json"
    calls = []

    async def proxy_handler(reader, writer):
        request = await reader.readuntil(b"\r\n\r\n")
        calls.append(request)
        writer.write(b"HTTP/1.1 407 Proxy Authentication Required\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    async def run():
        async with await asyncio.start_server(proxy_handler, "127.0.0.1", 0) as proxy:
            port = proxy.sockets[0].getsockname()[1]
            save_local_secrets(
                {"outbound_proxy_url": f"http://{':'.join(('test-user', 'test-password'))}@127.0.0.1:{port}"},
                secrets,
            )
            backend = gemini_live.GeminiLiveRealtimeBackend(
                RealtimeVoiceConfig(provider="gemini_live"), secrets_file=secrets
            )
            with pytest.raises(RuntimeError, match="HTTP 407") as failure:
                await backend._connect_ws(backend.active_endpoint_url)
            assert "test-user" not in str(failure.value)
            assert "test-password" not in str(failure.value)

    asyncio.run(run())
    assert len(calls) == 1
    assert calls[0].startswith(b"CONNECT generativelanguage.googleapis.com:443 HTTP/1.1\r\n")
    assert b"\r\nproxy-authorization: basic " in calls[0].lower()


def test_configured_proxy_never_reuses_websocket_route_across_lan_boundary(tmp_path):
    from lx04_onebot.outbound_proxy import connect_outbound_websocket

    secrets = tmp_path / "secrets.local.json"
    save_local_secrets({"outbound_proxy_url": "http://proxy.example.test:8080"}, secrets)

    class RedirectingConnect:
        def __init__(self, _url, *, proxy):
            assert proxy == "http://proxy.example.test:8080"

        def process_redirect(self, exc):
            return "wss://speaker.local/voice"

        def __await__(self):
            async def run():
                redirect = self.process_redirect(RuntimeError())
                if isinstance(redirect, Exception):
                    raise redirect
                return redirect
            return run().__await__()

    with pytest.raises(RuntimeError, match="代理"):
        asyncio.run(connect_outbound_websocket(
            RedirectingConnect, "wss://example.test/voice", secrets_file=secrets
        ))


def test_edge_tts_uses_proxy_without_echoing_failure(monkeypatch, tmp_path):
    from lx04_onebot.tts.factory import EdgeTTSProvider

    secrets = tmp_path / "secrets.local.json"
    proxy = "http://" + "test-user" + ":" + "test-password" + "@proxy.example.test:8080"
    save_local_secrets({"outbound_proxy_url": proxy}, secrets)
    calls = []

    def communicate(_text, **kwargs):
        calls.append(kwargs["proxy"])
        raise ValueError(f"untrusted library message: {proxy}")

    monkeypatch.setitem(sys.modules, "edge_tts", SimpleNamespace(Communicate=communicate))
    backend = EdgeTTSProvider(TTSConfig(output_dir=str(tmp_path)), secrets_file=secrets)
    with pytest.raises(RuntimeError, match="Edge TTS") as failure:
        asyncio.run(backend.speak("test"))
    assert calls == [proxy]
    assert "test-user" not in str(failure.value)
    assert "test-password" not in str(failure.value)


def test_http_no_proxy_bypasses_custom_lan_name(monkeypatch):
    from lx04_onebot.outbound_proxy import open_outbound_http

    class Routed(Exception):
        pass

    class CaptureTransport(urllib.request.HTTPHandler):
        def http_open(self, req):
            raise Routed(req.host, req.selector)

    # Keep route selection and request mutation real; only replace the socket transport.
    original_build = urllib.request.build_opener
    monkeypatch.setattr(urllib.request, "build_opener", lambda handler: original_build(handler, CaptureTransport()))
    monkeypatch.setenv("NO_PROXY", "corp.example")
    req = Request("http://tts.corp.example:8080/synthesize")
    with pytest.raises(Routed) as result:
        open_outbound_http(req, 2, proxy="http://proxy.example.test:8080")
    assert result.value.args == ("tts.corp.example:8080", "/synthesize")


def test_phonebox_wizard_sends_pin_when_saving_and_clearing_proxy(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node not installed")
    html = (ROOT / "src/lx04_onebot/web/static/phonebox-settings.html").read_text(encoding="utf-8")
    assert re.search(r'<input\b[^>]*id="settingsPin"[^>]*type="password"', html)
    build_body = re.search(r"(?ms)^    function buildSettingsBody\(\) \{.*?^    \}", html).group()
    script = """
const fields = new Map();
const $ = id => {
  if (!fields.has(id)) fields.set(id, {value: "", checked: false, hidden: false});
  return fields.get(id);
};
const deriveLegacyConversationMode = () => "onebot";
const getSelectedDesktopPageId = () => "laoai-orb";
const getSelectedDshPetCharacter = () => "";
""" + build_body + """
$("settingsPin").value = "fixture-only";
$("hostProxyUrl").value = "http://proxy.example.test:8080";
const proxySettings = ({pin, proxy}) => ({pin, proxy});
const save = proxySettings(buildSettingsBody());
$("hostProxyUrl").value = "";
$("hostProxyClear").checked = true;
console.log(JSON.stringify([save, proxySettings(buildSettingsBody())]));
"""
    proc = subprocess.run([node, "-"], input=script, capture_output=True, encoding="utf-8", check=True)
    save, clear = json.loads(proc.stdout)
    config = tmp_path / "config.local.toml"
    secrets = tmp_path / "secrets.local.json"
    save_config_toml(AppConfig(maintenance=MaintenanceConfig(settings_pin_enabled=True)), config)
    save_local_secrets({"settings_pin": "fixture-only"}, secrets)
    runtime = PreviewRuntime(local_config_path=config, secrets_path=secrets)
    server = create_web_server(runtime, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/api/settings"

        def post(body):
            request = Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
            with build_opener(ProxyHandler({})).open(request, timeout=5) as response:
                return json.load(response)["proxy"]

        with pytest.raises(HTTPError) as rejected:
            post({"proxy": save["proxy"]})
        assert rejected.value.code == 403
        assert post(save) == {"enabled": True}
        assert post(clear) == {"enabled": False}
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        runtime.close()

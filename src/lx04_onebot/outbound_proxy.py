"""Per-connection HTTP proxy for LX04 host cloud clients."""

from __future__ import annotations

import base64
import http.client
import inspect
import ipaddress
import re
import urllib.error
import urllib.request
from http import HTTPStatus
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from lx04_onebot.config import ConfigError, resolve_secret

PROXY_SECRET_KEY = "outbound_proxy_url"


def validate_proxy_url(value: object) -> str:
    """Validate a write-only settings value without echoing any part of it."""
    if isinstance(value, str):
        url = value.strip()
        if not url:
            return ""
        try:
            parts = urlsplit(url)
            host = parts.hostname
            port = parts.port
            auth_ok = parts.username is None or (
                bool(parts.username and parts.password) and parts.netloc.count("@") == 1
            )
            if (
                parts.scheme == "http" and host and auth_ok
                and re.fullmatch(r"[a-zA-Z0-9._:\-]+", host)
                and not parts.netloc.endswith(":") and port != 0
                and parts.path in ("", "/") and "?" not in url and "#" not in url
                and not re.search(r"[\s\x00-\x1f\x7f\\]|%(?![0-9a-fA-F]{2})", url)
            ):
                return url
        except ValueError:
            pass
    raise ConfigError("HTTP 代理地址格式无效，请填写 http://主机:端口，可选用户名和密码。")


def configured_proxy(secrets_file: Path | None = None) -> str | None:
    return resolve_secret("", PROXY_SECRET_KEY, secrets_file=secrets_file)


def _bypasses_proxy(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower().rstrip(".")
    try:
        address = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        if "." not in host or host.endswith((".localhost", ".local", ".lan", ".internal", ".home.arpa")):
            return True
    else:
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        if not address.is_global or address.is_multicast:
            return True
    # Let operators name split-DNS hosts without resolving external hostnames
    # locally; the proxy must do that for public destinations.
    host = f"[{host}]" if ":" in host else host
    port = parts.port or (443 if parts.scheme in ("https", "wss") else 80)
    return urllib.request.proxy_bypass_environment(f"{host}:{port}")


async def connect_outbound_websocket(
    connect: Any, url: str, *, secrets_file: Path | None = None, **kwargs: Any
) -> Any:
    proxy = configured_proxy(secrets_file)
    if not proxy:
        # Preserve the library's existing environment/system proxy handling.
        return await connect(url, **kwargs)
    direct = _bypasses_proxy(url)
    if "proxy" not in inspect.signature(connect).parameters:
        if direct:
            # websockets < 15 does not implement automatic proxies.
            return await connect(url, **kwargs)
        raise ConfigError('LX04 实时语音代理需 websockets >= 15：请安装主机的 ".[ws-proxy]" 依赖。')
    try:
        connection = connect(url, proxy=None if direct else proxy, **kwargs)
        follow_redirect = getattr(connection, "process_redirect", None)
        if follow_redirect is not None:
            # websockets reuses an explicit proxy setting on redirects. Don't cross
            # between direct and proxied destinations using the original route.
            def same_route_redirect(exc: Exception) -> Exception | str:
                target = follow_redirect(exc)
                if isinstance(target, str) and _bypasses_proxy(target) != direct:
                    return ConfigError("已阻止直连与代理之间的 WebSocket 重定向。")
                return target

            connection.process_redirect = same_route_redirect
        return await connection
    except Exception as exc:
        if direct:
            raise
        # A proxy/library error can include the original authenticated URL.
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
        detail = f"HTTP {status}" if isinstance(status, int) else type(exc).__name__
        raise RuntimeError(f"经 LX04 HTTP 代理连接实时语音失败（{detail}）。") from None


class _ExplicitHTTPProxy(urllib.request.ProxyHandler):
    def __init__(self, proxy: str) -> None:
        super().__init__({"http": proxy, "https": proxy})

    def proxy_open(self, req: urllib.request.Request, proxy: str, type: str) -> None:
        # Applied to every new request, including redirects. Proxy-Authorization must
        # not be copied to the redirected request (especially to a LAN destination).
        if _bypasses_proxy(req.full_url):
            return
        parts = urlsplit(proxy)
        if parts.username is not None and parts.password is not None:
            user_pass = f"{unquote(parts.username)}:{unquote(parts.password)}"
            credentials = base64.b64encode(user_pass.encode()).decode("ascii")
            req.add_unredirected_header("Proxy-Authorization", "Basic " + credentials)
        req.set_proxy(parts.netloc.rsplit("@", 1)[-1], "http")


def open_outbound_http(
    req: urllib.request.Request, timeout: float, *, proxy: str | None
) -> Any:
    if not proxy:
        return urllib.request.urlopen(req, timeout=timeout)
    try:
        return urllib.request.build_opener(_ExplicitHTTPProxy(proxy)).open(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        status = exc.code
        exc.close()
        try:
            reason = HTTPStatus(status).phrase
        except ValueError:
            reason = "HTTP error"
        raise urllib.error.HTTPError(req.full_url, status, reason, {}, None) from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise TimeoutError("LX04 HTTP 请求超时。") from None
        raise urllib.error.URLError("LX04 HTTP 请求失败。") from None
    except (http.client.HTTPException, OSError, ValueError) as exc:
        if isinstance(exc, TimeoutError):
            raise TimeoutError("LX04 HTTP 请求超时。") from None
        raise urllib.error.URLError("LX04 HTTP 请求失败。") from None

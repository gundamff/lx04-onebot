"""Best-effort local quota source readers (no secrets committed; no fake live numbers)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lx04_onebot.config import resolve_secret


@dataclass(frozen=True)
class QuotaReading:
    """One provider quota snapshot destined for status.local.json."""

    id: str
    name: str
    category: str
    status: str  # "ok" | "unavailable" | "error"
    used: float
    limit: float
    unit: str
    reset_hint: str
    provider_note: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "category": self.category,
            "status": self.status,
            "used": self.used,
            "limit": self.limit,
            "unit": self.unit,
            "reset_hint": self.reset_hint,
            "provider_note": self.provider_note,
        }


SOURCE_META: dict[str, dict[str, str]] = {
    "opencode_go": {
        "id": "opencode-go",
        "name": "OpenCode Go",
        "category": "Coding Agent",
        "default_unit": "requests",
    },
    "cursor": {
        "id": "cursor",
        "name": "Cursor",
        "category": "AI IDE",
        "default_unit": "fast req",
    },
    "gemini_antigravity": {
        "id": "gemini-antigravity",
        "name": "Gemini / 反重力 (Antigravity)",
        "category": "Agent & Model",
        "default_unit": "% window",
    },
}


def _unavailable(source_key: str, note: str) -> QuotaReading:
    meta = SOURCE_META[source_key]
    return QuotaReading(
        id=meta["id"],
        name=meta["name"],
        category=meta["category"],
        status="unavailable",
        used=0,
        limit=0,
        unit=meta["default_unit"],
        reset_hint="",
        provider_note=note,
    )


def _from_payload(source_key: str, payload: dict[str, Any], note: str) -> QuotaReading:
    meta = SOURCE_META[source_key]
    try:
        used = float(payload.get("used", 0))
        limit = float(payload.get("limit", 0))
    except (TypeError, ValueError):
        return _unavailable(source_key, f"{note}；payload used/limit 无法解析为数字")
    status = str(payload.get("status") or "ok")
    if limit <= 0 and status == "ok":
        status = "unavailable"
    return QuotaReading(
        id=meta["id"],
        name=str(payload.get("name") or meta["name"]),
        category=str(payload.get("category") or meta["category"]),
        status=status,
        used=used,
        limit=limit,
        unit=str(payload.get("unit") or meta["default_unit"]),
        reset_hint=str(payload.get("reset_hint") or ""),
        provider_note=str(payload.get("provider_note") or note),
    )


def read_feed_file(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def read_http_json(url: str, *, bearer: str | None = None, timeout: float = 5.0) -> dict[str, Any] | None:
    headers = {"Accept": "application/json"}
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
        data = json.loads(raw)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def collect_source(
    source_key: str,
    *,
    enabled: bool,
    feed_file: str = "",
    http_url: str = "",
    http_secret_key: str = "",
    secrets_file: Path | None = None,
) -> QuotaReading:
    """Collect one quota source. Never invent sample live numbers when feeds are missing."""
    if source_key not in SOURCE_META:
        raise KeyError(f"Unknown quota source: {source_key}")
    if not enabled:
        return _unavailable(source_key, "源已在 status.sources.local.toml 中禁用")

    if feed_file:
        payload = read_feed_file(Path(feed_file))
        if payload is not None:
            return _from_payload(source_key, payload, f"来自本地 feed：{feed_file}")

    if http_url:
        bearer = None
        if http_secret_key:
            bearer = resolve_secret("", http_secret_key, secrets_file=secrets_file)
        payload = read_http_json(http_url, bearer=bearer)
        if payload is not None:
            return _from_payload(source_key, payload, f"来自 HTTP hook：{http_url}")
        missing = "（缺少 secrets.local.json 中的令牌）" if http_secret_key and not bearer else ""
        return _unavailable(source_key, f"HTTP hook 不可达或返回非 JSON：{http_url}{missing}")

    if feed_file:
        return _unavailable(
            source_key,
            f"未找到 feed 文件 {feed_file}；请由本机桥接写入或配置 http_url（密钥仅放 secrets.local.json）",
        )
    return _unavailable(
        source_key,
        "未配置 feed_file / http_url；复制 config/status.sources.example.toml 为 "
        "config/status.sources.local.toml 后按说明接入",
    )

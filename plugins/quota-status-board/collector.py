"""Write aggregated coding/quota dashboard data to gitignored config/status.local.json."""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_PLUGIN_DIR = Path(__file__).resolve().parent
if str(_PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_DIR))

from sources import SOURCE_META, QuotaReading, collect_source  # noqa: E402

DEFAULT_SOURCES_EXAMPLE = Path("config/status.sources.example.toml")
DEFAULT_SOURCES_LOCAL = Path("config/status.sources.local.toml")
DEFAULT_OUTPUT = Path("config/status.local.json")
DEFAULT_SECRETS = Path("config/secrets.local.json")


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _git_field(*args: str) -> str:
    try:
        completed = subprocess.run(
            ["git", *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if completed.returncode != 0:
        return ""
    return (completed.stdout or "").strip()


def load_sources_config(path: Path | None = None) -> dict[str, Any]:
    """Load local sources TOML, falling back to the committed example (still secret-free)."""
    candidates = []
    if path is not None:
        candidates.append(path)
    else:
        candidates.extend([DEFAULT_SOURCES_LOCAL, DEFAULT_SOURCES_EXAMPLE])
    for candidate in candidates:
        if candidate.is_file():
            with candidate.open("rb") as fh:
                data = tomllib.load(fh)
            if isinstance(data, dict):
                return data
    return {
        "output_path": str(DEFAULT_OUTPUT),
        "carousel_interval_seconds": 12,
        "sources": {key: {"enabled": True, "feed_file": ""} for key in SOURCE_META},
    }


def build_project_status(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    overrides = overrides or {}
    branch = _git_field("rev-parse", "--abbrev-ref", "HEAD") or "unknown"
    repo = Path.cwd().name or "lx04-onebot"
    base = {
        "repo": repo,
        "branch": branch,
        "milestone": "PC status collector + Mode 3 loopback (device pending)",
        "active_agent": "Local collector",
        "current_task": "本机额度采集写入 status.local.json",
        "device_readiness": {
            "target_model": "LX04",
            "recommended_rom": "社区官改 SP5.5 (2.99.99 开发版)",
            "goldloli_logcat_verified_on_sp55": False,
            "status_screen_verified_on_lx04": False,
        },
        "recent_events": [
            {
                "time": datetime.now().strftime("%H:%M"),
                "level": "ok",
                "text": "本机额度采集器已写入 status.local.json（无密钥）",
            },
            {
                "time": datetime.now().strftime("%H:%M"),
                "level": "warn",
                "text": "Goldloli / 听写 logcat 与 LX04 WebView 实机项仍待设备到手后核对",
            },
        ],
    }
    for key, value in overrides.items():
        if value is None or value == "":
            continue
        if key == "device_readiness" and isinstance(value, dict):
            merged = dict(base["device_readiness"])
            merged.update(value)
            base["device_readiness"] = merged
        elif key == "recent_events" and isinstance(value, list):
            base["recent_events"] = value
        else:
            base[key] = value
    return base


def collect_quotas(
    sources_cfg: dict[str, Any],
    *,
    secrets_file: Path | None = None,
) -> list[QuotaReading]:
    raw_sources = sources_cfg.get("sources") or {}
    if not isinstance(raw_sources, dict):
        raw_sources = {}
    readings: list[QuotaReading] = []
    for key in SOURCE_META:
        section = raw_sources.get(key) or {}
        if not isinstance(section, dict):
            section = {}
        readings.append(
            collect_source(
                key,
                enabled=bool(section.get("enabled", True)),
                feed_file=str(section.get("feed_file") or ""),
                http_url=str(section.get("http_url") or ""),
                http_secret_key=str(section.get("http_secret_key") or ""),
                secrets_file=secrets_file,
            )
        )
    return readings


def build_status_document(
    sources_cfg: dict[str, Any],
    *,
    secrets_file: Path | None = None,
) -> dict[str, Any]:
    project_overrides = sources_cfg.get("project_status")
    if not isinstance(project_overrides, dict):
        project_overrides = {}
    quotas = collect_quotas(sources_cfg, secrets_file=secrets_file)
    any_ok = any(q.status == "ok" for q in quotas)
    return {
        "schema_version": 1,
        "data_source": "local_collector",
        "hardware_verified": False,
        "note": (
            "由本机 collector 写入（gitignored）。缺失的源标记为 unavailable，"
            "不会回填 status.sample.json 中的示例数字。"
            if any_ok
            else "collector 已运行，但所有源均为 unavailable——请配置 feed_file 或 HTTP hook。"
        ),
        "updated_at": _now_iso(),
        "carousel_interval_seconds": int(sources_cfg.get("carousel_interval_seconds") or 12),
        "project_status": build_project_status(project_overrides),
        "quotas": [q.to_dict() for q in quotas],
        "collector": {
            "sources_config": str(
                DEFAULT_SOURCES_LOCAL if DEFAULT_SOURCES_LOCAL.is_file() else DEFAULT_SOURCES_EXAMPLE
            ),
            "ok_count": sum(1 for q in quotas if q.status == "ok"),
            "unavailable_count": sum(1 for q in quotas if q.status != "ok"),
        },
    }


def write_status_local(
    *,
    sources_path: Path | None = None,
    output_path: Path | None = None,
    secrets_file: Path | None = None,
) -> Path:
    sources_cfg = load_sources_config(sources_path)
    target = Path(output_path or sources_cfg.get("output_path") or DEFAULT_OUTPUT)
    document = build_status_document(sources_cfg, secrets_file=secrets_file or DEFAULT_SECRETS)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return target


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Collect local coding quotas into status.local.json")
    parser.add_argument("--sources", type=Path, default=None, help="Path to status.sources*.toml")
    parser.add_argument("--output", type=Path, default=None, help="Override output JSON path")
    parser.add_argument("--secrets", type=Path, default=DEFAULT_SECRETS, help="Local secrets JSON")
    args = parser.parse_args(argv)
    path = write_status_local(sources_path=args.sources, output_path=args.output, secrets_file=args.secrets)
    print(f"[status-collector] wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

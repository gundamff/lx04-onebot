"""CLI helper to sync the LaoAi Orb page & PC settings shortcut with official PhoneBox.

Uses ONLY documented PhoneBox public HTTP endpoints on PC (default http://127.0.0.1:8765):
  GET  /api/settings
  PUT  /api/settings
  POST /api/goto/<page>?countdown=0
Never decompiles, forks, or vendors PhoneBox APK, and never steals port 8765.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from lx04_onebot.phonebox import (  # noqa: E402
    DEFAULT_PHONEBOX_AGENT_URL,
    PhoneBoxClient,
    build_exportable_pages_bundle,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sync LaoAi Orb page into official PhoneBox via public HTTP API (never steals :8765)."
    )
    parser.add_argument(
        "--phonebox-url",
        default=DEFAULT_PHONEBOX_AGENT_URL,
        help="PhoneBox PC Agent base URL (default: http://127.0.0.1:8765)",
    )
    parser.add_argument(
        "--lx04-url",
        default="http://127.0.0.1:8875",
        help="lx04-onebot HTTP base URL reachable by LX04 (default: http://127.0.0.1:8875; never :8765)",
    )
    parser.add_argument("--page-id", default="laoai-orb", help="PhoneBox page id for the orb (default: laoai-orb)")
    parser.add_argument("--title", default="老爱表情球", help="PhoneBox page title")
    parser.add_argument("--home-page", default="home", help="PhoneBox home page id/number (default: home)")
    parser.add_argument(
        "--idle-sec",
        type=int,
        default=300,
        help="PhoneBox idle return safety timeout seconds (default: 300; must exceed chat wait + long TTS)",
    )
    parser.add_argument(
        "--custom-html-only",
        action="store_true",
        help="Use inline sandboxed Custom HTML (default for LX04 stability; kept for CLI compatibility)",
    )
    parser.add_argument(
        "--use-url-widget",
        action="store_true",
        help="Opt in to PhoneBox Web Page Address URL widget instead of custom-html-only",
    )
    parser.add_argument("--probe", action="store_true", help="Probe PhoneBox agent status and exit")
    parser.add_argument("--install", action="store_true", help="Install/update orb page via PUT /api/settings")
    parser.add_argument("--goto", default="", help="Switch PhoneBox active page via POST /api/goto/<page>?countdown=0")
    parser.add_argument("--export-json", default="", help="Write importable PhoneBox pages bundle JSON to PATH")
    args = parser.parse_args(argv)
    use_url_widget = bool(args.use_url_widget and not args.custom_html_only)

    if args.export_json:
        bundle = build_exportable_pages_bundle(
            args.lx04_url,
            page_id=args.page_id,
            title=args.title,
            home_page=args.home_page,
            idle_return_seconds=args.idle_sec,
            use_url_widget=use_url_widget,
        )
        out = Path(args.export_json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Exported PhoneBox pages bundle -> {out}")
        if not (args.probe or args.install or args.goto):
            return 0

    client = PhoneBoxClient(args.phonebox_url)

    if args.probe:
        info = client.probe(orb_page_id=args.page_id)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0 if info["reachable"] else 1

    if args.install:
        res = client.install_orb_page(
            args.lx04_url,
            page_id=args.page_id,
            title=args.title,
            home_page=args.home_page,
            idle_return_seconds=args.idle_sec,
            use_url_widget=use_url_widget,
        )
        print(json.dumps(res.__dict__, ensure_ascii=False, indent=2))
        if not res.ok:
            return 1
        if not args.goto:
            return 0

    if args.goto:
        res = client.goto_page(args.goto, countdown=0)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

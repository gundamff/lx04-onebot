"""CLI helper to sync LaoAi Orb and optional self-hosted desktop-pet pages with official PhoneBox.

Uses ONLY documented PhoneBox public HTTP endpoints on PC (default http://127.0.0.1:8765):
  GET  /api/settings
  PUT  /api/settings
  POST /api/goto/<page>?countdown=0
Never decompiles, forks, or vendors PhoneBox APK or dsh-pet source code, and never steals port 8765.
The optional `laoai-dsh-pet` page is self-hosted on :8875 (no DSH or dsh-pet process required).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from lx04_onebot.phonebox import (  # noqa: E402
    DEFAULT_DSH_PET_ID,
    DEFAULT_DSH_PET_PAGE_ICON,
    DEFAULT_DSH_PET_PAGE_ID,
    DEFAULT_DSH_PET_PAGE_TITLE,
    DEFAULT_ORB_PAGE_ID,
    DEFAULT_PHONEBOX_AGENT_URL,
    PhoneBoxClient,
    build_dsh_pet_page_config,
    build_orb_page_config,
)


def _build_bundle(
    lx04_url: str,
    *,
    include_orb: bool,
    include_dsh_pet: bool,
    orb_page_id: str,
    orb_title: str,
    dsh_pet_page_id: str,
    dsh_pet_title: str,
    dsh_pet_pet_id: str,
    include_dsh_pet_caption: bool,
    home_page: str,
    idle_sec: int,
    use_url_widget: bool,
) -> dict[str, Any]:
    pages: list[dict[str, Any]] = []
    if include_orb:
        pages.append(
            build_orb_page_config(
                lx04_url,
                page_id=orb_page_id,
                title=orb_title,
                home_page=home_page,
                idle_return_seconds=idle_sec,
                use_url_widget=use_url_widget,
            )
        )
    if include_dsh_pet:
        pages.append(
            build_dsh_pet_page_config(
                lx04_url,
                page_id=dsh_pet_page_id,
                title=dsh_pet_title,
                icon=DEFAULT_DSH_PET_PAGE_ICON,
                pet_id=dsh_pet_pet_id,
                home_page=home_page,
                idle_return_seconds=idle_sec,
                use_url_widget=use_url_widget,
                include_caption_widget=include_dsh_pet_caption,
            )
        )
    return {
        "phonebox": "pages",
        "version": 1,
        "pages": pages,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sync LaoAi Orb and optional dsh-pet pages into official PhoneBox via public HTTP API (never steals :8765)."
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
    parser.add_argument(
        "--page-id",
        default=DEFAULT_ORB_PAGE_ID,
        help="PhoneBox page id for the default orb page (default: laoai-orb)",
    )
    parser.add_argument("--title", default="老爱桌宠", help="PhoneBox desktop page title (single companion page)")
    parser.add_argument(
        "--dsh-pet",
        action="store_true",
        help="Also install/export the optional self-hosted desktop-pet 12x6 grid page alongside laoai-orb",
    )
    parser.add_argument(
        "--all-pages",
        action="store_true",
        help="Install/export both laoai-orb and laoai-dsh-pet pages without overwriting other PhoneBox pages",
    )
    parser.add_argument(
        "--dsh-pet-only",
        action="store_true",
        help="Install/export ONLY the self-hosted desktop-pet page (preserves laoai-orb and all other PhoneBox pages)",
    )
    parser.add_argument(
        "--dsh-pet-page-id",
        default=DEFAULT_DSH_PET_PAGE_ID,
        help="PhoneBox page id for the dsh-pet page (default: laoai-dsh-pet)",
    )
    parser.add_argument(
        "--dsh-pet-title",
        default=DEFAULT_DSH_PET_PAGE_TITLE,
        help="PhoneBox dsh-pet page title (default: 老爱桌宠)",
    )
    parser.add_argument(
        "--dsh-pet-id",
        default=DEFAULT_DSH_PET_ID,
        help="Reserved compatibility pet id (self-hosted v1 uses the locked local 12-clip subset; default: main)",
    )
    parser.add_argument(
        "--no-dsh-pet-caption",
        action="store_true",
        help="Deprecated no-op: the single full-height dsh-pet widget (caption dock overlaid) is now the default",
    )
    parser.add_argument(
        "--split-dsh-pet-caption",
        action="store_true",
        help="Legacy layout: separate dsh-pet widget (h=5) + companion caption widget (h=1); shows the grid-gap line",
    )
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
    parser.add_argument("--install", action="store_true", help="Install/update selected page(s) via PUT /api/settings")
    parser.add_argument("--goto", default="", help="Switch PhoneBox active page via POST /api/goto/<page>?countdown=0")
    parser.add_argument("--export-json", default="", help="Write importable PhoneBox pages bundle JSON to PATH")
    args = parser.parse_args(argv)

    use_url_widget = bool(args.use_url_widget and not args.custom_html_only)
    include_dsh_pet = bool(args.dsh_pet or args.all_pages or args.dsh_pet_only)
    include_orb = not bool(args.dsh_pet_only) or bool(args.all_pages)
    include_dsh_pet_caption = bool(args.split_dsh_pet_caption)

    if args.export_json:
        bundle = _build_bundle(
            args.lx04_url,
            include_orb=include_orb,
            include_dsh_pet=include_dsh_pet,
            orb_page_id=args.page_id,
            orb_title=args.title,
            dsh_pet_page_id=args.dsh_pet_page_id,
            dsh_pet_title=args.dsh_pet_title,
            dsh_pet_pet_id=args.dsh_pet_id,
            include_dsh_pet_caption=include_dsh_pet_caption,
            home_page=args.home_page,
            idle_sec=args.idle_sec,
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
        info = client.probe(orb_page_id=args.page_id, dsh_pet_page_id=args.dsh_pet_page_id)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0 if info["reachable"] else 1

    if args.install:
        res = client.install_companion_pages(
            args.lx04_url,
            include_orb_page=include_orb,
            include_dsh_pet_page=include_dsh_pet,
            orb_page_id=args.page_id,
            orb_title=args.title,
            dsh_pet_page_id=args.dsh_pet_page_id,
            dsh_pet_title=args.dsh_pet_title,
            dsh_pet_pet_id=args.dsh_pet_id,
            include_dsh_pet_caption=include_dsh_pet_caption,
            home_page=args.home_page,
            idle_return_seconds=args.idle_sec,
            use_url_widget=use_url_widget,
        )
        payload = dict(res.__dict__)
        payload["installed_page_ids"] = list(res.installed_page_ids)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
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

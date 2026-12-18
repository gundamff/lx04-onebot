#!/usr/bin/env python3
"""Call the host proactive channel (:8875) for the three supported scenarios.

Examples:
  # Stand-up reminder (voice + stretch clip)
  python scripts/proactive_announce.py reminder --host http://127.0.0.1:8875

  # Long-task completion report (caller fires this when the job finishes)
  python scripts/proactive_announce.py report --host http://127.0.0.1:8875 \\
      --text "任务做完了：报告已生成。"

  # Atmosphere: voice / clip / both
  python scripts/proactive_announce.py atmosphere --host http://127.0.0.1:8875 --text "来玩一会儿！"
  python scripts/proactive_announce.py atmosphere --host http://127.0.0.1:8875 --clip 玩水枪
  python scripts/proactive_announce.py atmosphere --host http://127.0.0.1:8875 \\
      --text "来玩水枪！" --clip 玩水枪

This script does NOT install OS schedulers. Use standup_reminder.example.sh / .ps1
with cron / Task Scheduler yourself.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from typing import Any


def _post(host: str, path: str, payload: dict[str, Any], *, timeout: float = 70.0) -> dict[str, Any]:
    base = host.rstrip("/")
    url = f"{base}{path}"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw else {"ok": True}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = {"ok": False, "error": body or str(exc)}
        parsed.setdefault("ok", False)
        parsed.setdefault("http_status", exc.code)
        return parsed
    except urllib.error.URLError as exc:
        return {"ok": False, "error": f"unreachable {url}: {exc.reason}"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LX04 proactive channel helper (host :8875).")
    parser.add_argument(
        "--host",
        default="http://127.0.0.1:8875",
        help="lx04-onebot host base URL (default http://127.0.0.1:8875)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_rem = sub.add_parser("reminder", help="Stand-up / activity reminder (voice + optional clip)")
    p_rem.add_argument("--text", default="该站起来活动一下了。")
    p_rem.add_argument("--clip", default="超大伸懒腰")
    p_rem.add_argument("--no-clip", action="store_true", help="Voice only")
    p_rem.add_argument("--source", default="reminder")

    p_rep = sub.add_parser("report", help="Long-task completion voice report")
    p_rep.add_argument("--text", required=True, help="Result text to speak")
    p_rep.add_argument("--clip", default="")
    p_rep.add_argument("--source", default="task_done")

    p_atm = sub.add_parser("atmosphere", help="Atmosphere voice and/or play clip")
    p_atm.add_argument("--text", default="")
    p_atm.add_argument("--clip", default="")
    p_atm.add_argument("--source", default="atmosphere")

    p_raw = sub.add_parser("announce", help="Raw POST /api/proactive/announce")
    p_raw.add_argument("--text", default="")
    p_raw.add_argument("--clip", default="")
    p_raw.add_argument("--expression", default="")
    p_raw.add_argument("--state", default="")
    p_raw.add_argument("--source", default="proactive")
    p_raw.add_argument("--keep-orb", action="store_true")
    p_raw.add_argument("--no-keep-orb", action="store_true")

    p_cap = sub.add_parser("capabilities", help="GET /api/proactive/capabilities")

    args = parser.parse_args(argv)
    host = str(args.host).rstrip("/")

    if args.cmd == "capabilities":
        req = urllib.request.Request(f"{host}/api/proactive/capabilities", method="GET")
        with urllib.request.urlopen(req, timeout=10) as resp:
            print(resp.read().decode("utf-8", errors="replace"))
        return 0

    if args.cmd == "reminder":
        payload: dict[str, Any] = {
            "text": args.text,
            "source": args.source,
            "keep_orb": True,
        }
        if not args.no_clip and args.clip:
            payload["clip"] = args.clip
        res = _post(host, "/api/proactive/announce", payload)
    elif args.cmd == "report":
        payload = {"text": args.text, "source": args.source, "keep_orb": True}
        if args.clip:
            payload["clip"] = args.clip
        res = _post(host, "/api/proactive/report", payload)
    elif args.cmd == "atmosphere":
        if not (args.text or args.clip):
            print("atmosphere requires --text and/or --clip", file=sys.stderr)
            return 2
        payload = {"source": args.source, "goto": True}
        if args.text:
            payload["text"] = args.text
        if args.clip:
            payload["clip"] = args.clip
        if args.text:
            payload["keep_orb"] = True
        res = _post(host, "/api/proactive/announce", payload)
    else:  # announce
        payload = {"source": args.source, "goto": True}
        if args.text:
            payload["text"] = args.text
        if args.clip:
            payload["clip"] = args.clip
        if args.expression:
            payload["expression"] = args.expression
        if args.state:
            payload["state"] = args.state
        if args.keep_orb:
            payload["keep_orb"] = True
        if args.no_keep_orb:
            payload["keep_orb"] = False
        res = _post(host, "/api/proactive/announce", payload)

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

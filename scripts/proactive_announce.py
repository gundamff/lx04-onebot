#!/usr/bin/env python3
"""Caller-side helper for the backend-agnostic proactive channel (:8875).

The host does NOT own business schedules. Use this from any backend, or from
@goodandready/dsh-cron HTTP tasks. This script never installs OS cron/Task Scheduler.

Examples:
  python scripts/proactive_announce.py capabilities --host http://127.0.0.1:8875
  python scripts/proactive_announce.py announce --host http://127.0.0.1:8875 \\
      --text "该站起来活动一下了。" --clip 超大伸懒腰 --source backend
  python scripts/proactive_announce.py announce --host http://127.0.0.1:8875 --clip 玩水枪
  python scripts/proactive_announce.py report --host http://127.0.0.1:8875 \\
      --text "任务做完了：报告已生成。"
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
    parser = argparse.ArgumentParser(
        description="LX04 proactive channel helper (host :8875). Caller-owned triggers only."
    )
    parser.add_argument(
        "--host",
        default="http://127.0.0.1:8875",
        help="lx04-onebot host base URL (default http://127.0.0.1:8875)",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ann = sub.add_parser("announce", help="POST /api/proactive/announce")
    p_ann.add_argument("--text", default="")
    p_ann.add_argument("--clip", default="")
    p_ann.add_argument("--expression", default="")
    p_ann.add_argument("--state", default="")
    p_ann.add_argument("--source", default="backend")
    p_ann.add_argument("--keep-orb", action="store_true")
    p_ann.add_argument("--no-keep-orb", action="store_true")

    p_rep = sub.add_parser("report", help="POST /api/proactive/report")
    p_rep.add_argument("--text", required=True, help="Result text to speak")
    p_rep.add_argument("--clip", default="")
    p_rep.add_argument("--source", default="task_done")

    sub.add_parser("capabilities", help="GET /api/proactive/capabilities")

    args = parser.parse_args(argv)
    host = str(args.host).rstrip("/")

    if args.cmd == "capabilities":
        req = urllib.request.Request(f"{host}/api/proactive/capabilities", method="GET")
        with urllib.request.urlopen(req, timeout=10) as resp:
            print(resp.read().decode("utf-8", errors="replace"))
        return 0

    if args.cmd == "report":
        payload: dict[str, Any] = {"text": args.text, "source": args.source, "keep_orb": True}
        if args.clip:
            payload["clip"] = args.clip
        res = _post(host, "/api/proactive/report", payload)
    else:
        if not (args.text or args.clip or args.expression or args.state):
            print("announce requires --text and/or --clip/--expression/--state", file=sys.stderr)
            return 2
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
        elif args.text:
            payload.setdefault("keep_orb", True)
        res = _post(host, "/api/proactive/announce", payload)

    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

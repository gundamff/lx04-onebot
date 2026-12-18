"""Rich expression channel: catalog, derivation and host API."""

from __future__ import annotations

import json
import random
import threading
import time
import urllib.error
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import Any

from lx04_onebot.phonebox.client import build_custom_html_orb_snippet
from lx04_onebot.phonebox.dsh_pet import build_dsh_pet_page_config, distinct_self_hosted_clips_for_group
from lx04_onebot.web import PreviewRuntime
from lx04_onebot.web.expressions import (
    ALL_EXPRESSIONS,
    DEFAULT_EXPRESSION_ROTATE_INTERVAL_MS,
    derive_expression,
    expression_catalog,
    expression_group_id,
    group_expression_states,
    rotate_expression_in_group,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_expression_catalog_has_rich_groups() -> None:
    groups = {g["id"]: g for g in expression_catalog()}
    assert groups["attending"]["count"] == 19
    assert groups["feeling"]["count"] == 16
    assert groups["signalling"]["count"] == 3
    assert groups["resting"]["count"] == 6
    assert len(ALL_EXPRESSIONS) == 44


def test_expression_group_rotation_helpers() -> None:
    assert expression_group_id("idle") == "resting"
    assert expression_group_id("waiting") == "attending"
    assert expression_group_id("confused") == "feeling"
    rng = random.Random(7)
    first, at = rotate_expression_in_group(
        "resting",
        now_ms=1_000,
        last_picked="",
        last_rotate_ms=0,
        rng=rng,
    )
    assert first in group_expression_states("resting")
    same, _ = rotate_expression_in_group(
        "resting",
        now_ms=1_000 + DEFAULT_EXPRESSION_ROTATE_INTERVAL_MS - 1,
        last_picked=first,
        last_rotate_ms=at,
        rng=rng,
    )
    assert same == first
    nxt, _ = rotate_expression_in_group(
        "resting",
        now_ms=1_000 + DEFAULT_EXPRESSION_ROTATE_INTERVAL_MS,
        last_picked=first,
        last_rotate_ms=at,
        rng=rng,
    )
    assert nxt in group_expression_states("resting")
    assert nxt != first


def test_derive_expression_priority() -> None:
    assert derive_expression("idle") == "idle"
    assert derive_expression("speaking") == "dictating"
    assert derive_expression("error") == "confused"
    assert derive_expression("thinking", "waiting_agent") == "waiting"
    assert derive_expression("thinking", "synthesizing") == "composing"
    assert derive_expression("thinking", "soft_wait") == "loading"
    # explicit override wins over session state / stage
    assert derive_expression("thinking", "waiting_agent", "happy") == "happy"


def _runtime(tmp_path: Path) -> PreviewRuntime:
    return PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
    )


def test_runtime_rotates_within_group_when_not_explicit(tmp_path: Path, monkeypatch: Any) -> None:
    t0 = 1_700_000_000_000
    monkeypatch.setattr(time, "time", lambda: t0 / 1000.0)
    rt = _runtime(tmp_path)
    snap0 = rt.get_orb_snapshot()
    assert snap0["expression_explicit"] == ""
    assert snap0["expression"] in group_expression_states("resting")
    seen: set[str] = {snap0["expression"]}
    for i in range(1, 20):
        monkeypatch.setattr(
            time,
            "time",
            lambda step=i: (t0 + step * (DEFAULT_EXPRESSION_ROTATE_INTERVAL_MS + 80)) / 1000.0,
        )
        seen.add(rt.get_orb_snapshot()["expression"])
    assert len(seen) >= 2


def test_runtime_explicit_expression_not_rotated(tmp_path: Path, monkeypatch: Any) -> None:
    t0 = 1_700_000_100_000
    monkeypatch.setattr(time, "time", lambda: t0 / 1000.0)
    rt = _runtime(tmp_path)
    rt.set_expression("bored")
    for offset in range(0, DEFAULT_EXPRESSION_ROTATE_INTERVAL_MS * 3, 2000):
        monkeypatch.setattr(time, "time", lambda o=offset: (t0 + o) / 1000.0)
        assert rt.get_orb_snapshot()["expression"] == "bored"


def test_dsh_pet_distinct_resting_clips() -> None:
    clips = distinct_self_hosted_clips_for_group("resting")
    # Full-pack mapping: each resting expression id gets its own clip (no 12-clip collapse).
    assert len(clips) >= 6
    assert "待机呼吸休闲.webm" in clips
    assert "睡觉-循环.webm" in clips
    assert "哈欠连天.webm" in clips
    assert "超大伸懒腰.webm" in clips
    assert "睡觉-起来.webm" in clips
    assert "睡觉-开始.webm" in clips


def test_runtime_expression_override_and_clear(tmp_path: Path) -> None:
    rt = _runtime(tmp_path)
    snap = rt.get_orb_snapshot()
    assert snap["expression"] in group_expression_states("resting")
    assert snap["expression_explicit"] == ""
    snap = rt.set_expression("celebrate")
    assert snap["expression"] == "celebrate"
    assert snap["expression_explicit"] == "celebrate"
    snap = rt.set_expression("")
    assert snap["expression_explicit"] == ""
    try:
        rt.set_expression("not-a-real-expression")
    except ValueError:
        pass
    else:
        raise AssertionError("unknown expression must raise ValueError")


def test_widgets_consume_snapshot_expression() -> None:
    orb = build_custom_html_orb_snippet("http://127.0.0.1:8875")
    assert "resolveAora(st, stage, lastExpression)" in orb
    assert "lastExpression = String(s.expression" in orb
    assert "data-expression-explicit" in orb
    pet = build_dsh_pet_page_config("http://127.0.0.1:8875")["widgets"][0]["options"]["html"]
    assert "pickClipForState(st, tg, curExpression, curExpressionExplicit)" in pet
    assert "curExpression = String(s.expression" in pet
    assert "curExpressionExplicit" in pet
    assert "restartClipRotateTimer" in pet
    assert "Ignore automatic snapshot.expression" in pet
    assert '"celebrate"' in pet and '"laughing"' in pet


def test_dsh_pet_default_single_full_height_widget() -> None:
    page = build_dsh_pet_page_config("http://127.0.0.1:8875")
    assert len(page["widgets"]) == 1
    w = page["widgets"][0]
    assert (w["x"], w["y"], w["w"], w["h"]) == (0, 0, 12, 6)
    html = w["options"]["html"]
    assert 'id="petActions"' in html
    assert 'id="cw"' in html
    legacy = build_dsh_pet_page_config("http://127.0.0.1:8875", include_caption_widget=True)
    assert [(x["y"], x["h"]) for x in legacy["widgets"]] == [(0, 5), (5, 1)]


def test_expression_http_api(tmp_path: Path) -> None:
    from lx04_onebot.web.server import create_web_server

    rt = _runtime(tmp_path)
    server = create_web_server(rt, host="127.0.0.1", port=0)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(base + "/api/orb/expressions", timeout=5) as r:
            cat = json.loads(r.read().decode("utf-8"))
        assert cat["ok"] is True and len(cat["groups"]) == 4

        def post(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            req = urllib.request.Request(
                base + "/api/orb/expression",
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=5) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        st, snap = post({"expression": "searching"})
        assert st == 200 and snap["expression"] == "searching"
        st, snap = post({"expression": "nope"})
        assert st == 400
        st, snap = post({"expression": ""})
        assert st == 200 and snap["expression_explicit"] == ""
    finally:
        server.shutdown()
        server.server_close()

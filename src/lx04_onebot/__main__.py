"""CLI entrypoint for config validation, text->OneBot->TTS testing, and unified Web UI."""

from __future__ import annotations

import argparse
import asyncio
import sys
from dataclasses import replace
from pathlib import Path

from lx04_onebot import __version__
from lx04_onebot.bridge import DailyManagementBridgeStub
from lx04_onebot.config import AppConfig, ConfigError, load_config
from lx04_onebot.models import DeviceEvent, DeviceEventType
from lx04_onebot.onebot import (
    LocalOneBotEchoServer,
    create_onebot_gateway,
)
from lx04_onebot.pipeline import TurnBasedPipeline
from lx04_onebot.tts import create_tts_provider
from lx04_onebot.web import PreviewRuntime, run_web_server


def _load_effective_config(config_arg: str | None) -> AppConfig:
    if config_arg:
        path = Path(config_arg)
        if path.is_file():
            return load_config(path)
        raise ConfigError(f"Configuration file not found: {path}")
    local_cfg = Path("config/config.local.toml")
    if local_cfg.is_file():
        return load_config(local_cfg)
    example_cfg = Path("config/config.example.toml")
    if example_cfg.is_file():
        return load_config(example_cfg)
    return AppConfig()


async def _run_demo(cfg: AppConfig, *, no_play: bool = False) -> int:
    print(f"lx04-onebot v{__version__} — 电脑端 文字 → 标准 OneBot → 真实 TTS 演示")
    print(
        f"配置：conversation={cfg.conversation.mode}, onebot={cfg.onebot.mode}, "
        f"tts={cfg.tts.provider}（不连接真实 LX04 硬件）\n"
    )

    tts_cfg = replace(cfg.tts, play_audio=False) if no_play else cfg.tts
    gateway = create_onebot_gateway(cfg.onebot)
    tts = create_tts_provider(tts_cfg)
    bridge = DailyManagementBridgeStub(cfg.daily_management_bridge)
    health = await bridge.health_check()
    print(f"[Bridge 状态] implemented={health.implemented}, connected={health.connected}")

    pipeline = TurnBasedPipeline(
        pipeline_config=cfg.pipeline,
        onebot_config=cfg.onebot,
        gateway=gateway,
        tts=tts,
        bridge=bridge,
        bridge_config=cfg.daily_management_bridge,
        conversation_config=cfg.conversation,
    )

    await gateway.start()
    try:
        print("\n--- 场景 1：仅听到唤醒但未获选（模拟家里另一台小爱设备获选） ---")
        await pipeline.handle_event(
            DeviceEvent(event_type=DeviceEventType.WAKE_HEARD, device_id=cfg.device.device_id)
        )
        ignored = await pipeline.handle_event(
            DeviceEvent(
                event_type=DeviceEventType.ASR_FINAL,
                device_id=cfg.device.device_id,
                text="明天北京天气怎么样",
            )
        )
        print(f"结果：turn_record={ignored}，当前状态={pipeline.state.value}（正确忽略，未抢答）")

        print("\n--- 场景 2：本机获选 -> 模拟 ASR 文本 -> 标准 OneBot -> 真实 TTS ---")
        record = await pipeline.submit_text_turn(
            "你好，测试文字转 OneBot 再转语音播报",
            device_id=cfg.device.device_id,
        )
        if record is None:
            print("未产生回复（请检查 conversation.mode 是否为 onebot 且获选接手已开启）。")
            return 0
        print(f"用户输入 : {record.user_text}")
        print(f"OneBot 回复 ({record.reply_source}): {record.reply_text}")
        print(f"TTS 引擎 : {record.tts_provider or cfg.tts.provider}")
        print(f"音频文件 : {record.audio_path or '(无落盘文件)'}")
        if record.tts_detail:
            print(f"TTS 说明 : {record.tts_detail}")
    finally:
        await gateway.stop()

    return 0


async def _run_send_once(cfg: AppConfig, text: str, *, no_play: bool = False) -> int:
    tts_cfg = replace(cfg.tts, play_audio=False) if no_play else cfg.tts
    gateway = create_onebot_gateway(cfg.onebot)
    tts = create_tts_provider(tts_cfg)
    bridge = DailyManagementBridgeStub(cfg.daily_management_bridge)
    pipeline = TurnBasedPipeline(
        pipeline_config=cfg.pipeline,
        onebot_config=cfg.onebot,
        gateway=gateway,
        tts=tts,
        bridge=bridge,
        bridge_config=cfg.daily_management_bridge,
        conversation_config=cfg.conversation,
    )
    await gateway.start()
    try:
        record = await pipeline.submit_text_turn(text, device_id=cfg.device.device_id)
        if record is None:
            print(f"[未接管] conversation.mode={cfg.conversation.mode}")
            return 0
        print(f"[问] {record.user_text}")
        print(f"[答] ({record.reply_source}) {record.reply_text}")
        print(f"[TTS] provider={record.tts_provider} audio={record.audio_path}")
        return 0
    finally:
        await gateway.stop()


async def _run_repl(cfg: AppConfig, *, no_play: bool = False) -> int:
    print(f"lx04-onebot v{__version__} — 交互式 文字 → OneBot → TTS 终端测试")
    print(f"当前后端：conversation={cfg.conversation.mode}, onebot={cfg.onebot.mode}, tts={cfg.tts.provider}")
    print("输入文本回车发送，输入 quit / exit 退出。\n")

    tts_cfg = replace(cfg.tts, play_audio=False) if no_play else cfg.tts
    gateway = create_onebot_gateway(cfg.onebot)
    tts = create_tts_provider(tts_cfg)
    bridge = DailyManagementBridgeStub(cfg.daily_management_bridge)
    pipeline = TurnBasedPipeline(
        pipeline_config=cfg.pipeline,
        onebot_config=cfg.onebot,
        gateway=gateway,
        tts=tts,
        bridge=bridge,
        bridge_config=cfg.daily_management_bridge,
        conversation_config=cfg.conversation,
    )
    await gateway.start()
    try:
        while True:
            try:
                line = await asyncio.to_thread(input, "你 > ")
            except (EOFError, KeyboardInterrupt):
                print()
                break
            cleaned = line.strip()
            if not cleaned:
                continue
            if cleaned.lower() in {"quit", "exit", "q"}:
                break
            record = await pipeline.submit_text_turn(cleaned, device_id=cfg.device.device_id)
            if record is None:
                print(f"系统 > 未产生 OneBot 回复（当前对话模式={cfg.conversation.mode}）")
            else:
                print(f"助手 ({record.reply_source}) > {record.reply_text}")
                print(f"  [TTS={record.tts_provider} | 音频={record.audio_path}]")
    finally:
        await gateway.stop()
    return 0


async def _run_standalone_echo_server(host: str, port: int) -> int:
    server = LocalOneBotEchoServer(host=host, port=port)
    url = await server.start()
    print(f"独立本地 OneBot v11 反向 WebSocket 回声服务端已启动：{url}")
    print("可在基础设置中将 OneBot 模式设为 reverse_ws 并指向此地址进行测试；按 Ctrl+C 停止。")
    try:
        await asyncio.Future()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await server.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="lx04-onebot",
        description="lx04-onebot CLI: config check, text->OneBot->TTS runner, and unified Web UI.",
    )
    parser.add_argument(
        "--check-config",
        metavar="PATH",
        help="Validate a TOML configuration file and exit.",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run PC end-to-end Text -> OneBot -> real TTS demo (does NOT connect to LX04 hardware).",
    )
    parser.add_argument(
        "--send",
        metavar="TEXT",
        help="Send a single utterance through OneBot -> real TTS and exit.",
    )
    parser.add_argument(
        "--repl",
        action="store_true",
        help="Start interactive terminal Text -> OneBot -> real TTS session.",
    )
    parser.add_argument(
        "--serve",
        action="store_true",
        help="Start unified Web server (Emotion Orb + Basic Settings + Status/Quota Preview).",
    )
    parser.add_argument(
        "--echo-server",
        action="store_true",
        help="Run a standalone local OneBot v11 Reverse-WS echo server (default ws://127.0.0.1:6199/ws).",
    )
    parser.add_argument(
        "--collect-status",
        action="store_true",
        help="Run the PC quota/status collector and write gitignored config/status.local.json.",
    )
    parser.add_argument(
        "--status-sources",
        default=None,
        help="Optional TOML path for --collect-status (defaults to config/status.sources.local.toml).",
    )
    parser.add_argument(
        "--status-output",
        default=None,
        help="Optional output JSON path for --collect-status.",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Optional TOML config path (defaults to config/config.local.toml if present, else config/config.example.toml).",
    )
    parser.add_argument(
        "--host",
        default=None,
        help="Host override for --serve or --echo-server.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Port override for --serve or --echo-server.",
    )
    parser.add_argument(
        "--no-play",
        action="store_true",
        help="Still synthesize playable audio file to disk, but skip local speaker playback.",
    )
    parser.add_argument(
        "--no-tray",
        action="store_true",
        help="Windows：--serve 不显示托盘图标，停在控制台（调试用）。其他系统忽略。",
    )
    args = parser.parse_args(argv)

    if args.check_config:
        try:
            cfg = load_config(args.check_config)
        except ConfigError as exc:
            print(f"[CONFIG ERROR] {exc}", file=sys.stderr)
            return 2
        print(
            f"[CONFIG OK] model={cfg.device.expected_model}, firmware_target={cfg.device.firmware_target}, "
            f"conversation={cfg.conversation.mode}, source={cfg.device.source_mode}, "
            f"onebot={cfg.onebot.mode}, tts={cfg.tts.provider}, "
            f"bridge_enabled={cfg.daily_management_bridge.enabled}"
        )
        return 0

    if args.echo_server:
        host = args.host or "127.0.0.1"
        port = args.port or 6199
        try:
            return asyncio.run(_run_standalone_echo_server(host, port))
        except KeyboardInterrupt:
            return 0

    if args.collect_status:
        from pathlib import Path as _Path

        from lx04_onebot.plugins import load_plugin_adapter, load_plugin_manifests

        plugins_dir = _Path("plugins")
        manifests = {m.plugin_id: m for m in load_plugin_manifests(plugins_dir)}
        board = manifests.get("quota-status-board")
        if board is None:
            print("[collect-status] quota-status-board manifest missing", file=sys.stderr)
            return 2
        # Prefer direct collector module for CLI (same code the adapter runs).
        collector_path = plugins_dir / "quota-status-board" / "collector.py"
        import importlib.util

        spec = importlib.util.spec_from_file_location("lx04_quota_collector_cli", collector_path)
        if spec is None or spec.loader is None:
            print("[collect-status] unable to load collector.py", file=sys.stderr)
            return 2
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        out = mod.write_status_local(
            sources_path=_Path(args.status_sources) if args.status_sources else None,
            output_path=_Path(args.status_output) if args.status_output else None,
        )
        # Also smoke-load the adapter entrypoint so plugin wiring stays honest.
        adapter = load_plugin_adapter(board, plugins_dir)
        print(f"[collect-status] wrote {out}; adapter={adapter.manifest.plugin_id}")
        return 0

    if args.serve:
        runtime = PreviewRuntime(
            example_config_path="config/config.example.toml",
            local_config_path=args.config or "config/config.local.toml",
        )
        if sys.platform == "win32" and not args.no_tray:
            from lx04_onebot.win_tray import serve_with_tray

            return serve_with_tray(runtime, host=args.host, port=args.port)
        run_web_server(runtime, host=args.host, port=args.port)
        return 0

    try:
        cfg = _load_effective_config(args.config)
    except ConfigError as exc:
        print(f"[CONFIG ERROR] {exc}", file=sys.stderr)
        return 2

    if args.demo:
        return asyncio.run(_run_demo(cfg, no_play=args.no_play))

    if args.send:
        return asyncio.run(_run_send_once(cfg, args.send, no_play=args.no_play))

    if args.repl:
        return asyncio.run(_run_repl(cfg, no_play=args.no_play))

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

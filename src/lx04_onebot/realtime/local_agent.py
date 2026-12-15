"""Host-side executor for Mode 3 realtime tool calls (productivity / local agent)."""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import threading
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from lx04_onebot.models import AgentReply, AsrTranscript
from lx04_onebot.realtime.base import RealtimeToolCall

logger = logging.getLogger(__name__)

DEFAULT_LOCAL_AGENT_TOOL_NAME = "run_local_agent_task"


@dataclass(frozen=True)
class RealtimeLocalAgentConfig:
    """Safe-by-default host agent bridge for realtime tool calls."""

    enabled: bool = False
    # stub | onebot | subprocess
    mode: str = "stub"
    timeout_seconds: float = 90.0
    subprocess_argv: tuple[str, ...] = ()
    max_output_chars: int = 4000

    def normalized_mode(self) -> str:
        return (self.mode or "stub").strip().lower()


@runtime_checkable
class _OneBotAskGateway(Protocol):
    async def ask(self, transcript: AsrTranscript, timeout_seconds: float) -> AgentReply: ...


def default_local_agent_tool_schema() -> dict[str, Any]:
    return {
        "type": "function",
        "name": DEFAULT_LOCAL_AGENT_TOOL_NAME,
        "description": (
            "在电脑上执行本地生产力任务（查磁盘、写短文、运行已配置的安全命令等），"
            "返回可朗读的文本结果。不要用于密钥或破坏性操作。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "要用电脑完成的自然语言任务"},
                "tool": {"type": "string", "description": "可选的工具别名（保留）"},
            },
            "required": ["task"],
        },
    }


def build_tool_user_prompt(tool_call: RealtimeToolCall) -> str:
    args = tool_call.arguments or {}
    task = str(args.get("task") or args.get("query") or args.get("instruction") or "").strip()
    if not task and tool_call.raw_arguments:
        task = tool_call.raw_arguments.strip()
    if not task:
        task = json.dumps(args, ensure_ascii=False) if args else tool_call.name
    return (
        f"[实时语音工具调用 {tool_call.name}]\n"
        f"请在电脑上完成以下任务，并用简洁中文回复（适合语音播报，不要 Markdown 代码块）：\n{task}"
    )


class RealtimeLocalAgentExecutor:
    """Runs normalized realtime tool calls on the PC and returns speakable text."""

    def __init__(
        self,
        config: RealtimeLocalAgentConfig,
        *,
        onebot_gateway: _OneBotAskGateway | None = None,
    ) -> None:
        self._config = config
        self._gateway = onebot_gateway
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self._config.enabled)

    def execute_sync(self, tool_call: RealtimeToolCall) -> str:
        if not self._config.enabled:
            return "本地 agent 未启用，请在配置中开启 realtime_local_agent.enabled。"
        mode = self._config.normalized_mode()
        if mode == "onebot":
            return self._run_onebot(tool_call)
        if mode == "subprocess":
            return self._run_subprocess(tool_call)
        return self._run_stub(tool_call)

    async def execute_async(self, tool_call: RealtimeToolCall) -> str:
        return await asyncio.to_thread(self.execute_sync, tool_call)

    def _truncate(self, text: str) -> str:
        lim = max(200, int(self._config.max_output_chars))
        cleaned = (text or "").strip()
        if len(cleaned) <= lim:
            return cleaned
        return cleaned[: lim - 3] + "..."

    def _run_stub(self, tool_call: RealtimeToolCall) -> str:
        args = tool_call.arguments or {}
        task = str(args.get("task") or args.get("query") or tool_call.name)
        return self._truncate(f"（本地 agent 桩模式）已收到任务：{task}")

    def _run_subprocess(self, tool_call: RealtimeToolCall) -> str:
        argv = list(self._config.subprocess_argv)
        if not argv:
            return "subprocess 模式未配置 realtime_local_agent.subprocess_argv。"
        payload = {
            "name": tool_call.name,
            "call_id": tool_call.call_id,
            "arguments": tool_call.arguments,
            "raw_arguments": tool_call.raw_arguments,
            "prompt": build_tool_user_prompt(tool_call),
        }
        try:
            proc = subprocess.run(
                argv,
                input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                capture_output=True,
                timeout=float(self._config.timeout_seconds),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return self._truncate("本地 agent 执行超时。")
        except OSError as exc:
            logger.warning("realtime local agent subprocess failed: %s", type(exc).__name__)
            return "本地 agent 启动失败。"
        stdout = (proc.stdout or b"").decode("utf-8", errors="replace").strip()
        stderr = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        if stdout:
            return self._truncate(stdout)
        if stderr:
            return self._truncate(stderr)
        return self._truncate(f"本地 agent 退出码 {proc.returncode}，无输出。")

    def _run_onebot(self, tool_call: RealtimeToolCall) -> str:
        if self._gateway is None:
            return "OneBot 网关未就绪，无法执行本地 agent。"
        prompt = build_tool_user_prompt(tool_call)
        transcript = AsrTranscript(
            text=prompt,
            device_id="realtime-tool",
            is_final=True,
            metadata={"source": "realtime_tool"},
        )
        try:
            reply = asyncio.run(self._gateway.ask(transcript, float(self._config.timeout_seconds)))
        except RuntimeError:
            loop = asyncio.new_event_loop()
            try:
                reply = loop.run_until_complete(
                    self._gateway.ask(transcript, float(self._config.timeout_seconds))
                )
            finally:
                loop.close()
        text = (reply.text or "").strip()
        if not text:
            return "本地 agent 没有返回文本。"
        return self._truncate(text)

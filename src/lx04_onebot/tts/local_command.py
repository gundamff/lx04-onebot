"""Local CLI-based TTS adapter (e.g. local Piper / Sherpa-ONNX / custom playback script)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from lx04_onebot.tts.base import TTSProvider


class LocalCommandTTS(TTSProvider):
    """Invoke a configured local TTS executable without invoking a shell."""

    supports_segmented_wav = False

    def __init__(self, command: Sequence[str], *, pass_stdin: bool = True) -> None:
        if not command:
            raise ValueError("LocalCommandTTS requires a non-empty command list.")
        self._command = tuple(command)
        self._pass_stdin = pass_stdin
        self._proc: asyncio.subprocess.Process | None = None

    async def speak(self, text: str) -> None:
        cleaned = text.strip()
        if not cleaned:
            return

        if self._pass_stdin:
            argv = list(self._command)
            stdin_data: bytes | None = cleaned.encode("utf-8")
        else:
            argv = [arg.replace("{text}", cleaned) for arg in self._command]
            stdin_data = None

        self._proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE if self._pass_stdin else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await self._proc.communicate(input=stdin_data)
            if self._proc.returncode not in (0, None):
                detail = stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(
                    f"Local TTS command exited with code {self._proc.returncode}: {detail}"
                )
        finally:
            self._proc = None

    async def stop(self) -> None:
        proc = self._proc
        if proc is not None and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except TimeoutError:
                proc.kill()
                await proc.wait()

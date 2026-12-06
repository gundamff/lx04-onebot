"""Console-only TTS placeholder for pre-hardware development and tests."""

from __future__ import annotations

from lx04_onebot.tts.base import TTSProvider


class ConsoleStubTTS(TTSProvider):
    """Records and optionally prints reply text without touching any audio hardware."""

    supports_segmented_wav = False

    def __init__(self, *, echo_stdout: bool = True) -> None:
        self._echo_stdout = echo_stdout
        self.spoken_texts: list[str] = []
        self.stop_count: int = 0

    async def speak(self, text: str) -> None:
        cleaned = text.strip()
        if not cleaned:
            return
        self.spoken_texts.append(cleaned)
        if self._echo_stdout:
            print(f"[TTS-STUB] {cleaned}")

    async def stop(self) -> None:
        self.stop_count += 1

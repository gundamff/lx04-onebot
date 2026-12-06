"""Offline OS-native TTS adapter (Windows SAPI / macOS say / Linux espeak-ng or piper).

Always synthesizes a real playable audio file to `output_dir` so both local speakers
and the browser preview UI (`<audio>`) can play the exact generated speech.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

from lx04_onebot.config import TTSConfig
from lx04_onebot.models import TTSResult
from lx04_onebot.tts.base import TTSProvider

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _map_rate_to_sapi(rate: float) -> int:
    """Map multiplier 0.5..2.0 to Windows SAPI Rate -5..+6."""
    clamped = max(0.5, min(2.0, rate))
    if clamped >= 1.0:
        return int(round((clamped - 1.0) * 6))
    return int(round((clamped - 1.0) * 10))


def list_system_voices() -> list[dict[str, str]]:
    """Inspect installed offline system TTS voices (Windows SAPI / macOS say)."""
    if sys.platform == "win32":
        ps = shutil.which("powershell") or shutil.which("pwsh")
        if not ps:
            return []
        script = (
            "Add-Type -AssemblyName System.Speech; "
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
            "$v = @($s.GetInstalledVoices() | ForEach-Object { "
            "  @{ name = $_.VoiceInfo.Name; culture = $_.VoiceInfo.Culture.Name; gender = $_.VoiceInfo.Gender.ToString() } "
            "}); "
            "$v | ConvertTo-Json -Compress"
        )
        try:
            res = subprocess.run(
                [ps, "-NoProfile", "-Command", script],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            if res.returncode != 0 or not res.stdout.strip():
                return []
            parsed = json.loads(res.stdout)
            if isinstance(parsed, dict):
                return [parsed]
            if isinstance(parsed, list):
                return [item for item in parsed if isinstance(item, dict)]
        except Exception:
            return []
    elif sys.platform == "darwin" and shutil.which("say"):
        return [{"name": "Tingting", "culture": "zh-CN", "gender": "Female"}]
    elif shutil.which("espeak-ng") or shutil.which("espeak"):
        return [{"name": "zh", "culture": "zh-CN", "gender": "Default"}]
    return []


class SystemTTSProvider(TTSProvider):
    """Cross-platform offline OS TTS synthesizing to WAV and optionally playing aloud."""

    def __init__(self, config: TTSConfig) -> None:
        self._config = config
        self._output_dir = Path(config.output_dir)
        self._proc: asyncio.subprocess.Process | None = None
        self._active_procs: set[asyncio.subprocess.Process] = set()
        self._stopped = False

    @property
    def supports_segmented_wav(self) -> bool:
        return not self._config.play_audio

    @staticmethod
    def is_available() -> bool:
        if sys.platform == "win32":
            return bool(shutil.which("powershell") or shutil.which("pwsh"))
        if sys.platform == "darwin":
            return bool(shutil.which("say"))
        return bool(shutil.which("espeak-ng") or shutil.which("espeak"))

    def _make_wav_path(self, text: str) -> Path:
        digest = hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]
        ts = int(time.time() * 1000)
        nonce = uuid.uuid4().hex[:6]
        self._output_dir.mkdir(parents=True, exist_ok=True)
        return self._output_dir / f"tts_sys_{ts}_{digest}_{nonce}.wav"

    async def _synthesize_windows_sapi(self, text: str, wav_path: Path) -> None:
        ps = shutil.which("powershell") or shutil.which("pwsh")
        if not ps:
            raise RuntimeError("PowerShell not found for Windows SAPI TTS.")

        prefer_zh = bool(_CJK_RE.search(text))
        sapi_rate = _map_rate_to_sapi(self._config.rate)
        sapi_vol = max(0, min(100, int(self._config.volume)))
        requested_voice = "" if self._config.voice in {"", "default", "auto"} else self._config.voice

        script = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
    $synth.Rate = [int]$env:LX04_TTS_RATE
    $synth.Volume = [int]$env:LX04_TTS_VOLUME
    $reqVoice = $env:LX04_TTS_VOICE
    if ($reqVoice -and $reqVoice.Trim().Length -gt 0) {
        try { $synth.SelectVoice($reqVoice) } catch { }
    } elseif ($env:LX04_TTS_PREFER_ZH -eq '1') {
        $zh = $synth.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -like 'zh*' } | Select-Object -First 1
        if ($zh) { $synth.SelectVoice($zh.VoiceInfo.Name) }
    }
    $text = [Console]::In.ReadToEnd()
    $synth.SetOutputToWaveFile($env:LX04_TTS_OUT)
    $synth.Speak($text)
    $synth.SetOutputToNull()
} finally {
    $synth.Dispose()
}
"""
        env = dict(os.environ)
        env["LX04_TTS_RATE"] = str(sapi_rate)
        env["LX04_TTS_VOLUME"] = str(sapi_vol)
        env["LX04_TTS_VOICE"] = requested_voice
        env["LX04_TTS_PREFER_ZH"] = "1" if prefer_zh else "0"
        env["LX04_TTS_OUT"] = str(wav_path.resolve())
        # Ensure PowerShell reads UTF-8 from stdin cleanly
        full_script = "[Console]::InputEncoding = [System.Text.Encoding]::UTF8\n" + script

        proc = await asyncio.create_subprocess_exec(
            ps,
            "-NoProfile",
            "-Command",
            full_script,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        self._active_procs.add(proc)
        self._proc = proc
        try:
            _, stderr = await proc.communicate(input=text.encode("utf-8"))
            if proc.returncode != 0:
                detail = stderr.decode("utf-8", errors="replace").strip()
                raise RuntimeError(f"Windows SAPI TTS failed (rc={proc.returncode}): {detail}")
        finally:
            self._active_procs.discard(proc)
            if self._proc is proc:
                self._proc = None

    async def _synthesize_macos_say(self, text: str, wav_path: Path) -> None:
        wpm = int(round(180 * max(0.5, min(2.0, self._config.rate))))
        argv = ["say", "-o", str(wav_path), "--data-format=LEI16@22050", "-r", str(wpm)]
        if self._config.voice not in {"", "default", "auto"}:
            argv.extend(["-v", self._config.voice])
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        self._active_procs.add(proc)
        self._proc = proc
        try:
            _, stderr = await proc.communicate(input=text.encode("utf-8"))
            if proc.returncode != 0:
                raise RuntimeError(stderr.decode("utf-8", errors="replace").strip())
        finally:
            self._active_procs.discard(proc)
            if self._proc is proc:
                self._proc = None

    async def _synthesize_linux_espeak(self, text: str, wav_path: Path) -> None:
        exe = shutil.which("espeak-ng") or shutil.which("espeak")
        if not exe:
            raise RuntimeError("Neither espeak-ng nor espeak is installed.")
        speed = int(round(160 * max(0.5, min(2.0, self._config.rate))))
        amp = int(round(200 * max(0.0, min(1.0, self._config.volume / 100.0))))
        voice = "zh" if self._config.voice in {"", "default", "auto"} else self._config.voice
        argv = [exe, "-v", voice, "-s", str(speed), "-a", str(amp), "-w", str(wav_path)]
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        self._active_procs.add(proc)
        self._proc = proc
        try:
            _, stderr = await proc.communicate(input=text.encode("utf-8"))
            if proc.returncode != 0:
                raise RuntimeError(stderr.decode("utf-8", errors="replace").strip())
        finally:
            self._active_procs.discard(proc)
            if self._proc is proc:
                self._proc = None

    async def _play_wav(self, wav_path: Path) -> bool:
        if not self._config.play_audio or self._stopped:
            return False
        if sys.platform == "win32":
            def _win_play() -> bool:
                try:
                    import winsound

                    winsound.PlaySound(str(wav_path), winsound.SND_FILENAME)
                    return True
                except Exception:
                    return False

            return await asyncio.to_thread(_win_play)

        player = shutil.which("afplay") or shutil.which("paplay") or shutil.which("aplay")
        if not player:
            return False
        self._proc = await asyncio.create_subprocess_exec(
            player,
            str(wav_path),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await self._proc.wait()
            return self._proc.returncode == 0
        finally:
            self._proc = None

    async def speak(self, text: str) -> TTSResult | None:
        cleaned = text.strip()
        if not cleaned:
            return None
        self._stopped = False
        wav_path = self._make_wav_path(cleaned)

        if sys.platform == "win32":
            await self._synthesize_windows_sapi(cleaned, wav_path)
            engine_label = "windows_sapi"
        elif sys.platform == "darwin":
            await self._synthesize_macos_say(cleaned, wav_path)
            engine_label = "macos_say"
        else:
            await self._synthesize_linux_espeak(cleaned, wav_path)
            engine_label = "linux_espeak"

        if not wav_path.is_file() or wav_path.stat().st_size == 0:
            raise RuntimeError(f"System TTS ({engine_label}) did not produce a valid WAV file.")

        played = False
        if self._config.play_audio and not self._stopped:
            played = await self._play_wav(wav_path)

        return TTSResult(
            text=cleaned,
            provider=f"system_tts:{engine_label}",
            audio_path=str(wav_path),
            mime_type="audio/wav",
            played_locally=played,
            fallback_used=False,
            detail=f"已通过本机离线语音 ({engine_label}) 合成 WAV 并保存至 {wav_path.name}",
        )

    async def stop(self) -> None:
        self._stopped = True
        if sys.platform == "win32":
            try:
                import winsound

                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:
                pass
        procs = list(self._active_procs)
        if self._proc is not None and self._proc not in procs:
            procs.append(self._proc)
        for proc in procs:
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except TimeoutError:
                    proc.kill()
                    await proc.wait()

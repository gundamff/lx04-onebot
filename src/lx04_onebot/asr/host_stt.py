"""Host-side WAV speech-to-text fallback for Mode 2 wake Q&A without stock cloud ASR.

When Android SpeechRecognizer is unavailable on LX04 (China ROM Android 8.1 without GMS)
and stock XiaoAI cloud ASR is intentionally loopbacked (persist.mi.aivs.ip=127.0.0.1),
WakeSpeechHelper records 16kHz mono PCM WAV via AudioRecord and POSTs it to /api/asr/chat.

Provider selection (env LX04_STT_PROVIDER=auto|http|command|windows_sapi):
1. `http` (when LX04_STT_HTTP_URL is set): OpenAI-compatible multipart /v1/audio/transcriptions.
2. `command` (when LX04_STT_COMMAND is set): external CLI template receiving `{wav}`.
3. `windows_sapi` (default on Windows): built-in offline Microsoft Speech Recognizer (zh-CN).
"""

from __future__ import annotations

import io
import json
import logging
import os
import platform
import shlex
import struct
import subprocess
import tempfile
import time
import urllib.request
import uuid
import wave
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class HostSttResult:
    text: str
    provider: str
    elapsed_ms: int
    detail: str = ""


def _transcribe_http(wav_bytes: bytes, *, url: str, timeout: float = 25.0) -> HostSttResult:
    started = time.perf_counter()
    boundary = f"----lx04stt{uuid.uuid4().hex}"
    model = os.environ.get("LX04_STT_MODEL", "whisper-1").strip() or "whisper-1"
    language = os.environ.get("LX04_STT_LANGUAGE", "zh").strip() or "zh"
    api_key = os.environ.get("LX04_STT_API_KEY", "").strip()

    chunks: list[bytes] = []
    for name, val in (("model", model), ("language", language)):
        chunks.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{val}\r\n"
            ).encode("utf-8")
        )
    chunks.append(
        (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="file"; filename="utterance.wav"\r\n'
            "Content-Type: audio/wav\r\n\r\n"
        ).encode("utf-8")
    )
    chunks.append(wav_bytes)
    chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(chunks)

    headers = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace").strip()

    text = raw
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            text = str(parsed.get("text") or parsed.get("transcript") or "").strip()
    except json.JSONDecodeError:
        text = raw.strip()

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    return HostSttResult(text=text, provider="http", elapsed_ms=elapsed_ms, detail=url)


def _transcribe_command(wav_path: Path, *, cmd_template: str, timeout: float = 30.0) -> HostSttResult:
    started = time.perf_counter()
    if "{wav}" in cmd_template:
        rendered = cmd_template.replace("{wav}", str(wav_path))
        args = shlex.split(rendered, posix=os.name != "nt")
    else:
        args = [*shlex.split(cmd_template, posix=os.name != "nt"), str(wav_path)]
    proc = subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit={proc.returncode}").strip()
        raise RuntimeError(f"STT command failed: {err}")
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    return HostSttResult(
        text=proc.stdout.strip(),
        provider="command",
        elapsed_ms=elapsed_ms,
        detail=args[0] if args else "",
    )


def _transcribe_windows_sapi(wav_path: Path, *, timeout: float = 20.0) -> HostSttResult:
    started = time.perf_counter()
    culture = os.environ.get("LX04_STT_CULTURE", "zh-CN").strip() or "zh-CN"
    wav_escaped = str(wav_path).replace("'", "''")
    culture_escaped = culture.replace("'", "''")
    ps_script = (
        "$ErrorActionPreference = 'Stop'; "
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "Add-Type -AssemblyName System.Speech; "
        "$recognizers = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers(); "
        "if (-not $recognizers -or $recognizers.Count -eq 0) { throw 'No Windows SAPI recognizers installed'; } "
        f"$wanted = '{culture_escaped}'; "
        "$chosen = $recognizers | Where-Object { $_.Culture.Name -ieq $wanted } | Select-Object -First 1; "
        "if (-not $chosen) { $chosen = $recognizers | Select-Object -First 1; } "
        "$engine = New-Object System.Speech.Recognition.SpeechRecognitionEngine($chosen.Culture); "
        "try { "
        "$engine.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar)); "
        f"$engine.SetInputToWaveFile('{wav_escaped}'); "
        "$parts = New-Object System.Collections.Generic.List[string]; "
        "while ($true) { "
        "  try { $res = $engine.Recognize(); } catch [System.InvalidOperationException] { break; } "
        "  if ($null -eq $res) { break; } "
        "  if ($res.Text) { $parts.Add($res.Text); } "
        "} "
        "Write-Output ($parts -join ''); "
        "} finally { $engine.Dispose(); }"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or f"exit={proc.returncode}").strip()
        raise RuntimeError(f"Windows SAPI STT failed: {err}")
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    return HostSttResult(
        text=proc.stdout.strip(),
        provider="windows_sapi",
        elapsed_ms=elapsed_ms,
        detail=culture,
    )


def normalize_quiet_pcm_wav(wav_bytes: bytes) -> tuple[bytes, float]:
    """Boost low-gain 16-bit PCM WAV (e.g. LX04 VOICE_RECOGNITION peak ~80-500) for STT."""
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            params = wf.getparams()
            if params.sampwidth != 2 or params.comptype != "NONE":
                return wav_bytes, 1.0
            raw_frames = wf.readframes(params.nframes)
    except (wave.Error, EOFError, struct.error):
        return wav_bytes, 1.0

    sample_count = len(raw_frames) // 2
    if sample_count < 16:
        return wav_bytes, 1.0

    samples = struct.unpack(f"<{sample_count}h", raw_frames[: sample_count * 2])
    dc = sum(samples) // sample_count
    peak = 0
    for s in samples:
        a = abs(s - dc)
        if a > peak:
            peak = a

    if peak < 40 or peak >= 6000:
        return wav_bytes, 1.0

    gain = min(80.0, 18000.0 / float(peak))
    if gain <= 1.05:
        return wav_bytes, 1.0

    boosted = [
        max(-32768, min(32767, int(round((s - dc) * gain))))
        for s in samples
    ]
    out = io.BytesIO()
    with wave.open(out, "wb") as wf:
        wf.setparams(params)
        wf.writeframes(struct.pack(f"<{sample_count}h", *boosted))
    logger.info("Normalized quiet PCM WAV peak=%d gain=%.1fx", peak, gain)
    return out.getvalue(), gain


def transcribe_wav_bytes(wav_bytes: bytes) -> HostSttResult:
    """Transcribe a PCM WAV audio buffer into plain text using the configured host STT backend."""
    if not wav_bytes or len(wav_bytes) < 44:
        raise ValueError("WAV 音频数据为空或格式不完整（至少需要 44 字节 RIFF/WAVE 头）。")
    if wav_bytes[:4] != b"RIFF":
        raise ValueError("仅支持标准 RIFF/WAVE (PCM WAV) 音频格式。")

    wav_bytes, _gain = normalize_quiet_pcm_wav(wav_bytes)

    provider = os.environ.get("LX04_STT_PROVIDER", "auto").strip().lower() or "auto"
    http_url = os.environ.get("LX04_STT_HTTP_URL", "").strip()
    cmd_tpl = os.environ.get("LX04_STT_COMMAND", "").strip()

    if provider == "http" or (provider == "auto" and http_url):
        if not http_url:
            raise RuntimeError("LX04_STT_PROVIDER=http 但未设置 LX04_STT_HTTP_URL。")
        return _transcribe_http(wav_bytes, url=http_url)

    with tempfile.NamedTemporaryFile(prefix="lx04_asr_", suffix=".wav", delete=False) as tf:
        tf.write(wav_bytes)
        tmp_path = Path(tf.name)

    try:
        if provider == "command" or (provider == "auto" and cmd_tpl):
            if not cmd_tpl:
                raise RuntimeError("LX04_STT_PROVIDER=command 但未设置 LX04_STT_COMMAND。")
            return _transcribe_command(tmp_path, cmd_template=cmd_tpl)

        if provider in {"auto", "windows_sapi"} and platform.system().lower() == "windows":
            return _transcribe_windows_sapi(tmp_path)

        raise RuntimeError(
            "当前宿主机未配置可用的离线/HTTP STT 后端。"
            "在 Windows 上默认使用内置 System.Speech (zh-CN)，其他平台请配置 LX04_STT_HTTP_URL 或 LX04_STT_COMMAND。"
        )
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass

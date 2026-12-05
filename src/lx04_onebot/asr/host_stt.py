"""Host-side WAV speech-to-text fallback for Mode 2 wake Q&A without stock cloud ASR.

When Android SpeechRecognizer is unavailable on LX04 (China ROM Android 8.1 without GMS)
and stock XiaoAI cloud ASR is intentionally loopbacked (persist.mi.aivs.ip=127.0.0.1),
WakeSpeechHelper records 16kHz mono PCM WAV via AudioRecord and POSTs it to /api/asr/chat.

Provider selection (env LX04_STT_PROVIDER=auto|http|command|windows_sapi):
1. `http` (when LX04_STT_HTTP_URL is set): OpenAI-compatible multipart /v1/audio/transcriptions.
2. `command` (when LX04_STT_COMMAND is set): external CLI template receiving `{wav}`.
3. `windows_sapi` (default on Windows): built-in offline Microsoft Speech Recognizer (zh-CN,
   with mild high-pass second pass and optional en-US fallback on empty).
"""

from __future__ import annotations

import io
import json
import logging
import math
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
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

TARGET_SAMPLE_RATE = 16000


@dataclass(frozen=True)
class WavInfo:
    nchannels: int
    sampwidth: int
    framerate: int
    nframes: int
    comptype: str
    duration_ms: int
    peak: int
    rms: float
    dc_offset: int


@dataclass(frozen=True)
class HostSttResult:
    text: str
    provider: str
    elapsed_ms: int
    detail: str = ""
    wav_info: WavInfo | None = None
    gain: float = 1.0
    second_pass: bool = False


def inspect_wav_bytes(wav_bytes: bytes, *, strict: bool = True) -> WavInfo:
    """Validate RIFF/WAVE PCM16 mono format and compute peak/RMS/DC metadata."""
    if not wav_bytes or len(wav_bytes) < 44:
        raise ValueError("WAV 音频数据为空或格式不完整（至少需要 44 字节 RIFF/WAVE 头）。")
    if wav_bytes[:4] != b"RIFF" or wav_bytes[8:12] != b"WAVE":
        raise ValueError("仅支持标准 RIFF/WAVE (PCM WAV) 音频格式。")

    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            params = wf.getparams()
            raw_frames = wf.readframes(params.nframes)
    except (wave.Error, EOFError, struct.error) as exc:
        raise ValueError(f"WAV 文件解析失败：{exc}") from exc

    nchannels = int(params.nchannels)
    sampwidth = int(params.sampwidth)
    framerate = int(params.framerate)
    nframes = int(params.nframes)
    comptype = str(params.comptype)

    if strict:
        if comptype != "NONE":
            raise ValueError(f"不支持压缩 WAV 格式：{comptype}（需要未压缩 PCM）。")
        if nchannels != 1:
            raise ValueError(f"仅支持单声道 WAV（nchannels=1），收到 nchannels={nchannels}。")
        if sampwidth != 2:
            raise ValueError(f"仅支持 16-bit PCM WAV（sampwidth=2），收到 sampwidth={sampwidth}。")
        if framerate < 8000 or framerate > 96000:
            raise ValueError(f"WAV 采样率异常：rate={framerate}Hz（需在 8000..96000Hz）。")

    sample_count = len(raw_frames) // 2 if sampwidth == 2 else 0
    dc_offset = 0
    peak = 0
    rms = 0.0
    if sample_count > 0 and sampwidth == 2:
        samples = struct.unpack(f"<{sample_count}h", raw_frames[: sample_count * 2])
        dc_offset = sum(samples) // sample_count
        sq_sum = 0
        for s in samples:
            c = s - dc_offset
            a = -c if c < 0 else c
            if a > peak:
                peak = a
            sq_sum += c * c
        rms = math.sqrt(sq_sum / float(sample_count))

    duration_ms = int(round((nframes * 1000.0) / framerate)) if framerate > 0 else 0
    info = WavInfo(
        nchannels=nchannels,
        sampwidth=sampwidth,
        framerate=framerate,
        nframes=nframes,
        comptype=comptype,
        duration_ms=duration_ms,
        peak=peak,
        rms=rms,
        dc_offset=dc_offset,
    )
    logger.info(
        "WAV inspected: ch=%d sw=%d sr=%d frames=%d dur_ms=%d peak=%d rms=%.1f dc=%d",
        info.nchannels,
        info.sampwidth,
        info.framerate,
        info.nframes,
        info.duration_ms,
        info.peak,
        info.rms,
        info.dc_offset,
    )
    return info


def save_asr_debug_wav(
    wav_bytes: bytes,
    debug_dir: str | Path = "asr_debug",
    info: WavInfo | None = None,
) -> Path | None:
    """Persist an incoming /api/asr/chat WAV buffer under asr_debug/ for offline inspection."""
    try:
        out_dir = Path(debug_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        if info is not None:
            name = f"asr_{stamp}_p{info.peak}_sr{info.framerate}.wav"
        else:
            name = f"asr_{stamp}_raw.wav"
        out_path = out_dir / name
        out_path.write_bytes(wav_bytes)
        return out_path
    except OSError as exc:
        logger.warning("Failed to save asr_debug wav: %s", exc)
        return None


def resample_pcm16_mono(
    samples: list[int] | tuple[int, ...],
    src_rate: int,
    dst_rate: int = TARGET_SAMPLE_RATE,
) -> list[int]:
    """Pure-Python PCM16 mono resampler (works across Python 3.11-3.13+ without audioop)."""
    n_in = len(samples)
    if src_rate <= 0 or dst_rate <= 0 or src_rate == dst_rate or n_in < 2:
        return list(samples)

    ratio = src_rate / float(dst_rate)
    n_out = max(1, int(round(n_in / ratio)))
    out: list[int] = [0] * n_out
    last_idx = n_in - 1

    if ratio > 1.5:
        # Mild box/triangle anti-aliasing window when downsampling (e.g., 48k/44.1k -> 16k).
        half_win = max(1, int(ratio * 0.5))
        for i in range(n_out):
            center = i * ratio
            lo = max(0, int(center) - half_win)
            hi = min(last_idx, int(center) + half_win)
            acc = 0.0
            w_sum = 0.0
            span = half_win + 1.0
            for j in range(lo, hi + 1):
                w = span - abs(j - center)
                if w > 0.0:
                    acc += samples[j] * w
                    w_sum += w
            val = int(round(acc / w_sum)) if w_sum > 0.0 else samples[min(last_idx, int(center))]
            if val > 32767:
                val = 32767
            elif val < -32768:
                val = -32768
            out[i] = val
        return out

    for i in range(n_out):
        pos = i * ratio
        idx = int(pos)
        if idx >= last_idx:
            out[i] = samples[last_idx]
        else:
            frac = pos - idx
            val = int(round(samples[idx] + (samples[idx + 1] - samples[idx]) * frac))
            if val > 32767:
                val = 32767
            elif val < -32768:
                val = -32768
            out[i] = val
    return out


def _encode_pcm16_mono_wav(samples: list[int] | tuple[int, ...], sample_rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return buf.getvalue()


def _decode_pcm16_mono_wav(wav_bytes: bytes) -> tuple[list[int], int]:
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        params = wf.getparams()
        raw_frames = wf.readframes(params.nframes)
    sample_count = len(raw_frames) // 2
    if sample_count <= 0:
        return [], int(params.framerate)
    return list(struct.unpack(f"<{sample_count}h", raw_frames[: sample_count * 2])), int(params.framerate)


def apply_high_pass_pcm16_wav(
    wav_bytes: bytes,
    *,
    cutoff_hz: float = 120.0,
    renormalize: bool = False,
) -> bytes:
    """Apply a mild 1st-order high-pass filter to remove DC drift / AC hum / enclosure rumble."""
    samples, sample_rate = _decode_pcm16_mono_wav(wav_bytes)
    if len(samples) < 16 or sample_rate <= 0:
        return wav_bytes

    rc = 1.0 / (2.0 * math.pi * max(20.0, cutoff_hz))
    dt = 1.0 / float(sample_rate)
    alpha = rc / (rc + dt)

    filtered: list[float] = [0.0] * len(samples)
    prev_y = 0.0
    prev_x = float(samples[0])
    peak_f = 0.0
    for i in range(1, len(samples)):
        x = float(samples[i])
        y = alpha * (prev_y + x - prev_x)
        filtered[i] = y
        ay = -y if y < 0.0 else y
        if ay > peak_f:
            peak_f = ay
        prev_y = y
        prev_x = x

    gain = 1.0
    if renormalize and 40.0 <= peak_f < 10000.0:
        gain = min(4.0, 16000.0 / peak_f)

    out_samples = [
        max(-32768, min(32767, int(round(v * gain))))
        for v in filtered
    ]
    return _encode_pcm16_mono_wav(out_samples, sample_rate)


def prepare_wav_for_stt(
    wav_bytes: bytes,
    *,
    target_rate: int = TARGET_SAMPLE_RATE,
    pad_silence: bool = True,
) -> tuple[bytes, WavInfo, float]:
    """Validate WAV, resample to 16kHz mono if needed, remove DC, boost quiet audio, and pad margins."""
    info = inspect_wav_bytes(wav_bytes, strict=True)
    samples, src_rate = _decode_pcm16_mono_wav(wav_bytes)
    if len(samples) < 16:
        return wav_bytes, info, 1.0

    # Remove DC offset
    dc = info.dc_offset
    if dc != 0:
        samples = [max(-32768, min(32767, s - dc)) for s in samples]

    # Resample to 16kHz if device/source rate differs
    if src_rate != target_rate:
        old_len = len(samples)
        samples = resample_pcm16_mono(samples, src_rate, target_rate)
        logger.info(
            "Resampled WAV for STT: %dHz -> %dHz (%d -> %d samples)",
            src_rate,
            target_rate,
            old_len,
            len(samples),
        )

    peak = 0
    for s in samples:
        a = -s if s < 0 else s
        if a > peak:
            peak = a

    gain = 1.0
    if 40 <= peak < 6000:
        candidate = min(80.0, 18000.0 / float(peak))
        if candidate > 1.05:
            gain = candidate
            samples = [
                max(-32768, min(32767, int(round(s * gain))))
                for s in samples
            ]
            logger.info("Normalized quiet PCM WAV peak=%d gain=%.1fx", peak, gain)

    if pad_silence:
        lead = [0] * int(target_rate * 0.15)
        trail = [0] * int(target_rate * 0.25)
        samples = lead + samples + trail

    return _encode_pcm16_mono_wav(samples, target_rate), info, gain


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


def _transcribe_windows_sapi(
    wav_path: Path,
    *,
    culture: str | None = None,
    fallback_en: bool = False,
    timeout: float = 20.0,
) -> HostSttResult:
    started = time.perf_counter()
    primary_culture = (culture or os.environ.get("LX04_STT_CULTURE", "zh-CN")).strip() or "zh-CN"
    wav_escaped = str(wav_path).replace("'", "''")
    culture_escaped = primary_culture.replace("'", "''")
    try_en_flag = "$true" if fallback_en else "$false"
    ps_script = (
        "$ErrorActionPreference = 'Stop'; "
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "Add-Type -AssemblyName System.Speech; "
        "$recognizers = [System.Speech.Recognition.SpeechRecognitionEngine]::InstalledRecognizers(); "
        "if (-not $recognizers -or $recognizers.Count -eq 0) { throw 'No Windows SAPI recognizers installed'; } "
        "function Invoke-SapiPass([string]$cult, [string]$file) { "
        "  $chosen = $recognizers | Where-Object { $_.Culture.Name -ieq $cult } | Select-Object -First 1; "
        "  if (-not $chosen) { return ''; } "
        "  $engine = New-Object System.Speech.Recognition.SpeechRecognitionEngine($chosen.Culture); "
        "  try { "
        "    $engine.LoadGrammar((New-Object System.Speech.Recognition.DictationGrammar)); "
        "    $engine.SetInputToWaveFile($file); "
        "    $parts = New-Object System.Collections.Generic.List[string]; "
        "    while ($true) { "
        "      try { $res = $engine.Recognize(); } catch [System.InvalidOperationException] { break; } "
        "      if ($null -eq $res) { break; } "
        "      if ($res.Text) { $parts.Add($res.Text); } "
        "    } "
        "    return ($parts -join '').Trim(); "
        "  } finally { $engine.Dispose(); } "
        "} "
        f"$wanted = '{culture_escaped}'; "
        f"$file = '{wav_escaped}'; "
        "$first = $recognizers | Where-Object { $_.Culture.Name -ieq $wanted } | Select-Object -First 1; "
        "if (-not $first) { $wanted = ($recognizers | Select-Object -First 1).Culture.Name; } "
        "$txt = Invoke-SapiPass $wanted $file; "
        f"if (-not $txt -and {try_en_flag} -and ($wanted -notlike 'en-*')) {{ "
        "  $enRec = $recognizers | Where-Object { $_.Culture.Name -like 'en-*' } | Select-Object -First 1; "
        "  if ($enRec) { $txt = Invoke-SapiPass $enRec.Culture.Name $file; } "
        "} "
        "Write-Output $txt;"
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
        detail=primary_culture,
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
    prepared_wav, info, gain = prepare_wav_for_stt(
        wav_bytes,
        target_rate=TARGET_SAMPLE_RATE,
        pad_silence=True,
    )

    provider = os.environ.get("LX04_STT_PROVIDER", "auto").strip().lower() or "auto"
    http_url = os.environ.get("LX04_STT_HTTP_URL", "").strip()
    cmd_tpl = os.environ.get("LX04_STT_COMMAND", "").strip()

    if provider == "http" or (provider == "auto" and http_url):
        if not http_url:
            raise RuntimeError("LX04_STT_PROVIDER=http 但未设置 LX04_STT_HTTP_URL。")
        res = _transcribe_http(prepared_wav, url=http_url)
        return HostSttResult(
            text=res.text,
            provider=res.provider,
            elapsed_ms=res.elapsed_ms,
            detail=res.detail,
            wav_info=info,
            gain=gain,
        )

    with tempfile.NamedTemporaryFile(prefix="lx04_asr_", suffix=".wav", delete=False) as tf:
        tf.write(prepared_wav)
        tmp_path = Path(tf.name)

    hp_path: Path | None = None
    try:
        if provider == "command" or (provider == "auto" and cmd_tpl):
            if not cmd_tpl:
                raise RuntimeError("LX04_STT_PROVIDER=command 但未设置 LX04_STT_COMMAND。")
            res = _transcribe_command(tmp_path, cmd_template=cmd_tpl)
            return HostSttResult(
                text=res.text,
                provider=res.provider,
                elapsed_ms=res.elapsed_ms,
                detail=res.detail,
                wav_info=info,
                gain=gain,
            )

        if provider in {"auto", "windows_sapi"} and platform.system().lower() == "windows":
            # Avoid burning SAPI CPU on completely silent buffers.
            if info.peak < 20:
                return HostSttResult(
                    text="",
                    provider="windows_sapi",
                    elapsed_ms=0,
                    detail="silence_skip",
                    wav_info=info,
                    gain=gain,
                )

            res1 = _transcribe_windows_sapi(tmp_path, fallback_en=False)
            if res1.text.strip():
                return HostSttResult(
                    text=res1.text.strip(),
                    provider=res1.provider,
                    elapsed_ms=res1.elapsed_ms,
                    detail=res1.detail,
                    wav_info=info,
                    gain=gain,
                    second_pass=False,
                )

            # Second pass: mild 120Hz high-pass filter (+ optional en-US fallback for short English words like "hi").
            hp_wav = apply_high_pass_pcm16_wav(prepared_wav, cutoff_hz=120.0)
            with tempfile.NamedTemporaryFile(prefix="lx04_asr_hp_", suffix=".wav", delete=False) as tf2:
                tf2.write(hp_wav)
                hp_path = Path(tf2.name)
            allow_en = os.environ.get("LX04_STT_FALLBACK_EN", "1").strip().lower() not in {"0", "false", "no"}
            res2 = _transcribe_windows_sapi(hp_path, fallback_en=allow_en)
            return HostSttResult(
                text=res2.text.strip(),
                provider=res2.provider,
                elapsed_ms=res1.elapsed_ms + res2.elapsed_ms,
                detail=f"{res2.detail}+hp120",
                wav_info=info,
                gain=gain,
                second_pass=True,
            )

        raise RuntimeError(
            "当前宿主机未配置可用的离线/HTTP STT 后端。"
            "在 Windows 上默认使用内置 System.Speech (zh-CN)，其他平台请配置 LX04_STT_HTTP_URL 或 LX04_STT_COMMAND。"
        )
    finally:
        for p in (tmp_path, hp_path):
            if p is not None:
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass

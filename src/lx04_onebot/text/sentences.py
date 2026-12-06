"""Split plain speaker text into TTS-friendly sentence segments."""

from __future__ import annotations

import re

# Split AFTER sentence-ending punctuation / newlines; keep the delimiter with the left piece.
_SPLIT_RE = re.compile(r"(?<=[。！？!?；;])\s*|(?:\n+)")

# Soft max so one mega-clause still gets chunked for parallel synth.
_SOFT_MAX_CHARS = 72
_MIN_CRUMB_CHARS = 2
_SENTENCE_END_RE = re.compile(r"[。！？!?；;]$")


def split_speaker_sentences(text: str | None, *, soft_max_chars: int = _SOFT_MAX_CHARS) -> list[str]:
    """Split markdown-stripped plain text into speakable sentence segments.

    Rules:
    - Empty / whitespace-only -> []
    - Prefer Chinese/English sentence boundaries and newlines
    - Merge only tiny non-sentence crumbs (e.g. a trailing "啊") into the previous segment
    - Soft-wrap very long segments without a hard boundary near soft_max_chars
    """
    if not text:
        return []
    raw = str(text).replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return []

    pieces = [p.strip() for p in _SPLIT_RE.split(raw) if p and p.strip()]
    if not pieces:
        return [raw]

    merged: list[str] = []
    for piece in pieces:
        is_crumb = (
            merged
            and len(piece) <= _MIN_CRUMB_CHARS
            and not _SENTENCE_END_RE.search(piece)
        )
        if is_crumb:
            merged[-1] = f"{merged[-1]}{piece}"
        else:
            merged.append(piece)

    out: list[str] = []
    limit = max(24, int(soft_max_chars or _SOFT_MAX_CHARS))
    for seg in merged:
        if len(seg) <= limit:
            out.append(seg)
            continue
        out.extend(_soft_wrap(seg, limit))
    return out or [raw]


def _soft_wrap(seg: str, limit: int) -> list[str]:
    """Break a long segment on commas / spaces near the limit; never drop characters."""
    parts: list[str] = []
    rest = seg
    while len(rest) > limit:
        window = rest[: limit + 1]
        cut = -1
        for marker in ("，", ",", "、", " ", "　"):
            idx = window.rfind(marker)
            if idx >= 8:
                cut = max(cut, idx + len(marker))
        if cut < 8:
            cut = limit
        parts.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        parts.append(rest)
    return [p for p in parts if p]

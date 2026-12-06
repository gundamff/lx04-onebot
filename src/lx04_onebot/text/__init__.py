"""Text normalization helpers for LX04 speaker display and TTS."""

from __future__ import annotations

from lx04_onebot.text.markdown_plain import markdown_to_speaker_plain
from lx04_onebot.text.sentences import split_speaker_sentences

__all__ = ["markdown_to_speaker_plain", "split_speaker_sentences"]

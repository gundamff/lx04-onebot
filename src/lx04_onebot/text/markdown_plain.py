"""Convert agent Markdown replies into compact, Chinese-friendly plain text for LX04 speaker display and TTS.

Design goals:
- Pure stdlib regex, zero external dependencies, deterministic linear-time patterns.
- Strip visual Markdown syntax (fenced code markers, inline backticks, bold/italic,
  headings, list markers, blockquotes, horizontal rules, links/images, table pipes)
  while preserving readable inner content.
- Leave already-plain Chinese/English text, arithmetic expressions (``2 * 3 = 6``),
  and snake_case identifiers (``use_url_widget``) untouched.
"""

from __future__ import annotations

import re

# Inline LX04 turn-control markers (stripped before display/TTS as belt-and-suspenders)
_RE_LX04_CONTROL_MARKER = re.compile(
    r"(?:\[\[\s*LX04_(?:TURN_COMPLETE|INTERMEDIATE|TURN_CONTINUE)\s*\]\]"
    r"|\[\s*LX04:(?:TURN_COMPLETE|INTERMEDIATE|TURN_CONTINUE)\s*\]"
    r"|\[CQ:lx04[^\]]*\])",
    re.I,
)

# Fenced code block delimiter lines (```lang / ~~~lang) that do not close on the same line.
_RE_FENCE_LINE = re.compile(r"(?m)^[ \t]*(?:```[^`\n]*|~~~[^~\n]*)\n?")

# Images ![alt](url) and links [label](url "optional title")
_RE_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)\n]+\)")
_RE_LINK = re.compile(r"\[([^\]]+)\]\([^)\n]+\)")

# Inline code (`code` or ``code``)
_RE_INLINE_CODE = re.compile(r"`+([^`\n]+?)`+")

# Markdown table separator rows (| --- | :---: |) and pipe-bordered rows (| a | b |)
_RE_TABLE_SEP = re.compile(
    r"(?m)^[ \t]*\|?(?:[ \t]*:?-{3,}:?[ \t]*\|)+[ \t]*:?-{3,}:?[ \t]*\|?[ \t]*$"
)
_RE_TABLE_ROW = re.compile(r"(?m)^[ \t]*\|(.+)\|[ \t]*$")

# Blockquotes, horizontal rules, ATX headings, task/unordered/ordered list markers
_RE_BLOCKQUOTE = re.compile(r"(?m)^[ \t]*(?:>[ \t]?)+")
_RE_HR = re.compile(r"(?m)^[ \t]*(?:[-*_][ \t]*){3,}$")
_RE_HEADING = re.compile(r"(?m)^[ \t]*#{1,6}[ \t]+(.*?)(?:[ \t]+#+[ \t]*)?$")
_RE_LIST_MARKER = re.compile(
    r"(?m)^[ \t]*(?:[-*+][ \t]+(?:\[[ xX]\][ \t]+)?|\d+[.)][ \t]+)"
)

# Inline emphasis & strikethrough
# Note: ASCII-only boundary checks around underscores preserve snake_case identifiers
# while still stripping Chinese-adjacent emphasis like "这是__重点__内容" or "这是_斜体_词".
_RE_STRIKE = re.compile(r"~~([^\n~]+?)~~")
_RE_BOLD_ITALIC_STAR = re.compile(r"\*\*\*([^\s*\n](?:[^*\n]*?[^\s*\n])?)\*\*\*")
_RE_BOLD_ITALIC_UNDER = re.compile(
    r"(?<![A-Za-z0-9_])___([^\s_\n](?:[^_\n]*?[^\s_\n])?)___(?![A-Za-z0-9_])"
)
_RE_BOLD_STAR = re.compile(
    r"\*\*([^\s*\n](?:(?:[^*\n]|\*(?!\*))*?[^\s*\n])?)\*\*"
)
_RE_BOLD_UNDER = re.compile(
    r"(?<![A-Za-z0-9_])__([^\s_\n](?:(?:[^_\n]|_(?!_))*?[^\s_\n])?)__(?![A-Za-z0-9_])"
)
_RE_ITALIC_STAR = re.compile(r"\*([^\s*\n](?:[^*\n]*?[^\s*\n])?)\*")
_RE_ITALIC_UNDER = re.compile(
    r"(?<![A-Za-z0-9_])_([^\s_\n](?:[^_\n]*?[^\s_\n])?)_(?![A-Za-z0-9_])"
)

# Backslash-escaped Markdown punctuation
_RE_ESCAPED_PUNCT = re.compile(r"\\([\\`*_{}\[\]()#+\-.!~|])")

# Trailing horizontal whitespace and excess blank lines
_RE_LINE_TRAIL_WS = re.compile(r"(?m)[ \t]+$")
_RE_EXCESS_BLANK_LINES = re.compile(r"\n{3,}")


def _flatten_table_row(match: re.Match[str]) -> str:
    inner = match.group(1).strip()
    return re.sub(r"[ \t]*\|[ \t]*", " · ", inner)


def markdown_to_speaker_plain(text: str | None) -> str:
    """Flatten Markdown into compact, natural plain text suitable for 4-inch captions and TTS."""
    if not text:
        return ""
    s = str(text).replace("\r\n", "\n").replace("\r", "\n")
    s = _RE_LX04_CONTROL_MARKER.sub("", s)

    # 1. Strip fenced code block markers (keep inner code lines intact)
    s = _RE_FENCE_LINE.sub("", s)

    # 2. Images & links -> label only (drop URLs for compact 4-inch display & TTS)
    s = _RE_IMAGE.sub(r"\1", s)
    s = _RE_LINK.sub(r"\1", s)

    # 3. Inline code backticks
    s = _RE_INLINE_CODE.sub(r"\1", s)

    # 4. Simple Markdown tables
    s = _RE_TABLE_SEP.sub("", s)
    s = _RE_TABLE_ROW.sub(_flatten_table_row, s)

    # 5. Block-level syntax: blockquotes, horizontal rules, headings, list markers
    s = _RE_BLOCKQUOTE.sub("", s)
    s = _RE_HR.sub("", s)
    s = _RE_HEADING.sub(r"\1", s)
    s = _RE_LIST_MARKER.sub("", s)

    # 6. Inline emphasis & strikethrough
    s = _RE_STRIKE.sub(r"\1", s)
    s = _RE_BOLD_ITALIC_STAR.sub(r"\1", s)
    s = _RE_BOLD_ITALIC_UNDER.sub(r"\1", s)
    s = _RE_BOLD_STAR.sub(r"\1", s)
    s = _RE_BOLD_UNDER.sub(r"\1", s)
    s = _RE_ITALIC_STAR.sub(r"\1", s)
    s = _RE_ITALIC_UNDER.sub(r"\1", s)

    # 7. Unescape Markdown punctuation escapes
    s = _RE_ESCAPED_PUNCT.sub(r"\1", s)

    # 8. Trim trailing whitespace per line and collapse excess blank lines
    s = _RE_LINE_TRAIL_WS.sub("", s)
    s = _RE_EXCESS_BLANK_LINES.sub("\n\n", s)
    return s.strip()
